"""Operator-only exact replenishment. No paid capability in the student process."""

import argparse
import json
import os
import uuid

from psycopg.types.json import Jsonb

from app.llm import aggregate, limits as live_limits, paid
from app.practice import replenishment as queue
from app.practice import seeding
from app.practice.bank import QuestionBank
from app.practice.bank_allocation import BankComposer
from app.practice.seed_bank import _llm_factory
from curriculum import catalog, db, importer


def match(target, candidates):
    """Consume distinct, D01-compatible questions in the original slot order."""
    chosen, missing = [], []
    for cell in target:
        for row in candidates(cell):
            item = row["item"]
            if all(item["item_id"] != i["item_id"] for i in chosen) and not seeding.duplicate_reason(item, chosen):
                chosen.append(item)
                break
        else:
            missing.append(cell)
    return missing, chosen


def inspect_stock(bank, conn, session):
    base, subject = session["baseline_version"], session["subject"]
    target = queue.cells(session)
    selection = seeding.select_objectives(conn, base, seeding.PracticeScope.SUBJECT_SIMULATION, subject)
    objectives = [o for o in selection.objectives if o["workbook_code"] in {c["objective_code"] for c in target}]
    count, level = session["slots_total"], session["config"]["difficulty"]
    if queue.cells(seeding.allocate(objectives, count, level)) != target:
        raise ValueError("allocation no longer matches curriculum")
    with seeding._connect(bank.url) as connection:
        active = {r["request_id"] for r in connection.execute(
            """SELECT request_id FROM generation.bank_batch_item JOIN generation.bank_batch USING(batch_id)
               WHERE active AND baseline_version=%s AND subject=%s AND review_status='pending'""", (base, subject))}
    available, projected = {}, {}
    for cell in target:
        key = (cell["objective_code"], cell["evidence_id"], cell["difficulty"])
        if key in available:
            continue
        args = (conn, base, subject, key[0], cell["evidence_ordinal"], *key[1:])
        available[key] = bank.eligible(*args)
        projected[key] = available[key] + [r for r in bank.eligible(*args, include_held=True)
                                           if r["request_id"] in active and r not in available[key]]

    def lookup(stock):
        return lambda c: stock[c["objective_code"], c["evidence_id"], c["difficulty"]]

    missing, _ = match(target, lookup(available))
    gaps, chosen = match(target, lookup(projected))
    ready = not missing and len(bank.compose(conn, base, subject, session["allocation"], None)) == count
    if ready and session["config"].get("generation") == "whole_session":
        ready = BankComposer(bank, conn, base, subject, objectives, level).compose(count) is not None
    return {"required": target, "missing": missing, "generate": gaps, "ready": ready}, chosen


def create_batch(lock, session, plan):
    # 'short' is non-current, cannot be sampled, and leaves the 100-cell plan untouched.
    return lock.verify().execute(
        """INSERT INTO generation.bank_batch (batch_id,baseline_version,subject,target,plan,status,review_seed)
           VALUES (%s,%s,%s,%s,%s,'short',%s) RETURNING *""",
        ("supp-" + uuid.uuid4().hex, session["baseline_version"], session["subject"], len(plan),
         Jsonb(plan), uuid.uuid4().hex)).fetchone()


def operate(url, conn, session, args):
    base, subject = session["baseline_version"], session["subject"]
    bank = QuestionBank(url)
    with seeding.SeedLock(url, base, subject) as lock:
        stock, existing = inspect_stock(bank, conn, session)
        queue.demand(url, session, satisfied=stock["ready"])
        if args.command == "status":
            return stock
        parent = getattr(args, "parent", None)
        plan = [dict(c, cell=i + 1) for i, c in enumerate(
            c for c in stock["generate"] if c["objective_code"] == args.objective
            and (parent or c["difficulty"] == args.difficulty))]
        if not plan or args.max_calls < seeding.ATTEMPT_CALLS:
            raise ValueError("no uncovered slots or insufficient call limit")
        scope = {"baseline": base, "required": stock["required"], "plan": plan, "max_calls": args.max_calls}
        if parent:
            scope["aggregate"] = parent
        store = paid.AuthorizationStore(url)
        factory = _llm_factory(url)
        limits = seeding.SetLimits.from_env()
        if args.command == "estimate":
            client, usage, _ = factory()
            try:
                if not client.settings.paid_policy:
                    raise paid.PaidRefused("qualified paid policy required")
                return paid.request_estimate(store, client, usage, subject, args.objective, len(plan),
                                             limits.max_requests_per_slot, supplement=scope)
            finally:
                client.close()

        def opener(client, usage):
            return paid.open_grant(store, client, usage, args.authorization, subject, args.objective, supplement=scope)

        row = store.get(args.authorization)
        if not row or row["status"] != "approved" or row["estimate"].get("supplement") != scope:
            raise paid.PaidRefused("missing, stale or unapproved supplement")
        batch = create_batch(lock, session, plan)
        result = {"objective": args.objective, "difficulty": args.difficulty, "batch_id": batch["batch_id"]}
        runtime_limit = min(args.max_calls, getattr(args, "remaining_calls", args.max_calls))
        generated, calls, stop = seeding._generate(lock, conn, batch, plan, factory, runtime_limit, limits,
                                                   opener, result, tuple(existing))
        result.update(generated=generated, calls=calls, stop=stop, ready=False)
        queue.demand(url, session, run=result)
        return result


