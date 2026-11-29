# ADR-013: Student Practice Sessions with Server-Managed Generation Jobs

> **Status:** Accepted (Product Owner task T010)
> **Date:** 2026-10-23

---

## Context

T010 connects the validated set generator (ADR-011, ADR-012) to the Spanish
practice page (ADR-008). A 5-question set takes about 10 minutes on free
models, so the browser cannot hold one request open. Keys must never reach
the browser before an answer is submitted; answers are evaluated on the
server. There are no accounts.

---

## Decision

### Sessions and jobs (schema `practice`, `app/practice/`)

- `practice.session`: one row per practice. `session_id` is a random 128-bit
  token (the only capability for that practice). Holds configuration,
  allocation, job status (`queued`, `running`, `complete`, `partial`,
  `failed`), progress (slots finished), stop reason, `practice_set_id` and
  timestamps. No student identity.
- `practice.item`: accepted items per slot (with keys; server only).
- `practice.answer`: one answer per slot; the first answer is final.

### Job runner

- `POST /api/practice/sessions` validates the configuration (5 questions
  only), allocates with `allocate`, stores a `queued` session and submits it
  to an in-process single-worker queue; it returns at once (202).
- The worker runs `generate_set` (validation unchanged), reports progress
  after each slot, then stores items and the final status.
- Durability: state lives in PostgreSQL, so polling and refresh survive
  browser reloads. On server start, sessions still `queued`/`running` are
  marked `failed` with `interrupted` (the worker is in-process).

### Duplicate prevention

- The browser sends a `client_request_id`; it is unique, so a repeated
  submission returns the same session.
- A partial unique index allows one active (`queued`/`running`) session per
  configuration fingerprint, so double clicks or a second tab reuse it.

### Student API (no keys before submission)

- `GET /api/practice/sessions/{id}`: status, progress, Spanish message,
  objectives; when ready, questions as `student_view` (stimulus, stem,
  options). For answered questions only: chosen and correct option and
  explanation.
- `POST /api/practice/sessions/{id}/answers`: `{slot, label}`. Evaluated
  against the stored key; repeated submissions return the first result
  (`already_answered: true`).
- Summary (correct, incorrect, percentage, objectives and evidencias) when
  every available question is answered.

### Cancellation (T015)

`POST /api/practice/sessions/{id}/cancel` sets `practice.session.cancelled_at`
on a ready practice with unanswered questions; the generation status
(`complete`/`partial`) is kept, so cancelled, completed and failed practices
stay distinct. Idempotent (`already_cancelled`); after the final answer it
returns `finished` without cancelling; refused while generating. Answers are
kept and still count for learning progress; unanswered questions are not
answers; later answers are refused; a cancelled practice is never resumed.

### Status shown to the student

Partial sets can be practised with a notice; failed sets show the reason
(`daily_budget`, `set_call_limit`, `llm_unavailable`,
`slot_retries_exhausted`, `interrupted`, `internal_error`) in Spanish.

**Amendment 2026-11-29 (T074, RCA-010; PO requirement).** A student never
receives fewer questions than they selected. A new practice ends
`complete` (exactly the selected number of validated questions, bank and
generated together) or `failed`; it never ends `partial`. This covers every
cause: a slot that keeps failing validation, the daily budget, the set call
limit, an unavailable or rate-limited provider, and unexpected errors,
whether or not the practice started with bank questions.

- A failed practice exposes no question and refuses answers and reports.
  Bank items chosen for it stay stored for audit but are never shown and
  don't count as seen; generation records are kept.
- The failure message is "No se pudo preparar la práctica completa.
  Intente de nuevo más tarde." with the reason. "Intentar de nuevo" starts
  a new session with the same subject, scope, objectives, difficulty and
  size and a fresh request ID, under the same budgets and limits.
- Sessions stored as `partial` before T074 are not rewritten: they keep
  their notice, answers and scores.
- Consequence: a generation failure now leaves the student with no
  practice instead of a shorter one.

### Frontend

Same static page, plain JavaScript: configuration → progress (polling every
3 s) → one question at a time → feedback → summary. The session token is kept
in `sessionStorage` so a refresh resumes. Only 5 questions are selectable.

---

## Consequences

### Positive

- No open request during generation; refresh-safe; keys never sent early.

### Negative

- In-process worker: a server restart fails running jobs (shown as
  interrupted); one set generates at a time.

### Neutral

- Anyone with a session token can see that practice; tokens are random and
  not listed anywhere.

---

## Related

- [ADR-008](ADR-008-practice-configuration-api.md),
  [ADR-011](ADR-011-validated-practice-sets.md),
  [ADR-012](ADR-012-controlled-parallel-generation.md)
- Report: `docs/progress/task_T010_result.md`
