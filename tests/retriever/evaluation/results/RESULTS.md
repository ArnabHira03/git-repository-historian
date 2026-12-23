# Results of step 12

The pass criteria in `CRITERIA.md` were fixed before tuning and have not changed.
Only the tuning questions were used to improve the retriever. The acceptance set
was run once, after the code was final. "Supplied" means the correct intents and
targets were given, so it measures retrieval without interpretation.

## Acceptance set, 50 questions

| Measure | Limit | Result | Met |
| --- | --- | --- | --- |
| Intents covered | at least 0.85 | 0.78 | no |
| Target found | at least 0.80 | 0.82 | yes |
| Ownership leader first | at least 0.80 | 0.91 | yes |
| Co-change leader first | at least 0.70 | 0.40 | no |
| Facts in the top 20 | at least 0.70 | 0.66 | no |
| Sufficient questions | at least 0.60 | 0.60 | yes |
| Stopped early | at most 0.10 | 0.10 | yes |
| Mean seconds | at most 3 | 1.29 | yes |
| Most seconds | at most 12 | 10.35 | yes |
| Mean commits read | at most 40 | 32.3 | yes |
| Facts kept by refinement | none lost | 38 to 40 | yes |
| Supplied: facts among the candidates | at least 0.90 | 1.00 | yes |
| Supplied: facts in the top 20 | at least 0.80 | 0.77 | no |
| Supplied: ownership leader first | at least 0.90 | 1.00 | yes |
| Supplied: co-change leader first | at least 0.80 | 1.00 | yes |
| Supplied: facts kept by refinement | none lost | 48 to 47 | no |

The retriever does not meet all the criteria. The acceptance set has no result from
before tuning, so it shows the final level and not an improvement.

## Before and after tuning, corrected labels

| Measure | Tuning before | Tuning after | Supplied before | Supplied after | Held out before | Held out after |
| --- | --- | --- | --- | --- | --- | --- |
| Intents covered | 26/40 | 40/40 | | | 10/20 | 16/20 |
| Target found | 23/36 | 35/36 | 36/36 | 36/36 | 12/18 | 16/18 |
| Ownership leader first | 5/8 | 8/8 | 6/8 | 8/8 | 0/4 | 2/4 |
| Co-change leader first | 1/8 | 6/8 | 4/8 | 7/8 | 1/4 | 4/4 |
| Facts in the top 20 | 24/52 | 36/52 | 34/52 | 40/52 | 14/26 | 17/26 |
| Sufficient questions | 10/24 | 17/24 | 14/24 | 17/24 | 6/12 | 7/12 |
| Stopped early | 8/24 | 3/24 | 5/24 | 2/24 | 4/12 | 4/12 |

The acceptance and held-out sets are now spent as independent evidence. Judging a
later change needs new questions.
