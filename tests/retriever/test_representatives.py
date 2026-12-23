from __future__ import annotations

from collections.abc import Callable

import pytest

from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.retriever.models import (
    Intent,
    NoteKind,
    QuestionPlan,
    Representative,
    Target,
    TargetKind,
)
from git_repository_historian.retriever.representatives import TopicFiles, topic_files, topic_folder
from git_repository_historian.retriever.settings import RetrieverSettings
from git_repository_historian.store.models import PathKey
from tests.conftest import TestRepo
from tests.store.conftest import Store

Choose = Callable[..., TopicFiles]


@pytest.fixture
def choose(store: Store) -> Choose:
    def run(
        text: str,
        kind: TargetKind = TargetKind.TOPIC,
        *,
        phrase: bool = False,
        settings: RetrieverSettings | None = None,
    ) -> TopicFiles:
        plan = QuestionPlan((Intent.OWNERSHIP,), phrases=(text,) if phrase else ())
        with store.open() as index, index.read_view() as view:
            return topic_files(
                view, Target(kind, text), plan, settings or RetrieverSettings(), AnalyserSettings()
            )

    return run


def names(found: TopicFiles) -> list[str | None]:
    return [item.path.text for item in found.files]


def test_matching_code_beats_changing_alongside(repo: TestRepo, choose: Choose) -> None:
    for number in range(3):
        repo.write("other.py", f"value = {number}\n")
        repo.write("limits.py" if number else "extra.py", f"retry = {number}\n")
        repo.write("engine.py", f"retry = {number}\n")
        repo.commit(f"Tune retry {number}")
    found = choose("retry")
    assert found.files == (
        Representative(PathKey("engine.py"), 3, 3, False),
        Representative(PathKey("limits.py"), 2, 2, False),
    )
    assert [(note.kind, note.count) for note in found.notes] == [(NoteKind.WHOLE_FILE, 2)]


def test_a_path_match_needs_one_commit_with_code(repo: TestRepo, choose: Choose) -> None:
    repo.commit_file("retries.py", "retry = 1\n", "Add")
    repo.commit_file("one.py", "retry = 1\n", "Add")
    repo.commit_file("retry.txt", "nothing\n", "Add")
    assert choose("retry").files == (Representative(PathKey("retries.py"), 1, 1, True),)
    strict = RetrieverSettings(topic_commits_with_path=2)
    assert choose("retry", settings=strict).files == ()
    loose = RetrieverSettings(topic_commits=1)
    assert names(choose("retry", settings=loose)) == ["retries.py", "one.py"]


def test_at_most_three_files_with_path_then_touching_as_ties(
    repo: TestRepo, choose: Choose
) -> None:
    for number in range(2):
        for name in ("a", "b", "c", "retry", "z"):
            repo.write(f"{name}.py", f"retry = {number}\n")
        repo.commit(f"Change {number}")
    repo.commit_file("z.py", "retry = 1\nmore\n", "Explain retry")
    found = choose("retry")
    assert names(found) == ["retry.py", "z.py", "a.py"]
    assert (found.files[1].code_commits, found.files[1].topic_commits) == (2, 3)
    assert names(choose("retry", settings=RetrieverSettings(topic_files=1))) == ["retry.py"]


def test_prose_comes_after_code(repo: TestRepo, choose: Choose) -> None:
    for number in range(3):
        repo.write("HISTORY.rst", f"retry {number}\n")
        repo.write("retry.md", f"retry {number}\n")
        repo.write("retry.py", f"retry = {number}\n")
        repo.commit(f"Change {number}")
    assert names(choose("retry")) == ["retry.py", "retry.md", "HISTORY.rst"]


def test_noise_files_are_left_out(repo: TestRepo, choose: Choose) -> None:
    for number in range(2):
        for name in ("uv.lock", "vendor/retry.py", "app.min.js", "src/app.py"):
            repo.write(name, f"retry = {number}\n")
        repo.commit(f"Change {number}")
    assert names(choose("retry")) == ["src/app.py"]


def test_commits_under_old_names_count_for_the_current_file(repo: TestRepo, choose: Choose) -> None:
    body = "".join(f"line {number}\n" for number in range(20))
    repo.commit_file("old/app.py", body + "retry = 1\n", "Add")
    repo.commit_file("old/app.py", body + "retry = 2\n", "Change")
    repo.git("mv", "old", "new")
    repo.commit("Move")
    repo.commit_file("new/app.py", body + "retry = 3\n", "Change again")
    repo.commit_file("new/app.py", body + "retry = 3\nmore\n", "Retry notes")
    assert choose("retry").files == (Representative(PathKey("new/app.py"), 3, 4, False),)


def test_none_qualify(repo: TestRepo, choose: Choose) -> None:
    repo.commit_file("a.py", "x = 1\n", "Add retry")
    repo.commit_file("b.py", "retry = 1\n", "Add")
    found = choose("retry")
    assert found.files == ()
    assert [(note.kind, note.target) for note in found.notes] == [
        (NoteKind.NO_TOPIC_FILES, Target(TargetKind.TOPIC, "retry"))
    ]


def test_a_message_with_every_word_does_not_hide_the_file(repo: TestRepo, choose: Choose) -> None:
    for number in range(2):
        repo.commit_file("pool.py", f"pool = {number}\n", f"Change {number}")
    assert names(choose("pool chunked")) == ["pool.py"]
    repo.commit_file("notes.txt", "x\n", "A chunked pool")
    assert names(choose("pool chunked")) == ["pool.py"]


def test_folder_named_by_the_words(repo: TestRepo, store: Store) -> None:
    repo.commit_file("src/auth/handlers/basic.py", "1\n", "Add")
    repo.commit_file("docs/pages/basic.md", "1\n", "Add")
    with store.open() as index, index.read_view() as view:
        assert topic_folder(view, ("auth", "handlers")) == "src/auth/handlers"
        assert topic_folder(view, ("auth",)) == "src/auth"
        assert topic_folder(view, ("streaming",)) is None


def test_names_and_phrases_use_their_spellings(repo: TestRepo, choose: Choose) -> None:
    for number in range(2):
        repo.commit_file("a.py", f"max_retries = {number}\n", f"Change {number}")
        repo.commit_file("b.py", f"retries, max = {number}\n", f"Change {number}")
    assert names(choose("maxRetries", TargetKind.NAME)) == ["a.py"]
    assert names(choose("max retries", phrase=True)) == ["a.py"]
    assert names(choose("max retries")) == ["a.py", "b.py"]


def test_hidden_files_show_no_text(repo: TestRepo, choose: Choose) -> None:
    secret = "AKIA" + "Q3EXAMPLE7ZXCVB2"
    for number in range(2):
        repo.commit_file(f"keys/{secret}.py", f"retry = {number}\n", f"Change {number}")
    found = choose("retry")
    assert [item.path.hidden for item in found.files] == [True]
    assert secret not in repr(found)


@pytest.mark.parametrize(
    "target", [Target(TargetKind.FOLDER, "src"), Target(TargetKind.FILE, path=PathKey("a.py"))]
)
def test_files_and_folders_need_no_representatives(
    repo: TestRepo, store: Store, target: Target
) -> None:
    repo.commit_file("a.py", "x\n", "Add")
    plan = QuestionPlan((Intent.OWNERSHIP,))
    with (
        store.open() as index,
        index.read_view() as view,
        pytest.raises(ValueError, match="only a topic"),
    ):
        topic_files(view, target, plan, RetrieverSettings(), AnalyserSettings())
