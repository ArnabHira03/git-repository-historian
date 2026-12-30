from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

import pytest

from git_repository_historian.answerer.answer import KEY_COMMITS, NAME_A_TARGET, answer, explain
from git_repository_historian.answerer.models import (
    Answer,
    Checked,
    Citations,
    CitationStatus,
    Claim,
    Explanation,
    Writing,
)
from git_repository_historian.answerer.prompt import RETRY_NOTE
from git_repository_historian.answerer.settings import AnswererSettings
from git_repository_historian.command_common import plain
from git_repository_historian.llm.errors import Failure, ModelError
from git_repository_historian.llm.models import Reply
from git_repository_historian.retriever.models import Intent, Outcome, Retrieval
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


def test_only_descriptive_reasons_are_an_answer_without_a_retry(found: Retrieval) -> None:
    model = FakeModel([{**EMPTY, "reasons": ["C1.1"]}])
    result = run(found, model)
    assert (result.writing, result.retried, result.removed) == (Writing.WRITTEN, False, 1)
    assert result.content.no_reason_found and result.content.reasons == ()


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


def reply_to(found: Retrieval, *replies: Mapping[str, Any] | ModelError) -> Answer:
    return answer(found, FakeModel(list(replies)), SETTINGS)


def test_an_answer_lists_exactly_the_cited_commits(repo: TestRepo, ask: Ask) -> None:
    commits = [repo.commit_file("engine.py", f"x = {n}\n", f"Step {n}") for n in range(3)]
    found = ask("Why does engine.py exist?")
    fact = {"text": "It changed.", "commits": ["C2"]}
    result = reply_to(found, {**EMPTY, "facts": [fact], "no_reason_found": True})
    assert (result.outcome, result.writing) == (Outcome.RETRIEVED, Writing.WRITTEN)
    assert result.facts == (Claim("It changed.", (commits[1],)),)
    assert result.no_reason_found
    [listed] = result.commits
    assert (listed.label, listed.sha, listed.subject, listed.cited) == (
        "C2",
        commits[1],
        "Step 1",
        True,
    )
    assert result.citations == Citations(CitationStatus.NOT_CHECKED)
    assert result.notes == ()


def test_an_answer_without_citations_shows_the_key_commits(found: Retrieval) -> None:
    result = reply_to(found, {**EMPTY, "no_reason_found": True})
    assert [(commit.label, commit.cited) for commit in result.commits] == [("C1", False)]


def test_key_commits_are_limited(repo: TestRepo, ask: Ask) -> None:
    for number in range(KEY_COMMITS + 3):
        repo.commit_file("engine.py", f"x = {number}\n", f"Step {number}")
    result = answer(ask("Why does engine.py exist?"), None, SETTINGS)
    assert len(result.commits) == KEY_COMMITS
    assert [commit.date for commit in result.commits] == sorted(
        commit.date for commit in result.commits
    )


@pytest.mark.parametrize(
    ("replies", "writing", "note"),
    [
        ([INVENTED, INVENTED], Writing.UNUSABLE, "gave no usable reply"),
        ([failure(Failure.UNREACHABLE)], Writing.MODEL_FAILED, "it went wrong, so only"),
    ],
)
def test_a_model_problem_never_fails_the_question(
    found: Retrieval, replies: list[Any], writing: Writing, note: str
) -> None:
    result = reply_to(found, *replies)
    assert result.writing is writing
    assert note in result.notes[0]
    assert [commit.label for commit in result.commits] == ["C1"]
    assert (result.problem is not None) is (writing is Writing.MODEL_FAILED)


def test_removed_claims_are_reported(found: Retrieval) -> None:
    result = reply_to(found, INVENTED, GOOD)
    assert (result.removed, result.retried) == (1, True)
    assert result.notes == ("Claims by the model that did not pass the checks: 1.",)


def test_no_evidence_says_what_was_searched(found: Retrieval) -> None:
    model = FakeModel([GOOD])
    result = answer(replace(found, items=()), model, SETTINGS)
    assert (result.writing, model.asked, result.commits) == (Writing.NO_EVIDENCE, [], ())
    assert result.notes == (
        "No commit was confirmed as evidence for engine.py. 1 commit searched.",
    )


@pytest.fixture
def shared(repo: TestRepo) -> list[str]:
    commits = []
    for number in range(4):
        repo.write("a.py", f"a{number}\n")
        commits.append(repo.commit_file("b.py", f"b{number}\n", f"Both {number}"))
    return commits


def test_calculated_questions_never_call_the_model(ask: Ask, shared: list[str]) -> None:
    model = FakeModel([GOOD], size=failure(Failure.UNREACHABLE))
    found = ask("Who owns a.py and what changes together with it?")
    result = answer(found, model, SETTINGS)
    assert (result.writing, result.use, model.asked) == (None, None, [])
    assert {section.intent for section in result.sections} == {
        Intent.OWNERSHIP,
        Intent.CHANGES_TOGETHER,
    }
    assert [(commit.label, commit.sha) for commit in result.commits] == [
        ("C1", shared[2]),
        ("C2", shared[3]),
    ]


def test_a_mixed_question_shares_one_set_of_labels(ask: Ask, shared: list[str]) -> None:
    found = ask("Why does a.py exist and what changes together with it?")
    fact = {"text": "It was added.", "commits": ["C1"]}
    model = FakeModel([{**EMPTY, "facts": [fact]}])
    result = answer(found, model, SETTINGS)
    assert len(result.facts) == len(result.sections) == 1
    assert not any(line.text in model.asked[0] for line in result.sections[0].statements)
    assert "counted commits" not in model.asked[0]
    labels = [commit.label for commit in result.commits]
    assert len(set(labels)) == len(labels) == 3
    assert result.commits[0].sha == shared[0]


def test_the_calculated_part_survives_a_model_failure(ask: Ask, shared: list[str]) -> None:
    found = ask("Why does a.py exist and who owns it?")
    result = reply_to(found, failure(Failure.TIMED_OUT))
    assert result.writing is Writing.MODEL_FAILED
    assert "has the most history in a.py" in result.sections[0].statements[0].text


def test_a_target_that_is_missing_or_not_found_gets_a_fixed_reply(
    found: Retrieval, ask: Ask
) -> None:
    model = FakeModel([GOOD])
    absent = answer(ask("Why does engin.py exist?"), model, SETTINGS)
    assert absent.message is not None and "engin.py" in absent.message
    assert [path.text for path in absent.similar] == ["engine.py"]
    unnamed = answer(ask("Who has the most history?"), model, SETTINGS)
    assert unnamed.message == NAME_A_TARGET
    for result in (absent, unnamed):
        assert (result.writing, result.sections, result.commits) == (None, (), ())
    assert model.asked == []


def test_an_answer_cannot_contradict_itself(found: Retrieval) -> None:
    result = reply_to(found, GOOD)
    with pytest.raises(ValueError, match="cited"):
        replace(result, commits=())
    with pytest.raises(ValueError, match="fixed reply"):
        replace(result, message="Nothing found.")


def test_an_answer_can_be_written_as_json(found: Retrieval) -> None:
    data = json.loads(json.dumps(plain(reply_to(found, GOOD))))
    assert data["commits"][0]["date"] == found.items[0].stored.commit.author.when.date().isoformat()
    assert data["reasons"][0]["text"] == "It exists because of load."
    assert data["citations"]["status"] == "not_checked"
