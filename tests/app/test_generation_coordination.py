"""RCA-011. All chat transports mocked, separate PostgreSQL database per integration test."""

import json
import logging
import multiprocessing
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import psycopg
import pytest

from app.llm.cooldown import ModelCooldown
from app.llm.router import route
from app.llm.usage import MemoryUsageStore, PENDING, UsageStore
from test_openrouter import FakeOpenRouter, MSG, completion, make
from test_paid_migration_and_exposure import fresh_db  # noqa: F401

BIG = "acme/big:free"
SMALL = "acme/small:free"


def ask(client, store, cooldown, models=(BIG,), source="set-a"):
    return route(client, store, MSG, "generation", models=models, question_generation=True,
                 cooldown=cooldown, max_tokens=4000, truncation_retry=True, practice_set_id=source)


@pytest.mark.parametrize("old,new", [(404, 200), (200, 404), (429, 200), (200, 429)])
@pytest.mark.parametrize("older_first", [True, False])
def test_latest_admitted_outcome_wins(old, new, older_first):
    entered = [Event(), Event()]
    release = [Event(), Event()]
    cooldown, store = ModelCooldown(), MemoryUsageStore()

    def worker(i, code):
        class Held(FakeOpenRouter):
            def __call__(self, request):
                if request.url.path.endswith("/chat/completions"):
                    entered[i].set()
                    assert release[i].wait(5)
                return super().__call__(request)
        with make(Held({BIG: [(code, completion(BIG), {})]}), max_retries=0)[0] as client:
            return ask(client, store, cooldown)

    with ThreadPoolExecutor(2) as pool:
        jobs = []
        for index, code in enumerate((old, new)):
            jobs.append(pool.submit(worker, index, code))
            assert entered[index].wait(5)
        for i in ((0, 1) if older_first else (1, 0)):
            release[i].set()
            jobs[i].result(timeout=5)
    fake = FakeOpenRouter()
    with make(fake)[0] as client:
        assert ask(client, store, cooldown, (BIG, SMALL)).status == "ok"
    assert fake.chat_models() == [BIG if new == 200 else SMALL]


def test_model_scope_does_not_hide_another_endpoint():
    cooldown, store = ModelCooldown(), MemoryUsageStore()
    with make(FakeOpenRouter({BIG: [(404, {}, {})]}))[0] as client:
        assert ask(client, store, cooldown).status == "endpoints_unavailable"
    with make(FakeOpenRouter(), base_url="https://alternate.invalid/api/v1")[0] as client:
        assert ask(client, store, cooldown).status == "ok"


def test_truncation_without_visible_output_and_private_diagnostics(caplog):
    now = [100.0]
    cooldown = ModelCooldown(lambda: now[0])
    payload = completion(BIG, content="", tokens=(991, 4000))
    payload["choices"][0].update(finish_reason="length")
    payload["choices"][0]["message"]["reasoning"] = "NEVER_LOG"
    payload["usage"]["completion_tokens_details"] = {"reasoning_tokens": 4000}
    fake = FakeOpenRouter({BIG: [(200, payload, {}), (200, completion(BIG, content="NEVER_LOG"), {})]})
    store = MemoryUsageStore()
    with make(fake)[0] as client, caplog.at_level(logging.INFO, logger="uvicorn.error.mentor_pro.generation"):
        assert ask(client, store, cooldown, source="seed-x").status == "endpoints_unavailable"
        assert ask(client, store, cooldown, (BIG, SMALL)).status == "ok"
        now[0] += 300
        assert ask(client, store, cooldown).status == "ok"
    assert fake.chat_models() == [BIG, SMALL, BIG]
    assert "NEVER_LOG" not in caplog.text and MSG[0]["content"] not in caplog.text
    rows = [json.loads(r.message.split(" ", 1)[1]) for r in caplog.records
            if r.message.startswith("generation_attempt ")]
    a, b, _ = rows
    assert (a["source"], a["reasoning"], a["visible_chars"], a["finish"]) == ("background", 4000, 0, "length")
    assert (a["http"], a["input"], a["output"], a["charged_requests"]) == (200, 991, 4000, 1)
    assert b["fallback"] and b["reasoning"] is None and b["finish"] is None and b["source"] == "interactive"


def _contender(url, barrier, queue, source, results_ready):
    store = UsageStore(url)

    class Remote(FakeOpenRouter):
        def __call__(self, request):
            if request.url.path.endswith("/chat/completions"):
                # No worker can finish its chat until all three admissions have been decided.
                results_ready.wait(timeout=20)
                with psycopg.connect(url) as db:
                    db.execute("SET LOCAL lock_timeout = '2s'")
                    db.execute("SELECT pg_advisory_xact_lock(4047, -11)")
                    assert db.execute("SELECT count(*) FROM llm.usage_record WHERE error_kind=%s",
                                      (PENDING,)).fetchone()[0] == 1
            return super().__call__(request)

    fake = Remote()
    with make(fake, max_requests_per_day=1)[0] as client:
        barrier.wait(timeout=20)
        result = ask(client, store, ModelCooldown(), source=source)
        if not fake.chat_models():
            results_ready.wait(timeout=20)
        queue.put((result.status, len(fake.chat_models())))


def test_only_one_process_reserves_last_call(fresh_db, monkeypatch):
    store = UsageStore(fresh_db)
    # Spawned interpreters must resolve the app conftest before curriculum fixtures.
    monkeypatch.syspath_prepend(str(Path(__file__).parent))
    ctx = multiprocessing.get_context("spawn")
    barrier, queue = ctx.Barrier(3), ctx.Queue()
    results_ready = ctx.Barrier(3)
    processes = [ctx.Process(target=_contender, args=(fresh_db, barrier, queue, source, results_ready))
                 for source in ("seed-a", "set-b", "set-c")]
    for p in processes:
        p.start()
    for p in processes:
        p.join(35)
        assert p.exitcode == 0
    assert sorted(queue.get(timeout=3) for _ in processes) == [("budget_blocked", 0)] * 2 + [("ok", 1)]
    assert store.today()["requests"] == 1


