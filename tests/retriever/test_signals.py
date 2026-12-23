from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest

from git_repository_historian.analysers.settings import (
    AnalyserSettings,
    DetectorRules,
    LargeChangeRules,
)
from git_repository_historian.retriever.models import (
    EvidenceItem,
    Expected,
    Family,
    Intent,
    NoteKind,
    RequirementKind,
    Target,
    TargetKind,
)
from git_repository_historian.retriever.questions import prepare
from git_repository_historian.retriever.settings import RetrieverSettings
from git_repository_historian.retriever.signals import Gathered, gather
from git_repository_historian.retriever.targets import resolve
from git_repository_historian.store.models import PathKey, Visibility
from tests.conftest import TestRepo
from tests.store.conftest import Store

Ask = Callable[..., Gathered]
BODY = "".join(f"line {number}\n" for number in range(30))
LARGE = AnalyserSettings(
    detectors=DetectorRules(large_change=LargeChangeRules(minimum_lines=20, minimum_commits=1))
)


@pytest.fixture
def ask(store: Store) -> Ask:
    def run(
        question: str,
        *,
        path: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        analysers: AnalyserSettings = LARGE,
        **settings: Any,
    ) -> Gathered:
        chosen = RetrieverSettings(**settings)
        plan = prepare(question, path=path, since=since, until=until)
        with store.open() as index, index.read_view() as view:
            return gather(view, plan, resolve(view, plan, chosen), chosen, analysers)

    return run


def ordinary_commits(repo: TestRepo) -> None:
    for number in range(16):
        repo.commit_file("notes.py", "n\n" * (1 + number % 4), f"Note {number}")


def ids(found: Gathered) -> list[str]:
    return [item.stored.commit.sha for item in found.items]


def required(found: Gathered) -> set[str]:
    return {item.stored.commit.sha for item in found.items if item.required}


def one(found: Gathered, commit: str) -> EvidenceItem:
    (item,) = [item for item in found.items if item.stored.commit.sha == commit]
    return item


def expected(found: Gathered, kind: RequirementKind) -> Expected:
    (item,) = [item for item in found.expected if item.kind is kind]
    return item


def test_why_a_file_exists(repo: TestRepo, ask: Ask) -> None:
    first = repo.commit_file("old.py", BODY, "Add the engine")
    repo.git("mv", "old.py", "engine.py")
    moved = repo.commit("Rename")
    reason = repo.commit_file("engine.py", BODY + "x\n", "Keep the engine because of tests")
    other = repo.commit_file("other.py", "y\n", "Unrelated because of tests")
    found = ask("Why does engine.py exist?")
    target = Target(TargetKind.FILE, path=PathKey("engine.py"))
    assert set(ids(found)) == {first, moved, reason}
    assert other not in ids(found)
    assert required(found) == {first, reason}
    assert {ids(found)[0], ids(found)[2]} == {first, reason}
    assert expected(found, RequirementKind.INTRODUCTION).groups == ((first,),)
    assert expected(found, RequirementKind.REASON).groups == ((reason,),)
    assert all(item.targets == (target,) for item in found.items)
    assert set(one(found, reason).positions) == {Family.MESSAGE, Family.CONTENT}
    assert found.findings == ()


