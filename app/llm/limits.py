"""Operator bootstrap and live limits. Policy is a ceiling, never a grant."""
import hashlib
import hmac
import json
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, field_validator

LOCK = "SELECT pg_advisory_xact_lock(4047, -11)"


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    daily_requests: int = Field(ge=0, le=2**53-1)
    daily_usd: float = Field(ge=0, lt=1_000_000, multiple_of=1e-8)
    replenishment_usd: float = Field(ge=0, lt=1_000_000, multiple_of=1e-8)
    duration_hours: int = Field(gt=0, le=(datetime.max.date() - datetime.now(timezone.utc).date()).days * 24 - 24)
    warning_percent: int = Field(ge=0, le=100)

    @field_validator("daily_usd", "replenishment_usd")
    @classmethod
    def precision(cls, value):
        number = Decimal(str(value))
        if number != number.quantize(Decimal("0.00000001")):
            raise ValueError("at most eight decimal places")
        return value


def current(conn):
    if not conn.execute("SELECT to_regclass('llm.limit_revision') AS t").fetchone()["t"]:
        return None
    row = conn.execute("SELECT * FROM llm.limit_revision ORDER BY revision DESC LIMIT 1").fetchone()
    if not row:
        raise RuntimeError("missing policy")
    return row


def effective(settings, row):
    if row is None:
        return settings
    p = row["policy"]
    return replace(settings, max_requests_per_day=p["daily_requests"], max_usd_per_day=p["daily_usd"])


def for_store(store, settings):
    if getattr(store, "backend", None) != "postgres":
        return settings
    with store._connect() as conn:
        return effective(settings, current(conn))


def duration(conn, default):
    row = current(conn)
    return timedelta(hours=row["policy"]["duration_hours"]) if row else default


def bootstrap(url, key, policy):
    if len(key) < 43:
        raise ValueError("operator key required")
    with psycopg.connect(url) as conn:
        conn.execute(LOCK)
        conn.execute("""CREATE TABLE llm.limit_revision (
            revision bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            actor text NOT NULL, policy jsonb NOT NULL, admin_digest text NOT NULL)""")
        conn.execute("""INSERT INTO llm.limit_revision(actor,policy,admin_digest)
                        VALUES ('administrator:bootstrap',%s,%s)""",
                     (Jsonb(policy.model_dump()), hashlib.sha256(key.encode()).hexdigest()))


def view(url, key, revision=None, policy=None):
    from app.llm import aggregate
    from app.llm.usage import UsageStore
    with psycopg.connect(url, row_factory=dict_row) as conn:
        if policy is not None:
            conn.execute(LOCK)
        row = current(conn)
        if not row or not hmac.compare_digest(row["admin_digest"], hashlib.sha256(key.encode()).hexdigest()):
            raise PermissionError
        if policy is not None:
            if row["revision"] != revision:
                raise ValueError("stale revision")
            row = conn.execute("""INSERT INTO llm.limit_revision(actor,policy,admin_digest)
                                  VALUES ('administrator:web',%s,%s) RETURNING *""",
                               (Jsonb(policy.model_dump()), row["admin_digest"])).fetchone()
        stamp = conn.execute("SELECT clock_timestamp() AS stamp").fetchone()["stamp"]
        day = UsageStore.snapshot(conn, stamp, True)
        p = row["policy"]
        parents = []
        for parent in conn.execute("""SELECT * FROM llm.paid_authorization WHERE estimate ? 'operations'
                AND status='approved' AND expires_at>clock_timestamp() ORDER BY created_at DESC""").fetchall():
            state = aggregate.ledger(conn, parent)
            cap = min(Decimal(str(p["replenishment_usd"])), parent["ceiling_usd"])
            parents.append({"id": parent["authorization_id"], "expires": parent["expires_at"], **state,
                            "cap": cap, "remaining_usd": max(0, cap-state["actual_usd"]-state["liability_usd"])})
        return {"revision": row["revision"], "policy": p, "updated": row["changed_at"], "day": day,
                "remaining_requests": max(0, p["daily_requests"] - day["requests"]),
                "remaining_usd": max(0, round(p["daily_usd"] - day["paid_exposure_usd"], 8)), "parents": parents}


if __name__ == "__main__":
    from curriculum import db
    bootstrap(db.database_url(), sys.stdin.readline().strip(), Policy(**json.loads(sys.argv[1])))
