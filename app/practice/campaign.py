"""Supervised T055 replenishment across a frozen curriculum. Operator CLI only."""
import argparse
import json
import os
import time
import uuid
from collections import Counter
from decimal import Decimal

from psycopg.types.json import Jsonb

from app.allocation import allocate
from app.llm import aggregate, limits, paid
from app.llm.settings import LlmSettings
from app.practice import seeding, supplement
from app.practice.bank import QuestionBank
from app.practice.seed_bank import SUBJECTS, _llm_factory
from curriculum import catalog, db, importer


def curriculum(conn, base):
    return {s: {obj["workbook_code"]: obj for obj in seeding.select_objectives(
        conn, base, seeding.PracticeScope.SUBJECT_SIMULATION, s).objectives} for s in SUBJECTS}


def scope(subjects):
    return {s: {code: {e["id"]: e["ordinal"] for e in obj["evidences"]}
                for code, obj in objs.items()} for s, objs in subjects.items()}


def propose(store, client, usage, base, subjects, goal, usd, requests, warning):
    settings = client.settings
    if (not settings.allow_paid or not settings.paid_policy or goal < 1 or requests < 3
            or aggregate.money(warning) > aggregate.money(usd)
            or aggregate.money(usd) > aggregate.money(settings.paid_policy["batch"]["usd"])):
        raise ValueError("invalid campaign limits")
    workflow = paid.workflow_estimate(client, usage.token_profile(paid.HISTORY_DAYS), 1, 1)
    if workflow["status"] != "ok":
        raise paid.PaidRefused("qualified workflow unavailable")
    available = paid.spend_limit(workflow["balance"])
    if available is None or aggregate.allowance(available) < aggregate.money(usd):
        raise paid.PaidRefused("insufficient verified allowance")
    estimate = {"campaign": {"baseline": base, "subjects": scope(subjects), "target": goal,
                             "workflow": workflow}, "operations": {}, "requests": requests,
                "usd": str(usd), "warn_usd": str(warning), "revisions": [], "alerts": [],
                "policy": settings.paid_policy, "available_usd": available}
    row = store.create({"authorization_id": "PB-" + uuid.uuid4().hex[:12], "subject": "aggregate",
                        "objective_code": None, "questions": goal * len(subjects),
                        "model": "aggregate", "estimate": estimate})
    return {"id": row["authorization_id"], "per_subject": goal, "subjects": list(subjects),
            "objectives": sum(map(len, subjects.values())), "requests": requests, "usd": usd,
            "expected_one_pass_usd": round(workflow["expected_usd"] * goal * len(subjects), 8),
            "routes": {k: [(v["model"], v["provider"], v["pricing"]) for v in pool]
                       for k, pool in workflow["routes"].items()}}


def progress(conn, pid):
    # Count every linked validation including later quarantine. Old inventory never counts towards this grant.
    return conn.execute(
        """SELECT a.subject,a.objective_code,count(DISTINCT authorization_id) runs,count(i.request_id) validated,
                  max(a.created_at) > now() - interval '30 minutes' recent
           FROM llm.paid_authorization a LEFT JOIN generation.bank_batch_item i
             ON i.batch_id=a.estimate->>'batch_id'
           WHERE a.estimate->>'campaign'=%s GROUP BY a.subject,a.objective_code""", (pid,)).fetchall()


