from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from git_repository_historian.store.models import IndexState, PathKey, Stamp


class Analyser(StrEnum):
    OWNERSHIP = "ownership"
    COCHANGE = "cochange"
    LARGE_CHANGE = "large_change"
    RESTRUCTURE = "restructure"
    MODULE_SPLIT = "module_split"
    DEPENDENCY_CHANGE = "dependency_change"
    OWNERSHIP_SHIFT = "ownership_shift"
    REVERT = "revert"
    RELEASE = "release"


class NoiseKind(StrEnum):
    LOCKFILES = "lockfiles"
    FOLDERS = "folders"
    FILES = "files"
    AUTHORS = "authors"


class Exclusion(StrEnum):
    VISIBILITY = "visibility"
    MERGE = "merge"
    IGNORED = "ignored"
    BULK = "bulk"
    NOISE_AUTHOR = "noise_author"
    NO_CHANGES = "no_changes"


class EvidenceLevel(StrEnum):
    THIN = "thin"
    FAIR = "fair"
    STRONG = "strong"


class NoteKind(StrEnum):
    HISTORY_INCOMPLETE = "history_incomplete"
    OUTDATED = "outdated"
    LAST_UPDATE_FAILED = "last_update_failed"
    CHANGES_UNKNOWN = "changes_unknown"
    CHANGES_CUT = "changes_cut"
    RENAMES_LIMITED = "renames_limited"
    LINE_COUNTS_MISSING = "line_counts_missing"
    RENAME_GAP = "rename_gap"
    PATH_GONE = "path_gone"


@dataclass(frozen=True, slots=True)
class Note:
    kind: NoteKind
    count: int = 0
    path: PathKey | None = None


@dataclass(frozen=True, slots=True)
class Person:
    key: str
    name: str | None
    email: str | None
    identities: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Weighted:
    weighted: float
    unweighted: int


@dataclass(frozen=True, slots=True)
class Evidence:
    commits: tuple[str, ...]
    level: EvidenceLevel
    state: IndexState
    stamp: Stamp
    left_out: Mapping[Exclusion, int] = field(default_factory=dict)
    notes: tuple[Note, ...] = ()

    @property
    def complete(self) -> bool:
        return self.state.history_complete
