from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest

from git_repository_historian.models import (
    BaselineReason,
    BranchStatus,
    Completeness,
    ContainsAnswer,
    GapCause,
    MergeState,
    RefContainment,
    RefKind,
    WarningCode,
)
from git_repository_historian.reader.errors import RequestError
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import BASE_EPOCH, TestRepo


def by_name(entries: tuple[BranchStatus, ...]) -> dict[str, BranchStatus]:
    return {entry.name: entry for entry in entries}


def answers(entries: tuple[RefContainment, ...]) -> dict[str, ContainsAnswer]:
    return {entry.name: entry.answer for entry in entries}


def history(repo: TestRepo) -> dict[str, str]:
    ids: dict[str, str] = {}
    ids["c1"] = repo.commit_file("a.txt", "1\n")
    repo.git("checkout", "-q", "-b", "feature")
    ids["f1"] = repo.commit_file("f.txt", "f\n")
    repo.git("checkout", "-q", "-b", "topic", ids["c1"])
    ids["t1"] = repo.commit_file("t.txt", "1\n")
    ids["t2"] = repo.commit_file("t.txt", "2\n")
    repo.git("checkout", "-q", "main")
    ids["m"] = repo.merge("feature")
    return ids


def test_merged_and_unmerged_branches(repo: TestRepo) -> None:
    ids = history(repo)
    reader = LocalGitReader(repo.path)
    result = reader.branch_status(reader.snapshot())
    assert result.baseline == ids["m"]
    assert result.certainty.completeness is Completeness.COMPLETE
    names = [entry.name for entry in result.branches]
    assert names == ["refs/heads/feature", "refs/heads/main", "refs/heads/topic"]
    entries = by_name(result.branches)
    feature = entries["refs/heads/feature"]
    assert feature.state is MergeState.MERGED
    assert (feature.ahead, feature.behind) == (0, 1)
    assert feature.merge_bases == (ids["f1"],)
    assert feature.kind is RefKind.BRANCH
    topic = entries["refs/heads/topic"]
    assert topic.state is MergeState.UNMERGED
    assert topic.tip == ids["t2"]
    assert (topic.ahead, topic.behind) == (2, 2)
    assert topic.merge_bases == (ids["c1"],)
    assert topic.certainty.completeness is Completeness.COMPLETE
    main = entries["refs/heads/main"]
    assert main.state is MergeState.MERGED
    assert (main.ahead, main.behind) == (0, 0)
    assert main.merge_bases == (ids["m"],)


def test_orphan_and_squash_merged_branches(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "1\n")
    repo.git("checkout", "-q", "-b", "squashed")
    repo.commit_file("s.txt", "s\n")
    repo.git("checkout", "-q", "main")
    repo.git("merge", "-q", "--squash", "squashed")
    repo.commit("squash")
    repo.git("checkout", "-q", "--orphan", "lonely")
    repo.git("rm", "-rqf", ".")
    repo.commit_file("o.txt", "o\n")
    repo.git("checkout", "-q", "-f", "main")
    reader = LocalGitReader(repo.path)
    entries = by_name(reader.branch_status(reader.snapshot()).branches)
    lonely = entries["refs/heads/lonely"]
    assert lonely.state is MergeState.UNMERGED
    assert lonely.merge_bases == ()
    assert (lonely.ahead, lonely.behind) == (1, 2)
    assert lonely.certainty.completeness is Completeness.COMPLETE
    assert entries["refs/heads/squashed"].state is MergeState.UNMERGED


def test_explicit_baseline_by_name_and_result(repo: TestRepo) -> None:
    ids = history(repo)
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    result = reader.branch_status(snapshot, "topic")
    assert result.baseline == ids["t2"]
    entries = by_name(result.branches)
    assert entries["refs/heads/topic"].state is MergeState.MERGED
    assert entries["refs/heads/main"].state is MergeState.UNMERGED
    chosen = reader.baseline(snapshot, "feature")
    assert chosen.reason is BaselineReason.CALLER
    result = reader.branch_status(snapshot, chosen)
    assert result.baseline == ids["f1"]
    entries = by_name(result.branches)
    assert entries["refs/heads/feature"].state is MergeState.MERGED
    assert entries["refs/heads/main"].state is MergeState.UNMERGED


