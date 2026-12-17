from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from git_repository_historian.models import (
    BlameMode,
    Completeness,
    GapCause,
    WarningCode,
)
from git_repository_historian.reader.errors import LimitReachedError, RequestError
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import TestRepo

BLOCK = "".join(f"this is a fairly long line of moved text number {n}\n" for n in range(8))


def codes(result: object) -> set[WarningCode]:
    return {w.code for w in getattr(result, "warnings", ())}


def numbered(count: int, suffix: str = "") -> str:
    return "".join(f"line {n}{suffix}\n" for n in range(1, count + 1))


def test_strict_basics(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "one\ntwo\nthree\n")
    second = repo.commit_file("a.txt", "one\nTWO\nthree\nfour")
    reader = LocalGitReader(repo.path)
    result = reader.blame(reader.snapshot(), "a.txt")
    assert result.commit == second
    assert result.path.raw == b"a.txt"
    assert result.mode_requested is BlameMode.STRICT
    assert result.options_used == ()
    assert result.ignored_commits == ()
    assert result.certainty.completeness is Completeness.COMPLETE
    assert result.marks_supported
    assert result.git_version >= (2, 23, 0)
    assert result.ignore_revs_file is None
    assert not result.whitespace_only_fallback
    assert [line.final_line for line in result.lines] == [1, 2, 3, 4]
    assert [line.origin_commit for line in result.lines] == [first, second, first, second]
    assert [line.content for line in result.lines] == [b"one", b"TWO", b"three", b"four"]
    assert not any(line.origin_unknown for line in result.lines)


def test_range_and_limits(repo: TestRepo) -> None:
    repo.commit_file("a.txt", numbered(10))
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    result = reader.blame(snapshot, "a.txt", start=3, end=5)
    assert [line.final_line for line in result.lines] == [3, 4, 5]
    assert result.lines[0].content == b"line 3"
    with pytest.raises(RequestError, match="10 lines"):
        reader.blame(snapshot, "a.txt", start=3, end=11)
    with pytest.raises(RequestError):
        reader.blame(snapshot, "a.txt", start=3)
    with pytest.raises(RequestError):
        reader.blame(snapshot, "a.txt", start=5, end=3)
    small = LocalGitReader(repo.path, limits=Limits(blame_lines=4))
    small_snapshot = small.snapshot()
    with pytest.raises(RequestError, match="line range"):
        small.blame(small_snapshot, "a.txt")
    assert len(small.blame(small_snapshot, "a.txt", start=1, end=4).lines) == 4


def test_empty_file(repo: TestRepo) -> None:
    repo.commit_file("empty.txt", "")
    reader = LocalGitReader(repo.path)
    result = reader.blame(reader.snapshot(), "empty.txt")
    assert result.lines == ()
    assert result.certainty.completeness is Completeness.COMPLETE


def test_semantic_finds_moved_block(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "head\n" + BLOCK + "tail\n")
    repo.write("a.txt", "head\ntail\n")
    repo.write("b.txt", "top\n" + BLOCK)
    second = repo.commit("move block")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    strict = reader.blame(snapshot, "b.txt")
    assert {line.origin_commit for line in strict.lines[1:]} == {second}
    semantic = reader.blame(snapshot, "b.txt", mode="semantic")
    assert semantic.mode_requested is BlameMode.SEMANTIC
    assert semantic.options_used == ("-w", "-M", "-C")
    assert semantic.lines[0].origin_commit == second
    assert {line.origin_commit for line in semantic.lines[1:]} == {first}
    assert {line.origin_path.raw for line in semantic.lines[1:]} == {b"a.txt"}
    assert [line.origin_line for line in semantic.lines[1:]] == list(range(2, 10))


