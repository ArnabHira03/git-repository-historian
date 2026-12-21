from __future__ import annotations

import os
from collections.abc import Callable
from datetime import timedelta

import pytest

from git_repository_historian.models import (
    ChangeBase,
    ChangeKind,
    Commit,
    CommitDetail,
    CommitReference,
    CommitReferenceKind,
    Identity,
    LimitKind,
    LimitRecord,
    LineCountGap,
    ObjectFormat,
    RenameDetection,
    WarningCode,
)
from git_repository_historian.reader._git_commands import LogChanges, cmd_log_commits
from git_repository_historian.reader._git_input import revision_lines
from git_repository_historian.reader.errors import ParseError
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import LocalGitReader
from git_repository_historian.reader.log_parser import LogParser
from tests.conftest import TestRepo


def log_bytes(
    repo: TestRepo,
    tip: str = "HEAD",
    *,
    changes: LogChanges = LogChanges.RAW_NUMSTAT_RENAMES,
    mailmap: str | None = None,
) -> bytes:
    reader = LocalGitReader(repo.path)
    runner = reader._context.runner
    if mailmap is not None:
        runner = runner.with_mailmap(mailmap)
    stdin = [revision_lines([repo.rev(tip)], reader.object_format)]
    with runner.stream(cmd_log_commits(changes), operation="test", stdin=stdin) as stream:
        return b"".join(stream)


def parse(
    data: bytes,
    *,
    fmt: ObjectFormat = ObjectFormat.SHA1,
    detail: CommitDetail = CommitDetail.FULL,
    limits: Limits | None = None,
) -> list[Commit]:
    def run(size: int) -> list[Commit]:
        parser = LogParser(fmt, limits or Limits(), detail=detail)
        found: list[Commit] = []
        for start in range(0, len(data), size):
            found += parser.feed(data[start : start + size])
        return found + parser.finish()

    whole = run(max(len(data), 1))
    assert run(1) == whole
    assert run(7) == whole
    return whole


def by_message(commits: list[Commit]) -> dict[str, Commit]:
    return {commit.message.text.strip(): commit for commit in commits}


def test_root_ordinary_and_empty(repo: TestRepo) -> None:
    root = repo.commit_file("a.txt", "one\ntwo\n", "root")
    second = repo.commit_file("a.txt", "one\nthree\nfour\n", "second")
    empty = repo.commit("empty", allow_empty=True)
    commits = parse(log_bytes(repo))
    assert [c.sha for c in commits] == [empty, second, root]
    first = commits[2]
    assert first.changes_base is ChangeBase.ROOT
    assert first.parents == ()
    assert first.tree == repo.rev(f"{root}^{{tree}}")
    assert first.author.raw == Identity("Test Author", "author@example.com")
    assert first.author.mapped == first.author.raw
    assert first.committer.raw == Identity("Test Committer", "committer@example.com")
    assert first.message.text == "root\n"
    assert first.message.original_size == 5
    assert first.message.truncation is None
    (added,) = first.changes
    assert added.kind is ChangeKind.ADDED
    assert added.old_path is None
    assert added.new_path is not None and added.new_path.text == "a.txt"
    assert added.old_mode == "000000" and added.new_mode == "100644"
    assert added.old_object is None
    assert added.new_object == repo.rev(f"{root}:a.txt")
    assert (added.added_lines, added.deleted_lines, added.line_counts_missing) == (2, 0, None)
    assert first.changes_total == 1
    assert first.rename_detection is RenameDetection.FULL
    assert first.warnings == ()
    middle = commits[1]
    assert middle.parents == (root,)
    assert middle.changes_base is ChangeBase.PARENT
    (modified,) = middle.changes
    assert modified.kind is ChangeKind.MODIFIED
    assert modified.old_path == modified.new_path
    assert (modified.added_lines, modified.deleted_lines) == (2, 1)
    assert commits[0].changes == () and commits[0].changes_total == 0


