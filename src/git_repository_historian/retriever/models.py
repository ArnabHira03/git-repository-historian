from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from git_repository_historian.analysers.models import (
    Events,
    Ownership,
    OwnershipBasis,
    Pairs,
    Partners,
)
from git_repository_historian.analysers.models import Note as HistoryNote
from git_repository_historian.redaction.models import RedactedFileChange, RedactedHunk
from git_repository_historian.store.models import IndexState, PathKey, Stamp, StoredCommit


class Intent(StrEnum):
    WHY_EXISTS = "why_exists"
    WHEN_CHANGED = "when_changed"
    EVOLUTION = "evolution"
    CHANGES_TOGETHER = "changes_together"
    OWNERSHIP = "ownership"


class Supplied(StrEnum):
    PATH = "path"
    SINCE = "since"
    UNTIL = "until"


class TargetKind(StrEnum):
    FILE = "file"
    FOLDER = "folder"
    NAME = "name"
    TOPIC = "topic"


class MatchKind(StrEnum):
    EXACT_PATH = "exact_path"
    EXACT_FOLDER = "exact_folder"
    PATH_ENDING = "path_ending"
    CODE_NAME = "code_name"
    TOPIC_FOLDER = "topic_folder"
    TOPIC = "topic"


class Family(StrEnum):
    MESSAGE = "message"
    CONTENT = "content"
    STRUCTURE = "structure"
    PARTNERS = "partners"


class Verification(StrEnum):
    NOT_READ = "not_read"
    VERIFIED = "verified"
    UNREADABLE = "unreadable"


class Move(StrEnum):
    UP = "up"
    SAME = "same"
    DOWN = "down"


class RequirementKind(StrEnum):
    INTRODUCTION = "introduction"
    REASON = "reason"
    TOP_EVENTS = "top_events"
    STRUCTURE_EVENTS = "structure_events"
    SHARED_COMMITS = "shared_commits"
    OWNERSHIP_RESULT = "ownership_result"


class RequirementStatus(StrEnum):
    MET = "met"
    NOT_MET = "not_met"
    UNKNOWN = "unknown"


class Outcome(StrEnum):
    RETRIEVED = "retrieved"
    NOT_FOUND = "not_found"
    TARGET_NEEDED = "target_needed"


class StopReason(StrEnum):
    REQUIREMENTS_MET = "requirements_met"
    CANDIDATES_RAN_OUT = "candidates_ran_out"
    COMMIT_LIMIT = "commit_limit"
    TIME_LIMIT = "time_limit"


class NoteKind(StrEnum):
    POLICY_CHANGED = "policy_changed"
    SEARCH_CUT = "search_cut"
    MERGE_CODE_NOT_SEARCHED = "merge_code_not_searched"
    WHOLE_FILE = "whole_file"
    NO_TOPIC_FILES = "no_topic_files"
    NAME_NOT_FOUND = "name_not_found"
    RENAMED = "renamed"


@dataclass(frozen=True, slots=True)
class QuestionPlan:
    intents: tuple[Intent, ...]
    assumed: bool = False
    paths: tuple[str, ...] = ()
    names: tuple[str, ...] = ()
    phrases: tuple[str, ...] = ()
    commits: tuple[str, ...] = ()
    words: tuple[str, ...] = ()
    since: datetime | None = None
    until: datetime | None = None
    supplied: frozenset[Supplied] = frozenset()
    basis: OwnershipBasis = OwnershipBasis.WEIGHTED
    whole: bool = False
    introduction: bool = False


class Interpreter(Protocol):
    def __call__(self, question: str, /) -> QuestionPlan: ...


@dataclass(frozen=True, slots=True)
class Target:
    kind: TargetKind
    text: str | None = None
    path: PathKey | None = None

    def __post_init__(self) -> None:
        is_file = self.kind is TargetKind.FILE
        if is_file is not (self.path is not None) or is_file is not (self.text is None):
            raise ValueError("a file target needs only a path, any other target needs only a text")


