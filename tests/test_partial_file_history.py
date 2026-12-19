from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from git_repository_historian.models import (
    ChangeKind,
    Completeness,
    FileHistoryResult,
    GapCause,
)
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import TestRepo


def history(
    path: Path, file: str, revision: str = "HEAD", limits: Limits | None = None
) -> FileHistoryResult:
    reader = LocalGitReader(path, limits=limits)
    return reader.file_history(reader.snapshot(), file, revision)


def summary(result: FileHistoryResult) -> list[tuple[str, str, ChangeKind]]:
    return [(e.commit, e.path.text, e.change) for e in result.entries]


def lines(prefix: str, count: int) -> str:
    return "".join(f"{prefix} line number {n} with some distinct words\n" for n in range(count))


def clone(repo: TestRepo, tmp_path: Path, name: str, spec: str) -> Path:
    repo.git("config", "uploadpack.allowFilter", "true")
    dst = tmp_path / name
    repo.git_bytes(
        "clone", "-q", "--no-checkout", f"--filter={spec}", f"file://{repo.path}", str(dst)
    )
    return dst


def build(repo: TestRepo) -> dict[str, str]:
    added = repo.commit_file("a.txt", lines("a", 20))
    repo.git("mv", "a.txt", "b.txt")
    moved = repo.commit("exact move")
    repo.git("mv", "b.txt", "c.txt")
    repo.write("c.txt", lines("a", 20) + "extra\n")
    edited = repo.commit("edited move")
    changed = repo.commit_file("c.txt", lines("a", 20) + "more\n")
    return {"added": added, "moved": moved, "edited": edited, "changed": changed}


def test_blobless_clone_matches_full_clone_with_gaps(
    make_repo: Callable[..., TestRepo], tmp_path: Path
) -> None:
    repo = make_repo()
    revs = build(repo)
    full = history(repo.path, "c.txt")
    assert full.certainty.completeness is Completeness.COMPLETE
    assert [e.change for e in full.entries] == [
        ChangeKind.MODIFIED,
        ChangeKind.RENAMED,
        ChangeKind.RENAMED,
        ChangeKind.ADDED,
    ]
    part = history(clone(repo, tmp_path, "blobless", "blob:none"), "c.txt")
    assert [e.commit for e in part.entries] == [e.commit for e in full.entries][:2]
    assert summary(part) == [
        (revs["changed"], "c.txt", ChangeKind.MODIFIED),
        (revs["edited"], "c.txt", ChangeKind.ADDED),
    ]
    assert part.certainty.completeness is Completeness.PARTIAL
    gaps = part.certainty.reasons
    assert gaps and all(g.cause is GapCause.MISSING_OBJECT for g in gaps)
    assert any(revs["edited"] in g.affected for g in gaps)
    assert not any(e.candidates for e in part.entries)


def test_blobless_clone_exact_renames_match(
    make_repo: Callable[..., TestRepo], tmp_path: Path
) -> None:
    repo = make_repo()
    added = repo.commit_file("a.txt", lines("a", 20))
    repo.git("mv", "a.txt", "b.txt")
    moved = repo.commit("exact move")
    changed = repo.commit_file("b.txt", lines("b", 20))
    full = history(repo.path, "b.txt")
    part = history(clone(repo, tmp_path, "blobless", "blob:none"), "b.txt")
    expected = [
        (changed, "b.txt", ChangeKind.MODIFIED),
        (moved, "b.txt", ChangeKind.RENAMED),
        (added, "a.txt", ChangeKind.ADDED),
    ]
    assert summary(full) == expected
    assert summary(part) == expected
    assert part.entries[1].previous_path is not None
    assert part.entries[1].previous_path.text == "a.txt"
    assert part.certainty.completeness is Completeness.COMPLETE


def test_treeless_clone_reports_unknown(make_repo: Callable[..., TestRepo], tmp_path: Path) -> None:
    repo = make_repo()
    build(repo)
    result = history(clone(repo, tmp_path, "treeless", "tree:0"), "c.txt")
    assert result.entries == ()
    assert result.certainty.completeness is Completeness.UNKNOWN
    assert [g.cause for g in result.certainty.reasons] == [GapCause.MISSING_OBJECT]


def test_single_process_slot_with_merge(repo: TestRepo) -> None:
    added = repo.commit_file("f.txt", lines("f", 10))
    repo.commit_file("other.txt", "x\n")
    repo.git("checkout", "-q", "-b", "side")
    edited = repo.commit_file("f.txt", lines("g", 10))
    repo.git("checkout", "-q", "main")
    merge = repo.merge("side")
    limits = Limits(git_processes=1, busy_wait_seconds=2.0)
    result = history(repo.path, "f.txt", limits=limits)
    assert merge not in [e.commit for e in result.entries]
    assert summary(result) == [
        (edited, "f.txt", ChangeKind.MODIFIED),
        (added, "f.txt", ChangeKind.ADDED),
    ]
    assert result.certainty.completeness is Completeness.COMPLETE
    assert summary(result) == summary(history(repo.path, "f.txt"))
