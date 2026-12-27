"""Operator-qualified replenishment policy. No network access or authority to spend (ADR-040)."""

import json
import math
import re
from decimal import Decimal

ROLES = ("generation", "independent_solve", "review")
MAX_ENDPOINTS = 2


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:/+-]{1,120}", value)


def validate(policy):
    """A qualification is an operator evidence reference for this exact model/provider/role."""
    if not isinstance(policy, dict) or set(policy) - {*ROLES, "batch", "min_samples"}:
        raise ValueError("invalid paid policy")
    batch = policy.get("batch")
    if not isinstance(batch, dict) or set(batch) != {"id", "usd"} or not identifier(batch.get("id")):
        raise ValueError("paid batch id required")
    cap = batch.get("usd")
    if type(cap) not in (float, int) or not 0 < cap < math.inf or round(cap, 8) != cap:
        raise ValueError("positive paid batch ceiling required (8 decimal places maximum)")
    if type(policy.get("min_samples", 1)) is not int or policy.get("min_samples", 1) < 1:
        raise ValueError("invalid evidence threshold")
    for role in ROLES:
        pool = policy.get(role)
        if not isinstance(pool, list) or not pool:
            raise ValueError("all three paid roles require candidates")
        seen = set()
        for entry in pool:
            if not isinstance(entry, dict) or not all(identifier(entry.get(k)) for k in ("model", "provider")):
                raise ValueError("invalid paid endpoint")
            if set(entry) - {"model", "provider", "qualification", "evidence"}:
                raise ValueError("unknown endpoint field")
            model = entry["model"]
            if model in seen or model.endswith(":free") or model == "openrouter/auto":
                raise ValueError("duplicate or indirect paid model")
            seen.add(model)
            if entry.get("qualification") and not identifier(entry["qualification"]):
                raise ValueError("invalid qualification reference")
    return policy


def parse(raw):
    return validate(json.loads(raw)) if raw else None


def identity(model):
    return model.split(":", 1)[0].casefold()


def measured(entry, threshold):
    """Operator-supplied totals for a complete workflow, including failures and retries."""
    data = entry.get("evidence")
    if not threshold or not isinstance(data, dict):
        return None
    keys = ("questions", "validated", "calls", "failures", "retries", "tokens", "latency_ms", "usd")
    if any(type(data.get(k)) not in (int, float) or not 0 <= data[k] < math.inf for k in keys):
        return None
    n, ok, calls = data["questions"], data["validated"], data["calls"]
    if (n < threshold or not 0 < ok <= n <= calls or max(data["failures"], data["retries"]) > calls
            or not data["tokens"] or not data["usd"]):
        return None
    return (data["usd"] / ok, -ok / n, data["failures"] / calls, data["retries"] / calls,
            data["tokens"] / ok, data["latency_ms"] / ok)


def rank(pools, threshold):
    """Only compare measured workflows when every viable generator has sufficient evidence."""
    for role in ROLES[1:]:
        pools[role].sort(key=lambda e: e["expected"])
    viable = []
    for gen in pools["generation"]:
        validators = [next((e for e in pools[role] if e["identity"] != gen["identity"]), None)
                      for role in ROLES[1:]]
        if all(validators):
            gen["workflow_usd"] = gen["expected"] + sum(e["expected"] for e in validators)
            gen["score"] = measured(gen, threshold)
            viable.append(gen)
    use_measured = bool(viable) and all(e["score"] for e in viable)
    pools["generation"] = sorted(viable, key=lambda e: e["score"] if use_measured else e["workflow_usd"])
    return "measured" if use_measured else "estimated"


def provider_limits(price, provider=None):
    # OpenRouter max_price uses USD per million tokens and USD per request.
    return {"allow_fallbacks": False, **({"only": [provider]} if provider else {}),
            "max_price": {"prompt": float(Decimal(str(price.prompt)) * 1_000_000),
                          "completion": float(Decimal(str(price.completion)) * 1_000_000),
                          "request": price.request}}
