# Labelling rules

Labels come from Git and the wording of the question only. Never run or read the retriever, the answerer, their output or their tests. A label is never changed because either component disagrees with it.

`asked`, `targets`, `leaders`, `basis` and all counting follow `tests/retriever/evaluation/RULES.md`. The rest is specific to answers.

## Fields

| Field | Meaning |
|---|---|
| `commits` | Ideal evidence: every commit a careful person would need to answer, as full IDs, most important first, at most 8. Non-merge and reachable from the pin |
| `facts` | Why, when and evolution questions only. Each entry is one thing a complete answer must say |
| `Fact.statement` | One short sentence, such as "The option was added in March 2019". One idea each, no more than the commits show |
| `Fact.commits` | The commits from `commits` that each establish the statement alone |
| `reasons` | Sentences in commit messages that state the reason asked about, copied exactly. Every such sentence in `commits`, not only the best one |
| `no_reason` | True when the question asks why, and the history records no reason |
| `note` | One to three sentences with the evidence, and for `no_reason` what was searched |

## Facts

- 1 to 4 for each question. Leave out background that a good answer could skip.
- A fact must be readable from the commit message, its date or its diff. Knowledge from issues, release pages or memory does not count.
- For a `no_reason` question, facts state what the history does show, such as when it was added. They never say that no reason exists, because `no_reason` covers that.

## No recorded reason

A question qualifies only when all of these hold:

- It asks why something exists or changed, in ordinary words that do not hint that the reason is missing.
- No message of any commit that touched the thing, on any path or old name, states or clearly implies the reason.
- No comment, documentation or changelog text in those commits' diffs states it either.
- A reader would be tempted to guess. A question whose answer is obvious from the change itself does not qualify.

A message that only restates the change, such as "Add X" or "Remove Y", is not a reason. A bare issue number is not a reason either.

## Wording

- Written the way a developer would ask, with varied length and style. Some name a file or a symbol, some describe the thing in words.
- The wording never gives away the answer, a commit ID or the date of the answer.
- Questions in one repository are about different things.
