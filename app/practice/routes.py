"""Student practice API (T010 ADR-013; question bank T013 ADR-014).

Answer keys and explanations never leave the server before the student answers
a question; answers are evaluated here. All student-facing text is Spanish
(Costa Rica).
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable
from typing import Any, Literal

import psycopg
from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field

from app.allocation import QuestionCount, allocate
from app.practice import question_reports
from app.practice.bank import QuestionBank
from app.practice.bank_allocation import BankComposer, Shortage
from app.practice.jobs import JobQueue, SetRunner
from app.practice.store import PracticeStore
from curriculum.catalog import PracticeScope, SelectionError, select_objectives

SESSION_ID = Path(pattern=r"^[0-9a-f]{32}$")

STATUS_ES = {
    "queued": "Generando preguntas adicionales. La generación comenzará en un momento.",
    "running": "Generando preguntas adicionales. Esto puede tardar varios minutos.",
    "complete": "Su práctica está lista.",
}
STOP_ES = {
    "daily_budget": "Se alcanzó el límite diario de generación de preguntas.",
    "set_call_limit": "Se alcanzó el límite de solicitudes para esta práctica.",
    "llm_unavailable": "El servicio de generación de preguntas no respondió.",
    "provider_unavailable": "No hay modelos disponibles para generar preguntas en este momento.",
    "provider_auth_error": "El servicio de preguntas requiere atención del administrador.",
    "provider_discovery_error": "No se pudo consultar la disponibilidad de los modelos de preguntas.",
    "provider_rate_limited": "El servicio de generación de preguntas está saturado.",
    "slot_retries_exhausted": "Algunas preguntas no superaron la revisión de calidad.",
    "interrupted": "La generación se interrumpió porque el servidor se reinició.",
    "internal_error": "Ocurrió un error inesperado al generar la práctica.",
}


class SessionRequest(BaseModel):
    subject: Literal["espanol", "matematicas", "ciencias", "estudios_sociales"]
    scope: PracticeScope
    objective_codes: list[str] = Field(default_factory=list, max_length=100)
    difficulty: Literal["easy", "medium", "hard", "mixed"]
    # bank_only (student UI, T048): any permitted size, assembled from the bank before the session exists, never
    # generated. bank_then_generate (default, earlier clients): 5 questions, bank first, the rest generated.
    question_count: QuestionCount
    source: Literal["bank_only", "bank_then_generate"] = "bank_then_generate"
    client_request_id: str = Field(pattern=r"^[A-Za-z0-9-]{8,64}$")
    # Anonymous per-tab token (sessionStorage); only its hash is stored, to prefer unseen bank questions.
    browser_token: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]{16,64}$")


class ReportRequest(BaseModel):
    """T072: a student's report on one question of a practice (ADR-038 D3)."""
    slot: int = Field(ge=1, le=100)
    reason: Literal["wrong_answer", "confusing", "missing_info", "display", "other"]
    comment: str | None = Field(default=None, max_length=question_reports.COMMENT_MAX)


class AvailabilityRequest(BaseModel):
    """T063: a student's current choice, before any practice exists (read-only)."""
    subject: Literal["espanol", "matematicas", "ciencias", "estudios_sociales"]
    scope: PracticeScope
    objective_codes: list[str] = Field(default_factory=list, max_length=100)
    difficulty: Literal["easy", "medium", "hard", "mixed"]


def shortage_message(requested: int, largest: int) -> str:
    """Student-facing (age-appropriate) explanation when the bank cannot fill a practice (D5, T048)."""
    if largest:
        return (f"Todavía no tenemos suficientes preguntas revisadas para una práctica de {requested} preguntas "
                f"con estas opciones. Puedes hacer una práctica de {largest} preguntas ahora, o probar otra "
                "dificultad u otros objetivos.")
    return ("Todavía estamos preparando preguntas revisadas para estas opciones. Prueba con otra dificultad "
            "u otros objetivos.")


