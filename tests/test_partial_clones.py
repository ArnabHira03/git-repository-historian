from __future__ import annotations

import dataclasses
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from git_repository_historian.models import (
    Certainty,
    Completeness,
    GapCause,
    NotComparableReason,
    Snapshot,
    WarningCode,
)
from git_repository_historian.reader.errors import (
    GitFailureError,
    MissingObjectError,
    RequestError,
)
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import TestRepo

LINES = "".join(f"line {n}\n" for n in range(1, 11))

KINDS: dict[str, tuple[tuple[str, ...], GapCause]] = {
    "blobless": (("--filter=blob:none",), GapCause.MISSING_OBJECT),
    "treeless": (("--filter=tree:0",), GapCause.MISSING_OBJECT),
    "shallow": (("--depth", "2", "--no-single-branch"), GapCause.SHALLOW_BOUNDARY),
}

FILES = ("c.txt", "d/z.txt", "d/e/y.txt")


@dataclass
class Pair:
    full: LocalGitReader
    full_snapshot: Snapshot
    other: LocalGitReader
    snapshot: Snapshot
    copy: TestRepo
    cause: GapCause
    kind: str
    history: dict[str, str]


def build_source(repo: TestRepo) -> dict[str, str]:
    history: dict[str, str] = {}
    repo.write("a.txt", LINES)
    repo.write("d/x.txt", "x\n")
    history["c1"] = repo.commit_file("d/e/y.txt", "y\n", "first")
    history["c2"] = repo.commit_file("a.txt", LINES.replace("line 2\n", "line two\n"), "edit")
    repo.git("mv", "d/x.txt", "d/z.txt")
    history["c3"] = repo.commit("exact rename")
    repo.git("mv", "a.txt", "c.txt")
    repo.write("c.txt", LINES.replace("line 2\n", "line two\n").replace("line 9\n", "nine\n"))
    history["c4"] = repo.commit("edited rename")
    repo.git("checkout", "-q", "-b", "side")
    history["s1"] = repo.commit_file("d/e/y.txt", "y\nside\n", "side one")
    history["s2"] = repo.commit_file("s.txt", "s\n", "side two")
    repo.git("checkout", "-q", "main")
    history["c5"] = repo.commit_file(
        "c.txt",
        LINES.replace("line 2\n", "line two\n").replace("line 9\n", "nine\n") + "eleven\n",
        "main edit",
    )
    history["m"] = repo.merge("side")
    repo.git("checkout", "-q", "-b", "other", history["c5"])
    history["o1"] = repo.commit_file("o.txt", "o\n", "other one")
    repo.git("checkout", "-q", "main")
    repo.git("config", "uploadpack.allowFilter", "true")
    return history


def clone(repo: TestRepo, destination: Path, *args: str) -> TestRepo:
    repo.git_bytes("clone", "-q", "--no-checkout", *args, f"file://{repo.path}", str(destination))
    return TestRepo(destination, repo.env)


@pytest.fixture(params=sorted(KINDS))
def pair(request: pytest.FixtureRequest, repo: TestRepo, tmp_path: Path) -> Pair:
    kind: str = request.param
    args, cause = KINDS[kind]
    history = build_source(repo)
    full_copy = clone(repo, tmp_path / "full")
    copy = clone(repo, tmp_path / kind, *args)
    full = LocalGitReader(full_copy.path)
    other = LocalGitReader(copy.path)
    return Pair(full, full.snapshot(), other, other.snapshot(), copy, cause, kind, history)


def present(copy: TestRepo, oid: str) -> bool:
    try:
        copy.git("cat-file", "-e", f"{oid}^{{commit}}")
    except AssertionError:
        return False
    return True


def strip(value: Any) -> Any:
    if (
        dataclasses.is_dataclass(value)
        and not isinstance(value, type)
        and any(field.name == "warnings" for field in dataclasses.fields(value))
    ):
        return dataclasses.replace(value, warnings=())
    return value


def agree(full: Any, other: Any, cause: GapCause) -> None:
    certainty: Certainty = other.certainty
    if certainty.completeness is Completeness.COMPLETE:
        assert strip(other) == strip(full)
        return
    assert certainty.completeness in {Completeness.PARTIAL, Completeness.UNKNOWN}
    assert cause in {gap.cause for gap in certainty.reasons}


