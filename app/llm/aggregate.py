"""Bounded T055 parent grants. Called only by the operator and the shared admission transaction."""

from decimal import Decimal

from psycopg.types.json import Jsonb

from app.llm import limits

CONTINUE_UNTIL_USD = Decimal("20")


def allowance(value):
    """External key limits can have sub-ledger precision. Never round available funds up."""
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0:
        raise ValueError("invalid provider allowance")
    return amount


def money(value):
    amount = Decimal(str(value))
    if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal("0.00000001")):
        raise ValueError("positive USD amount with at most eight decimal places required")
    return amount


def locked(conn, parent_id):
    row = conn.execute(
        """SELECT *, expires_at > clock_timestamp() AS live FROM llm.paid_authorization
           WHERE authorization_id=%s AND estimate ? 'operations' FOR UPDATE""", (parent_id,)).fetchone()
    if not row:
        raise ValueError("unknown aggregate grant")
    return row


def ledger(conn, parent):
    """Single snapshot. Settled unknowns stay in charged exposure, distinct from measured spend."""
    usage = conn.execute(
        """WITH children AS (
               SELECT * FROM llm.paid_authorization WHERE estimate->>'parent'=%s
           ) SELECT
               (SELECT coalesce(sum(spent_usd + reserved_usd),0) FROM children) exposure,
               (SELECT coalesce(sum(unknown_cost_calls),0) FROM children) unknowns,
               count(*) calls, coalesce(sum(cost_usd),0) actual
           FROM llm.usage_record JOIN children USING (authorization_id)
           WHERE llm.usage_record.status <> 'budget_blocked'""", (parent["authorization_id"],)).fetchone()
    est = parent["estimate"]
    return {"calls": usage["calls"], "remaining_calls": est["requests"] - usage["calls"],
            "actual_usd": usage["actual"], "liability_usd": usage["exposure"] - usage["actual"],
            "unknowns": usage["unknowns"], "remaining_usd": Decimal(str(est["usd"])) - usage["exposure"]}


def admit(conn, child_id, amount, tracked, active_amount=0):
    """Inside the usage reservation transaction, after the daily lock and before the child update."""
    child = conn.execute(
        """SELECT estimate->>'parent' AS parent, estimate->>'campaign' AS campaign FROM llm.paid_authorization WHERE authorization_id=%s""",
        (child_id,)).fetchone()
    if not child or not child["parent"]:
        return True
    if not tracked or not conn.info.transaction_status:
        return False
    parent = locked(conn, child["parent"])
    est = parent["estimate"]
    if (not parent["live"] or parent["status"] != "approved" or parent["approver_role"] != "administrator"
            or (child_id not in est["operations"] and not (
                est.get("campaign") and child["campaign"] == child["parent"]))):
        return False
    state = ledger(conn, parent)
    remaining = state["remaining_usd"] - money(amount)
    config = limits.current(conn)
    threshold = money(est["warn_usd"])
    if config:
        live = config["policy"]
        cap = (
            min(CONTINUE_UNTIL_USD, parent["ceiling_usd"], Decimal(str(live["replenishment_usd"])))
            if est.get("campaign")
            else min(parent["ceiling_usd"], Decimal(str(live["replenishment_usd"])))
        )
        remaining = cap - state["actual_usd"] - state["liability_usd"] - money(amount)
        threshold = cap * live["warning_percent"] / 100
    calls = state["remaining_calls"] - 1
    projected_exposure = state["actual_usd"] + state["liability_usd"] + money(amount)
    if est.get("campaign"):
        unsafe = projected_exposure >= CONTINUE_UNTIL_USD
    else:
        unsafe = state["unknowns"] or state["liability_usd"] != active_amount
    if unsafe or calls < 0 or remaining < 0:
        return False
    version = len(est["revisions"])
    if (remaining <= threshold or calls == 0) and not any(
            a["version"] == version for a in est["alerts"]):
        est["alerts"].append({"version": version, "event": "low_budget", "after_reservation_usd": str(remaining),
                              "remaining_calls": calls})
        conn.execute("UPDATE llm.paid_authorization SET estimate=%s WHERE authorization_id=%s",
                     (Jsonb(est), child["parent"]))
    return True