class AnswerRequest(BaseModel):
    slot: int = Field(ge=1, le=30)
    label: Literal["A", "B", "C", "D"]


class PracticeService:
    """Store and job queue, created on first use (the database may be absent when the app is built)."""

    def __init__(self, url_factory: Callable[[], str], runner_factory: Callable[[], SetRunner]):
        self._url_factory, self._runner_factory = url_factory, runner_factory
        self._lock = threading.Lock()
        self._ready: tuple[PracticeStore, JobQueue, QuestionBank] | None = None

    def get(self) -> tuple[PracticeStore, JobQueue, QuestionBank]:
        with self._lock:
            if self._ready is None:
                url = self._url_factory()
                store = PracticeStore(url)
                store.fail_interrupted()  # jobs of a previous process cannot finish
                self._ready = (store, JobQueue(store, self._runner_factory()), QuestionBank(url))
            return self._ready


def message_es(session: dict[str, Any], available: int) -> str:
    status = session["status"]
    if status in ("queued", "running") and session.get("bank_count"):
        return (f"Generando preguntas adicionales. {session['bank_count']} de {session['slots_total']} preguntas "
                "ya están listas del banco de preguntas.")
    if status in STATUS_ES:
        return STATUS_ES[status]
    reason = STOP_ES.get(session["stop_reason"] or "", STOP_ES["internal_error"])
    if status == "partial":  # historical sessions only (T074: new practices are complete or failed)
        return f"{reason} Se prepararon {available} de {session['slots_total']} preguntas; puede practicar con ellas."
    return f"{reason} No se pudo preparar la práctica completa. Intente de nuevo más tarde."


def retry_request(session: dict[str, Any]) -> dict[str, Any] | None:
    """T074: what "Intentar de nuevo" sends for a failed practice: the same subject, scope, objectives, difficulty
    and size. The client adds a fresh client_request_id, so the retry is a new session under the same gates."""
    if session["status"] != "failed" or session.get("cancelled_at") is not None:
        return None
    config = session.get("config") or {}
    out = {"subject": config.get("subject", session["subject"]), "scope": config.get("scope"),
           "objective_codes": list(config.get("objective_codes") or []),
           "difficulty": config.get("difficulty"), "question_count": config.get("question_count")}
    if config.get("source") == "bank_only" or config.get("generation") == "whole_session":
        out["source"] = "bank_only"  # T059: a generate-on-shortage practice started as a bank-only request
    return out if all(out[k] is not None for k in ("scope", "difficulty", "question_count")) else None


def question_view(row: dict[str, Any], reported: frozenset[int] | set[int] = frozenset()) -> dict[str, Any]:
    item = row["item"]
    view = {"slot": row["slot"], "objective_code": row["objective_code"], "stimulus": item["stimulus"],
            "stem": item["stem"], "options": [{"label": o["label"], "text": o["text"]} for o in item["options"]],
            "answered": row["chosen_label"] is not None, "reported": row["slot"] in reported}
    if view["answered"]:
        view.update(feedback(row, row["chosen_label"], row["is_correct"]))
    return view


def feedback(row: dict[str, Any], chosen: str, correct: bool) -> dict[str, Any]:
    return {"chosen_label": chosen, "correct": correct, "correct_label": row["item"]["answer_key"],
            "explanation": row["item"]["explanation"]}


