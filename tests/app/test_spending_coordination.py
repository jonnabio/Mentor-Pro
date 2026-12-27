"""RCA-011 monetary admission. Synthetic PostgreSQL and MockTransport only."""

import json
import logging
import multiprocessing
from pathlib import Path
from datetime import datetime, timezone

import psycopg
import pytest

from app.llm import migrations, paid
from app.llm.router import route
from app.llm.usage import PENDING, UsageStore
from test_openrouter import MSG, completion
from test_paid_approval import Billing, PAID, grant_for, make
from test_paid_migration_and_exposure import fresh_db, row  # noqa: F401


def prepared(url, client, ceiling=0.10):
    migrations.apply(url)
    usage = UsageStore(url)
    for purpose in paid.WORKFLOW:
        usage.add(row(purpose=purpose, tokens_in=1000, tokens_out=400, started_at=datetime.now(timezone.utc)))
    grant, auth = grant_for(client, usage, ceiling=ceiling, store=paid.AuthorizationStore(url))
    return usage, grant, auth


def send(client, usage, grant):
    # An unlisted free candidate leaves only the explicitly approved mock fallback.
    return route(client, usage, MSG, "generation", max_tokens=4000, models=("missing:free",),
                 practice_set_id="seed-synthetic", subject="matematicas", objective_code="M09",
                 question_generation=True, paid=grant)


def contender(url, auth_id, pricing, inputs, barrier, admitted, answers, daily):
    usage = UsageStore(url)
    auth = paid.AuthorizationStore(url)
    grant = paid.PaidGrant(auth, auth_id, PAID, pricing, inputs, daily, lambda: usage.today()["paid_exposure_usd"])

    class Waiting(Billing):
        def __call__(self, request):
            if request.url.path.endswith("/chat/completions"):
                # All other gates must finish admission while the winner is still awaiting its response.
                admitted.wait(timeout=30)
                with psycopg.connect(url) as db:
                    db.execute("SET LOCAL lock_timeout = '2s'")
                    db.execute("SELECT pg_advisory_xact_lock(4047, -11)")
                    db.execute("SELECT 1 FROM llm.paid_authorization WHERE authorization_id=%s FOR UPDATE", (auth_id,))
                    assert db.execute("SELECT count(*) FROM llm.usage_record WHERE error_kind=%s",
                                      (PENDING,)).fetchone()[0] == 1
            return super().__call__(request)

    fake = Waiting({PAID: [(200, completion(PAID, cost=0.01), {})]})
    with make(fake, max_usd_per_day=daily) as client:
        barrier.wait(timeout=30)
        result = send(client, usage, grant)
        if not fake.chat_models():
            admitted.wait(timeout=30)
        answers.put((result.status, len(fake.chat_models())))


@pytest.mark.parametrize("daily,ceiling,prior", [(0.15, 0.15, 0.07), (1.0, 0.10, 0.0)])
def test_processes_cannot_overspend_daily_or_operation_ceiling(fresh_db, daily, ceiling, prior, monkeypatch):
    with make(Billing(), max_usd_per_day=daily) as client:
        usage, grant, auth = prepared(fresh_db, client, ceiling)
    if prior:
        usage.add(row(tier="paid", status="error", cost_usd=None, liability_usd=prior,
                      cost_source="missing", started_at=datetime.now(timezone.utc)))
    # Spawned interpreters must resolve the app conftest before curriculum fixtures.
    monkeypatch.syspath_prepend(str(Path(__file__).parent))
    ctx = multiprocessing.get_context("spawn")
    barrier, admitted, answers = ctx.Barrier(3), ctx.Barrier(3), ctx.Queue()
    jobs = [ctx.Process(target=contender, args=(fresh_db, grant.authorization_id, grant.pricing,
                                               grant.input_max, barrier, admitted, answers, daily)) for _ in range(3)]
    for job in jobs:
        job.start()
    for job in jobs:
        job.join(60)
        assert job.exitcode == 0
    outcomes = sorted(answers.get(timeout=3) for _ in jobs)
    if prior:
        assert outcomes == [("budget_blocked", 0)] * 3
    else:
        assert outcomes == [("budget_blocked", 0)] * 2 + [("ok", 1)]
    end = auth.get(grant.authorization_id)
    assert end["reserved_usd"] == 0
    assert end["spent_usd"] == pytest.approx(0.01 if not prior else 0.0)
    assert usage.today()["paid_exposure_usd"] == pytest.approx(prior + (0.01 if not prior else 0.0))


def test_ledger_write_failure_rolls_back_authorization_before_send(fresh_db, monkeypatch):
    fake = Billing()
    with make(fake) as client:
        usage, grant, auth = prepared(fresh_db, client)

        def fail(conn, record):
            raise RuntimeError("synthetic insert failure")

        monkeypatch.setattr(usage, "_insert", fail)
        with pytest.raises(RuntimeError, match="synthetic insert failure"):
            send(client, usage, grant)
        assert not fake.chat_models()
        assert auth.get(grant.authorization_id)["reserved_usd"] == 0
        assert grant.calls == 0 and usage.today()["paid_exposure_usd"] == 0


def test_retry_reserves_again_and_replaces_only_known_cost(fresh_db, caplog):
    fake = Billing({PAID: [(502, {}, {}), (200, completion(PAID, cost=0.005), {})]})
    with make(fake, max_retries=1) as client, caplog.at_level(logging.INFO, logger="uvicorn.error.mentor_pro.generation"):
        usage, grant, auth = prepared(fresh_db, client, 0.2)
        assert send(client, usage, grant).status == "budget_blocked"
    assert fake.chat_models() == [PAID]
    assert usage.today()["paid_exposure_usd"] == pytest.approx(0.06375)
    state = auth.get(grant.authorization_id)
    assert state["spent_usd"] == pytest.approx(0.06375) and state["reserved_usd"] == 0
    assert state["unknown_cost_calls"] == 1
    events = [json.loads(r.message.split(" ", 1)[1]) for r in caplog.records
              if r.message.startswith("generation_attempt ")]
    assert [(e["http"], e["cost_usd"], e["attempt"]) for e in events if e["http"] is not None] == [
        (502, None, 1)]
    sent = next(e for e in events if e["http"] == 502)
    assert sent["liability_usd"] == pytest.approx(0.06375)
    assert sent["purpose"] == "generation" and sent["source"] == "background"
    assert grant.authorization_id not in caplog.text


def test_unknown_success_stops_paid_even_when_headroom_remains(fresh_db):
    fake = Billing({PAID: [(200, completion(PAID, cost=None, gen_id=None), {})]})
    with make(fake) as client:
        usage, grant, auth = prepared(fresh_db, client, 0.5)
        assert send(client, usage, grant).status == "ok"
        assert send(client, usage, grant).status == "budget_blocked"
    assert len(fake.chat_models()) == 1
    assert auth.get(grant.authorization_id)["unknown_cost_calls"] == 1
    assert usage.today()["paid_exposure_usd"] == pytest.approx(0.06375)


def test_denied_request_does_not_spend_or_leave_a_hold(fresh_db):
    fake = Billing()
    with make(fake, max_requests_per_day=3) as client:
        usage, grant, auth = prepared(fresh_db, client)
        assert send(client, usage, grant).status == "budget_blocked"
        assert not fake.chat_models() and grant.calls == 0
        assert auth.get(grant.authorization_id)["reserved_usd"] == 0
        assert usage.today()["paid_exposure_usd"] == 0
