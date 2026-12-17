from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from git_repository_historian.models import (
    ChangeKind,
    LimitKind,
    LimitRecord,
    LineCountGap,
    ObjectFormat,
    PatchLineKind,
    RepoPath,
)
from git_repository_historian.reader._git_commands import (
    RenameMode,
    cmd_diff_tree_changes,
    cmd_diff_tree_patch,
)
from git_repository_historian.reader.errors import ParseError
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import LocalGitReader
from git_repository_historian.reader.patch_parser import (
    ParsedFilePatch,
    PatchParser,
    parse_raw_changes,
)
from tests.conftest import TestRepo

SHA1 = ObjectFormat.SHA1
PATCH_OPTIONS = (
    "diff-tree",
    "-r",
    "-p",
    "--no-commit-id",
    "--full-index",
    "-U3",
    "--inter-hunk-context=0",
    "--src-prefix=a/",
    "--dst-prefix=b/",
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--diff-algorithm=myers",
)

Result = tuple[list[ParsedFilePatch], LimitRecord | None]


def patch_bytes(
    repo: TestRepo,
    commit: str,
    parent: str | None = None,
    renames: RenameMode = RenameMode.DETECT,
) -> bytes:
    reader = LocalGitReader(repo.path)
    command = cmd_diff_tree_patch(commit, parent, renames=renames)
    result = reader._context.runner.run(command, operation="test")
    assert result.ok
    return result.stdout


def change_bytes(repo: TestRepo, commit: str, parent: str | None = None) -> bytes:
    reader = LocalGitReader(repo.path)
    result = reader._context.runner.run(cmd_diff_tree_changes(commit, parent), operation="test")
    assert result.ok
    return result.stdout


def parse(
    data: bytes, limits: Limits | None = None, chunk: int | None = None, fmt: ObjectFormat = SHA1
) -> Result:
    parser = PatchParser(fmt, limits or Limits())
    out: list[ParsedFilePatch] = []
    if chunk is None:
        out += parser.feed(data)
    else:
        for start in range(0, len(data), chunk):
            out += parser.feed(data[start : start + chunk])
    out += parser.finish()
    return out, parser.request_truncation


def parse_every_way(
    data: bytes, limits: Limits | None = None, fmt: ObjectFormat = SHA1
) -> list[ParsedFilePatch]:
    whole = parse(data, limits, None, fmt)
    assert parse(data, limits, 1, fmt) == whole
    assert parse(data, limits, 7, fmt) == whole
    return whole[0]


def by_path(files: list[ParsedFilePatch]) -> dict[bytes, ParsedFilePatch]:
    return {(f.new_path or f.old_path or RepoPath.from_bytes(b"")).raw: f for f in files}


def kinds(patch: ParsedFilePatch) -> list[PatchLineKind]:
    return [line.kind for hunk in patch.hunks for line in hunk.lines]


def program(prefix: str) -> str:
    return "".join(f"    {prefix}{i} = {i}\n" for i in range(1, 11))


SOURCE = "def alpha():\n" + program("a") + "def beta():\n" + program("b")


def test_added_deleted_and_modified_with_sections(repo: TestRepo) -> None:
    repo.write("code.py", SOURCE)
    repo.write("doomed.txt", "bye\n")
    first = repo.commit()
    repo.write("code.py", SOURCE.replace("a6 = 6\n", "a6 = 60\n").replace("b8 = 8\n", "b8 = 80\n"))
    (repo.path / "doomed.txt").unlink()
    repo.write("fresh.txt", "one\ntwo\n")
    second = repo.commit()
    data = patch_bytes(repo, second, first)
    files = by_path(parse_every_way(data))
    assert b"".join(f.raw for f in parse(data)[0]) == data
    code = files[b"code.py"]
    assert code.old_path == code.new_path == RepoPath.from_str("code.py")
    assert code.truncation is None and not code.binary
    first_hunk, second_hunk = code.hunks
    assert (first_hunk.old_start, first_hunk.old_count) == (4, 7)
    assert (first_hunk.new_start, first_hunk.new_count) == (4, 7)
    assert first_hunk.section == b"def alpha():"
    assert (second_hunk.old_start, second_hunk.old_count, second_hunk.new_count) == (17, 6, 6)
    assert second_hunk.section == b"def beta():"
    line = first_hunk.lines[0]
    assert (line.kind, line.content, line.old_number, line.new_number) == (
        PatchLineKind.CONTEXT,
        b"    a3 = 3",
        4,
        4,
    )
    deleted = first_hunk.lines[3]
    added = first_hunk.lines[4]
    assert (deleted.kind, deleted.content, deleted.old_number, deleted.new_number) == (
        PatchLineKind.DELETED,
        b"    a6 = 6",
        7,
        None,
    )
    assert (added.kind, added.content, added.old_number, added.new_number) == (
        PatchLineKind.ADDED,
        b"    a6 = 60",
        None,
        7,
    )
    assert second_hunk.lines[-1].old_number == 22
    doomed = files[b"doomed.txt"]
    assert doomed.new_path is None and doomed.old_path == RepoPath.from_str("doomed.txt")
    assert kinds(doomed) == [PatchLineKind.DELETED]
    assert doomed.hunks[0].new_start == 0 and doomed.hunks[0].new_count == 0
    fresh = files[b"fresh.txt"]
    assert fresh.old_path is None and fresh.new_path == RepoPath.from_str("fresh.txt")
    assert [line.content for line in fresh.hunks[0].lines] == [b"one", b"two"]
    assert [line.new_number for line in fresh.hunks[0].lines] == [1, 2]