def summary(session: dict[str, Any], rows: list[dict[str, Any]],
            reported: frozenset[int] | set[int] = frozenset()) -> dict[str, Any] | None:
    """The result once every question is answered or skipped. T073 (RCA-009): a question the student reported
    without answering is skipped; it is not scored. A reported question that was answered is scored as usual."""
    if not rows or any(r["chosen_label"] is None and r["slot"] not in reported for r in rows):
        return None
    skipped = sum(1 for r in rows if r["chosen_label"] is None)
    rows = [r for r in rows if r["chosen_label"] is not None]
    texts = {row["workbook_code"]: row.get("text_es", "") for row in session["allocation"]}
    objectives: dict[str, dict[str, Any]] = {}
    for r in rows:
        objective = objectives.setdefault(r["objective_code"], {
            "code": r["objective_code"], "text_es": texts.get(r["objective_code"], ""), "evidences": {}})
        evidence = objective["evidences"].setdefault(r["evidence_id"], {
            "id": r["evidence_id"], "text_es": r["item"]["source_refs"][0]["excerpt"], "correct": 0, "total": 0})
        evidence["total"] += 1
        evidence["correct"] += int(r["is_correct"])
    correct = sum(1 for r in rows if r["is_correct"])
    return {
        "answered": len(rows), "correct": correct, "incorrect": len(rows) - correct, "skipped": skipped,
        "percentage": round(100 * correct / len(rows)) if rows else None,
        "objectives": [{**o, "evidences": list(o["evidences"].values())} for o in objectives.values()],
    }