def call(action: Callable[[], Any]) -> Any:
    try:
        return action()
    except GitFailureError as error:
        pytest.fail(f"generic Git failure: {error!r}")


def test_snapshot_and_inspect(pair: Pair) -> None:
    snapshot = call(pair.other.snapshot)
    result = call(pair.other.inspect)
    assert snapshot.refs == pair.full_snapshot.refs
    if pair.kind == "shallow":
        assert snapshot.shallow_boundary
        assert result.state.shallow
        assert result.certainty.completeness is Completeness.PARTIAL
        assert GapCause.SHALLOW_BOUNDARY in {gap.cause for gap in result.gaps}
    else:
        assert snapshot.shallow_boundary == ()
        assert result.state.partial


def test_count_commits(pair: Pair) -> None:
    full = pair.full.count_commits(pair.full_snapshot)
    count = call(lambda: pair.other.count_commits(pair.snapshot))
    if pair.kind == "shallow":
        assert count.count < full.count
        assert count.certainty.completeness is Completeness.PARTIAL
        assert GapCause.SHALLOW_BOUNDARY in {gap.cause for gap in count.certainty.reasons}
    else:
        assert count.count == full.count
        assert count.tips == full.tips


def test_branch_status(pair: Pair) -> None:
    full = pair.full.branch_status(pair.full_snapshot)
    result = call(lambda: pair.other.branch_status(pair.snapshot))
    agree(full, result, pair.cause)


def test_refs_containing(pair: Pair) -> None:
    for name in ("m", "c5", "o1", "s2"):
        oid = pair.history[name]
        full = pair.full.refs_containing(pair.full_snapshot, oid)
        result = call(lambda oid=oid: pair.other.refs_containing(pair.snapshot, oid))
        agree(full, result, pair.cause)


def test_ref_changes(pair: Pair) -> None:
    full = pair.full.ref_changes(pair.full_snapshot, pair.full_snapshot)
    result = call(lambda: pair.other.ref_changes(pair.snapshot, pair.snapshot))
    assert result.changes == ()
    assert result.newly_reachable == ()
    assert result.newly_unreachable == ()
    agree(full, result, pair.cause)


def test_patch(pair: Pair) -> None:
    checked = 0
    for name, oid in pair.history.items():
        if not present(pair.copy, oid):
            continue
        parents = 2 if name == "m" else 1
        for parent in range(1, parents + 1):
            full = pair.full.patch(pair.full_snapshot, oid, parent)
            result = call(
                lambda oid=oid, parent=parent: pair.other.patch(pair.snapshot, oid, parent)
            )
            agree(full, result, pair.cause)
            if result.certainty.completeness is Completeness.PARTIAL:
                assert result.files
                assert all(item.content_missing for item in result.files)
            checked += 1
    assert checked


def test_file_at(pair: Pair) -> None:
    for path in FILES:
        full = pair.full.file_at(pair.full_snapshot, path, "HEAD")
        try:
            result = call(lambda path=path: pair.other.file_at(pair.snapshot, path, "HEAD"))
        except MissingObjectError:
            assert pair.kind != "shallow"
            continue
        agree(full, result, pair.cause)


def test_paths_at(pair: Pair) -> None:
    full = pair.full.paths_at(pair.full_snapshot, "HEAD")
    if pair.kind == "treeless":
        with pytest.raises(MissingObjectError):
            pair.other.paths_at(pair.snapshot, "HEAD")
        return
    assert call(lambda: pair.other.paths_at(pair.snapshot, "HEAD")) == full


def test_blame(pair: Pair) -> None:
    for path in FILES:
        full = pair.full.blame(pair.full_snapshot, path)
        result = call(lambda path=path: pair.other.blame(pair.snapshot, path))
        agree(full, result, pair.cause)
        if result.certainty.completeness is Completeness.UNKNOWN:
            assert result.lines == ()


def test_line_history(pair: Pair) -> None:
    full = pair.full.line_history(pair.full_snapshot, "c.txt", 1, 3)
    result = call(lambda: pair.other.line_history(pair.snapshot, "c.txt", 1, 3))
    agree(full, result, pair.cause)