def next_plan(bank, conn, base, subjects, counts, goal):
    totals = Counter()
    runs = Counter()
    deferred = set()
    for r in counts:
        totals[r["subject"]] += r["validated"]
        runs[r["objective_code"]] += r["runs"]
        if r.get("recent") and r["runs"] >= r["validated"] + 2:
            deferred.add(r["objective_code"])
    choices = []
    cooling_gap = False
    with seeding._connect(bank.url) as ledger:
        active = {r["request_id"] for r in ledger.execute(
            """SELECT request_id FROM generation.bank_batch_item JOIN generation.bank_batch USING(batch_id)
               WHERE active AND baseline_version=%s AND review_status='pending'""", (base,))}
        for subject, objs in subjects.items():
            left = goal - totals[subject]
            if left <= 0:
                continue
            for code, obj in objs.items():
                ev = {e["id"]: e["ordinal"] for e in obj["evidences"]}
                args = conn, base, subject, code, ev, ("easy", "medium", "hard")
                rows = bank.candidates(*args, db=ledger)
                ids = {r["request_id"] for r in rows}
                rows.extend(r for r in bank.candidates(*args, include_held=True, db=ledger)
                            if r["request_id"] in active and r["request_id"] not in ids)
                priority = code in ("EL06", "M02")
                levels = ("medium",) if priority else ("mixed", "medium", "easy", "hard")
                def pool(cell):
                    return [r for r in rows if r["evidence_id"] == cell["evidence_id"]
                            and r["difficulty"] == cell["difficulty"]]
                gaps = min((supplement.match(supplement.queue.cells(allocate([obj], 5, level)), pool)[0]
                            for level in levels), key=len)
                if code in deferred:
                    cooling_gap |= bool(gaps)
                    continue
                if gaps:
                    rank = (0, not priority, runs[code], len(gaps), totals[subject], code)
                else:
                    # Depth follows projected coverage, rotating through real evidences and levels.
                    supply = Counter((r["evidence_id"], r["difficulty"]) for r in rows)
                    pairs = [(e, lv) for e in ev for lv in ("medium", "easy", "hard")]
                    pairs.sort(key=lambda pair: supply[pair])
                    gaps = [{"objective_code": code, "evidence_id": e, "evidence_ordinal": ev[e],
                             "difficulty": lv} for e, lv in pairs[:5]]
                    rank = (1, totals[subject], len(rows), runs[code], code)
                choices.append((rank, subject, gaps[:left], tuple(r["item"] for r in reversed(rows))))
    if cooling_gap and all(c[0][0] for c in choices):
        return "cooling", [], ()
    if not choices:
        if any(totals[s] < goal for s in subjects):
            return "cooling", [], ()
        return None
    _, subject, gaps, existing = min(choices, key=lambda v: v[0])
    return subject, [dict(c, cell=i) for i, c in enumerate(gaps, 1)], existing


def issue(store, pid, subject, batch, settings):
    """Issue one bounded child only under a live, explicitly approved parent."""
    with store._connect() as conn, conn.transaction():
        conn.execute(limits.LOCK)
        conn.execute("LOCK TABLE llm.paid_authorization IN SHARE ROW EXCLUSIVE MODE")
        store._expire(conn)
        parent = aggregate.locked(conn, pid)
        est = parent["estimate"]
        campaign = est["campaign"]
        state = aggregate.ledger(conn, parent)
        plan = batch["plan"]
        code = plan[0]["objective_code"]
        catalog_cells = campaign["subjects"][subject][code]
        if (not parent["live"] or parent["status"] != "approved" or parent["approver_role"] != "administrator"
                or not paid.matches(settings, parent) or batch["baseline_version"] != campaign["baseline"]
                or batch["subject"] != subject or not batch["batch_id"].startswith("supp-")
                or any(c["objective_code"] != code or catalog_cells.get(c["evidence_id"]) != c["evidence_ordinal"]
                       or c["difficulty"] not in ("easy", "medium", "hard") for c in plan)):
            raise paid.PaidRefused("campaign scope or approval changed")
        done = sum(r["validated"] for r in progress(conn, pid) if r["subject"] == subject)
        if done + len(plan) > campaign["target"]:
            raise paid.PaidRefused("subject target reached")
        if conn.execute("""SELECT 1 FROM llm.paid_authorization WHERE status IN ('approved','in_use')
                           AND (estimate->>'campaign'=%s OR (subject=%s AND objective_code=%s)
                                OR status='in_use')""", (pid, subject, code)).fetchone():
            raise paid.PaidRefused("unfinished child requires reconciliation")
        policy = limits.current(conn)
        remaining = state["remaining_usd"]
        if policy:
            remaining = min(remaining, Decimal(str(policy["policy"]["replenishment_usd"])) - state["actual_usd"])
        settings = limits.effective(settings, policy)
        cap = min(remaining, Decimal(str(settings.paid_max_usd_per_operation)), Decimal(str(settings.max_usd_per_day)))
        calls = min(state["remaining_calls"], campaign["workflow"]["calls_max"] * len(plan))
        projected_exposure = state["actual_usd"] + state["liability_usd"]
        unresolved = bool(state["unknowns"] or state["liability_usd"])
        if ((unresolved and projected_exposure >= aggregate.CONTINUE_UNTIL_USD)
                or calls < seeding.ATTEMPT_CALLS or cap <= 0):
            raise paid.PaidRefused("insufficient campaign headroom or unsettled charge")
        aid = "PA-" + uuid.uuid4().hex[:12]
        frozen = {"baseline": campaign["baseline"], "plan": plan, "max_calls": calls, "campaign": pid,
                  "batch_id": batch["batch_id"]}
        child = {**campaign["workflow"], "parent": pid, "supplement": frozen,
                 "campaign": pid, "batch_id": batch["batch_id"]}
        conn.execute("""INSERT INTO llm.paid_authorization
                        (authorization_id,status,subject,objective_code,questions,model,estimate,ceiling_usd,
                         approver_role,decided_at,expires_at)
                        VALUES (%s,'approved',%s,%s,%s,%s,%s,%s,'administrator',now(),%s)""",
                     (aid, subject, code, len(plan), child["model"], Jsonb(child), cap, parent["expires_at"]))
        return aid, frozen


