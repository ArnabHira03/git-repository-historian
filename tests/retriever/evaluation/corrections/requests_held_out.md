# Corrections to the requests held-out labels

Do not read this file while tuning the retriever.

All 10 held-out questions were checked against the bare clone at `76dfda3dbbe33933fa68700320ad889a3b97aa6a`. Commits are shortened to 8 characters. "Log script" means `git log --use-mailmap --no-merges -M --name-status` over the whole history, counted by path as `RULES.md` says.

| Key | Field | Before | After | Git evidence | Kind |
|---|---|---|---|---|---|
| requests-06 | targets | only `src/requests/sessions.py` for sessions | adds `requests/sessions.py` and `requests/session.py` | `git show --numstat 40402cd0` changes `requests/sessions.py`; f3190068 renames `session.py` | rule applied |
| requests-11 | reason | one earlier deletion, 3da2f102 | two, e8135744 and 3da2f102, undone by 30bcd55f and 0dd47525 | `git log --full-history --diff-filter=AD -- .travis.yml` | factual correction |
| requests-14 | targets | utils and sessions | adds `requests/session.py` and `requests/models.py` | f3190068 renames `session.py`; b8561cda changes `requests/models.py` | rule applied |
| requests-14 | commits, reason | started at 8da100f6 | adds b8561cda | `git log --reverse -S no_proxy -- requests`: b8561cda (2012-05-27) skips the proxy for listed hosts six months before 8da100f6; 4a01272f drops that form | factual correction |
| requests-17 | reason | ca35c847 adds the test server | ca35c847 moves it into `tests/` | message "Moved testserver to tests/"; 99825de0 created it as `dummyserver/` | factual correction |
| requests-20 | targets | two paths | adds `requests/__about__.py` | e038aad3 renames `requests/__version__.py` to it (R100) | rule applied |
| requests-20 | reason | nearly every release commit | 44 of 59 with counts for the next files | log script: HISTORY 44, `__init__.py` 11, `setup.py` 11 | rule applied |
| requests-22 | targets | `tests/testserver/` | adds `testserver/` and `dummyserver/` | 47e96c4e renames `dummyserver/`; ca35c847 and 75a9a981 move `testserver/` into `tests/` | rule applied |
| requests-22 | leaders, reason | test_testserver.py first | test_requests.py first | log script: test_requests.py 8 of 28, next four files 3 each. On the new folder alone five files tie at 3 of 15, so the old single leader was wrong either way | factual correction |
| requests-22 | commits | three commits | adds 3eeea377 and 11ad502b | `git show --name-only`: both change `test_requests.py` and `testserver/server.py` | rule applied |
| requests-27 | reason | counts 36 and 10 | weights 9.66 and 0.92 beside the counts | log script, weighted; leaders do not change | rule applied |
| requests-30 | reason | Nate Prewitt before Ian Cordasco | Ian Cordasco 18, Nate Prewitt 17 | log script: 14 as Ian Cordasco and 4 as Ian Stapleton Cordasco | factual correction |

New fields: `basis` is `weighted` for requests-27 and `all_time` for requests-30. `facts` is filled for every why, when and evolution question.

Checked and found correct, with only `facts` added: requests-02, 08.
