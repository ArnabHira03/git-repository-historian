from __future__ import annotations

import os
import random
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from git_repository_historian.models import (
    Completeness,
    GapCause,
    LimitKind,
    PatchEntry,
    PatchSkip,
    Snapshot,
)
from git_repository_historian.reader import _patches
from git_repository_historian.reader.errors import BusyError, ReaderError, RequestError
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import TestRepo
from tests.test_partial_clones import KINDS, build_source, clone


def every_commit(repo: TestRepo) -> list[str]:
    return repo.git("rev-list", "--all").split()


def check_same(
    reader: LocalGitReader, snapshot: Snapshot, commits: Sequence[str]
) -> dict[str, PatchEntry]:
    entries = list(reader.patches(snapshot, commits))
    assert [entry.commit for entry in entries] == list(commits)
    for entry in entries:
        if entry.skipped is PatchSkip.MERGE:
            continue
        try:
            expected = reader.patch(snapshot, entry.commit)
        except ReaderError:
            assert entry.result is None or (
                entry.result.certainty.completeness is Completeness.UNKNOWN
            )
            continue
        assert entry.result == expected
    return {entry.commit: entry for entry in entries}


def varied(repo: TestRepo, steps: int = 60) -> None:
    rng = random.Random(7)
    names = [f"d{n % 3}/f{n}.txt" for n in range(8)]
    for name in names:
        repo.write(name, "".join(f"{name} {line}\n" for line in range(20)))
    repo.write('odd "name"\n\té.txt', "odd\n")
    repo.write(os.fsdecode(b"raw-\xff.txt"), "raw\n")
    repo.commit("root")
    for step in range(steps):
        action = rng.randrange(8)
        name = rng.choice(names)
        target = repo.path / name
        if action <= 2:
            lines = target.read_text().splitlines(keepends=True)
            lines[rng.randrange(len(lines))] = f"step {step} \x0c {'f' * 40}\n"
            target.write_text("".join(lines))
        elif action == 3:
            new = f"moved/{step}.txt"
            (repo.path / "moved").mkdir(exist_ok=True)
            target.rename(repo.path / new)
            names[names.index(name)] = new
            (repo.path / new).write_text((repo.path / new).read_text() + f"tail {step}\n")
        elif action == 4:
            repo.write("binary.bin", rng.randbytes(50) + b"\0")
        elif action == 5:
            target.chmod(0o755 if step % 2 else 0o644)
            target.write_text(target.read_text() + f"no newline {step}")
        elif action == 6:
            link = repo.path / "link"
            if link.is_symlink():
                link.unlink()
                repo.write("link", "a file now\n")
            else:
                link.unlink(missing_ok=True)
                link.symlink_to(name)
        repo.commit(f"step {step}", allow_empty=True)


@pytest.mark.parametrize("batch", [1, 7, 200])
def test_bulk_equals_single(repo: TestRepo, monkeypatch: pytest.MonkeyPatch, batch: int) -> None:
    monkeypatch.setattr(_patches, "BATCH_COMMITS", batch)
    varied(repo)
    reader = LocalGitReader(repo.path)
    commits = every_commit(repo)
    entries = check_same(reader, reader.snapshot(), commits)
    assert len(entries) == len(commits)
    assert all(entry.skipped is None for entry in entries.values())


@pytest.mark.parametrize("chunk", [1, 41, 300])
def test_chunk_boundaries_do_not_matter(repo: TestRepo, chunk: int) -> None:
    varied(repo, 12)
    reader = LocalGitReader(repo.path, limits=Limits(read_chunk_bytes=chunk))
    check_same(reader, reader.snapshot(), every_commit(repo))


def test_sha256(make_repo: Callable[..., TestRepo]) -> None:
    repo = make_repo(object_format="sha256")
    varied(repo, 10)
    reader = LocalGitReader(repo.path)
    check_same(reader, reader.snapshot(), every_commit(repo))