def test_merges_use_first_parent(repo: TestRepo) -> None:
    repo.commit_file("base", "base\n")
    repo.git("checkout", "-q", "-b", "one")
    repo.commit_file("one", "1\n")
    repo.git("checkout", "-q", "-b", "two", "main")
    repo.commit_file("two", "2\n")
    repo.git("checkout", "-q", "-b", "three", "main")
    repo.commit_file("three", "3\n")
    repo.git("checkout", "-q", "main")
    main_tip = repo.commit_file("main", "m\n")
    merge = repo.merge("one", message="merge")
    octopus = repo.merge("two", "three", message="octopus")
    commits = by_message(parse(log_bytes(repo)))
    two_way = commits["merge"]
    assert two_way.sha == merge
    assert two_way.parents[0] == main_tip and len(two_way.parents) == 2
    assert two_way.changes_base is ChangeBase.FIRST_PARENT_OF_MERGE
    assert [c.path.text for c in two_way.changes] == ["one"]
    three_way = commits["octopus"]
    assert three_way.sha == octopus and len(three_way.parents) == 3
    assert three_way.changes_base is ChangeBase.FIRST_PARENT_OF_MERGE
    assert sorted(c.path.text for c in three_way.changes) == ["three", "two"]


def test_renames_binary_and_submodules(repo: TestRepo) -> None:
    text = "".join(f"line {n}\n" for n in range(20))
    repo.write("keep.txt", text + "keep\n")
    repo.write("edit.txt", text)
    repo.write("data.bin", b"\0\1\2\3")
    start = repo.commit("start")
    repo.git("mv", "keep.txt", "kept.txt")
    repo.git("mv", "edit.txt", "edited.txt")
    repo.write("edited.txt", text + "extra\n")
    repo.write("data.bin", b"\0\1\2\4")
    repo.commit("renames")
    pointer = repo.rev()
    repo.git("update-index", "--add", "--cacheinfo", f"160000,{pointer},sub")
    repo.commit("submodule", all_files=False)
    repo.git("update-index", "--cacheinfo", f"160000,{start},sub")
    repo.commit("pointer", all_files=False)
    commits = by_message(parse(log_bytes(repo)))
    changes = {c.path.text: c for c in commits["renames"].changes}
    pure = changes["kept.txt"]
    assert pure.kind is ChangeKind.RENAMED and pure.score == 100
    assert pure.old_path is not None and pure.old_path.text == "keep.txt"
    assert (pure.added_lines, pure.deleted_lines) == (0, 0)
    edited = changes["edited.txt"]
    assert edited.kind is ChangeKind.RENAMED
    assert edited.score is not None and edited.score < 100
    assert (edited.added_lines, edited.deleted_lines) == (1, 0)
    binary = changes["data.bin"]
    assert binary.kind is ChangeKind.MODIFIED
    assert binary.added_lines is None and binary.deleted_lines is None
    assert binary.line_counts_missing is LineCountGap.NO_LINE_COUNTS
    (added,) = commits["submodule"].changes
    assert added.kind is ChangeKind.ADDED and added.is_submodule
    assert added.new_object == pointer
    assert added.added_lines is None
    assert added.line_counts_missing is LineCountGap.NO_LINE_COUNTS
    (moved,) = commits["pointer"].changes
    assert moved.kind is ChangeKind.SUBMODULE_POINTER
    assert (moved.old_object, moved.new_object) == (pointer, start)
    assert moved.line_counts_missing is LineCountGap.NO_LINE_COUNTS


def test_unusual_paths_and_message(repo: TestRepo) -> None:
    names = ["with space", "new\nline", "tab\there", "rs\x1e:000000 x", "-1\tdash"]
    for name in names:
        repo.write(name, "x\n")
    bad = os.fsdecode(b"bad\xff")
    repo.write(bad, "y\n")
    repo.git("add", "-A")
    fake = "a" * 40
    message = b"subject \x1e" + fake.encode() + b"\n\n\xff body\n\x1e:000000\n"
    tree = repo.git("write-tree")
    stamp = b"1700000000 +0000"
    body = (
        f"tree {tree}\n".encode()
        + b"author Test Author <author@example.com> "
        + stamp
        + b"\n"
        + b"committer Test Committer <committer@example.com> "
        + stamp
        + b"\n\n"
        + message
    )
    sha = repo.git_bytes("hash-object", "-t", "commit", "-w", "--stdin", input=body)
    repo.git("update-ref", "HEAD", sha.decode().strip())
    (commit,) = parse(log_bytes(repo))
    paths = {c.path.raw: c.path for c in commit.changes}
    assert set(paths) == {n.encode() for n in names} | {b"bad\xff"}
    assert paths[b"bad\xff"].altered and paths[b"bad\xff"].text == "bad\ufffd"
    assert not paths[b"new\nline"].altered
    assert commit.message.altered
    assert commit.message.text.startswith("subject \x1e" + fake)
    assert commit.message.original_size == len(message)
    assert [w.code for w in commit.warnings] == [WarningCode.TEXT_DECODED_WITH_REPLACEMENT]
    assert all(w.object_id == commit.sha for w in commit.warnings)


