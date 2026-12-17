from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from git_repository_historian.models import (
    ChangeKind,
    Completeness,
    FilePatch,
    GapCause,
    LimitKind,
    PatchLineKind,
    PatchResult,
    WarningCode,
)
from git_repository_historian.reader.errors import RequestError
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import TestRepo


def by_path(result: PatchResult) -> dict[str, FilePatch]:
    return {item.change.path.text: item for item in result.files}


def numbered(count: int, prefix: str = "line") -> str:
    return "".join(f"{prefix} {n}\n" for n in range(count))


def test_modified_file_hunks_and_line_numbers(repo: TestRepo) -> None:
    base = repo.commit_file("a.txt", "one\ntwo\nthree\n")
    head = repo.commit_file("a.txt", "one\nTWO\nthree\n")
    reader = LocalGitReader(repo.path)
    result = reader.patch(reader.snapshot(), "main")
    assert result.commit == head
    assert result.parent == base
    assert result.parent_number == 1
    assert result.certainty.completeness is Completeness.COMPLETE
    assert result.truncation is None
    [item] = result.files
    assert item.change.kind is ChangeKind.MODIFIED
    assert not item.binary
    assert item.raw
    [hunk] = item.hunks
    assert (hunk.old_start, hunk.old_count, hunk.new_start, hunk.new_count) == (1, 3, 1, 3)
    shape = [(line.kind, line.old_number, line.new_number) for line in hunk.lines]
    assert shape == [
        (PatchLineKind.CONTEXT, 1, 1),
        (PatchLineKind.DELETED, 2, None),
        (PatchLineKind.ADDED, None, 2),
        (PatchLineKind.CONTEXT, 3, 3),
    ]
    assert b"TWO" in hunk.lines[2].content


