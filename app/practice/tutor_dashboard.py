"""T075 (ADR-043): tutor dashboard, student progress and bank cover in one view, with an inherited target date.

Read-only except for two tutor actions: set the target date (scope `program`, inherited by every student unless a
`student:<id>` row overrides it) and queue one `open` replenishment request for a cell. Queuing never generates,
spends or approves: T055 grants, campaigns and individual review still decide (ADR-041/042).
"""

from __future__ import annotations

import dataclasses
import os
import uuid
from collections import defaultdict
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from typing import Any

import psycopg
from fastapi import APIRouter, Depends
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from app.practice import replenishment
from app.practice.mastery import STATUSES, Thresholds, classify
from app.writing.tutor import LOOPBACK, tutor_guard
from curriculum.catalog import PracticeScope, SelectionError, select_objectives

DEFAULT_TARGET = date(2027, 9, 30)
DEFAULT_REVIEW_WEEKS = 4
REVIEW_WEEKS = (2, 4, 6)
USAGE_DAYS = 14
HISTORY_WEEKS = 10
LEVELS = ("easy", "medium", "hard")

SCHEMA_SQL = """
CREATE SCHEMA IF NOT EXISTS practice;
CREATE TABLE IF NOT EXISTS practice.plan_target (
    scope         TEXT PRIMARY KEY CHECK (scope = 'program' OR scope LIKE 'student:%'),
    target_date   DATE NOT NULL,
    review_weeks  INTEGER NOT NULL CHECK (review_weeks IN (2, 4, 6)),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

STUDENT_SESSIONS = """s.subject = %s AND s.baseline_version = %s AND NOT EXISTS (
    SELECT 1 FROM practice.session_classification c
    WHERE c.session_id = s.session_id AND c.classification <> 'student')"""

FIRST_ATTEMPTS_SQL = f"""
SELECT objective_code, is_correct, answered_at FROM (
  SELECT i.objective_code, a.is_correct, a.answered_at,
         ROW_NUMBER() OVER (PARTITION BY i.item->>'item_id' ORDER BY a.answered_at, a.session_id, a.slot) AS nth
  FROM practice.answer a
  JOIN practice.item i USING (session_id, slot)
  JOIN practice.session s USING (session_id)
  WHERE {STUDENT_SESSIONS}) f
WHERE nth = 1
"""

USAGE_SQL = f"""
SELECT i.objective_code, i.item->>'difficulty' AS difficulty,
       count(DISTINCT i.item->>'item_id') FILTER (WHERE i.source = 'bank') AS distinct_served,
       count(*) FILTER (WHERE s.created_at >= now() - make_interval(days => %s)) AS recent
