# ADR-043 Tutor dashboard and inherited target date

Accepted 2026-12-30 by the PO (T075).

## Context

The tutor needs one view of student progress and bank stock, with a completion target
(national exams early October 2027) and an estimate of weekly coverage. Later, other
students may share the same target.

## Decision

1. Store the target in `practice.plan_target(scope PRIMARY KEY, target_date, review_weeks, updated_at)`.
   Scope `program` is the default for every student. Scope `student:<id>` overrides it when
   student identities exist. Resolution: student row, then program row, then
   `MENTOR_PRO_TARGET_DATE`, then 2027-09-30. Review weeks default to 4 (allowed 2, 4, 6).
2. The tutor changes the target with `PUT /api/tutor/dashboard/target` (tutor check). The date must be
   in the future and after the final review period.
3. The plan is calculated in the page from server counts: mastered objectives (existing mastery rule),
   new content ends `review_weeks` before the target, 14 questions per objective, 25 % spaced review,
   pace from the last 6 weeks. These are planning estimates, not MEP performance levels.
4. "Request replenishment" inserts one `open` request (`low_inventory`, evidence `source: tutor_dashboard`).
   The pending unique index makes it idempotent. It does not generate, spend or approve; ADR-041/042
   grants and individual review still apply.

## Consequences

- No change to guarded generation modules.
- Additive table only; older writers ignore it. Rollback leaves it in place.
