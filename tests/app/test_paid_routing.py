"""ADR-040. All provider traffic uses synthetic MockTransport responses."""

import copy
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from threading import Barrier, Lock

import psycopg
import pytest

from app.generation.pipeline import generate_one
from app.llm import migrations, paid
from app.llm.cooldown import ModelCooldown
from app.llm.router import route
from app.llm.settings import LlmSettings
from app.llm.usage import UsageStore
from test_bank_seeding import SYNTHETIC, TARGET, GenerationStore, eligible, seeding, url  # noqa: F401
from test_generation import MATH_ITEM, bundle, catalog_conn  # noqa: F401
from test_openrouter import KEY, MODELS, MSG, completion
from test_paid_approval import Billing, Provider, approved, grant_for, history, make
from test_paid_migration_and_exposure import fresh_db, row  # noqa: F401

A, B, C, D = ("test/a", "test/b", "test/c", "test/d")


def endpoint(model):
    return {"model": model, "provider": "AcmeHost", "qualification": "synthetic-eval"}


def config():
    return {"batch": {"id": "pilot-one", "usd": 1},
            "generation": [endpoint(B), endpoint(A), endpoint("test/e"), dict(endpoint("test/no"), qualification=None)],
            "independent_solve": [endpoint("test/alias"), endpoint(C)],
            "review": [endpoint(A + ":beta"), endpoint(D)]}


def catalog():
    models = copy.deepcopy(MODELS)
    for model, price in [(A, 1), (B, 3), ("test/e", 4), (C, 1), (D, 2), ("test/no", .01), ("test/alias", 1), (A + ":beta", 1)]:
        models["data"].append({"id": model, "canonical_slug": A if model == "test/alias" else model,
                               "pricing": {"prompt": str(price / 1e6), "completion": str(price / 1e6)}})
    return models


def setup(scripts=None, policy=None, **kwargs):
    fake = Billing(scripts, models=catalog())
    client = make(fake, paid_policy=policy or config(), paid_model=None, **kwargs)
    usage = history()
    grant, auth = grant_for(client, usage)
    return fake, client, usage, grant, auth


def ask(client, usage, grant, purpose="generation", exclude=(), cooldown=None, source="seed-test"):
    return route(client, usage, MSG, purpose, max_tokens=4000, paid=grant, subject="matematicas",
                 objective_code="M09", practice_set_id=source, exclude=frozenset(exclude),
                 cooldown=cooldown or ModelCooldown())


def test_approved_cheapest_workflow_and_independent_roles_only():
    fake, client, usage, grant, auth = setup()
    assert auth.get(grant.authorization_id)["estimate"]["ranking"] == "estimated"
    assert ask(client, usage, grant).tier == "paid"
    assert ask(client, usage, grant, "independent_solve", [A]).status == "ok"
    assert ask(client, usage, grant, "review", [A]).status == "ok"
    assert fake.chat_models() == [A, C, D]
    first = next(json.loads(r.content) for r in fake.requests if r.method == "POST")
    assert first["provider"] == {"only": ["AcmeHost"], "allow_fallbacks": False,
                                 "max_price": {"prompt": 1, "completion": 1, "request": 0}}
    assert all(r["authorization_id"] == grant.authorization_id for r in usage.records[-3:])


def test_free_only_without_grant_and_no_paid_student_practice():
    fake, client, usage, grant, _ = setup()
    assert ask(client, usage, None).tier == "free"
    assert ask(client, usage, grant, source="set-student").status == "budget_blocked"
    assert all(model.endswith(":free") for model in fake.chat_models())


def test_paid_http_failure_with_unknown_cost_stops_next_paid_endpoint():
    fake, client, usage, grant, _ = setup({A: [(404, {}, {})], B: [(502, {}, {})]})
    cooldown = ModelCooldown()
    assert ask(client, usage, grant, cooldown=cooldown).status == "budget_blocked"
    assert fake.chat_models() == [A]


def test_missing_unqualified_and_separately_priced_endpoints_fail_closed():
    fake, client, usage, grant, _ = setup()
    fake.models["data"] = [m for m in fake.models["data"] if m["id"] != A]
    for model in fake.models["data"]:
        if model["id"] in (B, "test/e"):
            model["pricing"]["internal_reasoning"] = "0.001"
    assert ask(client, usage, grant).status != "ok"
    assert not fake.chat_models()