def decide(store, settings, parent_id, action, role, usd, requests, reason, ttl):
    """One atomic decision for all frozen targets. Extensions never add targets or reset usage."""
    if role != "administrator":
        raise ValueError("administrator required")
    with store._connect() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(4047, -11)")
        conn.execute("LOCK TABLE llm.paid_authorization IN SHARE ROW EXCLUSIVE MODE")
        store._expire(conn)
        row = locked(conn, parent_id)
        est = row["estimate"]
        if action == "status":
            return {"id": parent_id, "status": row["status"], "expires": row["expires_at"],
                    **ledger(conn, row), **{k: est[k] for k in ("usd", "requests", "revisions", "alerts")},
                    "children": conn.execute(
                        """SELECT authorization_id,subject,objective_code,status,spent_usd,reserved_usd
                           FROM llm.paid_authorization WHERE estimate->>'parent'=%s""", (parent_id,)).fetchall()}
        if not row["live"] or row["status"] != ("pending" if action == "approve" else "approved"):
            raise ValueError("aggregate expired or already decided")
        if action == "revoke":
            conn.execute("""UPDATE llm.paid_authorization SET status='stopped',stop_reason='administrator_revoked',
                            finished_at=now() WHERE (authorization_id=%s OR estimate->>'parent'=%s)
                            AND status IN ('approved','in_use')""", (parent_id, parent_id))
            return {"id": parent_id, "status": "revoked"}
        if est.get("campaign") and action == "extend" and money(usd) > CONTINUE_UNTIL_USD:
            raise ValueError("campaign may extend only to USD 20")
        config = limits.current(conn)
        if config:
            settings = limits.effective(settings, config)
            ttl = limits.duration(conn, ttl)
            if money(usd) > Decimal(str(config["policy"]["replenishment_usd"])):
                raise ValueError("above administrator replenishment limit")
        if (not settings.allow_paid or not settings.paid_policy or settings.paid_policy != est["policy"]
                or not isinstance(requests, int) or requests < 1 or requests > settings.max_requests_per_day):
            raise ValueError("invalid aggregate policy or limits")
        if est.get("campaign") and action == "extend":
            if money(usd) > min(money(settings.max_usd_per_day),
                                CONTINUE_UNTIL_USD, allowance(est["available_usd"])):
                raise ValueError("invalid aggregate policy or limits")
        elif money(usd) > min(money(settings.max_usd_per_day), money(est["policy"]["batch"]["usd"]),
                              allowance(est["available_usd"])):
            raise ValueError("invalid aggregate policy or limits")
        if action == "extend":
            if est.get("campaign"):
                if (not reason.strip() or money(usd) > CONTINUE_UNTIL_USD
                        or money(usd) < money(est["usd"]) or requests < est["requests"]
                        or (money(usd) == money(est["usd"]) and requests == est["requests"])):
                    raise ValueError("campaign may extend only to USD 20 and requires a larger cap")
            elif (not reason.strip() or money(usd) < money(est["usd"]) or requests < est["requests"]
                    or (money(usd) == money(est["usd"]) and requests == est["requests"])):
                raise ValueError("increase a cap and supply a reason")
        elif action == "approve":
            if requests != est["requests"] or money(usd) != money(est["usd"]):
                raise ValueError("confirm exact estimated caps")
            if est.get("campaign"):
                for subject, codes in est["campaign"]["subjects"].items():
                    if conn.execute(
                        """SELECT 1 FROM llm.paid_authorization WHERE status IN ('approved','in_use')
                           AND ((subject=%s AND objective_code=ANY(%s) AND estimate ? 'supplement')
                                OR (estimate->'campaign'->'subjects') ? %s)""",
                        (subject, list(codes), subject)).fetchone():
                        raise ValueError("active authorization overlaps campaign")
            for child_id, op in est["operations"].items():
                if conn.execute(
                    """SELECT 1 FROM llm.paid_authorization WHERE status IN ('approved','in_use')
                       AND ((subject=%s AND objective_code=%s AND estimate ? 'supplement')
                           OR (estimate->'campaign'->'subjects'->%s) ? %s)""",
                    (op["subject"], op["objective"], op["subject"], op["objective"])).fetchone():
                    raise ValueError("active authorization for this objective")
                if money(op["usd"]) > money(settings.paid_max_usd_per_operation):
                    raise ValueError("operation cap exceeds configuration")
                scope = op["scope"]
                conn.execute(
                    """INSERT INTO llm.paid_authorization
                       (authorization_id,status,subject,objective_code,questions,model,estimate,ceiling_usd,
                        approver_role,decided_at,expires_at)
                       VALUES (%s,'approved',%s,%s,%s,%s,%s,%s,'administrator',now(),now()+%s)""",
                    (child_id, op["subject"], op["objective"], len(scope["plan"]), op["estimate"]["model"],
                     Jsonb({**op["estimate"], "supplement": scope, "parent": parent_id}), op["usd"], ttl))
        else:
            raise ValueError("invalid decision")
        stamp = conn.execute("SELECT clock_timestamp() AS stamp").fetchone()["stamp"]
        est["revisions"].append({"at": stamp.isoformat(), "action": action, "role": role, "reason": reason,
                                 "usd": str(usd), "requests": requests})
        est.update(usd=str(usd), requests=requests)
        conn.execute("""UPDATE llm.paid_authorization SET estimate=%s,ceiling_usd=%s,status='approved',
                        approver_role='administrator',decided_at=coalesce(decided_at,now()),
                        expires_at=CASE WHEN status='pending' THEN now()+%s ELSE expires_at END
                        WHERE authorization_id=%s""", (Jsonb(est), usd, ttl, parent_id))
        return {"id": parent_id, "status": "approved", "operations": list(est["operations"])}
