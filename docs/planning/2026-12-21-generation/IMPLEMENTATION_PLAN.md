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