def build_practice_router(catalog_dependency: Callable, baseline: str, service: PracticeService,
                          api_error: type[Exception], selection_message: Callable[[Any, str], str],
                          bank_only_enabled: dict[str, tuple[int, ...]] | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/practice", tags=["practice"])

    def load(session_id: str) -> tuple[PracticeStore, dict[str, Any]]:
        store = service.get()[0]
        session = store.get(session_id)
        if session is None:
            raise api_error(404, "session_not_found", "No encontramos esta práctica. Configure una nueva.")
        return store, session

    def reported_slots(session_id: str, rows: list[dict[str, Any]]) -> set[int]:
        return question_reports.reported_slots(service.get()[2].url, session_id) if rows else set()

    def view(store: PracticeStore, session: dict[str, Any]) -> dict[str, Any]:
        rows = store.items(session["session_id"]) if session["status"] in ("complete", "partial") else []
        reported = reported_slots(session["session_id"], rows)
        texts = {row["workbook_code"]: row.get("text_es", "") for row in session["allocation"]}
        return {
            "session_id": session["session_id"],
            "status": session["status"],
            "cancelled": session.get("cancelled_at") is not None,
            "stop_reason": session["stop_reason"],
            "message_es": message_es(session, len(rows)),
            "subject": session["subject"],
            "difficulty": session["config"]["difficulty"],
            "slots_total": session["slots_total"],
            "slots_done": session["slots_done"],
            "composition": {"bank": session.get("bank_count", 0),
                            "generated": sum(1 for r in rows if r.get("source") == "generated")},
            "objectives": [{"code": row["workbook_code"], "text_es": texts[row["workbook_code"]],
                            "questions": row["questions"]} for row in session["allocation"]],
            "questions": [question_view(r, reported) for r in rows],
            "summary": summary(session, rows, reported),
            "retry": retry_request(session),
        }

    @router.post("/availability")
    def availability(request: AvailabilityRequest, conn: psycopg.Connection = Depends(catalog_dependency)) -> dict:
        """T063 (RCA-006): the sizes this exact choice can start now. Bank sizes come from the real composer;
        5 stays offered because a size-5 shortage generates the practice (T059). Nothing is created or called."""
        sizes = (bank_only_enabled or {}).get(request.subject)
        if sizes is None:
            return {"bank_only": False, "question_counts": [5], "bank_counts": []}
        if request.scope is not PracticeScope.SUBJECT_SIMULATION and not request.objective_codes:
            return {"bank_only": True, "question_counts": [5] if 5 in sizes else [], "bank_counts": []}
        try:
            selection = select_objectives(conn, baseline, request.scope, request.subject,
                                          request.objective_codes or None)
        except SelectionError as exc:
            raise api_error(422, "invalid_selection", selection_message(request.scope, str(exc))) from exc
        _, _, bank = service.get()
        with bank.connect() as db:
            composer = BankComposer(bank, conn, baseline, request.subject, selection.objectives,
                                    request.difficulty, db)
            ready = composer.available_sizes(sizes)
        counts = sorted(set(ready) | ({5} & set(sizes)))
        return {"bank_only": True, "question_counts": counts, "bank_counts": ready}

    @router.post("/sessions", status_code=202)
    def create_session(request: SessionRequest, conn: psycopg.Connection = Depends(catalog_dependency)) -> dict:
        if request.scope is not PracticeScope.SUBJECT_SIMULATION and not request.objective_codes:
            raise api_error(422, "no_objectives", "Seleccione al menos un objetivo.")
        try:
            selection = select_objectives(conn, baseline, request.scope, request.subject,
                                          request.objective_codes or None)
        except SelectionError as exc:
            raise api_error(422, "invalid_selection", selection_message(request.scope, str(exc))) from exc
        if request.source == "bank_only":
            sizes = (bank_only_enabled or {}).get(request.subject)
            if sizes is None:  # T049/T057: off for this subject, enforced here and not only in the UI
                raise api_error(422, "bank_only_disabled", "Por ahora las prácticas tienen 5 preguntas.")
            if request.question_count not in sizes:
                raise api_error(422, "invalid_question_count",
                                f"Por ahora las prácticas tienen {', '.join(map(str, sizes))} preguntas.")
            try:
                return create_bank_only(request, selection, conn)
            except Shortage as exc:
                if request.question_count != 5:  # generation only makes 5-question practices
                    raise api_error(409, "insufficient_inventory", shortage_message(exc.requested, exc.largest),
                                    {"requested": exc.requested, "largest_available": exc.largest}) from exc
                # T059: bank-first, generate-on-shortage. The whole practice is generated (no bank items), with
                # the same subject, objectives and difficulty; it ends complete or failed, never partial.
                return create_generated(request, selection, conn, whole_session=True)
        if request.question_count != 5:
            raise api_error(422, "invalid_question_count",
                            "Las prácticas con generación de preguntas tienen 5 preguntas.")
        return create_generated(request, selection, conn)

    def create_generated(request: SessionRequest, selection: Any, conn: psycopg.Connection,
                         whole_session: bool = False) -> dict:
        plan = allocate(selection.objectives, request.question_count, request.difficulty)
        texts = {o["workbook_code"]: o["text_es"] for o in selection.objectives}
        for row in plan["allocation"]:
            row["text_es"] = texts[row["workbook_code"]]
        config = request.model_dump(mode="json", exclude={"client_request_id", "browser_token", "source"})
        if whole_session:
            config["generation"] = "whole_session"
        browser_hash = (hashlib.sha256(request.browser_token.encode("ascii")).hexdigest()
                        if request.browser_token else None)
        store, queue, bank = service.get()
        session, created = store.create_or_get(request.client_request_id, baseline, config, plan["allocation"],
                                               browser_hash)
        if created and whole_session:
            queue.submit(session["session_id"])
        elif created:
            # Fill slots from the validated bank first; generate only what is missing (ADR-014).
            picks = bank.compose(conn, baseline, request.subject, plan["allocation"], browser_hash)
            complete = len(picks) == session["slots_total"]
            session = store.add_bank_items(session["session_id"], list(picks.values()), complete)
            if not complete:
                queue.submit(session["session_id"])
        return {**view(store, session), "created": created}

    def create_bank_only(request: SessionRequest, selection: Any, conn: psycopg.Connection) -> dict:
        """A complete practice from the bank (no LLM call, no job, ADR-035); Shortage: nothing created."""
        store, _, bank = service.get()
        existing = store.by_request(request.client_request_id)
        if existing is not None:
            return {**view(store, existing), "created": False}
        with bank.connect() as db:
            composer = BankComposer(bank, conn, baseline, request.subject, selection.objectives,
                                    request.difficulty, db)
            allocation, picks = composer.compose_or_shortage(request.question_count)
        texts = {o["workbook_code"]: o["text_es"] for o in selection.objectives}
        for row in allocation:
            row["text_es"] = texts[row["workbook_code"]]
        config = request.model_dump(mode="json", exclude={"client_request_id", "browser_token"})
        browser_hash = (hashlib.sha256(request.browser_token.encode("ascii")).hexdigest()
                        if request.browser_token else None)
        session, created = store.create_or_get(request.client_request_id, baseline, config, allocation, browser_hash)
        if created:
            session = store.add_bank_items(session["session_id"], picks, True)
        return {**view(store, session), "created": created}

    @router.get("/sessions/{session_id}")
    def get_session(session_id: str = SESSION_ID) -> dict:
        store, session = load(session_id)
        return view(store, session)

    @router.post("/sessions/{session_id}/answers")
    def answer(request: AnswerRequest, session_id: str = SESSION_ID) -> dict:
        store, session = load(session_id)
        if session["status"] not in ("complete", "partial"):
            raise api_error(409, "not_ready", "La práctica todavía no está lista.")
        if session.get("cancelled_at") is not None:
            raise api_error(409, "cancelled", "Esta práctica fue cancelada; configure una nueva.")
        rows = store.items(session_id)
        row = next((r for r in rows if r["slot"] == request.slot), None)
        if row is None:
            raise api_error(404, "question_not_found", "Esa pregunta no existe en esta práctica.")
        stored, first = store.answer(session_id, request.slot, request.label,
                                     request.label == row["item"]["answer_key"])
        row = {**row, "chosen_label": stored["chosen_label"], "is_correct": stored["is_correct"]}
        rows = [row if r["slot"] == request.slot else r for r in rows]
        return {"slot": request.slot, **feedback(row, stored["chosen_label"], stored["is_correct"]),
                "already_answered": not first, "summary": summary(session, rows, reported_slots(session_id, rows))}

    @router.post("/sessions/{session_id}/reports")
    def report(request: ReportRequest, session_id: str = SESSION_ID) -> dict:
        """T072 (ADR-038): the student reports a question of this practice. It is held from new practices until the
        tutor resolves it; this practice, its answers and its score are unchanged. No answer key is returned."""
        store, session = load(session_id)  # 404 for an unknown session
        if session["status"] not in ("complete", "partial"):  # T074: a failed practice exposes no question
            raise api_error(409, "not_ready", "La práctica todavía no está lista.")
        bank = service.get()[2]
        try:
            out = question_reports.create(bank.url, session_id, request.slot, request.reason, request.comment)
        except question_reports.NotFound:
            raise api_error(404, "question_not_found", "Esa pregunta no existe en esta práctica.") from None
        except question_reports.NotReportable:
            raise api_error(422, "not_reportable", "Esta pregunta no se puede reportar.") from None
        except question_reports.CapReached:
            raise api_error(429, "report_limit", "Ya recibimos muchos reportes hoy. Intentá de nuevo mañana.") from None
        except question_reports.ReportError:
            raise api_error(422, "invalid_report", "El reporte no es válido.") from None
        rows = store.items(session_id)  # T073: the result may now be ready (a reported question is skipped)
        return {"slot": request.slot, "reported": True, "already_reported": out["already_reported"],
                "message_es": "Gracias. Tu tutor revisará esta pregunta.",
                "summary": summary(session, rows, reported_slots(session_id, rows))}

    @router.post("/sessions/{session_id}/cancel")
    def cancel(session_id: str = SESSION_ID) -> dict:
        """Leave a practice early. Idempotent; never starts generation; answers are kept."""
        store, _ = load(session_id)
        outcome = store.cancel(session_id)
        if outcome == "not_ready":
            raise api_error(409, "not_ready", "La práctica todavía no está lista.")
        return {"session_id": session_id, "outcome": outcome,
                "cancelled": outcome in ("cancelled", "already_cancelled")}

    return router
