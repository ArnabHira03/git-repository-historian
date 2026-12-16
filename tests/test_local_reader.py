from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from git_repository_historian.models import (
    Completeness,
    GapCause,
    ObjectFormat,
    ObjectType,
    ReaderWarning,
    RefKind,
    WarningCode,
)
from git_repository_historian.reader._snapshot import RawRefs, read_stable, take_snapshot
from git_repository_historian.reader.errors import (
    AccessRefusedError,
    NotARepositoryError,
    RepositoryChangedError,
    RepositoryError,
    RequestError,
)
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import TestRepo


def codes(warnings: tuple[ReaderWarning, ...]) -> set[WarningCode]:
    return {w.code for w in warnings}


def history(repo: TestRepo) -> list[str]:
    return [repo.commit_file("a.txt", f"{n}\n", f"message {n}") for n in range(3)]


def test_empty_repository(repo: TestRepo) -> None:
    reader = LocalGitReader(repo.path)
    result = reader.inspect()
    assert result.state.empty
    assert not result.state.bare
    assert not result.state.shallow
    assert not result.state.partial
    assert result.state.single_branch is None
    assert result.object_format is ObjectFormat.SHA1
    assert result.git_version >= (2, 45, 0)
    assert result.certainty.completeness is Completeness.COMPLETE
    snapshot = reader.snapshot()
    assert snapshot.head.sha is None
    assert snapshot.head.symbolic_target == "refs/heads/main"
    assert not snapshot.head.detached
    assert snapshot.refs == ()
    refs = reader.refs(snapshot)
    assert refs.refs == ()
    assert reader.count_commits(snapshot).count == 0


def test_normal_history(repo: TestRepo) -> None:
    commits = history(repo)
    repo.git("branch", "side", commits[0])
    reader = LocalGitReader(repo.path)
    result = reader.inspect()
    assert not result.state.empty
    assert result.gaps == ()
    snapshot = reader.snapshot()
    assert snapshot.head.sha == commits[-1]
    assert snapshot.head.symbolic_target == "refs/heads/main"
    names = {p.name: p for p in snapshot.refs}
    assert names["HEAD"].kind is RefKind.HEAD
    assert names["refs/heads/main"].target == commits[-1]
    assert names["refs/heads/side"].target == commits[0]
    assert names["refs/heads/side"].kind is RefKind.BRANCH
    assert snapshot.certainty.completeness is Completeness.COMPLETE
    assert snapshot == reader.snapshot()
    assert hash(snapshot) == hash(reader.snapshot())
    count = reader.count_commits(snapshot)
    assert count.count == 3
    assert count.certainty.completeness is Completeness.COMPLETE


def test_sha256_repository(make_repo: Callable[..., TestRepo]) -> None:
    repo = make_repo("sha256", object_format="sha256")
    commit = repo.commit_file("a.txt", "a\n")
    reader = LocalGitReader(repo.path)
    assert reader.inspect().object_format is ObjectFormat.SHA256
    snapshot = reader.snapshot()
    assert snapshot.head.sha == commit
    assert reader.baseline(snapshot).commit == commit


def test_detached_head_is_always_included(repo: TestRepo) -> None:
    commits = history(repo)
    repo.git("checkout", "-q", "--detach", commits[0])
    repo.git("branch", "-D", "main")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    assert snapshot.head.detached
    assert snapshot.head.sha == commits[0]
    assert snapshot.head.symbolic_target is None
    assert [p.name for p in snapshot.refs] == ["HEAD"]
    refs = reader.refs(snapshot)
    assert refs.head.detached
    assert refs.refs[0].peeled_commit == commits[0]
    assert reader.count_commits(snapshot).count == 1


def test_bare_repository(repo: TestRepo, tmp_path: Path) -> None:
    history(repo)
    repo.git_bytes("clone", "-q", "--bare", str(repo.path), str(tmp_path / "bare.git"))
    reader = LocalGitReader(tmp_path / "bare.git")
    result = reader.inspect()
    assert result.state.bare
    assert result.state.single_branch is None
    assert WarningCode.SINGLE_BRANCH_UNKNOWN in codes(result.warnings)
    snapshot = reader.snapshot()
    assert snapshot.head.sha == repo.rev()
    assert reader.count_commits(snapshot).count == 3


