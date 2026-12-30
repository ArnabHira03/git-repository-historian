from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from typing import Any
from unittest.mock import patch

import pytest

from git_repository_historian.answerer.answer import answer
from git_repository_historian.answerer.models import Answer, AnswerCommit, Claim, Quote, Section
from git_repository_historian.answerer.settings import AnswererSettings
from git_repository_historian.citation_checker import check as module
from git_repository_historian.citation_checker.check import check_citations
from git_repository_historian.llm.models import Reply
from git_repository_historian.redaction.models import RedactedChosenCommit
from git_repository_historian.retriever.models import Retrieval
from tests.answerer.conftest import ask, store
from tests.store.conftest import Store

__all__ = ["ask", "store"]

REASON_CHECK = "git_repository_historian.answerer.reply.states_reason"


@dataclass
class OneReply:
    data: Mapping[str, Any]

    def context(self) -> int:
        return 20_480

    def ask(self, instruction: str, text: str, schema: Mapping[str, Any]) -> Reply:
        return Reply(self.data, "fake", 100, 10, 1.0)


def reply(
    facts: Mapping[str, Sequence[str]] | None = None,
    reasons: Sequence[str] = (),
    inferences: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    def claims(given: Mapping[str, Sequence[str]] | None) -> list[dict[str, Any]]:
        return [{"text": text, "commits": list(labels)} for text, labels in (given or {}).items()]

    return {
        "facts": claims(facts),
        "reasons": list(reasons),
        "inferences": claims(inferences),
        "no_reason_found": False,
    }


def answered(found: Retrieval, data: Mapping[str, Any] | None) -> Answer:
    with patch(REASON_CHECK, return_value=True):
        result = answer(found, None if data is None else OneReply(data), AnswererSettings())
    if data is not None:
        assert result.removed == 0 and not result.retried
    return result


def with_commit(given: Answer, label: str, **changes: Any) -> Answer:
    assert label in {commit.label for commit in given.commits}
    return replace(
        given,
        commits=tuple(
            replace(commit, **changes) if commit.label == label else commit
            for commit in given.commits
        ),
    )


def with_id(given: Answer, label: str, sha: str) -> Answer:
    [old] = [commit.sha for commit in given.commits if commit.label == label]

    def renamed(value: Any) -> Any:
        if value == old:
            return sha
        if isinstance(value, tuple):
            return tuple(map(renamed, value))
        if isinstance(value, Claim | Quote | Section | AnswerCommit):
            return replace(
                value, **{f.name: renamed(getattr(value, f.name)) for f in fields(value)}
            )
        return value

    names = ("facts", "inferences", "reasons", "sections", "commits")
    return replace(given, **{name: renamed(getattr(given, name)) for name in names})


@dataclass
class Opened:
    count: int = 0
    seconds: list[float] = field(default_factory=list)
    asked: list[tuple[str, ...]] = field(default_factory=list)
    version: str | None = None
    failure: BaseException | None = None
    change: Callable[[tuple[RedactedChosenCommit, ...]], tuple[RedactedChosenCommit, ...]] = (
        lambda found: found
    )


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> Iterator[Opened]:
    state = Opened()
    opening = module.open_commits

    def opener(*given: Any) -> Any:
        state.count += 1
        source = opening(*given)

        class Watched:
            policy_version = state.version or source.policy_version

            def read(
                self, commits: Sequence[str], seconds: float, /
            ) -> tuple[RedactedChosenCommit, ...]:
                state.asked.append(tuple(commits))
                state.seconds.append(seconds)
                if state.failure is not None:
                    raise state.failure
                return state.change(source.read(commits, seconds))

        return Watched()

    monkeypatch.setattr(module, "open_commits", opener)
    yield state


Check = Callable[..., Answer]


@pytest.fixture
def check(store: Store) -> Check:
    return lambda given, found, **values: check_citations(
        given, found, store.repo.path, store.options, **values
    )
