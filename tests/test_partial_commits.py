from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from git_repository_historian.models import (
    Commit,
    CommitDetail,
    Completeness,
    GapCause,
    LineCountGap,
    RenameDetection,
    StreamSummary,
)
from git_repository_historian.reader import _commits as commits_module
from git_repository_historian.reader.git import GitCommand, GitRunner
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import TestRepo

LINES = "".join(f"line {n}\n" for n in range(20))


def read(path: Path, detail: CommitDetail) -> tuple[list[Commit], StreamSummary]:
    reader = LocalGitReader(path)
    with reader.commits(reader.snapshot(), detail=detail) as stream:
        found = list(stream)
    assert stream.summary is not None
    return found, stream.summary


def build(repo: TestRepo) -> None:
    repo.commit_file("a.txt", LINES)
    repo.commit_file("src/pkg/deep/x.txt", "deep\n" + LINES)
    repo.commit_file("src/pkg/mod.py", "print(1)\n")
    repo.git("mv", "src/pkg/deep/x.txt", "src/pkg/deep/y.txt")
    repo.commit("exact rename")
    (repo.path / "docs").mkdir()
    repo.git("mv", "a.txt", "docs/b.txt")
    repo.write("docs/b.txt", LINES + "extra\n")
    repo.commit("edited rename")
    repo.git("checkout", "-q", "-b", "side")
    repo.commit_file("src/side/s.txt", "side\n")
    repo.git("checkout", "-q", "main")
    repo.commit_file("src/pkg/deep/z.txt", "z\n")
    repo.merge("side")
    repo.commit_file("src/pkg/mod.py", "print(2)\n")


def clone(repo: TestRepo, tmp_path: Path, name: str, *options: str) -> Path:
    repo.git("config", "uploadpack.allowFilter", "true")
    dst = tmp_path / name
    repo.git_bytes("clone", "-q", "--no-checkout", *options, f"file://{repo.path}", str(dst))
    return dst


def object_file(repo: TestRepo, oid: str) -> Path:
    return repo.path / ".git" / "objects" / oid[:2] / oid[2:]


def has_gap(commit: Commit, cause: GapCause) -> bool:
    return any(gap.cause is cause for gap in commit.gaps)


def files_view(commit: Commit) -> Commit:
    changes = tuple(
        dataclasses.replace(c, line_counts_missing=LineCountGap.NOT_REQUESTED)
        for c in commit.changes
    )
    return dataclasses.replace(commit, changes=changes, gaps=())


def test_full_clone_unchanged(repo: TestRepo, tmp_path: Path) -> None:
    build(repo)
    full = clone(repo, tmp_path, "full")
    for detail in CommitDetail:
        found, summary = read(full, detail)
        assert summary.certainty.completeness is Completeness.COMPLETE
        assert all(not c.gaps and not c.changes_unknown for c in found)


def test_blobless_full_detail(repo: TestRepo, tmp_path: Path) -> None:
    build(repo)
    full = clone(repo, tmp_path, "full")
    blobless = clone(repo, tmp_path, "blobless", "--filter=blob:none")
    expected, _ = read(full, CommitDetail.FULL)
    expected_files, _ = read(full, CommitDetail.FILES)
    found, summary = read(blobless, CommitDetail.FULL)
    assert [c.sha for c in found] == [c.sha for c in expected]
    assert summary.delivered == len(expected)
    assert summary.certainty.completeness is Completeness.PARTIAL
    marked = 0
    for got, want, want_files in zip(found, expected, expected_files, strict=True):
        assert not got.changes_unknown
        if got.rename_detection is RenameDetection.EXACT_ONLY:
            marked += 1
            assert has_gap(got, GapCause.MISSING_OBJECT)
            assert all(c.line_counts_missing is LineCountGap.CONTENT_MISSING for c in got.changes)
            assert files_view(got) == dataclasses.replace(want_files, gaps=())
        else:
            assert got == want
    assert marked > 0
    assert any(g.cause is GapCause.MISSING_OBJECT for g in summary.certainty.reasons)


def test_blobless_files_detail(repo: TestRepo, tmp_path: Path) -> None:
    build(repo)
    full = clone(repo, tmp_path, "full")
    blobless = clone(repo, tmp_path, "blobless", "--filter=blob:none")
    expected, _ = read(full, CommitDetail.FILES)
    found, _ = read(blobless, CommitDetail.FILES)
    assert found == expected


@pytest.mark.parametrize("detail", list(CommitDetail))
def test_treeless(repo: TestRepo, tmp_path: Path, detail: CommitDetail) -> None:
    build(repo)
    full = clone(repo, tmp_path, "full")
    treeless = clone(repo, tmp_path, "treeless", "--filter=tree:0")
    expected, _ = read(full, detail)
    found, summary = read(treeless, detail)
    by_sha = {c.sha: c for c in found}
    assert summary.certainty.completeness is Completeness.PARTIAL
    assert [c.sha for c in found] == [c.sha for c in expected]
    unknown = 0
    for want in expected:
        got = by_sha.get(want.sha)
        if got is None:
            continue
        assert (got.parents, got.message) == (want.parents, want.message)
        if got.changes_unknown:
            unknown += 1
            assert got.changes == ()
            assert has_gap(got, GapCause.MISSING_OBJECT)
        elif got.rename_detection is RenameDetection.EXACT_ONLY and got.gaps:
            assert all(c.line_counts_missing is LineCountGap.CONTENT_MISSING for c in got.changes)
        else:
            assert got == want
    assert unknown > 0