def allocation(conn, base, subject, code, level):
    """An inventory target only. No practice session, student data or approval is created."""
    objectives = seeding.select_objectives(conn, base, seeding.PracticeScope.SUBJECT_SIMULATION, subject).objectives
    obj = next((o for o in objectives if o["workbook_code"] == code), None)
    if not obj:
        raise ValueError("unknown objective")
    return dict(seeding.allocate([obj], 5, level), baseline_version=base, subject=subject, slots_total=5,
                config={"difficulty": level})


def proposal(url, conn, base, specs, client, usage, store, usd, requests, warning):
    """Freeze individual deficits and current routes before requesting one spending decision."""
    settings = live_limits.for_store(store, client.settings)
    if (not settings.allow_paid or not settings.paid_policy or not 1 <= requests <= settings.max_requests_per_day
            or not aggregate.money(warning) <= aggregate.money(usd) <= min(
                aggregate.money(settings.paid_policy["batch"]["usd"]), aggregate.money(settings.max_usd_per_day))):
        raise ValueError("invalid aggregate limits or disabled paid policy")
    bank = QuestionBank(url)
    operations, seen = {}, set()
    parent = "PB-" + uuid.uuid4().hex[:12]
    history = usage.token_profile(paid.HISTORY_DAYS)
    available = []
    for spec in specs:
        subject, code, level, raw_calls, cap = spec.split("/")
        calls = int(raw_calls)
        if (subject, code) in seen or calls < seeding.ATTEMPT_CALLS or calls > requests:
            raise ValueError("duplicate objective or invalid call limit")
        seen.add((subject, code))
        session = allocation(conn, base, subject, code, level)
        with seeding.SeedLock(url, base, subject):
            stock, _ = inspect_stock(bank, conn, session)
        plan = [dict(cell, cell=i) for i, cell in enumerate(stock["generate"], 1)]
        if not plan:
            raise ValueError(f"{code} has no uncovered target")
        estimate = paid.workflow_estimate(client, history, len(plan), seeding.SetLimits.from_env().max_requests_per_slot)
        if estimate["status"] != "ok":
            raise paid.PaidRefused("no priced qualified workflow")
        balance = paid.spend_limit(estimate["balance"])
        if (balance is None or aggregate.allowance(balance) < aggregate.money(usd)
                or not aggregate.money(estimate["expected_usd"]) <= aggregate.money(cap) <= min(
                    aggregate.money(usd), aggregate.money(settings.paid_max_usd_per_operation))):
            raise paid.PaidRefused("insufficient verified credit or invalid operation limit")
        available.append(balance)
        scope = {"baseline": base, "required": stock["required"], "plan": plan, "max_calls": calls,
                 "aggregate": parent}
        operations["PA-" + uuid.uuid4().hex[:12]] = {
            "priority": len(operations), "subject": subject, "objective": code, "level": level, "scope": scope, "usd": cap, "estimate": estimate}
    if not operations:
        raise ValueError("explicit objectives required")
    est = {"operations": operations, "policy": settings.paid_policy, "usd": str(usd), "requests": requests,
           "warn_usd": str(warning), "alerts": [], "revisions": [], "available_usd": min(available)}
    row = store.create({"authorization_id": parent, "subject": "aggregate", "objective_code": None,
                        "questions": sum(len(o["scope"]["plan"]) for o in operations.values()),
                        "model": "aggregate", "estimate": est})
    return {"id": parent, "expires": row["expires_at"], "status": "pending", "usd": usd, "requests": requests,
            "operations": {k: {**{f: v[f] for f in ("subject", "objective", "scope", "usd")},
                               "expected_usd": v["estimate"]["expected_usd"],
                               "routes": {r: [(e["model"], e["provider"], e["pricing"]) for e in entries]
                                          for r, entries in v["estimate"]["routes"].items()}}
                           for k, v in operations.items()}}


