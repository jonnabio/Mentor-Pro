# T075 Implementation plan: tutor progress and bank dashboard

Status: approved by PO 2026-12-30 (prototype v2).
Decision: [ADR-043](../adr/ADR-043-tutor-dashboard-target.md).

## Goal

One tutor page that goes from general to specific:

1. Program: objectives mastered, weeks to the target date, required and
   current pace, unused questions, cells to replenish.
2. Weekly plan: mastered objectives (real, 10 weeks), required line to the
   new-content deadline, projection at the current pace.
3. Subject cards: mastery status bar, weekly need, bank stock bar, days of
   bank cover.
4. Objective table: student status and accuracy, planned week, bank cells
   per difficulty with days of cover.
5. Action panel: request replenishment (queue only), open review.
6. Replenishment queue.

## Rules (PO approved)

- Mastered = `good_proficiency` or `consolidated_mastery`.
- Target date default 2027-09-30, final review 4 weeks (2, 4 or 6).
- 14 questions per objective, 25 % spaced review, pace from last 6 weeks.
- Bank cover = unused eligible questions / served per day (14 days).
- Cell status: empty, 3 days or less replenish, 4-10 low, over 10 sufficient.

## Changes

- `app/practice/tutor_dashboard.py` (new): `plan_target` table, target
  resolution, overview, queued request, router `/api/tutor/dashboard`.
- `app/tutor_main.py`: include the router.
- `app/static/dashboard.html`, `dashboard.js` (new): the page.
- `app/static/tutor.html`: nav link "Panel general".
- `tests/app/test_tutor_dashboard.py` (new).

## Guards

RCA-011 files (`replenishment.py`, `bank.py`, `tutor_review.py`) are only
called, not modified. The request action inserts one `open` row with
trigger `low_inventory`. The pending unique index prevents duplicates. It
starts no generation, spends nothing and approves nothing. T055 grants,
campaigns, individual review and the paused scheduler stay as they are.

## Verify

New tests, tutor test suites, CI on the PR. Deploy with the `mentorpro`
release workflow (runbook section 0).
