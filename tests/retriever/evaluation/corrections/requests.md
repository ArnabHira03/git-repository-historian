# Corrections to the requests tuning labels

All 20 tuning questions were checked against the bare clone at `76dfda3dbbe33933fa68700320ad889a3b97aa6a`. Commits are shortened to 8 characters. The repository has no `.mailmap`, so spellings of one person were added up by hand. "Log script" means `git log --use-mailmap --no-merges -M --name-status` over the whole history, counted by path as `RULES.md` says.

| Key | Field | Before | After | Git evidence | Kind |
|---|---|---|---|---|---|
| requests-03 | targets | two paths for `sessions.py` | adds `requests/session.py` | `git log --follow --name-status -- src/requests/sessions.py`: f3190068 renames `session.py` to `sessions.py` (R091) | rule applied |
| requests-15 | commits | started at 7c271a46 | adds df419fa6 and 84434fdd | `git log --full-history --diff-filter=A -- requests/packages`: df419fa6 (2011-02-14) creates the folder with poster, 84434fdd (2011-09-17) first adds urllib3 | factual correction |
| requests-15 | reason | urllib3 is imported in 7c271a46 | folder starts with poster, urllib3 first in 84434fdd and again in 7c271a46 | `git merge-base --is-ancestor 84434fdd 7c271a46` fails, so 7c271a46 adds urllib3 again on another line | factual correction |
| requests-16 | reason | each as one wide commit | each done in one commit, with file counts | `git show --numstat cb2c8005` lists 3 files, so it is not wide | factual correction |
| requests-18 | targets | two paths for `hooks.py` | adds `requests/hooks/__init__.py` | `git log -M --diff-filter=R`: `requests/hooks.py` became `requests/hooks/__init__.py` (R061) before 07dd324e undid it | rule applied |
| requests-18 | commits | without 03c8e23d | adds 03c8e23d, listed by date | `git log -G HOOKS -p -- requests/hooks.py`: 03c8e23d cuts the list to `response` | factual correction |
| requests-18 | reason | 377078b0 cuts the defaults down to response | 03c8e23d does, 377078b0 adds `default_hooks` | `git show 377078b0 -- requests/hooks.py`: the line before the change is already `HOOKS = ('response')` | factual correction |
| requests-19 | leaders | sessions.py first, test_requests.py second | one entry with both | log script: 20 of 82 each, or 21 of 83 each when 2a6f290b (39 files) is counted | factual correction |
| requests-19 | reason | sessions.py is the top partner | tie stated with counts | same counts; models.py 15, utils.py 14 | factual correction |
| requests-21 | reason | order without counts | same order with counts | log script: 24, 15, 13, 12 and 9 of 54 | rule applied |
| requests-23 | reason | sessions.py and utils.py follow models.py | test_requests.py is second | log script: models.py 25, test_requests.py 19, sessions.py 18, utils.py 18 of 122 | factual correction |
| requests-24 | reason | 14 of 20 | 14 of 21 | `git log --no-merges --full-history -- Pipfile` gives 21; without `--full-history` Git hides one | factual correction |
| requests-25 | targets | two paths for `sessions.py` | adds `requests/session.py` | same rename as requests-03 | rule applied |
| requests-25 | leaders, reason | Kenneth Reitz, Ian Cordasco | Nate Prewitt | log script, weighted: 3.748, then 0.713, 0.685 and 0.676 from one commit each. By plain count the old leaders hold: 97 and 48 of 347 | rule applied (definition change) |
| requests-26 | leaders, reason | Kenneth Reitz | Nate Prewitt, Joren Hammudoglu | log script, weighted: 2.115 and 0.713, next 0.006. By plain count the old leader holds: 30 of 123, and 17 on the digest lines by `git log -L 124,354:src/requests/auth.py` | rule applied (definition change) |
| requests-28 | reason | 2209 of 4885 | 2214 of 4885 | `git shortlog -sne --no-merges HEAD`: 5 more commits under the spelling `☿ Kenneth Reitz` | factual correction |
| requests-29 | reason | 93 commits | 94 of 423 | `git log --no-merges --full-history -- docs/user` gives 94; without `--full-history` Git hides one | factual correction |

New fields: `basis` is `weighted` for requests-25 and requests-26, and `all_time` for requests-28 and requests-29. `facts` is filled for every why, when and evolution question.

Checked and found correct, with only `facts` added: requests-01, 04, 05, 07, 09, 10, 12, 13.
