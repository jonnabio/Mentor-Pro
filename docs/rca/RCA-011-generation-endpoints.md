# RCA-011 Free generation endpoints unavailable

**Open** pending genuine end-to-end production recovery. No model change
or deployment is authorized by this record.

## Reliability corrections, Phase 1

Concurrent callers previously checked daily exposure independently.
ADR-039 coordinates each T055 operation hold with its daily ledger row.
Simulated transports exercise both ceilings across independent processes,
including rollback, retries and unknown costs. Provider recovery remains
unverified.

## Phase 3 corrections, December 24

[ADR-039](../adr/ADR-039-shared-generation-reservations.md) defines
ordered cooldown outcomes and atomic per-send ledger reservations.
A mixed 404 and 429 set stops without consuming all slot retries.
A free question response cut off before any visible content suppresses
that route temporarily. A partial visible response retains the existing
single bounded increase. The health query now groups attempts by source.
Use the [experiment record](../progress/evaluations/EVAL-20261224-01.md)
for the limits of the evidence. The reliability changes do not qualify
a replacement provider.

## Incident and evidence

On 2026-12-21 at 21:05:55 to 21:08:54 UTC, seven size-five sessions
failed on v2026.11.30-1 (980cc4e). The bank supplied 14 of 35 slots.
All 21 missing slots used three requests each. Across 63 requests,
the primary returned 63 HTTP 404s and one 502. The fallback returned
six 429s before cooldown. All 70 calls were free. In request
`req-1fe5401c41604d9c`, the primary failed at 21:05:57 UTC and all
three fallback attempts at 21:06:01 UTC were rate limited.

A separate local curriculum-only screen reproduced the primary 404
(NVIDIA function missing for the upstream account) and fallback 429
(Google AI Studio temporary upstream limit). These details describe
the local responses. Historical production bodies are unavailable.
No permanent retirement or account-wide quota exhaustion is inferred.

## Cause and impact

The explicit T053 pool had no usable endpoint. The router cooled 429s,
but continued to send each missing slot to the failing 404 endpoint.
Its all-cooling stop therefore never triggered. No content reached
parsing or educational checks. T074 correctly refused incomplete sets.
Bank-only hits remained possible. The November 30 generated practice
and December 18 bank hit demonstrate different execution paths.
HTTP smoke checks cover service access and do not exercise completions.

## Prevention and recovery

The proposed ADR-009 amendment scopes temporary 404 suppression to free
question generation. Mixed endpoint exhaustion, discovery failure and
authentication failure stop new work. Concurrent calls already in flight
may finish. Worker cooldown is ephemeral and expires after five minutes
for 404s. The existing 429 policy remains independent. A successful
fallback still undergoes all normal checks. Validation, paid grants,
bank eligibility and acceptance evidence remain unchanged.

Run `scripts/dev/generation_health.sql` with read-only psql and
`-X -v ON_ERROR_STOP=1`. It reads one hour of practice outcomes and
generation calls. A provider failure with no complete generated practice
reports `PROVIDER_FAILURE`. Mixed results or other failed practices report
`DEGRADED`. No recent generated practice reports `UNKNOWN`. A bank hit
cannot produce `OK`. Check the timestamps for recovery after an outage.
Monitor worker warnings matching `generation_degraded` after deployment.
The SQL is an on-demand check. It does not install a scheduled job.

Keep paid routing off. Screen versioned free text endpoints locally with
a fixed explicit generator, a bounded request budget and no student
content. Require an independent working solve/review route. Evaluate
five evidences per subject across difficulties, check key errors and
acceptance against the baseline, and complete the human sample in the
question-evaluation skill. Only promote qualified models. Preserve the
previous generation list for rollback. A configuration change requires
the approved administrator procedure. Route code needs its own release.

Verify with smoke, then genuine generated completions and validation
records, free-only usage and budget counts. Do not create production
practice or tutor evidence. Revert the model list if availability or
quality declines. Apply the report-hold guard to any image rollback.

## Regression coverage

The RCA-011 guard covers the router, practice sets, background work and
passive health. Preserve RCA-002 math proof, RCA-006 shortages, RCA-009
navigation and RCA-010 complete-or-failed behavior. Regression tests
exercise recovery, scoped cooldown, exhausted pools, authentication,
discovery, accounting, student messages and scheduled stop propagation.

## Independent review correction, 2026-12-27

The legacy exclusion set contained listed model IDs but missed canonical
slugs in responses. Paid policy requests pinned the provider without
checking the returned provider. Check both sides of each model alias
and variant before dispatch, retain the generator family for validation
and require a matching response. For approved provider tags require a
model-specific endpoint listing. Accept display names only when they
map to exactly one tag. Ambiguous names cannot qualify an endpoint.
Reject mismatches before consuming content, retaining the actual charge
or full unknown liability. See tests/app/test_paid_routing.py.

## December 29 campaign follow-up

The first 22 supervised outcomes had 18 rejections. Last successful generator
dispatch was GPT-OSS for 15 rejections and four acceptances, Gemma for three
rejections.
Arithmetic output format, grounding, option quality and difficulty caused
failures after successful provider responses. Single-slot seeding serialized
independent work. Use bounded parallel slots within the same authorized plan,
preserve deterministic checks, avoid ambiguous examples, and verify linked slot
identity and adaptive backoff in tests/app/test_live_campaign.py. No student
recovery claim follows from this.

Independent review of #104 found the serial daily unknown-cost check blocked
a second worker during normal provider latency. Match only this live child's
active call IDs to pending rows under the same admission lock. Require the
matched amount to equal total parent liability. Never subtract it from
monetary exposure.
Release ownership even on errors. Orphaned calls and unknown costs continue to
block. Partition attempt allowances per slot to preserve solve and review capacity.
The live campaign regression synchronizes two mocked HTTP requests against
PostgreSQL.

## Math medium yield, 2026-12-31

PB-91d5a5d95359 produced no question for five Matemáticas medium cells
(M03, M04, M08, M09, M11). A replay of 487 rejected math attempts from
the last 30 days found two deterministic checker refusals of correct
form: options with one shared unit ("₡ 4 305") while `unit` was empty,
and decimal dots in `expression` ("9*3.1416/2"). Checker 1.7.1 takes the
shared option unit when `unit` is empty and reads a dot as a decimal
point unless exactly three digits follow (still ambiguous). Mixed units,
duplicate values and key mismatches still fail. Replay: 44 of 487 now
pass the math check (28 of 196 medium). The remaining medium failures are
mainly keys that differ from the computed answer, a generator accuracy
problem; the checker must keep refusing them.

### Checker 1.7.2, 2027-01-01

The medium test (grant `PB-e7e950ba8a1c`, USD 0.003, 50 calls) made 2
questions, all M04. M03, M08 and M09 failed because their options are
expressions or names. M11 failed L02 because options had no unit. ADR-045
adds expression options, a blind-solve path for non-numeric options and the
spec unit. Replay: 161 of 487 stored rejections now pass the math checks.
