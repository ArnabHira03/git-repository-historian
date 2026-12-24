from __future__ import annotations

from dataclasses import InitVar, dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final

from git_repository_historian.models import (
    ChangeBase,
    ChangeKind,
    CommitReading,
    CommitReference,
    Completeness,
    FullReadReason,
    GapCause,
    LimitKind,
    LineCountGap,
    ObjectFormat,
    ObjectType,
    PatchLineKind,
    PatchSkip,
    Reachability,
    RefChangeKind,
    RefKind,
    RenameDetection,
    WarningCode,
)
from git_repository_historian.redaction.errors import (
    DirectConstructionError,
    ExternalLevelUnavailableError,
)

MARKER: Final = "[REDACTED]"


def contains_marker(text: str) -> bool:
    return MARKER in text


class Category(StrEnum):
    PRIVATE_KEY = "private_key"
    TOKEN = "token"
    PASSWORD = "password"
    ENVIRONMENT_VALUE = "environment_value"
    USER_PATTERN = "user_pattern"
    UNFINISHED_TEXT = "unfinished_text"
    EMAIL = "email"
    PHONE_NUMBER = "phone_number"
    CARD_NUMBER = "card_number"
    INTERNAL_HOST = "internal_host"
    IP_ADDRESS = "ip_address"


class WithholdReason(StrEnum):
    KEY_FILE = "key_file"
    CREDENTIAL_CONTAINER = "credential_container"
    POSSIBLE_KEY_FILE = "possible_key_file"
    UNREADABLE_ENVIRONMENT_FILE = "unreadable_environment_file"
    RULE_FAILED = "rule_failed"
    SIZE_LIMIT = "size_limit"
    TIME_LIMIT = "time_limit"
    SECRET_REMAINED = "secret_remained"

    @property
    def is_failure(self) -> bool:
        return self in _FAILURES


_FAILURES: Final = frozenset(
    {
        WithholdReason.RULE_FAILED,
        WithholdReason.SIZE_LIMIT,
        WithholdReason.TIME_LIMIT,
        WithholdReason.SECRET_REMAINED,
    }
)


class LookupFailureReason(StrEnum):
    COMMIT_MISSING = "commit_missing"
    FOLDER_DATA_MISSING = "folder_data_missing"
    LIMIT_REACHED = "limit_reached"
    NO_MATCH = "no_match"


class IdentifierType(StrEnum):
    PATH = "path"
    BRANCH = "branch"
    REMOTE_BRANCH = "remote_branch"
    TAG = "tag"
    OTHER_REF = "other_ref"


@dataclass(frozen=True, slots=True)
class Removal:
    category: Category
    detector: str
    field: str
    count: int

    def __post_init__(self) -> None:
        if self.count < 1:
            raise ValueError("Removal.count must be at least 1")


@dataclass(frozen=True, slots=True)
class RedactionGap:
    reason: WithholdReason
    field: str
    count: int

    def __post_init__(self) -> None:
        if not self.reason.is_failure:
            raise ValueError("RedactionGap.reason must be a failure")
        if self.count < 1:
            raise ValueError("RedactionGap.count must be at least 1")


SEAL: Final = object()


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalRecord:
    seal: InitVar[object]

    def __post_init__(self, seal: object) -> None:
        if seal is not SEAL:
            raise DirectConstructionError


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedText(LocalRecord):
    text: str
    removals: tuple[Removal, ...] = ()
    untrusted_instructions: bool = False
    altered: bool = False
    truncation: RedactedLimit | None = None
    original_size: int | None = None
    withheld: WithholdReason | None = None

    def __post_init__(self, seal: object) -> None:
        LocalRecord.__post_init__(self, seal)
        if self.withheld is not None and self.text != MARKER:
            raise ValueError("withheld text must be the marker")


@dataclass(frozen=True, slots=True, kw_only=True)
class SafeName(LocalRecord):
    identifier: IdentifierType
    text: str
    fingerprint: str | None = None
    removals: tuple[Removal, ...] = ()
    untrusted_instructions: bool = False
    altered: bool = False
    withheld: WithholdReason | None = None

    def __post_init__(self, seal: object) -> None:
        LocalRecord.__post_init__(self, seal)
        if self.fingerprint is None and (self.hidden or self.altered):
            raise ValueError("a hidden or altered name needs a fingerprint")
        if self.fingerprint is not None and not (self.hidden or self.altered):
            raise ValueError("a name with a fingerprint must be the marker or altered")
        if not self.hidden and (self.removals or self.withheld is not None):
            raise ValueError("a name with removals must be the marker")

    @property
    def hidden(self) -> bool:
        return self.text == MARKER


