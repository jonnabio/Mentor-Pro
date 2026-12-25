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
