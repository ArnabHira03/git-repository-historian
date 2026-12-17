from __future__ import annotations

import pytest

from git_repository_historian.models import BaselineReason, Completeness, RefKind
from git_repository_historian.reader.errors import AmbiguousRevisionError, RequestError
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import TestRepo


def test_steps_follow_snapshot_not_live_branch(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "a\n")
    second = repo.commit_file("a.txt", "b\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    repo.commit_file("a.txt", "c\n")
    for name in ("main~1", "HEAD~1", "@~1", "main^", "main~", "refs/heads/main^1"):
        result = reader.baseline(snapshot, name)
        assert result.commit == first, name
        assert result.reason is BaselineReason.CALLER
        assert result.branch is None
        assert result.kind is None
    for name in ("main^{commit}", "main^{}", "HEAD^{commit}"):
        assert reader.baseline(snapshot, name).commit == second, name
    assert reader.baseline(snapshot, "main").commit == second
    assert reader.baseline(snapshot, "HEAD").commit == second


def test_branch_created_after_snapshot_is_refused(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "a\n")
    repo.commit_file("a.txt", "b\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    repo.git("branch", "late")
    for name in ("late", "late~1", "refs/heads/late", "refs/heads/late~1"):
        with pytest.raises(RequestError, match="not in the snapshot"):
            reader.baseline(snapshot, name)


def test_ambiguous_base_with_steps(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "a\n")
    repo.git("tag", "x")
    second = repo.commit_file("a.txt", "b\n")
    repo.git("branch", "x")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    with pytest.raises(AmbiguousRevisionError):
        reader.baseline(snapshot, "x~1")
    assert reader.baseline(snapshot, "refs/heads/x~1").commit == first
    assert reader.baseline(snapshot, "refs/heads/x^0").commit == second


def test_object_ids_with_and_without_steps(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "a\n")
    second = repo.commit_file("a.txt", "b\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    repo.commit_file("a.txt", "c\n")
    full = reader.baseline(snapshot, f"{second}~1")
    assert full.commit == first
    assert full.branch is None
    assert reader.baseline(snapshot, second).commit == second
    short = reader.baseline(snapshot, second[:7])
    assert short.commit == second
    assert short.branch is None
    assert short.kind is None
    assert reader.baseline(snapshot, f"{second[:7]}~1").commit == first
    assert reader.baseline(snapshot, f"{second[:7]}^{{commit}}").commit == second


def test_missing_full_object_id_is_refused(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "a\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    for name in ("1" * 40, "1" * 40 + "~1", "1111111", "1111111~1"):
        with pytest.raises(RequestError):
            reader.baseline(snapshot, name)


def test_full_object_id_of_tree_is_refused(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "a\n")
    tree = repo.rev("HEAD^{tree}")
    reader = LocalGitReader(repo.path)
    with pytest.raises(RequestError):
        reader.baseline(reader.snapshot(), tree)


def test_unborn_head_with_steps(repo: TestRepo) -> None:
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    for name in ("HEAD~1", "@~1", "HEAD^"):
        with pytest.raises(RequestError):
            reader.baseline(snapshot, name)
    result = reader.baseline(snapshot, "HEAD")
    assert result.commit is None
    assert result.kind is RefKind.HEAD


def test_unsupported_expressions_are_refused(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "a\n")
    repo.commit_file("a.txt", "b\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    for name in ("main@{1}", "@{upstream}", "@{-1}", "main^@", "main^!", "~1", "^main", "main~x"):
        with pytest.raises(RequestError):
            reader.baseline(snapshot, name)


def test_past_root_is_refused(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "a\n")
    repo.commit_file("a.txt", "b\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    with pytest.raises(RequestError):
        reader.baseline(snapshot, "main~5")
    with pytest.raises(RequestError):
        reader.baseline(snapshot, "main^2")


def test_annotated_tag_with_steps(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "a\n")
    second = repo.commit_file("a.txt", "b\n")
    repo.git("tag", "-a", "-m", "release", "v1")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    repo.git("tag", "-f", "-a", "-m", "moved", "v1", first)
    assert reader.baseline(snapshot, "v1~1").commit == first
    assert reader.baseline(snapshot, "v1^{commit}").commit == second
    plain = reader.baseline(snapshot, "v1")
    assert plain.commit == second
    assert plain.branch == "refs/tags/v1"


def test_broken_ref_with_steps_is_refused(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "a\n")
    (repo.path / ".git" / "refs" / "heads" / "gone").write_text("1" * 40 + "\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    with pytest.raises(RequestError):
        reader.baseline(snapshot, "gone~1")
    result = reader.baseline(snapshot, "gone")
    assert result.commit is None
    assert result.certainty.completeness is Completeness.UNKNOWN


def test_hex_named_branch_in_snapshot_wins_over_abbreviation(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "a\n")
    repo.commit_file("a.txt", "b\n")
    repo.git("branch", "abcdef0", first)
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    named = reader.baseline(snapshot, "abcdef0")
    assert named.commit == first
    assert named.branch == "refs/heads/abcdef0"


def test_live_branch_named_like_abbreviation_is_not_followed(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "a\n")
    second = repo.commit_file("a.txt", "b\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    repo.git("branch", second[:7], first)
    for name in (second[:7], f"{second[:7]}~0"):
        with pytest.raises(RequestError):
            reader.baseline(snapshot, name)
    assert reader.baseline(snapshot, second[:8]).commit == second
    assert reader.baseline(snapshot, f"{second[:8]}~1").commit == first