def test_landed_evidence(pair: Pair) -> None:
    for branch in ("origin/side", "origin/other"):
        full = pair.full.landed_evidence(pair.full_snapshot, branch)
        result = call(lambda branch=branch: pair.other.landed_evidence(pair.snapshot, branch))
        agree(full, result, pair.cause)


def treeless(repo: TestRepo, tmp_path: Path) -> tuple[LocalGitReader, Snapshot, dict[str, str]]:
    history = build_source(repo)
    copy = clone(repo, tmp_path / "treeless", "--filter=tree:0")
    reader = LocalGitReader(copy.path)
    return reader, reader.snapshot(), history


def test_treeless_blame_is_unknown(repo: TestRepo, tmp_path: Path) -> None:
    reader, snapshot, history = treeless(repo, tmp_path)
    result = reader.blame(snapshot, "c.txt", start=1, end=2)
    assert result.certainty.completeness is Completeness.UNKNOWN
    assert result.lines == ()
    assert result.commit == history["m"]
    assert {gap.cause for gap in result.certainty.reasons} == {GapCause.MISSING_OBJECT}


def test_treeless_patch_is_unknown(repo: TestRepo, tmp_path: Path) -> None:
    reader, snapshot, history = treeless(repo, tmp_path)
    result = reader.patch(snapshot, history["c4"])
    assert result.certainty.completeness is Completeness.UNKNOWN
    assert result.files == ()
    assert result.commit == history["c4"]
    assert result.parent == history["c3"]
    assert {gap.cause for gap in result.certainty.reasons} == {GapCause.MISSING_OBJECT}


def test_blobless_patch_lists_missing_content(repo: TestRepo, tmp_path: Path) -> None:
    history = build_source(repo)
    copy = clone(repo, tmp_path / "blobless", "--filter=blob:none")
    reader = LocalGitReader(copy.path)
    snapshot = reader.snapshot()
    result = reader.patch(snapshot, history["c2"])
    assert result.certainty.completeness is Completeness.PARTIAL
    assert result.files and all(item.content_missing for item in result.files)
    renamed = reader.patch(snapshot, history["c4"])
    assert renamed.certainty.completeness is Completeness.PARTIAL
    assert {gap.cause for gap in renamed.certainty.reasons} == {GapCause.MISSING_OBJECT}
    assert renamed.files and all(item.content_missing for item in renamed.files)
    assert WarningCode.RENAME_DETECTION_REDUCED in {w.code for w in renamed.warnings}


def test_blobless_blame_missing_path_raises(repo: TestRepo, tmp_path: Path) -> None:
    build_source(repo)
    copy = clone(repo, tmp_path / "blobless", "--filter=blob:none")
    reader = LocalGitReader(copy.path)
    with pytest.raises(RequestError):
        reader.blame(reader.snapshot(), "nothing.txt")


def test_landed_boundary_with_present_parents(repo: TestRepo, tmp_path: Path) -> None:
    repo.commit_file("base.txt", "base\n", "base")
    repo.git("checkout", "-q", "-b", "feat")
    repo.commit_file("f1.txt", "f1\n", "f1")
    repo.git("branch", "older")
    f2 = repo.commit_file("f2.txt", "f2\n", "f2")
    f3 = repo.commit_file("f3.txt", "f3\n", "f3")
    repo.git("checkout", "-q", "main")
    repo.commit_file("m.txt", "m\n", "m")
    copy = clone(repo, tmp_path / "shallow", "--depth", "2", "--single-branch", "--branch", "feat")
    copy.git(
        "fetch",
        "-q",
        "--depth",
        "10",
        "origin",
        "refs/heads/older:refs/remotes/origin/older",
        "refs/heads/main:refs/remotes/origin/main",
    )
    reader = LocalGitReader(copy.path)
    snapshot = reader.snapshot()
    assert f2 in snapshot.shallow_boundary
    assert copy.git("cat-file", "-t", repo.rev("older")) == "commit"
    result = reader.landed_evidence(snapshot, "feat", "origin/main")
    reasons = {item.commit: item.reason for item in result.not_comparable}
    assert reasons.get(f2) is NotComparableReason.SHALLOW_BOUNDARY
    assert f3 not in reasons
    shallow = [g for g in result.certainty.reasons if g.cause is GapCause.SHALLOW_BOUNDARY]
    assert shallow and f2 in shallow[0].object_ids
    assert result.certainty.completeness is not Completeness.COMPLETE
