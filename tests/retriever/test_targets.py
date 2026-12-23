from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from git_repository_historian.retriever.models import (
    Candidate,
    MatchKind,
    NoteKind,
    Outcome,
    Target,
    TargetKind,
)
from git_repository_historian.retriever.questions import prepare
from git_repository_historian.retriever.settings import RetrieverSettings
from git_repository_historian.retriever.targets import Resolution, resolve
from git_repository_historian.store.models import PathKey
from tests.conftest import TestRepo
from tests.store.conftest import Store

Ask = Callable[..., Resolution]


@pytest.fixture
def ask(store: Store) -> Ask:
    def run(question: str, *, path: str | None = None, **settings: Any) -> Resolution:
        with store.open() as index, index.read_view() as view:
            return resolve(view, prepare(question, path=path), RetrieverSettings(**settings))

    return run


def shown(candidates: tuple[Candidate, ...]) -> list[tuple[str | None, MatchKind]]:
    return [
        (item.target.path.text if item.target.path else item.target.text, item.match)
        for item in candidates
    ]


def test_exact_path_is_the_only_candidate(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("setup.py", "class MaxRetry:\n    pass\n", "Add retry setup")
    repo.commit_file("tools/setup.py", "MaxRetry()\n", "Add tools")
    found = ask("Why does setup.py need MaxRetry for retry?")
    assert found.outcome is Outcome.RETRIEVED
    assert found.searched == (
        Candidate(Target(TargetKind.FILE, path=PathKey("setup.py")), MatchKind.EXACT_PATH, 1),
    )
    assert found.not_searched == found.notes == ()


def test_order_is_folder_then_file_ending_then_name_then_topic(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("src/pool.py", "class MaxRetry:\n    pass\n", "Add the connection limit")
    found = ask('Why does src/ have pool.py, MaxRetry and a "connection limit"?')
    assert shown(found.searched) == [
        ("src", MatchKind.EXACT_FOLDER),
        ("src/pool.py", MatchKind.PATH_ENDING),
        ("MaxRetry", MatchKind.CODE_NAME),
        ("connection limit", MatchKind.TOPIC),
    ]


def test_loose_words_are_set_aside_when_something_is_named(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("src/pool.py", "class MaxRetry:\n    pass\n", "Add the connection limit")
    found = ask("Why does pool.py have a connection limit?")
    assert shown(found.searched) == [("src/pool.py", MatchKind.PATH_ENDING)]
    assert shown(found.not_searched) == [("connection limit", MatchKind.TOPIC)]


def test_ties_break_by_commits_then_path_and_the_rest_are_listed(repo: TestRepo, ask: Ask) -> None:
    for folder in "gfedcba":
        repo.commit_file(f"{folder}/api.py", folder, "Add")
    repo.commit_file("e/api.py", "more", "Change")
    found = ask("Why does api.py exist?")
    assert [name for name, _ in shown(found.searched)] == [f"{folder}/api.py" for folder in "eabcd"]
    assert [name for name, _ in shown(found.not_searched)] == ["f/api.py", "g/api.py"]
    assert found.searched[0].matches == 2
    fewer = ask("Why does api.py exist?", searched_targets=1)
    assert (len(fewer.searched), len(fewer.not_searched)) == (1, 6)


def test_old_names_lead_to_the_current_file_once(repo: TestRepo, ask: Ask) -> None:
    content = "".join(f"line {number}\n" for number in range(20))
    repo.commit_file("pkg/adapters.py", content, "Add")
    for source, target in (("pkg", "lib"), ("lib", "src")):
        repo.git("mv", source, target)
        repo.commit(f"Move to {target}")
    repo.commit_file("src/adapters.py", content + "more\n", "Change")
    current = Target(TargetKind.FILE, path=PathKey("src/adapters.py"))
    assert ask("Why does adapters.py exist?").searched == (
        Candidate(current, MatchKind.PATH_ENDING, 4),
    )
    old = ask("Why does pkg/adapters.py exist?")
    assert [item.target for item in old.searched] == [current]
    assert old.searched[0].match is MatchKind.EXACT_PATH
    assert [(note.kind, note.target, note.asked) for note in old.notes] == [
        (NoteKind.RENAMED, current, "pkg/adapters.py")
    ]


def test_deleted_files_are_found(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("old.py", "x\n", "Add")
    repo.git("rm", "-q", "old.py")
    repo.commit("Drop")
    assert shown(ask("Why was old.py removed?").searched) == [("old.py", MatchKind.EXACT_PATH)]


@pytest.mark.parametrize(
    ("asked", "expected"),
    [
        ("README", "README.md"),
        ("gson.java", "core/Gson.java"),
        ("Core/Gson.java", "core/Gson.java"),
        ("core/Gson", "core/Gson.java"),
        ("guide/start/", "docs/guide/start"),
    ],
)
def test_partial_paths(repo: TestRepo, ask: Ask, asked: str, expected: str) -> None:
    repo.commit_file("README.md", "a\n", "Add")
    repo.commit_file("core/Gson.java", "b\n", "Add")
    repo.commit_file("docs/guide/start/one.rst", "c\n", "Add")
    assert shown(ask(f"Why does {asked} exist?").searched) == [(expected, MatchKind.PATH_ENDING)]


def test_names_match_code_variants_and_file_names(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("lib/JsonReader.java", "class JsonReader {}\n", "Add")
    repo.commit_file("lib/other.java", "int max_retries = 3;\n", "Add")
    assert shown(ask("Why does JsonReader exist?").searched) == [
        ("lib/JsonReader.java", MatchKind.PATH_ENDING),
        ("JsonReader", MatchKind.CODE_NAME),
    ]
    assert shown(ask("Why does maxRetries exist?").searched) == [
        ("maxRetries", MatchKind.CODE_NAME)
    ]


def test_file_like_code_is_found_in_code(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("a.py", "value = response.json()\n", "Add")
    assert shown(ask("Why does response.json exist?").searched) == [
        ("response.json", MatchKind.CODE_NAME)
    ]


def test_topics_fall_back_to_any_word_only_when_alone(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("a.py", "class HttpPool:\n", "Add chunked uploads")
    alone = ask("Why is there chunked nonsense?")
    assert shown(alone.searched) == [("chunked nonsense", MatchKind.TOPIC)]
    assert [(note.kind, note.asked) for note in alone.notes] == [
        (NoteKind.NAME_NOT_FOUND, "nonsense")
    ]
    assert shown(ask("Why does HttpPool have chunked nonsense?").searched) == [
        ("HttpPool", MatchKind.CODE_NAME)
    ]
    assert shown(ask('Why "chunked uploads" and HttpPool?').searched) == [
        ("HttpPool", MatchKind.CODE_NAME),
        ("chunked uploads", MatchKind.TOPIC),
    ]


def test_misspelt_names_are_not_found_with_similar_paths(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("src/adapters.py", "x\n", "Add")
    repo.commit_file("src/JsonReader.java", "y\n", "Add")
    repo.commit_file("src/captures.py", "z\n", "Add")
    found = ask("Why does src/adaptors.py exist?")
    assert found.outcome is Outcome.NOT_FOUND
    assert found.searched == ()
    assert found.not_found is not None
    assert found.not_found.asked == ("src/adaptors.py",)
    assert found.not_found.similar == (PathKey("src/adapters.py"),)
    assert found.not_found.commits_searched == 3
    name = ask("Why does JsonRaeder exist?").not_found
    assert name is not None
    assert name.similar == (PathKey("src/JsonReader.java"),)
    topic = ask("Why is there kubernetes support?").not_found
    assert topic is not None
    assert (topic.asked, topic.similar) == (("kubernetes",), ())


def test_an_unmatched_name_beside_a_match_is_noted(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("a.py", "x\n", "Add")
    found = ask("Why do a.py and missing.py exist?")
    assert shown(found.searched) == [("a.py", MatchKind.EXACT_PATH)]
    assert [(note.kind, note.asked) for note in found.notes] == [
        (NoteKind.NAME_NOT_FOUND, "missing.py")
    ]


def test_commit_ids_become_required_commits_or_leads(repo: TestRepo, ask: Ask) -> None:
    kept = repo.commit_file("a.py", "x\n", "Add")
    lost = repo.commit_file("a.py", "y\n", "Lose")
    repo.git("reset", "-q", "--hard", kept)
    found = ask(f"Why commit {kept[:9]}?")
    assert (found.outcome, found.required_commits) == (Outcome.RETRIEVED, (kept,))
    assert found.searched == ()
    lead = ask(f"Why commit {lost}?")
    if lead.outcome is Outcome.RETRIEVED:
        assert (lead.required_commits, lead.lead_commits) == ((), (lost,))
    unknown = ask("Why commit 0000000a?")
    assert unknown.outcome is Outcome.NOT_FOUND
    assert unknown.not_found is not None
    assert unknown.not_found.asked == ("0000000a",)


@pytest.mark.parametrize(
    ("question", "outcome"),
    [
        ("How has the architecture evolved?", Outcome.RETRIEVED),
        ("What changed?", Outcome.RETRIEVED),
        ("Who introduced it?", Outcome.RETRIEVED),
        ("Who owns it?", Outcome.TARGET_NEEDED),
        ("Which files change together?", Outcome.TARGET_NEEDED),
        ("Why does it exist?", Outcome.TARGET_NEEDED),
    ],
)
def test_questions_without_a_target(
    repo: TestRepo, ask: Ask, question: str, outcome: Outcome
) -> None:
    repo.commit_file("a.py", "x\n", "Add")
    found = ask(question)
    assert found == Resolution(outcome)


def test_hidden_paths_never_show_text(repo: TestRepo, ask: Ask) -> None:
    secret = "AKIA" + "Q3EXAMPLE7ZXCVB2"
    repo.commit_file(f"keys/{secret}.py", "alpha = 1\n", "Add")
    exact = ask(f"Why does keys/{secret}.py exist?")
    assert exact.outcome is Outcome.NOT_FOUND
    assert secret not in repr(exact)
    near = ask(f"Why does {secret[:-1]}X.py exist?")
    assert near.not_found is not None
    assert near.not_found.similar == ()
    assert secret not in repr(ask("Why does alpha exist?"))


def test_caller_path_replaces_the_question_path(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("a.py", "x\n", "Add")
    repo.commit_file("b.py", "y\n", "Add")
    assert shown(ask("Why does a.py exist?", path="b.py").searched) == [
        ("b.py", MatchKind.EXACT_PATH)
    ]
