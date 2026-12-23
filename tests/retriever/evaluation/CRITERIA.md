# Pass criteria

Fixed on 2026-12-22, before any tuning and before the acceptance questions were run. They are not changed because the retriever misses them. The numbers live in `criteria.py`.

They are judged once, at the end, on the fresh acceptance set. Tuning questions guide the work, and the old held-out questions are reported as totals only.

| Measure | Pass |
|---|---|
| Every asked intent recognised | 85% of questions |
| A right target found, counting an unlocated one as missed | 80% of questions with a target |
| Ownership: right person first, in the ranking the question asks for | 80% |
| Co-change: right partner first | 70% |
| Needed facts with at least one commit in the top 20 | 70% |
| Questions with every needed fact in the top 20 | 60% |
| Stopped as "requirements met" with a known fact still unread | at most 10% |
| Mean time, slowest question, mean commits read | 3 s, 12 s, 40 |
| Refinement | never fewer facts in the top 20 than before it |

With the right intents and targets supplied:

| Measure | Pass |
|---|---|
| Needed facts among the candidates | 90% |
| Needed facts in the top 20 | 80% |
| Ownership, right person first | 90% |
| Co-change, right partner first | 80% |

Scale, 20,000 commits: 5 s before patches, 15 s in all, 200 MB peak, for every question in `tests/retriever/test_retriever_scale.py`.

Recall of all labelled commits is reported without a mark, because several commits can carry the same evidence. A fact counts as found when any one of its interchangeable commits is.