def budget_command(url, conn, base, args):
    store = paid.AuthorizationStore(url)
    if args.command == "propose":
        client, usage, _ = _llm_factory(url)()
        try:
            return proposal(url, conn, base, args.target, client, usage, store, args.usd, args.max_calls, args.warning)
        finally:
            client.close()
    from app.llm.settings import LlmSettings
    settings = LlmSettings.load()

    def decision(action):
        return aggregate.decide(store, settings, args.authorization, action, args.approver,
                                args.usd, args.max_calls, args.reason, paid.APPROVAL_TTL)

    if args.command == "reconcile":
        parent = store.get(args.authorization)
        if not parent or "operations" not in parent["estimate"]:
            raise ValueError("unknown parent")
        readiness = {}
        for child, op in parent["estimate"]["operations"].items():
            session = allocation(conn, base, op["subject"], op["objective"], op["level"])
            if base != op["scope"]["baseline"] or queue.cells(session) != op["scope"]["required"]:
                raise ValueError("curriculum changed")
            with seeding.SeedLock(url, base, op["subject"]):
                stock, _ = inspect_stock(QuestionBank(url), conn, session)
                if stock["ready"]:
                    queue.demand(url, session, satisfied=True)
                readiness[child] = stock
        return readiness
    if args.command != "dispatch":
        return decision("status" if args.command == "balance" else args.command)
    parent = store.get(args.authorization)
    if not parent or parent["status"] != "approved" or args.approver != "administrator":
        raise paid.PaidRefused("administrator-approved aggregate required")
    results = []
    for child, op in sorted(parent["estimate"]["operations"].items(), key=lambda pair: pair[1]["priority"]):
        state = decision("status")
        if (state["remaining_calls"] < seeding.ATTEMPT_CALLS or state["remaining_usd"] <= 0
                or state["unknowns"] or state["liability_usd"] > 0):
            break
        if store.get(child)["status"] != "approved":
            continue
        session = allocation(conn, base, op["subject"], op["objective"], op["level"])
        child_args = argparse.Namespace(command="run", objective=op["objective"], difficulty=op["level"],
                                        authorization=child, max_calls=op["scope"]["max_calls"],
                                        parent=args.authorization, remaining_calls=state["remaining_calls"])
        results.append(operate(url, conn, session, child_args))
        if results[-1]["stop"]:
            break
    return {"results": results, "budget": decision("status")}


def main():
    parser = argparse.ArgumentParser()
    actions = ("propose", "approve", "dispatch", "extend", "revoke", "balance", "reconcile")
    parser.add_argument("command", choices=("status", "estimate", "run", *actions))
    parser.add_argument("--set-id")
    parser.add_argument("--target", action="append", default=[])
    parser.add_argument("--usd")
    parser.add_argument("--warning")
    parser.add_argument("--reason", default="")
    parser.add_argument("--approver", choices=("administrator",))
    parser.add_argument("--objective")
    parser.add_argument("--difficulty", choices=("easy", "medium", "hard"))
    parser.add_argument("--max-calls", type=int, default=0)
    parser.add_argument("--authorization")
    args = parser.parse_args()
    url = db.database_url()
    if args.command in actions:
        with catalog.open_catalog(url) as conn:
            conn.autocommit = True
            base = os.environ.get("CURRICULUM_BASELINE", importer.DEFAULT_VERSION)
            print(json.dumps(budget_command(url, conn, base, args), default=str))
        return
    session = queue.failed_session(url, args.set_id)
    if session["baseline_version"] != os.environ.get("CURRICULUM_BASELINE", importer.DEFAULT_VERSION):
        raise ValueError("inactive curriculum")
    with catalog.open_catalog(url) as conn:
        conn.autocommit = True
        print(json.dumps(operate(url, conn, session, args), default=str))


if __name__ == "__main__":
    main()
