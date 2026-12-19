from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from git_repository_historian.models import (
    Completeness,
    GapCause,
    LineHistoryResult,
    LineHistoryStatus,
    LineOrigin,
    RepoPath,
)
from git_repository_historian.reader.errors import RequestError
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import TestRepo

BLOCK = "".join(
    f"def moved_function_number_{n}(argument_value):\n    return argument_value * {n}\n"
    for n in range(4)
)
FILLER = "".join(f"unrelated_line_{n} = {n} * 1000\n" for n in range(30))


def history(
    repo: TestRepo, path: str | bytes, start: Any, end: Any, **kw: Any
) -> LineHistoryResult:
    reader = LocalGitReader(repo.path)
    return reader.line_history(reader.snapshot(), path, start, end, **kw)


def lines(*values: str) -> str:
    return "".join(f"{v}\n" for v in values)


def pairs(result: LineHistoryResult) -> list[tuple[str, str]]:
    return [(e.commit, e.path.text) for e in result.entries]


def test_edits_across_commits_newest_first(repo: TestRepo) -> None:
    c1 = repo.commit_file("f.txt", lines("a", "b", "c", "d"))
    c2 = repo.commit_file("f.txt", lines("a", "B", "c", "d"))
    repo.commit_file("other.txt", "x\n")
    c4 = repo.commit_file("f.txt", lines("a", "B", "C", "d"))
    c5 = repo.commit_file("f.txt", lines("A", "B", "C", "d"))
    result = history(repo, "f.txt", 2, 3)
    assert result.status is LineHistoryStatus.COMPLETE
    assert result.certainty.completeness is Completeness.COMPLETE
    assert result.revision == c5
    assert result.path == RepoPath.from_str("f.txt")
    assert (result.start, result.end, result.line_count) == (2, 3, 4)
    assert pairs(result) == [(c4, "f.txt"), (c2, "f.txt"), (c1, "f.txt")]
    assert result.origin_elsewhere is None
    assert result.note


def test_renames_carry_old_and_new_paths(repo: TestRepo) -> None:
    base = [f"line {n}" for n in range(10)]
    c1 = repo.commit_file("f.txt", lines(*base))
    c2 = repo.commit_file("f.txt", lines(*base[:2], "two", *base[3:]))
    (repo.path / "d").mkdir()
    repo.git("mv", "f.txt", "d/g h.txt")
    repo.commit("rename")
    c4 = repo.commit_file("d/g h.txt", lines(*base[:2], "TWO", *base[3:]))
    repo.git("mv", "d/g h.txt", "é.txt")
    c5 = repo.commit_file("é.txt", lines(*base[:2], "Two!", *base[3:]))
    result = history(repo, "é.txt", 3, 3)
    assert result.status is LineHistoryStatus.COMPLETE
    assert pairs(result) == [(c5, "é.txt"), (c4, "d/g h.txt"), (c2, "f.txt"), (c1, "f.txt")]
    assert result.entries[0].path.raw == "é.txt".encode()


def test_lines_moved_from_another_file(repo: TestRepo) -> None:
    c1 = repo.commit_file("a.py", FILLER + BLOCK)
    repo.commit_file("b.py", lines("x = 1", "y = 2"))
    repo.write("a.py", FILLER)
    c3 = repo.commit_file("b.py", "x = 1\n" + BLOCK + "y = 2\n", "move")
    result = history(repo, "b.py", 2, 9)
    assert result.status is LineHistoryStatus.PARTIAL
    assert result.certainty.completeness is Completeness.PARTIAL
    assert pairs(result) == [(c3, "b.py")]
    assert result.origin_elsewhere == LineOrigin(RepoPath.from_str("a.py"), c1)
    assert [g.cause for g in result.certainty.reasons] == [GapCause.CONTINUES_IN_OTHER_FILE]


def test_lines_moved_into_added_file(repo: TestRepo) -> None:
    c1 = repo.commit_file("a.py", FILLER + BLOCK)
    repo.write("a.py", FILLER)
    c2 = repo.commit_file("c.py", BLOCK, "split")
    result = history(repo, "c.py", 1, 8)
    assert result.status is LineHistoryStatus.PARTIAL
    assert pairs(result) == [(c2, "c.py")]
    assert result.origin_elsewhere == LineOrigin(RepoPath.from_str("a.py"), c1)


@pytest.mark.parametrize(("start", "end"), [(3, 2), (4, 5), (0, 2), (5, 5), (-1, 1)])
def test_invalid_range(repo: TestRepo, start: int, end: int) -> None:
    repo.commit_file("f.txt", lines("a", "b", "c", "d"))
    result = history(repo, "f.txt", start, end)
    assert result.status is LineHistoryStatus.INVALID_RANGE
    assert result.line_count == 4
    assert result.entries == ()
    assert result.certainty.completeness is Completeness.COMPLETE


