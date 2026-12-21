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
    RECREATED = "recreated"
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


@dataclass(frozen=True, slots=True)
class Segment:
    path: PathKey
    since_seconds: int | None
    until_seconds: int | None
    since_commit: str | None
    until_commit: str | None

    def holds(self, author_seconds: int) -> bool:
        if self.since_seconds is not None and author_seconds < self.since_seconds:
            return False
        return self.until_seconds is None or author_seconds < self.until_seconds


@dataclass(frozen=True, slots=True)
class Recreated:
    path: PathKey
    deleted_commit: str
    created_commit: str


@dataclass(frozen=True, slots=True)
class FileLineage:
    path: PathKey
    known: bool
    segments: tuple[Segment, ...]
    recreated: tuple[Recreated, ...] = ()
    gone: bool = False
    limited_at: str | None = None

    @property
    def names(self) -> frozenset[PathKey]:
        return frozenset(segment.path for segment in self.segments)

    def holds(self, path: PathKey, author_seconds: int) -> bool:
        return any(
            segment.path == path and segment.holds(author_seconds) for segment in self.segments
        )

    def notes(self) -> tuple[Note, ...]:
        found: list[Note] = []
        if self.recreated:
            found.append(Note(NoteKind.RECREATED, len(self.recreated), self.path))
        if self.gone:
            found.append(Note(NoteKind.PATH_GONE, 0, self.path))
        if self.limited_at is not None:
            found.append(Note(NoteKind.RENAMES_LIMITED, 0, self.path))
        return tuple(found)


@dataclass(frozen=True, slots=True)
class Share:
    weighted: float
    unweighted: float


@dataclass(frozen=True, slots=True)
class Owner:
    person: Person
    commits: Weighted
    commit_share: Share
    added_lines: Weighted
    deleted_lines: Weighted
    line_share: Share
    last_author_seconds: int


@dataclass(frozen=True, slots=True)
class Concentration:
    top: Share
    majority_weighted: int
    majority_unweighted: int


@dataclass(frozen=True, slots=True)
class Ownership:
    path: PathKey | None
    folder: str | None
    owners: tuple[Owner, ...]
    people: int
    commits: Weighted
    lines: Weighted
    files_without_lines: int
    concentration: Concentration | None
    lineage: FileLineage | None
    leads: bool
    evidence: Evidence


@dataclass(frozen=True, slots=True)
class Partner:
    path: PathKey
    shared: Weighted
    commits: Weighted
    partner_given_target: Share
    target_given_partner: Share
    shared_commits: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Partners:
    path: PathKey | None
    folder: str | None
    partners: tuple[Partner, ...]
    found: int
    target_commits: Weighted
    lineage: FileLineage | None
    leads: bool
    evidence: Evidence


@dataclass(frozen=True, slots=True)
class Pair:
    first: PathKey
    second: PathKey
    shared: Weighted
    first_commits: Weighted
    second_commits: Weighted
    second_given_first: Share
    first_given_second: Share
    shared_commits: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Pairs:
    folder: str
    pairs: tuple[Pair, ...]
    found: int
    leads: bool
    evidence: Evidence
