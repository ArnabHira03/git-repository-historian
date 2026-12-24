from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final


class Completeness(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNKNOWN = "unknown"


class GapCause(StrEnum):
    SHALLOW_BOUNDARY = "shallow_boundary"
    MISSING_OBJECT = "missing_object"
    DAMAGED_OBJECT = "damaged_object"
    LIMIT_REACHED = "limit_reached"
    BRANCHES_NOT_FETCHED = "branches_not_fetched"
    CONTINUES_IN_OTHER_FILE = "continues_in_other_file"
    NO_SINGLE_MERGE_BASE = "no_single_merge_base"


class LimitKind(StrEnum):
    COMMAND_TIME = "command_time"
    SEMANTIC_BLAME_TIME = "semantic_blame_time"
    BULK_TIME = "bulk_time"
    GIT_MEMORY = "git_memory"
    DIFF_FILE_SIZE = "diff_file_size"
    CONTENT_FILE_SIZE = "content_file_size"
    PATCH_FILE_SIZE = "patch_file_size"
    PATCH_REQUEST_SIZE = "patch_request_size"
    PATCH_REQUEST_LINES = "patch_request_lines"
    BLAME_LINES = "blame_lines"
    MESSAGE_SIZE = "message_size"
    CHANGED_FILES = "changed_files"
    RENAME_DETECTION = "rename_detection"
    COMMAND_OUTPUT = "command_output"
    SMALL_FILE_SIZE = "small_file_size"
    COMMIT_PATHS = "commit_paths"
    CANDIDATE_PATHS = "candidate_paths"
    ERROR_OUTPUT = "error_output"
    PROCESS_SLOTS = "process_slots"


class ObjectFormat(StrEnum):
    SHA1 = "sha1"
    SHA256 = "sha256"

    @property
    def hex_length(self) -> int:
        return 40 if self is ObjectFormat.SHA1 else 64


@dataclass(frozen=True, slots=True)
class LimitRecord:
    kind: LimitKind
    value: int | float
    affected: str


@dataclass(frozen=True, slots=True)
class Gap:
    cause: GapCause
    affected: str
    object_ids: tuple[str, ...] = ()
    limit: LimitRecord | None = None


@dataclass(frozen=True, slots=True)
class Certainty:
    completeness: Completeness
    reasons: tuple[Gap, ...] = ()


COMPLETE = Certainty(Completeness.COMPLETE)


class WarningCode(StrEnum):
    TEXT_DECODED_WITH_REPLACEMENT = "text_decoded_with_replacement"
    TRUNCATED = "truncated"
    BASELINE_FALLBACK_HEAD = "baseline_fallback_head"
    BASELINE_AMBIGUOUS_REMOTE = "baseline_ambiguous_remote"
    BASELINE_POSSIBLY_OUTDATED = "baseline_possibly_outdated"
    REPLACE_REFS_PRESENT = "replace_refs_present"
    GRAFTS_PRESENT = "grafts_present"
    MAILMAP_IGNORED = "mailmap_ignored"
    BLAME_IGNORE_REVS_IGNORED = "blame_ignore_revs_ignored"
    UNREADABLE_REF_TARGET = "unreadable_ref_target"
    RENAME_DETECTION_REDUCED = "rename_detection_reduced"
    GIT_MARKS_UNSUPPORTED = "git_marks_unsupported"
    SHALLOW_CLONE = "shallow_clone"
    PARTIAL_CLONE = "partial_clone"
    SINGLE_BRANCH_CLONE = "single_branch_clone"
    SINGLE_BRANCH_UNKNOWN = "single_branch_unknown"
    REFERENCED_COMMIT_NOT_AVAILABLE = "referenced_commit_not_available"
    BLAME_IGNORE_REVS_FILE_PRESENT = "blame_ignore_revs_file_present"
    BLAME_SEMANTIC_FALLBACK = "blame_semantic_fallback"
    CONTENT_MISSING = "content_missing"
    MAILMAP_CHANGED = "mailmap_changed"
    CHECKS_SKIPPED_BUSY = "checks_skipped_busy"
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class ReaderWarning:
    code: WarningCode
    message: str
    object_id: str | None = None


@dataclass(frozen=True, slots=True)
class RefusedReference:
    kind: str
    source: str
    destination: str


def decode_text(raw: bytes) -> tuple[str, bool]:
    try:
        return raw.decode("utf-8"), False
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace"), True


def original_bytes(text: str, raw: bytes | None) -> bytes:
    return text.encode("utf-8") if raw is None else raw


@dataclass(frozen=True, slots=True)
class RepoPath:
    raw: bytes
    text: str
    altered: bool = False

    @classmethod
    def from_bytes(cls, raw: bytes) -> RepoPath:
        text, altered = decode_text(raw)
        return cls(raw, text, altered)

    @classmethod
    def from_str(cls, text: str) -> RepoPath:
        return cls(text.encode("utf-8"), text, False)


@dataclass(frozen=True, slots=True)
class Message:
    text: str
    altered: bool = False
    truncation: LimitRecord | None = None
    original_size: int | None = None

    @property
    def truncated(self) -> bool:
        return self.truncation is not None


class ObjectType(StrEnum):
    COMMIT = "commit"
    TREE = "tree"
    BLOB = "blob"
    TAG = "tag"


class ContainsAnswer(StrEnum):
    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class CloneState:
    bare: bool
    shallow: bool
    partial: bool
    single_branch: bool | None
    empty: bool


@dataclass(frozen=True, slots=True)
class InspectResult:
    git_version: tuple[int, int, int]
    object_format: ObjectFormat
    state: CloneState
    gaps: tuple[Gap, ...]
    warnings: tuple[ReaderWarning, ...]
    certainty: Certainty


class RefKind(StrEnum):
    HEAD = "head"
    BRANCH = "branch"
    REMOTE_BRANCH = "remote_branch"
    TAG = "tag"


@dataclass(frozen=True, slots=True)
class RefPosition:
    name: str
    kind: RefKind
    target: str | None
    symbolic_target: str | None = None
    name_raw: bytes | None = None
    symbolic_target_raw: bytes | None = None

    @property
    def name_bytes(self) -> bytes:
        return original_bytes(self.name, self.name_raw)


@dataclass(frozen=True, slots=True)
class HeadState:
    sha: str | None
    symbolic_target: str | None
    detached: bool
    symbolic_target_raw: bytes | None = None


@dataclass(frozen=True, slots=True)
class Snapshot:
    object_format: ObjectFormat
    head: HeadState
    refs: tuple[RefPosition, ...]
    shallow_boundary: tuple[str, ...]
    mailmap_blob: str | None
    certainty: Certainty = COMPLETE
    warnings: tuple[ReaderWarning, ...] = ()


@dataclass(frozen=True, slots=True)
class Ref:
    name: str
    kind: RefKind
    target: str | None
    target_type: ObjectType | None
    peeled_commit: str | None
    tag_message: Message | None = None
    symbolic_target: str | None = None
    name_raw: bytes | None = None
    symbolic_target_raw: bytes | None = None

    @property
    def name_bytes(self) -> bytes:
        return original_bytes(self.name, self.name_raw)


@dataclass(frozen=True, slots=True)
class RefsResult:
    head: HeadState
    refs: tuple[Ref, ...]
    certainty: Certainty
    warnings: tuple[ReaderWarning, ...] = ()


class BaselineReason(StrEnum):
    CALLER = "caller"
    REMOTE_DEFAULT = "remote_default"
    MAIN_OR_MASTER = "main_or_master"
    HEAD_FALLBACK = "head_fallback"


class BaselineStaleness(StrEnum):
    LOCAL = "local"
    POSSIBLY_OUTDATED = "possibly_outdated"
    UPDATE_TIME_UNKNOWN = "update_time_unknown"


@dataclass(frozen=True, slots=True)
class BaselineResult:
    branch: str | None
    kind: RefKind | None
    commit: str | None
    reason: BaselineReason
    staleness: BaselineStaleness
    last_updated: datetime | None
    certainty: Certainty
    warnings: tuple[ReaderWarning, ...] = ()


@dataclass(frozen=True, slots=True)
class Identity:
    name: str
    email: str
    altered: bool = False


@dataclass(frozen=True, slots=True)
class Person:
    raw: Identity
    mapped: Identity
    when: datetime

    def __post_init__(self) -> None:
        if self.when.tzinfo is None or self.when.utcoffset() is None:
            raise ValueError("Person.when must be timezone-aware")


class CommitDetail(StrEnum):
    FULL = "full"
    FILES = "files"


class ChangeKind(StrEnum):
    ADDED = "A"
    DELETED = "D"
    MODIFIED = "M"
    RENAMED = "R"
    COPIED = "C"
    TYPE_CHANGED = "T"
    SUBMODULE_POINTER = "S"
    UNKNOWN = "X"


class LineCountGap(StrEnum):
    NO_LINE_COUNTS = "no_line_counts"
    TOO_LARGE = "too_large"
    CONTENT_MISSING = "content_missing"
    NOT_REQUESTED = "not_requested"


SUBMODULE_MODE: Final = "160000"


@dataclass(frozen=True, slots=True)
class FileChange:
    kind: ChangeKind
    old_path: RepoPath | None
    new_path: RepoPath | None
    old_mode: str | None = None
    new_mode: str | None = None
    old_object: str | None = None
    new_object: str | None = None
    score: int | None = None
    added_lines: int | None = None
    deleted_lines: int | None = None
    line_counts_missing: LineCountGap | None = None

    @property
    def path(self) -> RepoPath:
        found = self.new_path if self.new_path is not None else self.old_path
        if found is None:
            raise ValueError("FileChange has no path")
        return found

    @property
    def is_submodule(self) -> bool:
        return SUBMODULE_MODE in (self.old_mode, self.new_mode)


class ChangeBase(StrEnum):
    ROOT = "root"
    PARENT = "parent"
    FIRST_PARENT_OF_MERGE = "first_parent_of_merge"


class RenameDetection(StrEnum):
    FULL = "full"
    EXACT_ONLY = "exact_only"
    NONE = "none"


class CommitReferenceKind(StrEnum):
    REVERTS = "reverts"
    CHERRY_PICKED_FROM = "cherry_picked_from"


@dataclass(frozen=True, slots=True)
class CommitReference:
    kind: CommitReferenceKind
    object_id: str
    available: bool | None = None


@dataclass(frozen=True, slots=True)
class Commit:
    sha: str
    tree: str | None
    parents: tuple[str, ...]
    author: Person
    committer: Person
    message: Message
    changes: tuple[FileChange, ...] = ()
    changes_base: ChangeBase = ChangeBase.PARENT
    changes_unknown: bool = False
    changes_total: int | None = None
    changes_truncation: LimitRecord | None = None
    rename_detection: RenameDetection = RenameDetection.FULL
    missing_parents: tuple[str, ...] = ()
    references: tuple[CommitReference, ...] = ()
    gaps: tuple[Gap, ...] = ()
    warnings: tuple[ReaderWarning, ...] = ()

    @property
    def is_merge(self) -> bool:
        return len(self.parents) > 1

    @property
    def is_root(self) -> bool:
        return not self.parents

    @property
    def at_boundary(self) -> bool:
        return bool(self.missing_parents)

    @property
    def changes_truncated(self) -> bool:
        return self.changes_truncation is not None


@dataclass(frozen=True, slots=True)
class StreamSummary:
    delivered: int
    last_delivered: str | None
    certainty: Certainty
    warnings: tuple[ReaderWarning, ...] = ()


class RefChangeKind(StrEnum):
    ADDED = "added"
    MOVED = "moved"
    DELETED = "deleted"
    REWRITTEN = "rewritten"


@dataclass(frozen=True, slots=True)
class RefChange:
    name: str
    kind: RefKind
    change: RefChangeKind
    old_target: str | None
    new_target: str | None
    name_raw: bytes | None = None

    @property
    def name_bytes(self) -> bytes:
        return original_bytes(self.name, self.name_raw)


@dataclass(frozen=True, slots=True)
class HeadChange:
    old: HeadState
    new: HeadState


class FullReadReason(StrEnum):
    OLD_POSITION_MISSING = "old_position_missing"
    COMPARISON_FAILED = "comparison_failed"
    SHALLOW_BOUNDARY_CHANGED = "shallow_boundary_changed"
    HISTORY_INCOMPLETE = "history_incomplete"
    OBJECT_FORMAT_CHANGED = "object_format_changed"


@dataclass(frozen=True, slots=True)
class RefChanges:
    changes: tuple[RefChange, ...]
    head_change: HeadChange | None
    newly_reachable: tuple[str, ...]
    newly_unreachable: tuple[str, ...]
    full_read_required: FullReadReason | None
    mailmap_changed: bool
    certainty: Certainty
    warnings: tuple[ReaderWarning, ...] = ()


class MergeState(StrEnum):
    MERGED = "merged"
    UNMERGED = "unmerged"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class BranchStatus:
    name: str
    kind: RefKind
    tip: str | None
    state: MergeState
    merge_bases: tuple[str, ...]
    ahead: int | None
    behind: int | None
    last_commit_date: datetime | None
    certainty: Certainty


@dataclass(frozen=True, slots=True)
class BranchStatusResult:
    baseline: str
    branches: tuple[BranchStatus, ...]
    certainty: Certainty
    warnings: tuple[ReaderWarning, ...] = ()


@dataclass(frozen=True, slots=True)
class RefContainment:
    name: str
    kind: RefKind
    answer: ContainsAnswer
    certainty: Certainty


@dataclass(frozen=True, slots=True)
class RefsContainingResult:
    commit: str
    refs: tuple[RefContainment, ...]
    certainty: Certainty
    warnings: tuple[ReaderWarning, ...] = ()


class PatchLineKind(StrEnum):
    CONTEXT = " "
    ADDED = "+"
    DELETED = "-"
    NO_NEWLINE = "\\"


@dataclass(frozen=True, slots=True)
class PatchLine:
    kind: PatchLineKind
    content: bytes
    old_number: int | None
    new_number: int | None


@dataclass(frozen=True, slots=True)
class Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    section: bytes
    lines: tuple[PatchLine, ...]


@dataclass(frozen=True, slots=True)
class FilePatch:
    change: FileChange
    binary: bool
    hunks: tuple[Hunk, ...]
    raw: bytes
    truncation: LimitRecord | None = None
    content_missing: bool = False
    too_large: bool = False

    @property
    def truncated(self) -> bool:
        return self.truncation is not None


@dataclass(frozen=True, slots=True)
class PatchResult:
    commit: str
    parent: str | None
    parent_number: int
    files: tuple[FilePatch, ...]
    certainty: Certainty
    truncation: LimitRecord | None = None
    warnings: tuple[ReaderWarning, ...] = ()


class PatchSkip(StrEnum):
    MERGE = "merge"
    UNREADABLE = "unreadable"


@dataclass(frozen=True, slots=True)
class PatchEntry:
    commit: str
    result: PatchResult | None
    skipped: PatchSkip | None = None

    def __post_init__(self) -> None:
        if (self.result is None) is (self.skipped is None):
            raise ValueError("PatchEntry needs either a result or a reason for skipping")


class CommitReading(StrEnum):
    FOUND = "found"
    MISSING = "missing"
    WRONG_TYPE = "wrong_type"
    UNREADABLE = "unreadable"


class Reachability(StrEnum):
    REACHABLE = "reachable"
    UNREACHABLE = "unreachable"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class CommitText:
    author: Person
    message: Message


@dataclass(frozen=True, slots=True)
class ChosenCommit:
    sha: str
    reading: CommitReading
    text: CommitText | None = None
    reachability: Reachability | None = None
    gap: Gap | None = None

    def __post_init__(self) -> None:
        found = self.reading is CommitReading.FOUND
        if found is not (self.text is not None) or found is not (self.reachability is not None):
            raise ValueError("text and reachability are given exactly when the commit is found")
        if self.gap is not None and self.reading is not CommitReading.UNREADABLE:
            raise ValueError("only an unreadable commit has a gap")


@dataclass(frozen=True, slots=True)
class CandidatePath:
    path: RepoPath
    score: int | None
    parent: str | None = None


@dataclass(frozen=True, slots=True)
class FileHistoryEntry:
    commit: str
    path: RepoPath
    change: ChangeKind
    parent: str | None
    previous_path: RepoPath | None = None
    score: int | None = None
    is_merge: bool = False
    candidates: tuple[CandidatePath, ...] = ()
    candidates_truncation: LimitRecord | None = None
    path_reused: bool = False


@dataclass(frozen=True, slots=True)
class FileHistoryResult:
    path: RepoPath
    revision: str
    entries: tuple[FileHistoryEntry, ...]
    ambiguous: bool
    certainty: Certainty
    warnings: tuple[ReaderWarning, ...] = ()


class LineHistoryStatus(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNKNOWN = "unknown"
    UNSUPPORTED = "unsupported"
    INVALID_RANGE = "invalid_range"


LINE_HISTORY_NOTE: Final = (
    "COMPLETE is not proof of origin: Git does not detect moves of small pieces of code "
    "(about 40 letters and digits or fewer) or code rewritten while it moved."
)


@dataclass(frozen=True, slots=True)
class LineHistoryEntry:
    commit: str
    path: RepoPath


@dataclass(frozen=True, slots=True)
class LineOrigin:
    path: RepoPath
    commit: str


@dataclass(frozen=True, slots=True)
class LineHistoryResult:
    path: RepoPath
    revision: str
    start: int
    end: int
    status: LineHistoryStatus
    entries: tuple[LineHistoryEntry, ...]
    line_count: int | None
    origin_elsewhere: LineOrigin | None
    certainty: Certainty
    warnings: tuple[ReaderWarning, ...] = ()
    note: str = LINE_HISTORY_NOTE


class BlameMode(StrEnum):
    STRICT = "strict"
    SEMANTIC = "semantic"


@dataclass(frozen=True, slots=True)
class BlameLine:
    final_line: int
    origin_commit: str
    origin_path: RepoPath
    origin_line: int
    content: bytes
    ignored: bool = False
    unblamable: bool = False
    origin_unknown: bool = False


@dataclass(frozen=True, slots=True)
class IgnoreRevsReport:
    path: RepoPath
    valid_entries: tuple[str, ...]
    invalid_entries: int
    used: bool = False


@dataclass(frozen=True, slots=True)
class BlameResult:
    path: RepoPath
    commit: str
    mode_requested: BlameMode
    options_used: tuple[str, ...]
    ignored_commits: tuple[str, ...]
    git_version: tuple[int, int, int]
    lines: tuple[BlameLine, ...]
    certainty: Certainty
    whitespace_only_fallback: bool = False
    marks_supported: bool = True
    ignore_revs_file: IgnoreRevsReport | None = None
    warnings: tuple[ReaderWarning, ...] = ()


class EvidenceClass(StrEnum):
    ANCESTOR = "ancestor"
    PATCH_MATCH = "patch_match"
    AGGREGATE_PATCH_MATCH = "aggregate_patch_match"
    NO_MATCH_FOUND = "no_match_found"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class PatchMatch:
    commit: str
    date: datetime
    ignoring_whitespace: bool = False


class NotComparableReason(StrEnum):
    MERGE = "merge"
    EMPTY = "empty"
    SHALLOW_BOUNDARY = "shallow_boundary"
    CONTENT_MISSING = "content_missing"


@dataclass(frozen=True, slots=True)
class NotComparable:
    commit: str
    reason: NotComparableReason


@dataclass(frozen=True, slots=True)
class RevertReference:
    reverting_commit: str
    reverted_commit: str


@dataclass(frozen=True, slots=True)
class CommitEvidence:
    commit: str
    evidence: EvidenceClass
    matches: tuple[PatchMatch, ...] = ()
    reverted_by: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LandedEvidence:
    branch: str
    baseline: str
    merge_bases: tuple[str, ...]
    commits: tuple[CommitEvidence, ...]
    branch_evidence: EvidenceClass
    branch_matches: tuple[PatchMatch, ...]
    not_comparable: tuple[NotComparable, ...]
    reverts: tuple[RevertReference, ...]
    certainty: Certainty
    warnings: tuple[ReaderWarning, ...] = ()


@dataclass(frozen=True, slots=True)
class FileContent:
    path: RepoPath
    commit: str
    object_id: str
    data: bytes
    size: int
    certainty: Certainty = COMPLETE
    warnings: tuple[ReaderWarning, ...] = ()


@dataclass(frozen=True, slots=True)
class CommitPaths:
    commit: str
    parents: tuple[str, ...]
    paths: tuple[bytes, ...]
