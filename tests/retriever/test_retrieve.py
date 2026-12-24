from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import pytest

from git_repository_historian.analysers.models import NoteKind as HistoryNoteKind
from git_repository_historian.redaction.models import MARKER
from git_repository_historian.redaction.wrapper import RedactingReader
from git_repository_historian.retriever import retrieve as module
from git_repository_historian.retriever.errors import QuestionError, RetrieverSettingsError
from git_repository_historian.retriever.models import (
    Intent,
    NoteKind,
    Outcome,
    QuestionPlan,
    RequirementKind,
    RequirementStatus,
    Retrieval,
    StopReason,
    Supplied,
    TargetKind,
    Verification,
)
from git_repository_historian.retriever.retrieve import retrieve
from git_repository_historian.retriever.settings import RetrieverSettings
from git_repository_historian.store.models import Outdated, PathKey, Visibility
from git_repository_historian.store.queries import HistoryIndex
from tests.conftest import TestRepo
from tests.redaction.test_wrapper import token
from tests.store.conftest import Store

Ask = Callable[..., Retrieval]


@pytest.fixture
def ask(store: Store) -> Ask:
    return lambda question, **values: retrieve(
        store.repo.path, question, **{"options": store.options, **values}
    )


def ids(found: Retrieval) -> list[str]:
    return [item.stored.commit.sha for item in found.items]


def history(repo: TestRepo) -> tuple[str, str]:
    first = repo.commit_file("engine.py", "x = 1\n", "Add the engine")
    repo.commit_file("other.py", "y = 1\n", "Something else")
    reason = repo.commit_file("engine.py", "x = 2\n", "Double it because of load")
    return first, reason


def test_a_question_gives_verified_evidence(repo: TestRepo, ask: Ask) -> None:
    first, reason = history(repo)
    found = ask("Why does engine.py exist?")
    assert found.outcome is Outcome.RETRIEVED
    assert found.stop is StopReason.REQUIREMENTS_MET
    assert (found.question, found.plan.intents) == (
        "Why does engine.py exist?",
        (Intent.WHY_EXISTS,),
    )
    assert [item.target.path for item in found.searched] == [PathKey("engine.py")]
    assert set(ids(found)) == {first, reason}
    assert all(item.verification is Verification.VERIFIED for item in found.items)
    assert {item.kind: item.status for item in found.requirements} == {
        RequirementKind.INTRODUCTION: RequirementStatus.MET,
        RequirementKind.REASON: RequirementStatus.MET,
    }
    assert found.commits_read == 2
    assert (found.history_notes, found.notes, found.leads) == ((), (), ())
    assert found.state.history_complete and found.stamp.revision >= 0


def origin(store: Store) -> tuple[str, str]:
    with store.open() as index:
        return index.repository_id, index.policy_version


@pytest.mark.parametrize(
    ("question", "outcome"),
    [
        ("Why does engine.py exist?", Outcome.RETRIEVED),
        ("Why does engin.py exist?", Outcome.NOT_FOUND),
        ("Who has the most history?", Outcome.TARGET_NEEDED),
    ],
)
def test_every_outcome_names_the_index_it_came_from(
    repo: TestRepo, store: Store, ask: Ask, question: str, outcome: Outcome
) -> None:
    history(repo)
    found = ask(question)
    assert found.outcome is outcome
    assert (found.repository_id, found.policy_version) == origin(store)
    assert store.repository_keys == [found.repository_id]


def test_an_empty_repository_names_its_index(store: Store, ask: Ask) -> None:
    found = ask("How has the architecture evolved?")
    assert found.repository_id and found.policy_version
    assert (found.repository_id, found.policy_version) == origin(store)


def test_the_named_index_opens_the_same_reader(repo: TestRepo, store: Store, ask: Ask) -> None:
    history(repo)
    first, second = ask("Why does engine.py exist?"), ask("Why does other.py exist?")
    assert first.repository_id == second.repository_id
    reader = RedactingReader(
        repo.path,
        repository_id=first.repository_id,
        key_folder=store.options.key_folder,
        settings_folder=store.options.settings_folder,
    )
    assert reader.policy_version == first.policy_version
    assert store.repository_keys == [first.repository_id]


def test_a_misspelt_name_is_not_found(repo: TestRepo, ask: Ask) -> None:
    history(repo)
    found = ask("Why does engin.py exist?")
    assert (found.outcome, found.stop, found.items) == (Outcome.NOT_FOUND, None, ())
    assert found.not_found is not None
    assert found.not_found.similar == (PathKey("engine.py"),)
    assert found.not_found.commits_searched == 3


