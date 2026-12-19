from __future__ import annotations

import dataclasses
import random
import re
import shutil
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from git_repository_historian.models import Completeness
from git_repository_historian.reader.errors import FailureClass
from git_repository_historian.reader.limits import Limits
from git_repository_historian.redaction.errors import RedactedReadError
from git_repository_historian.redaction.models import MARKER
from git_repository_historian.redaction.wrapper import RedactingReader
from git_repository_historian.store import database, sync
from git_repository_historian.store.errors import (
    IndexAccessError,
    IndexDamagedError,
    UnsupportedDatabaseError,
)
from git_repository_historian.store.location import IndexFolder
from git_repository_historian.store.models import CodeStatus, Note, Outdated, Stage, Visibility
from git_repository_historian.store.sync import delete_index, open_updated, read_status
from tests.conftest import TestRepo
from tests.redaction.test_restore import rich, settings
from tests.redaction.test_wrapper import token
from tests.store.conftest import Store, all_commits, code_entries
from tests.test_local_patches import varied
from tests.test_partial_clones import build_source, clone


def without_fingerprints(value: object) -> str:
    return re.sub(r"fingerprint='[0-9a-f]{64}'", "fingerprint=hidden", repr(value))


def check_equal_to_fresh(store: Store, folder: Path) -> None:
    fresh = store.elsewhere(folder)
    with store.open() as updated, fresh.open() as built:
        found, expected = all_commits(updated), all_commits(built)
        extra = {found[sha].visibility for sha in found.keys() - expected.keys()}
        assert extra <= {Visibility.UNREACHABLE}
        for sha, item in expected.items():
            assert without_fingerprints(found[sha]) == without_fingerprints(item)
        assert updated.refs().refs == built.refs().refs
        assert updated.refs().head == built.refs().head
    entries = {entry for entry in code_entries(store) if entry[0] in expected}
    assert entries == code_entries(fresh)


def test_every_commit_returns_unchanged(repo: TestRepo, store: Store) -> None:
    rich(repo)
    limits = Limits(message_bytes=2_000)
    with store.open(limits=limits) as index:
        found = all_commits(index)
        refs = index.refs()
        repository_id = index.repository_id
    reader = RedactingReader(
        repo.path,
        repository_id=repository_id,
        key_folder=store.keys,
        settings_folder=store.options.settings_folder,
        limits=limits,
    )
    snapshot = reader.snapshot()
    with reader.commits(snapshot) as stream:
        expected = {commit.sha: commit for commit in stream}
    assert {sha: item.commit for sha, item in found.items()} == expected
    assert {sha: repr(item.commit) for sha, item in found.items()} == {
        sha: repr(commit) for sha, commit in expected.items()
    }
    assert refs.refs == reader.refs(snapshot).refs
    assert refs.head == snapshot.head


def random_step(repo: TestRepo, rng: random.Random, step: int) -> None:
    branches = repo.git("branch", "--format=%(refname:short)").split()
    action = rng.randrange(9)
    if action == 0:
        repo.git("checkout", "-q", "-B", f"b{step}", rng.choice(branches))
    elif action == 1 and len(branches) > 1:
        repo.git("checkout", "-q", "main")
        repo.git("branch", "-D", rng.choice([b for b in branches if b != "main"]))
    elif action == 2:
        repo.git("reset", "-q", "--hard", f"HEAD~{min(2, commits_behind(repo))}")
    elif action == 3:
        repo.git("tag", "-a", f"t{step}", "-m", f"tag {step}")
    elif action == 4:
        repo.git("checkout", "-q", rng.choice(branches))
    elif action == 5 and len(branches) > 1:
        repo.git("merge", "-q", "-s", "ours", "--no-ff", "-m", "join", rng.choice(branches))
    elif action == 6:
        repo.commit_file(".mailmap", f"Name {step} <author@example.com>\n")
    else:
        name = f"f{rng.randrange(4)}.txt"
        repo.commit_file(name, f"words_{step} alpha {rng.random()}\n" * rng.randint(1, 4))


def commits_behind(repo: TestRepo) -> int:
    return int(repo.git("rev-list", "--first-parent", "--count", "HEAD")) - 1


