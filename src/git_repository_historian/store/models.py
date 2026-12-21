from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Generic, TypeVar

from git_repository_historian.models import ChangeKind, Completeness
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