def test_generator_alias_in_response_cannot_validate():
    fake, client, usage, grant, _ = setup({C: [(200, completion(A), {})]})
    assert ask(client, usage, grant, "independent_solve", [A]).status != "ok"
    assert usage.records[-1]["error_kind"] == "model_mismatch"


def test_measured_ranking_needs_comparable_samples():
    policy = config()
    policy["min_samples"] = 10
    for e in policy["generation"]:
        e["evidence"] = dict(questions=10, validated=8, calls=32, failures=1, retries=2,
                             tokens=15000, latency_ms=8100, usd=.1 if e["model"] == B else .2)
    assert setup(policy=policy)[3].model == B
    policy["min_samples"] = 11
    assert setup(policy=policy)[3].model == A


def test_policy_snapshot_and_legacy_configuration(tmp_path, monkeypatch):
    for key in list(__import__("os").environ):
        if key.startswith("OPENROUTER_"):
            monkeypatch.delenv(key)
    env = tmp_path / ".env"
    env.write_text(f"OPENROUTER_API_KEY={KEY}\nOPENROUTER_ALLOW_PAID=true\nOPENROUTER_PAID_MODEL={B}")
    assert LlmSettings.load(env).paid_anchor == B
    monkeypatch.setenv("OPENROUTER_PAID_POLICY", json.dumps(config()))
    assert LlmSettings.load(env).paid_policy == config()
    client = make(Billing(models=catalog()), paid_policy=config())
    usage = history()
    auth, out = approved(client, usage)
    client.settings.paid_policy["review"].clear()
    with pytest.raises(paid.PaidRefused):
        paid.open_grant(auth, client, usage, out["authorization_id"], "matematicas", "M09")


@pytest.mark.parametrize("wrong", [False, True])
def test_educational_pipeline_with_paid_roles(catalog_conn, wrong):
    item = copy.deepcopy(MATH_ITEM)
    if wrong:
        item["answer_key"] = "A"
    provider = Provider([item])
    provider.provider_name = "AcmeHost"
    billing = Billing(models=catalog())

    def transport(request):
        if request.method == "GET":
            return billing(request)
        return provider(request)

    usage = history()
    client = make(transport, paid_policy=config())
    auth, out = approved(client, usage, objective="M01")
    grant = paid.open_grant(auth, client, usage, out["authorization_id"], "matematicas", "M01")
    outcome = generate_one(client, usage, bundle(catalog_conn), "medium", paid=grant, practice_set_id="seed-test")
    assert (outcome.status == "accepted") is not wrong
    if wrong:
        assert outcome.status == "rejected"
    else:
        assert provider.http == [A, D]  # exact arithmetic uses the deterministic solver
        assert "rubric" in outcome.validation


def test_postgres_batch_limit_across_operations_and_gates(fresh_db):
    migrations.apply(fresh_db)
    usage, auth = UsageStore(fresh_db), paid.AuthorizationStore(fresh_db)
    for purpose in paid.WORKFLOW:
        usage.add(row(purpose=purpose, tokens_in=1000, tokens_out=400, started_at=datetime.now(timezone.utc)))
    policy = config()
    policy["batch"]["usd"] = .01
    fake = Billing({A: [(200, completion(A, cost=.004), {})]}, models=catalog())
    client = make(fake, paid_policy=policy)
    first, _ = grant_for(client, usage, .01, auth)
    assert ask(client, usage, first).status == "ok"
    # Expiring an operation must never erase its contribution to the cross-operation cap.
    with psycopg.connect(fresh_db) as db:
        db.execute("UPDATE llm.paid_authorization SET expires_at = now() - interval '1 minute' "
                   "WHERE authorization_id = %s", (first.authorization_id,))
    second, _ = grant_for(client, usage, .01, auth)
    barrier = Barrier(3)

    def race(_):
        other = UsageStore(fresh_db)
        barrier.wait(timeout=15)
        independent = replace(second, store=paid.AuthorizationStore(fresh_db), _lock=Lock())
        return ask(client, other, independent).status

    with ThreadPoolExecutor(max_workers=3) as pool:
        assert sorted(pool.map(race, range(3))) == ["budget_blocked", "budget_blocked", "ok"]
    assert fake.chat_models() == [A, A]
    assert usage.today()["paid_exposure_usd"] == pytest.approx(.008)