def test_no_newline_at_end_on_either_side(repo: TestRepo) -> None:
    repo.write("both", "x")
    repo.write("gains", "keep\nend")
    repo.write("loses", "keep\nend\n")
    first = repo.commit()
    repo.write("both", "y")
    repo.write("gains", "keep\nend\n")
    repo.write("loses", "keep\nend")
    second = repo.commit()
    files = by_path(parse_every_way(patch_bytes(repo, second, first)))
    no_newline = PatchLineKind.NO_NEWLINE
    both = files[b"both"]
    assert kinds(both) == [PatchLineKind.DELETED, no_newline, PatchLineKind.ADDED, no_newline]
    marker = both.hunks[0].lines[1]
    assert marker.content == b" No newline at end of file"
    assert marker.old_number is None and marker.new_number is None
    assert both.hunks[0].old_count == 1 and both.hunks[0].new_count == 1
    assert kinds(files[b"gains"]) == [
        PatchLineKind.CONTEXT,
        PatchLineKind.DELETED,
        no_newline,
        PatchLineKind.ADDED,
    ]
    assert kinds(files[b"loses"]) == [
        PatchLineKind.CONTEXT,
        PatchLineKind.DELETED,
        PatchLineKind.ADDED,
        no_newline,
    ]


def test_renames_and_no_renames(repo: TestRepo) -> None:
    repo.write("old name.txt", "same\n")
    repo.write("edit.txt", "".join(f"line {i}\n" for i in range(20)))
    first = repo.commit()
    repo.git("mv", "old name.txt", "new name.txt")
    repo.git("mv", "edit.txt", "edited.txt")
    repo.write("edited.txt", "".join(f"line {i}\n" for i in range(20)).replace("line 9\n", "x\n"))
    second = repo.commit()
    files = by_path(parse_every_way(patch_bytes(repo, second, first)))
    pure = files[b"new name.txt"]
    assert pure.old_path == RepoPath.from_str("old name.txt")
    assert pure.hunks == () and not pure.binary
    assert b"rename from old name.txt\n" in pure.raw
    edited = files[b"edited.txt"]
    assert edited.old_path == RepoPath.from_str("edit.txt")
    assert len(edited.hunks) == 1 and edited.hunks[0].old_start == 7
    split = by_path(parse_every_way(patch_bytes(repo, second, first, RenameMode.OFF)))
    assert set(split) == {b"old name.txt", b"new name.txt", b"edit.txt", b"edited.txt"}
    assert split[b"old name.txt"].new_path is None
    assert split[b"new name.txt"].old_path is None
    assert kinds(split[b"new name.txt"]) == [PatchLineKind.ADDED]


def test_copy_headers_from_real_git(repo: TestRepo) -> None:
    repo.write("c.c", SOURCE)
    first = repo.commit()
    repo.write("c.c", SOURCE.replace("a6 = 6\n", "a6 = 60\n"))
    repo.write("copy of c.c", SOURCE.replace("a6 = 6\n", "a6 = 60\n"))
    second = repo.commit()
    data = repo.git_bytes(*PATCH_OPTIONS, "-C", "-C", first, second, "--")
    assert b"copy from c.c\n" in data
    files = by_path(parse_every_way(data))
    copied = files[b"copy of c.c"]
    assert copied.old_path == RepoPath.from_str("c.c")
    assert len(copied.hunks) == 1
    assert files[b"c.c"].old_path == RepoPath.from_str("c.c")
    added = by_path(parse_every_way(patch_bytes(repo, second, first)))[b"copy of c.c"]
    assert added.old_path is None


