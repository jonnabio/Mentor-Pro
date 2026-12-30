"""Aggregate T055 regression checks on disposable PostgreSQL with mock OpenRouter only."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from threading import Barrier, Lock

import pytest
from psycopg.types.json import Jsonb

from app.llm import aggregate, migrations, paid
from app.llm.usage import UsageStore
from app.practice import supplement
from test_paid_migration_and_exposure import fresh_db, row  # noqa: F401
from test_paid_routing import A, Billing, ask, catalog, completion, config, make


@pytest.fixture
def budget(fresh_db, monkeypatch):
    migrations.apply(fresh_db)
    usage = UsageStore(fresh_db)
    store = paid.AuthorizationStore(fresh_db)
    for purpose in paid.WORKFLOW:
        usage.add(row(purpose=purpose, tokens_in=1000, tokens_out=400, started_at=datetime.now(timezone.utc)))
    fake = Billing({A: [(200, completion(A, cost=.004), {})] * 4}, models=catalog())
    fake.key = (200, {"data": {"limit": 1, "limit_remaining": .100000001, "usage": .9}})
    client = make(fake, paid_policy=config())
    monkeypatch.setattr(supplement, "QuestionBank", lambda url: None)
    monkeypatch.setattr(supplement, "allocation", lambda *a: {"code": a[3]})
    monkeypatch.setattr(supplement, "inspect_stock", lambda *a: ({"generate": [{"difficulty": "medium",
                                               "objective_code": a[2]["code"]}],
                                                                "required": ["E1"]}, []))
    specs = ["matematicas/M09/medium/8/0.05", "espanol/EL06/medium/8/0.05"]

    def propose():
        return supplement.proposal(fresh_db, None, "test", specs, client, usage, store, ".05", 8, ".049")["id"]

    def decide(pid, action, usd=".05", calls=8, role="administrator"):
        return aggregate.decide(store, client.settings, pid, action, role, usd, calls, "fixture", paid.APPROVAL_TTL)

    return propose, decide, store, client, usage, fake


def test_external_precision_never_expands_operator_ceiling(budget):
    propose, _, _, _, _, fake = budget
    fake.key = (200, {"data": {"limit": 1, "limit_remaining": .049999999, "usage": .95}})
    with pytest.raises(paid.PaidRefused, match="insufficient"):
        propose()
    with pytest.raises(ValueError):
        aggregate.money(".050000001")


def test_one_decision_and_revocation(budget):
    propose, decide, store, client, usage, fake = budget
    pid = propose()
    with pytest.raises(ValueError):
        decide(pid, "approve", role="parent")
    with pytest.raises(paid.PaidRefused):
        paid.approve(store, client.settings, pid, .05, "administrator")
    with pytest.raises(ValueError):
        decide(pid, "approve", calls=10)

    def approve(_):
        try:
            return decide(pid, "approve")["operations"]
        except ValueError:
            return None

    with ThreadPoolExecutor(2) as pool:
        winners = [v for v in pool.map(approve, range(2)) if v]
    assert len(winners) == 1 and len(winners[0]) == 2
    assert not store.claim(pid)
    with pytest.raises(ValueError, match="active"):
        decide(propose(), "approve")
    aid = next(k for k in winners[0] if store.get(k)["subject"] == "matematicas")
    scope = store.get(aid)["estimate"]["supplement"]
    grant = paid.open_grant(store, client, usage, aid, "matematicas", "M09", supplement=scope)
    assert ask(client, usage, grant).status == "ok"
    state = decide(pid, "status")
    assert state["calls"] == 1 and float(state["actual_usd"]) == .004 and len(state["alerts"]) == 1
    decide(pid, "extend", ".08", 10)
    state = decide(pid, "status")
    assert state["remaining_calls"] == 9 and float(state["remaining_usd"]) == .076
    decide(pid, "revoke")
    assert ask(client, usage, grant).status == "budget_blocked"
    assert fake.chat_models() == [A]
    assert all(store.get(a)["status"] == "stopped" for a in winners[0])


def test_parent_shared_request_race_and_expiry(budget, fresh_db):
    propose, decide, store, client, usage, fake = budget
    pid = propose()
    children = decide(pid, "approve")["operations"]
    first, second = sorted(children, key=lambda a: store.get(a)["subject"])
    with store._connect() as conn:
        for i in range(7):
            usage.add(row(call_id=f"past-{i}", authorization_id=first, cost_usd=0, tier="paid"))
        conn.execute("UPDATE llm.paid_authorization SET status='consumed' WHERE authorization_id=%s", (first,))
    grant = paid.open_grant(store, client, usage, second, "matematicas", "M09",
                            supplement=store.get(second)["estimate"]["supplement"])
    barrier = Barrier(3)

    def race(_):
        independent = replace(grant, store=paid.AuthorizationStore(fresh_db), _lock=Lock())
        barrier.wait(timeout=15)
        return ask(client, UsageStore(fresh_db), independent).status

    with ThreadPoolExecutor(3) as pool:
        assert sorted(pool.map(race, range(3))) == ["budget_blocked", "budget_blocked", "ok"]
    assert decide(pid, "status")["remaining_calls"] == 0
    assert fake.chat_models() == [A]
    decide(pid, "extend", ".05", 10)
    with store._connect() as conn:
        conn.execute("UPDATE llm.paid_authorization SET expires_at=now() WHERE authorization_id=%s", (pid,))
    assert ask(client, usage, grant).status == "budget_blocked"


def test_unsettled_and_unknown_exposure_preserved(budget):
    propose, decide, store, client, usage, fake = budget
    pid = propose()
    first, second = sorted(decide(pid, "approve")["operations"], key=lambda a: store.get(a)["subject"])
    assert store.claim(first)
    with store._connect() as conn, conn.transaction():
        assert store.reserve_on(conn, first, .049, 1, A)
    assert float(decide(pid, "status")["liability_usd"]) == .049
    store.finish(first, "stopped", "interrupted")
    grant = paid.open_grant(store, client, usage, second, "matematicas", "M09",
                            supplement=store.get(second)["estimate"]["supplement"])
    assert ask(client, usage, grant).status == "budget_blocked"
    usage.add(row(call_id="unknown", tier="paid", cost_usd=None, cost_source="missing", authorization_id=first,
                  liability_usd=.049))
    store.settle(first, .049, None)
    decide(pid, "extend", ".1", 12)
    assert ask(client, usage, replace(grant, stopped=None)).status == "budget_blocked"
    assert decide(pid, "status")["unknowns"] == 1
    assert not fake.chat_models()
    usage.set_cost("unknown", .004)
    usage.set_cost("unknown", .008)
    state = decide(pid, "status")
    assert state["unknowns"] == 0 and state["liability_usd"] == 0
    assert float(state["actual_usd"]) == .004 and float(state["remaining_usd"]) == .096
    assert ask(client, usage, replace(grant, stopped=None)).status == "ok"


def test_campaign_can_continue_to_twenty_not_above(budget):
    propose, decide, store, client, usage, fake = budget
    fake.key = (200, {"data": {"limit": 20, "limit_remaining": 20, "usage": 0}})
    pid = propose()
    row = store.get(pid)
    estimate = dict(row["estimate"])
    estimate["campaign"] = {"baseline": "test", "subjects": {}, "target": 250}
    with store._connect() as conn:
        conn.execute("UPDATE llm.paid_authorization SET estimate=%s WHERE authorization_id=%s",
                     (Jsonb(estimate), pid))
    decide(pid, "approve")
    settings = replace(client.settings, max_usd_per_day=20)
    state = aggregate.decide(store, settings, pid, "extend", "administrator", "20", 8,
                             "fixture", paid.APPROVAL_TTL)
    assert state["status"] == "approved"
    with pytest.raises(ValueError, match="USD 20"):
        decide(pid, "extend", "20.00000001", 3)


def test_dispatch_uses_remaining_parent_limit(budget, fresh_db, monkeypatch):
    from argparse import Namespace
    from app.llm.settings import LlmSettings

    propose, decide, store, client, usage, _ = budget
    pid = propose()
    first, second = decide(pid, "approve")["operations"]
    for i in range(4):
        usage.add(row(call_id=f"sent-{i}", authorization_id=first, cost_usd=0, tier="paid"))
    assert store.claim(first)
    store.finish(first, "consumed", None)
    monkeypatch.setattr(LlmSettings, "load", lambda: client.settings)
    monkeypatch.setattr(supplement.queue, "demand", lambda *a, **k: None)
    monkeypatch.setattr(supplement, "allocation", lambda *a: {"baseline_version": "test", "subject": "espanol"})
    monkeypatch.setattr(supplement, "create_batch", lambda *a: {"batch_id": "supp-fixture"})
    scope = store.get(second)["estimate"]["supplement"]
    monkeypatch.setattr(supplement, "inspect_stock", lambda *a: ({"generate": scope["plan"],
                        "required": ["E1"], "ready": False}, []))
    seen = []

    def generate(lock, conn, batch, plan, factory, limit, *args):
        seen.append(limit)
        return 0, 0, "run_call_limit"

    monkeypatch.setattr(supplement.seeding, "_generate", generate)
    args = Namespace(command="dispatch", authorization=pid, approver="administrator", max_calls=0, usd=None, reason="")
    supplement.budget_command(fresh_db, None, "test", args)
    assert seen == [4] and scope["max_calls"] == 8