def test_message_and_changed_files_limits(repo: TestRepo) -> None:
    for index in range(5):
        repo.write(f"f{index}", f"{index}\n")
    sha = repo.commit("x" * 40 + "\u00e9" * 10)
    limits = Limits(message_bytes=10, changed_files_per_commit=2)
    (commit,) = parse(log_bytes(repo), limits=limits)
    affected = f"commit {sha}"
    assert commit.message.text == "x" * 10
    assert commit.message.truncation == LimitRecord(LimitKind.MESSAGE_SIZE, 10, affected)
    assert commit.message.original_size == 40 + 20 + 1
    assert [c.path.text for c in commit.changes] == ["f0", "f1"]
    assert all(c.added_lines == 1 for c in commit.changes)
    assert commit.changes_total == 5
    assert commit.changes_truncation == LimitRecord(LimitKind.CHANGED_FILES, 2, affected)
    assert [w.code for w in commit.warnings] == [WarningCode.TRUNCATED]
    (cut,) = parse(log_bytes(repo), limits=Limits(message_bytes=41))
    assert cut.message.text == "x" * 40 and not cut.message.altered


def test_revert_and_cherry_pick_references(repo: TestRepo) -> None:
    repo.commit_file("a", "1\n")
    target = repo.commit_file("a", "2\n")
    repo.git("revert", "--no-edit", target)
    repo.git("checkout", "-q", "-b", "side", "HEAD~2")
    picked = repo.commit_file("b", "b\n", "to pick")
    repo.git("checkout", "-q", "main")
    repo.git("cherry-pick", "-x", picked)
    other = "b" * 40
    repo.commit(
        f"manual\n\nThis reverts commit {other}\nThis reverts commit {other}.\n"
        f"This reverts commit {'C' * 40}.\n(cherry picked from commit {target})\n",
        allow_empty=True,
    )
    commits = parse(log_bytes(repo))
    assert commits[0].references == (
        CommitReference(CommitReferenceKind.REVERTS, other),
        CommitReference(CommitReferenceKind.CHERRY_PICKED_FROM, target),
    )
    assert commits[1].references == (
        CommitReference(CommitReferenceKind.CHERRY_PICKED_FROM, picked),
    )
    assert commits[2].references == (CommitReference(CommitReferenceKind.REVERTS, target),)


def test_merge_revert_reference(repo: TestRepo) -> None:
    repo.commit_file("a", "1\n")
    repo.git("checkout", "-q", "-b", "side")
    repo.commit_file("b", "b\n")
    repo.git("checkout", "-q", "main")
    repo.commit_file("c", "c\n")
    repo.git("merge", "-q", "--no-ff", "--no-edit", "side")
    merge = repo.rev()
    repo.git("revert", "--no-edit", "-m", "1", merge)
    commits = parse(log_bytes(repo))
    assert commits[0].references == (CommitReference(CommitReferenceKind.REVERTS, merge),)


def test_time_zones_and_mailmap(repo: TestRepo) -> None:
    repo.write(".mailmap", "Mapped Name <mapped@example.com> <author@example.com>\n")
    repo.git("add", "-A")
    repo.env = dict(
        repo.env,
        GIT_AUTHOR_DATE="1700000000 +0530",
        GIT_COMMITTER_DATE="1700000100 -0800",
    )
    repo.git("commit", "-q", "-m", "zones")
    blob = repo.rev("HEAD:.mailmap")
    (commit,) = parse(log_bytes(repo, mailmap=blob))
    assert commit.author.when.timestamp() == 1700000000
    assert commit.author.when.utcoffset() == timedelta(hours=5, minutes=30)
    assert commit.committer.when.timestamp() == 1700000100
    assert commit.committer.when.utcoffset() == timedelta(hours=-8)
    assert commit.author.raw == Identity("Test Author", "author@example.com")
    assert commit.author.mapped == Identity("Mapped Name", "mapped@example.com")
    assert commit.committer.mapped == commit.committer.raw


@pytest.mark.parametrize("zone", ["+051800", "-051800", "+9999", "+99999999"])
def test_unusable_time_zone_is_read_as_utc(repo: TestRepo, zone: str) -> None:
    tree = repo.git("mktree", input="")
    person = f"A <a@example.com> 1313584730 {zone}"
    raw = f"tree {tree}\nauthor {person}\ncommitter {person}\n\nodd zone\n"
    sha = repo.git("hash-object", "-t", "commit", "-w", "--stdin", "--literally", input=raw)
    repo.git("update-ref", "refs/heads/main", sha)
    (commit,) = parse(log_bytes(repo))
    assert commit.sha == sha
    assert commit.author.when.timestamp() == 1313584730
    assert commit.author.when.utcoffset() == timedelta(0)


