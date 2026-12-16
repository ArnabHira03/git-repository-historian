from __future__ import annotations

from pathlib import Path

import pytest

from git_repository_historian.models import (
    BaselineReason,
    BaselineStaleness,
    Completeness,
    LimitKind,
    ObjectType,
    ReaderWarning,
    RefKind,
    WarningCode,
)
from git_repository_historian.reader._baseline import dwim_names
from git_repository_historian.reader._refs import decode_message
from git_repository_historian.reader.errors import AmbiguousRevisionError, RequestError
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import TestRepo


def codes(warnings: tuple[ReaderWarning, ...]) -> set[WarningCode]:
    return {w.code for w in warnings}


def tag(repo: TestRepo, name: str, target: str, message: str | bytes) -> str:
    data = message.encode() if isinstance(message, str) else message
    repo.git_bytes("tag", "-a", name, target, "-F", "-", input=data)
    return repo.rev(f"refs/tags/{name}")


def clone(repo: TestRepo, destination: Path, *args: str) -> TestRepo:
    repo.git_bytes("clone", "-q", *args, f"file://{repo.path}", str(destination))
    return TestRepo(destination, repo.env)


def test_annotated_tag(repo: TestRepo) -> None:
    commit = repo.commit_file("a.txt", "a\n")
    tag_id = tag(repo, "v1", "HEAD", "release one\n\nbody text\n")
    reader = LocalGitReader(repo.path)
    refs = {r.name: r for r in reader.refs(reader.snapshot()).refs}
    v1 = refs["refs/tags/v1"]
    assert v1.kind is RefKind.TAG
    assert v1.target == tag_id
    assert v1.target_type is ObjectType.TAG
    assert v1.peeled_commit == commit
    assert v1.tag_message is not None
    assert v1.tag_message.text == "release one\n\nbody text\n"
    assert not v1.tag_message.truncated
    assert not v1.tag_message.altered
    assert refs["refs/heads/main"].tag_message is None


def test_nested_and_tree_tags(repo: TestRepo) -> None:
    commit = repo.commit_file("a.txt", "a\n")
    tag(repo, "v1", "HEAD", "one\n")
    tag(repo, "nested", "refs/tags/v1", "nested\n")
    tag(repo, "tree", "HEAD^{tree}", "tree tag\n")
    reader = LocalGitReader(repo.path)
    refs = {r.name: r for r in reader.refs(reader.snapshot()).refs}
    assert refs["refs/tags/nested"].peeled_commit == commit
    assert refs["refs/tags/nested"].tag_message is not None
    assert refs["refs/tags/nested"].tag_message.text == "nested\n"
    assert refs["refs/tags/tree"].target_type is ObjectType.TAG
    assert refs["refs/tags/tree"].peeled_commit is None
    assert reader.count_commits(reader.snapshot()).count == 1


def test_tag_message_truncated_and_decoded(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "a\n")
    tag(repo, "long", "HEAD", "x" * 5000 + "\n")
    tag(repo, "latin", "HEAD", b"caf\xe9\n")
    reader = LocalGitReader(repo.path, limits=Limits(message_bytes=100))
    result = reader.refs(reader.snapshot())
    refs = {r.name: r for r in result.refs}
    long_message = refs["refs/tags/long"].tag_message
    assert long_message is not None
    assert long_message.truncated
    assert long_message.truncation is not None
    assert long_message.truncation.kind is LimitKind.MESSAGE_SIZE
    assert long_message.text == "x" * 100
    assert long_message.original_size == 5001
    latin = refs["refs/tags/latin"].tag_message
    assert latin is not None
    assert latin.altered
    assert latin.text == "caf�\n"
    found = codes(result.warnings)
    assert WarningCode.TRUNCATED in found
    assert WarningCode.TEXT_DECODED_WITH_REPLACEMENT in found


def test_decode_message_trims_cut_character() -> None:
    assert decode_message("é".encode()[:1], truncated=True) == ("", False)
    assert decode_message(b"ab\xff", truncated=False) == ("ab�", True)


