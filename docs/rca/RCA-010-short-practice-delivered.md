# RCA-010: A practice delivered with fewer questions than selected

## Issue Summary

**One-line description:** a 5-question practice opened with 4 questions:
"Algunas preguntas no superaron la revisión de calidad. Se prepararon 4 de
5 preguntas; puede practicar con ellas."

**Impact:** the student got a shorter practice than selected. Production
has 6 such `partial` sessions out of 21. No data was wrong; the validation
gate worked.

**Detection:** PO report, production session `c004decd…`, 2026-11-28.

## Timeline

- 2026-11-28 15:05Z: Ciencias, one objective (C12), mixed difficulty, 5
  questions. The bank had 1 compatible question; 4 were generated.
- Slots 2–4 were accepted on the first try. Slot 5 was rejected 3 times
  (C04 near-identical options twice, F02 support terms missing once) and
  stopped at the per-slot limit of 3 requests (`slot_retries_exhausted`).
  The set used 20 of 80 calls, $0, 9 minutes.
- The session ended `partial` with 4 questions.

## Root Cause Analysis

### The 5 Whys

1. Why 4 questions? The job kept every accepted slot and marked the
   session `partial` when one slot failed.
2. Why was that allowed? ADR-013 defined partial sets as practisable with
   a notice, so a budget or quality shortfall still gave the student
   something.
3. Why wasn't it fixed by T059? T059 made the bank-only generate-on-
   shortage path complete-or-failed, but only for that path
   (`whole_session`).
4. Why does that matter here? Ciencias, Español and Estudios Sociales are
   not bank-only, so they always use the original bank-first path, which
   still ended `partial`.
5. Why did the exception path also end `partial`? It kept the bank items
   chosen at creation whenever there were any.

### Root Cause Statement

The completeness rule was applied per creation path instead of to the
session itself, so the original path kept the old "practise what passed"
contract.

## Resolution

### Permanent Fix

ADR-013 amendment (PO requirement 2026-11-29): every new practice ends
`complete` or `failed`. A failed practice exposes no questions, refuses
answers and reports, and offers "Intentar de nuevo" with the same
configuration. Bank items of a failed practice don't count as seen.
Stored partial sessions are unchanged.

**Files Changed:** `app/practice/jobs.py`, `app/practice/routes.py`,
`app/practice/bank.py`, `app/static/app.js`, `app/static/index.html`,
tests, `.github/workflows/ci.yml`.

## Regression Prevention

### Tests Added

- `test_a_short_generation_fails_with_no_usable_questions` (quality,
  budget, call limit, unavailable, rate limited)
- `test_failed_generation_is_reported` (now also checks retry and report
  refusal; includes the unexpected-error path)
- `test_a_bank_backed_practice_with_a_short_generation_fails_and_frees_its_bank_items`
- `test_historical_partial_sessions_stay_readable_and_answerable`
- `test_retry_starts_a_new_session_with_the_same_configuration`
- `test_retry_from_the_failure_screen_in_the_browser` (required CI
  browser suite)

### Regression Guard

`RCA-010` in `docs/rca/regression-guards.yaml`.

## Lessons Learned

### What could improve

- A rule about what the student receives belongs to the session, checked
  in one place, not to each way a session can be created.
