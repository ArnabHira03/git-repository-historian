from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from git_repository_historian.answerer.models import Answer
from git_repository_historian.citation_checker.compare import compare_commit, compare_quote
from git_repository_historian.citation_checker.remove import checked_answer
from git_repository_historian.citation_checker.source import open_commits
from git_repository_historian.redaction.errors import RedactionError
from git_repository_historian.redaction.models import RedactedChosenCommit
from git_repository_historian.retriever.models import Retrieval
from git_repository_historian.store.sync import IndexOptions

CHECK_SECONDS: Final = 30.0
UNEXPECTED: Final = "the check failed unexpectedly"


@dataclass(frozen=True, slots=True)
class _Reading:
    commits: Mapping[str, RedactedChosenCommit] = field(default_factory=dict)
    rules_changed: bool = False
    failure: str | None = None


def check_citations(
    answer: Answer,
    retrieval: Retrieval,
    repository: str | os.PathLike[str],
    options: IndexOptions | None = None,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> Answer:
    listed = tuple(commit.sha for commit in answer.commits)
    if not listed:
        return answer
    reading = _read(listed, retrieval, repository, options or IndexOptions(), clock)
    commits = [
        compare_commit(
            commit, reading.commits.get(commit.sha), reading.rules_changed, reading.failure
        )
        for commit in answer.commits
    ]
    found = {item.commit: item for item in commits}
    quotes = [
        compare_quote(quote, found[quote.commit], reading.commits.get(quote.commit))
        for quote in answer.reasons
    ]
    return checked_answer(answer, commits, quotes, reading.rules_changed)


def _read(
    listed: Sequence[str],
    retrieval: Retrieval,
    repository: str | os.PathLike[str],
    options: IndexOptions,
    clock: Callable[[], float],
) -> _Reading:
    end = clock() + CHECK_SECONDS
    changed = False
    try:
        source = open_commits(repository, retrieval.repository_id, options)
        changed = source.policy_version != retrieval.policy_version
        found = source.read(listed, max(0.0, end - clock()))
    except RedactionError as error:
        return _Reading(
            rules_changed=changed, failure=str(error.args[0]) if error.args else UNEXPECTED
        )
    except Exception:
        return _Reading(rules_changed=changed, failure=UNEXPECTED)
    return _Reading({commit.sha: commit for commit in found}, changed)
