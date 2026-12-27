# ADR-039 Shared request reservations and ordered cooldowns

Proposed 2026-12-24. Amends ADR-012 and ADR-009. RCA-011 remains open.

## Context

Two independent gates could each spend the last daily request. A slow
404 could suppress an endpoint after a more recent request succeeded.
Synthetic HTTP transports reproduced both races.

## Budget decision

Keep the per-set lock and cap. Before each chat attempt, including retries,
fallbacks and larger-output attempts, reserve in the shared usage ledger.
Under READ COMMITTED take PostgreSQL transaction advisory lock (4047, -11),
read database time after admission, count current UTC day usage and insert
a provisional record if allowed. Commit and close before external I/O.
All workers sharing the budget must use the same database and ceiling.

Use error status and error_kind reservation_pending. Finalize once by
call ID, preserving the reservation day. A timeout or ambiguous write
never refunds an attempt. A process crash can consume capacity without
transmission. A provisional row cannot prove a provider failure.
Budget refusals are recorded as budget_blocked and do not count.

T055 approval remains mandatory. Reserve reported-price exposure using
the larger of the historical input allowance and serialized prompt bytes
plus the output limit. This assumes catalog pricing and token bounds.
Commit the operation hold and daily ledger insert as one transaction.
Settle both together using reported charges. Retain the reservation for
ambiguous failures. A successful call with unknown cost blocks further
paid admission for the UTC day. No DDL or payment activation.

Coordinate all senders at rollout. Legacy workers can read the rows but
do not participate in admission locking. The atomicity guarantee requires
all writers to upgrade. Leave pending rows intact on rollback.

## Cooldown decision

Issue an increasing process-local ticket per model invocation, including
its bounded HTTP retries. Per key, the newest admitted definitive outcome
wins regardless of arrival order. Retain the ordering watermark after
expiry. Success clears applicable deadlines. A 429 uses the existing
bounded rate-limit policy per API endpoint and model. A 404 or truncated
reply with no visible output sets a separate five-minute deadline for
free question generation on that endpoint and model. Other models and
review, solve and writing routes stay independent of question suppression.
The next request after expiry can retry. Already admitted calls may finish.

## Diagnostics and qualification

Emit allowlisted metadata with null for absent measurements. Never log
prompt, reply or hidden reasoning content. Group calls by source. Keep
generation outcomes separate from HTTP liveness and bank-only practices.
Require catalog confirmation for reasoning controls. An explicit per-model
disable setting is local to a qualification client and defaults to empty.

Preserve ADR-014 eligibility, educational checks, report holds and exact
practice sizes. See the [experiment](../progress/evaluations/EVAL-20261224-01.md).

## Amendment for authorized bank replenishment

[ADR-040](ADR-040-authorized-bank-routing.md) governs paid-first seeding
under a claimed T055 grant, qualified independent role pools and shared
batch ceilings. Free student routing and tutor release gates are unchanged.
