from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

import pytest

from git_repository_historian.answerer.answer import explain
from git_repository_historian.answerer.models import Checked, Explanation, Writing
from git_repository_historian.answerer.prompt import RETRY_NOTE
from git_repository_historian.answerer.settings import AnswererSettings
from git_repository_historian.llm.errors import Failure, ModelError
from git_repository_historian.llm.models import Reply
from git_repository_historian.retriever.models import Retrieval
from tests.answerer.conftest import Ask
from tests.conftest import TestRepo

GOOD = {
    "facts": [{"text": "It was added.", "commits": ["C1"]}],
    "reasons": ["C1.2"],
    "inferences": [],
    "no_reason_found": False,
}
INVENTED = {**GOOD, "facts": [{"text": "It was added.", "commits": ["C9"]}], "reasons": []}
EMPTY = {**GOOD, "facts": [], "reasons": []}
SETTINGS = AnswererSettings()


@dataclass
class FakeModel:
    replies: list[Mapping[str, Any] | ModelError]
    size: int | ModelError = 20_480
    asked: list[str] = field(default_factory=list)

    def context(self) -> int:
        if isinstance(self.size, ModelError):
            raise self.size
        return self.size

    def ask(self, instruction: str, text: str, schema: Mapping[str, Any]) -> Reply:
        self.asked.append(text)
        reply = self.replies.pop(0)
        if isinstance(reply, ModelError):
            raise reply
        return Reply(reply, "fake", 100, 10, 9.0)


@pytest.fixture
def found(repo: TestRepo, ask: Ask) -> Retrieval:
    repo.commit_file("engine.py", "x = 1\n", "Add the engine\n\nIt exists because of load.")
    return ask("Why does engine.py exist?")


def run(found: Retrieval, model: FakeModel) -> Explanation:
    ticks = iter(range(100))
    return explain(found, model, SETTINGS, clock=lambda: float(next(ticks)))


def failure(kind: Failure) -> ModelError:
    return ModelError(kind, "it went wrong", command="ollama serve")


def test_a_usable_reply_is_asked_for_once(found: Retrieval) -> None:
    model = FakeModel([GOOD])
    result = run(found, model)
    assert (result.writing, result.retried, result.removed) == (Writing.WRITTEN, False, 0)
    assert result.content.reasons[0].text == "It exists because of load."
    assert result.content.facts[0].commits == (found.items[0].stored.commit.sha,)
    assert result.use is not None and result.use.estimated_tokens > 100
    assert (result.use.input_tokens, result.use.output_tokens, result.use.seconds) == (100, 10, 1)
    assert len(model.asked) == 1


@pytest.mark.parametrize("bad", [INVENTED, EMPTY, {"other": 1}])
def test_an_unusable_reply_is_retried_once(found: Retrieval, bad: dict[str, Any]) -> None:
    model = FakeModel([bad, GOOD])
    result = run(found, model)
    assert (result.writing, result.retried) == (Writing.WRITTEN, True)
    assert result.removed == (1 if bad is INVENTED else 0)
    assert result.use is not None
    assert (result.use.input_tokens, result.use.output_tokens, result.use.seconds) == (200, 20, 2)
    assert [RETRY_NOTE in text for text in model.asked] == [False, True]


def test_a_cut_reply_is_retried(found: Retrieval) -> None:
    result = run(found, FakeModel([failure(Failure.INVALID_REPLY), GOOD]))
    assert (result.writing, result.retried, result.problem) == (Writing.WRITTEN, True, None)
    assert result.use is not None
    assert (result.use.input_tokens, result.use.seconds) == (100, 2)


@pytest.mark.parametrize("bad", [INVENTED, failure(Failure.INVALID_REPLY)])
def test_two_unusable_replies_fall_back_to_the_key_commits(
    found: Retrieval, bad: dict[str, Any] | ModelError
) -> None:
    model = FakeModel([bad, bad, GOOD])
    result = run(found, model)
    assert (result.writing, result.retried) == (Writing.UNUSABLE, True)
    assert (result.content, result.selection.ranked) == (Checked(), ("C1",))
    assert len(model.asked) == 2


def test_no_reason_found_alone_is_an_answer(found: Retrieval) -> None:
    result = run(found, FakeModel([{**EMPTY, "no_reason_found": True}]))
    assert (result.writing, result.retried) == (Writing.WRITTEN, False)
    assert result.content == Checked(no_reason_found=True)


@pytest.mark.parametrize("kind", sorted(set(Failure) - {Failure.INVALID_REPLY}))
def test_a_model_failure_is_not_retried(found: Retrieval, kind: Failure) -> None:
    early = run(found, FakeModel([], size=failure(kind)))
    model = FakeModel([failure(kind), GOOD])
    late = run(found, model)
    for result in (early, late):
        assert result.writing is Writing.MODEL_FAILED
        assert result.problem is not None
        assert (result.problem.failure, result.problem.command) == (kind, "ollama serve")
        assert result.selection.ranked == ("C1",)
    assert len(model.asked) == 1


def test_a_failure_during_the_retry_keeps_what_was_used(found: Retrieval) -> None:
    result = run(found, FakeModel([INVENTED, failure(Failure.TIMED_OUT)]))
    assert (result.writing, result.retried, result.removed) == (Writing.MODEL_FAILED, True, 1)
    assert result.use is not None and result.use.input_tokens == 100


def test_an_unknown_context_is_a_model_failure(found: Retrieval) -> None:
    model = FakeModel([GOOD], size=failure(Failure.INVALID_REPLY))
    assert run(found, model).writing is Writing.MODEL_FAILED
    assert model.asked == []


def test_no_verified_commit_means_no_model_call(found: Retrieval) -> None:
    model = FakeModel([GOOD])
    result = run(replace(found, items=()), model)
    assert (result.writing, model.asked) == (Writing.NO_EVIDENCE, [])


def test_without_a_model_the_key_commits_are_kept(found: Retrieval) -> None:
    result = explain(found, None, SETTINGS)
    assert (result.writing, result.selection.ranked) == (Writing.NO_MODEL, ("C1",))


def test_a_small_context_reduces_the_evidence_or_skips_the_model(found: Retrieval) -> None:
    result = run(found, FakeModel([GOOD], size=2500))
    assert result.writing is Writing.WRITTEN
    assert result.selection.reduced
    model = FakeModel([GOOD], size=1000)
    result = run(found, model)
    assert (result.writing, model.asked) == (Writing.NO_ROOM, [])
    assert result.selection.ranked == ("C1",)


def test_an_explanation_cannot_contradict_itself(found: Retrieval) -> None:
    selection = explain(found, None, SETTINGS).selection
    with pytest.raises(ValueError, match="problem"):
        Explanation(Writing.MODEL_FAILED, selection)
    with pytest.raises(ValueError, match="content"):
        Explanation(Writing.UNUSABLE, selection, Checked(no_reason_found=True))