def test_paid_seed_stays_held_for_tutor_review(url, catalog_conn):
    billing = Billing(models=catalog())
    provider = Provider([MATH_ITEM])
    provider.provider_name = "AcmeHost"
    usage = history()
    client = make(lambda r: billing(r) if r.method == "GET" else provider(r), paid_policy=config())
    auth, out = approved(client, usage, objective="M01")

    def opener(c, ledger):
        return paid.open_grant(auth, c, ledger, out["authorization_id"], "matematicas", "M01")

    seeding.run(url, catalog_conn, SYNTHETIC, "matematicas", lambda: (client, usage, GenerationStore(url)),
                target=TARGET, max_calls=20, objective="M01", paid_opener=opener, paid_questions=1)
    assert provider.http == [A, D]
    assert len(eligible(url, catalog_conn, 1, include_held=True)) == 1
    assert eligible(url, catalog_conn, 1) == []


def test_workflow_beats_cheap_generator_when_it_would_exclude_cheap_reviewer():
    fake = Billing(models=catalog())
    next(m for m in fake.models["data"] if m["id"] == D)["pricing"]["completion"] = "0.001"
    grant, _ = grant_for(make(fake, paid_policy=config()), history())
    assert grant.model == B


def test_only_generator_aliases_cannot_form_workflow():
    config_only = config()
    config_only["generation"] = [endpoint(A)]
    config_only["independent_solve"] = [endpoint("test/alias")]
    client = make(Billing(models=catalog()), paid_policy=config_only)
    out = paid.request_estimate(paid.MemoryAuthorizationStore(), client, history(), "matematicas", "M09", 1, 1)
    assert out["authorization_id"] is None




def test_lower_prices_rerank_only_preapproved_endpoints():
    fake, client, usage, grant, _ = setup()
    next(m for m in fake.models["data"] if m["id"] == B)["pricing"] = {"prompt": "0.0000002", "completion": "0.0000002"}
    assert ask(client, usage, grant).status == "ok"
    assert fake.chat_models() == [B]


def test_suppressed_validator_blocks_wasteful_generation():
    fake, client, usage, grant, _ = setup()
    cooldown = ModelCooldown()
    for model in ("test/alias", C):
        cooldown.start(f"paid:AcmeHost|{client.settings.base_url}|{model}", 300)
    assert ask(client, usage, grant, cooldown=cooldown).status == "endpoints_unavailable"
    assert fake.chat_models() == []


@pytest.mark.parametrize("role", ["review", "independent_solve"])
@pytest.mark.parametrize("resolved", ["acme/pro-2026", "acme/pro-2026:beta", "acme/pro", None, "unknown/model"])
def test_legacy_canonical_self_validation(role, resolved):
    models = copy.deepcopy(MODELS)
    models["data"][-1]["canonical_slug"] = "acme/pro-2026"
    small = "acme/small:free"
    models["data"][1]["canonical_slug"] = "acme/pro-2026"
    fake = Billing({small: [(200, completion(resolved), {})]}, models=models)
    client, usage = make(fake, free_models=("acme/small:free",)), history()
    result = route(client, usage, MSG, role, exclude=frozenset({"acme/pro"}))
    assert fake.chat_models() == [small]
    assert result.status != "ok" and result.records[0]["error_kind"] == "model_mismatch"


@pytest.mark.parametrize("field,value", [
    ("provider", "Unapproved"), ("provider", None), ("provider", ""), ("provider", ["AcmeHost"]),
    ("model", None), ("model", "test/unknown"), ("model", "test/a:free"),
])
@pytest.mark.parametrize("cost", [.0001, None])
def test_identity_failure_settles_once(field, value, cost):
    response = {**completion(A, cost=cost, gen_id=None), field: value}
    fake, client, usage, grant, _ = setup({A: [(200, response, {})]})
    grant.routes["generation"] = [e for e in grant.routes["generation"] if e["model"] == A]
    before = usage.today()["requests"]
    result = ask(client, usage, grant)
    assert result.status != "ok" and not result.content
    assert fake.chat_models() == [A] and usage.today()["requests"] == before + 1
    record, = result.records
    assert record["error_kind"] == field + "_mismatch"
    assert record["status"] == "invalid_output" and record["cost_usd"] == cost
    expected = cost if cost is not None else record["liability_usd"]
    assert expected > 0 and usage.today()["paid_exposure_usd"] == pytest.approx(expected)
    assert usage.today()["paid_unknown"] == int(cost is None)
    summary = grant.finish()
    assert summary["spent_usd"] == pytest.approx(expected)
    assert summary["unknown_cost_calls"] == int(cost is None)