def test_remote_tracking_branches(repo: TestRepo, tmp_path: Path) -> None:
    ids = history(repo)
    repo.git_bytes("clone", "-q", f"file://{repo.path}", str(tmp_path / "copy"))
    reader = LocalGitReader(tmp_path / "copy")
    result = reader.branch_status(reader.snapshot())
    names = [entry.name for entry in result.branches]
    assert "refs/remotes/origin/HEAD" not in names
    assert "refs/remotes/origin/topic" in names
    entries = by_name(result.branches)
    remote = entries["refs/remotes/origin/topic"]
    assert remote.kind is RefKind.REMOTE_BRANCH
    assert remote.state is MergeState.UNMERGED
    assert remote.tip == ids["t2"]
    assert WarningCode.BASELINE_POSSIBLY_OUTDATED in {w.code for w in result.warnings}


def test_last_commit_date_keeps_offset(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "1\n")
    repo.git("checkout", "-q", "-b", "east")
    repo.write("e.txt", "e\n")
    repo.git("add", "-A")
    stamp = BASE_EPOCH + 5000
    other = TestRepo(repo.path, dict(repo.env, GIT_COMMITTER_DATE=f"{stamp} +0530"))
    other.git("commit", "-q", "-m", "east")
    repo.git("checkout", "-q", "main")
    reader = LocalGitReader(repo.path)
    entry = by_name(reader.branch_status(reader.snapshot()).branches)["refs/heads/east"]
    assert entry.last_commit_date is not None
    assert entry.last_commit_date.utcoffset() == timedelta(hours=5, minutes=30)
    assert entry.last_commit_date.timestamp() == stamp


def test_branch_moved_after_snapshot(repo: TestRepo) -> None:
    ids = history(repo)
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    repo.git("checkout", "-q", "topic")
    repo.commit_file("t.txt", "3\n")
    repo.git("checkout", "-q", "main")
    entry = by_name(reader.branch_status(snapshot).branches)["refs/heads/topic"]
    assert entry.tip == ids["t2"]
    assert entry.ahead == 2
    contained = answers(reader.refs_containing(snapshot, ids["t1"]).refs)
    assert contained["refs/heads/topic"] is ContainsAnswer.YES


def test_shallow_clone_is_conservative(repo: TestRepo, tmp_path: Path) -> None:
    repo.commit_file("a.txt", "0\n")
    repo.commit_file("a.txt", "1\n")
    repo.git("checkout", "-q", "-b", "side", "HEAD~1")
    side = repo.commit_file("s.txt", "s\n")
    repo.git("checkout", "-q", "main")
    tip = repo.commit_file("a.txt", "2\n")
    destination = tmp_path / "shallow"
    repo.git_bytes(
        "clone", "-q", "--depth", "1", "--no-single-branch", f"file://{repo.path}", str(destination)
    )
    reader = LocalGitReader(destination)
    snapshot = reader.snapshot()
    result = reader.branch_status(snapshot, "main")
    entries = by_name(result.branches)
    side_entry = entries["refs/remotes/origin/side"]
    assert side_entry.state is MergeState.UNKNOWN
    assert side_entry.certainty.completeness is Completeness.UNKNOWN
    assert side_entry.certainty.reasons[0].cause is GapCause.SHALLOW_BOUNDARY
    main_entry = entries["refs/heads/main"]
    assert main_entry.state is MergeState.MERGED
    assert main_entry.certainty.completeness is Completeness.PARTIAL
    assert result.certainty.completeness is Completeness.UNKNOWN
    contained = reader.refs_containing(snapshot, tip)
    found = {entry.name: entry for entry in contained.refs}
    assert found["refs/heads/main"].answer is ContainsAnswer.YES
    assert found["refs/heads/main"].certainty.completeness is Completeness.COMPLETE
    assert found["refs/remotes/origin/side"].answer is ContainsAnswer.UNKNOWN
    assert reader.refs_containing(snapshot, side).refs


def containing_repo(repo: TestRepo) -> dict[str, str]:
    ids: dict[str, str] = {}
    ids["c1"] = repo.commit_file("a.txt", "1\n")
    repo.git("tag", "-a", "v1", "-m", "release")
    repo.git("branch", "old")
    ids["c2"] = repo.commit_file("a.txt", "2\n")
    repo.git("tag", "light")
    repo.git("tag", "tree", "HEAD^{tree}")
    ids["blob"] = repo.git("rev-parse", "HEAD:a.txt")
    ids["tree"] = repo.git("rev-parse", "HEAD^{tree}")
    return ids


