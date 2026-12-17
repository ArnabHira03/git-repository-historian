from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest

from git_repository_historian.models import (
    Completeness,
    FullReadReason,
    GapCause,
    RefChange,
    RefChangeKind,
    RefChanges,
    RefKind,
    WarningCode,
)
from git_repository_historian.reader.errors import RequestError
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import TestRepo


def kinds(result: RefChanges) -> dict[str, RefChangeKind]:
    return {c.name: c.change for c in result.changes}


def build(repo: TestRepo) -> list[str]:
    return [repo.commit_file("a.txt", f"{n}\n", f"message {n}") for n in range(3)]


def clone(repo: TestRepo, destination: Path, *args: str) -> TestRepo:
    repo.git_bytes("clone", "-q", *args, f"file://{repo.path}", str(destination))
    return TestRepo(destination, repo.env)


def test_no_change(repo: TestRepo) -> None:
    build(repo)
    reader = LocalGitReader(repo.path)
    since = reader.snapshot()
    result = reader.ref_changes(since, reader.snapshot())
    assert result.changes == ()
    assert result.head_change is None
    assert result.newly_reachable == ()
    assert result.newly_unreachable == ()
    assert result.full_read_required is None
    assert not result.mailmap_changed
    assert result.certainty.completeness is Completeness.COMPLETE


def test_new_commits_move_branch(repo: TestRepo) -> None:
    commits = build(repo)
    reader = LocalGitReader(repo.path)
    since = reader.snapshot()
    first = repo.commit_file("b.txt", "b\n")
    second = repo.commit_file("b.txt", "c\n")
    result = reader.ref_changes(since, reader.snapshot())
    assert result.changes == (
        RefChange("refs/heads/main", RefKind.BRANCH, RefChangeKind.MOVED, commits[-1], second),
    )
    assert result.newly_reachable == (second, first)
    assert result.newly_unreachable == ()
    assert result.head_change is not None
    assert result.head_change.new.sha == second
    assert result.certainty.completeness is Completeness.COMPLETE


def test_branch_added_and_deleted(repo: TestRepo) -> None:
    commits = build(repo)
    repo.git("checkout", "-q", "-b", "doomed")
    unique = repo.commit_file("d.txt", "d\n")
    repo.git("checkout", "-q", "main")
    repo.git("branch", "keeper", "doomed~1")
    reader = LocalGitReader(repo.path)
    since = reader.snapshot()
    repo.git("branch", "-D", "doomed")
    repo.git("branch", "fresh", commits[0])
    result = reader.ref_changes(since, reader.snapshot())
    assert result.changes == (
        RefChange("refs/heads/doomed", RefKind.BRANCH, RefChangeKind.DELETED, unique, None),
        RefChange("refs/heads/fresh", RefKind.BRANCH, RefChangeKind.ADDED, None, commits[0]),
    )
    assert result.newly_unreachable == (unique,)
    assert result.newly_reachable == ()
    assert result.full_read_required is None


def test_reset_rewrites_branch(repo: TestRepo) -> None:
    commits = build(repo)
    reader = LocalGitReader(repo.path)
    since = reader.snapshot()
    repo.git("reset", "-q", "--hard", "HEAD~1")
    result = reader.ref_changes(since, reader.snapshot())
    assert kinds(result) == {"refs/heads/main": RefChangeKind.REWRITTEN}
    assert result.newly_unreachable == (commits[2],)
    assert result.newly_reachable == ()


def test_rebase_rewrites_branch(repo: TestRepo) -> None:
    build(repo)
    repo.git("checkout", "-q", "-b", "topic", "HEAD~1")
    old = repo.commit_file("t.txt", "t\n")
    reader = LocalGitReader(repo.path)
    since = reader.snapshot()
    repo.git("rebase", "-q", "main")
    new = repo.rev()
    result = reader.ref_changes(since, reader.snapshot())
    assert kinds(result) == {"refs/heads/topic": RefChangeKind.REWRITTEN}
    assert result.newly_unreachable == (old,)
    assert result.newly_reachable == (new,)


def test_commit_still_on_other_branch_is_not_unreachable(repo: TestRepo) -> None:
    commits = build(repo)
    repo.git("branch", "other")
    reader = LocalGitReader(repo.path)
    since = reader.snapshot()
    repo.git("reset", "-q", "--hard", "HEAD~1")
    result = reader.ref_changes(since, reader.snapshot())
    assert kinds(result) == {"refs/heads/main": RefChangeKind.REWRITTEN}
    assert commits[2] not in result.newly_unreachable
    assert result.newly_unreachable == ()


def test_tags_added_and_moved(repo: TestRepo) -> None:
    commits = build(repo)
    repo.git("tag", "-a", "-m", "first", "release", commits[0])
    reader = LocalGitReader(repo.path)
    since = reader.snapshot()
    old_tag = repo.rev("refs/tags/release")
    repo.git("tag", "-f", "-a", "-m", "again", "release", commits[2])
    repo.git("tag", "light", commits[1])
    new_tag = repo.rev("refs/tags/release")
    result = reader.ref_changes(since, reader.snapshot())
    assert result.changes == (
        RefChange("refs/tags/light", RefKind.TAG, RefChangeKind.ADDED, None, commits[1]),
        RefChange("refs/tags/release", RefKind.TAG, RefChangeKind.MOVED, old_tag, new_tag),
    )
    assert result.newly_reachable == ()
    assert result.newly_unreachable == ()


