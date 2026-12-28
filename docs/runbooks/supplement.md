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

## Administrator budget

Use the same isolated operator environment for all steps. Choose a unique
batch ID, qualified paid policy and explicit ceilings. Keep daily settings
consistent across writers. Run `python -m app.practice.supplement` with
one of these commands. No paid chat is sent by a proposal.

1. `propose --usd TOTAL --max-calls COUNT --warning USD` with one
   `--target SUBJECT/CODE/LEVEL/REQUESTS/USD` per objective, in priority
   order. Each targets a five-question allocation. Include mixed if
   applicable. Review exact gaps, price snapshots, caps and parent ID.
2. After explicit administrator approval only, use
   `approve --authorization PB-ID --approver administrator --usd TOTAL --max-calls COUNT`.
   This derives the frozen one-use children in one transaction.
3. Use `dispatch --authorization PB-ID --approver administrator` during
   supervision. Read alerts and stops after each run. Re-run dispatch for
   unused children only. Investigate unresolved costs before continuing.
4. Use the same ID and role with `balance` for current exposure and
   notices. With separate administrator authorization use `extend` with
   new absolute caps and `--reason TEXT` or `revoke` to stop new sends.
   Limits cannot expand model, target or time scope. No credit purchase.
5. Obtain individual tutor decisions. Use `reconcile --authorization PB-ID`
   to check composition and retire satisfied allocations. Confirm genuine
   student success separately.

Before rollback revoke live parents, drain writers and reconcile in-flight
reservations. Do not dispatch older workers against live grants.