FROM practice.item i JOIN practice.session s USING (session_id)
WHERE {STUDENT_SESSIONS}
GROUP BY 1, 2
"""

MASTERED = ("good_proficiency", "consolidated_mastery")


@dataclasses.dataclass(frozen=True)
class Target:
    target_date: date
    review_weeks: int
    scope: str  # where the value came from: student:<id>, program, environment or default


def _env_target(env: dict[str, str] | os._Environ = os.environ) -> date | None:
    value = env.get("MENTOR_PRO_TARGET_DATE", "").strip()
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def mastery_history(attempts: list[dict[str, Any]], codes: list[str], today: date,
                    thresholds: Thresholds) -> list[int]:
    """Objectives mastered at the end of each of the last HISTORY_WEEKS weeks (oldest first, last = today)."""
    out = []
    for k in range(HISTORY_WEEKS - 1, -1, -1):
        end = datetime.combine(today - timedelta(weeks=k), datetime.max.time(), tzinfo=timezone.utc)
        per: dict[str, list[bool]] = defaultdict(list)
        for a in attempts:
            if a["answered_at"] <= end:
                per[a["objective_code"]].append(a["is_correct"])
        out.append(sum(1 for c in codes if classify(len(per[c]), sum(per[c]), thresholds) in MASTERED))
    return out


class Dashboard:
    def __init__(self, url: Callable[[], str], baseline: str, subjects: tuple[tuple[str, str], ...],
                 open_catalog: Callable[[str], psycopg.Connection],
                 writing: Callable[[], dict[str, Any]] | None = None):
        self.url, self.baseline, self.subjects, self.open_catalog = url, baseline, subjects, open_catalog
        self.writing = writing  # T075b: Producción escrita summary (completed tutor evaluations only)

    def _connect(self) -> psycopg.Connection:
        conn = psycopg.connect(self.url(), autocommit=True, row_factory=dict_row)
        conn.execute(SCHEMA_SQL)
        return conn

    # ------------------------------------------------------------ target
    def target(self, student: str | None = None) -> Target:
        with self._connect() as conn:
            scopes = ([f"student:{student}"] if student else []) + ["program"]
            for scope in scopes:
                row = conn.execute("SELECT target_date, review_weeks FROM practice.plan_target WHERE scope = %s",
                                   (scope,)).fetchone()
                if row:
                    return Target(row["target_date"], row["review_weeks"], scope)
        env = _env_target()
        return Target(env or DEFAULT_TARGET, DEFAULT_REVIEW_WEEKS, "environment" if env else "default")

    def set_target(self, scope: str, target_date: date, review_weeks: int) -> Target:
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO practice.plan_target (scope, target_date, review_weeks) VALUES (%s, %s, %s)
                   ON CONFLICT (scope) DO UPDATE SET target_date = EXCLUDED.target_date,
                     review_weeks = EXCLUDED.review_weeks, updated_at = now()""",
                (scope, target_date, review_weeks))
        return Target(target_date, review_weeks, scope)

    # ------------------------------------------------------------ overview
    def subject(self, subject: str, name_es: str, thresholds: Thresholds, today: date) -> dict[str, Any]:
        url = self.url()
        catalog = self.open_catalog(url)
        try:
            cells = replenishment.inventory(url, catalog, self.baseline, subject)
        finally:
            catalog.close()
        codes = list(dict.fromkeys(c["objective_code"] for c in cells))
        with self._connect() as conn:
            attempts = conn.execute(FIRST_ATTEMPTS_SQL, (subject, self.baseline)).fetchall()
            usage = {(r["objective_code"], r["difficulty"]): r
                     for r in conn.execute(USAGE_SQL, (USAGE_DAYS, subject, self.baseline))}
        per: dict[str, list[bool]] = defaultdict(list)
        for a in attempts:
            per[a["objective_code"]].append(a["is_correct"])
        objectives = []
        for code in codes:
            first = per[code]
            objectives.append({"code": code, "status": classify(len(first), sum(first), thresholds),
                               "distinct": len(first), "first_correct": sum(first)})
        out_cells = []
        for c in cells:
            u = usage.get((c["objective_code"], c["difficulty"]), {})
            out_cells.append({k: c[k] for k in ("objective_code", "difficulty", "eligible", "pending_review",
                                                 "answered", "correct")}
                             | {"unused": max(0, c["eligible"] - u.get("distinct_served", 0)),
                                "used_recent": u.get("recent", 0)})
        return {"subject": subject, "name_es": name_es, "objectives": objectives, "cells": out_cells,
                "history": mastery_history(attempts, codes, today, thresholds)}

    def overview(self, today: date | None = None) -> dict[str, Any]:
        today = today or date.today()
        thresholds = Thresholds.from_env()
        subjects = []
        for code, name in self.subjects:
            try:
                subjects.append(self.subject(code, name, thresholds, today))
            except SelectionError:
                continue
        with self._connect() as conn:
            conn.execute(replenishment.SCHEMA_SQL)
            pending = conn.execute(
                """SELECT replenishment_id, subject, objective_code, difficulty, trigger, status, candidates,
                          evidence->>'source' AS source, created_at
                   FROM generation.replenishment_request WHERE status IN ('open', 'candidates_generated')
                   ORDER BY created_at""").fetchall()
        for row in pending:
            row["created_at"] = row["created_at"].isoformat()
        t = self.target()
        writing = None
        if self.writing is not None:
            try:
                w = self.writing()
                writing = {"activity": w["activity"], "dimensions": w["dimensions"], "coverage": w["coverage"],
                           "notice_es": w["notice_es"]}
            except Exception:  # noqa: BLE001  the writing schema may be unmigrated; the rest still loads
                writing = None
        return {"today": today.isoformat(), "min_distinct": thresholds.min_distinct, "writing": writing, "usage_days": USAGE_DAYS, "statuses": list(STATUSES),
                "mastered": list(MASTERED),
                "target": {"date": t.target_date.isoformat(), "review_weeks": t.review_weeks, "scope": t.scope,
                           "default": DEFAULT_TARGET.isoformat()},
                "subjects": subjects, "pending": pending}

    # ------------------------------------------------------------ action
    def request_replenishment(self, subject: str, objective: str, difficulty: str, requested: int) -> dict[str, Any]:
        """Queue one open request for the cell; an open one for the same cell is returned as it is."""
        catalog = self.open_catalog(self.url())
        try:
            known = {o["workbook_code"] for o in select_objectives(
                catalog, self.baseline, PracticeScope.SUBJECT_SIMULATION, subject).objectives}
        finally:
            catalog.close()
        if objective not in known:
            raise LookupError(objective)
        policy = dataclasses.asdict(replenishment.Policy.from_env())
        with self._connect() as conn:
            conn.execute(replenishment.SCHEMA_SQL)
            row = conn.execute(
                """INSERT INTO generation.replenishment_request
                     (replenishment_id, baseline_version, subject, objective_code, difficulty, trigger, evidence, policy)
                   VALUES (%s, %s, %s, %s, %s, 'low_inventory', %s, %s)
                   ON CONFLICT (baseline_version, subject, objective_code, difficulty)
                     WHERE status IN ('open', 'candidates_generated') DO NOTHING
                   RETURNING replenishment_id""",
                (f"rp-{uuid.uuid4().hex[:12]}", self.baseline, subject, objective, difficulty,
                 Jsonb({"source": "tutor_dashboard", "requested": requested}), Jsonb(policy))).fetchone()
            if row:
                return {"replenishment_id": row["replenishment_id"], "created": True}
            existing = conn.execute(
                """SELECT replenishment_id FROM generation.replenishment_request
                   WHERE baseline_version = %s AND subject = %s AND objective_code = %s AND difficulty = %s
                     AND status IN ('open', 'candidates_generated')""",
                (self.baseline, subject, objective, difficulty)).fetchone()
            return {"replenishment_id": existing["replenishment_id"], "created": False}


