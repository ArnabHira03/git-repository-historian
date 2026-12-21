from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Final

from git_repository_historian.analysers.models import (
    Evidence,
    EvidenceLevel,
    Exclusion,
    Note,
    NoteKind,
)
from git_repository_historian.models import Completeness
from git_repository_historian.store.models import Counted, IndexState, ViewState

THIN_BELOW: Final = 5
STRONG_FROM: Final = 30


def evidence_level(commits: int) -> EvidenceLevel:
    if commits < 0:
        raise ValueError("the number of commits cannot be negative")
    if commits < THIN_BELOW:
        return EvidenceLevel.THIN
    if commits < STRONG_FROM:
        return EvidenceLevel.FAIR
    return EvidenceLevel.STRONG


def state_notes(state: IndexState) -> tuple[Note, ...]:
    notes: list[Note] = []
    if state.history.completeness is not Completeness.COMPLETE:
        notes.append(Note(NoteKind.HISTORY_INCOMPLETE))
    if state.outdated is not None:
        notes.append(Note(NoteKind.OUTDATED))
    if state.last_update_failed:
        notes.append(Note(NoteKind.LAST_UPDATE_FAILED))
    return tuple(notes)


def counted_notes(counted: Counted) -> tuple[Note, ...]:
    pairs = (
        (NoteKind.CHANGES_UNKNOWN, counted.changes_unknown),
        (NoteKind.CHANGES_CUT, counted.changes_cut),
        (NoteKind.RENAMES_LIMITED, counted.renames_limited),
        (NoteKind.LINE_COUNTS_MISSING, counted.line_counts_missing),
    )
    return tuple(Note(kind, count) for kind, count in pairs if count)


def build_evidence(
    state: ViewState,
    commits: Iterable[str],
    left_out: Mapping[Exclusion, int] = MappingProxyType({}),
    notes: Iterable[Note] = (),
) -> Evidence:
    distinct = tuple(dict.fromkeys(commits))
    return Evidence(
        commits=distinct,
        level=evidence_level(len(distinct)),
        state=state.index,
        stamp=state.stamp,
        left_out=MappingProxyType({kind: left_out.get(kind, 0) for kind in Exclusion}),
        notes=tuple(dict.fromkeys((*state_notes(state.index), *notes))),
    )
