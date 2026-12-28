# Exact supplemental replenishment

Use the released image with the supervised operator environment only.
Leave student traffic free-only, automatic eligibility off and scheduling
paused. Never use an earlier image to dispatch a supplemental grant or
enable automatic eligibility on rollback. Before rollback stop writers,
settle in-flight requests and decline or expire unused grants. No new DDL.

1. Run `python -m app.practice.supplement status --set-id SET` to
   register or reconcile a failed allocation. Only curriculum cells
   persist in the shared queue. Repetition means distinct questions.
   Identical requests share the target. Review pending items first.
2. For EL06 use `estimate` instead of `status` with the same set and
   `--objective EL06 --difficulty medium --max-calls 40`. Check five
   cells, approved endpoints, prices, request bounds and isolated USD
   0.05 batch ceiling. Obtain explicit administrator approval before
   `python -m app.llm.paid approve`. Never transfer a prior grant.
3. Use `run` with identical parameters and `--authorization ID`.
   Scope drift requires a fresh estimate. Inspect actual usage, stops
   and unresolved exposure before considering further work. A lost
   lock may leave an unlinked held attempt. Investigate before retry.
4. Tutor reviews each supplemental item individually. Non-current
   batches use existing short status to exclude them from fixed plan
   adoption, sampling and bulk approval. Repeat status after review.
   Require ready and a genuine successful practice for incident closure.
   Next M02 medium needs E1 twice and E4 once. Defer EL04.

## Aggregate administrator budget design

This is a proposed extension. Current single-operation T055 remains
mandatory. The shared batch USD cap alone grants no authority.

An administrator signs one expiring parent grant listing allowed
baseline, subjects, objectives, evidence counts, levels, qualified
endpoint identities and price caps. Set parent request and USD limits,
operation sublimits, daily and recurring monthly limits and a warning
threshold explicitly. No automatic renewal or credit purchase.
A server-side dispatcher derives one-use T055 child scopes from remaining
approved cells under a parent row lock. Enforce a unique active child per
target. No new approval per objective or per call inside that scope.

In the existing admission transaction lock the daily ledger then parent
then child. Verify version, expiry and revocation. Reserve one attempt
and worst-case charge before each send including fallback. Select the
lowest estimated qualified independent workflow within caps. Commit
before HTTP. Settle once by call ID. Retain unknown charges as liabilities.
Show actual spend, outstanding holds, remaining USD (cap less both),
attempts remaining and earliest expiry. Alert once per threshold crossing
via a transactional outbox. Stop on exhaustion. Only an administrator
may append a signed cap revision with reason and timestamp. Preserve
historical exposure across revisions. Require a fresh grant for scope
expansion. Test concurrent child creation, retry races, expiry,
revocation, alert deduplication and crash reconciliation before rollout.