def test_contributors_without_a_target_cover_the_whole_repository(repo: TestRepo, ask: Ask) -> None:
    history(repo)
    found = ask("Who contributed the most?")
    assert (found.outcome, found.searched, found.notes) == (Outcome.RETRIEVED, (), ())
    assert [(item.kind, item.status) for item in found.requirements] == [
        (RequirementKind.OWNERSHIP_RESULT, RequirementStatus.MET)
    ]


def test_when_introduced_is_met_by_the_introducing_commit(repo: TestRepo, ask: Ask) -> None:
    first, _ = history(repo)
    found = ask("When was engine.py introduced?")
    (need,) = [item for item in found.requirements if item.kind is RequirementKind.INTRODUCTION]
    assert (need.status, need.commits) == (RequirementStatus.MET, (first,))


def test_ownership_needs_a_target(repo: TestRepo, ask: Ask) -> None:
    history(repo)
    found = ask("Who has the most history?")
    assert (found.outcome, found.stop, found.requirements) == (Outcome.TARGET_NEEDED, None, ())


def test_an_empty_repository(repo: TestRepo, ask: Ask) -> None:
    assert ask("Why does engine.py exist?").outcome is Outcome.NOT_FOUND
    found = ask("How has the architecture evolved?")
    assert (found.outcome, found.items, found.commits_read) == (Outcome.RETRIEVED, (), 0)


def test_values_from_the_caller_win(repo: TestRepo, ask: Ask) -> None:
    history(repo)
    since, until = datetime(2000, 1, 1, tzinfo=UTC), datetime(2001, 1, 1, tzinfo=UTC)
    found = ask("Why does engine.py exist?", path="other.py", since=since, until=until)
    assert [item.target.path for item in found.searched] == [PathKey("other.py")]
    assert (found.plan.since, found.plan.until) == (since, until)
    assert found.plan.supplied == frozenset(Supplied)


def test_another_interpreter_passes_the_same_checks(repo: TestRepo, ask: Ask) -> None:
    history(repo)
    plan = QuestionPlan((Intent.OWNERSHIP,), paths=("engine.py",))
    found = ask("anything", interpreter=lambda _: plan)
    assert found.plan == plan
    assert found.findings[0].ownership is not None
    broken = QuestionPlan((), paths=("engine.py",))
    with pytest.raises(QuestionError):
        ask("anything", interpreter=lambda _: broken)


def test_settings_come_from_the_settings_folder(repo: TestRepo, store: Store, ask: Ask) -> None:
    history(repo)
    folder = store.options.settings_folder
    assert folder is not None
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    saved = folder / "retriever.toml"
    saved.write_text("[retriever]\nmaximum_commits = 1\nbatch_commits = 1\n")
    saved.chmod(0o600)
    found = ask("Why does engine.py exist?")
    assert (found.stop, found.commits_read) == (StopReason.COMMIT_LIMIT, 1)
    found = ask("Why does engine.py exist?", settings=RetrieverSettings())
    assert found.stop is StopReason.REQUIREMENTS_MET
    saved.write_text("[retriever]\nunknown = 1\n")
    with pytest.raises(RetrieverSettingsError):
        ask("Why does engine.py exist?")


def test_the_clock_reaches_the_loop(repo: TestRepo, ask: Ask) -> None:
    history(repo)
    ticks = iter(range(0, 1000, 6))
    found = ask("Why does engine.py exist?", clock=lambda: float(next(ticks)))
    assert found.stop is StopReason.TIME_LIMIT


def test_merges_leave_a_note(repo: TestRepo, ask: Ask) -> None:
    history(repo)
    repo.git("checkout", "-q", "-b", "side")
    repo.commit_file("side.py", "s\n", "Side")
    repo.git("checkout", "-q", "main")
    repo.commit_file("main.py", "m\n", "Main")
    repo.merge("side")
    found = ask("Why does engine.py exist?")
    assert [(note.kind, note.count) for note in found.notes] == [
        (NoteKind.MERGE_CODE_NOT_SEARCHED, 1)
    ]
    assert found.stop is StopReason.REQUIREMENTS_MET
    assert ask("Who has the most history?").notes == ()