def test_refs_containing_answers(repo: TestRepo) -> None:
    ids = containing_repo(repo)
    reader = LocalGitReader(repo.path)
    result = reader.refs_containing(reader.snapshot(), ids["c2"])
    assert result.commit == ids["c2"]
    assert result.certainty.completeness is Completeness.COMPLETE
    found = answers(result.refs)
    assert found == {
        "HEAD": ContainsAnswer.YES,
        "refs/heads/main": ContainsAnswer.YES,
        "refs/heads/old": ContainsAnswer.NO,
        "refs/tags/light": ContainsAnswer.YES,
        "refs/tags/tree": ContainsAnswer.NO,
        "refs/tags/v1": ContainsAnswer.NO,
    }
    tree = next(entry for entry in result.refs if entry.name == "refs/tags/tree")
    assert tree.certainty.completeness is Completeness.COMPLETE
    found = answers(reader.refs_containing(reader.snapshot(), ids["c1"]).refs)
    assert found["refs/tags/v1"] is ContainsAnswer.YES
    assert found["refs/heads/old"] is ContainsAnswer.YES


def test_refs_containing_detached_head(repo: TestRepo) -> None:
    ids = containing_repo(repo)
    repo.git("checkout", "-q", "--detach", ids["c1"])
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    result = reader.refs_containing(snapshot, ids["c2"])
    head = result.refs[0]
    assert (head.name, head.kind, head.answer) == ("HEAD", RefKind.HEAD, ContainsAnswer.NO)
    head = reader.refs_containing(snapshot, ids["c1"]).refs[0]
    assert head.answer is ContainsAnswer.YES


def test_refs_containing_missing_commit(repo: TestRepo) -> None:
    containing_repo(repo)
    reader = LocalGitReader(repo.path)
    missing = "0123456789" * 4
    result = reader.refs_containing(reader.snapshot(), missing)
    assert result.refs
    assert all(entry.answer is ContainsAnswer.UNKNOWN for entry in result.refs)
    assert result.certainty.completeness is Completeness.UNKNOWN
    assert result.certainty.reasons[0].cause is GapCause.MISSING_OBJECT
    warning = result.warnings[0]
    assert warning.code is WarningCode.REFERENCED_COMMIT_NOT_AVAILABLE
    assert warning.object_id == missing
    assert "not available" in warning.message


@pytest.mark.parametrize("value", ["abc", "XYZ" * 13 + "a", "A" * 40, "0" * 64])
def test_refs_containing_rejects_bad_ids(repo: TestRepo, value: str) -> None:
    containing_repo(repo)
    reader = LocalGitReader(repo.path)
    with pytest.raises(RequestError):
        reader.refs_containing(reader.snapshot(), value)


@pytest.mark.parametrize("kind", ["blob", "tree"])
def test_refs_containing_rejects_non_commits(repo: TestRepo, kind: str) -> None:
    ids = containing_repo(repo)
    reader = LocalGitReader(repo.path)
    with pytest.raises(RequestError):
        reader.refs_containing(reader.snapshot(), ids[kind])


def test_sha256_repository(make_repo: Callable[..., TestRepo]) -> None:
    repo = make_repo("sha256", object_format="sha256")
    ids = history(repo)
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    result = reader.branch_status(snapshot)
    assert len(result.baseline) == 64
    topic = by_name(result.branches)["refs/heads/topic"]
    assert topic.merge_bases == (ids["c1"],)
    assert topic.state is MergeState.UNMERGED
    found = answers(reader.refs_containing(snapshot, ids["f1"]).refs)
    assert found["refs/heads/main"] is ContainsAnswer.YES
    assert found["refs/heads/topic"] is ContainsAnswer.NO
    with pytest.raises(RequestError):
        reader.refs_containing(snapshot, ids["f1"][:40])


def test_refs_containing_lists_attached_head(repo: TestRepo) -> None:
    first = repo.commit_file("a.txt", "a\n")
    reader = LocalGitReader(repo.path)
    result = reader.refs_containing(reader.snapshot(), first)
    heads = [entry for entry in result.refs if entry.kind is RefKind.HEAD]
    assert len(heads) == 1
    assert heads[0].answer is ContainsAnswer.YES
