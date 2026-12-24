# ADR-040 Cost-aware paid routing for authorized bank replenishment

Accepted policy, 2026-12-24. Amends ADR-009 and ADR-039. No operational
activation. ADR-014 and the tutor release gates remain in force.

## Scope and approval

T053 continues to route free practice requests. Only the operator seeding
path supplies an adult-approved T055 grant for a subject, objective and
bounded number of questions. With a grant, seed generation prioritizes
paid capacity. Without a grant there are no paid requests. A tutor must
still release held items through the existing process. Payment grants
neither educational acceptance nor student eligibility.

## Configuration contract

Keep the existing enable flag, daily USD limit, daily request limit and
operation ceiling. Legacy OPENROUTER_PAID_MODEL remains supported when
OPENROUTER_PAID_POLICY is absent. Legacy seeding tries the approved
model first and uses independent free validators when needed. Use the new
policy for a pilot spanning multiple approvals.

OPENROUTER_PAID_POLICY is an optional single JSON object. Its presence
supersedes the legacy model. No paid model or credit amount ships enabled.
The following describes required fields without setting a production cap.

- `batch` contains a stable `id` and positive aggregate `usd` ceiling.
  Use the same ID and ceiling for all approvals in a pilot, across UTC
  days and objectives. Changing the ID starts a separate accounting scope.
- `generation`, `independent_solve` and `review` are independent arrays.
  Each entry names one exact `model`, one OpenRouter `provider` slug
  and a `qualification` evidence ID. No duplicate model within a role.
  Missing evidence excludes the endpoint. Operators must verify the
  referenced evaluation for that role, model and provider, including
  structured completeness, educational accuracy and reliability.
  The application trusts this operator attestation.
- Optional `min_samples` selects the evidence threshold. Generator
  `evidence` totals cover comparable complete workflows, including failed
  attempts. Use `questions`, `validated`, `calls`, `failures`, `retries`,
  `tokens`, `latency_ms` and `usd`. Include all costs and exclude
  unreconciled samples. No live learning or automated promotion.

## Routing decision

Estimate the mean workflow price from recent role token history and
catalog prices. Rank each generator with its cheapest independent solve
and review. Exact deterministic proofs may skip a solve under RCA-002.
Use measured USD per validated question only when every viable generator
has sufficient evidence. Break ties by higher acceptance, lower failure
and retry rates, fewer tokens and lower latency per validated question.
Configuration order breaks remaining ties. Validators use estimated cost.

Persist the policy, routes, ranking and price snapshots in the existing
T055 estimate. A changed policy requires fresh approval. Refresh the
catalog at each role, rejecting delisted models, price increases, changed
canonical identities and cooled endpoints. Re-rank eligible routes after
price decreases. Exclude requested and resolved generator IDs, suffix
variants and catalog aliases from validation. Reject mismatched results.

Try at most two eligible models per role invocation. Existing bounded HTTP
retries apply to each. Pin the approved provider and disable provider
fallback. Apply [OpenRouter price filters][prices] in USD per million
input and output tokens plus USD per request. Exclude separately priced
reasoning from the new policy because it lacks an independent filter.
Discovery failure closes the paid route. No automatic credit purchase.

## Accounting and operations

ADR-039 reservations cover each attempt before HTTP. The same transaction
checks batch exposure as spent plus outstanding holds on all matching
authorizations, including expired ones. Unknown charges retain their
liability. All workers must share the database and budget configuration.
Join usage by authorization ID to its estimate for batch and role context.
No schema change. Refreshing the catalog adds latency per role.

Require an explicit monthly ceiling before recurring paid replenishment.
Daily caps and separate batch IDs alone cannot bound monthly commitments.
A future PO decision must specify the amount and reset calendar. Keep
recurring paid work disabled. No live qualification or deployment here.

[prices]: https://openrouter.ai/docs/guides/routing/provider-selection