@pytest.mark.parametrize("name,ambiguous,ok", [
    ("Acme Hosting", False, True), ("AcmeHost", False, True),
    ("Acme Hosting", True, False), ("AcmeHost/other", False, False),
])
def test_verified_provider_mapping(name, ambiguous, ok):
    fake, client, usage, grant, _ = setup({A: [(200, {**completion(A), "provider": name}, {})]})
    grant.routes["generation"] = [e for e in grant.routes["generation"] if e["model"] == A]
    fake.endpoints = [{"tag": "AcmeHost", "provider_name": "Acme Hosting"}]
    if ambiguous:
        fake.endpoints.append({"tag": "AcmeHost/other", "provider_name": "Acme Hosting"})
    assert (ask(client, usage, grant).status == "ok") is ok


@pytest.mark.parametrize("role", ["review", "independent_solve"])
def test_no_paid_validator_without_generator_identity(role):
    fake, client, usage, grant, _ = setup()
    assert ask(client, usage, grant, role).status != "ok"
    assert not fake.chat_models()


def test_unverified_endpoint_skipped_before_dispatch():
    fake, client, usage, grant, _ = setup()
    fake.endpoints = [{"tag": "elsewhere", "provider_name": "AcmeHost"}]
    assert ask(client, usage, grant).status != "ok"
    assert not fake.chat_models() and grant.finish()["paid_attempts"] == 0


def test_legacy_valid_canonical_response_and_alias_exclusion():
    models = copy.deepcopy(MODELS)
    models["data"][-1]["canonical_slug"] = "acme/pro-2026"
    models["data"][0]["canonical_slug"] = "acme/small-2026"
    models["data"][1]["canonical_slug"] = "acme/pro-2026"
    small = "acme/small:free"
    fake = Billing({small: [(200, completion("acme/small-2026"), {})]}, models=models)
    client, usage = make(fake, free_models=("acme/small:free",)), history()
    result = route(client, usage, MSG, "review", exclude=frozenset({"acme/pro:beta"}))
    assert fake.chat_models() == [small] and result.status == "ok"


def test_generator_cannot_solve_via_a_free_alias():
    models = copy.deepcopy(MODELS)
    for entry in models["data"][:2]:
        entry["canonical_slug"] = "acme/common"
    fake = Billing(models=models)
    result = route(make(fake), history(), MSG, "independent_solve", exclude=frozenset({"acme/small:free"}))
    assert not fake.chat_models() and result.status != "ok"


def test_supplement_scoped_administrator_request_race(fresh_db):
    migrations.apply(fresh_db)
    usage, auth = UsageStore(fresh_db), paid.AuthorizationStore(fresh_db)
    for purpose in paid.WORKFLOW:
        usage.add(row(purpose=purpose, tokens_in=1000, tokens_out=400, started_at=datetime.now(timezone.utc)))
    fake = Billing({A: [(200, completion(A, cost=.004), {})]}, models=catalog())
    client = make(fake, paid_policy=config())
    scope = {"max_calls": 1, "plan": [{"evidence_id": "E1"}]}
    out = paid.request_estimate(auth, client, usage, "matematicas", "M09", 1, 1, supplement=scope)
    aid = out["authorization_id"]
    with pytest.raises(paid.PaidRefused, match="administrator"):
        paid.approve(auth, client.settings, aid, .5, "parent")
    paid.approve(auth, client.settings, aid, .5, "administrator")
    for changed in (None, dict(scope, max_calls=2), dict(scope, plan=[])):
        with pytest.raises(paid.PaidRefused, match="scope"):
            paid.open_grant(auth, client, usage, aid, "matematicas", "M09", supplement=changed)
    grant = paid.open_grant(auth, client, usage, aid, "matematicas", "M09", supplement=scope)
    barrier = Barrier(3)

    def race(_):
        independent = replace(grant, store=paid.AuthorizationStore(fresh_db), _lock=Lock())
        barrier.wait(timeout=15)
        return ask(client, UsageStore(fresh_db), independent).status

    with ThreadPoolExecutor(max_workers=3) as pool:
        assert sorted(pool.map(race, range(3))) == ["budget_blocked", "budget_blocked", "ok"]
    assert fake.chat_models() == [A]
    assert auth.get(aid)["spent_usd"] == pytest.approx(.004)