@pytest.mark.parametrize("seed", range(6))
def test_update_equals_fresh_build(repo: TestRepo, store: Store, tmp_path: Path, seed: int) -> None:
    rng = random.Random(seed)
    repo.commit_file("start.txt", "start\n")
    store.update()
    for step in range(24):
        random_step(repo, rng, step)
        if step % 4 == 3:
            store.update()
    check_equal_to_fresh(store, tmp_path / "fresh")


def test_nothing_new_reads_no_commits(
    repo: TestRepo, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.commit_file("a", "a\n")
    store.update()

    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("history was read again")

    for name in ("commits", "patches", "ref_changes"):
        monkeypatch.setattr(RedactingReader, name, refuse)
    assert store.update().commits == 1


def test_update_reads_only_new_commits(
    repo: TestRepo, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    varied(repo, 5)
    store.update()
    new = repo.commit_file("new", "new\n")
    read: list[str] = []
    original = RedactingReader.patches

    def record(self: RedactingReader, snapshot: Any, commits: Any) -> Any:
        read.extend(commits)
        return original(self, snapshot, commits)

    monkeypatch.setattr(RedactingReader, "patches", record)
    store.update()
    assert read == [new]


def test_unreachable_commit_is_kept_and_can_return(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a", "a\n")
    gone = repo.commit_file("a", "vanishing\n")
    store.update()
    repo.git("reset", "-q", "--hard", "HEAD~1")
    with store.open() as index:
        [found] = index.commits([gone]).commits
        assert found.visibility is Visibility.UNREACHABLE
        assert [match.commit for match in index.search_code("vanishing").items] == [gone]
    repo.git("branch", "back", gone)
    with store.open() as index:
        assert index.commits([gone]).commits[0].visibility is Visibility.REACHABLE
        assert index.state().coverage.commits == 2


def test_mailmap_change_corrects_names(repo: TestRepo, store: Store) -> None:
    first = repo.commit_file("a", "a\n")
    store.update()
    repo.commit_file(".mailmap", "Corrected <author@example.com>\n")
    with store.open() as index:
        [found] = index.commits([first]).commits
        assert found.commit.author.mapped.name.text == "Corrected"
        assert found.commit.author.raw.name.text == "Test Author"


def test_worktrees_share_and_moved_repositories_do_not(
    repo: TestRepo, store: Store, tmp_path: Path
) -> None:
    repo.commit_file("a", "a\n")
    store.update()
    repo.git("worktree", "add", "-q", str(tmp_path / "tree"))
    options = dataclasses.replace(store.options, allow_paths=(repo.path,))
    with open_updated(tmp_path / "tree", options) as index:
        assert index.state().coverage.commits == 1
    assert len(list(store.indexes.iterdir())) == 1
    shutil.copytree(repo.path, tmp_path / "copy")
    open_updated(tmp_path / "copy", store.options).close()
    assert len(list(store.indexes.iterdir())) == 2


def test_different_repository_at_the_same_path(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a", "old_words\n")
    store.update()
    [old_key] = [path.name for path in store.keys.iterdir()]
    shutil.rmtree(repo.path / ".git")
    (repo.path / "a").unlink()
    repo.git("init", "-q")
    repo.commit_file("b", "new_words\n", "another")
    with store.open() as index:
        assert index.notes == (Note.DIFFERENT_REPOSITORY,)
        assert index.state().coverage.commits == 1
        assert not index.search_code("old_words").items
    assert b"old_words" not in store.files()
    [new_key] = [path.name for path in store.keys.iterdir()]
    assert new_key != old_key


def test_rewritten_history_is_not_a_different_repository(repo: TestRepo, store: Store) -> None:
    old = repo.commit_file("a", "a\n")
    store.update()
    repo.git("checkout", "-q", "--orphan", "fresh")
    repo.commit("rewritten")
    repo.git("branch", "-D", "main")
    with store.open() as index:
        assert index.notes == ()
        assert index.commits([old]).commits[0].visibility is Visibility.UNREACHABLE


def test_empty_repository(repo: TestRepo, store: Store) -> None:
    assert store.update().commits == 0
    repo.commit_file("a", "a\n")
    assert store.update().commits == 1


def forget(repo: TestRepo) -> None:
    repo.git("reflog", "expire", "--expire=now", "--all")
    repo.git("gc", "-q", "--prune=now")


def test_rule_change_hides_text_everywhere(repo: TestRepo, store: Store, tmp_path: Path) -> None:
    repo.env |= {"GIT_AUTHOR_NAME": "Zebra Person"}
    kept = repo.commit_file("Zebra.txt", "Zebra code\n", "Zebra kept")
    repo.git("checkout", "-q", "-b", "side")
    present = repo.commit_file("side.txt", "Zebra side\n", "Zebra side")
    lost = repo.commit_file("lost.txt", "Zebra lost\n", f"Zebra lost {token('Q')}")
    repo.git("checkout", "-q", "main")
    store.update()
    repo.git("tag", "keep", present)
    repo.git("branch", "-D", "side")
    store.update()
    repo.git("tag", "-d", "keep")
    store.update()
    repo.git("update-ref", "refs/hidden/keep", present)
    forget(repo)
    assert b"Zebra" in store.files()
    before = store.database
    folder = settings(tmp_path / "rules", "Zebra")
    with store.open(settings_folder=folder) as index:
        assert index.notes == (Note.RULES_CHANGED,)
        found = all_commits(index)
        assert found.keys() == {kept, present, lost}
        assert found[present].visibility is Visibility.UNREACHABLE
        assert found[present].code_status is CodeStatus.INDEXED
        assert found[lost].visibility is Visibility.GONE
        assert found[lost].redacted_again
        assert found[lost].commit.message.text == f"{MARKER} lost {MARKER}\n"
        assert {match.commit for match in index.search_code("side").items} == {present}
        assert index.search_code("lost").items == ()
        assert len(index.find_commits(include_gone=False).items) == 2
        assert index.state().coverage.gone == 1
    assert not before.exists()
    assert b"Zebra" not in store.files()
    assert b"zebra" not in store.files()


def test_returning_commit_replaces_the_renewed_one(
    repo: TestRepo, store: Store, tmp_path: Path
) -> None:
    repo.commit_file("a", "a\n")
    lost = repo.commit_file("b", "findme\n", "original")
    repo.git("bundle", "create", "-q", str(tmp_path / "bundle"), "main")
    store.update()
    repo.git("reset", "-q", "--hard", "HEAD~1")
    store.update()
    forget(repo)
    folder = settings(tmp_path / "rules", "original")
    with store.open(settings_folder=folder) as index:
        assert index.commits([lost]).commits[0].visibility is Visibility.GONE
    repo.git("fetch", "-q", str(tmp_path / "bundle"), "main:back")
    with store.open(settings_folder=folder) as index:
        [found] = index.commits([lost]).commits
        assert found.visibility is Visibility.REACHABLE and not found.redacted_again
        assert found.code_status is CodeStatus.INDEXED
        assert [match.commit for match in index.search_code("findme").items] == [lost]


def test_missing_key_causes_a_rebuild(repo: TestRepo, store: Store) -> None:
    repo.commit_file(f"{token('P')}.txt", "a\n")
    store.update()
    [key] = store.keys.iterdir()
    key.unlink()
    with store.open() as index:
        assert index.notes == (Note.KEY_MISSING,)
        assert index.state().coverage.commits == 1
    [new] = store.keys.iterdir()
    assert new.name != key.name


@pytest.mark.parametrize("damage", ["header", "truncate", "absent", "row", "pointer"])
def test_damage_causes_a_rebuild(repo: TestRepo, store: Store, damage: str) -> None:
    varied(repo, 5)
    store.update()
    path = store.database
    if damage == "header":
        path.write_bytes(b"nonsense" * 1_000)
    elif damage == "truncate":
        path.write_bytes(path.read_bytes()[:20_000])
    elif damage == "absent":
        path.unlink()
    elif damage == "pointer":
        (store.folder / "current").write_text("x")
    else:
        connection = store.connect()
        connection.execute("UPDATE snapshot SET saved = '{}'")
        connection.close()
        with store.open(retry_missing=False) as index:
            assert index.notes == (Note.INDEX_DAMAGED, Note.COMMITS_LOST)
        return
    with store.open(retry_missing=True) as index:
        assert index.notes == (Note.INDEX_DAMAGED, Note.COMMITS_LOST)
        assert index.state().coverage.commits == 6


def test_damage_found_by_a_question_is_repaired_next_time(repo: TestRepo, store: Store) -> None:
    sha = repo.commit_file("a", "a\n", "private-message")
    store.update()
    connection = store.connect()
    connection.execute("UPDATE commits SET details = 'private-details'")
    connection.close()
    with store.open() as index, pytest.raises(IndexDamagedError) as caught:
        index.commits([sha])
    assert caught.value.__cause__ is None and "private" not in str(caught.value)
    with store.open() as index:
        assert Note.INDEX_DAMAGED in index.notes
        assert index.commits([sha]).commits


def test_other_table_version_is_rebuilt(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a", "a\n")
    lost = repo.commit_file("a", "b\n")
    store.update()
    repo.git("reset", "-q", "--hard", "HEAD~1")
    store.update()
    forget(repo)
    connection = store.connect()
    connection.execute("PRAGMA user_version = 99")
    connection.close()
    with store.open() as index:
        assert index.notes == (Note.TABLES_CHANGED,)
        assert index.commits([lost]).commits[0].visibility is Visibility.GONE


def test_secrets_never_reach_the_files(
    repo: TestRepo, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    rich(repo)
    secrets = [token(letter) for letter in "PMKBT"]
    seen: list[bytes] = []
    original = sync._Work._index_batch

    def watch(self: Any, *args: Any) -> None:
        original(self, *args)
        seen.append(store.files())

    monkeypatch.setattr(sync._Work, "_index_batch", watch)
    monkeypatch.setattr(sync, "BATCH_COMMITS", 1)
    with store.open() as index:
        assert index.search_code("ghp").items == ()
    for content in (*seen, store.files()):
        for secret in secrets:
            assert secret[:12].encode() not in content
            assert secret[4:16].lower().encode() not in content.lower()
            assert secret.encode().hex().encode() not in content


class Stopper:
    def __init__(self, stage: Stage, after: int, error: BaseException) -> None:
        self._stage, self._after, self._error = stage, after, error

    def __call__(self, stage: Stage, done: int, total: int | None) -> None:
        if stage is self._stage and done >= self._after:
            raise self._error


def test_interrupted_code_step_resumes(
    repo: TestRepo, store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sync, "BATCH_COMMITS", 4)
    varied(repo, 20)
    for after in (4, 8):
        stopper = Stopper(Stage.CODE, after, KeyboardInterrupt())
        with open_updated(repo.path, store.options, progress=stopper) as index:
            assert index.notes == (Note.CODE_INTERRUPTED,)
            assert index.state().coverage.not_fully_searched > 0
            assert not index.state().code_complete
            assert index.state().history_complete
    newest = repo.git("rev-list", "-4", "HEAD").split()
    with store.open() as index:
        assert all(all_commits(index)[sha].code_status is CodeStatus.INDEXED for sha in newest)
    check_equal_to_fresh(store, tmp_path / "fresh")


def test_interrupted_batch_leaves_nothing_behind(
    repo: TestRepo, store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    varied(repo, 10)
    original = RedactingReader.patches

    def stop(self: RedactingReader, snapshot: Any, commits: Any) -> Iterator[Any]:
        entries = original(self, snapshot, commits)
        for _ in range(5):
            yield next(entries)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(RedactingReader, "patches", stop)
        with store.open() as index:
            assert index.notes == (Note.CODE_INTERRUPTED,)
            assert index.state().coverage.code[CodeStatus.WAITING] == 11
    check_equal_to_fresh(store, tmp_path / "fresh")


def test_interrupted_first_read_leaves_no_index(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a", "a\n")
    stopper = Stopper(Stage.COMMITS, 1, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        open_updated(repo.path, store.options, progress=stopper)
    assert not list(store.keys.iterdir())
    assert not list(store.folder.glob("*.db*"))
    assert read_status(repo.path, store.options) is None
    assert store.update().commits == 1


def test_interrupted_rebuild_keeps_the_old_index(
    repo: TestRepo, store: Store, tmp_path: Path
) -> None:
    repo.commit_file("a", "a\n")
    store.update()
    before = store.database
    folder = settings(tmp_path / "rules", "Zebra")
    options = dataclasses.replace(store.options, settings_folder=folder)
    stopper = Stopper(Stage.COMMITS, 1, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        open_updated(repo.path, options, progress=stopper)
    assert store.database == before
    assert len(store.repository_keys) == 1


def failure(*_: object, **__: object) -> None:
    raise RedactedReadError(FailureClass.GIT_FAILURE)


def test_failed_update_uses_the_old_index(
    repo: TestRepo, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.commit_file("a", "a\n")
    store.update()
    repo.commit_file("a", "b\n")
    with monkeypatch.context() as patch:
        patch.setattr(RedactingReader, "commits", failure)
        with store.open() as index:
            state = index.state()
            assert state.outdated is Outdated.UPDATE_FAILED and state.last_update_failed
            assert not state.history_complete
            assert state.coverage.commits == 1
    with store.open() as index:
        state = index.state()
        assert state.outdated is None and not state.last_update_failed
        assert state.coverage.commits == 2


def test_failed_first_build_is_reported(
    repo: TestRepo, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.commit_file("a", "a\n")
    monkeypatch.setattr(RedactingReader, "commits", failure)
    with pytest.raises(RedactedReadError):
        store.open()
    assert not list(store.keys.iterdir())


def lock_of(store: Store) -> IndexFolder:
    return IndexFolder(store.indexes, store.repo.path / ".git", [])


def test_busy_index_is_used_as_it_is(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a", "a\n")
    store.update()
    repo.commit_file("a", "b\n")
    with lock_of(store).writer(0), store.open(busy_seconds=0.1) as index:
        assert index.state().outdated is Outdated.BUSY
        assert index.state().coverage.commits == 1


@pytest.mark.parametrize("rules", [False, True])
def test_unusable_index_is_waited_for(
    repo: TestRepo, store: Store, tmp_path: Path, rules: bool
) -> None:
    repo.commit_file("a", "Zebra\n")
    options = dataclasses.replace(store.options, busy_seconds=0.1)
    if rules:
        store.update()
        folder = settings(tmp_path / "rules", "Zebra")
        options = dataclasses.replace(options, settings_folder=folder)
    waited = threading.Event()
    calls: list[int] = []
    found: list[int] = []

    def progress(stage: Stage, done: int, total: int | None) -> None:
        if stage is Stage.WAITING:
            calls.append(1)
            if len(calls) > 10:
                waited.set()

    def question() -> None:
        with open_updated(repo.path, options, progress=progress) as index:
            found.append(index.state().coverage.commits)

    with lock_of(store).writer(0):
        worker = threading.Thread(target=question)
        worker.start()
        assert waited.wait(10)
        assert not found
    worker.join(10)
    assert found == [1]


def test_reader_keeps_its_version_during_a_switch(
    repo: TestRepo, store: Store, tmp_path: Path
) -> None:
    repo.commit_file("a", "Zebra\n")
    with store.open() as old:
        before = store.database
        folder = settings(tmp_path / "rules", "Zebra")
        with store.open(settings_folder=folder) as new:
            assert old.search_code("zebra").items and not new.search_code("zebra").items
        assert before.exists()
    store.update(settings_folder=folder)
    assert not before.exists()


def test_update_during_reading_is_not_seen_half_done(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a", "a\n")
    with store.open() as first:
        repo.commit_file("a", "b\n")
        counts: list[int] = []

        def look(stage: Stage, done: int, total: int | None) -> None:
            if stage is Stage.CODE:
                counts.append(first.state().coverage.commits)

        open_updated(repo.path, store.options, progress=look).close()
        assert set(counts) == {2}


def copy_store(store: Store, copy: TestRepo) -> Store:
    return Store(copy, store.options)


def test_shallow_then_deepened_clone(repo: TestRepo, store: Store, tmp_path: Path) -> None:
    for number in range(5):
        repo.commit_file("a", f"word{number}\n")
    copy = clone(repo, tmp_path / "copy", "--depth", "2")
    other = copy_store(store, copy)
    with other.open() as index:
        state = index.state()
        assert state.history.completeness is Completeness.PARTIAL
        assert state.coverage.commits == 2
        assert state.coverage.code[CodeStatus.CONTENT_MISSING] == 1
    copy.git("fetch", "-q", "--unshallow")
    with other.open() as index:
        state = index.state()
        assert state.code_complete and state.coverage.commits == 5
    check_equal_to_fresh(other, tmp_path / "fresh")
    copy.git("fetch", "-q", "--depth", "1")
    forget(copy)
    with other.open() as index:
        found = all_commits(index)
        assert len(found) == 5
        visible = [item for item in found.values() if item.visibility is Visibility.REACHABLE]
        assert len(visible) == 1
        assert {item.visibility for item in found.values()} == {
            Visibility.REACHABLE,
            Visibility.NOT_VISIBLE,
        }
        assert all(item.code_status is CodeStatus.INDEXED for item in found.values())
        assert all(item.commit.changes for item in found.values())


@pytest.mark.parametrize("spec", ["blob:none", "tree:0"])
def test_partial_clone_is_retried_by_index(
    repo: TestRepo, store: Store, tmp_path: Path, spec: str
) -> None:
    build_source(repo)
    copy = clone(repo, tmp_path / "copy", f"--filter={spec}")
    other = copy_store(store, copy)
    with other.open() as index:
        coverage = index.state().coverage
        assert coverage.code[CodeStatus.CONTENT_MISSING] > 0
        assert coverage.code[CodeStatus.WAITING] == 0
    copy.git("fetch", "-q", "--refetch", "--filter=blob:limit=1m")
    with other.open(retry_missing=True) as index:
        assert index.state().coverage.code[CodeStatus.CONTENT_MISSING] == 0
    check_equal_to_fresh(other, tmp_path / "fresh")


def test_limits_are_retried_when_they_change(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a", "word\n" * 1_000)
    small = Limits(patch_request_lines=100)
    with store.open(limits=small) as index:
        assert index.state().coverage.code[CodeStatus.LIMIT_REACHED] == 1
        assert index.search_code("word").items
    with store.open(limits=small) as index:
        assert index.state().coverage.code[CodeStatus.LIMIT_REACHED] == 1
    assert store.update().code[CodeStatus.INDEXED] == 1
    assert len({entry[4] for entry in code_entries(store)}) == 1_000


def test_withheld_code_is_counted(repo: TestRepo, store: Store) -> None:
    repo.write("id_rsa", "secret key text\n")
    sha = repo.commit_file("plain.txt", "plain words\n")
    with store.open() as index:
        assert index.state().coverage.not_fully_searched == 1
        assert index.commits([sha]).commits[0].code_status is CodeStatus.WITHHELD
        assert [match.commit for match in index.search_code("plain").items] == [sha]
        assert not index.search_code("key").items


def test_status_and_delete(repo: TestRepo, store: Store, tmp_path: Path) -> None:
    repo.commit_file("a", "a\n")
    assert read_status(repo.path, store.options) is None
    assert not delete_index(repo.path, store.options)
    assert not store.indexes.exists()
    store.update()
    repo.commit_file("a", "b\n")
    status = read_status(repo.path, store.options)
    assert status is not None
    assert status.state.coverage.commits == 1 and not status.needs_rebuild
    assert status.size > 0 and status.folder == store.folder
    folder = settings(tmp_path / "rules", "Zebra")
    changed = dataclasses.replace(store.options, settings_folder=folder)
    status = read_status(repo.path, changed)
    assert status is not None and status.needs_rebuild
    assert delete_index(repo.path, store.options)
    assert not list(store.indexes.iterdir()) and not store.repository_keys


def test_nothing_is_written_into_the_repository(repo: TestRepo, store: Store) -> None:
    varied(repo, 5)

    def content() -> dict[str, tuple[int, int]]:
        found = [path for path in repo.path.rglob("*") if not path.is_symlink()]
        return {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in found}

    before = content()
    store.update()
    assert content() == before


def test_old_sqlite_is_refused(
    repo: TestRepo, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.commit_file("a", "a\n")
    monkeypatch.setattr(database.sqlite3, "sqlite_version_info", (3, 42, 0))
    with pytest.raises(UnsupportedDatabaseError, match=r"3\.43"):
        store.open()


def test_database_errors_are_sorted() -> None:
    connection = sqlite3.connect(":memory:")
    with pytest.raises(IndexAccessError) as caught, database.guarded():
        connection.execute("SELECT * FROM private_name")
    assert "private" not in str(caught.value) and caught.value.__cause__ is None
    connection.execute("CREATE TABLE t (x TEXT)")
    connection.execute("INSERT INTO t VALUES (CAST(x'ff707269766174' AS TEXT))")
    with pytest.raises(IndexDamagedError), database.guarded():
        connection.execute("SELECT x FROM t").fetchone()
    connection.close()
