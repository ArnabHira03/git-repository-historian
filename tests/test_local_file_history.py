from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from git_repository_historian.models import (
    ChangeKind,
    Completeness,
    FileHistoryEntry,
    FileHistoryResult,
    GapCause,
    LimitKind,
)
from git_repository_historian.reader.errors import RequestError
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import GIT, TestRepo


def history(
    repo: TestRepo, path: str | bytes, revision: str = "HEAD", limits: Limits | None = None
) -> FileHistoryResult:
    reader = LocalGitReader(repo.path, limits=limits)
    return reader.file_history(reader.snapshot(), path, revision)


def summary(result: FileHistoryResult) -> list[tuple[str, str, ChangeKind]]:
    return [(e.commit, e.path.text, e.change) for e in result.entries]


def by_commit(result: FileHistoryResult, commit: str) -> FileHistoryEntry:
    found = [e for e in result.entries if e.commit == commit]
    assert len(found) == 1
    return found[0]


def lines(prefix: str, count: int) -> str:
    return "".join(f"{prefix} line number {n} with some distinct words\n" for n in range(count))


def conflict_merge(repo: TestRepo, branch: str, path: str, content: str) -> str:
    stamp = repo.tick()
    env = dict(repo.env, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
    subprocess.run(
        [GIT, "merge", "--no-ff", "-q", "-m", "merge", branch],
        cwd=repo.path,
        env=env,
        capture_output=True,
        check=False,
    )
    repo.write(path, content)
    repo.git("add", "-A")
    subprocess.run(
        [GIT, "commit", "-q", "--no-edit"], cwd=repo.path, env=env, check=True, capture_output=True
    )
    return repo.rev()


def test_simple_edits(repo: TestRepo) -> None:
    first = repo.commit_file("f.txt", "one\n")
    second = repo.commit_file("f.txt", "one\ntwo\n")
    repo.commit_file("other.txt", "x\n")
    third = repo.commit_file("f.txt", "one\ntwo\nthree\n")
    result = history(repo, "f.txt")
    assert result.revision == third
    assert result.path.raw == b"f.txt"
    assert summary(result) == [
        (third, "f.txt", ChangeKind.MODIFIED),
        (second, "f.txt", ChangeKind.MODIFIED),
        (first, "f.txt", ChangeKind.ADDED),
    ]
    assert result.entries[0].parent == repo.rev("HEAD~1")
    assert result.entries[1].parent == first
    assert result.entries[-1].parent is None
    assert not result.entries[-1].path_reused
    assert not result.ambiguous
    assert result.certainty.completeness is Completeness.COMPLETE


def test_rename_without_edit(repo: TestRepo) -> None:
    added = repo.commit_file("a.txt", lines("a", 10))
    repo.git("mv", "a.txt", "b.txt")
    moved = repo.commit("move")
    edited = repo.commit_file("b.txt", lines("a", 11))
    result = history(repo, "b.txt")
    assert summary(result) == [
        (edited, "b.txt", ChangeKind.MODIFIED),
        (moved, "b.txt", ChangeKind.RENAMED),
        (added, "a.txt", ChangeKind.ADDED),
    ]
    rename = result.entries[1]
    assert rename.previous_path is not None and rename.previous_path.text == "a.txt"
    assert rename.score == 100
    assert rename.parent == added
    assert rename.candidates == ()


def test_rename_with_edit(repo: TestRepo) -> None:
    added = repo.commit_file("a.txt", lines("a", 10))
    (repo.path / "a.txt").unlink()
    repo.write("b.txt", lines("a", 10) + "extra\n")
    moved = repo.commit("move and edit")
    result = history(repo, "b.txt")
    assert summary(result) == [
        (moved, "b.txt", ChangeKind.RENAMED),
        (added, "a.txt", ChangeKind.ADDED),
    ]
    score = result.entries[0].score
    assert score is not None and 50 <= score < 100


def test_rename_on_side_branch_then_merged(repo: TestRepo) -> None:
    added = repo.commit_file("a.txt", lines("a", 10))
    repo.git("checkout", "-q", "-b", "side")
    repo.git("mv", "a.txt", "b.txt")
    moved = repo.commit("move")
    repo.git("checkout", "-q", "main")
    repo.commit_file("other.txt", "x\n")
    merge = repo.merge("side")
    result = history(repo, "b.txt")
    assert merge not in [e.commit for e in result.entries]
    assert summary(result) == [
        (moved, "b.txt", ChangeKind.RENAMED),
        (added, "a.txt", ChangeKind.ADDED),
    ]


def test_conflict_resolution_merge_is_listed(repo: TestRepo) -> None:
    repo.commit_file("f.txt", "base\n")
    repo.git("checkout", "-q", "-b", "side")
    side = repo.commit_file("f.txt", "side\n")
    repo.git("checkout", "-q", "main")
    main = repo.commit_file("f.txt", "main\n")
    merge = conflict_merge(repo, "side", "f.txt", "resolved\n")
    result = history(repo, "f.txt")
    entry = by_commit(result, merge)
    assert entry.is_merge
    assert entry.parent is None
    assert entry.change is ChangeKind.MODIFIED
    assert result.entries[0].commit == merge
    commits = [e.commit for e in result.entries]
    assert side in commits and main in commits
    assert len(commits) == len(set(commits)) == 4


def test_merge_taking_one_side_is_not_listed(repo: TestRepo) -> None:
    base = repo.commit_file("f.txt", "base\n")
    repo.git("checkout", "-q", "-b", "side")
    side = repo.commit_file("f.txt", "side\n")
    repo.git("checkout", "-q", "main")
    repo.commit_file("other.txt", "x\n")
    merge = repo.merge("side")
    result = history(repo, "f.txt")
    assert [e.commit for e in result.entries] == [side, base]
    assert merge not in [e.commit for e in result.entries]


def test_discarded_side_changes_are_still_listed(repo: TestRepo) -> None:
    base = repo.commit_file("f.txt", "base\n")
    repo.git("checkout", "-q", "-b", "side")
    side = repo.commit_file("f.txt", "side\n")
    repo.git("checkout", "-q", "main")
    main = repo.commit_file("f.txt", "main\n")
    merge = repo.merge("side", strategy="ours")
    result = history(repo, "f.txt")
    commits = [e.commit for e in result.entries]
    assert merge not in commits
    assert set(commits) == {side, main, base}
    assert commits[-1] == base
    assert result.certainty.completeness is Completeness.COMPLETE


def test_combined_file_lists_both_sources(repo: TestRepo) -> None:
    repo.write("a.txt", lines("alpha", 10))
    repo.write("b.txt", lines("beta", 10))
    repo.commit("two files")
    (repo.path / "a.txt").unlink()
    (repo.path / "b.txt").unlink()
    repo.write("c.txt", lines("alpha", 10) + lines("beta", 10) + lines("gamma", 4))
    combined = repo.commit("combine")
    result = history(repo, "c.txt")
    assert result.ambiguous
    entry = result.entries[0]
    assert entry.commit == combined
    names = {c.path.text for c in entry.candidates}
    if entry.previous_path is not None:
        names.add(entry.previous_path.text)
    assert names == {"a.txt", "b.txt"}
    assert all(c.score is not None and c.score >= 30 for c in entry.candidates)
    assert all(c.parent == entry.parent for c in entry.candidates)
    assert result.certainty.completeness is Completeness.COMPLETE


def test_split_file_lists_original(repo: TestRepo) -> None:
    repo.commit_file("orig.txt", lines("first", 10) + lines("second", 10))
    repo.write("orig.txt", lines("first", 10))
    repo.write("new.txt", lines("second", 10))
    split = repo.commit("split")
    result = history(repo, "new.txt")
    assert len(result.entries) == 1
    entry = result.entries[0]
    assert entry.commit == split
    assert entry.change is ChangeKind.ADDED
    assert [c.path.text for c in entry.candidates] == ["orig.txt"]
    score = entry.candidates[0].score
    assert score is not None and score >= 30
    assert result.ambiguous


def test_path_reused(repo: TestRepo) -> None:
    repo.commit_file("f.txt", "old\n")
    (repo.path / "f.txt").unlink()
    repo.commit("delete")
    again = repo.commit_file("f.txt", "new content entirely\n")
    result = history(repo, "f.txt")
    assert len(result.entries) == 1
    entry = result.entries[0]
    assert entry.commit == again
    assert entry.change is ChangeKind.ADDED
    assert entry.parent is not None
    assert entry.path_reused


def test_candidate_limit(repo: TestRepo) -> None:
    for name in ("d1.txt", "d2.txt", "d3.txt"):
        repo.write(name, lines(name, 5))
    repo.commit("three files")
    for name in ("d1.txt", "d2.txt", "d3.txt"):
        (repo.path / name).unlink()
    repo.write("new.txt", lines("unrelated", 5))
    commit = repo.commit("replace")
    result = history(repo, "new.txt", limits=Limits(candidate_paths_per_step=1))
    entry = result.entries[0]
    assert entry.change is ChangeKind.ADDED
    assert entry.candidates_truncation is not None
    assert entry.candidates_truncation.kind is LimitKind.CANDIDATE_PATHS
    assert entry.candidates_truncation.value == 1
    assert entry.candidates_truncation.affected == f"commit {commit}"
    unscored = [c for c in entry.candidates if c.score is None]
    assert [c.path.text for c in unscored] == ["d2.txt", "d3.txt"]
    assert result.ambiguous


def test_branch_moved_after_snapshot(repo: TestRepo) -> None:
    repo.commit_file("f.txt", "one\n")
    repo.commit_file("f.txt", "two\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    before = reader.file_history(snapshot, "f.txt")
    repo.commit_file("f.txt", "three\n")
    after = reader.file_history(snapshot, "f.txt")
    assert after == before
    assert len(after.entries) == 2


def test_folder_and_absent_are_refused(repo: TestRepo) -> None:
    repo.commit_file("dir/f.txt", "x\n")
    with pytest.raises(RequestError):
        history(repo, "dir")
    with pytest.raises(RequestError):
        history(repo, "missing.txt")


def test_shallow_clone_is_partial(repo: TestRepo, tmp_path: Path) -> None:
    repo.commit_file("f.txt", "one\n")
    boundary = repo.commit_file("f.txt", "two\n")
    top = repo.commit_file("f.txt", "three\n")
    destination = tmp_path / "shallow"
    repo.git_bytes("clone", "-q", "--depth", "2", f"file://{repo.path}", str(destination))
    copy = TestRepo(destination, repo.env)
    result = history(copy, "f.txt")
    assert summary(result) == [
        (top, "f.txt", ChangeKind.MODIFIED),
        (boundary, "f.txt", ChangeKind.UNKNOWN),
    ]
    assert result.entries[1].parent is None
    assert result.certainty.completeness is Completeness.PARTIAL
    assert [g.cause for g in result.certainty.reasons] == [GapCause.SHALLOW_BOUNDARY]


def test_sha256_repository(make_repo: Callable[..., TestRepo]) -> None:
    repo = make_repo("sha256", object_format="sha256")
    added = repo.commit_file("a.txt", lines("a", 10))
    repo.git("mv", "a.txt", "b.txt")
    moved = repo.commit("move")
    result = history(repo, "b.txt")
    assert len(moved) == 64
    assert summary(result) == [
        (moved, "b.txt", ChangeKind.RENAMED),
        (added, "a.txt", ChangeKind.ADDED),
    ]
    assert result.certainty.completeness is Completeness.COMPLETE


def test_unusual_file_name(repo: TestRepo) -> None:
    raw = b"we ird \xff\x1e name.txt"
    target = repo.path / os.fsdecode(raw)
    target.write_text("one\n")
    first = repo.commit("add")
    target.write_text("two\n")
    second = repo.commit("edit")
    result = history(repo, raw)
    assert [(e.commit, e.change) for e in result.entries] == [
        (second, ChangeKind.MODIFIED),
        (first, ChangeKind.ADDED),
    ]
    assert all(e.path.raw == raw and e.path.altered for e in result.entries)
    assert result.path.raw == raw
