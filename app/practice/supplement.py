"""Operator-only exact replenishment. No paid capability in the student process."""

import argparse
import json
import os
import uuid

from psycopg.types.json import Jsonb

from app.llm import paid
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
        plan = [dict(c, cell=i + 1) for i, c in enumerate(
            c for c in stock["generate"] if c["objective_code"] == args.objective
            and c["difficulty"] == args.difficulty)]
        if not plan or args.max_calls < seeding.ATTEMPT_CALLS:
            raise ValueError("no uncovered slots or insufficient call limit")
        scope = {"baseline": base, "required": stock["required"], "plan": plan, "max_calls": args.max_calls}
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
        generated, calls, stop = seeding._generate(lock, conn, batch, plan, factory, args.max_calls, limits,
                                                   opener, result, tuple(existing))
        result.update(generated=generated, calls=calls, stop=stop, ready=False)
        queue.demand(url, session, run=result)
        return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("status", "estimate", "run"))
    parser.add_argument("--set-id", required=True)
    parser.add_argument("--objective")
    parser.add_argument("--difficulty", choices=("easy", "medium", "hard"))
    parser.add_argument("--max-calls", type=int, default=0)
    parser.add_argument("--authorization")
    args = parser.parse_args()
    url = db.database_url()
    session = queue.failed_session(url, args.set_id)
    if session["baseline_version"] != os.environ.get("CURRICULUM_BASELINE", importer.DEFAULT_VERSION):
        raise ValueError("inactive curriculum")
    with catalog.open_catalog(url) as conn:
        conn.autocommit = True
        print(json.dumps(operate(url, conn, session, args), default=str))


if __name__ == "__main__":
    main()