def report(store, pid):
    with store._connect() as conn, conn.transaction():
        row = aggregate.locked(conn, pid)
        counts = progress(conn, pid)
        return {"id": pid, "status": row["status"], "expires": row["expires_at"], **aggregate.ledger(conn, row),
                "validated": {s: sum(r["validated"] for r in counts if r["subject"] == s) for s in SUBJECTS},
                "objectives": len([r for r in counts if r["validated"]]), "alerts": row["estimate"]["alerts"]}


def adapt(window, maximum, delay, pressured):
    if pressured:
        return max(1, window // 2), min(900, max(30, delay * 2))
    return min(maximum, window + 1), 0


def run(url, conn, store, pid, settings, base, subjects):
    bank = QuestionBank(url)
    base_limits = seeding.SetLimits.from_env()
    window, delay = min(2, base_limits.concurrency), 0
    with store._connect() as guard:
        if not guard.execute("SELECT pg_try_advisory_lock(4047,-12) AS ok").fetchone()["ok"]:
            raise paid.PaidRefused("another campaign worker is active")
        while True:
            row = store.get(pid)
            campaign = row["estimate"]["campaign"]
            if row["status"] != "approved" or campaign["subjects"] != scope(subjects) or campaign["baseline"] != base:
                raise paid.PaidRefused("campaign inactive or baseline changed")
            counts = progress(guard, pid)
            choice = next_plan(bank, conn, base, subjects, counts, campaign["target"])
            if not choice:
                guard.execute("""UPDATE llm.paid_authorization SET status='consumed',finished_at=now()
                                 WHERE authorization_id=%s AND status='approved'""", (pid,))
                break
            subject, plan, existing = choice
            if not plan:
                time.sleep(60)
                continue
            with seeding.SeedLock(url, base, subject) as lock:
                batch = supplement.create_batch(lock, row | {"subject": subject, "baseline_version": base}, plan)
                aid, frozen = issue(store, pid, subject, batch, settings)

                def opener(client, usage):
                    return paid.open_grant(store, client, usage, aid, subject, plan[0]["objective_code"],
                                           supplement=frozen)

                try:
                    n, calls, stop = seeding._generate(lock, conn, batch, plan, _llm_factory(url),
                                                        frozen["max_calls"], base_limits,
                                                        opener, {}, existing, campaign_window=window)
                finally:
                    guard.execute("""UPDATE llm.paid_authorization SET status='stopped',finished_at=now(),
                                     stop_reason='unclaimed' WHERE authorization_id=%s AND status='approved'""", (aid,))
            print(json.dumps({"objective": plan[0]["objective_code"], "generated": n, "window": window,
                              "calls": calls, "stop": stop, "batch": batch["batch_id"]}), flush=True)
            pressure = stop in ("provider_rate_limited", "provider_unavailable", "provider_discovery_error")
            if stop and not pressure and stop != "run_call_limit":
                break
            # A successful fallback may mask a 429 on the preferred endpoint.
            pressure = pressure or bool(guard.execute(
                """SELECT 1 FROM llm.usage_record WHERE authorization_id=%s
                   AND status IN ('rate_limited','timeout') LIMIT 1""", (aid,)).fetchone())
            window, delay = adapt(window, base_limits.concurrency, delay, pressure)
            if delay:
                time.sleep(delay)
    return report(store, pid)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=("propose", "run", "report"))
    p.add_argument("--authorization")
    p.add_argument("--per-subject", type=int)
    p.add_argument("--usd")
    p.add_argument("--requests", type=int)
    p.add_argument("--warning")
    args = p.parse_args()
    url = db.database_url()
    store = paid.AuthorizationStore(url)
    base = os.environ.get("CURRICULUM_BASELINE", importer.DEFAULT_VERSION)
    with catalog.open_catalog(url) as conn:
        conn.autocommit = True
        subjects = curriculum(conn, base)
        if args.command == "propose":
            client, usage, _ = _llm_factory(url)()
            try:
                out = propose(store, client, usage, base, subjects, args.per_subject, args.usd,
                              args.requests, args.warning)
            finally:
                client.close()
        elif args.command == "run":
            out = run(url, conn, store, args.authorization, LlmSettings.load(), base, subjects)
        else:
            out = report(store, args.authorization)
    print(json.dumps(out, default=str))


if __name__ == "__main__":
    main()
