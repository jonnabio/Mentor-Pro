# RCA-012 Answer positions in generated questions

Open for educational qualification. Local correction only.

## Evidence

The pilot retained 213 nonempty draft items from 227 operations. Their
keys were A 98, B 93, C 19 and D 3. Among 94 automatic passes the counts
were 41, 47, 6 and 0. These are the last saved items per operation with
an item available. They do not represent every intermediate model reply.

The model supplies ordered options, the key and rationales. The parser
normalizes the key, the checker tests consistency and the pipeline kept
the supplied order. No step controlled distribution. The bias predates
validation, and none of the three retained D drafts was accepted.
The evidence cannot isolate why individual models prefer early labels.

## Correction and regression

Apply a uniform independent permutation to eligible new drafts before
validation per ADR-010. A malformed key or rationale set is never repaired.
Avoid reordering suspected position references in prose. Text recognition
is conservative and cannot infer all implicit references. Human review
remains necessary. Bank reads and past scores are unchanged.

Local exhaustive replay on copies of 79 eligible items produced 1,896
permutations, 474 of each key. Each retained the same correct text,
rationales and stimulus. The other 15 items remained unchanged, six A and
nine B. This is a mapping check, not a new generation qualification.
Test all 24 permutations from each source key plus wrong math proof,
independent disagreement and position references in test_option_order.py.

## Phase 3D follow-up, 2026-12-26

CR-095 moved 3/8 from first to second. Its rationale still called it the
«primer número mostrado». The matcher only associated ordinals with a
short list of option nouns. Scanning for standalone Spanish ordinals
across all five prose locations avoids dependence on that vocabulary.
This deliberately retains some unrelated uses such as historical dates
or procedural steps. On the frozen 100 candidates, 25 would retain order
and 75 would be shuffle candidates. No pilot content was rewritten.

The reviewer could see the proposed key but lacked the rationales. For
example, CR-098 attributes 11 to adding one to 12. The proof checker
verifies the key against an expression and cannot establish that each
distractor follows from the claimed mistake. Rubric 1.2.0 adds the actual
rationales, objective and concepts. It asks for independent calculation,
alternative interpretations and reproduction of each distractor. Existing
score thresholds, blind solve and mathematical checks remain in force.

Offline regression fixtures cover CR-095, CR-098 and the conflicting cup
sizes in trial 228. They verify prompt contents and handling of simulated
scores. Hold qualification pending independent evaluation. The pilot
measures the older rubric only. Use new identifiers and linked hashes
for any corrections and repeat validation and human review.
