from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from git_repository_historian.models import (
    BaselineResult,
    CommitEvidence,
    Completeness,
    EvidenceClass,
    GapCause,
    LandedEvidence,
    NotComparable,
    NotComparableReason,
    ObjectFormat,
    RevertReference,
)
from git_repository_historian.reader._landed import _reverted
from git_repository_historian.reader.errors import RequestError
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import BASE_EPOCH, TestRepo


def evidence(
    repo: TestRepo, branch: str = "side", baseline: BaselineResult | str | None = None
) -> LandedEvidence:
    reader = LocalGitReader(repo.path)
    return reader.landed_evidence(reader.snapshot(), branch, baseline)


def by_commit(result: LandedEvidence) -> dict[str, CommitEvidence]:
    return {item.commit: item for item in result.commits}


def causes(result: LandedEvidence) -> set[GapCause]:
    return {gap.cause for gap in result.certainty.reasons}


def when(repo: TestRepo, commit: str) -> datetime:
    return datetime.fromtimestamp(int(repo.git("log", "-1", "--format=%ct", commit)), tz=UTC)


def start(repo: TestRepo) -> str:
    repo.commit_file("base.txt", "one\ntwo\nthree\n", "base")
    first = repo.rev()
    repo.git("checkout", "-q", "-b", "side")
    return first


def test_merged_branch_is_ancestor(repo: TestRepo) -> None:
    start(repo)
    repo.commit_file("s1.txt", "s1\n")
    two = repo.commit_file("s2.txt", "s2\n")
    repo.git("checkout", "-q", "main")
    repo.commit_file("m.txt", "m\n")
    repo.merge("side")
    result = evidence(repo)
    assert result.baseline == repo.rev("main")
    assert result.merge_bases == (two,)
    assert result.commits == ()
    assert result.branch_evidence is EvidenceClass.ANCESTOR
    assert result.not_comparable == ()
    assert result.certainty.completeness is Completeness.COMPLETE


def test_copied_commit_matches_with_date(repo: TestRepo) -> None:
    start(repo)
    copied = repo.commit_file("f.txt", "feature\n")
    other = repo.commit_file("g.txt", "only here\n")
    repo.git("checkout", "-q", "main")
    repo.commit_file("m.txt", "m\n")
    landed = repo.commit_file("f.txt", "feature\n", "land feature")
    result = evidence(repo)
    items = by_commit(result)
    assert items[copied].evidence is EvidenceClass.PATCH_MATCH
    assert len(items[copied].matches) == 1
    match = items[copied].matches[0]
    assert match.commit == landed
    assert match.date == when(repo, landed)
    assert match.date.utcoffset() is not None
    assert not match.ignoring_whitespace
    assert items[other].evidence is EvidenceClass.NO_MATCH_FOUND
    assert result.branch_evidence is EvidenceClass.NO_MATCH_FOUND
    assert result.certainty.completeness is Completeness.COMPLETE


def test_all_commits_matched_gives_branch_patch_match(repo: TestRepo) -> None:
    start(repo)
    one = repo.commit_file("f.txt", "f\n")
    two = repo.commit_file("g.txt", "g\n")
    repo.git("checkout", "-q", "main")
    landed_two = repo.commit_file("g.txt", "g\n")
    repo.commit_file("x.txt", "x\n")
    landed_one = repo.commit_file("f.txt", "f\n")
    result = evidence(repo)
    items = by_commit(result)
    assert items[one].matches[0].commit == landed_one
    assert items[two].matches[0].commit == landed_two
    assert result.branch_evidence is EvidenceClass.PATCH_MATCH
    assert [m.commit for m in result.branch_matches] == [landed_two, landed_one]


def test_whitespace_change_matches_ignoring_whitespace(repo: TestRepo) -> None:
    start(repo)
    branch_commit = repo.commit_file("g.py", "def f():\n    return 1\n")
    repo.git("checkout", "-q", "main")
    landed = repo.commit_file("g.py", "def f():\n\treturn 1\n")
    result = evidence(repo)
    match = by_commit(result)[branch_commit].matches
    assert [m.commit for m in match] == [landed]
    assert match[0].ignoring_whitespace


