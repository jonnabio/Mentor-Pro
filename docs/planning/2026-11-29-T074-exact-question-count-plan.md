# T074 Plan: Exact Question Count

- **Requirement (PO, 2026-11-29):** a student never receives fewer
  questions than they selected.
- **Root cause:** [RCA-010](../rca/RCA-010-short-practice-delivered.md)
- **Decision:** ADR-013 amendment, 2026-11-29

## Analyze

- Two creation paths: bank-only with generate-on-shortage (T059, already
  complete or failed) and the default bank-first path (ADR-014), whose job
  keeps whatever passed and ends `partial`. Español, Ciencias and
  Estudios Sociales always use the default path.
- The job's exception path also ended `partial` when bank items existed.
- Bank items chosen at creation are stored before generation, so a failed
  practice still has rows in `practice.item`. Readers: session view and
  answers (already gated on status), reports (not gated), seen-question
  history (not gated).

## Plan

1. `jobs.py`: a result short of `slots_total`, or an exception, ends
   `failed` with no generated items. Drop the `whole_session` special
   case.
2. `routes.py`: one failure message ("No se pudo preparar la práctica
   completa…"); the partial message stays for stored sessions. The session
   view gets `retry` (the stored configuration) for failed, not cancelled
   sessions. Reports on a session that isn't `complete` or `partial` get
   409 `not_ready`.
3. `bank.py`: `seen_questions` ignores failed sessions.
4. Client: "Intentar de nuevo" on the failure screen posts `retry` with a
   fresh request ID; disabled while in flight.
5. No schema change, no migration, no change to existing rows.

## Unchanged

Validation and duplicate checks, report holds (T072), reported-question
scoring (T073), allocation, budgets, concurrency, free-only generation,
bank-only sizes, the 100-cell plan.

## Verify

- API tests for every shortfall cause, with empty and partly filled bank.
- Historical partial sessions: readable, answerable, cancellable, scored.
- Retry: same configuration, new session, idempotent per request ID, same
  job path.
- Browser test for the retry button, in the required CI browser suite.
- Full `verify.sh` and exact-head CI.
