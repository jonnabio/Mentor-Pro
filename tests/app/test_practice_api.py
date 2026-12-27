"""Student practice sessions API (T010, ADR-013) with an injected set runner (no OpenRouter)."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.generation.practice_set import PracticeSetResult, SlotResult
from app.main import create_app
from app.practice.routes import PracticeService
from app.practice.store import PracticeStore
from conftest import SYNTHETIC

KEYS = "BCDAB"


def fake_item(slot: SlotResult) -> dict:
    return {
        "item_id": f"Q-{slot.evidence_id}-{slot.slot}",
        "stimulus": {"type": "text", "text": f"Situación {slot.slot} en la feria de la escuela."},
        "stem": f"¿Cuál es la respuesta de la pregunta {slot.slot}?",
        "options": [{"label": label, "text": f"Opción {label}{slot.slot}"} for label in "ABCD"],
        "answer_key": KEYS[slot.slot - 1],
        "explanation": f"Explicación secreta {slot.slot}.",
        "distractor_rationales": {},
        "source_refs": [{"record_id": slot.evidence_id, "excerpt": f"Evidencia de {slot.evidence_id}"}],
    }


class FakeRunner:
    """accepted: how many slots succeed; stop_reason for partial/failed; raise_error; gate holds the job."""

    def __init__(self, accepted=None, stop_reason=None, raise_error=False, gate=None):
        self.accepted, self.stop_reason, self.raise_error, self.gate = accepted, stop_reason, raise_error, gate
        self.calls = 0

    def __call__(self, session, on_slot_done):
        self.calls += 1
        if self.gate is not None:
            self.gate.wait(timeout=10)
        if self.raise_error:
            raise RuntimeError("boom")
        slots = [SlotResult(s["slot"], row["workbook_code"], s["evidence_id"], s["evidence_ordinal"],
                            s["difficulty"]) for row in session["allocation"] for s in row["slots"]]
        limit = len(slots) if self.accepted is None else self.accepted
        for index, slot in enumerate(slots):
            if index < limit:
                slot.status, slot.item, slot.request_id = "accepted", fake_item(slot), f"req-{index}"
            else:
                slot.status = "failed"
            on_slot_done(slot)
        complete = limit == len(slots)
        return PracticeSetResult(f"set-{uuid.uuid4().hex[:16]}", session["subject"],
                                 "complete" if complete else "partial", None if complete else self.stop_reason,
                                 slots, [], 1)


def practice_client(synthetic_client, runner, bank_only=None):
    url, schema = synthetic_client.app.state.catalog_target
    return TestClient(create_app(url, schema, SYNTHETIC, practice_runner=runner, bank_only=bank_only))


def request_body(**overrides):
    body = {"subject": "matematicas", "scope": "selected_objectives", "objective_codes": ["M02", "M01"],
            "difficulty": "medium", "question_count": 5, "client_request_id": str(uuid.uuid4())}
    return {**body, **overrides}


def wait_ready(client, session_id, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = client.get(f"/api/practice/sessions/{session_id}").json()
        if data["status"] not in ("queued", "running"):
            return data
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def start(client, **overrides):
    response = client.post("/api/practice/sessions", json=request_body(**overrides))
    assert response.status_code == 202, response.json()
    return response.json()


def test_complete_practice_flow_hides_keys_until_answered(synthetic_client):
    client = practice_client(synthetic_client, FakeRunner())
    created = start(client)
    assert created["created"] is True and created["status"] in ("queued", "running")
    data = wait_ready(client, created["session_id"])
    assert data["status"] == "complete" and data["slots_done"] == 5
    assert [q["slot"] for q in data["questions"]] == [1, 2, 3, 4, 5]
    assert [q["objective_code"] for q in data["questions"]] == ["M01", "M01", "M01", "M02", "M02"]
    raw = json.dumps(data, ensure_ascii=False)
    assert "answer_key" not in raw and "Explicación secreta" not in raw and "correct_label" not in raw
    assert data["summary"] is None

    sid = data["session_id"]
    wrong = client.post(f"/api/practice/sessions/{sid}/answers", json={"slot": 1, "label": "A"}).json()
    assert wrong["correct"] is False and wrong["correct_label"] == "B" and wrong["already_answered"] is False
    assert wrong["explanation"] == "Explicación secreta 1."
    right = client.post(f"/api/practice/sessions/{sid}/answers", json={"slot": 2, "label": "C"}).json()
    assert right["correct"] is True

    # After answering, the revealed feedback survives a refresh, unanswered questions stay hidden.
    data = client.get(f"/api/practice/sessions/{sid}").json()
    assert data["questions"][0]["answered"] and data["questions"][0]["correct_label"] == "B"
    assert "correct_label" not in data["questions"][2] and "explanation" not in data["questions"][2]

    for slot, label in ((3, "D"), (4, "A"), (5, "C")):
        last = client.post(f"/api/practice/sessions/{sid}/answers", json={"slot": slot, "label": label}).json()
    summary = last["summary"]
    assert (summary["answered"], summary["correct"], summary["incorrect"], summary["percentage"]) == (5, 3, 2, 60)
    assert [o["code"] for o in summary["objectives"]] == ["M01", "M02"]
    assert sum(e["total"] for o in summary["objectives"] for e in o["evidences"]) == 5


def test_repeated_submission_keeps_the_first_answer(synthetic_client):
    client = practice_client(synthetic_client, FakeRunner())
    sid = wait_ready(client, start(client)["session_id"])["session_id"]
    first = client.post(f"/api/practice/sessions/{sid}/answers", json={"slot": 1, "label": "A"}).json()
    again = client.post(f"/api/practice/sessions/{sid}/answers", json={"slot": 1, "label": "B"}).json()
    assert first["correct"] is False and first["already_answered"] is False
    assert again["already_answered"] is True and again["chosen_label"] == "A" and again["correct"] is False


def test_duplicate_requests_create_one_job(synthetic_client):
    gate = threading.Event()
    runner = FakeRunner(gate=gate)
    client = practice_client(synthetic_client, runner)
    body = request_body()
    first = client.post("/api/practice/sessions", json=body).json()
    same_request = client.post("/api/practice/sessions", json=body).json()
    same_config = client.post("/api/practice/sessions", json={**body, "client_request_id": str(uuid.uuid4())}).json()
    assert same_request["session_id"] == same_config["session_id"] == first["session_id"]
    assert same_request["created"] is False and same_config["created"] is False
    gate.set()
    wait_ready(client, first["session_id"])
    assert runner.calls == 1
    # Once finished, the same configuration may be generated again.
    assert start(client)["session_id"] != first["session_id"]


def test_parallel_duplicate_clicks_create_one_job(synthetic_client):
    gate = threading.Event()
    runner = FakeRunner(gate=gate)
    client = practice_client(synthetic_client, runner)
    body = request_body(objective_codes=["M03", "M02"])
    results = []
    threads = [threading.Thread(target=lambda: results.append(
        client.post("/api/practice/sessions", json={**body, "client_request_id": str(uuid.uuid4())}).json()))
        for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len({r["session_id"] for r in results}) == 1 and sum(r["created"] for r in results) == 1
    gate.set()
    wait_ready(client, results[0]["session_id"])
    assert runner.calls == 1


SAME_CONFIG = {"subject": "matematicas", "scope": "selected_objectives", "objective_codes": ["M02", "M01"],
               "difficulty": "medium", "question_count": 5}


def assert_unusable(client, data):
    """T074: a failed practice exposes no question, refuses answers and reports, and offers the same retry."""
    sid = data["session_id"]
    assert data["status"] == "failed" and data["questions"] == [] and data["summary"] is None
    assert "No se pudo preparar la práctica completa" in data["message_es"]
    assert data["retry"] == SAME_CONFIG
    answer = client.post(f"/api/practice/sessions/{sid}/answers", json={"slot": 1, "label": "A"})
    assert answer.status_code == 409
    report = client.post(f"/api/practice/sessions/{sid}/reports", json={"slot": 1, "reason": "other"})
    assert report.status_code == 409 and report.json()["error"] == "not_ready"


@pytest.mark.parametrize("runner,reason,text", [
    (FakeRunner(accepted=4), "slot_retries_exhausted", "revisión de calidad"),     # the 4 of 5 in production
    (FakeRunner(accepted=2, stop_reason="daily_budget"), "daily_budget", "límite diario"),
    (FakeRunner(accepted=3, stop_reason="set_call_limit"), "set_call_limit", "límite de solicitudes"),
    (FakeRunner(accepted=1, stop_reason="llm_unavailable"), "llm_unavailable", "no respondió"),
    (FakeRunner(accepted=1, stop_reason="provider_unavailable"), "provider_unavailable", "No hay modelos"),
    (FakeRunner(accepted=0, stop_reason="provider_auth_error"), "provider_auth_error", "administrador"),
    (FakeRunner(accepted=0, stop_reason="provider_discovery_error"), "provider_discovery_error", "consultar"),
    (FakeRunner(accepted=2, stop_reason="provider_rate_limited"), "provider_rate_limited", "saturado"),
], ids=["quality", "budget", "call_limit", "unavailable", "missing", "auth", "discovery", "rate_limited"])
def test_a_short_generation_fails_with_no_usable_questions(synthetic_client, runner, reason, text):
    """T074 (RCA-010): a new practice is complete or failed; a short result is never handed to the student."""
    client = practice_client(synthetic_client, runner)
    data = wait_ready(client, start(client)["session_id"])
    assert data["stop_reason"] == reason and text in data["message_es"]
    assert_unusable(client, data)


@pytest.mark.parametrize("runner,reason,text", [
    (FakeRunner(accepted=0, stop_reason="llm_unavailable"), "llm_unavailable", "no respondió"),
    (FakeRunner(accepted=0, stop_reason="daily_budget"), "daily_budget", "límite diario"),
    (FakeRunner(raise_error=True), "internal_error", "error inesperado"),
])
def test_failed_generation_is_reported(synthetic_client, runner, reason, text):
    client = practice_client(synthetic_client, runner)
    data = wait_ready(client, start(client)["session_id"])
    assert data["stop_reason"] == reason and text in data["message_es"]
    assert_unusable(client, data)


def test_answering_before_ready_and_bad_requests(synthetic_client):
    gate = threading.Event()
    client = practice_client(synthetic_client, FakeRunner(gate=gate))
    sid = start(client)["session_id"]
    assert client.post(f"/api/practice/sessions/{sid}/answers", json={"slot": 1, "label": "A"}).status_code == 409
    gate.set()
    wait_ready(client, sid)
    assert client.post(f"/api/practice/sessions/{sid}/answers", json={"slot": 9, "label": "A"}).status_code == 404
    assert client.post(f"/api/practice/sessions/{sid}/answers", json={"slot": 1, "label": "E"}).status_code == 422
    assert client.get("/api/practice/sessions/" + "0" * 32).status_code == 404
    assert client.get("/api/practice/sessions/not-a-token").status_code == 422


@pytest.mark.parametrize("overrides", [{"question_count": 10}, {"question_count": 7}, {"objective_codes": []},
                                       {"objective_codes": ["M01", "EL01"]}, {"client_request_id": "x"}])
def test_invalid_configurations_are_rejected(synthetic_client, overrides):
    runner = FakeRunner()
    client = practice_client(synthetic_client, runner)
    response = client.post("/api/practice/sessions", json=request_body(**overrides))
    assert response.status_code == 422 and response.json()["message_es"]
    assert runner.calls == 0


def test_server_restart_marks_active_sessions_interrupted(synthetic_client):
    url, _ = synthetic_client.app.state.catalog_target
    store = PracticeStore(url)
    session, created = store.create_or_get(str(uuid.uuid4()), SYNTHETIC,
                                           {"subject": "matematicas", "scope": "single_objective",
                                            "objective_codes": ["Z99"], "difficulty": "easy", "question_count": 5},
                                           [{"workbook_code": "M01", "questions": 5, "slots": []}])
    assert created and session["status"] == "queued"
    PracticeService(lambda: url, lambda: FakeRunner()).get()  # a new server process starts
    after = store.get(session["session_id"])
    assert after["status"] == "failed" and after["stop_reason"] == "interrupted"


# ---------------------------------------------------------------- cancellation

def cancel(client, sid):
    return client.post(f"/api/practice/sessions/{sid}/cancel")


def test_cancel_after_some_answers_keeps_them_and_counts_no_unanswered(synthetic_client):
    runner = FakeRunner()
    client = practice_client(synthetic_client, runner)
    sid = wait_ready(client, start(client)["session_id"])["session_id"]
    client.post(f"/api/practice/sessions/{sid}/answers", json={"slot": 1, "label": "B"})  # correct
    client.post(f"/api/practice/sessions/{sid}/answers", json={"slot": 2, "label": "A"})  # wrong
    first = cancel(client, sid).json()
    again = cancel(client, sid).json()
    assert first["outcome"] == "cancelled" and again["outcome"] == "already_cancelled" and again["cancelled"]
    data = client.get(f"/api/practice/sessions/{sid}").json()
    assert data["cancelled"] is True and data["status"] == "complete"          # generation status kept
    assert [q["answered"] for q in data["questions"]] == [True, True, False, False, False]
    assert data["summary"] is None                                             # unanswered are not wrong
    late = client.post(f"/api/practice/sessions/{sid}/answers", json={"slot": 3, "label": "D"})
    assert late.status_code == 409 and late.json()["error"] == "cancelled"
    assert runner.calls == 1                                                   # no new generation


def historical_partial(synthetic_client, client, kept=2):
    """A partial session as stored before T074 (kept of 5 questions, daily budget). New practices can't end
    partial any more, so a complete one is turned into the stored historical shape."""
    sid = wait_ready(client, start(client)["session_id"])["session_id"]
    url, _ = synthetic_client.app.state.catalog_target
    with psycopg.connect(url, autocommit=True) as conn:  # synthetic test database only
        conn.execute("DELETE FROM practice.item WHERE session_id = %s AND slot > %s", (sid, kept))
        conn.execute("UPDATE practice.session SET status = 'partial', stop_reason = 'daily_budget' "
                     "WHERE session_id = %s", (sid,))
    return sid


def test_historical_partial_sessions_stay_readable_and_answerable(synthetic_client):
    """T074: stored partial sessions are not rewritten; they keep their notice, answers and scoring."""
    client = practice_client(synthetic_client, FakeRunner())
    sid = historical_partial(synthetic_client, client)
    data = client.get(f"/api/practice/sessions/{sid}").json()
    assert data["status"] == "partial" and len(data["questions"]) == 2 and data["retry"] is None
    assert "2 de 5" in data["message_es"] and "puede practicar con ellas" in data["message_es"]
    first = client.post(f"/api/practice/sessions/{sid}/answers", json={"slot": 1, "label": "A"}).json()
    assert first["summary"] is None
    last = client.post(f"/api/practice/sessions/{sid}/answers", json={"slot": 2, "label": "B"}).json()
    assert last["summary"]["answered"] == 2 and last["summary"]["skipped"] == 0
    assert client.get(f"/api/practice/sessions/{sid}").json()["summary"] == last["summary"]


def test_retry_starts_a_new_session_with_the_same_configuration(synthetic_client):
    runner = FakeRunner(accepted=3, stop_reason="daily_budget")
    client = practice_client(synthetic_client, runner)
    failed = wait_ready(client, start(client)["session_id"])
    again = client.post("/api/practice/sessions", json={**failed["retry"],
                                                       "client_request_id": failed["session_id"][:8]})
    assert again.status_code == 202 and again.json()["session_id"] != failed["session_id"]
    retried = wait_ready(client, again.json()["session_id"])
    assert runner.calls == 2                                                    # same job path, same gates
    assert retried["status"] == "failed" and retried["retry"] == failed["retry"]
    repeat = client.post("/api/practice/sessions", json={**failed["retry"],
                                                        "client_request_id": failed["session_id"][:8]})
    assert repeat.json()["session_id"] == retried["session_id"] and repeat.json()["created"] is False
    assert runner.calls == 2                                                    # a repeated retry creates nothing
    runner.accepted = None                                                      # the provider recovers
    ok = wait_ready(client, start(client, client_request_id=str(uuid.uuid4()))["session_id"])
    assert ok["status"] == "complete" and len(ok["questions"]) == 5 and ok["retry"] is None


def test_cancel_before_any_answer_and_from_a_partial_practice(synthetic_client):
    client = practice_client(synthetic_client, FakeRunner())
    sid = historical_partial(synthetic_client, client)
    assert cancel(client, sid).json()["outcome"] == "cancelled"
    data = client.get(f"/api/practice/sessions/{sid}").json()
    assert data["status"] == "partial" and data["cancelled"] and not any(q["answered"] for q in data["questions"])


def test_cancel_after_the_final_answer_is_graceful(synthetic_client):
    client = practice_client(synthetic_client, FakeRunner())
    sid = historical_partial(synthetic_client, client, kept=1)                 # T074: only stored sessions
    client.post(f"/api/practice/sessions/{sid}/answers", json={"slot": 1, "label": "B"})
    result = cancel(client, sid).json()
    assert result == {"session_id": sid, "outcome": "finished", "cancelled": False}
    data = client.get(f"/api/practice/sessions/{sid}").json()
    assert data["cancelled"] is False and data["summary"]["answered"] == 1


def test_cancel_is_refused_while_generating_and_for_unknown_sessions(synthetic_client):
    gate = threading.Event()
    client = practice_client(synthetic_client, FakeRunner(gate=gate))
    sid = start(client)["session_id"]
    assert cancel(client, sid).status_code == 409
    gate.set()
    wait_ready(client, sid)
    assert cancel(client, "0" * 32).status_code == 404


def test_parallel_cancellations_cancel_once(synthetic_client):
    client = practice_client(synthetic_client, FakeRunner())
    sid = wait_ready(client, start(client)["session_id"])["session_id"]
    outcomes = []
    threads = [threading.Thread(target=lambda: outcomes.append(cancel(client, sid).json()["outcome"]))
               for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes) == ["already_cancelled"] * 4 + ["cancelled"]


@pytest.mark.skipif(not os.environ.get("MENTOR_PRO_BROWSER"), reason="set MENTOR_PRO_BROWSER=1")
def test_retry_from_the_failure_screen_in_the_browser(synthetic_client):
    """T074: the failure screen offers "Intentar de nuevo"; it starts a new practice with the same choices."""
    import socket

    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    runner = FakeRunner(accepted=4)                                             # 4 of 5: the production failure
    client = practice_client(synthetic_client, runner)
    failed = wait_ready(client, start(client)["session_id"])
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(client.app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    while not srv.started:
        time.sleep(0.05)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.add_init_script(f"sessionStorage.setItem('mentorpro.session', '{failed['session_id']}')")
            page.goto(f"http://127.0.0.1:{port}/")
            expect(page.locator("#progress-title")).to_have_text("No se pudo preparar la práctica")
            expect(page.locator("#progress-error")).to_contain_text("No se pudo preparar la práctica completa")
            expect(page.locator("#quiz-view")).to_be_hidden()                   # nothing to answer
            expect(page.locator("#progress-retry")).to_be_visible()
            runner.accepted = None                                              # the provider recovers
            page.click("#progress-retry")
            expect(page.locator("#quiz-position")).to_have_text("Pregunta 1 de 5")
            new_sid = page.evaluate("state.session.session_id")
            browser.close()
        assert new_sid != failed["session_id"] and runner.calls == 2
        retried = client.get(f"/api/practice/sessions/{new_sid}").json()
        assert retried["status"] == "complete" and len(retried["questions"]) == 5
        assert (retried["subject"], retried["difficulty"], retried["slots_total"]) == ("matematicas", "medium", 5)
        assert [o["code"] for o in retried["objectives"]] == [o["code"] for o in failed["objectives"]]
    finally:
        srv.should_exit = True
        thread.join(timeout=10)