def test_root_commit_has_no_parent(repo: TestRepo) -> None:
    root = repo.commit_file("a.txt", "hello\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    result = reader.patch(snapshot, "main")
    assert result.commit == root
    assert result.parent is None
    assert result.parent_number == 1
    [item] = result.files
    assert item.change.kind is ChangeKind.ADDED
    assert item.hunks[0].lines[0].new_number == 1
    with pytest.raises(RequestError):
        reader.patch(snapshot, "main", parent=2)


def merge_repo(repo: TestRepo) -> tuple[str, str, str]:
    repo.commit_file("a.txt", "base\n")
    repo.git("checkout", "-q", "-b", "side")
    side = repo.commit_file("s.txt", "side\n")
    repo.git("checkout", "-q", "main")
    first = repo.commit_file("m.txt", "main\n")
    merge = repo.merge("side")
    return merge, first, side


def test_merge_parents(repo: TestRepo) -> None:
    merge, first, side = merge_repo(repo)
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    one = reader.patch(snapshot, "main", parent=1)
    two = reader.patch(snapshot, "main", parent=2)
    assert one.commit == two.commit == merge
    assert (one.parent, one.parent_number) == (first, 1)
    assert (two.parent, two.parent_number) == (side, 2)
    assert set(by_path(one)) == {"s.txt"}
    assert set(by_path(two)) == {"m.txt"}
    for bad in (0, 3, True):
        with pytest.raises(RequestError):
            reader.patch(snapshot, "main", parent=bad)


def test_revision_forms(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "1\n")
    second = repo.commit_file("a.txt", "2\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    assert reader.patch(snapshot, "main").commit == second
    assert reader.patch(snapshot, "main~1").commit == first
    assert reader.patch(snapshot, second[:10]).commit == second
    assert reader.patch(snapshot, first).commit == first


def test_branch_moved_after_snapshot(repo: TestRepo) -> None:
    pinned = repo.commit_file("a.txt", "1\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    repo.commit_file("a.txt", "2\n")
    result = reader.patch(snapshot, "main")
    assert result.commit == pinned
    assert result.parent is None


def test_paths_filter(repo: TestRepo) -> None:
    repo.commit_file("keep.txt", "keep\n")
    repo.write("a.txt", "a\n")
    repo.write("dir/b.txt", "b\n")
    repo.write("dir/c.txt", "c\n")
    repo.write("dirx.txt", "x\n")
    repo.commit()
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    single = reader.patch(snapshot, "main", paths=["a.txt"])
    assert set(by_path(single)) == {"a.txt"}
    assert single.files[0].hunks
    folder = reader.patch(snapshot, "main", paths=[b"dir"])
    assert set(by_path(folder)) == {"dir/b.txt", "dir/c.txt"}
    assert all(item.hunks for item in folder.files)
    assert reader.patch(snapshot, "main", paths=["nothing"]).files == ()
    with pytest.raises(RequestError):
        reader.patch(snapshot, "main", paths=["../x"])


def test_rename_with_edit(repo: TestRepo) -> None:
    repo.commit_file("old.txt", numbered(20))
    repo.git("mv", "old.txt", "new.txt")
    repo.write("new.txt", numbered(20).replace("line 10\n", "changed 10\n"))
    repo.commit()
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    [item] = reader.patch(snapshot, "main").files
    assert item.change.kind is ChangeKind.RENAMED
    assert item.change.old_path is not None and item.change.old_path.text == "old.txt"
    assert item.change.new_path is not None and item.change.new_path.text == "new.txt"
    kinds = [line.kind for hunk in item.hunks for line in hunk.lines]
    assert PatchLineKind.ADDED in kinds and PatchLineKind.DELETED in kinds
    [filtered] = reader.patch(snapshot, "main", paths=["old.txt"]).files
    assert filtered.change.kind is ChangeKind.RENAMED
    assert filtered.hunks


def test_binary_file(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "a\n")
    repo.commit_file("blob.bin", b"\x00\x01\x02binary\x00")
    reader = LocalGitReader(repo.path)
    [item] = reader.patch(reader.snapshot(), "main").files
    assert item.binary
    assert item.hunks == ()


def test_file_too_large(repo: TestRepo) -> None:
    repo.commit_file("base.txt", "base\n")
    repo.write("big.txt", numbered(100))
    repo.write("small.txt", "small\n")
    repo.commit()
    reader = LocalGitReader(repo.path, limits=Limits(diff_file_bytes=200))
    result = reader.patch(reader.snapshot(), "main")
    files = by_path(result)
    assert files["big.txt"].too_large
    assert files["big.txt"].hunks == ()
    assert files["small.txt"].hunks
    assert not files["small.txt"].too_large
    assert result.certainty.completeness is Completeness.PARTIAL
    limits = [gap.limit for gap in result.certainty.reasons if gap.limit is not None]
    assert [limit.kind for limit in limits] == [LimitKind.DIFF_FILE_SIZE]


def test_request_line_truncation(repo: TestRepo) -> None:
    repo.commit_file("base.txt", "base\n")
    for name in ("a.txt", "b.txt", "c.txt"):
        repo.write(name, numbered(10, name))
    repo.commit()
    reader = LocalGitReader(repo.path, limits=Limits(patch_request_lines=5))
    snapshot = reader.snapshot()
    result = reader.patch(snapshot, "main")
    assert result.truncation is not None
    assert result.truncation.kind is LimitKind.PATCH_REQUEST_LINES
    assert result.certainty.completeness is Completeness.PARTIAL
    assert any(gap.cause is GapCause.LIMIT_REACHED for gap in result.certainty.reasons)
    names = [item.change.path.text for item in result.files]
    assert names == ["a.txt", "b.txt", "c.txt"]
    assert all(item.truncated for item in result.files)
    assert result.files[2].hunks == ()
    assert result.files[2].truncation == result.truncation
    again = reader.patch(snapshot, "main~1")
    assert again.files[0].change.path.text == "base.txt"


def test_missing_blob(repo: TestRepo) -> None:
    repo.write("a.txt", "a1\n")
    repo.write("b.txt", "b1\n")
    repo.commit()
    repo.write("a.txt", "a2\n")
    repo.write("b.txt", "b2\n")
    repo.commit()
    blob = repo.rev("HEAD:b.txt")
    (repo.path / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    reader = LocalGitReader(repo.path)
    result = reader.patch(reader.snapshot(), "main")
    files = by_path(result)
    assert files["b.txt"].content_missing
    assert files["b.txt"].hunks == ()
    assert files["a.txt"].hunks
    assert not files["a.txt"].content_missing
    assert result.certainty.completeness is Completeness.PARTIAL
    assert any(gap.cause is GapCause.MISSING_OBJECT for gap in result.certainty.reasons)
    missing = [w for w in result.warnings if w.code is WarningCode.CONTENT_MISSING]
    assert [w.object_id for w in missing] == [blob]


def test_shallow_boundary(repo: TestRepo, tmp_path: Path) -> None:
    repo.commit_file("a.txt", "1\n")
    head = repo.commit_file("a.txt", "2\n")
    copy = tmp_path / "shallow"
    repo.git_bytes("clone", "-q", "--depth", "1", f"file://{repo.path}", str(copy))
    reader = LocalGitReader(copy)
    result = reader.patch(reader.snapshot(), "main")
    assert result.commit == head
    assert result.files == ()
    assert result.certainty.completeness is Completeness.UNKNOWN
    [gap] = result.certainty.reasons
    assert gap.cause is GapCause.SHALLOW_BOUNDARY
    assert gap.object_ids == (head,)


def test_sha256_repository(make_repo: Callable[..., TestRepo]) -> None:
    repo = make_repo("sha256", object_format="sha256")
    base = repo.commit_file("a.txt", "one\n")
    head = repo.commit_file("a.txt", "two\n")
    reader = LocalGitReader(repo.path)
    result = reader.patch(reader.snapshot(), "main")
    assert len(result.commit) == 64
    assert (result.commit, result.parent) == (head, base)
    [item] = result.files
    assert [line.kind for line in item.hunks[0].lines] == [
        PatchLineKind.DELETED,
        PatchLineKind.ADDED,
    ]