def test_squash_merge_is_aggregate_match(repo: TestRepo) -> None:
    start(repo)
    branch = [repo.commit_file(f"s{n}.txt", f"{n}\n") for n in range(3)]
    repo.git("checkout", "-q", "main")
    repo.commit_file("m.txt", "m\n")
    repo.git("merge", "--squash", "-q", "side")
    squash = repo.commit("squash")
    result = evidence(repo)
    assert result.branch_evidence is EvidenceClass.AGGREGATE_PATCH_MATCH
    assert [m.commit for m in result.branch_matches] == [squash]
    assert result.branch_matches[0].date == when(repo, squash)
    items = by_commit(result)
    assert all(items[c].evidence is EvidenceClass.NO_MATCH_FOUND for c in branch)


def test_unmerged_work_has_no_match(repo: TestRepo) -> None:
    start(repo)
    work = repo.commit_file("w.txt", "work\n")
    repo.git("checkout", "-q", "main")
    repo.commit_file("m.txt", "m\n")
    result = evidence(repo)
    assert by_commit(result)[work].evidence is EvidenceClass.NO_MATCH_FOUND
    assert result.branch_evidence is EvidenceClass.NO_MATCH_FOUND
    assert result.branch_matches == ()
    assert result.certainty.completeness is Completeness.COMPLETE
    assert result.certainty.reasons == ()


def test_landed_then_reverted(repo: TestRepo) -> None:
    start(repo)
    work = repo.commit_file("f.txt", "feature\n")
    repo.git("checkout", "-q", "main")
    landed = repo.commit_file("f.txt", "feature\n")
    repo.git("revert", "--no-edit", landed)
    reverting = repo.rev()
    result = evidence(repo)
    item = by_commit(result)[work]
    assert item.evidence is EvidenceClass.PATCH_MATCH
    assert item.matches[0].commit == landed
    assert result.reverts == (RevertReference(reverting, landed),)
    assert item.reverted_by == (reverting,)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (f"Revert\n\nThis reverts commit {'a' * 40}.\n", ["a" * 40]),
        (f"Revert\r\n\r\nThis reverts commit {'a' * 40}\r\n", ["a" * 40]),
        (
            f"Revert\n\nThis reverts commit {'a' * 40}, reversing\nchanges made to {'b' * 40}.\n",
            ["a" * 40],
        ),
        (f"Revert\n\nThis reverts commit {'a' * 40}, reversing\n", []),
        (f"Revert\n\nThis reverts commit {'a' * 39}.\n", []),
        (f"Revert\n\nnote: This reverts commit {'a' * 40}.\n", []),
    ],
)
def test_revert_wording(message: str, expected: list[str]) -> None:
    assert _reverted(message.encode(), ObjectFormat.SHA1) == expected


def test_merge_on_branch_is_not_comparable(repo: TestRepo) -> None:
    start(repo)
    work = repo.commit_file("w.txt", "work\n")
    repo.git("checkout", "-q", "main")
    repo.commit_file("m.txt", "m\n")
    repo.git("checkout", "-q", "side")
    merge = repo.merge("main")
    result = evidence(repo)
    assert NotComparable(merge, NotComparableReason.MERGE) in result.not_comparable
    items = by_commit(result)
    assert items[merge].evidence is EvidenceClass.UNKNOWN
    assert items[work].evidence is EvidenceClass.NO_MATCH_FOUND
    assert result.branch_evidence is EvidenceClass.UNKNOWN


def test_empty_commit_is_not_comparable(repo: TestRepo) -> None:
    start(repo)
    work = repo.commit_file("w.txt", "work\n")
    empty = repo.commit("empty", allow_empty=True)
    repo.git("checkout", "-q", "main")
    repo.commit_file("m.txt", "m\n")
    result = evidence(repo)
    assert result.not_comparable == (NotComparable(empty, NotComparableReason.EMPTY),)
    items = by_commit(result)
    assert items[empty].evidence is EvidenceClass.UNKNOWN
    assert items[work].evidence is EvidenceClass.NO_MATCH_FOUND


def test_branch_copied_change_from_baseline(repo: TestRepo) -> None:
    start(repo)
    repo.git("checkout", "-q", "main")
    earlier = repo.commit_file("f.txt", "shared\n")
    repo.git("checkout", "-q", "side")
    later = repo.commit_file("f.txt", "shared\n")
    result = evidence(repo)
    matches = by_commit(result)[later].matches
    assert [m.commit for m in matches] == [earlier]
    assert matches[0].date < when(repo, later)