def test_line_count_without_final_newline(repo: TestRepo) -> None:
    repo.commit_file("f.txt", "a\nb")
    assert history(repo, "f.txt", 3, 3).line_count == 2
    assert history(repo, "f.txt", 2, 2).status is LineHistoryStatus.COMPLETE


@pytest.mark.parametrize(("start", "end"), [(1.0, 2), (True, 2), ("1", 2), (1, None)])
def test_non_integer_lines(repo: TestRepo, start: Any, end: Any) -> None:
    repo.commit_file("f.txt", lines("a", "b"))
    with pytest.raises(RequestError):
        history(repo, "f.txt", start, end)


def test_unsupported_entries(repo: TestRepo) -> None:
    c1 = repo.commit_file("f.txt", lines("a", "b"))
    repo.write("bin.dat", b"text\x00more\n")
    repo.write("dir/x.txt", "x\n")
    os.symlink("f.txt", repo.path / "link")
    repo.git("add", "-A")
    repo.git("update-index", "--add", "--cacheinfo", f"160000,{c1},sub")
    repo.commit("kinds", all_files=False)
    for path in ("bin.dat", "dir", "link", "sub"):
        result = history(repo, path, 1, 1)
        assert result.status is LineHistoryStatus.UNSUPPORTED, path
        assert result.entries == ()
        assert result.certainty.completeness is Completeness.COMPLETE


def test_absent_path(repo: TestRepo) -> None:
    repo.commit_file("f.txt", lines("a"))
    with pytest.raises(RequestError):
        history(repo, "missing.txt", 1, 1)


def test_uses_snapshot_position(repo: TestRepo) -> None:
    c1 = repo.commit_file("f.txt", lines("a", "b"))
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    repo.commit_file("f.txt", lines("A", "b"))
    result = reader.line_history(snapshot, "f.txt", 1, 1, "main")
    assert result.revision == c1
    assert pairs(result) == [(c1, "f.txt")]


def test_shallow_boundary(repo: TestRepo, tmp_path: Path) -> None:
    commits = [repo.commit_file("f.txt", lines(f"v{n}", "same")) for n in range(3)]
    destination = tmp_path / "shallow"
    repo.git_bytes("clone", "-q", "--depth", "1", f"file://{repo.path}", str(destination))
    copy = TestRepo(destination, repo.env)
    result = history(copy, "f.txt", 1, 2)
    assert result.status is LineHistoryStatus.PARTIAL
    assert pairs(result) == [(commits[2], "f.txt")]
    assert result.origin_elsewhere is None
    gaps = result.certainty.reasons
    assert [g.cause for g in gaps] == [GapCause.SHALLOW_BOUNDARY]
    assert gaps[0].object_ids == (commits[1],)
    assert gaps[0].affected == f"commit {commits[2]}"


def _delete_loose(repo: TestRepo, oid: str) -> None:
    (repo.path / ".git" / "objects" / oid[:2] / oid[2:]).unlink()


def test_missing_current_blob(repo: TestRepo) -> None:
    repo.commit_file("f.txt", lines("a", "b"))
    blob = repo.rev("HEAD:f.txt")
    _delete_loose(repo, blob)
    result = history(repo, "f.txt", 1, 1)
    assert result.status is LineHistoryStatus.UNKNOWN
    assert result.entries == ()
    assert result.certainty.completeness is Completeness.UNKNOWN
    assert result.certainty.reasons[0].cause is GapCause.MISSING_OBJECT
    assert blob in result.certainty.reasons[0].object_ids


def test_missing_older_blob(repo: TestRepo) -> None:
    repo.commit_file("f.txt", lines("a", "b"))
    blob = repo.rev("HEAD:f.txt")
    repo.commit_file("f.txt", lines("A", "b"))
    _delete_loose(repo, blob)
    result = history(repo, "f.txt", 1, 1)
    assert result.status is LineHistoryStatus.UNKNOWN
    assert result.entries == ()
    assert result.certainty.completeness is Completeness.UNKNOWN
    assert result.certainty.reasons[0].cause is GapCause.MISSING_OBJECT
    assert blob in result.certainty.reasons[0].object_ids


def test_sha256_repository(make_repo: Callable[..., TestRepo]) -> None:
    repo = make_repo("sha256", object_format="sha256")
    c1 = repo.commit_file("f.txt", lines("a", "b"))
    c2 = repo.commit_file("f.txt", lines("a", "B"))
    result = history(repo, "f.txt", 2, 2)
    assert len(c1) == 64
    assert result.status is LineHistoryStatus.COMPLETE
    assert pairs(result) == [(c2, "f.txt"), (c1, "f.txt")]
