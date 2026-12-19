from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from enum import Enum
from typing import NoReturn

from git_repository_historian.models import (
    SUBMODULE_MODE,
    ChangeBase,
    ChangeKind,
    Commit,
    CommitDetail,
    CommitReference,
    CommitReferenceKind,
    FileChange,
    Identity,
    LimitKind,
    LimitRecord,
    LineCountGap,
    ObjectFormat,
    Person,
    ReaderWarning,
    RenameDetection,
    RepoPath,
    WarningCode,
    decode_text,
)
from git_repository_historian.reader._git_commands import RENAME_LIMIT
from git_repository_historian.reader._refs import build_message
from git_repository_historian.reader.errors import ParseError
from git_repository_historian.reader.limits import Limits

__all__ = ["LogParser"]

MAX_TOKEN_BYTES = 1 << 20
HEADER_FIELDS = 14
RECORD_START = 0x1E
ENTRY_START = 0x0A
RAW_START = 0x3A
NUMSTAT_DASH = 0x2D
DIGITS = range(0x30, 0x3A)
KINDS = {
    kind.value: kind
    for kind in (
        ChangeKind.ADDED,
        ChangeKind.DELETED,
        ChangeKind.MODIFIED,
        ChangeKind.RENAMED,
        ChangeKind.COPIED,
        ChangeKind.TYPE_CHANGED,
    )
}
PAIRED = frozenset({"R", "C"})
MODE = re.compile(rb"[0-7]{6}")
STATUS = re.compile(rb"([A-Z])([0-9]{0,3})")
COUNT = re.compile(rb"[0-9]+")
EPOCH = re.compile(rb"-?[0-9]{1,20}")
ZONE = re.compile(rb"[+-][0-9]{4}")
LineCounts = tuple[int | None, int | None]


class _State(Enum):
    START = "start"
    HEADER = "header"
    MESSAGE = "message"
    MESSAGE_END = "message_end"
    AFTER_RECORD = "after_record"
    ENTRIES = "entries"
    RAW_PATHS = "raw_paths"
    NUMSTAT_PATHS = "numstat_paths"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class _RawHead:
    status: str
    score: int | None
    old_mode: str
    new_mode: str
    old_object: str | None
    new_object: str | None


@dataclass(frozen=True, slots=True)
class _RawEntry:
    head: _RawHead
    paths: tuple[bytes, ...]


