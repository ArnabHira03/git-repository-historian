from __future__ import annotations

from pathlib import Path

import pytest

from git_repository_historian.models import (
    Completeness,
    GapCause,
    ReaderWarning,
    WarningCode,
)
from git_repository_historian.reader.coverage import (
    partial_clone_configured,
    refspec_covers_branches,
    single_branch_state,
)
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import TestRepo


def codes(warnings: tuple[ReaderWarning, ...]) -> set[WarningCode]:
    return {w.code for w in warnings}


def source(repo: TestRepo) -> list[str]:
    commits = [repo.commit_file("a.txt", f"{n}\n", f"message {n}") for n in range(3)]
    repo.git("checkout", "-q", "-b", "side")
    repo.commit_file("side.txt", "side\n")
    repo.git("checkout", "-q", "main")
    repo.git("config", "uploadpack.allowFilter", "true")
    return commits


def clone(repo: TestRepo, destination: Path, *args: str) -> TestRepo:
    repo.git_bytes("clone", "-q", *args, f"file://{repo.path}", str(destination))
    return TestRepo(destination, repo.env)


def test_shallow_clone_boundary_and_missing_parents(repo: TestRepo, tmp_path: Path) -> None:
    commits = source(repo)
    copy = clone(repo, tmp_path / "shallow", "--depth", "1")
    reader = LocalGitReader(copy.path)
    result = reader.inspect()
    assert result.state.shallow
    assert result.state.single_branch is True
    assert WarningCode.SHALLOW_CLONE in codes(result.warnings)
    shallow = [g for g in result.gaps if g.cause is GapCause.SHALLOW_BOUNDARY]
    assert shallow and shallow[0].object_ids == (commits[1],)
    assert result.certainty.completeness is Completeness.PARTIAL
    snapshot = reader.snapshot()
    assert snapshot.shallow_boundary == (commits[2],)
    assert WarningCode.SHALLOW_CLONE in codes(snapshot.warnings)
    count = reader.count_commits(snapshot)
    assert count.count == 1
    assert count.certainty.completeness is Completeness.PARTIAL


def test_single_branch_clone(repo: TestRepo, tmp_path: Path) -> None:
    source(repo)
    copy = clone(repo, tmp_path / "single", "--single-branch", "--branch", "main")
    result = LocalGitReader(copy.path).inspect()
    assert result.state.single_branch is True
    assert not result.state.shallow
    assert WarningCode.SINGLE_BRANCH_CLONE in codes(result.warnings)
    assert any(g.cause is GapCause.BRANCHES_NOT_FETCHED for g in result.gaps)
    full = clone(repo, tmp_path / "full")
    full_result = LocalGitReader(full.path).inspect()
    assert full_result.state.single_branch is False
    assert full_result.gaps == ()


def test_partial_clone(repo: TestRepo, tmp_path: Path) -> None:
    source(repo)
    copy = clone(repo, tmp_path / "partial", "--filter=blob:none", "--no-checkout")
    reader = LocalGitReader(copy.path)
    result = reader.inspect()
    assert result.state.partial
    partial = [w for w in result.warnings if w.code is WarningCode.PARTIAL_CLONE]
    assert partial and "promisor settings" in partial[0].message
    snapshot = reader.snapshot()
    assert reader.count_commits(snapshot).count == int(repo.git("rev-list", "--count", "--all"))
    for key in ("remote.origin.promisor", "remote.origin.partialclonefilter"):
        copy.git("config", "--unset", key)
    if _has(copy, "extensions.partialclone"):
        copy.git("config", "--unset-all", "extensions.partialclone")
    result = LocalGitReader(copy.path).inspect()
    assert result.state.partial
    partial = [w for w in result.warnings if w.code is WarningCode.PARTIAL_CLONE]
    assert ".promisor pack files" in partial[0].message
    assert "promisor settings" not in partial[0].message


def _has(repo: TestRepo, key: str) -> bool:
    try:
        repo.git("config", "--get", key)
    except AssertionError:
        return False
    return True


def test_full_clone_is_not_partial(repo: TestRepo, tmp_path: Path) -> None:
    source(repo)
    copy = clone(repo, tmp_path / "full")
    result = LocalGitReader(copy.path).inspect()
    assert not result.state.partial
    assert WarningCode.PARTIAL_CLONE not in codes(result.warnings)


@pytest.mark.parametrize(
    ("refspec", "covers"),
    [
        ("+refs/heads/*:refs/remotes/origin/*", True),
        ("refs/heads/*:refs/remotes/origin/*", True),
        ("+refs/*:refs/*", True),
        ("+refs/heads/main:refs/remotes/origin/main", False),
        ("^refs/heads/*", False),
        ("", False),
    ],
)
def test_refspec_covers_branches(refspec: str, covers: bool) -> None:
    assert refspec_covers_branches(refspec) is covers


def test_single_branch_state() -> None:
    assert single_branch_state([]) is None
    assert single_branch_state([("remote.origin.url", b"x")]) is None
    full = ("remote.origin.fetch", b"+refs/heads/*:refs/remotes/origin/*")
    one = ("remote.up.fetch", b"+refs/heads/main:refs/remotes/up/main")
    assert single_branch_state([full]) is False
    assert single_branch_state([full, one]) is True


def test_partial_clone_configured() -> None:
    assert partial_clone_configured([("remote.origin.promisor", b"true")])
    assert partial_clone_configured([("remote.origin.promisor", b"")])
    assert not partial_clone_configured([("remote.origin.promisor", b"false")])
    assert partial_clone_configured([("remote.Origin.partialclonefilter", b"blob:none")])
    assert partial_clone_configured([("extensions.partialclone", b"origin")])
    assert not partial_clone_configured([("remote.origin.url", b"x")])
