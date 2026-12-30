# T075 Implementation plan: tutor progress and bank dashboard

Status: approved by PO 2026-12-30 (prototype v2). Decision: [ADR-043](../adr/ADR-043-tutor-dashboard-target.md).

## Goal

One tutor page that goes from general to specific:

1. Program: objectives mastered, weeks to the target date, required and current pace, unused questions, cells to replenish.
2. Weekly plan: mastered objectives (real, 10 weeks), required line to the new-content deadline, projection at the current pace.
3. Subject cards: mastery status bar, weekly need, bank stock bar, days of bank cover.
4. Objective table: student status and accuracy, planned week, bank cells per difficulty with days of cover.
5. Action panel: request replenishment (queue only), open review, open practice results.
6. Replenishment queue.

## Rules (PO approved)

- Mastered = `good_proficiency` or `consolidated_mastery` (existing `mastery.classify`).
- Target date default 2027-09-30, final review 4 weeks (2, 4 or 6 allowed).
- 14 questions per objective to mastery, 25 % spaced review, current pace = last 6 weeks.
- Bank days of cover = unused eligible questions / served per day (last 14 days, student sessions).
- Cell status: empty, <=3 days replenish, 4-10 low, >10 sufficient.

## Changes

| File | Change |
|---|---|
| `app/practice/tutor_dashboard.py` (new) | `plan_target` table, target resolution, overview query, replenishment request insert, router `/api/tutor/dashboard` |
| `app/tutor_main.py` | include the router |
| `app/static/dashboard.html`, `dashboard.js` (new) | the page; token from the tutor session |
| `app/static/tutor.html` | nav link "Panel general" |
| `tests/app/test_tutor_dashboard.py` (new) | target defaults, inheritance, validation, idempotent request, overview shape |

## Guards

`replenishment.py`, `bank.py`, `tutor_review.py` (RCA-011) are only called or read, not modified.
The request action inserts an `open` row with trigger `low_inventory`; the existing unique pending index
prevents duplicates. It starts no generation, spends nothing and approves nothing: T055 grants,
campaign runs and individual tutor review stay as they are. Scheduler stays paused.

## Verify

`ruff`, the new tests, the tutor test suite, CI on the PR. Deploy with `mentorpro` release workflow (runbook section 0).