class LogParser:
    def __init__(
        self,
        fmt: ObjectFormat,
        limits: Limits,
        *,
        detail: CommitDetail,
        operation: str = "commits",
    ) -> None:
        self._fmt = fmt
        self._detail = CommitDetail(detail)
        self._message_cap = limits.message_bytes
        self._changes_cap = limits.changed_files_per_commit
        self._operation = operation
        self._hex = re.compile(rb"[0-9a-f]{%d}" % fmt.hex_length)
        length = fmt.hex_length
        self._reference_pattern = re.compile(
            rf"^(?:This reverts commit ([0-9a-f]{{{length}}})\.?"
            rf"|\(cherry picked from commit ([0-9a-f]{{{length}}})\))$",
            re.MULTILINE,
        )
        self._buffer = bytearray()
        self._state = _State.START
        self._done: list[Commit] = []
        self._reset()

    def _reset(self) -> None:
        self._fields: list[bytes] = []
        self._sha: str | None = None
        self._message = bytearray()
        self._message_size = 0
        self._entries: list[_RawEntry] = []
        self._counts: list[LineCounts | None] = []
        self._total = 0
        self._added = 0
        self._deleted = 0
        self._numstat_seen = 0
        self._cursor = 0
        self._pending_head: _RawHead | LineCounts | None = None
        self._pending_paths: list[bytes] = []
        self._pending_need = 0

    def feed(self, chunk: bytes) -> list[Commit]:
        if self._state is _State.CLOSED:
            self._fail("commit output was fed after the end")
        self._buffer += chunk
        while self._step():
            pass
        return self._take()

    def finish(self) -> list[Commit]:
        while self._step():
            pass
        state = self._state
        if self._buffer or state not in (_State.START, _State.AFTER_RECORD, _State.ENTRIES):
            self._fail("commit output from Git ended early")
        if state is not _State.START:
            self._emit()
        self._state = _State.CLOSED
        return self._take()

    def _take(self) -> list[Commit]:
        done, self._done = self._done, []
        return done

    def _fail(self, message: str) -> NoReturn:
        raise ParseError(message, operation=self._operation, object_id=self._sha)

    def _step(self) -> bool:
        state = self._state
        if state is _State.MESSAGE:
            return self._read_message()
        if state is _State.HEADER:
            return self._read_header()
        if state in (_State.RAW_PATHS, _State.NUMSTAT_PATHS):
            return self._read_path()
        if state is _State.CLOSED or not self._buffer:
            return False
        first = self._buffer[0]
        if state is _State.START:
            if first != RECORD_START:
                self._fail("commit output from Git does not start with a record")
            del self._buffer[:1]
            self._state = _State.HEADER
            return True
        if state is _State.MESSAGE_END:
            if first != 0:
                self._fail("commit record from Git is not terminated")
            del self._buffer[:1]
            self._state = _State.AFTER_RECORD
            return True
        if first == RECORD_START:
            del self._buffer[:1]
            self._emit()
            self._state = _State.HEADER
            return True
        if state is _State.AFTER_RECORD:
            if first != ENTRY_START:
                self._fail("commit record from Git has unexpected trailing data")
            del self._buffer[:1]
            self._state = _State.ENTRIES
            return True
        if first == RAW_START:
            return self._read_raw()
        if first == NUMSTAT_DASH or first in DIGITS:
            return self._read_numstat()
        self._fail("change entry from Git has an unknown form")

    def _token(self) -> bytes | None:
        end = self._buffer.find(b"\0")
        if end < 0:
            if len(self._buffer) > MAX_TOKEN_BYTES:
                self._fail("field from Git is too long")
            return None
        token = bytes(self._buffer[:end])
        del self._buffer[: end + 1]
        return token

    def _read_header(self) -> bool:
        token = self._token()
        if token is None:
            return False
        if not self._fields:
            if self._hex.fullmatch(token) is None:
                self._fail("commit ID from Git is malformed")
            self._sha = token.decode("ascii")
        self._fields.append(token)
        if len(self._fields) == HEADER_FIELDS:
            self._state = _State.MESSAGE
        return True

    def _read_message(self) -> bool:
        if not self._buffer:
            return False
        end = self._buffer.find(b"\0")
        size = len(self._buffer) if end < 0 else end
        room = self._message_cap - len(self._message)
        if room > 0:
            self._message += self._buffer[: min(size, room)]
        self._message_size += size
        if end < 0:
            del self._buffer[:size]
        else:
            del self._buffer[: size + 1]
            self._state = _State.MESSAGE_END
        return True

    def _read_raw(self) -> bool:
        token = self._token()
        if token is None:
            return False
        if self._numstat_seen:
            self._fail("raw change entry from Git follows line counts")
        parts = token[1:].split(b" ")
        if len(parts) != 5:
            self._fail("raw change entry from Git is malformed")
        old_mode, new_mode, old_object, new_object, status = parts
        found = STATUS.fullmatch(status)
        if (
            found is None
            or MODE.fullmatch(old_mode) is None
            or MODE.fullmatch(new_mode) is None
            or self._hex.fullmatch(old_object) is None
            or self._hex.fullmatch(new_object) is None
        ):
            self._fail("raw change entry from Git is malformed")
        letter = found.group(1).decode("ascii")
        score = int(found.group(2)) if letter in PAIRED and found.group(2) else None
        self._pending_head = _RawHead(
            letter,
            score,
            old_mode.decode("ascii"),
            new_mode.decode("ascii"),
            self._object(old_object),
            self._object(new_object),
        )
        self._pending_paths = []
        self._pending_need = 2 if letter in PAIRED else 1
        self._state = _State.RAW_PATHS
        return True

    def _object(self, raw: bytes) -> str | None:
        return None if raw.count(b"0") == len(raw) else raw.decode("ascii")

    def _read_numstat(self) -> bool:
        token = self._token()
        if token is None:
            return False
        if self._detail is CommitDetail.FILES:
            self._fail("line counts from Git were not requested")
        parts = token.split(b"\t", 2)
        if len(parts) != 3:
            self._fail("line count entry from Git is malformed")
        added, deleted, path = parts
        counts = (self._count(added), self._count(deleted))
        if path:
            self._add_numstat(counts, (path,))
            return True
        self._pending_head = counts
        self._pending_paths = []
        self._pending_need = 2
        self._state = _State.NUMSTAT_PATHS
        return True

    def _count(self, raw: bytes) -> int | None:
        if raw == b"-":
            return None
        if COUNT.fullmatch(raw) is None:
            self._fail("line count entry from Git is malformed")
        return int(raw)

    def _read_path(self) -> bool:
        token = self._token()
        if token is None:
            return False
        if not token:
            self._fail("change entry from Git has an empty path")
        self._pending_paths.append(token)
        if len(self._pending_paths) < self._pending_need:
            return True
        head = self._pending_head
        paths = tuple(self._pending_paths)
        self._pending_head = None
        self._pending_paths = []
        self._state = _State.ENTRIES
        if isinstance(head, _RawHead):
            self._add_raw(head, paths)
        elif head is not None:
            self._add_numstat(head, paths)
        return True

    def _add_raw(self, head: _RawHead, paths: tuple[bytes, ...]) -> None:
        self._total += 1
        if head.status == "A":
            self._added += 1
        elif head.status == "D":
            self._deleted += 1
        if len(self._entries) < self._changes_cap:
            self._entries.append(_RawEntry(head, paths))
            self._counts.append(None)

    def _add_numstat(self, counts: LineCounts, paths: tuple[bytes, ...]) -> None:
        self._state = _State.ENTRIES
        self._numstat_seen += 1
        if self._numstat_seen > self._total:
            self._fail("line counts from Git do not match the changes")
        kept = len(self._entries)
        for index in range(self._cursor, kept):
            if self._entries[index].paths == paths:
                self._counts[index] = counts
                self._cursor = index + 1
                return
        if self._total <= kept:
            self._fail("line counts from Git do not match the changes")
        self._cursor = kept

    def _when(self, raw: bytes) -> datetime:
        parts = raw.split(b" ")
        if len(parts) != 2 or EPOCH.fullmatch(parts[0]) is None or ZONE.fullmatch(parts[1]) is None:
            self._fail("commit date from Git is malformed")
        zone = parts[1]
        minutes = int(zone[1:3]) * 60 + int(zone[3:5])
        offset = timedelta(minutes=-minutes if zone[:1] == b"-" else minutes)
        try:
            tz = timezone(offset)
        except ValueError:
            tz = UTC
        try:
            return datetime.fromtimestamp(int(parts[0]), tz)
        except (OverflowError, OSError, ValueError):
            self._fail("commit date from Git is out of range")

    def _identity(self, name: bytes, email: bytes) -> Identity:
        name_text, name_altered = decode_text(name)
        email_text, email_altered = decode_text(email)
        return Identity(name_text, email_text, name_altered or email_altered)

    def _person(self, fields: list[bytes]) -> Person:
        return Person(
            self._identity(fields[0], fields[1]),
            self._identity(fields[2], fields[3]),
            self._when(fields[4]),
        )

    def _change(self, entry: _RawEntry, counts: LineCounts | None) -> FileChange:
        head = entry.head
        kind = KINDS.get(head.status, ChangeKind.UNKNOWN)
        submodule = SUBMODULE_MODE in (head.old_mode, head.new_mode)
        if kind is ChangeKind.MODIFIED and head.old_mode == head.new_mode == SUBMODULE_MODE:
            kind = ChangeKind.SUBMODULE_POINTER
        paths = tuple(RepoPath.from_bytes(raw) for raw in entry.paths)
        old_path: RepoPath | None = paths[0]
        new_path: RepoPath | None = paths[-1]
        if kind is ChangeKind.ADDED:
            old_path = None
        elif kind is ChangeKind.DELETED:
            new_path = None
        added: int | None = None
        deleted: int | None = None
        gap: LineCountGap | None = LineCountGap.NO_LINE_COUNTS
        if self._detail is CommitDetail.FILES:
            gap = LineCountGap.NOT_REQUESTED
        elif not submodule and counts is not None and None not in counts:
            added, deleted = counts
            gap = None
        return FileChange(
            kind,
            old_path,
            new_path,
            head.old_mode,
            head.new_mode,
            head.old_object,
            head.new_object,
            head.score,
            added,
            deleted,
            gap,
        )

    def _references(self, text: str) -> tuple[CommitReference, ...]:
        found: list[CommitReference] = []
        for match in self._reference_pattern.finditer(text):
            if match.group(1):
                reference = CommitReference(CommitReferenceKind.REVERTS, match.group(1))
            else:
                reference = CommitReference(CommitReferenceKind.CHERRY_PICKED_FROM, match.group(2))
            if reference not in found:
                found.append(reference)
        return tuple(found)

    def _object_ids(self, raw: bytes, *, optional: bool) -> tuple[str, ...]:
        if not raw:
            if optional:
                return ()
            self._fail("commit record from Git is missing an object ID")
        ids = raw.split(b" ")
        for item in ids:
            if self._hex.fullmatch(item) is None:
                self._fail("commit record from Git has a malformed object ID")
        return tuple(item.decode("ascii") for item in ids)

    def _emit(self) -> None:
        fields = self._fields
        sha = self._sha
        if sha is None or len(fields) != HEADER_FIELDS:
            self._fail("commit record from Git is incomplete")
        parents = self._object_ids(fields[1], optional=True)
        trees = self._object_ids(fields[2], optional=False)
        if len(trees) != 1:
            self._fail("commit record from Git has a malformed tree ID")
        author = self._person(fields[3:8])
        committer = self._person(fields[8:13])
        affected = f"commit {sha}"
        message = build_message(
            bytes(self._message), self._message_size, self._message_cap, affected
        )
        changes = tuple(
            self._change(entry, counts)
            for entry, counts in zip(self._entries, self._counts, strict=True)
        )
        changes_truncation = None
        if self._total > len(self._entries):
            changes_truncation = LimitRecord(LimitKind.CHANGED_FILES, self._changes_cap, affected)
        if not parents:
            base = ChangeBase.ROOT
        elif len(parents) > 1:
            base = ChangeBase.FIRST_PARENT_OF_MERGE
        else:
            base = ChangeBase.PARENT
        reduced = (
            self._detail is CommitDetail.FULL
            and self._added * self._deleted > RENAME_LIMIT * RENAME_LIMIT
        )
        if self._detail is CommitDetail.FULL and not reduced:
            rename_detection = RenameDetection.FULL
        else:
            rename_detection = RenameDetection.EXACT_ONLY
        altered = (
            message.altered
            or author.raw.altered
            or author.mapped.altered
            or committer.raw.altered
            or committer.mapped.altered
            or any(
                path is not None and path.altered
                for change in changes
                for path in (change.old_path, change.new_path)
            )
        )
        warnings: list[ReaderWarning] = []
        if altered:
            warnings.append(
                ReaderWarning(
                    WarningCode.TEXT_DECODED_WITH_REPLACEMENT,
                    "commit text was decoded with replacement characters",
                    object_id=sha,
                )
            )
        if message.truncated or changes_truncation is not None:
            warnings.append(
                ReaderWarning(
                    WarningCode.TRUNCATED, "commit message or changes were truncated", object_id=sha
                )
            )
        if reduced:
            warnings.append(
                ReaderWarning(
                    WarningCode.RENAME_DETECTION_REDUCED,
                    "rename detection was limited to exact renames",
                    object_id=sha,
                )
            )
        self._done.append(
            Commit(
                sha=sha,
                tree=trees[0],
                parents=parents,
                author=author,
                committer=committer,
                message=message,
                changes=changes,
                changes_base=base,
                changes_total=self._total,
                changes_truncation=changes_truncation,
                rename_detection=rename_detection,
                references=self._references(message.text),
                warnings=tuple(warnings),
            )
        )
        self._reset()