@dataclass(frozen=True, slots=True)
class Candidate:
    target: Target
    match: MatchKind
    matches: int


@dataclass(frozen=True, slots=True)
class NotFound:
    asked: tuple[str, ...] = field(repr=False)
    similar: tuple[PathKey, ...]
    commits_searched: int


@dataclass(frozen=True, slots=True)
class KeptFile:
    change: RedactedFileChange
    hunks: tuple[RedactedHunk, ...]


@dataclass(frozen=True, slots=True)
class KeptPatch:
    files: tuple[KeptFile, ...]
    other_files: int
    complete: bool = True


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    stored: StoredCommit
    targets: tuple[Target, ...]
    positions: Mapping[Family, int]
    score: float
    required: bool
    verification: Verification = Verification.NOT_READ
    unreadable: str | None = None
    move: Move | None = None
    patch: KeptPatch | None = None
    strength: float = 0.0

    def __post_init__(self) -> None:
        verified = self.verification is Verification.VERIFIED
        if verified is not (self.patch is not None):
            raise ValueError("a patch is kept exactly when the commit is verified")
        if (self.verification is Verification.UNREADABLE) is not (self.unreadable is not None):
            raise ValueError("a reason is given exactly when the commit is unreadable")
        if self.move is not None and self.verification is Verification.NOT_READ:
            raise ValueError("a commit that was not read cannot be moved")
        if self.required and self.move is Move.DOWN:
            raise ValueError("a required commit is never moved down")


@dataclass(frozen=True, slots=True)
class Lead:
    stored: StoredCommit
    targets: tuple[Target, ...]
    missing_from_git: bool = False


@dataclass(frozen=True, slots=True)
class Representative:
    path: PathKey
    code_commits: int
    topic_commits: int
    path_match: bool


@dataclass(frozen=True, slots=True)
class Findings:
    target: Target | None
    representative: Representative | None = None
    ownership: Ownership | None = None
    partners: Partners | None = None
    pairs: Pairs | None = None
    events: Events | None = None


@dataclass(frozen=True, slots=True)
class Expected:
    intent: Intent
    kind: RequirementKind
    target: Target | None = None
    file: PathKey | None = None
    groups: tuple[tuple[str, ...], ...] = ()
    each: int = 1
    required: tuple[str, ...] = ()
    asked: int = 1
    possible: bool = True


@dataclass(frozen=True, slots=True)
class Requirement:
    intent: Intent
    kind: RequirementKind
    status: RequirementStatus
    target: Target | None = None
    needed: int = 1
    available: int = 0
    found: int = 0
    file: PathKey | None = None
    commits: tuple[str, ...] = ()
    reason_words: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Note:
    kind: NoteKind
    count: int = 0
    target: Target | None = None
    asked: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class Retrieval:
    question: str = field(repr=False)
    outcome: Outcome
    plan: QuestionPlan = field(repr=False)
    state: IndexState
    stamp: Stamp
    repository_id: str
    policy_version: str
    searched: tuple[Candidate, ...] = ()
    not_searched: tuple[Candidate, ...] = ()
    items: tuple[EvidenceItem, ...] = ()
    leads: tuple[Lead, ...] = ()
    findings: tuple[Findings, ...] = ()
    requirements: tuple[Requirement, ...] = ()
    stop: StopReason | None = None
    commits_read: int = 0
    not_found: NotFound | None = None
    history_notes: tuple[HistoryNote, ...] = ()
    notes: tuple[Note, ...] = ()

    def __post_init__(self) -> None:
        if (self.outcome is Outcome.RETRIEVED) is not (self.stop is not None):
            raise ValueError("a stop reason is given exactly when evidence was retrieved")
        if (self.outcome is Outcome.NOT_FOUND) is not (self.not_found is not None):
            raise ValueError("not found details are given exactly when nothing was found")