def test_semantic_ignores_whitespace_change(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "call(one)\ncall(two)\n")
    second = repo.commit_file("a.txt", "call(one)\n    call(two)\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    assert reader.blame(snapshot, "a.txt").lines[1].origin_commit == second
    semantic = reader.blame(snapshot, "a.txt", mode=BlameMode.SEMANTIC)
    assert semantic.lines[1].origin_commit == first


def test_semantic_fallback(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "x\ny\n")
    second = repo.commit_file("a.txt", "x\n  y\n")
    reader = LocalGitReader(repo.path, limits=Limits(semantic_blame_seconds=0.000001))
    result = reader.blame(reader.snapshot(), "a.txt", mode="semantic")
    assert result.whitespace_only_fallback
    assert result.options_used == ("-w",)
    assert WarningCode.BLAME_SEMANTIC_FALLBACK in codes(result)
    assert result.lines[1].origin_commit != second


def test_invalid_mode(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "x\n")
    reader = LocalGitReader(repo.path)
    with pytest.raises(RequestError):
        reader.blame(reader.snapshot(), "a.txt", mode="fuzzy")


def test_ignore_revs(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "a\nb\nc\n")
    second = repo.commit_file("a.txt", "a\nB\nc\nd\n")
    reader = LocalGitReader(repo.path)
    result = reader.blame(reader.snapshot(), "a.txt", ignore_revs=[second, second])
    assert result.ignored_commits == (second,)
    assert result.options_used == (f"--ignore-rev={second}",)
    assert [line.ignored for line in result.lines] == [False, True, False, False]
    assert [line.unblamable for line in result.lines] == [False, False, False, True]
    assert result.lines[1].origin_commit == first


def test_bad_ignore_revs(repo: TestRepo) -> None:
    commit = repo.commit_file("a.txt", "a\n")
    blob = repo.rev("HEAD:a.txt")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    for bad in ([commit[:12]], ["0" * 40], [blob], ["x" * 40], [commit.upper()]):
        with pytest.raises(RequestError):
            reader.blame(snapshot, "a.txt", ignore_revs=bad)
    with pytest.raises(RequestError):
        reader.blame(snapshot, "a.txt", ignore_revs=commit)


def test_ignore_revs_file_reported_not_applied(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "a\nb\n")
    second = repo.commit_file("a.txt", "a\nB\n")
    content = f"# reformat\n\n{second}  # big change\nnot-an-id\n{'A' * 40}\n{second}\n"
    repo.commit_file(".git-blame-ignore-revs", content)
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    result = reader.blame(snapshot, "a.txt")
    report = result.ignore_revs_file
    assert report is not None
    assert report.path.raw == b".git-blame-ignore-revs"
    assert report.valid_entries == (second,)
    assert report.invalid_entries == 2
    assert not report.used
    assert WarningCode.BLAME_IGNORE_REVS_FILE_PRESENT in codes(result)
    assert result.lines[1].origin_commit == second
    assert not result.lines[1].ignored
    used = reader.blame(snapshot, "a.txt", ignore_revs=[second])
    assert used.ignore_revs_file is not None and used.ignore_revs_file.used


def test_ignore_revs_file_too_large_or_link(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "a\n")
    repo.commit_file(".git-blame-ignore-revs", "#" * 200 + "\n")
    small = LocalGitReader(repo.path, limits=Limits(small_file_bytes=100))
    result = small.blame(small.snapshot(), "a.txt")
    assert result.ignore_revs_file is None
    assert WarningCode.BLAME_IGNORE_REVS_IGNORED in codes(result)
    (repo.path / ".git-blame-ignore-revs").unlink()
    os.symlink("a.txt", repo.path / ".git-blame-ignore-revs")
    repo.commit("link")
    reader = LocalGitReader(repo.path)
    linked = reader.blame(reader.snapshot(), "a.txt")
    assert linked.ignore_revs_file is None
    assert WarningCode.BLAME_IGNORE_REVS_IGNORED in codes(linked)


def test_not_a_file(repo: TestRepo) -> None:
    sub = repo.commit_file("dir/a.txt", "a\n")
    repo.git("update-index", "--add", "--cacheinfo", f"160000,{sub},module")
    repo.commit("submodule", all_files=False)
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    for path in ("dir", "module", "absent.txt"):
        with pytest.raises(RequestError):
            reader.blame(snapshot, path)


def test_large_file(repo: TestRepo) -> None:
    repo.commit_file("a.txt", numbered(10))
    reader = LocalGitReader(repo.path, limits=Limits(content_file_bytes=20))
    with pytest.raises(LimitReachedError) as caught:
        reader.blame(reader.snapshot(), "a.txt")
    assert caught.value.limit is not None
    assert caught.value.limit.value == 20


def clone(repo: TestRepo, destination: Path, *args: str) -> TestRepo:
    repo.git_bytes("clone", "-q", *args, f"file://{repo.path}", str(destination))
    return TestRepo(destination, repo.env)


def test_shallow_clone_origin_unknown(repo: TestRepo, tmp_path: Path) -> None:
    root = repo.commit_file("a.txt", "one\n")
    repo.commit_file("a.txt", "one\ntwo\n")
    last = repo.commit_file("a.txt", "one\ntwo\nthree\n")
    shallow = clone(repo, tmp_path / "shallow", "--depth", "1")
    reader = LocalGitReader(shallow.path)
    result = reader.blame(reader.snapshot(), "a.txt")
    assert all(line.origin_commit == last for line in result.lines)
    assert all(line.origin_unknown for line in result.lines)
    assert result.certainty.completeness is Completeness.PARTIAL
    gaps = result.certainty.reasons
    assert gaps[0].cause is GapCause.SHALLOW_BOUNDARY
    assert gaps[0].object_ids == (last,)
    full = clone(repo, tmp_path / "full")
    full_reader = LocalGitReader(full.path)
    full_result = full_reader.blame(full_reader.snapshot(), "a.txt")
    assert full_result.lines[0].origin_commit == root
    assert not any(line.origin_unknown for line in full_result.lines)
    assert full_result.certainty.completeness is Completeness.COMPLETE


def test_missing_blob(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "unique content for the missing blob\n")
    blob = repo.rev("HEAD:a.txt")
    (repo.path / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    reader = LocalGitReader(repo.path)
    result = reader.blame(reader.snapshot(), "a.txt")
    assert result.lines == ()
    assert result.certainty.completeness is Completeness.UNKNOWN
    assert result.certainty.reasons[0].cause is GapCause.MISSING_OBJECT


def test_branch_moved_after_snapshot(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "a\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    repo.commit_file("a.txt", "a\nb\n")
    result = reader.blame(snapshot, "a.txt")
    assert result.commit == first
    assert len(result.lines) == 1
    assert result.lines[0].origin_commit == first


def test_odd_path(repo: TestRepo) -> None:
    name = 'we"ird\tné.txt'
    repo.commit_file(name, "x\n")
    reader = LocalGitReader(repo.path)
    result = reader.blame(reader.snapshot(), name)
    assert result.path.text == name
    assert result.lines[0].origin_path.text == name


def test_sha256(make_repo: Callable[..., TestRepo]) -> None:
    repo = make_repo("s", object_format="sha256")
    first = repo.commit_file("a.txt", "a\nb\nc\n")
    second = repo.commit_file("a.txt", "a\nB\nc\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    result = reader.blame(snapshot, "a.txt", ignore_revs=[second])
    assert [line.origin_commit for line in result.lines] == [first, first, first]
    assert result.lines[1].ignored
    with pytest.raises(RequestError):
        reader.blame(snapshot, "a.txt", ignore_revs=[second[:40]])