def test_mode_binary_and_empty_files(repo: TestRepo) -> None:
    repo.write("script", "run\n")
    repo.write("blob.bin", b"\0\1\2")
    repo.write("gone.bin", b"\0\0")
    first = repo.commit()
    os.chmod(repo.path / "script", 0o755)
    repo.write("blob.bin", b"\0\1\3")
    (repo.path / "gone.bin").unlink()
    repo.write("empty file", "")
    repo.write("new.bin", b"\0new")
    second = repo.commit()
    files = by_path(parse_every_way(patch_bytes(repo, second, first)))
    script = files[b"script"]
    assert script.hunks == () and not script.binary
    assert script.old_path == script.new_path == RepoPath.from_str("script")
    assert b"new mode 100755\n" in script.raw
    blob = files[b"blob.bin"]
    assert blob.binary and blob.hunks == () and blob.old_path == blob.new_path
    assert files[b"gone.bin"].binary and files[b"gone.bin"].new_path is None
    new = files[b"new.bin"]
    assert new.binary and new.old_path is None
    empty = files[b"empty file"]
    assert empty.old_path is None and empty.new_path == RepoPath.from_str("empty file")
    assert empty.hunks == () and not empty.binary


def test_submodule_pointer_change(repo: TestRepo) -> None:
    repo.write("file", "x\n")
    base = repo.commit()
    repo.git("update-index", "--add", "--cacheinfo", f"160000,{base},sub")
    first = repo.commit(all_files=False)
    repo.git("update-index", "--cacheinfo", f"160000,{first},sub")
    second = repo.commit(all_files=False)
    (added,) = parse_every_way(patch_bytes(repo, first, base))
    assert added.old_path is None and added.new_path == RepoPath.from_str("sub")
    assert added.hunks[0].lines[0].content == f"Subproject commit {base}".encode()
    (moved,) = parse_every_way(patch_bytes(repo, second, first))
    assert moved.old_path == moved.new_path == RepoPath.from_str("sub")
    assert [(line.kind, line.content) for line in moved.hunks[0].lines] == [
        (PatchLineKind.DELETED, f"Subproject commit {base}".encode()),
        (PatchLineKind.ADDED, f"Subproject commit {first}".encode()),
    ]
    (change,) = parse_raw_changes(change_bytes(repo, second, first), SHA1, operation="test")
    assert change.kind is ChangeKind.SUBMODULE_POINTER
    assert (change.old_object, change.new_object) == (base, first)


NAMES = [
    b"with space",
    b"tab\there",
    b'quote"d',
    b"new\nline",
    b"latin\xe9",
    b"b/inner",
    b"trailing ",
    b"back\\slash",
]


def test_special_names_and_root_commit(repo: TestRepo) -> None:
    for name in NAMES:
        path = Path(os.fsdecode(repo.path / os.fsdecode(name)))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"content " + name.replace(b"\n", b"_") + b"\n")
    root = repo.commit()
    data = patch_bytes(repo, root)
    assert b'"b/tab\\there"' in data
    files = by_path(parse_every_way(data))
    assert set(files) == set(NAMES)
    for name in NAMES:
        patch = files[name]
        assert patch.old_path is None and patch.new_path == RepoPath.from_bytes(name)
        assert patch.hunks[0].lines[0].content == b"content " + name.replace(b"\n", b"_")
    assert files[b"latin\xe9"].new_path is not None and files[b"latin\xe9"].new_path.altered
    for name in NAMES:
        os.chmod(repo.path / os.fsdecode(name), 0o755)
    modes = repo.commit()
    changed = by_path(parse_every_way(patch_bytes(repo, modes, root)))
    for name in NAMES:
        assert changed[name].old_path == changed[name].new_path == RepoPath.from_bytes(name)
        assert changed[name].hunks == ()
    for name in NAMES:
        os.rename(repo.path / os.fsdecode(name), repo.path / os.fsdecode(name + b" moved"))
    moved = repo.commit()
    renamed = by_path(parse_every_way(patch_bytes(repo, moved, modes)))
    for name in NAMES:
        assert renamed[name + b" moved"].old_path == RepoPath.from_bytes(name)
    for name in NAMES:
        (repo.path / os.fsdecode(name + b" moved")).unlink()
        (repo.path / os.fsdecode(name + b" moved")).write_bytes(b"\0" + name)
    binary = repo.commit()
    binaries = by_path(parse_every_way(patch_bytes(repo, binary, moved)))
    for name in NAMES:
        patch = binaries[name + b" moved"]
        assert patch.binary and patch.old_path == patch.new_path