def test_a_different_policy_is_noted(
    repo: TestRepo, store: Store, ask: Ask, monkeypatch: Any
) -> None:
    history(repo)
    opening = module.open_patches

    def changed(*given: Any) -> Any:
        source = opening(*given)

        class Other:
            policy_version = "other"
            read = source.read

        return Other()

    monkeypatch.setattr(module, "open_patches", changed)
    found = ask("Why does engine.py exist?")
    assert [note.kind for note in found.notes] == [NoteKind.POLICY_CHANGED]
    assert (found.repository_id, found.policy_version) == origin(store)


def test_an_outdated_index_gives_unknown(
    repo: TestRepo, store: Store, ask: Ask, monkeypatch: Any
) -> None:
    history(repo)
    store.update()
    opening = module.open_updated

    def outdated(*given: Any, **values: Any) -> HistoryIndex:
        index = opening(*given, **values)
        index._outdated = Outdated.BUSY
        return index

    monkeypatch.setattr(module, "open_updated", outdated)
    found = ask("Why does engine.py exist?")
    assert [note.kind for note in found.history_notes] == [HistoryNoteKind.OUTDATED]
    statuses = {item.kind: item.status for item in found.requirements}
    assert statuses[RequirementKind.INTRODUCTION] is RequirementStatus.UNKNOWN
    assert statuses[RequirementKind.REASON] is RequirementStatus.MET
    assert found.stop is StopReason.CANDIDATES_RAN_OUT


def test_no_git_read_while_a_view_is_open(repo: TestRepo, ask: Ask, monkeypatch: Any) -> None:
    history(repo)
    repo.git("checkout", "-q", "-b", "side")
    repo.commit_file("side.py", "import engine\n", "Use the engine because of tests")
    repo.git("checkout", "-q", "main")
    repo.commit_file("main.py", "m\n", "Main")
    repo.merge("side", message="Merge the engine")
    open_views: list[bool] = []
    events: list[str] = []
    viewing = HistoryIndex.read_view

    @contextmanager
    def watched(self: HistoryIndex) -> Iterator[Any]:
        with viewing(self) as view:
            open_views.append(True)
            events.append("view")
            try:
                yield view
            finally:
                open_views.pop()

    def guarded(name: str) -> Any:
        real = getattr(RedactingReader, name)

        def call(*given: Any, **values: Any) -> Any:
            assert not open_views, name
            events.append(name)
            return real(*given, **values)

        return call

    def interpreter(question: str) -> QuestionPlan:
        assert not open_views and "view" not in events
        return QuestionPlan((Intent.WHY_EXISTS,), names=("engine",))

    monkeypatch.setattr(HistoryIndex, "read_view", watched)
    for name in ("snapshot", "patch", "patches", "commits", "refs"):
        monkeypatch.setattr(RedactingReader, name, guarded(name))
    found = ask("Why does the engine exist?", interpreter=interpreter)
    assert found.commits_read > 0
    assert events.count("view") == 1
    after = events[events.index("view") + 1 :]
    assert [name for name in after if name != "patch"] == ["snapshot", "patches"]
    assert "patch" in after


def test_planted_secrets_never_appear(repo: TestRepo, ask: Ask) -> None:
    code, message, name = token("C"), token("M"), token("N")
    repo.commit_file("engine.py", f"key = '{code}'\n", f"Add engine because of {message}")
    repo.commit_file(f"{name}.py", "import engine\n", "Use engine")
    for question in ("Why does engine.py exist?", "Why is there an engine import?"):
        found = ask(question)
        assert found.items
        shown = repr(found)
        assert MARKER in shown
        assert not any(secret in shown for secret in (code, message, name))


def test_unreachable_commits_are_only_leads(repo: TestRepo, ask: Ask) -> None:
    first, _ = history(repo)
    ask("Why does engine.py exist?")
    lost = repo.commit_file("engine.py", "x = 3\n", "Triple it because of speed")
    ask("Why does engine.py exist?")
    repo.git("reset", "-q", "--hard", "HEAD~1")
    found = ask("Why does engine.py exist?")
    assert first in ids(found) and lost not in ids(found)
    assert [(lead.stored.commit.sha, lead.stored.visibility) for lead in found.leads] == [
        (lost, Visibility.UNREACHABLE)
    ]
    assert all(lost not in item.commits for item in found.requirements)


def test_the_same_question_gives_the_same_evidence(repo: TestRepo, ask: Ask) -> None:
    history(repo)
    first, second = ask("Why is there an engine?"), ask("Why is there an engine?")
    assert (first.items, first.requirements, first.searched) == (
        second.items,
        second.requirements,
        second.searched,
    )
    assert TargetKind.TOPIC in {item.target.kind for item in first.searched}
