from __future__ import annotations

import dataclasses
from pathlib import Path
from types import MappingProxyType

import pytest

from git_repository_historian.analysers.evidence import (
    build_evidence,
    counted_notes,
    evidence_level,
    state_notes,
)
from git_repository_historian.analysers.models import (
    EvidenceLevel,
    Exclusion,
    Note,
    NoteKind,
)
from git_repository_historian.models import Completeness
from git_repository_historian.store.models import Counted, IndexState, Outdated, ViewState
from tests.conftest import TestRepo
from tests.store.conftest import Store


def view_state(store: Store) -> ViewState:
    with store.open() as index, index.read_view() as view:
        return view.state()


@pytest.mark.parametrize(
    ("commits", "level"),
    [
        (0, EvidenceLevel.THIN),
        (4, EvidenceLevel.THIN),
        (5, EvidenceLevel.FAIR),
        (29, EvidenceLevel.FAIR),
        (30, EvidenceLevel.STRONG),
    ],
)
def test_evidence_level_boundaries(commits: int, level: EvidenceLevel) -> None:
    assert evidence_level(commits) is level


def test_negative_commits_are_rejected() -> None:
    with pytest.raises(ValueError):
        evidence_level(-1)


def test_state_notes(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a.txt", "one\n")
    state: IndexState = view_state(store).index
    assert state.history_complete
    assert state_notes(state) == ()
    assert state_notes(dataclasses.replace(state, outdated=Outdated.BUSY)) == (
        Note(NoteKind.OUTDATED),
    )
    assert state_notes(dataclasses.replace(state, last_update_failed=True)) == (
        Note(NoteKind.LAST_UPDATE_FAILED),
    )
    both = dataclasses.replace(state, outdated=Outdated.UPDATE_FAILED, last_update_failed=True)
    assert state_notes(both) == (Note(NoteKind.OUTDATED), Note(NoteKind.LAST_UPDATE_FAILED))


def test_state_notes_for_a_shallow_clone(repo: TestRepo, store: Store, tmp_path: Path) -> None:
    for number in range(3):
        repo.commit_file("a.txt", f"word{number}\n")
    destination = tmp_path / "copy"
    repo.git_bytes("clone", "-q", "--depth", "1", f"file://{repo.path}", str(destination))
    copy = Store(TestRepo(destination, repo.env), store.options)
    state = view_state(copy).index
    assert state.history.completeness is Completeness.PARTIAL
    assert state_notes(state) == (Note(NoteKind.HISTORY_INCOMPLETE),)
    failed = dataclasses.replace(state, outdated=Outdated.BUSY, last_update_failed=True)
    assert state_notes(failed) == (
        Note(NoteKind.HISTORY_INCOMPLETE),
        Note(NoteKind.OUTDATED),
        Note(NoteKind.LAST_UPDATE_FAILED),
    )


def test_counted_notes() -> None:
    empty = Counted(1, {}, 0, 0, 0, 0)
    assert counted_notes(empty) == ()
    counted = Counted(
        commits=9,
        left_out={},
        changes_unknown=2,
        changes_cut=0,
        renames_limited=3,
        line_counts_missing=4,
    )
    assert counted_notes(counted) == (
        Note(NoteKind.CHANGES_UNKNOWN, 2),
        Note(NoteKind.RENAMES_LIMITED, 3),
        Note(NoteKind.LINE_COUNTS_MISSING, 4),
    )
    assert counted_notes(dataclasses.replace(empty, changes_cut=1)) == (
        Note(NoteKind.CHANGES_CUT, 1),
    )


def test_build_evidence(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a.txt", "one\n")
    store.update()
    state = view_state(store)
    assert state.stamp.database == store.database.stem
    assert state.stamp.revision > 0
    commits = ["c", "a", "c", "b", "a", "d", "e"]
    extra = (
        Note(NoteKind.CHANGES_CUT, 2),
        Note(NoteKind.CHANGES_CUT, 2),
        Note(NoteKind.RENAME_GAP),
    )
    evidence = build_evidence(state, commits, {Exclusion.MERGE: 3}, extra)
    assert evidence.commits == ("c", "a", "b", "d", "e")
    assert evidence.level is EvidenceLevel.FAIR
    assert evidence.state == state.index
    assert evidence.stamp == state.stamp
    assert dict(evidence.left_out) == {
        kind: 3 if kind is Exclusion.MERGE else 0 for kind in Exclusion
    }
    assert isinstance(evidence.left_out, MappingProxyType)
    assert evidence.notes == (Note(NoteKind.CHANGES_CUT, 2), Note(NoteKind.RENAME_GAP))
    assert evidence.complete


def test_build_evidence_defaults_and_state_notes(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a.txt", "one\n")
    state = view_state(store)
    outdated = dataclasses.replace(
        state, index=dataclasses.replace(state.index, outdated=Outdated.BUSY)
    )
    evidence = build_evidence(
        outdated, [], notes=[Note(NoteKind.OUTDATED), Note(NoteKind.PATH_GONE)]
    )
    assert evidence.commits == ()
    assert evidence.level is EvidenceLevel.THIN
    assert set(evidence.left_out.values()) == {0}
    assert set(evidence.left_out) == set(Exclusion)
    assert evidence.notes == (Note(NoteKind.OUTDATED), Note(NoteKind.PATH_GONE))
    assert not evidence.complete
