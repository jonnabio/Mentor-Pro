"""Live limits and T055 campaign regression checks. Disposable DB, mock provider."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from secrets import token_urlsafe

import pytest

from app.generation.prompts import generation_messages
from app.llm import aggregate, limits, migrations, paid
from app.llm.usage import UsageStore
from app.practice import campaign, seeding, supplement
from app.practice.bank import QuestionBank
from app.tutor_main import create_tutor_app
from test_generation import bundle, catalog_conn  # noqa: F401
from test_paid_migration_and_exposure import fresh_db, row  # noqa: F401
from test_paid_routing import A, Billing, ask, catalog, completion, config, make
from test_tutor_service import GATEWAY, GOOD, TOKEN, call


@pytest.fixture
def policy(fresh_db):
    migrations.apply(fresh_db)
    key = token_urlsafe(32)
    cfg = limits.Policy(daily_requests=10000, daily_usd=5, replenishment_usd=5, duration_hours=72,
                        warning_percent=20)
    limits.bootstrap(fresh_db, key, cfg)
    return key, cfg


def test_admin_isolated_atomic_live_limits(fresh_db, policy):
    key, cfg = policy
    app = create_tutor_app(fresh_db, TOKEN, GATEWAY)
    path = "/api/admin/limits"
    good = dict(GOOD, **{"X-Admin-Key": key})
    for headers in (GOOD, {"X-Admin-Key": key}, dict(GOOD, **{"X-Admin-Key": TOKEN})):
        assert call(app, GATEWAY, path, headers).status_code == 403
    assert call(app, "192.168.1.11", path, good).status_code == 403
    malformed = dict(cfg.model_dump(), daily_usd=.050000001)
    assert call(app, GATEWAY, path, good, "PUT", {"revision": 1, "policy": malformed}).status_code == 422
    first = call(app, GATEWAY, path, good)
    assert first.status_code == 200 and key not in first.text and "admin_digest" not in first.text
    change = {"revision": first.json()["revision"], "policy": dict(cfg.model_dump(), daily_requests=1)}
    usage = UsageStore(fresh_db)
    settings = make(Billing()).settings
    assert call(app, GATEWAY, path, good, "PUT", change).status_code == 200
    assert call(app, GATEWAY, path, good, "PUT", change).status_code == 409
    with ThreadPoolExecutor(3) as pool:
        assert list(pool.map(lambda _: usage.reserve(row(), settings), range(3))).count(None) == 1
    assert call(app, GATEWAY, path, good).json()["remaining_requests"] == 0
    change.update(revision=2, policy=cfg.model_dump())
    assert call(app, GATEWAY, path, good, "PUT", change).status_code == 200
    assert usage.reserve(row(), replace(settings, max_requests_per_day=0)) is None


def test_one_parent_frozen_scope_caps_and_pause(fresh_db, policy):
    key, cfg = policy
    usage, store = UsageStore(fresh_db), paid.AuthorizationStore(fresh_db)
    for purpose in paid.WORKFLOW:
        usage.add(row(purpose=purpose, tokens_in=1000, tokens_out=400, started_at=datetime.now(timezone.utc)))
    from threading import Barrier
    rendezvous = Barrier(2, timeout=10)
    fake = Billing({A: [(200, completion(A, cost=.004), {}) for _ in range(2)]}, models=catalog())

    def simultaneous(request):
        if request.method == "POST":
            rendezvous.wait()
        return fake(request)

    fake.key = (200, {"data": {"limit": 1, "limit_remaining": .999999999, "usage": 0}})
    client = make(simultaneous, paid_policy=config(), max_usd_per_day=.00001)
    subjects = {"matematicas": {"M09": {"evidences": [{"id": "E1", "ordinal": 1}]}}}
    parent = campaign.propose(store, client, usage, "test", subjects, 1, ".05", 8, ".01")["id"]
    QuestionBank(fresh_db)
    with pytest.raises(ValueError):
        aggregate.decide(store, client.settings, parent, "approve", "parent", ".05", 8, "", paid.APPROVAL_TTL)
    aggregate.decide(store, client.settings, parent, "approve", "administrator", ".05", 8, "", paid.APPROVAL_TTL)
    other = campaign.propose(store, client, usage, "test", subjects, 1, ".05", 8, ".01")["id"]
    with pytest.raises(ValueError, match="overlaps"):
        aggregate.decide(store, client.settings, other, "approve", "administrator", ".05", 8, "", paid.APPROVAL_TTL)
    grant_row = store.get(parent)
    assert (grant_row["expires_at"] - grant_row["decided_at"]).total_seconds() == 72 * 3600
    cell = dict(evidence_id="E1", evidence_ordinal=1, objective_code="M09", difficulty="medium", cell=1)
    with seeding.SeedLock(fresh_db, "test", "matematicas") as lock:
        batch = supplement.create_batch(lock, {"baseline_version": "test", "subject": "matematicas"}, [cell])
        with pytest.raises(paid.PaidRefused):
            campaign.issue(store, parent, "matematicas", dict(batch, plan=[cell, cell]), client.settings)
        aid, scope = campaign.issue(store, parent, "matematicas", batch, client.settings)
        with pytest.raises(paid.PaidRefused):
            campaign.issue(store, parent, "matematicas", batch, client.settings)
    grant = paid.open_grant(store, client, usage, aid, "matematicas", "M09", supplement=scope)
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(lambda _: ask(client, usage, grant).status, range(2))) == ["ok", "ok"]
    assert not grant.active_calls
    assert not campaign.report(store, parent)["liability_usd"]
    limits.view(fresh_db, key, 1, cfg.model_copy(update={"replenishment_usd": .003}))
    assert ask(client, usage, grant).status == "budget_blocked"
    assert fake.chat_models() == [A, A]
    assert float(campaign.report(store, parent)["actual_usd"]) == .008


def test_medium_decimal_order_prompt(catalog_conn):
    b = bundle(catalog_conn)
    changed = replace(b, objective=dict(b.objective, workbook_code="M02"),
                      evidence=dict(b.evidence, ordinal=4))
    prompt = generation_messages(changed, "medium")[1]["content"]
    assert "nunca una lista" in prompt and '"text":"2,2"' in prompt
    assert '"expression": "4,7 - 2,5"' in prompt and '"select"' not in prompt
    assert "nunca una lista" not in generation_messages(b, "medium")[1]["content"]


def test_coverage_before_depth(fresh_db, policy):
    bank = QuestionBank(fresh_db)
    def obj(code):
        return {"workbook_code": code, "evidences": [{"id": code+"-E1", "ordinal": 1}]}
    subjects = {"matematicas": {"M02": obj("M02")}, "espanol": {"EL01": obj("EL01")}}
    s, plan, _ = campaign.next_plan(bank, None, "test", subjects, [], 2)
    assert s == "matematicas" and len(plan) == 2 and all(c["difficulty"] == "medium" for c in plan)
    counts = [{"subject": s, "objective_code": "M02", "runs": 1, "validated": 2}]
    assert campaign.next_plan(bank, None, "test", subjects, counts, 2)[0] == "espanol"
    counts = [dict(counts[0], validated=0, recent=True, runs=2)]
    assert campaign.next_plan(bank, None, "test", subjects, counts, 2)[0] == "espanol"
    assert campaign.next_plan(bank, None, "test", {"matematicas": subjects["matematicas"]},
                              counts, 2)[0] == "cooling"


def test_ordered_operands_need_blind_agreement(catalog_conn, monkeypatch):
    from app.generation import pipeline
    from app.llm.usage import MemoryUsageStore
    from test_generation import FakeLlm, MATH_ITEM, client_for

    b = bundle(catalog_conn)
    b = replace(b, objective=dict(b.objective, workbook_code="M02"), evidence=dict(b.evidence, ordinal=4))
    bad = dict(MATH_ITEM, stem="Ordene 1,4; 1,1; 1,3; 1,2; 1,5. Reste el segundo del cuarto en orden ascendente.",
               options=[dict(label=k, text=v) for k, v in zip("ABCD", ["0,2", "0,4", "0,1", "0,3"])],
               explanation="1,5 menos 1,1 es 0,4.", subject_checks={"math": {"expression": "1,5 - 1,1"}})
    monkeypatch.setattr(pipeline, "randomize_options", lambda x: x)
    fake = FakeLlm([bad, bad], solve="A")
    result = pipeline.generate_one(client_for(fake), MemoryUsageStore(), b, "medium")
    assert "solve" in [p for p, _ in fake.calls]
    assert result.status != "accepted"


def test_campaign_pressure_and_recovery():
    assert campaign.adapt(4, 4, 0, True) == (2, 30)
    assert campaign.adapt(2, 4, 30, True) == (1, 60)
    assert campaign.adapt(1, 4, 900, True) == (1, 900)
    assert campaign.adapt(1, 4, 60, False) == (2, 0)
    assert campaign.adapt(4, 4, 0, False) == (4, 0)


def test_group_preserves_slot_ids_and_holds(monkeypatch):
    from types import SimpleNamespace as Obj
    linked = []
    plan = [dict(cell=i, objective_code="M02", evidence_id="E4", evidence_ordinal=4,
                 difficulty="medium") for i in range(1, 4)]
    batch = dict(plan=plan, batch_id="supp-example", subject="matematicas", baseline_version="test")
    grant = Obj(stopped=None, finish=lambda: {})
    monkeypatch.setattr(seeding, "links", lambda *_: [])
    monkeypatch.setattr(seeding, "_link", lambda lock, b, cell, req, origin: linked.append((cell, req)))
    monkeypatch.setattr(seeding, "duplicate_reason", lambda *_: None)

    def produce(*args, **kwargs):
        assert kwargs["paid"] is grant and args[7].concurrency == 3
        slots = args[6][0]["slots"]
        assert [s["slot"] for s in slots] == [1, 2, 3]
        return Obj(summary=lambda: {"calls": 7}, stop_reason="slot_retries_exhausted",
                   slots=[Obj(status="failed"), Obj(status="accepted", item={"item_id": "q"}, request_id="r2"),
                          Obj(status="accepted", item={"item_id": "q"}, request_id="r3")])
    monkeypatch.setattr(seeding, "generate_set", produce)
    out = seeding._generate(Obj(verify=lambda: True, url="test"), None, batch, plan,
                            lambda: (Obj(close=lambda: None), None, None), 12,
                            seeding.SetLimits(concurrency=3), lambda *_: grant, campaign_window=3)
    assert out == (1, 7, None)
    assert linked == [(2, "r2")]
