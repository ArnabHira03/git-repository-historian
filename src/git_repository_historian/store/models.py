from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Generic, TypeVar

from git_repository_historian.models import (
    ChangeKind,
    CommitReferenceKind,
    Completeness,
    LineCountGap,
    RenameDetection,
)
from git_repository_historian.redaction.models import (
    RedactedCertainty,
    RedactedCommit,
    RedactedHeadState,
    RedactedRef,
    RedactedWarning,
    SafeName,
)

T = TypeVar("T")


class Visibility(StrEnum):
    REACHABLE = "reachable"
    UNREACHABLE = "unreachable"
    NOT_VISIBLE = "not_visible"
    GONE = "gone"


class CodeStatus(StrEnum):
    WAITING = "waiting"
    INDEXED = "indexed"
    MERGE = "merge"
    CONTENT_MISSING = "content_missing"
    LIMIT_REACHED = "limit_reached"
    WITHHELD = "withheld"


class CodeSide(StrEnum):
    ADDED = "added"
    DELETED = "deleted"
    BOTH = "both"


class Outdated(StrEnum):
    BUSY = "busy"
    UPDATE_FAILED = "update_failed"


class Note(StrEnum):
    RULES_CHANGED = "rules_changed"
    KEY_MISSING = "key_missing"
    INDEX_DAMAGED = "index_damaged"
    TABLES_CHANGED = "tables_changed"
    DIFFERENT_REPOSITORY = "different_repository"
    COMMITS_LOST = "commits_lost"
    CODE_STOPPED = "code_stopped"
    CODE_INTERRUPTED = "code_interrupted"


class Stage(StrEnum):
    WAITING = "waiting"
    COMMITS = "commits"
    CODE = "code"


@dataclass(frozen=True, slots=True)
class Coverage:
    commits: int
    gone: int
    code: Mapping[CodeStatus, int]

    @property
    def not_fully_searched(self) -> int:
        return self.commits - self.code[CodeStatus.INDEXED]


@dataclass(frozen=True, slots=True)
class IndexState:
    snapshot_time: datetime
    checked_time: datetime
    history: RedactedCertainty
    warnings: tuple[RedactedWarning, ...]
    coverage: Coverage
    outdated: Outdated | None = None
    last_update_failed: bool = False

    @property
    def history_complete(self) -> bool:
        return self.history.completeness is Completeness.COMPLETE and self.outdated is None

    @property
    def code_complete(self) -> bool:
        return self.history_complete and self.coverage.not_fully_searched == 0


@dataclass(frozen=True, slots=True)
class Stamp:
    database: str
    revision: int


@dataclass(frozen=True, slots=True)
class ViewState:
    index: IndexState
    stamp: Stamp


@dataclass(frozen=True, slots=True)
class PathKey:
    text: str | None
    fingerprint: str | None = None

    def __post_init__(self) -> None:
        if self.text is None and self.fingerprint is None:
            raise ValueError("a path key needs a text or a fingerprint")

    @property
    def hidden(self) -> bool:
        return self.text is None


@dataclass(frozen=True, slots=True)
class Identity:
    key: int
    name: str | None
    email: str | None


@dataclass(frozen=True, slots=True)
class Selection:
    paths: frozenset[PathKey] = frozenset()
    folders: frozenset[str] = frozenset()
    since: datetime | None = None
    until: datetime | None = None
    visibility: frozenset[Visibility] = frozenset({Visibility.REACHABLE})
    merges: bool = False
    leave_out_commits: frozenset[str] = frozenset()
    leave_out_authors: frozenset[int] = frozenset()
    leave_out_paths: frozenset[PathKey] = frozenset()

    @property
    def whole(self) -> bool:
        return not self.paths and not self.folders


@dataclass(frozen=True, slots=True)
class ChangeRow:
    kind: ChangeKind
    old_path: PathKey | None
    new_path: PathKey | None
    score: int | None
    added_lines: int | None
    deleted_lines: int | None
    line_counts_missing: LineCountGap | None


