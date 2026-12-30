# ADR-042 Live API limits and supervised campaigns

Accepted 2026-12-29 under the PO decision for private operation.
Extends ADR-041.

After verified backup and simultaneous writer upgrade, bootstrap
app.llm.limits once with a random administrator key on stdin and the
initial JSON policy as argument. Keep the key outside the app. Only the
tutor gateway with both credentials may append policy revisions. Display
posted charges, liabilities, room and warnings on refresh. Serialize
updates with reservations. Existing requests retain their liabilities.
Lowering caps constrains new work immediately. Raising them never extends
a T055 grant. Duration applies to new grants.
Reduce ceilings before public access. Zero daily allowance pauses dispatch.

Use app.practice.campaign propose, app.practice.supplement approve as
administrator, then campaign run and report with the same PB identifier
and qualified routing policy. One worker derives bounded supplemental
children from a frozen curriculum, counting new validations separately
per subject. Defer repeatedly unsuccessful objectives for 30 minutes.
Pending items forecast coverage only. Preserve original plans, student
free-only routing, individual tutor review and student holds. Stop on
uncertain charges. After interruption reconcile open children before
resuming. For rollback stop the worker, settle or retain liabilities and
revoke live grants before reverting all writers together.
Leave the additive limit_revision ledger intact. Older writers use environment limits.
Campaign generation continues for unresolved or interrupted holdings while aggregate
exposure remains below USD 20. At USD 20 or above, new paid attempts stop.

## Concurrent slots within a child

Maintain one operator and one active child. Split its call allowance between
concurrent slots before dispatch. Use the shared database gate on every
request and settlement.
While the child owns a pending HTTP call, its recorded maximum remains reserved.
It is distinguishable from an orphan by its in-memory call ID. Require exact
aggregate liability reconciliation. Discard ownership on all exits, including
transport failure. No database lock spans provider I/O. Restart cannot recreate
ownership by reading rows.