class TargetIn(BaseModel):
    target_date: date
    review_weeks: int = DEFAULT_REVIEW_WEEKS
    scope: str = Field(default="program", max_length=80)


class RequestIn(BaseModel):
    subject: str = Field(max_length=40)
    objective_code: str = Field(max_length=20)
    difficulty: str
    requested: int = Field(default=0, ge=0, le=500)


def build_dashboard_router(dashboard: Dashboard, api_error: type[Exception], token: str,
                           allowed_hosts: frozenset[str] = LOOPBACK) -> APIRouter:
    router = APIRouter(prefix="/api/tutor/dashboard", tags=["tutor"],
                       dependencies=[Depends(tutor_guard(api_error, token, allowed_hosts))])
    codes = {c for c, _ in dashboard.subjects}

    @router.get("")
    def overview() -> dict[str, Any]:
        return dashboard.overview()

    @router.put("/target")
    def set_target(body: TargetIn) -> dict[str, Any]:
        if body.scope != "program" and not (body.scope.startswith("student:") and len(body.scope) > 8):
            raise api_error(422, "invalid_scope", "El ámbito debe ser el programa o un estudiante.")
        if body.review_weeks not in REVIEW_WEEKS:
            raise api_error(422, "invalid_review_weeks", "El repaso final debe ser de 2, 4 o 6 semanas.")
        if body.target_date - timedelta(weeks=body.review_weeks) <= date.today():
            raise api_error(422, "invalid_target", "La fecha meta debe quedar después del repaso final.")
        t = dashboard.set_target(body.scope, body.target_date, body.review_weeks)
        return {"date": t.target_date.isoformat(), "review_weeks": t.review_weeks, "scope": t.scope}

    @router.post("/replenishment")
    def request(body: RequestIn) -> dict[str, Any]:
        if body.subject not in codes:
            raise api_error(422, "unknown_subject", "La materia seleccionada no existe.")
        if body.difficulty not in LEVELS:
            raise api_error(422, "unknown_difficulty", "El nivel debe ser fácil, media o difícil.")
        try:
            return dashboard.request_replenishment(body.subject, body.objective_code.strip().upper(),
                                                   body.difficulty, body.requested)
        except (LookupError, SelectionError):
            raise api_error(422, "unknown_objective", "El objetivo no pertenece a esta materia.") from None

    return router