def test_files_detail(repo: TestRepo) -> None:
    text = "".join(f"line {n}\n" for n in range(20))
    repo.write("same.txt", text + "same\n")
    repo.write("edit.txt", text)
    repo.commit("start")
    repo.git("mv", "same.txt", "moved.txt")
    repo.git("mv", "edit.txt", "edited.txt")
    repo.write("edited.txt", text + "more\n")
    repo.commit("renames")
    data = log_bytes(repo, changes=LogChanges.RAW_EXACT_RENAMES)
    commits = parse(data, detail=CommitDetail.FILES)
    kinds = {(c.kind, c.path.text) for c in commits[0].changes}
    assert kinds == {
        (ChangeKind.RENAMED, "moved.txt"),
        (ChangeKind.DELETED, "edit.txt"),
        (ChangeKind.ADDED, "edited.txt"),
    }
    for commit in commits:
        assert commit.rename_detection is RenameDetection.EXACT_ONLY
        for change in commit.changes:
            assert change.added_lines is None
            assert change.line_counts_missing is LineCountGap.NOT_REQUESTED
    with pytest.raises(ParseError):
        parse(log_bytes(repo), detail=CommitDetail.FILES)


def test_sha256(make_repo: Callable[..., TestRepo]) -> None:
    repo = make_repo(object_format="sha256")
    first = repo.commit_file("a", "1\n")
    second = repo.commit_file("a", "2\n", f"This reverts commit {first}.")
    commits = parse(log_bytes(repo), fmt=ObjectFormat.SHA256)
    assert [c.sha for c in commits] == [second, first]
    assert len(commits[0].changes[0].new_object or "") == 64
    assert commits[0].references == (CommitReference(CommitReferenceKind.REVERTS, first),)


def synthetic(added: int, deleted: int) -> bytes:
    zero = "0" * 40
    blob = "1" * 40
    fields = ["a" * 40, "", "b" * 40, "n", "e", "n", "e", "0 +0000", "n", "e", "n", "e"]
    head = "\x1e" + "\0".join([*fields, "0 +0000", "", "msg\n"]) + "\0\0\n"
    raw = [f":000000 100644 {zero} {blob} A\0a{n}\0" for n in range(added)]
    raw += [f":100644 000000 {blob} {zero} D\0d{n}\0" for n in range(deleted)]
    raw.append(f":100644 100644 {blob} {blob} Z\0z\0")
    stats = [f"1\t0\ta{n}\0" for n in range(added)]
    stats += [f"0\t1\td{n}\0" for n in range(deleted)]
    stats.append("0\t0\tz\0")
    return (head + "".join(raw) + "".join(stats)).encode()


def test_rename_detection_reduced_and_unknown_status() -> None:
    def run(data: bytes) -> Commit:
        parser = LogParser(ObjectFormat.SHA1, Limits(), detail=CommitDetail.FULL)
        (commit,) = parser.feed(data) + parser.finish()
        return commit

    small = run(synthetic(2, 2))
    assert small.rename_detection is RenameDetection.FULL
    assert small.changes[-1].kind is ChangeKind.UNKNOWN
    assert small.changes[-1].added_lines == 0
    big = run(synthetic(1001, 1000))
    assert big.rename_detection is RenameDetection.EXACT_ONLY
    assert [w.code for w in big.warnings] == [WarningCode.RENAME_DETECTION_REDUCED]
    assert big.changes_total == 2002


def test_bad_streams(repo: TestRepo) -> None:
    repo.commit_file("a", "1\n", "secret message")
    repo.commit("empty", allow_empty=True)
    data = log_bytes(repo)
    assert parse(b"") == []
    for cut in (5, data.index(b"secret"), data.index(b"secret") + 15, len(data) - 1):
        parser = LogParser(ObjectFormat.SHA1, Limits(), detail=CommitDetail.FULL)
        parser.feed(data[:cut])
        with pytest.raises(ParseError) as error:
            parser.finish()
        assert "secret" not in str(error.value)
    for garbage in (b"hello", data + b"junk", data[:-1] + b"\0\nzz\0"):
        with pytest.raises(ParseError):
            parse(garbage)
