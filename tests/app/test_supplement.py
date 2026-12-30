"""RCA-011 exact replenishment, isolated fixtures only."""

from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from app.practice import replenishment as queue
from app.practice import seeding, supplement
from app.practice.bank import QuestionBank
from app.practice.tutor_review import Decision, ReviewQueue
from test_bank_seeding import SYNTHETIC, FakeLlm, factory, item, url  # noqa: F401
from test_generation import catalog_conn  # noqa: F401


@pytest.mark.parametrize("code,n,stock,needs", [("EL06", 7, (), [1, 2, 3, 4, 5]), ("M02", 4, (2, 3), [1, 4, 1])])
def test_production_allocations(code, n, stock, needs):
    obj = {"workbook_code": code, "evidences": [{"id": f"E{i}", "ordinal": i} for i in range(1, n+1)]}
    target = queue.cells(seeding.allocate([obj], 5, "medium"))
    items = {i: [{"item": dict(item(i), item_id=str(i))}] for i in stock}
    lookup = lambda c: items.get(c["evidence_ordinal"], [])
    missing, _ = supplement.match(target, lookup)
    assert [c["evidence_ordinal"] for c in missing] == needs
    for i, ordinal in enumerate(needs, 4):
        items.setdefault(ordinal, []).append({"item": dict(item(i), item_id=str(i))})
    assert supplement.match(target, lookup)[0] == []


def test_exact_queue_individual_gate_and_report(url, catalog_conn, monkeypatch):
    subject = "matematicas"
    objectives = seeding.select_objectives(catalog_conn, SYNTHETIC, seeding.PracticeScope.SUBJECT_SIMULATION,
                                           subject).objectives
    obj = next(o for o in objectives if o["workbook_code"] == "M02")
    session = dict(seeding.allocate([obj], 5, "medium"), baseline_version=SYNTHETIC, subject=subject,
                   config={"generation": "whole_session", "difficulty": "medium"}, slots_total=5)
    bank = QuestionBank(url)
    inspect = lambda: supplement.inspect_stock(bank, catalog_conn, session)[0]
    queue.ensure_schema(url)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: queue.demand(url, session), range(4)))
    requests = lambda: [r for r in queue.requests(url, SYNTHETIC, subject, True)
                        if r["objective_code"] == "M02" and r["difficulty"] == "medium"]
    assert len(requests()) == 1 and requests()[0]["evidence"]["allocations"] == [queue.cells(session)]
    plan = [dict(c, cell=i) for i, c in enumerate(inspect()["generate"], 1)]
    assert len(plan) == 5
    with seeding.SeedLock(url, SYNTHETIC, subject) as lock:
        batch = supplement.create_batch(lock, session, plan)
        fake = FakeLlm([item(i) for i in range(5)])
        assert seeding._generate(lock, catalog_conn, batch, plan, factory(url, fake), 80, seeding.SetLimits())[0] == 5
    assert seeding.current_batch(url, SYNTHETIC, subject) is None
    review = ReviewQueue(lambda: url, SYNTHETIC, ((subject, subject),), lambda _: catalog_conn)
    ids = [r["request_id"] for r in seeding.links(url, batch["batch_id"])]
    assert all(r["status"] == "not_pending" for r in review.approve_many(ids))
    monkeypatch.setenv("MENTOR_PRO_AUTO_ELIGIBILITY", "off")
    state = inspect()
    assert not state["ready"] and len(state["missing"]) == 5 and not state["generate"]
    monkeypatch.setenv("MENTOR_PRO_AUTO_ELIGIBILITY", "on")
    state = inspect()
    assert state["ready"] and len(state["generate"]) == 0
    monkeypatch.setenv("MENTOR_PRO_AUTO_ELIGIBILITY", "off")
    for rid in ids:
        assert not inspect()["ready"]
        review.decide(Decision(request_id=rid, verdict="approved"))
    assert inspect()["ready"]
    queue.demand(url, session, satisfied=True)
    assert not requests()
    with psycopg.connect(url) as conn:
        conn.execute("""INSERT INTO generation.question_report
                        (request_id,item_id,content_sha256,session_id,slot,reason)
                        VALUES (%s,'fixture',%s,'supplement-test',1,'other')""", (ids[0], "0"*64))
    assert not inspect()["ready"] and len(inspect()["generate"]) == 1