@dataclass(frozen=True, slots=True)
class CommitChanges:
    commit: str
    author: int
    author_seconds: int
    committer_seconds: int
    merge: bool
    visibility: Visibility
    changes: tuple[ChangeRow, ...]
    changes_total: int | None
    changes_cut: bool
    changes_unknown: bool
    rename_detection: RenameDetection


@dataclass(frozen=True, slots=True)
class LineageRow:
    commit: str
    author_seconds: int
    visibility: Visibility
    kind: ChangeKind
    old_path: PathKey | None
    new_path: PathKey | None
    rename_detection: RenameDetection


@dataclass(frozen=True, slots=True)
class CommitSize:
    commit: str
    author: int
    author_seconds: int
    files: int
    lines: int
    files_without_lines: int
    changes_cut: bool


@dataclass(frozen=True, slots=True)
class AreaCommit:
    commit: str
    author: int
    author_seconds: int
    files: int
    added_lines: int
    deleted_lines: int
    files_without_lines: int


@dataclass(frozen=True, slots=True)
class Reference:
    commit: str
    author_seconds: int
    kind: CommitReferenceKind
    target: str
    available: bool | None
    target_visibility: Visibility | None
    target_author_seconds: int | None


@dataclass(frozen=True, slots=True)
class TagRow:
    name: str | None
    fingerprint: str | None
    commit: str | None
    visibility: Visibility | None
    committer_seconds: int | None


class LeftOut(StrEnum):
    VISIBILITY = "visibility"
    MERGE = "merge"
    COMMIT = "commit"
    AUTHOR = "author"
    NO_CHANGES = "no_changes"


@dataclass(frozen=True, slots=True)
class Counted:
    commits: int
    left_out: Mapping[LeftOut, int]
    changes_unknown: int
    changes_cut: int
    renames_limited: int
    line_counts_missing: int


@dataclass(frozen=True, slots=True)
class StoredCommit:
    commit: RedactedCommit
    visibility: Visibility
    code_status: CodeStatus
    code_certainty: RedactedCertainty | None
    redacted_again: bool


@dataclass(frozen=True, slots=True)
class CommitMatch:
    commit: str
    visibility: Visibility


@dataclass(frozen=True, slots=True)
class Search:
    text: str
    phrase: bool = False
    prefix: bool = False
    any_word: bool = False


class SearchOrder(StrEnum):
    RELEVANCE = "relevance"
    OLDEST = "oldest"
    NEWEST = "newest"


@dataclass(frozen=True, slots=True)
class FileMatch:
    commit: str
    visibility: Visibility
    old_path: PathKey | None
    new_path: PathKey | None


@dataclass(frozen=True, slots=True)
class Ranked(Generic[T]):
    items: tuple[T, ...]
    cut: bool


@dataclass(frozen=True, slots=True)
class PathMatch:
    commit: str
    visibility: Visibility
    kind: ChangeKind
    old_path: SafeName | None
    new_path: SafeName | None


@dataclass(frozen=True, slots=True)
class CodeMatch:
    commit: str
    visibility: Visibility
    old_path: SafeName | None
    new_path: SafeName | None


@dataclass(frozen=True, slots=True)
class Cursor:
    seconds: int
    row: int
    position: int = 0


@dataclass(frozen=True, slots=True)
class Page(Generic[T]):
    items: tuple[T, ...]
    following: Cursor | None
    state: IndexState


@dataclass(frozen=True, slots=True)
class CommitsFound:
    commits: tuple[StoredCommit, ...]
    missing: tuple[str, ...]
    state: IndexState


@dataclass(frozen=True, slots=True)
class RefsFound:
    head: RedactedHeadState
    refs: tuple[RedactedRef, ...]
    state: IndexState


@dataclass(frozen=True, slots=True)
class Relatives:
    commit: str
    stored: bool
    parents: tuple[str, ...]
    children: tuple[str, ...]
    state: IndexState


@dataclass(frozen=True, slots=True)
class IndexStatus:
    folder: Path
    size: int
    state: IndexState
    needs_rebuild: bool