def test_detached_head_change(repo: TestRepo) -> None:
    commits = build(repo)
    reader = LocalGitReader(repo.path)
    since = reader.snapshot()
    repo.git("checkout", "-q", "--detach", commits[1])
    result = reader.ref_changes(since, reader.snapshot())
    assert result.changes == ()
    assert result.head_change is not None
    assert result.head_change.old == since.head
    assert result.head_change.new.detached
    assert result.head_change.new.sha == commits[1]
    assert result.newly_reachable == ()
    assert result.newly_unreachable == ()


def test_old_position_missing(repo: TestRepo) -> None:
    build(repo)
    repo.git("checkout", "-q", "-b", "gone")
    lost = repo.commit_file("g.txt", "g\n")
    repo.git("checkout", "-q", "main")
    reader = LocalGitReader(repo.path)
    since = reader.snapshot()
    repo.git("branch", "-D", "gone")
    repo.git("reflog", "expire", "--expire=now", "--all")
    repo.git("gc", "-q", "--prune=now")
    result = reader.ref_changes(since, reader.snapshot())
    assert result.full_read_required is FullReadReason.OLD_POSITION_MISSING
    assert result.certainty.completeness is Completeness.UNKNOWN
    assert any(lost in g.object_ids for g in result.certainty.reasons)
    assert kinds(result) == {"refs/heads/gone": RefChangeKind.DELETED}
    assert result.newly_reachable == ()
    assert result.newly_unreachable == ()


def test_old_position_missing_rewritten(repo: TestRepo) -> None:
    build(repo)
    repo.git("checkout", "-q", "-b", "topic")
    repo.commit_file("g.txt", "g\n")
    repo.git("checkout", "-q", "main")
    reader = LocalGitReader(repo.path)
    since = reader.snapshot()
    repo.git("branch", "-f", "topic", "main~1")
    repo.git("reflog", "expire", "--expire=now", "--all")
    repo.git("gc", "-q", "--prune=now")
    result = reader.ref_changes(since, reader.snapshot())
    assert result.full_read_required is FullReadReason.OLD_POSITION_MISSING
    assert kinds(result) == {"refs/heads/topic": RefChangeKind.REWRITTEN}


def test_mailmap_change(repo: TestRepo) -> None:
    build(repo)
    reader = LocalGitReader(repo.path)
    since = reader.snapshot()
    repo.commit_file(".mailmap", "Proper Name <author@example.com>\n")
    result = reader.ref_changes(since, reader.snapshot())
    assert result.mailmap_changed
    assert WarningCode.MAILMAP_CHANGED in {w.code for w in result.warnings}
    assert result.full_read_required is None


def test_shallow_boundary_changed(repo: TestRepo, tmp_path: Path) -> None:
    build(repo)
    copy = clone(repo, tmp_path / "shallow", "--depth", "1")
    reader = LocalGitReader(copy.path)
    since = reader.snapshot()
    copy.git("fetch", "-q", "--deepen=1")
    result = reader.ref_changes(since, reader.snapshot())
    assert result.full_read_required is FullReadReason.SHALLOW_BOUNDARY_CHANGED
    assert result.certainty.completeness is Completeness.UNKNOWN
    assert result.changes == ()
    assert result.newly_reachable == ()
    assert result.newly_unreachable == ()


def test_shallow_with_new_commit(repo: TestRepo, tmp_path: Path) -> None:
    build(repo)
    copy = clone(repo, tmp_path / "shallow", "--depth", "1")
    reader = LocalGitReader(copy.path)
    since = reader.snapshot()
    new = copy.commit_file("n.txt", "n\n")
    result = reader.ref_changes(since, reader.snapshot())
    assert result.full_read_required is FullReadReason.HISTORY_INCOMPLETE
    assert result.certainty.completeness is Completeness.PARTIAL
    assert any(g.cause is GapCause.SHALLOW_BOUNDARY for g in result.certainty.reasons)
    assert result.newly_reachable == (new,)
    assert result.newly_unreachable == ()
    assert kinds(result) == {"refs/heads/main": RefChangeKind.MOVED}


def test_object_format_changed(make_repo: Callable[..., TestRepo]) -> None:
    old_repo = make_repo("old")
    build(old_repo)
    new_repo = make_repo("new", object_format="sha256")
    build(new_repo)
    since = LocalGitReader(old_repo.path).snapshot()
    reader = LocalGitReader(new_repo.path)
    result = reader.ref_changes(since, reader.snapshot())
    assert result.full_read_required is FullReadReason.OBJECT_FORMAT_CHANGED
    assert result.certainty.completeness is Completeness.UNKNOWN
    assert result.changes == ()
    assert result.newly_reachable == ()
    assert result.newly_unreachable == ()


def test_since_must_be_snapshot(repo: TestRepo) -> None:
    build(repo)
    reader = LocalGitReader(repo.path)
    with pytest.raises(RequestError):
        reader.ref_changes(cast(Any, "HEAD"), reader.snapshot())


def test_empty_repository_first_commit(repo: TestRepo) -> None:
    reader = LocalGitReader(repo.path)
    since = reader.snapshot()
    first = repo.commit_file("a.txt", "a\n")
    result = reader.ref_changes(since, reader.snapshot())
    assert result.newly_reachable == (first,)
    assert result.newly_unreachable == ()
    assert kinds(result) == {"refs/heads/main": RefChangeKind.ADDED}
    assert result.full_read_required is None
    assert result.certainty.completeness is Completeness.COMPLETE
