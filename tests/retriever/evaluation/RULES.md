# Labelling rules

Labels come from Git and the wording of the question only. Never run or read the retriever, its output, its tests or `baseline/`. A label is never changed because the retriever disagrees with it.

## Fields

| Field | Meaning |
|---|---|
| `asked` | Every intent the question asks for, and no others |
| `targets` | Paths that a correct search may land on, old names included. A folder ends in `/`. Empty when the whole project is meant |
| `commits` | Commits that carry the answer, as full IDs |
| `leaders` | Ownership and co-change only. One entry per person or partner file, strongest first, each with every spelling or old name |
| `basis` | Ownership only. Which ranking the question asks for |
| `facts` | Why, when and evolution questions only. Each entry is one thing the answer must establish, listing the commits from `commits` that each establish it alone |
| `reason` | One or two sentences with the evidence and the exact counts used |

`leaders` lists only positions that are clear in Git. When two are tied for a place, both names go in one entry.

`facts` never lists a commit outside `commits`. Commits that repeat the same evidence share one entry. A labelled commit that is only useful background appears in no entry. Every such question has at least one entry.

## Basis

| Basis | Wording | Ranking |
|---|---|---|
| `all_time` | who wrote or created it, was behind it, contributed most overall, in total, ever, most commits | Commits, each counting 1 |
| `recent` | recently, lately, currently, these days, now, this year | Commits in the 365 days before the newest author date in the repository, each counting 1 |
| `weighted` | who knows it best, whom to ask, who should review, who maintains or owns it, or no stated period | Commits, each counting `0.5 ** (age in days / 365)`, age measured from the newest author date in the repository |

## Counting

- Count non-merge commits reachable from the pinned `HEAD`, by author with `.mailmap` applied.
- Follow renames of the target. For a folder, use the folder as named, with its old names when `targets` lists them.
- Leave out automated accounts such as `dependabot[bot]`.
- Co-change counts leave out commits that touch more than 30 files, because bulk edits say nothing about two files belonging together. State the shared count and the number of commits on the target, and say so in `reason` when counting every commit would give another order.
- When a target is several files, count each file's partners over the commits that touch any of them, and never count the targets themselves as partners.