def big_commit(repo: TestRepo) -> tuple[str, str]:
    lines = [f"line {i:04d}\n" for i in range(200)]
    repo.write("a_big.txt", "".join(lines))
    repo.write("b_next.txt", "".join(lines[:20]))
    first = repo.commit()
    for index in (10, 60, 110, 160):
        lines[index] = f"changed {index}\n"
    repo.write("a_big.txt", "".join(lines))
    repo.write("b_next.txt", "".join(lines[:5]) + "x\n" + "".join(lines[6:20]))
    return first, repo.commit()


def test_file_cap_truncates_raw_and_hunks(repo: TestRepo) -> None:
    first, second = big_commit(repo)
    data = patch_bytes(repo, second, first)
    full_big, full_next = parse_every_way(data)
    assert len(full_big.hunks) == 4
    hunk_at = full_big.raw.index(b"@@ -108,")
    cap = hunk_at + 60
    small = Limits(patch_file_bytes=cap)
    big, following = parse_every_way(data, small)
    assert big.raw == full_big.raw[:cap]
    assert big.truncation == LimitRecord(LimitKind.PATCH_FILE_SIZE, cap, "file patch")
    assert big.hunks[0] == full_big.hunks[0]
    assert len(big.hunks) == 3
    assert big.hunks[1] == full_big.hunks[1]
    kept = big.hunks[2].lines
    assert 0 < len(kept) < len(full_big.hunks[2].lines)
    assert kept == full_big.hunks[2].lines[: len(kept)]
    consumed = full_big.raw.index(b"\n", hunk_at) + 1
    for line in kept:
        consumed += len(line.content) + 2
    assert consumed <= cap < consumed + len(full_big.hunks[2].lines[len(kept)].content) + 2
    assert big.old_path == full_big.old_path and big.new_path == full_big.new_path
    assert following == full_next
    tiny = parse_every_way(data, Limits(patch_file_bytes=5))
    assert [f.raw for f in tiny] == [full_big.raw[:5], full_next.raw[:5]]
    assert all(
        f.hunks == () and f.new_path == g.new_path
        for f, g in zip(tiny, parse(data)[0], strict=True)
    )


def test_request_byte_limit(repo: TestRepo) -> None:
    first, second = big_commit(repo)
    data = patch_bytes(repo, second, first)
    full_big, full_next = parse(data)[0]
    cap = len(full_big.raw) + 300
    limits = Limits(patch_request_bytes=cap)
    record = LimitRecord(LimitKind.PATCH_REQUEST_SIZE, cap, "patch")
    for chunk in (None, 1, 7):
        parser = PatchParser(SHA1, limits)
        out: list[ParsedFilePatch] = []
        if chunk is None:
            out += parser.feed(data)
        else:
            for start in range(0, len(data), chunk):
                out += parser.feed(data[start : start + chunk])
        assert parser.feed(b"more") == []
        assert parser.finish() == []
        assert parser.request_truncation == record
        big, cut = out
        assert big == full_big
        assert cut.raw == full_next.raw[:300]
        assert cut.truncation == record
        assert cut.new_path == full_next.new_path
        assert 0 < len(cut.hunks[0].lines) < len(full_next.hunks[0].lines)
    inside = parse(data, Limits(patch_request_bytes=100))
    assert inside[1] == LimitRecord(LimitKind.PATCH_REQUEST_SIZE, 100, "patch")
    (only,) = inside[0]
    assert only.raw == data[:100] and only.hunks == () and only.truncation == inside[1]


def test_request_line_limit(repo: TestRepo) -> None:
    first, second = big_commit(repo)
    data = patch_bytes(repo, second, first)
    full_big, full_next = parse(data)[0]
    big_lines = full_big.raw.count(b"\n")
    limits = Limits(patch_request_lines=big_lines + 8)
    record = LimitRecord(LimitKind.PATCH_REQUEST_LINES, big_lines + 8, "patch")
    for chunk in (None, 1, 7):
        out, truncation = parse(data, limits, chunk)
        assert truncation == record
        big, cut = out
        assert big == full_big
        assert cut.raw == b"".join(full_next.raw.splitlines(keepends=True)[:8])
        assert cut.truncation == record
        assert len(cut.hunks[0].lines) == 3
    exact = data.count(b"\n")
    assert parse(data, Limits(patch_request_lines=exact)) == (parse(data)[0], None)
    assert parse(data, Limits(patch_request_bytes=len(data))) == (parse(data)[0], None)


