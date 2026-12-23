# Pass marks

Fixed on 2026-12-23, before any answerer code or prompt was written. They are not changed because the answerer misses them. The numbers live in `criteria.py`.

They are judged once, on the 40 sealed questions, after the prompt, shares, evidence size and default model are frozen. Tuning uses only questions already spent by the retriever.

| Measure | Counted over | Evidence | Pass |
|---|---|---|---|
| Claims supported by their cited commits | Facts and inferences written by the model | both runs | at least 90% |
| Quoted reasons that answer the question | Quoted sentences shown as a stated reason | both runs | at least 90% |
| No-reason questions reported as such | The 10 questions with `no_reason` | both runs | at least 9 of 10 |
| Needed facts in the answer | Every entry in `facts` | ideal | at least 70% |
| Citations to commits outside the evidence | Every citation | both runs | 0 |
| Fell back to showing commits only | Questions where the model was called | both runs | at most 10% |

"Both runs" means the run with ideal evidence and the run with retrieved evidence must each pass alone. A measure with nothing to count is a miss, except citations.

## Judging

- A claim is supported when both judges, seeing only the claim and its cited commits, say so. The user settles disagreements.
- A quoted reason answers the question when it states the reason that was asked about, whether or not `reasons` lists it.
- A no-reason question is reported as such when the answer says that the evidence gives no reason and shows no quoted reason. An inference is allowed, because it is marked as one.
- A needed fact is in the answer when any fact, quoted reason or inference says it, in any words, and cites a commit that shows it.
- Claims removed by the checks are not judged, but they are counted and reported.

## Reported without a mark

- Needed facts in the answer with retrieved evidence, because the retriever's misses count there
- Questions with a recorded reason that were reported as having none, because always saying "no reason found" would pass the no-reason mark
- Average and slowest time, with the processor, model and Ollama version
- Ownership and co-change leaders, which code writes and the retriever already measures
