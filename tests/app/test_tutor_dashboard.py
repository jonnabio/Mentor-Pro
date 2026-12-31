"""T075 (ADR-043): tutor dashboard, inherited target date and queued replenishment. mentor_pro_test only.

Synthetic Matemáticas bank of test_tutor_coverage: 12 approved questions (M01 6, M02 3, M03 3) and two
generated questions awaiting review in M02. No practice answers, so every objective is unpracticed.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.main import SUBJECTS, ApiError, open_catalog
from app.practice.mastery import Thresholds
from app.practice.tutor_dashboard import DEFAULT_TARGET, Dashboard, build_dashboard_router, mastery_history
from conftest import SYNTHETIC
from test_bank_only_practice import fill_bank
from test_bank_seeding import targeted, url  # noqa: F401  (fixture)
from test_generation import catalog_conn  # noqa: F401  (fixture)
from test_tutor_review import GATEWAY, TOKEN, call


@pytest.fixture()
def dash(url, catalog_conn, synthetic_client):  # noqa: F811
    targeted(url, catalog_conn, "M02")
    fill_bank(url, catalog_conn, per_cell=1)
    _, schema = synthetic_client.app.state.catalog_target
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS practice.plan_target")
    dashboard = Dashboard(lambda: url, SYNTHETIC, SUBJECTS, lambda u: open_catalog(u, schema))
    app = FastAPI()

    @app.exception_handler(ApiError)
    async def api_error(_, exc):
        return JSONResponse(status_code=exc.status, content={"error": exc.code, "message_es": exc.message_es})

    app.include_router(build_dashboard_router(dashboard, ApiError, TOKEN, frozenset({GATEWAY})))
    return app


def test_requires_the_tutor_code(dash):
    assert call(dash, "/api/tutor/dashboard", headers={}).status_code == 403


def test_overview_counts_progress_and_bank(dash):
    out = call(dash, "/api/tutor/dashboard").json()
    assert out["target"] == {"date": "2027-09-30", "review_weeks": 4, "scope": "default", "default": "2027-09-30"}
    math = next(s for s in out["subjects"] if s["subject"] == "matematicas")
    assert {o["code"] for o in math["objectives"]} == {"M01", "M02", "M03"}
    assert all(o["status"] == "unpracticed" for o in math["objectives"])
    assert sum(c["eligible"] for c in math["cells"]) == 12
    assert sum(c["pending_review"] for c in math["cells"]) == 2
    assert all(0 <= c["unused"] <= c["eligible"] and c["used_recent"] >= 0 for c in math["cells"])
    assert len(math["history"]) == 10 and set(math["history"]) == {0}


def test_target_is_inherited_and_validated(dash):
    future = (date.today() + timedelta(weeks=30)).isoformat()
    r = call(dash, "/api/tutor/dashboard/target", "PUT", {"target_date": future, "review_weeks": 6})
    assert r.status_code == 200 and r.json()["scope"] == "program"
    assert call(dash, "/api/tutor/dashboard").json()["target"]["date"] == future
    soon = (date.today() + timedelta(weeks=3)).isoformat()
    assert call(dash, "/api/tutor/dashboard/target", "PUT",
                {"target_date": soon, "review_weeks": 4}).json()["error"] == "invalid_target"
    assert call(dash, "/api/tutor/dashboard/target", "PUT",
                {"target_date": future, "review_weeks": 3}).json()["error"] == "invalid_review_weeks"
    assert call(dash, "/api/tutor/dashboard/target", "PUT",
                {"target_date": future, "scope": "everyone"}).json()["error"] == "invalid_scope"
    assert DEFAULT_TARGET == date(2027, 9, 30)


def test_student_scope_overrides_program(url, dash):  # noqa: F811
    d = Dashboard(lambda: url, SYNTHETIC, SUBJECTS, open_catalog)
    d.set_target("program", date(2027, 9, 30), 4)
    d.set_target("student:ana", date(2027, 8, 31), 2)
    assert d.target("ana").scope == "student:ana" and d.target("ana").review_weeks == 2
    assert d.target("luis").target_date == date(2027, 9, 30)


def test_replenishment_request_is_queued_once(url, dash):  # noqa: F811
    body = {"subject": "matematicas", "objective_code": "m03", "difficulty": "hard", "requested": 5}
    with psycopg.connect(url, autocommit=True) as conn:  # other modules may leave an open request for this cell
        conn.execute("""UPDATE generation.replenishment_request SET status = 'closed', close_reason = 'test'
                        WHERE subject = 'matematicas' AND objective_code = 'M03' AND difficulty = 'hard'""")
    first = call(dash, "/api/tutor/dashboard/replenishment", "POST", body).json()
    second = call(dash, "/api/tutor/dashboard/replenishment", "POST", body).json()
    assert first["created"] and not second["created"]
    assert first["replenishment_id"] == second["replenishment_id"]
    with psycopg.connect(url) as conn:
        row = conn.execute("""SELECT status, trigger, evidence->>'source', calls, candidates
                              FROM generation.replenishment_request WHERE replenishment_id = %s""",
                           (first["replenishment_id"],)).fetchone()
    assert row == ("open", "low_inventory", "tutor_dashboard", 0, 0)                 # queued only, nothing sent
    pending = call(dash, "/api/tutor/dashboard").json()["pending"]
    assert any(p["replenishment_id"] == first["replenishment_id"] for p in pending)
    bad = call(dash, "/api/tutor/dashboard/replenishment", "POST", {**body, "objective_code": "X99"})
    assert bad.json()["error"] == "unknown_objective"
    assert call(dash, "/api/tutor/dashboard/replenishment", "POST",
                {**body, "difficulty": "mixed"}).json()["error"] == "unknown_difficulty"


def test_mastery_history_counts_objectives_by_week():
    now = datetime.now(timezone.utc)
    old = [{"objective_code": "M01", "is_correct": True, "answered_at": now - timedelta(weeks=3)} for _ in range(5)]
    new = [{"objective_code": "M02", "is_correct": True, "answered_at": now} for _ in range(5)]
    hist = mastery_history(old + new, ["M01", "M02", "M03"], now.date(), Thresholds())
    assert hist[-1] == 2 and hist[-2] == 1 and hist[0] == 0


def test_overview_includes_writing_and_evidence_minimum(url, dash, synthetic_client):  # noqa: F811
    _, schema = synthetic_client.app.state.catalog_target
    cat = lambda u: open_catalog(u, schema)  # noqa: E731
    summary = {"activity": {"submitted": 2}, "dimensions": [], "coverage": {"total": 0}, "notice_es": "n",
               "criteria": ["not sent"]}
    d = Dashboard(lambda: url, SYNTHETIC, SUBJECTS, cat, lambda: summary)
    out = d.overview()
    assert out["writing"]["activity"] == {"submitted": 2} and "criteria" not in out["writing"]
    assert out["min_distinct"] == Thresholds.from_env().min_distinct

    def broken():
        raise RuntimeError("writing schema not migrated")
    assert Dashboard(lambda: url, SYNTHETIC, SUBJECTS, cat, broken).overview()["writing"] is None