def test_why_a_name_exists(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("a.py", "x = 1\n", "Start")
    first = repo.commit_file("a.py", "max_retries = 1\n", "Tune")
    repo.commit_file("b.py", "max_retries = 1\n", "Again")
    reason = repo.commit_file("c.py", "z\n", "Keep maxRetries low to avoid storms")
    found = ask("Why does max_retries exist?")
    assert expected(found, RequirementKind.INTRODUCTION).required == (first,)
    assert expected(found, RequirementKind.REASON).required == (reason,)
    assert set(one(found, reason).positions) == {Family.MESSAGE}


@pytest.mark.parametrize(
    "question", ["When was max_retries introduced?", "When was b.py added?", "When was lib/ added?"]
)
def test_when_introduced_needs_the_introducing_commit(
    repo: TestRepo, ask: Ask, question: str
) -> None:
    repo.commit_file("a.py", "x = 1\n", "Start")
    first = repo.commit_file("lib/b.py", "max_retries = 1\n", "Tune")
    repo.commit_file("lib/b.py", BODY + "max_retries = 2\n", "Rewrite")
    found = ask(question)
    need = expected(found, RequirementKind.INTRODUCTION)
    assert (need.intent, need.required) == (Intent.WHEN_CHANGED, (first,))
    assert first in required(found)
    assert expected(found, RequirementKind.TOP_EVENTS).possible


def test_when_introduced_without_files_still_reports_missing_events(
    repo: TestRepo, ask: Ask
) -> None:
    repo.commit_file("a.py", "x\n", "Mention zebra")
    found = ask("When was zebra introduced?")
    assert expected(found, RequirementKind.INTRODUCTION).required == ()
    assert not expected(found, RequirementKind.TOP_EVENTS).possible


def test_when_introduced_without_a_target_cannot_be_met(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("a.py", "x\n", "Start")
    need = expected(ask("When was it introduced?"), RequirementKind.INTRODUCTION)
    assert (need.intent, need.possible) == (Intent.WHEN_CHANGED, False)


@pytest.mark.parametrize(
    ("question", "kinds"),
    [
        ("When did a.py change?", {RequirementKind.TOP_EVENTS}),
        (
            "Why was a.py introduced?",
            {RequirementKind.INTRODUCTION, RequirementKind.REASON, RequirementKind.TOP_EVENTS},
        ),
    ],
)
def test_the_introduction_is_required_once_and_only_when_asked(
    repo: TestRepo, ask: Ask, question: str, kinds: set[RequirementKind]
) -> None:
    repo.commit_file("a.py", "x\n", "Start")
    found = [item.kind for item in ask(question).expected]
    assert (set(found), len(found)) == (kinds, len(kinds))


def test_a_folder_starts_with_its_first_commit(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("a.py", "x\n", "Start")
    first = repo.commit_file("lib/a.py", "x\n", "Add lib")
    repo.commit_file("lib/b.py", "y\n", "More")
    found = ask("Why does lib/ exist?")
    assert expected(found, RequirementKind.INTRODUCTION).required == (first,)


def test_path_and_code_matches_count_as_one_family(repo: TestRepo, ask: Ask) -> None:
    commit = repo.commit_file("retry.py", "retry = 1\n", "Start")
    item = one(ask('Why is "retry" here?'), commit)
    assert item.positions == {Family.CONTENT: 1}
    assert item.score == pytest.approx(1 / 21)


def test_several_targets_do_not_add_up(repo: TestRepo, ask: Ask) -> None:
    both = repo.commit_file("a.py", "alpha_one = beta_two = 1\n", "Start")
    single = repo.commit_file("b.py", "alpha_one = 1\n", "Next")
    found = ask("Why do alpha_one and beta_two exist?")
    assert [target.text for target in one(found, both).targets] == ["alpha_one", "beta_two"]
    assert [target.text for target in one(found, single).targets] == ["alpha_one"]
    assert ids(found).count(both) == 1
    assert one(found, both).score <= 1 / 21


def test_when_it_changed_requires_the_top_events(repo: TestRepo, ask: Ask) -> None:
    ordinary_commits(repo)
    start = repo.commit_file("a.py", "x\n", "Start")
    sizes = {}
    for lines in (40, 90, 60, 70):
        text = "".join(f"{lines} {number}\n" for number in range(lines))
        sizes[lines] = repo.commit_file("a.py", text, f"Rewrite {lines}")
    revert = repo.commit_file("a.py", "x\n", f"Undo\n\nThis reverts commit {sizes[70]}.")
    found = ask("When did a.py change?")
    need = expected(found, RequirementKind.TOP_EVENTS)
    assert len(need.required) == len(need.groups) == 3
    assert required(found) == set(need.required)
    assert revert in need.required
    assert sizes[70] in ids(found)
    assert Family.STRUCTURE in one(found, start).positions
    assert found.findings[0].events is not None
    assert found.findings[0].ownership is None


def test_removed_files_and_names_show_their_removal(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("a.py", "max_retries = 1\n", "Start")
    gone = repo.commit_file("a.py", "x\n", "Drop")
    repo.git("rm", "-q", "a.py")
    deleted = repo.commit("Delete")
    assert one(ask("When was max_retries removed?"), gone).positions[Family.STRUCTURE] <= 2
    assert one(ask("When was a.py removed?"), deleted).positions[Family.STRUCTURE] <= 2


def test_events_of_a_topic_file_must_match_the_topic(repo: TestRepo, ask: Ask) -> None:
    ordinary_commits(repo)
    repo.commit_file("a.py", "retry = 0\n", "Start")
    unrelated = repo.commit_file("a.py", "retry = 0\n" + BODY, "Grow")
    wanted = repo.commit_file(
        "a.py", BODY + "".join(f"retry {number}\n" for number in range(30)), "Tune"
    )
    found = ask("When did retry change?")
    need = expected(found, RequirementKind.TOP_EVENTS)
    assert wanted in need.required
    assert unrelated not in need.required
    representative = found.findings[0].representative
    assert representative is not None
    assert representative.path == PathKey("a.py")
    assert NoteKind.WHOLE_FILE in {note.kind for note in found.notes}


def test_the_whole_repository_is_used_without_a_target(repo: TestRepo, ask: Ask) -> None:
    for number in range(12):
        repo.write(f"src/{number}.py", BODY.replace("line", f"text {number}"))
    repo.commit("Start")
    repo.git("mv", "src", "lib")
    moved = repo.commit("Move everything")
    found = ask("How has the architecture evolved?")
    need = expected(found, RequirementKind.STRUCTURE_EVENTS)
    assert moved in need.required
    assert one(found, moved).targets == ()
    assert found.findings[0].target is None
    assert found.findings[0].events is not None


def test_partners_need_two_focused_shared_commits(repo: TestRepo, ask: Ask) -> None:
    shared = []
    for number in range(4):
        repo.write("a.py", f"{number}\n")
        repo.write("b.py", f"{number}\n")
        if number == 3:
            for extra in range(5):
                repo.write(f"extra{extra}.py", "x\n")
        shared.append(repo.commit(f"Change {number}"))
    alone = repo.commit_file("a.py", "alone\n", "Alone")
    found = ask("Which files change together with a.py?")
    need = expected(found, RequirementKind.SHARED_COMMITS)
    assert need.each == 2
    assert [set(group) for group in need.groups] == [set(shared)]
    assert need.required == (shared[2], shared[1])
    assert set(ids(found)) == set(shared)
    assert alone not in ids(found)
    assert set(one(found, shared[0]).positions) == {Family.PARTNERS}
    assert found.findings[0].partners is not None
    assert found.findings[0].pairs is None


def test_a_folder_without_partners_uses_its_pairs(repo: TestRepo, ask: Ask) -> None:
    shared = set()
    for number in range(3):
        repo.write("lib/a.py", f"{number}\n")
        repo.write("lib/b.py", f"{number}\n")
        shared.add(repo.commit(f"Change {number}"))
    found = ask("Which files change together in lib/?")
    assert set(ids(found)) == shared
    assert found.findings[0].pairs is not None


def test_ownership_gives_findings_and_no_commits(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("a.py", "x\n", "Start")
    found = ask("Who owns a.py?")
    assert found.items == ()
    assert found.findings[0].ownership is not None
    assert expected(found, RequirementKind.OWNERSHIP_RESULT).file == PathKey("a.py")


def test_topics_without_files_have_empty_findings(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("a.py", "x\n", "Mention zebra")
    found = ask("Who knows zebra?")
    assert [(item.representative, item.ownership) for item in found.findings] == [(None, None)]
    assert [note.kind for note in found.notes] == [NoteKind.NO_TOPIC_FILES]


def test_dates_limit_the_signals_but_not_the_introduction(repo: TestRepo, ask: Ask) -> None:
    first = repo.commit_file("a.py", "1\n", "One")
    second = repo.commit_file("a.py", "2\n", "Two")
    third = repo.commit_file("a.py", "3\n", "Three")
    when = {
        commit: datetime.fromisoformat(repo.git("show", "-s", "--format=%aI", commit).strip())
        for commit in (second, third)
    }
    found = ask("Why does a.py exist?", since=when[second], until=when[second])
    assert set(ids(found)) == {first, second}
    assert required(found) == {first}


def test_cited_commits_are_required(repo: TestRepo, ask: Ask) -> None:
    first = repo.commit_file("a.py", "1\n", "One")
    repo.commit_file("a.py", "2\n", "Two")
    found = ask(f"Why did {first[:10]} happen?")
    assert ids(found) == [first]
    assert found.items[0].required
    assert found.items[0].targets == ()


def test_unreachable_commits_are_leads(repo: TestRepo, store: Store, ask: Ask) -> None:
    kept = repo.commit_file("a.py", "1\n", "One")
    lost = repo.commit_file("a.py", "max_retries = 1\n", "Because of zebra")
    store.update()
    repo.git("reset", "-q", "--hard", kept)
    for question in ("Why does a.py exist?", "Why does max_retries exist?"):
        found = ask(question)
        assert lost not in ids(found)
        assert [item.stored.commit.sha for item in found.leads] == [lost]
        assert found.leads[0].stored.visibility is not Visibility.REACHABLE
        assert len(found.leads[0].targets) == 1


def test_the_same_question_gives_the_same_order(repo: TestRepo, ask: Ask) -> None:
    for number in range(12):
        repo.commit_file(f"{number % 3}.py", f"retry = {number}\n", f"Change retry {number}")
    first = ask("When and why did retry change?")
    second = ask("When and why did retry change?")
    assert (second.items, second.expected) == (first.items, first.expected)
    assert len(ids(first)) == len(set(ids(first))) == 12


def test_a_cut_search_is_noted(repo: TestRepo, ask: Ask, monkeypatch: pytest.MonkeyPatch) -> None:
    for number in range(4):
        repo.commit_file("a.py", f"{number}\n", f"Change {number}")
    monkeypatch.setattr("git_repository_historian.retriever.signals.SEARCH_LIMIT", 2)
    found = ask("Why does a.py exist?")
    assert [(note.kind, note.count) for note in found.notes] == [(NoteKind.SEARCH_CUT, 2)]
