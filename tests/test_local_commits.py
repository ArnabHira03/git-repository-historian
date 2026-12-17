from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from git_repository_historian.models import (
    ChangeBase,
    Commit,
    CommitDetail,
    CommitReferenceKind,
    Completeness,
    GapCause,
    LineCountGap,
    WarningCode,
)
from git_repository_historian.reader import _commits as commits_module
from git_repository_historian.reader.errors import RequestError
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import CommitStream, LocalGitReader
from tests.conftest import TestRepo


def collect(stream: CommitStream) -> list[Commit]:
    with stream:
        return list(stream)


def all_commits(
    reader: LocalGitReader, detail: CommitDetail | str = CommitDetail.FULL
) -> list[Commit]:
    return collect(reader.commits(reader.snapshot(), detail=detail))


def rev_count(repo: TestRepo) -> int:
    return int(repo.git("rev-list", "--count", "HEAD", "--branches", "--remotes", "--tags"))


def gc(repo: TestRepo) -> None:
    repo.git("reflog", "expire", "--expire=now", "--all")
    repo.git("gc", "-q", "--prune=now")


def is_present(repo: TestRepo, oid: str) -> bool:
    try:
        repo.git("cat-file", "-e", oid)
    except AssertionError:
        return False
    return True


def test_every_reachable_commit_once(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "1\n")
    repo.git("checkout", "-q", "-b", "side")
    repo.commit_file("b.txt", "side\n")
    repo.git("checkout", "-q", "main")
    repo.commit_file("a.txt", "2\n")
    repo.git("checkout", "-q", "--detach")
    tagged = repo.commit_file("t.txt", "tag\n")
    repo.git("tag", "-a", "-m", "annotated", "v1")
    repo.git("checkout", "-q", "main")
    repo.git("checkout", "-q", "--detach")
    detached = repo.commit_file("d.txt", "detached\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    stream = reader.commits(snapshot)
    assert stream.summary is None
    with stream:
        commits = list(stream)
    shas = [c.sha for c in commits]
    assert len(shas) == len(set(shas)) == rev_count(repo)
    assert tagged in shas and detached in shas
    summary = stream.summary
    assert summary is not None
    assert summary.delivered == len(commits)
    assert summary.last_delivered == shas[-1]
    assert summary.certainty.completeness is Completeness.COMPLETE


def test_merge_compared_with_first_parent(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "1\n")
    repo.git("checkout", "-q", "-b", "side")
    side = repo.commit_file("b.txt", "side\n")
    repo.git("checkout", "-q", "main")
    main = repo.commit_file("a.txt", "2\n")
    merge = repo.merge("side")
    commits = {c.sha: c for c in all_commits(LocalGitReader(repo.path))}
    found = commits[merge]
    assert found.parents == (main, side)
    assert found.changes_base is ChangeBase.FIRST_PARENT_OF_MERGE
    assert any(c.path.text == "b.txt" for c in found.changes)


def test_since_delivers_only_new_commits(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "1\n")
    repo.commit_file("a.txt", "2\n")
    reader = LocalGitReader(repo.path)
    old = reader.snapshot()
    new_one = repo.commit_file("a.txt", "3\n")
    new_two = repo.commit_file("a.txt", "4\n")
    with reader.commits(reader.snapshot(), since=old) as stream:
        shas = [c.sha for c in stream]
    assert shas == [new_two, new_one]
    assert stream.summary is not None
    assert stream.summary.warnings == ()


def test_since_with_removed_tip(repo: TestRepo) -> None:
    base = repo.commit_file("a.txt", "1\n")
    repo.git("checkout", "-q", "-b", "old")
    gone = repo.commit_file("old.txt", "old\n")
    repo.git("checkout", "-q", "main")
    reader = LocalGitReader(repo.path)
    old = reader.snapshot()
    repo.git("branch", "-D", "old")
    gc(repo)
    if is_present(repo, gone):
        pytest.skip("Git kept the removed commit")
    added = repo.commit_file("a.txt", "2\n")
    with reader.commits(reader.snapshot(), since=old) as stream:
        shas = [c.sha for c in stream]
    assert shas == [added]
    assert base not in shas
    assert stream.summary is not None
    dropped = [w for w in stream.summary.warnings if w.object_id == gone]
    assert dropped and dropped[0].code is WarningCode.OTHER


def test_detail_files(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "1\n2\n")
    reader = LocalGitReader(repo.path)
    commits = all_commits(reader, detail="files")
    change = commits[0].changes[0]
    assert change.added_lines is None
    assert change.line_counts_missing is LineCountGap.NOT_REQUESTED
    full = all_commits(reader, detail=CommitDetail.FULL)
    assert full[0].changes[0].added_lines == 2
    with pytest.raises(RequestError):
        reader.commits(reader.snapshot(), detail="everything")


def test_large_binary_is_too_large(repo: TestRepo) -> None:
    repo.write("small.bin", b"\0\1\2small")
    repo.write("big.bin", b"\0" + bytes(range(256)) * 20)
    repo.commit()
    reader = LocalGitReader(repo.path, limits=Limits(diff_file_bytes=1000))
    found = {c.path.text: c for c in all_commits(reader)[0].changes}
    assert found["small.bin"].line_counts_missing is LineCountGap.NO_LINE_COUNTS
    assert found["big.bin"].line_counts_missing is LineCountGap.TOO_LARGE


def test_revert_reference_available(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "1\n")
    target = repo.commit_file("a.txt", "2\n")
    repo.git("revert", "--no-edit", target)
    commits = all_commits(LocalGitReader(repo.path))
    refs = commits[0].references
    assert refs and refs[0].kind is CommitReferenceKind.REVERTS
    assert refs[0].object_id == target
    assert refs[0].available is True
    assert not commits[0].warnings


def test_cherry_pick_from_removed_commit(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "1\n")
    repo.git("checkout", "-q", "-b", "side")
    picked = repo.commit_file("b.txt", "side\n")
    repo.git("checkout", "-q", "main")
    repo.git("cherry-pick", "-x", picked)
    repo.git("branch", "-D", "side")
    gc(repo)
    if is_present(repo, picked):
        pytest.skip("Git kept the picked commit")
    commits = all_commits(LocalGitReader(repo.path))
    refs = commits[0].references
    assert refs and refs[0].kind is CommitReferenceKind.CHERRY_PICKED_FROM
    assert refs[0].object_id == picked
    assert refs[0].available is False
    found = [w for w in commits[0].warnings if w.object_id == picked]
    assert found and found[0].code is WarningCode.REFERENCED_COMMIT_NOT_AVAILABLE


def test_shallow_boundary(repo: TestRepo, tmp_path: Path) -> None:
    commits = [repo.commit_file("a.txt", f"{n}\n", f"message {n}") for n in range(3)]
    destination = tmp_path / "shallow"
    repo.git_bytes("clone", "-q", "--depth", "2", f"file://{repo.path}", str(destination))
    reader = LocalGitReader(destination)
    snapshot = reader.snapshot()
    assert snapshot.shallow_boundary == (commits[1],)
    with reader.commits(snapshot) as stream:
        found = list(stream)
    assert [c.sha for c in found] == [commits[2], commits[1]]
    boundary = found[1]
    assert boundary.parents == (commits[0],)
    assert boundary.missing_parents == (commits[0],)
    assert boundary.changes_unknown
    assert boundary.changes == ()
    assert boundary.changes_total is None
    assert any(g.cause is GapCause.SHALLOW_BOUNDARY for g in boundary.gaps)
    assert found[0].parents == (commits[1],)
    assert not found[0].changes_unknown
    summary = stream.summary
    assert summary is not None
    assert summary.certainty.completeness is Completeness.PARTIAL
    gaps = [g for g in summary.certainty.reasons if g.cause is GapCause.SHALLOW_BOUNDARY]
    assert gaps and gaps[0].object_ids == (commits[0],)


def test_empty_repository(repo: TestRepo) -> None:
    reader = LocalGitReader(repo.path)
    with reader.commits(reader.snapshot()) as stream:
        assert list(stream) == []
    assert stream.summary is not None
    assert stream.summary.delivered == 0
    assert stream.summary.last_delivered is None
    assert stream.summary.certainty.completeness is Completeness.COMPLETE


def test_iterating_outside_with_raises(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "1\n")
    reader = LocalGitReader(repo.path)
    stream = reader.commits(reader.snapshot())
    with pytest.raises(RuntimeError):
        iter(stream)
    with stream:
        pass
    with pytest.raises(RuntimeError):
        list(stream)


def test_leaving_early_stops_git(make_repo: Callable[..., TestRepo]) -> None:
    repo = make_repo()
    for n in range(5):
        repo.commit_file("a.txt", f"{n}\n")
    reader = LocalGitReader(repo.path, limits=Limits(busy_wait_seconds=1.0))
    snapshot = reader.snapshot()
    for _ in range(3):
        with reader.commits(snapshot) as stream:
            next(iter(stream))
        assert stream.summary is None
    first = reader.commits(snapshot)
    second = reader.commits(snapshot)
    with first, second:
        pass
    assert len(collect(reader.commits(snapshot))) == 5


def test_mailmap_identity(repo: TestRepo) -> None:
    repo.write(".mailmap", "Mapped Name <mapped@example.com> <author@example.com>\n")
    repo.commit()
    commits = all_commits(LocalGitReader(repo.path))
    author = commits[0].author
    assert author.raw.name == "Test Author"
    assert author.mapped.name == "Mapped Name"
    assert author.mapped.email == "mapped@example.com"


def test_checks_skipped_when_every_slot_is_busy(
    repo: TestRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = repo.commit_file("a.txt", "a\n")
    repo.git("revert", "--no-edit", first)
    monkeypatch.setattr(commits_module, "BATCH_COMMITS", 1)
    reader = LocalGitReader(repo.path, limits=Limits(git_processes=1))
    with reader.commits(reader.snapshot()) as stream:
        commits = list(stream)
    revert = commits[0]
    assert [ref.available for ref in revert.references] == [None]
    assert stream.summary is not None
    assert any(w.code is WarningCode.CHECKS_SKIPPED_BUSY for w in stream.summary.warnings)
