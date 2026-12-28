# ADR-041 Supervised aggregate T055 budgets

2026-12-28. Extends ADR-039 and ADR-040 for operator replenishment.

One administrator decision authorizes an ordered, closed list of
five-question curriculum targets across subjects. Freeze gaps, baseline,
approved policy, endpoint prices and limits before approval. A parent
uses the existing L001 authorization ledger and cannot dispatch. Atomically
create its one-use children. Refuse overlapping active supplemental grants.
Recheck exact stock under the subject lock. Never fabricate a practice.

Use existing workflow cost ranking and independent validation. Each paid
attempt takes the daily admission lock, checks the live parent and shared
exposure, then reserves the child and usage record together. No external
call runs inside this transaction. Unsettled or unknown charges block
further parent spending. Keep failed and expired child costs in totals.
Only the administrator can revoke or extend absolute caps. Append revisions
without resetting consumption or changing scope. Store one low-budget
notice per revision on reservation and display through dispatch and balance.

A 24-hour nonrenewing scope cannot authorize recurring replenishment.
Recurring use requires a separate monthly policy decision. No default
production allowance, scheduler change, automatic eligibility, student
payment or purchases. No schema migration. The trusted operator boundary
and administrator attestation are the existing T055 controls. No new
identity service. See the [operator procedure](../runbooks/supplement.md).