def test_baseline_caller_choice(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "a\n")
    repo.git("branch", "feature")
    second = repo.commit_file("a.txt", "b\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    chosen = reader.baseline(snapshot, "feature")
    assert chosen.reason is BaselineReason.CALLER
    assert chosen.branch == "refs/heads/feature"
    assert chosen.kind is RefKind.BRANCH
    assert chosen.commit == first
    assert chosen.staleness is BaselineStaleness.LOCAL
    assert chosen.certainty.completeness is Completeness.COMPLETE
    by_id = reader.baseline(snapshot, second)
    assert by_id.commit == second
    assert by_id.branch is None
    assert reader.baseline(snapshot, "HEAD").commit == second
    assert reader.baseline(snapshot, "main~1").commit == first
    with pytest.raises(RequestError):
        reader.baseline(snapshot, "missing-branch")
    with pytest.raises(RequestError):
        reader.baseline(snapshot, "--all")


def test_baseline_uses_snapshot_position(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "a\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    repo.commit_file("a.txt", "b\n")
    assert reader.baseline(snapshot, "main").commit == first
    assert reader.baseline(snapshot).commit == first


def test_baseline_ambiguous_branch_and_tag(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "a\n")
    repo.git("tag", "x")
    second = repo.commit_file("a.txt", "b\n")
    repo.git("branch", "x")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    with pytest.raises(AmbiguousRevisionError):
        reader.baseline(snapshot, "x")
    assert reader.baseline(snapshot, "refs/heads/x").commit == second
    assert reader.baseline(snapshot, "refs/tags/x").commit == first


def test_baseline_tag_not_pointing_at_commit(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "a\n")
    repo.git("tag", "tree", "HEAD^{tree}")
    reader = LocalGitReader(repo.path)
    with pytest.raises(RequestError):
        reader.baseline(reader.snapshot(), "tree")


def test_dwim_names() -> None:
    assert dwim_names("x")[1:3] == ("refs/tags/x", "refs/heads/x")


def test_baseline_origin_head(repo: TestRepo, tmp_path: Path) -> None:
    repo.commit_file("a.txt", "a\n")
    repo.git("checkout", "-q", "-b", "develop")
    repo.commit_file("b.txt", "b\n")
    repo.git("checkout", "-q", "main")
    copy = clone(repo, tmp_path / "copy")
    copy.git("checkout", "-q", "develop")
    reader = LocalGitReader(copy.path)
    result = reader.baseline(reader.snapshot())
    assert result.reason is BaselineReason.REMOTE_DEFAULT
    assert result.branch == "refs/remotes/origin/main"
    assert result.kind is RefKind.REMOTE_BRANCH
    assert result.commit == repo.rev("main")
    assert result.staleness is BaselineStaleness.UPDATE_TIME_UNKNOWN
    assert result.last_updated is None
    assert WarningCode.BASELINE_POSSIBLY_OUTDATED in codes(result.warnings)


def test_baseline_prefers_origin_among_remotes(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "a\n")
    second = repo.commit_file("a.txt", "b\n")
    for remote, commit in (("origin", first), ("upstream", second)):
        repo.git("update-ref", f"refs/remotes/{remote}/trunk", commit)
        repo.git("symbolic-ref", f"refs/remotes/{remote}/HEAD", f"refs/remotes/{remote}/trunk")
    reader = LocalGitReader(repo.path)
    result = reader.baseline(reader.snapshot())
    assert result.branch == "refs/remotes/origin/trunk"
    assert result.commit == first
    assert WarningCode.BASELINE_AMBIGUOUS_REMOTE not in codes(result.warnings)


def test_baseline_multiple_remotes_warn(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "a\n")
    second = repo.commit_file("a.txt", "b\n")
    for remote, commit in (("alpha", first), ("beta", second)):
        repo.git("update-ref", f"refs/remotes/{remote}/trunk", commit)
        repo.git("symbolic-ref", f"refs/remotes/{remote}/HEAD", f"refs/remotes/{remote}/trunk")
    reader = LocalGitReader(repo.path)
    result = reader.baseline(reader.snapshot())
    assert result.reason is BaselineReason.REMOTE_DEFAULT
    assert result.branch == "refs/remotes/alpha/trunk"
    assert WarningCode.BASELINE_AMBIGUOUS_REMOTE in codes(result.warnings)


def test_baseline_main(repo: TestRepo) -> None:
    commit = repo.commit_file("a.txt", "a\n")
    repo.git("checkout", "-q", "-b", "work")
    repo.commit_file("a.txt", "b\n")
    reader = LocalGitReader(repo.path)
    result = reader.baseline(reader.snapshot())
    assert result.reason is BaselineReason.MAIN_OR_MASTER
    assert result.branch == "refs/heads/main"
    assert result.commit == commit
    assert result.staleness is BaselineStaleness.LOCAL
    assert result.warnings == ()


def test_baseline_master(repo: TestRepo) -> None:
    commit = repo.commit_file("a.txt", "a\n")
    repo.git("branch", "-m", "master")
    repo.git("checkout", "-q", "-b", "work")
    repo.commit_file("a.txt", "b\n")
    reader = LocalGitReader(repo.path)
    result = reader.baseline(reader.snapshot())
    assert result.reason is BaselineReason.MAIN_OR_MASTER
    assert result.branch == "refs/heads/master"
    assert result.commit == commit


def test_baseline_head_fallback(repo: TestRepo) -> None:
    repo.git("checkout", "-q", "-b", "trunk")
    commit = repo.commit_file("a.txt", "a\n")
    reader = LocalGitReader(repo.path)
    result = reader.baseline(reader.snapshot())
    assert result.reason is BaselineReason.HEAD_FALLBACK
    assert result.kind is RefKind.HEAD
    assert result.branch == "refs/heads/trunk"
    assert result.commit == commit
    assert WarningCode.BASELINE_FALLBACK_HEAD in codes(result.warnings)


def test_baseline_head_fallback_empty(repo: TestRepo) -> None:
    reader = LocalGitReader(repo.path)
    result = reader.baseline(reader.snapshot())
    assert result.reason is BaselineReason.HEAD_FALLBACK
    assert result.commit is None


def test_stale_remote_branch_possibly_outdated(repo: TestRepo, tmp_path: Path) -> None:
    repo.commit_file("a.txt", "a\n")
    copy = clone(repo, tmp_path / "copy")
    fetched = repo.commit_file("a.txt", "b\n")
    copy.git("fetch", "-q", "origin")
    repo.commit_file("a.txt", "c\n")
    reader = LocalGitReader(copy.path)
    snapshot = reader.snapshot()
    for name in ("origin/main", None):
        result = reader.baseline(snapshot, name)
        assert result.branch == "refs/remotes/origin/main"
        assert result.commit == fetched
        assert result.staleness is BaselineStaleness.POSSIBLY_OUTDATED
        assert result.last_updated is not None
        assert result.last_updated.tzinfo is not None
        assert WarningCode.BASELINE_POSSIBLY_OUTDATED in codes(result.warnings)
    log = copy.path / ".git" / "logs" / "refs" / "remotes" / "origin" / "main"
    log.unlink()
    unknown = reader.baseline(snapshot)
    assert unknown.reason is BaselineReason.REMOTE_DEFAULT
    assert unknown.staleness is BaselineStaleness.UPDATE_TIME_UNKNOWN
    assert unknown.last_updated is None


def test_baseline_missing_target_is_unknown(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "a\n")
    (repo.path / ".git" / "refs" / "heads" / "gone").write_text("1" * 40 + "\n")
    reader = LocalGitReader(repo.path)
    result = reader.baseline(reader.snapshot(), "gone")
    assert result.commit is None
    assert result.certainty.completeness is Completeness.UNKNOWN