def test_orphan_branch_is_unknown(repo: TestRepo) -> None:
    start(repo)
    repo.git("checkout", "-q", "main")
    repo.git("checkout", "-q", "--orphan", "other")
    repo.git("rm", "-rqf", ".")
    work = repo.commit_file("o.txt", "orphan\n")
    result = evidence(repo, "other", "main")
    assert result.merge_bases == ()
    assert by_commit(result)[work].evidence is EvidenceClass.UNKNOWN
    assert result.branch_evidence is EvidenceClass.UNKNOWN
    assert result.certainty.completeness is Completeness.PARTIAL
    gap = result.certainty.reasons[0]
    assert gap.cause is GapCause.NO_SINGLE_MERGE_BASE
    assert gap.object_ids == ()


def test_criss_cross_history_is_unknown(repo: TestRepo) -> None:
    start(repo)
    side_one = repo.commit_file("s.txt", "s\n")
    repo.git("checkout", "-q", "main")
    main_one = repo.commit_file("m.txt", "m\n")
    repo.merge(side_one)
    repo.git("checkout", "-q", "side")
    repo.merge(main_one)
    work = repo.commit_file("w.txt", "work\n")
    result = evidence(repo)
    assert set(result.merge_bases) == {side_one, main_one}
    assert by_commit(result)[work].evidence is EvidenceClass.UNKNOWN
    assert result.branch_evidence is EvidenceClass.UNKNOWN
    assert result.certainty.completeness is Completeness.PARTIAL
    assert causes(result) == {GapCause.NO_SINGLE_MERGE_BASE}


def test_shallow_clone_boundary(repo: TestRepo, tmp_path: Path) -> None:
    start(repo)
    repo.commit_file("s1.txt", "s1\n")
    tip = repo.commit_file("s2.txt", "s2\n")
    repo.git("checkout", "-q", "main")
    repo.commit_file("m.txt", "m\n")
    destination = tmp_path / "shallow"
    repo.git_bytes(
        "clone", "-q", "--depth", "1", "--no-single-branch", f"file://{repo.path}", str(destination)
    )
    copy = TestRepo(destination, repo.env)
    result = evidence(copy, "origin/side", "origin/main")
    assert result.certainty.completeness is Completeness.PARTIAL
    assert GapCause.SHALLOW_BOUNDARY in causes(result)
    assert NotComparable(tip, NotComparableReason.SHALLOW_BOUNDARY) in result.not_comparable
    assert by_commit(result)[tip].evidence is EvidenceClass.UNKNOWN
    assert result.branch_evidence is EvidenceClass.UNKNOWN
    assert result.warnings


def test_baseline_by_name_and_result(repo: TestRepo) -> None:
    start(repo)
    repo.commit_file("w.txt", "work\n")
    repo.git("checkout", "-q", "main")
    repo.commit_file("m.txt", "m\n")
    repo.git("branch", "other", "side")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    named = reader.landed_evidence(snapshot, "main", "side")
    assert named.baseline == repo.rev("side")
    assert named.branch == "main"
    chosen = reader.baseline(snapshot, "other")
    given = reader.landed_evidence(snapshot, "side", chosen)
    assert given.baseline == repo.rev("other")
    assert given.branch_evidence is EvidenceClass.ANCESTOR
    assert given.commits == ()
    empty = BaselineResult(
        branch=None,
        kind=None,
        commit=None,
        reason=chosen.reason,
        staleness=chosen.staleness,
        last_updated=None,
        certainty=chosen.certainty,
    )
    with pytest.raises(RequestError):
        reader.landed_evidence(snapshot, "side", empty)


def test_branch_moved_after_snapshot(repo: TestRepo) -> None:
    start(repo)
    work = repo.commit_file("w.txt", "work\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    repo.commit_file("later.txt", "later\n")
    result = reader.landed_evidence(snapshot, "side", "main")
    assert [c.commit for c in result.commits] == [work]


def test_sha256_repository(make_repo: Callable[..., TestRepo]) -> None:
    repo = make_repo("sha256", object_format="sha256")
    start(repo)
    work = repo.commit_file("f.txt", "feature\n")
    repo.git("checkout", "-q", "main")
    landed = repo.commit_file("f.txt", "feature\n")
    result = evidence(repo)
    assert len(work) == 64
    assert [m.commit for m in by_commit(result)[work].matches] == [landed]
    assert result.branch_evidence is EvidenceClass.AGGREGATE_PATCH_MATCH
    assert result.branch_matches[0].date == datetime.fromtimestamp(BASE_EPOCH + repo.clock, tz=UTC)