def test_truncated_and_garbage_input_fail(repo: TestRepo) -> None:
    first, second = big_commit(repo)
    data = patch_bytes(repo, second, first)
    header_end = data.index(b"\n@@") + 1
    minus = data.index(b"\n--- ") + 1
    for cut in (header_end, minus, data.index(b"\n") + 1, header_end + 5, len(data) - 3):
        for chunk in (None, 1, 7):
            with pytest.raises(ParseError) as caught:
                parse(data[:cut], None, chunk)
            assert "line 0" not in str(caught.value)
    second_file = data.index(b"diff --git", 10)
    with pytest.raises(ParseError):
        parse(data[: second_file - 20] + data[second_file:])
    for garbage in (
        b"hello world\n",
        b"diff --git a/x b/x\nbogus header\n",
        b"diff --git a/x b/x\nindex 0..1\n",
        b"diff --git a/x b/x\nold mode 100644\nnew mode 100755\nstray\n",
        b"x",
    ):
        with pytest.raises(ParseError):
            parse(garbage)


def test_parse_raw_changes(repo: TestRepo, make_repo: Callable[..., TestRepo]) -> None:
    repo.write("keep name.txt", "".join(f"row {i}\n" for i in range(30)))
    repo.write("old\tname", "a\n")
    root = repo.commit()
    (repo.path / "keep name.txt").rename(repo.path / "kept name.txt")
    repo.write("kept name.txt", "".join(f"row {i}\n" for i in range(29)))
    os.chmod(repo.path / "old\tname", 0o755)
    second = repo.commit()
    changes = parse_raw_changes(change_bytes(repo, second, root), SHA1, operation="test")
    by_kind = {change.kind: change for change in changes}
    renamed = by_kind[ChangeKind.RENAMED]
    assert renamed.old_path == RepoPath.from_str("keep name.txt")
    assert renamed.new_path == RepoPath.from_str("kept name.txt")
    assert renamed.score is not None and 50 <= renamed.score < 100
    assert renamed.added_lines is None and renamed.deleted_lines is None
    assert renamed.line_counts_missing is LineCountGap.NOT_REQUESTED
    moded = by_kind[ChangeKind.MODIFIED]
    assert (moded.old_mode, moded.new_mode) == ("100644", "100755")
    assert moded.old_path == moded.new_path == RepoPath.from_bytes(b"old\tname")
    assert moded.score is None
    added = parse_raw_changes(change_bytes(repo, root), SHA1, operation="test")
    assert {c.kind for c in added} == {ChangeKind.ADDED}
    assert all(
        c.old_path is None and c.old_object is None and c.old_mode == "000000" for c in added
    )
    assert parse_raw_changes(b"", SHA1, operation="test") == ()
    other = make_repo("other", object_format="sha256")
    other.write("f", "1\n")
    base = other.commit()
    (other.path / "f").unlink()
    gone = other.commit()
    (deleted,) = parse_raw_changes(
        change_bytes(other, gone, base), ObjectFormat.SHA256, operation="t"
    )
    assert deleted.kind is ChangeKind.DELETED and deleted.new_path is None
    assert deleted.old_object is not None and len(deleted.old_object) == 64
    assert deleted.new_object is None
    (gone_patch,) = parse_every_way(patch_bytes(other, gone, base), fmt=ObjectFormat.SHA256)
    assert gone_patch.new_path is None and kinds(gone_patch) == [PatchLineKind.DELETED]
    zero = "0" * 40
    one = "1" * 40
    odd = f":100644 100644 {one} {one} Q\0x\0".encode()
    (unknown,) = parse_raw_changes(odd, SHA1, operation="t")
    assert unknown.kind is ChangeKind.UNKNOWN and unknown.old_path == unknown.new_path
    for bad in (
        b":000000 100644 0 1 A\0x\0",
        f":000000 100644 {zero} {one} R90\0x\0".encode(),
        f":000000 100644 {zero} {one} A\0x".encode(),
        f"000000 100644 {zero} {one} A\0x\0".encode(),
    ):
        with pytest.raises(ParseError):
            parse_raw_changes(bad, SHA1, operation="t")
