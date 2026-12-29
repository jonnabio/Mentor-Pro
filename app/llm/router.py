"""Grant-aware model routing with budget enforcement (openrouter-model-routing skill, ADR-009).

Order: configured free models (if available), else discovered free models.
T055: the paid model is never added automatically. Paid-first seeding requires that the
caller passes a `PaidGrant` (an adult's operation-specific approval, app.llm.paid)
and OPENROUTER_ALLOW_PAID=true; each paid attempt then reserves its worst-case cost
against the approval ceiling and the daily USD budget. Without a grant an exhausted
result says whether paid generation could be requested (`paid_available`).
Every HTTP attempt reserves budget through a `BudgetGate` before it is sent
(ADR-012). Every attempt — including budget-blocked ones — is recorded.
T064: a free model still rate limited after its retries is cooled down process-wide
(`app.llm.cooldown`) and skipped meanwhile; when every candidate is cooling the result
is `rate_limited` with no request sent. A truncated generation is retried once on the
same model with a larger output limit when the caller opts in (question generation;
writing keeps its single bounded request), through the same budget gate.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.llm import paid_policy
from app.llm.budget import BudgetGate
from app.llm.cooldown import COOLDOWN, DEFAULT_COOLDOWN_S, ModelCooldown
from app.llm.client import Attempt, AuthenticationError, OpenRouterClient, PaymentRequiredError, TransientError
from app.llm.settings import DEFAULT_BASE_URL, GENERATION_MAX_TOKENS_MAX, LlmSettings
from app.llm.usage import NO_CHARGE_ERROR_KINDS, PENDING, UsageContext, to_record

AUTO_FREE_LIMIT = 3  # discovered free models tried when none are configured


class Store(Protocol):
    def add(self, record: dict[str, Any]) -> None: ...
    def reserve(self, record: dict[str, Any], settings: LlmSettings, grant: Any = None) -> str | None: ...
    def complete(self, record: dict[str, Any], grant: Any = None) -> None: ...
    def today(self) -> dict[str, Any]: ...


@dataclass
class RouteResult:
    # endpoints_unavailable | ok | exhausted | budget_blocked | auth_error | discovery_error | payment_required | rate_limited (T064)
    status: str
    content: str | None = None
    final: Attempt | None = None
    tier: str | None = None
    candidates: list[str] = field(default_factory=list)
    records: list[dict[str, Any]] = field(default_factory=list)
    message: str = ""
    identities: frozenset[str] = frozenset()
    paid_available: bool = False      # T055: free failed; a paid model could be requested with adult approval


def _family(models, identifiers):
    """Close both directions over model IDs, canonical slugs and colon variants."""
    names = {paid_policy.identity(x) for x in identifiers if paid_policy.identifier(x)}
    edges = [(paid_policy.identity(m.id), paid_policy.identity(m.canonical_slug))
             for m in models if paid_policy.identifier(m.id) and paid_policy.identifier(m.canonical_slug)]
    while True:
        before = len(names)
        for model, slug in edges:
            if model in names or slug in names:
                names.update((model, slug))
        if len(names) == before:
            return frozenset(names)


def free_candidates(client: OpenRouterClient) -> list[str]:
    """Configured free models that are currently listed and free, else top discovered free models."""
    models = {m.id: m for m in client.list_models()}
    usable = {k: m for k, m in models.items() if m.is_free and m.is_text_chat}
    configured = [m for m in client.settings.free_models if m in usable]
    if configured:
        return configured
    if client.settings.free_models:
        return []  # configured but none available: do not silently switch to arbitrary models
    discovered = sorted(usable.values(),
                        key=lambda m: (-(m.context_length or 0), m.id))
    return [m.id for m in discovered[:AUTO_FREE_LIMIT]]


def same_model(a: str | None, b: str | None) -> bool:
    """One model under two ids: OpenRouter variants (`:free`, `:beta`) share the model (T031, RCA-004)."""
    return bool(a and b) and a.split(":", 1)[0].lower() == b.split(":", 1)[0].lower()


def listed_free(client: OpenRouterClient, models: tuple[str, ...]) -> list[str]:
    """The given models, in order, that are currently listed as free text models (never a substitute)."""
    usable = {m.id for m in client.list_models() if m.is_free and m.is_text_chat}
    return [m for m in models if m in usable]


def reasoning_body(client: OpenRouterClient, model: str, purpose: str,
                   question: bool = False) -> dict[str, Any] | None:
    """Only send a question override if the exact free model advertises that control."""
    effort = client.settings.generation_reasoning_effort
    disable = question and model in client.settings.question_reasoning_off
    if purpose != "generation" or not (effort or disable):
        return None
    info = next((m for m in client.list_models() if m.id == model), None)
    if not info or "reasoning" not in info.supported_parameters:
        return None
    if disable:
        if info.is_free and info.reasoning_optional and model in client.settings.question_generation_models:
            return {"reasoning": {"enabled": False}}
        return None
    if question and info.reasoning_efforts is not None and effort not in info.reasoning_efforts:
        return None
    return {"reasoning": {"effort": effort}}


def _diagnose(attempt: Attempt, record: dict[str, Any], limit: int, expanded: bool) -> None:
    """Allowlisted metadata only. Never serialize an Attempt, prompt or provider error body."""
    def identifier(value):
        if value is None:
            return None
        if (isinstance(value, str) and not value.startswith(("sk-", "Bearer ", "ghp_"))
                and re.fullmatch(r"[A-Za-z0-9_./: ~+-]{1,120}", value)):
            return value
        return "other"

    source = record["practice_set_id"] or ""
    finish = attempt.finish_reason
    if finish is not None and finish not in ("length", "max_tokens", "model_length", "stop", "end_turn",
                                             "max_output_tokens", "content_filter", "tool_calls"):
        finish = "other"

    def tokens(value):
        return value if type(value) is int and value >= 0 else None

    fields = {
        "purpose": record["purpose"], "cost_usd": record["cost_usd"], "cost_source": record["cost_source"],
        "liability_usd": record["liability_usd"],
        "model": identifier(attempt.model_requested), "resolved": identifier(attempt.model_used),
        "provider": identifier(attempt.provider), "source": "background" if source.startswith("seed-")
        else "interactive" if source.startswith("set-") else "standalone",
        "input": tokens(attempt.tokens_in), "output": tokens(attempt.tokens_out),
        "reasoning": tokens(attempt.reasoning_tokens),
        "visible_chars": attempt.visible_chars, "finish": finish, "limit": limit,
        "latency_ms": attempt.latency_ms, "http": attempt.http_status, "error": attempt.error_kind,
        "category": attempt.failure_category, "outcome": attempt.status, "attempt": attempt.attempt,
        "fallback": record["is_fallback"], "expanded": expanded, "tier": record["tier"],
        "charged_requests": int(attempt.status != "budget_blocked"), "call_id": record["call_id"],
    }
    logging.getLogger("uvicorn.error.mentor_pro.generation").info("generation_attempt %s", json.dumps(fields))


def route(client: OpenRouterClient, store: Store, messages: list[dict[str, str]], purpose: str,
          max_tokens: int | None = None, request_id: str | None = None,
          avoid: frozenset[str] = frozenset(), practice_set_id: str | None = None,
          gate: BudgetGate | None = None, exclude: frozenset[str] = frozenset(),
          models: tuple[str, ...] | None = None, paid: Any = None, subject: str | None = None,
          objective_code: str | None = None, cooldown: ModelCooldown = COOLDOWN,
          truncation_retry: bool = False, question_generation: bool = False,
          question_validation: bool = False) -> RouteResult:
    """Route one request. Models in `avoid` are tried last (e.g. the generator, for a blind solve); models in
    `exclude`, or a variant of them, are never called (T029: an independent review must not fall back to the
    generator). `models` replaces the free list with an explicit ordered one (T031: writing reviewers).

    Pass one shared `gate` to every concurrent caller; without it a private gate is used.
    `paid` is a claimed `app.llm.paid.PaidGrant`; without it no paid call is ever made (T055).
    """
    ctx = UsageContext(request_id=request_id or f"req-{uuid.uuid4().hex[:16]}", purpose=purpose,
                       practice_set_id=practice_set_id, subject=subject, objective_code=objective_code,
                       authorization_id=getattr(paid, "authorization_id", None))
    result = RouteResult(status="exhausted")
    settings = client.settings

    multi = bool(paid and paid.routes
                 and (practice_set_id or "").startswith("seed-"))
    seed = (practice_set_id or "").startswith("seed-")
    if paid and (practice_set_id or "").startswith("set-"):
        return RouteResult(status="budget_blocked", message="paid student practice disabled")
    try:
        free = [] if multi else (listed_free(client, models) if models else free_candidates(client))
    except AuthenticationError as exc:
        return RouteResult(status="auth_error", message=str(exc))
    except TransientError as exc:
        return RouteResult(status="discovery_error", message=str(exc))
    # T053: an explicitly listed model that is not currently listed as free is skipped, never substituted, and
    # named in the failure message (a delisted fallback must not disappear silently).
    unlisted = [m for m in models or () if m not in free]
    if purpose == "generation":
        # T012: some models are kept for blind solve and review but never generate questions.
        free = [m for m in free if m not in settings.generation_excluded_models]
    # Writing has its own W08 rejection and audit path (ADR-029).
    verify = bool(paid or question_generation or question_validation
                  or (exclude and purpose in ("review", "independent_solve")))
    if verify and purpose in ("review", "independent_solve") and (
            not exclude or not all(paid_policy.identifier(x) for x in exclude)):
        return RouteResult(status="endpoints_unavailable", message="generator identity unavailable")
    free = [m for m in free if not any(same_model(m, x) for x in exclude)]
    free = [m for m in free if m not in avoid] + [m for m in free if m in avoid]
    plan: list[tuple[str, str, int | None]] = [(m, "free", max_tokens) for m in free]
    paid_possible = bool(settings.allow_paid and (settings.paid_policy or (
        settings.paid_model and not any(same_model(settings.paid_model, x) for x in exclude))))

    def paid_key(model, provider):
        return f"paid:{provider}|{settings.base_url}|{model}"

    endpoints = {}
    if paid is not None and paid_possible and not paid.stopped:
        if multi and seed and paid.config == settings.paid_policy:
            def cooling_now(model, provider):
                return cooldown.remaining(paid_key(model, provider)) > 0

            endpoints = {e["model"]: (e, price)
                         for e, price in paid.candidates(client, purpose, exclude, cooling_now)}
            plan = [(m, "paid", max_tokens) for m in endpoints]
        elif not multi and not settings.paid_policy and paid.model == settings.paid_model:
            catalog = client.list_models()
            matches = [m for m in catalog if m.id == settings.paid_model]
            if len(matches) == 1:
                sole = client.sole_verified_provider(settings.paid_model)
                if sole is not None:
                    provider, providers = sole
                    endpoints = {settings.paid_model: ({
                        "provider": provider,
                        "model": settings.paid_model,
                    }, paid.pricing)}
                    plan.insert(0 if seed else len(plan),
                                (settings.paid_model, "paid", max_tokens))
    if verify and plan:
        catalog = client.list_models()
        exclude = _family(catalog, exclude)
        plan = [(m, t, limit) for m, t, limit in plan
                if paid_policy.identifier(m) and paid_policy.identity(m) not in exclude]
    result.candidates = [m for m, _, _ in plan]
    if not plan:
        if multi:
            return RouteResult(status="endpoints_unavailable", message="no approved paid workflow available")
        if question_generation and models and unlisted:
            result.status = "endpoints_unavailable"
        result.paid_available = paid_possible and paid is None
        result.message = "no qualified free model available" + (
            "; paid generation available with adult approval" if result.paid_available
            else "; no paid generation without an approved authorization")
        if unlisted:
            result.message += f" (not listed as free: {', '.join(unlisted)})"
        return result

    gate = gate or BudgetGate(store, settings)
    cooling: list[str] = []
    missing = []
    limited: set[str] = set()
    tried = 0
    escalated = False
    for index, (model, tier, tokens) in enumerate(plan):  # the plan may grow by one truncation retry
        is_fallback = index > 0
        call_max_tokens = tokens or settings.max_tokens
        rate_key = model if settings.base_url == DEFAULT_BASE_URL else f"{settings.base_url}|{model}"
        question_key = f"question:{rate_key}"
        keys = (rate_key, question_key) if question_generation else (rate_key,)
        entry, price = endpoints.get(model, (None, None))
        providers: set[str] | None = None
        if multi:
            if tried >= paid_policy.MAX_ENDPOINTS:
                break
            rate_key = paid_key(model, entry["provider"])
            keys = (rate_key,)
        ticket, blocked = cooldown.admit(*keys) if tier == "free" or multi else (0, None)
        if blocked:
            (cooling if blocked == rate_key else missing).append(model)
            continue
        if verify:
            matches = [m for m in catalog if m.id == model]
            if len(matches) != 1:
                continue
            info = matches[0]
            if info.canonical_slug is not None and not paid_policy.identifier(info.canonical_slug):
                continue
            if multi and paid_policy.identity(info.canonical_slug or model) != entry["identity"]:
                continue
            allowed = {model, info.canonical_slug or model}
            if tier == "free":
                allowed.update(paid_policy.identity(x) for x in tuple(allowed))
            family = _family(catalog, allowed)
            if family & exclude:
                continue
        if multi:
            providers = client.verified_providers(model, entry["provider"])
            if not providers:
                continue
        elif tier == "paid" and entry is not None:
            providers = client.verified_providers(model, entry["provider"])
            if not providers:
                continue
        tried += 1
        reservations = []

        def reserve(tier: str = tier) -> bool:
            pending = Attempt(model, len(reservations) + 1, "error", 0, error_kind=PENDING)
            row = to_record(pending, ctx, tier, is_fallback)
            if tier == "paid":
                if not paid.admit(gate, row, call_max_tokens, messages, price):
                    return False
            elif not gate.acquire(row):
                return False
            reservations.append(row)
            return True

        def record_attempt(attempt: Attempt, record: dict[str, Any]) -> None:
            if attempt.status == "budget_blocked":
                store.add(record)
            else:
                pending = reservations[attempt.attempt - 1]
                record.update(call_id=pending["call_id"], started_at=pending["started_at"])
                if tier == "paid":
                    if attempt.error_kind in NO_CHARGE_ERROR_KINDS:
                        record["cost_usd"] = 0.0
                        record["cost_source"] = "provider_reported"
                        record["liability_usd"] = 0.0
                    else:
                        record["liability_usd"] = pending["liability_usd"]
                store.complete(record, paid if tier == "paid" else None)
            result.records.append(record)
            if purpose in ("generation", "independent_solve", "review", "repair"):
                _diagnose(attempt, record, call_max_tokens, escalated and tokens != max_tokens)

        try:
            try:
                extra = reasoning_body(client, model, purpose, question_generation) or {}
                if tier == "paid":
                    extra["provider"] = paid_policy.provider_limits(price or paid.pricing,
                                                                     entry["provider"] if entry else None)
                attempts = client.chat(model, messages, max_tokens=tokens, before_attempt=reserve, extra_body=extra)
            except (AuthenticationError, PaymentRequiredError) as exc:
                for attempt in exc.attempts:
                    record_attempt(attempt, to_record(attempt, ctx, tier, is_fallback))
                if isinstance(exc, AuthenticationError):
                    return RouteResult(status="auth_error", candidates=result.candidates, records=result.records,
                                       message=str(exc))
                if tier == "paid":
                    # Stop paid execution and tell the operator; credits are never purchased automatically.
                    paid.stop(exc.attempt.failure_category if exc.attempt else "payment_required")
                    return RouteResult(status="payment_required", candidates=result.candidates, records=result.records,
                                       message=f"{exc}; paid generation stopped, nothing purchased")
                continue

            for attempt in attempts:
                if verify and attempt.status == "ok":
                    if (attempt.model_used not in allowed or
                            paid_policy.identity(attempt.model_used) in exclude):
                        attempt.error_kind = "model_mismatch"
                    elif providers is not None and attempt.provider not in providers:
                        attempt.error_kind = "provider_mismatch"
                    if attempt.error_kind:
                        attempt.status, attempt.failure_category = "invalid_output", "invalid_output"
                        attempt.content = ""
                record_attempt(attempt, to_record(attempt, ctx, tier, is_fallback))
        finally:
            if tier == "paid" and getattr(paid, "campaign", False):
                paid.release_calls(reservations)
        final = attempts[-1]
        if final.status == "budget_blocked":
            return RouteResult(status="budget_blocked", candidates=result.candidates, records=result.records,
                               message=gate.refusal or "budget reached")
        if final.status == "ok" and final.content:
            if tier == "free" or multi:
                for key in keys:
                    cooldown.observe(key, ticket, 0)
            if verify:
                result.identities = family
            result.status, result.content, result.final, result.tier = "ok", final.content, final, tier
            return result
        if multi and final.error_kind == "http_404":
            cooldown.observe(rate_key, ticket, DEFAULT_COOLDOWN_S)
        if final.status == "rate_limited" and (tier == "free" or multi):
            cooldown.observe(rate_key, ticket, max(final.retry_after_s or 0.0, settings.rate_limit_cooldown_s))
            if cooldown.remaining(rate_key):
                limited.add(model)
        empty_cutoff = final.error_kind == "truncated" and final.visible_chars == 0
        if tier == "free" and question_generation and (final.error_kind == "http_404" or empty_cutoff):
            # Never double the cap for a reply with no visible answer. Continue to qualified fallbacks.
            cooldown.observe(question_key, ticket, DEFAULT_COOLDOWN_S)
            if cooldown.remaining(question_key):
                missing.append(model)
        elif (truncation_retry and final.error_kind == "truncated" and tier == "free" and not escalated
              and call_max_tokens < GENERATION_MAX_TOKENS_MAX):
            # T064: one retry of the same model with a larger output limit; other models keep their order.
            escalated = True
            plan.insert(index + 1, (model, tier, min(GENERATION_MAX_TOKENS_MAX, call_max_tokens * 2)))
    # Includes mixed 404, blank cutoff and 429 pools, even when a model was tried this round.
    # Keep ordinary retries for timeouts, 5xx, and other transient failures.
    if missing and all(tier == "free" and (m in missing or m in cooling or m in limited)
                       for m, tier, _ in plan):
        result.status = "endpoints_unavailable"
        result.message = "no generation endpoint available (suppressed: " + ", ".join(missing) + ")"
        result.paid_available = paid is None and paid_possible
        return result
    if cooling and not tried:
        result.status = "rate_limited"
        result.message = f"every candidate model is rate limited (cooling down: {', '.join(cooling)})"
        return result
    result.message = result.message or "all candidate models failed"
    if cooling:
        result.message += f" (rate limited, skipped: {', '.join(cooling)})"
    if paid is None and paid_possible:
        result.paid_available = True
        result.message += "; paid generation available with adult approval"
    if unlisted:
        result.message += f" (not listed as free: {', '.join(unlisted)})"
    return result