def test_ambiguous_failure_counts_until_utc_reset(fresh_db):
    class Interrupted(FakeOpenRouter):
        def __call__(self, request):
            if request.url.path.endswith("/chat/completions"):
                raise RuntimeError("interrupted after admission")
            return super().__call__(request)

    with make(Interrupted(), max_requests_per_day=1)[0] as client, pytest.raises(RuntimeError, match="interrupted"):
        ask(client, UsageStore(fresh_db), ModelCooldown())
    store = UsageStore(fresh_db)
    with make(FakeOpenRouter(), max_requests_per_day=1)[0] as client:
        assert ask(client, store, ModelCooldown()).status == "budget_blocked"
        with psycopg.connect(fresh_db) as conn:
            conn.execute("UPDATE llm.usage_record SET started_at=now()-interval '1 day' WHERE error_kind=%s",
                         (PENDING,))
        assert ask(client, store, ModelCooldown()).status == "ok"
        assert store.today()["requests"] == 1


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_retry_fallback_ledger(fresh_db, limit):
    fake = FakeOpenRouter({BIG: [(502, {}, {})]})
    store = UsageStore(fresh_db)
    with make(fake, max_requests_per_day=limit, max_retries=1)[0] as client:
        result = ask(client, store, ModelCooldown(), (BIG, SMALL))
    assert result.status == ("ok" if limit == 3 else "budget_blocked")
    assert fake.chat_models() == [BIG, BIG, SMALL][:limit]
    assert store.today()["requests"] == limit
    with psycopg.connect(fresh_db) as conn:
        assert conn.execute("SELECT count(*) FROM llm.usage_record WHERE error_kind=%s", (PENDING,)).fetchone()[0] == 0


@pytest.mark.parametrize("metadata,off,expected", [
    ({"mandatory": True}, True, None),
    ({"mandatory": False}, True, {"enabled": False}),
    ({"mandatory": False}, False, None),
    ({"mandatory": True, "supported_efforts": ["low", "high"]}, False, {"effort": "low"}),
    ({"mandatory": True, "supported_efforts": ["high"]}, False, None),
])
def test_catalog_controls_are_exact_and_question_only(monkeypatch, metadata, off, expected):
    import copy
    import test_openrouter as mocks

    listing = copy.deepcopy(mocks.MODELS)
    model = next(m for m in listing["data"] if m["id"] == BIG)
    model.update(reasoning=metadata, supported_parameters=["reasoning"])
    monkeypatch.setattr(mocks, "MODELS", listing)
    fake = FakeOpenRouter()
    with make(fake, question_generation_models=(BIG,), question_reasoning_off=(BIG,) if off else (),
              generation_reasoning_effort="" if off else "low")[0] as client:
        client.settings.validate()
        assert ask(client, MemoryUsageStore(), ModelCooldown()).status == "ok"
        route(client, MemoryUsageStore(), MSG, "review", models=(BIG,))
        route(client, MemoryUsageStore(), MSG, "generation", models=(SMALL,), question_generation=True)
    assert mocks.sent(fake) == [(BIG, expected), (BIG, None), (SMALL, None)]


def test_independent_gates_share_memory_ledger_while_first_request_is_in_flight():
    entered, release = Event(), Event()
    store = MemoryUsageStore()

    class Held(FakeOpenRouter):
        def __call__(self, request):
            if request.url.path.endswith("/chat/completions"):
                entered.set()
                assert release.wait(5)
            return super().__call__(request)

    fake = FakeOpenRouter()
    with make(Held(), max_requests_per_day=1)[0] as first, make(fake, max_requests_per_day=1)[0] as second:
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(ask, first, store, ModelCooldown())
            try:
                assert entered.wait(5)
                assert ask(second, store, ModelCooldown()).status == "budget_blocked"
                assert not fake.chat_models()
            finally:
                release.set()
            assert job.result().status == "ok"
    assert store.today()["requests"] == 1


def test_budget_refusal_does_not_consume_a_second_request_or_show_as_retry(caplog):
    fake = FakeOpenRouter({BIG: [(502, {}, {})]})
    with make(fake, max_requests_per_day=1)[0] as client, caplog.at_level(
            logging.INFO, logger="uvicorn.error.mentor_pro.generation"):
        result = ask(client, MemoryUsageStore(), ModelCooldown())
    rows = [json.loads(r.message.split(" ", 1)[1]) for r in caplog.records
            if r.message.startswith("generation_attempt ")]
    assert result.status == "budget_blocked"
    assert [(r["attempt"], r["http"], r["charged_requests"]) for r in rows] == [(1, 502, 1), (2, None, 0)]
    assert rows[0]["reasoning"] is None and rows[0]["visible_chars"] is None


def test_zero_reasoning_is_not_missing(caplog):
    payload = completion(BIG)
    payload["usage"]["completion_tokens_details"] = {"reasoning_tokens": 0}
    payload["provider"] = "Bearer NEVER_LOG"
    fake = FakeOpenRouter({BIG: [(200, payload, {})]})
    with make(fake)[0] as client, caplog.at_level(logging.INFO, logger="uvicorn.error.mentor_pro.generation"):
        assert ask(client, MemoryUsageStore(), ModelCooldown()).status == "ok"
    assert "NEVER_LOG" not in caplog.text
    assert '"reasoning": 0' in caplog.text