def test_missing_nested_tree_recovers(repo: TestRepo) -> None:
    build(repo)
    expected, _ = read(repo.path, CommitDetail.FULL)
    first = repo.rev("main~6")
    tree = repo.git("rev-parse", f"{first}:src/pkg/deep")
    object_file(repo, tree).unlink()
    found, summary = read(repo.path, CommitDetail.FULL)
    assert [c.sha for c in found] == [c.sha for c in expected]
    assert summary.certainty.completeness is Completeness.PARTIAL
    failed = [c for c in found if c.changes_unknown]
    assert first in {c.sha for c in failed}
    assert all(has_gap(c, GapCause.MISSING_OBJECT) for c in failed)
    for got, want in zip(found, expected, strict=True):
        if not got.changes_unknown:
            assert got == want


def test_failure_limit_marks_the_rest(repo: TestRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    build(repo)
    first = repo.rev("main~6")
    object_file(repo, repo.git("rev-parse", f"{first}:src/pkg/deep")).unlink()
    monkeypatch.setattr(commits_module, "MAX_FAILURES", 1)
    found, summary = read(repo.path, CommitDetail.FILES)
    assert len({c.sha for c in found}) == len(found) == summary.delivered
    flags = [c.changes_unknown for c in found]
    start = flags.index(True)
    assert all(flags[start:])


def test_missing_blob_full_repo(repo: TestRepo) -> None:
    build(repo)
    expected, _ = read(repo.path, CommitDetail.FULL)
    blob = repo.git("rev-parse", "main:src/pkg/mod.py")
    object_file(repo, blob).unlink()
    found, summary = read(repo.path, CommitDetail.FULL)
    assert [c.sha for c in found] == [c.sha for c in expected]
    assert summary.certainty.completeness is Completeness.PARTIAL
    head = found[0]
    assert head.rename_detection is RenameDetection.EXACT_ONLY
    assert head.changes[0].line_counts_missing is LineCountGap.CONTENT_MISSING
    assert any(blob in g.object_ids for g in head.gaps)
    assert found[1:] == expected[1:]


def test_missing_commit(repo: TestRepo) -> None:
    root = repo.commit_file("a.txt", "1\n")
    middle = repo.commit_file("a.txt", "2\n")
    top = repo.commit_file("a.txt", "3\n")
    repo.git("branch", "side", root)
    object_file(repo, middle).unlink()
    found, summary = read(repo.path, CommitDetail.FULL)
    shas = [c.sha for c in found]
    assert sorted(shas) == sorted([top, root])
    head = found[shas.index(top)]
    assert head.missing_parents == (middle,)
    assert head.changes_unknown
    assert summary.certainty.completeness is Completeness.UNKNOWN
    assert any(middle in g.object_ids for g in summary.certainty.reasons)


def test_damaged_commit(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "1\n")
    middle = repo.commit_file("a.txt", "2\n")
    repo.commit_file("a.txt", "3\n")
    path = object_file(repo, middle)
    path.unlink()
    path.write_bytes(b"not a zlib stream")
    found, summary = read(repo.path, CommitDetail.FULL)
    shas = [c.sha for c in found]
    assert len(set(shas)) == len(shas) == summary.delivered
    assert middle not in shas
    assert summary.certainty.completeness is not Completeness.COMPLETE


def test_stream_keeps_no_per_commit_ids(repo: TestRepo) -> None:
    build(repo)
    reader = LocalGitReader(repo.path)
    with reader.commits(reader.snapshot(), detail=CommitDetail.FILES) as stream:
        list(stream)
        assert not hasattr(stream, "_seen")
        assert isinstance(stream._fingerprint, int)


def test_fallback_mismatch_delivers_no_duplicates(
    repo: TestRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    build(repo)
    expected, _ = read(repo.path, CommitDetail.FULL)
    first = repo.rev("main~6")
    object_file(repo, repo.git("rev-parse", f"{first}:src/pkg/deep")).unlink()
    monkeypatch.setattr(commits_module, "_fingerprint", lambda ids, modulus: -1)
    found, summary = read(repo.path, CommitDetail.FULL)
    shas = [c.sha for c in found]
    assert len(set(shas)) == len(shas) == summary.delivered
    assert 0 < len(shas) < len(expected)
    assert shas == [c.sha for c in expected[: len(shas)]]
    assert summary.last_delivered == shas[-1]
    assert summary.certainty.completeness is Completeness.UNKNOWN
    assert any(
        g.affected == "commits after the last delivered commit" and shas[-1] in g.object_ids
        for g in summary.certainty.reasons
    )


def test_failed_reads_share_checks(repo: TestRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    shas = [repo.commit_file(f"d/e/f{n}.txt", f"{n}\n") for n in range(40)]
    for sha in shas:
        object_file(repo, repo.git("rev-parse", f"{sha}:d")).unlink()
    operations: list[str] = []
    run, stream = GitRunner.run, GitRunner.stream

    def counted_run(self: GitRunner, command: GitCommand, **options: Any) -> Any:
        operations.append(options["operation"])
        return run(self, command, **options)

    def counted_stream(self: GitRunner, command: GitCommand, **options: Any) -> Any:
        operations.append(options["operation"])
        return stream(self, command, **options)

    monkeypatch.setattr(GitRunner, "run", counted_run)
    monkeypatch.setattr(GitRunner, "stream", counted_stream)
    found, summary = read(repo.path, CommitDetail.FILES)
    assert sorted(c.sha for c in found) == sorted(shas)
    assert all(c.changes_unknown and has_gap(c, GapCause.MISSING_OBJECT) for c in found)
    assert summary.certainty.completeness is Completeness.PARTIAL
    checks = [op for op in operations if op.endswith(("repository check", "object check"))]
    assert len(checks) <= 4
