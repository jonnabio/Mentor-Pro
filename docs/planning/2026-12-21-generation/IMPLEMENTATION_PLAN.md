# Free generation recovery

## Evidence and scope

Seven failed sessions exhausted 63 slot attempts and 70 free calls on December 21.
A 404 primary and 429 fallback bypassed the all-rate-limited stop.

## Implementation plan

1. Check live endpoints, then screen candidates locally with curriculum-only
   prompts, zero-priced routes, capped calls and independent validation. Keep
   production unchanged until quality and release gates pass.
2. Bound repeated generation 404s independently of 429s. Stop depleted pools,
   retain ordered fallback, distinguish authentication and discovery failures.
3. Add a read-only operational check from actual generation calls. Preserve
   RCA-002 validation, RCA-006 bank behavior and RCA-010 exact counts.
4. Test recovery, routing, failure messages and monitoring. Run ACE verification.
   Record evidence, release limits and rollback in the handoff.

## Phase 3 corrective plan, December 24

1. Order cooldown observations by outbound admission. Keep unrelated routes
   independent. Success supersedes older failures and expiry permits retry.
2. Serialize the UTC count and provisional insert in the usage ledger using
   a transaction advisory lock. Commit before HTTP. Replace the provisional
   row by ID after completion. Preserve ambiguous calls and paid controls.
3. Add structured, content-free diagnostics and suppress repeated empty
   truncations. Test service isolation, bank independence and passive health.
4. Run targeted tests before the bounded free experiment, then verify ACE
   on an isolated database. Submit only a passing functional head for review.

## Phase 1 reliability scope, December 24

The PO has redirected replenishment toward economical, individually
authorized paid routes. Stop free-model experiments. Preserve deployment
settings and T055 eligibility. Review both interrupted local test runs.
Join request and monetary reservations in one admission transaction,
settle authorization and ledger together, add monetary race and rollback
tests using mocked transports, and rerun the full isolated ACE gate.

## Phase 2 authorized routing

1. Bind qualified role pools, price ceilings and a batch to the T055 estimate.
2. Rank independent workflows and bound paid fallback inside the router.
3. Charge shared batch exposure inside the daily reservation transaction.
4. Test mocked routing, independent validation, concurrency and approval.
5. Verify ACE and stop locally without live calls or integration.

## Phase 3B educational quality

1. Audit draft and accepted keys, math rejections and ambiguous pilot items.
2. Shuffle safe new drafts before all checks. Preserve original content
   and stored history. Exercise every mapping and order-sensitive cases.
3. Prepare blind Spanish review forms and separate adjudication material.
4. Verify locally. Keep paid follow-up, integration and release gated.