def test_bulk_path_is_used(repo: TestRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    varied(repo)
    reader = LocalGitReader(repo.path)

    def refuse(*_: object) -> None:
        raise AssertionError("a readable commit was read alone")

    monkeypatch.setattr(_patches, "_read_alone", refuse)
    assert len(list(reader.patches(reader.snapshot(), every_commit(repo)))) == 61


def test_merges_are_skipped_and_order_is_kept(repo: TestRepo) -> None:
    root = repo.commit_file("a", "a\n")
    repo.git("checkout", "-q", "-b", "side")
    side = repo.commit_file("b", "b\n")
    repo.git("checkout", "-q", "main")
    main = repo.commit_file("c", "c\n")
    merge = repo.merge("side")
    reader = LocalGitReader(repo.path)
    wanted = [root, merge, side, main, root]
    entries = list(reader.patches(reader.snapshot(), wanted))
    assert [entry.commit for entry in entries] == wanted
    assert entries[1].skipped is PatchSkip.MERGE and entries[1].result is None
    assert entries[0] == entries[4]
    assert list(reader.patches(reader.snapshot(), [])) == []


@pytest.mark.parametrize("kind", list(KINDS))
def test_incomplete_clones(repo: TestRepo, tmp_path: Path, kind: str) -> None:
    build_source(repo)
    copy = clone(repo, tmp_path / "copy", *KINDS[kind][0])
    reader = LocalGitReader(copy.path)
    commits = copy.git("rev-list", "--all").split()
    entries = check_same(reader, reader.snapshot(), commits)
    causes = {
        gap.cause
        for entry in entries.values()
        if entry.result is not None
        for gap in entry.result.certainty.reasons
    }
    assert KINDS[kind][1] in causes


@pytest.mark.parametrize(
    ("limits", "kind"),
    [
        (Limits(patch_request_bytes=3_000), LimitKind.PATCH_REQUEST_SIZE),
        (Limits(patch_request_lines=50), LimitKind.PATCH_REQUEST_LINES),
        (Limits(patch_file_bytes=2_000), LimitKind.PATCH_FILE_SIZE),
        (Limits(diff_file_bytes=2_000), LimitKind.DIFF_FILE_SIZE),
    ],
)
def test_limits_apply_to_each_commit(repo: TestRepo, limits: Limits, kind: LimitKind) -> None:
    repo.commit_file("a", "small\n")
    large = repo.commit_file("b", "".join(f"line {n}\n" for n in range(5_000)))
    for number in range(5):
        repo.commit_file("a", f"small {number}\n")
    reader = LocalGitReader(repo.path, limits=limits)
    entries = check_same(reader, reader.snapshot(), every_commit(repo))
    for sha, entry in entries.items():
        assert entry.result is not None
        reasons = entry.result.certainty.reasons
        assert bool(reasons) is (sha == large)
        if reasons:
            assert reasons[0].limit is not None and reasons[0].limit.kind is kind


def damage(repo: TestRepo, object_id: str, content: bytes | None) -> None:
    path = repo.path / ".git" / "objects" / object_id[:2] / object_id[2:]
    path.chmod(0o644)
    if content is None:
        path.unlink()
    else:
        path.write_bytes(content)


@pytest.mark.parametrize("content", [None, b"not a git object"])
@pytest.mark.parametrize("target", ["{}", "{}^{{tree}}", "{}:a"])
def test_one_unreadable_commit_affects_only_itself(
    repo: TestRepo, content: bytes | None, target: str
) -> None:
    commits = [repo.commit_file("a", f"{number}\n") for number in range(9)]
    broken = commits[4]
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    damage(repo, repo.rev(target.format(broken)), content)
    entries = check_same(reader, snapshot, commits)
    complete = [
        sha
        for sha, entry in entries.items()
        if entry.result is not None and entry.result.certainty.completeness is Completeness.COMPLETE
    ]
    assert broken not in complete
    assert set(commits) - set(complete) <= set(commits[4:6])


def test_absent_commit_is_reported(repo: TestRepo) -> None:
    present = repo.commit_file("a", "a\n")
    absent = "1" * 40
    reader = LocalGitReader(repo.path)
    first, second = reader.patches(reader.snapshot(), [absent, present])
    assert first.result is not None and second.result is not None
    assert first.result.certainty.completeness is Completeness.UNKNOWN
    [gap] = first.result.certainty.reasons
    assert gap.cause is GapCause.MISSING_OBJECT and absent in gap.object_ids
    assert second.result.certainty.completeness is Completeness.COMPLETE


def test_requests_are_checked(repo: TestRepo) -> None:
    sha = repo.commit_file("a", "a\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    for bad in ([sha[:10]], ["HEAD"], ["--all"], sha):
        with pytest.raises(RequestError):
            reader.patches(snapshot, bad)


def test_stopping_early_frees_git(repo: TestRepo) -> None:
    varied(repo, 10)
    reader = LocalGitReader(repo.path, limits=Limits(git_processes=1, busy_wait_seconds=0.2))
    snapshot = reader.snapshot()
    stream = reader.patches(snapshot, every_commit(repo))
    next(stream)
    with pytest.raises(BusyError):
        reader.snapshot()
    stream.close()
    reader.snapshot()


def test_entry_needs_a_result_or_a_reason() -> None:
    with pytest.raises(ValueError, match="either"):
        PatchEntry("a" * 40, None)