def test_subfolder_is_refused(repo: TestRepo) -> None:
    repo.commit_file("dir/a.txt", "a\n")
    with pytest.raises(NotARepositoryError):
        LocalGitReader(repo.path / "dir")


def test_not_a_repository(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    with pytest.raises(NotARepositoryError):
        LocalGitReader(folder)


def test_access_refusal_surfaces(make_repo: Callable[..., TestRepo]) -> None:
    other = make_repo("other")
    other.commit_file("a.txt", "a\n")
    repo = make_repo("repo")
    repo.commit_file("b.txt", "b\n")
    alternates = repo.path / ".git" / "objects" / "info" / "alternates"
    alternates.parent.mkdir(parents=True, exist_ok=True)
    alternates.write_text(str(other.path / ".git" / "objects") + "\n")
    with pytest.raises(AccessRefusedError) as info:
        LocalGitReader(repo.path)
    assert info.value.references
    reader = LocalGitReader(repo.path, allow_paths=[other.path / ".git" / "objects"])
    assert not reader.inspect().state.empty


def test_access_check_repeats_before_each_operation(
    make_repo: Callable[..., TestRepo],
) -> None:
    other = make_repo("other")
    repo = make_repo("repo")
    repo.commit_file("b.txt", "b\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    alternates = repo.path / ".git" / "objects" / "info" / "alternates"
    alternates.parent.mkdir(parents=True, exist_ok=True)
    alternates.write_text(str(other.path / ".git" / "objects") + "\n")
    with pytest.raises(AccessRefusedError):
        reader.refs(snapshot)
    with pytest.raises(AccessRefusedError):
        reader.inspect()


def test_refs_all_unreadable_is_repository_failure(repo: TestRepo) -> None:
    (repo.path / ".git" / "refs" / "heads" / "main").write_text("1" * 40 + "\n")
    with pytest.raises(RepositoryError):
        LocalGitReader(repo.path).inspect()


def test_unreadable_ref_target_is_a_gap(repo: TestRepo) -> None:
    history(repo)
    (repo.path / ".git" / "refs" / "heads" / "broken").write_text("1" * 40 + "\n")
    reader = LocalGitReader(repo.path)
    result = reader.inspect()
    assert any(g.cause is GapCause.MISSING_OBJECT for g in result.gaps)
    assert WarningCode.UNREADABLE_REF_TARGET in codes(result.warnings)
    snapshot = reader.snapshot()
    assert snapshot.certainty.completeness is Completeness.PARTIAL
    refs = {r.name: r for r in reader.refs(snapshot).refs}
    assert refs["refs/heads/broken"].target_type is None
    assert refs["refs/heads/broken"].peeled_commit is None
    count = reader.count_commits(snapshot)
    assert count.count == 3
    assert count.certainty.completeness is Completeness.PARTIAL


def test_replace_refs_and_grafts_warn(repo: TestRepo) -> None:
    commits = history(repo)
    repo.git("replace", "--graft", commits[2], commits[0])
    reader = LocalGitReader(repo.path)
    found = codes(reader.inspect().warnings)
    assert WarningCode.REPLACE_REFS_PRESENT in found
    assert WarningCode.GRAFTS_PRESENT not in found
    snapshot = reader.snapshot()
    assert all(not p.name.startswith("refs/replace/") for p in snapshot.refs)
    assert reader.count_commits(snapshot).count == 3
    (repo.path / ".git" / "info").mkdir(exist_ok=True)
    (repo.path / ".git" / "info" / "grafts").write_text(f"{commits[2]}\n")
    found = codes(reader.inspect().warnings)
    assert WarningCode.GRAFTS_PRESENT in found
    assert reader.count_commits(reader.snapshot()).count == 3


def test_read_stable_needs_two_identical_reads() -> None:
    values = iter([1, 2, 3, 3, 4])
    assert read_stable(lambda: next(values), 5) == 3
    counter = iter(range(100))
    with pytest.raises(RepositoryChangedError):
        read_stable(lambda: next(counter), 5)
    calls: list[int] = []

    def reader() -> int:
        calls.append(1)
        return len(calls)

    with pytest.raises(RepositoryChangedError):
        read_stable(reader, 3)
    assert len(calls) == 3
    with pytest.raises(RequestError):
        read_stable(lambda: 1, 1)


def test_snapshot_retries_while_refs_move(repo: TestRepo) -> None:
    commits = history(repo)
    reader = LocalGitReader(repo.path, limits=Limits(snapshot_attempts=4))
    context = reader._context
    moving = iter(commits + commits[-1:] * 5)

    def fake() -> RawRefs:
        oid = next(moving)
        line = b"refs/heads/main\0" + oid.encode() + b"\0\n"
        return RawRefs(b"HEAD\0" + oid.encode() + b"\0refs/heads/main\n" + line, None, ())

    read = take_snapshot(context, reader=fake)
    assert read.snapshot.head.sha == commits[-1]
    always = iter(commits * 10)

    def unstable() -> RawRefs:
        oid = next(always)
        return RawRefs(b"refs/heads/main\0" + oid.encode() + b"\0\n", b"refs/heads/main", ())

    with pytest.raises(RepositoryChangedError):
        take_snapshot(context, reader=unstable)


def test_snapshot_rejects_changed_shallow_boundary(repo: TestRepo) -> None:
    commits = history(repo)
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    (repo.path / ".git" / "shallow").write_text(commits[0] + "\n")
    with pytest.raises(RepositoryChangedError):
        reader.refs(snapshot)
    os.remove(repo.path / ".git" / "shallow")
    assert reader.refs(snapshot).refs


def test_mailmap_blob_recorded(repo: TestRepo) -> None:
    repo.commit_file(".mailmap", "Real Name <real@example.com> <author@example.com>\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    blob = repo.rev("HEAD:.mailmap")
    assert snapshot.mailmap_blob == blob
    assert reader._runner_for(snapshot).mailmap_blob == blob


def test_oversized_mailmap_ignored(repo: TestRepo) -> None:
    repo.commit_file(".mailmap", "Real Name <real@example.com> <author@example.com>\n" * 40)
    reader = LocalGitReader(repo.path, limits=Limits(small_file_bytes=1024))
    snapshot = reader.snapshot()
    assert snapshot.mailmap_blob is None
    assert WarningCode.MAILMAP_IGNORED in codes(snapshot.warnings)


def test_mailmap_link_never_used(repo: TestRepo) -> None:
    repo.write("names", "Real Name <real@example.com> <author@example.com>\n")
    os.symlink("names", repo.path / ".mailmap")
    repo.commit()
    snapshot = LocalGitReader(repo.path).snapshot()
    assert snapshot.mailmap_blob is None
    assert WarningCode.MAILMAP_IGNORED in codes(snapshot.warnings)


def test_mailmap_folder_not_used(repo: TestRepo) -> None:
    repo.commit_file(".mailmap/inner", "x\n")
    snapshot = LocalGitReader(repo.path).snapshot()
    assert snapshot.mailmap_blob is None


def test_snapshot_object_format_mismatch(make_repo: Callable[..., TestRepo]) -> None:
    first = make_repo("first")
    first.commit_file("a.txt", "a\n")
    second = make_repo("second", object_format="sha256")
    second.commit_file("a.txt", "a\n")
    snapshot = LocalGitReader(first.path).snapshot()
    with pytest.raises(RequestError):
        LocalGitReader(second.path).refs(snapshot)


def test_object_types_reported(repo: TestRepo) -> None:
    history(repo)
    repo.git("tag", "tree-tag", "HEAD^{tree}")
    repo.git("tag", "blob-tag", "HEAD:a.txt")
    reader = LocalGitReader(repo.path)
    refs = {r.name: r for r in reader.refs(reader.snapshot()).refs}
    assert refs["refs/tags/tree-tag"].target_type is ObjectType.TREE
    assert refs["refs/tags/tree-tag"].peeled_commit is None
    assert refs["refs/tags/blob-tag"].target_type is ObjectType.BLOB
    assert refs["refs/tags/blob-tag"].peeled_commit is None