@dataclass(frozen=True, slots=True, kw_only=True)
class LookupFailure:
    reason: LookupFailureReason
    names: tuple[SafeName, ...]
    object_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedLimit(LocalRecord):
    kind: LimitKind
    value: int | float
    affected: RedactedText


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedGap(LocalRecord):
    cause: GapCause
    affected: RedactedText
    object_ids: tuple[str, ...] = ()
    limit: RedactedLimit | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedCertainty(LocalRecord):
    completeness: Completeness
    reasons: tuple[RedactedGap, ...] = ()
    redaction_gaps: tuple[RedactionGap, ...] = ()

    def __post_init__(self, seal: object) -> None:
        LocalRecord.__post_init__(self, seal)
        if self.redaction_gaps and self.completeness is Completeness.COMPLETE:
            raise ValueError("a result with redaction gaps cannot be complete")


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedWarning(LocalRecord):
    code: WarningCode
    message: RedactedText
    object_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedRefPosition(LocalRecord):
    name: SafeName
    kind: RefKind
    target: str | None
    symbolic_target: SafeName | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedHeadState(LocalRecord):
    sha: str | None
    symbolic_target: SafeName | None
    detached: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedSnapshot(LocalRecord):
    policy_version: str
    object_format: ObjectFormat
    head: RedactedHeadState
    refs: tuple[RedactedRefPosition, ...]
    shallow_boundary: tuple[str, ...]
    mailmap_blob: str | None
    certainty: RedactedCertainty
    warnings: tuple[RedactedWarning, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedRef(LocalRecord):
    name: SafeName
    kind: RefKind
    target: str | None
    target_type: ObjectType | None
    peeled_commit: str | None
    tag_message: RedactedText | None = None
    symbolic_target: SafeName | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedRefsResult(LocalRecord):
    policy_version: str
    head: RedactedHeadState
    refs: tuple[RedactedRef, ...]
    certainty: RedactedCertainty
    warnings: tuple[RedactedWarning, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedIdentity(LocalRecord):
    name: RedactedText
    email: RedactedText
    altered: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedPerson(LocalRecord):
    raw: RedactedIdentity
    mapped: RedactedIdentity
    when: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedFileChange(LocalRecord):
    kind: ChangeKind
    old_path: SafeName | None
    new_path: SafeName | None
    old_mode: str | None = None
    new_mode: str | None = None
    old_object: str | None = None
    new_object: str | None = None
    score: int | None = None
    added_lines: int | None = None
    deleted_lines: int | None = None
    line_counts_missing: LineCountGap | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedCommit(LocalRecord):
    policy_version: str
    sha: str
    tree: str | None
    parents: tuple[str, ...]
    author: RedactedPerson
    committer: RedactedPerson
    message: RedactedText
    changes: tuple[RedactedFileChange, ...] = ()
    changes_base: ChangeBase = ChangeBase.PARENT
    changes_unknown: bool = False
    changes_total: int | None = None
    changes_truncation: RedactedLimit | None = None
    rename_detection: RenameDetection = RenameDetection.FULL
    missing_parents: tuple[str, ...] = ()
    references: tuple[CommitReference, ...] = ()
    gaps: tuple[RedactedGap, ...] = ()
    warnings: tuple[RedactedWarning, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedStreamSummary(LocalRecord):
    policy_version: str
    delivered: int
    last_delivered: str | None
    certainty: RedactedCertainty
    warnings: tuple[RedactedWarning, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedRefChange(LocalRecord):
    name: SafeName
    kind: RefKind
    change: RefChangeKind
    old_target: str | None
    new_target: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedHeadChange(LocalRecord):
    old: RedactedHeadState
    new: RedactedHeadState


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedRefChanges(LocalRecord):
    policy_version: str
    changes: tuple[RedactedRefChange, ...]
    head_change: RedactedHeadChange | None
    newly_reachable: tuple[str, ...]
    newly_unreachable: tuple[str, ...]
    full_read_required: FullReadReason | None
    mailmap_changed: bool
    certainty: RedactedCertainty
    warnings: tuple[RedactedWarning, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedPatchLine(LocalRecord):
    kind: PatchLineKind
    content: RedactedText
    old_number: int | None
    new_number: int | None


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedHunk(LocalRecord):
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    section: RedactedText
    lines: tuple[RedactedPatchLine, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedFilePatch(LocalRecord):
    change: RedactedFileChange
    binary: bool
    hunks: tuple[RedactedHunk, ...]
    truncation: RedactedLimit | None = None
    content_missing: bool = False
    too_large: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedPatchResult(LocalRecord):
    policy_version: str
    commit: str
    parent: str | None
    parent_number: int
    files: tuple[RedactedFilePatch, ...]
    certainty: RedactedCertainty
    truncation: RedactedLimit | None = None
    warnings: tuple[RedactedWarning, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedPatchEntry(LocalRecord):
    policy_version: str
    commit: str
    result: RedactedPatchResult | None
    skipped: PatchSkip | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedCommitText(LocalRecord):
    author: RedactedPerson
    message: RedactedText


@dataclass(frozen=True, slots=True, kw_only=True)
class RedactedChosenCommit(LocalRecord):
    policy_version: str
    sha: str
    reading: CommitReading
    text: RedactedCommitText | None = None
    reachability: Reachability | None = None
    gap: RedactedGap | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ExternalRecord:
    def __post_init__(self) -> None:
        raise ExternalLevelUnavailableError


@dataclass(frozen=True, slots=True, kw_only=True)
class ExternalText(ExternalRecord):
    text: str
    removals: tuple[Removal, ...] = ()
    untrusted_instructions: bool = False
    altered: bool = False
    truncated: bool = False
    withheld: WithholdReason | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ExternalPerson(ExternalRecord):
    alias: str
    when: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class ExternalFileChange(ExternalRecord):
    kind: ChangeKind
    old_path: ExternalText | None
    new_path: ExternalText | None
    added_lines: int | None = None
    deleted_lines: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ExternalCommit(ExternalRecord):
    policy_version: str
    sha: str
    parents: tuple[str, ...]
    author: ExternalPerson
    committer: ExternalPerson
    message: ExternalText
    changes: tuple[ExternalFileChange, ...] = ()
