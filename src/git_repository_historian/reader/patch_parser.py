from __future__ import annotations

import re
from dataclasses import dataclass
from typing import NoReturn

from git_repository_historian.models import (
    SUBMODULE_MODE,
    ChangeKind,
    FileChange,
    Hunk,
    LimitKind,
    LimitRecord,
    LineCountGap,
    ObjectFormat,
    PatchLine,
    PatchLineKind,
    RepoPath,
)
from git_repository_historian.reader.errors import ParseError
from git_repository_historian.reader.limits import Limits

__all__ = ["ParsedFilePatch", "PatchParser", "parse_raw_changes"]

DIFF_START = b"diff --git "
DEV_NULL = b"/dev/null"
MAX_HEADER_LINE = 1 << 20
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
SCORE = re.compile(rb"[0-9]{1,3}%")
OCTAL = re.compile(rb"[0-3][0-7]{2}")
HUNK_HEADER = re.compile(
    rb"@@ -([0-9]+)(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@(?: (.*))?", re.DOTALL
)
ESCAPES = {
    b"a": 0x07,
    b"b": 0x08,
    b"t": 0x09,
    b"n": 0x0A,
    b"v": 0x0B,
    b"f": 0x0C,
    b"r": 0x0D,
    b'"': 0x22,
    b"\\": 0x5C,
}
EMPTY_BLOB = {
    ObjectFormat.SHA1: "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391",
    ObjectFormat.SHA256: "473a0f4c3be8a93681a267e3b1e9a7dcda1185436fe141f7749120a303721813",
}


@dataclass(frozen=True, slots=True)
class ParsedFilePatch:
    old_path: RepoPath | None
    new_path: RepoPath | None
    binary: bool
    hunks: tuple[Hunk, ...]
    raw: bytes
    truncation: LimitRecord | None


def _object(raw: bytes) -> str | None:
    return None if raw.count(b"0") == len(raw) else raw.decode("ascii")


def parse_raw_changes(data: bytes, fmt: ObjectFormat, *, operation: str) -> tuple[FileChange, ...]:
    def fail() -> NoReturn:
        raise ParseError("raw change list from Git is malformed", operation=operation)

    if not data:
        return ()
    if not data.endswith(b"\0"):
        fail()
    object_id = re.compile(rb"[0-9a-f]{%d}" % fmt.hex_length)
    tokens = data[:-1].split(b"\0")
    changes: list[FileChange] = []
    index = 0
    while index < len(tokens):
        head = tokens[index]
        if not head.startswith(b":"):
            fail()
        parts = head[1:].split(b" ")
        if len(parts) != 5:
            fail()
        old_mode, new_mode, old_object, new_object, status = parts
        found = STATUS.fullmatch(status)
        if (
            found is None
            or MODE.fullmatch(old_mode) is None
            or MODE.fullmatch(new_mode) is None
            or object_id.fullmatch(old_object) is None
            or object_id.fullmatch(new_object) is None
        ):
            fail()
        letter = found.group(1).decode("ascii")
        score = int(found.group(2)) if letter in PAIRED and found.group(2) else None
        need = 2 if letter in PAIRED else 1
        paths = tokens[index + 1 : index + 1 + need]
        if len(paths) != need or not all(paths):
            fail()
        index += 1 + need
        old_text = old_mode.decode("ascii")
        new_text = new_mode.decode("ascii")
        kind = KINDS.get(letter, ChangeKind.UNKNOWN)
        if kind is ChangeKind.MODIFIED and old_text == new_text == SUBMODULE_MODE:
            kind = ChangeKind.SUBMODULE_POINTER
        old_path: RepoPath | None = RepoPath.from_bytes(paths[0])
        new_path: RepoPath | None = RepoPath.from_bytes(paths[-1])
        if kind is ChangeKind.ADDED:
            old_path = None
        elif kind is ChangeKind.DELETED:
            new_path = None
        changes.append(
            FileChange(
                kind,
                old_path,
                new_path,
                old_text,
                new_text,
                _object(old_object),
                _object(new_object),
                score,
                None,
                None,
                LineCountGap.NOT_REQUESTED,
            )
        )
    return tuple(changes)


def _unquote(data: bytes, start: int) -> tuple[bytes, int] | None:
    if data[start : start + 1] != b'"':
        return None
    out = bytearray()
    index = start + 1
    size = len(data)
    while index < size:
        byte = data[index]
        if byte == 0x22:
            return bytes(out), index + 1
        if byte != 0x5C:
            out.append(byte)
            index += 1
            continue
        escape = data[index + 1 : index + 2]
        if escape in ESCAPES:
            out.append(ESCAPES[escape])
            index += 2
            continue
        digits = data[index + 1 : index + 4]
        if OCTAL.fullmatch(digits) is None:
            return None
        out.append(int(digits, 8))
        index += 4
    return None


def _unquote_all(data: bytes) -> bytes | None:
    found = _unquote(data, 0)
    if found is None or found[1] != len(data):
        return None
    return found[0]


def _git_names(rest: bytes) -> tuple[bytes, bytes] | None:
    old: bytes | None
    new: bytes | None
    if rest.startswith(b'"'):
        first = _unquote(rest, 0)
        if first is None or rest[first[1] : first[1] + 1] != b" ":
            return None
        old = first[0]
        tail = rest[first[1] + 1 :]
        new = _unquote_all(tail) if tail.startswith(b'"') else tail
    else:
        split = rest.find(b' "')
        if split >= 0:
            old = rest[:split]
            new = _unquote_all(rest[split + 1 :])
        else:
            if len(rest) % 2 == 0:
                return None
            half = (len(rest) - 1) // 2
            old, separator, new = rest[:half], rest[half : half + 1], rest[half + 1 :]
            if separator != b" " or old[2:] != new[2:]:
                return None
    if old is None or new is None:
        return None
    if len(old) < 3 or len(new) < 3 or not old.startswith(b"a/") or not new.startswith(b"b/"):
        return None
    return old[2:], new[2:]


class _HunkState:
    __slots__ = (
        "lines",
        "new_count",
        "new_left",
        "new_number",
        "new_start",
        "old_count",
        "old_left",
        "old_number",
        "old_start",
        "section",
    )

    def __init__(
        self, old_start: int, old_count: int, new_start: int, new_count: int, section: bytes
    ) -> None:
        self.old_start = old_start
        self.old_count = old_count
        self.new_start = new_start
        self.new_count = new_count
        self.section = section
        self.lines: list[PatchLine] = []
        self.old_number = old_start
        self.new_number = new_start
        self.old_left = old_count
        self.new_left = new_count


class _FileState:
    __slots__ = (
        "binary",
        "cap_hit",
        "copy_from",
        "copy_to",
        "deleted",
        "extended",
        "git_names",
        "hunk",
        "hunks",
        "in_header",
        "index",
        "minus_path",
        "minus_seen",
        "new_file",
        "plus_path",
        "plus_seen",
        "raw",
        "rename_from",
        "rename_to",
        "size",
    )

    def __init__(self) -> None:
        self.git_names: bytes | None = None
        self.new_file = False
        self.deleted = False
        self.rename_from: bytes | None = None
        self.rename_to: bytes | None = None
        self.copy_from: bytes | None = None
        self.copy_to: bytes | None = None
        self.minus_seen = False
        self.minus_path: bytes | None = None
        self.plus_seen = False
        self.plus_path: bytes | None = None
        self.index: tuple[str, str] | None = None
        self.extended = 0
        self.in_header = True
        self.binary = False
        self.raw = bytearray()
        self.size = 0
        self.cap_hit = False
        self.hunks: list[Hunk] = []
        self.hunk: _HunkState | None = None


class PatchParser:
    def __init__(self, fmt: ObjectFormat, limits: Limits, *, operation: str = "patch") -> None:
        self._operation = operation
        self._file_cap = limits.patch_file_bytes
        self._byte_cap = limits.patch_request_bytes
        self._line_cap = limits.patch_request_lines
        self._file_record = LimitRecord(
            LimitKind.PATCH_FILE_SIZE, limits.patch_file_bytes, "file patch"
        )
        self._index = re.compile(
            rb"index ([0-9a-f]{%d})\.\.([0-9a-f]{%d})(?: [0-7]{6})?"
            % (fmt.hex_length, fmt.hex_length)
        )
        self._empty = EMPTY_BLOB[ObjectFormat(fmt)]
        self._zero = "0" * fmt.hex_length
        self._file: _FileState | None = None
        self._done: list[ParsedFilePatch] = []
        self._pending = bytearray()
        self._in_line = False
        self._line = bytearray()
        self._keep = False
        self._bytes = 0
        self._lines = 0
        self._closed = False
        self.request_truncation: LimitRecord | None = None

    def feed(self, chunk: bytes) -> list[ParsedFilePatch]:
        if self._closed or not chunk:
            return self._take()
        allowed = len(chunk)
        kind: LimitKind | None = None
        room = self._byte_cap - self._bytes
        if allowed > room:
            allowed = max(room, 0)
            kind = LimitKind.PATCH_REQUEST_SIZE
        end = self._line_end(chunk, allowed, self._line_cap - self._lines)
        if end is not None and end < allowed:
            allowed = end
            kind = LimitKind.PATCH_REQUEST_LINES
        part = chunk[:allowed]
        self._bytes += len(part)
        self._lines += part.count(b"\n")
        self._process(part)
        if kind is not None:
            self._cut(kind)
        return self._take()

    def finish(self) -> list[ParsedFilePatch]:
        if self._closed:
            return self._take()
        self._closed = True
        if self._pending or self._in_line:
            self._fail("patch from Git ends inside a line")
        file = self._file
        self._file = None
        if file is not None:
            self._done.append(self._strict(file))
        return self._take()

    def _take(self) -> list[ParsedFilePatch]:
        done = self._done
        self._done = []
        return done

    def _fail(self, message: str) -> NoReturn:
        raise ParseError(message, operation=self._operation)

    def _line_end(self, chunk: bytes, allowed: int, room: int) -> int | None:
        if room <= 0:
            return 0
        if chunk.count(b"\n", 0, allowed) < room:
            return None
        index = -1
        for _ in range(room):
            index = chunk.find(b"\n", index + 1, allowed)
        return index + 1

    def _process(self, data: bytes) -> None:
        size = len(data)
        index = 0
        while index < size:
            newline = data.find(b"\n", index)
            stop = size if newline < 0 else newline + 1
            if not self._in_line:
                take = min(stop, index + len(DIFF_START) - len(self._pending))
                self._pending += data[index:take]
                index = take
                if self._pending.endswith(b"\n") or len(self._pending) >= len(DIFF_START):
                    self._begin_line()
                continue
            self._consume(data[index:stop])
            index = stop
            if newline >= 0:
                self._end_line()

    def _begin_line(self) -> None:
        prefix = bytes(self._pending)
        self._pending.clear()
        if prefix.startswith(DIFF_START):
            self._start_file()
        elif self._file is None:
            self._fail("patch from Git does not start with a file header")
        self._in_line = True
        self._line.clear()
        self._keep = True
        self._consume(prefix)
        if prefix.endswith(b"\n"):
            self._end_line()

    def _start_file(self) -> None:
        if self._file is not None:
            self._done.append(self._strict(self._file))
        self._file = _FileState()

    def _append_raw(self, file: _FileState, segment: bytes) -> None:
        file.size += len(segment)
        room = self._file_cap - len(file.raw)
        if room > 0:
            file.raw += segment[:room]
        if file.size > self._file_cap:
            file.cap_hit = True

    def _consume(self, segment: bytes) -> None:
        file = self._file
        assert file is not None
        self._append_raw(file, segment)
        if not self._keep:
            return
        if file.in_header:
            self._line += segment
            if len(self._line) > MAX_HEADER_LINE:
                self._fail("patch header line from Git is too long")
        elif file.size <= self._file_cap:
            self._line += segment
        else:
            self._keep = False
            self._line.clear()

    def _end_line(self) -> None:
        file = self._file
        assert file is not None
        self._in_line = False
        line = bytes(self._line[:-1])
        self._line.clear()
        if file.in_header:
            self._header(file, line)
        elif self._keep:
            self._body(file, line)

    def _name(self, raw: bytes) -> bytes:
        name = _unquote_all(raw) if raw.startswith(b'"') else raw
        if not name:
            self._fail("patch header path from Git is malformed")
        return name

    def _side(self, raw: bytes, prefix: bytes) -> bytes | None:
        if raw.endswith(b"\t"):
            raw = raw[:-1]
        if raw == DEV_NULL:
            return None
        name = self._name(raw)
        if len(name) <= len(prefix) or not name.startswith(prefix):
            self._fail("patch header path from Git is malformed")
        return name[len(prefix) :]

    def _header(self, file: _FileState, line: bytes) -> None:
        if file.git_names is None:
            file.git_names = line[len(DIFF_START) :]
            return
        if file.minus_seen and not file.plus_seen:
            if not line.startswith(b"+++ "):
                self._fail("patch header from Git is malformed")
            file.plus_seen = True
            file.plus_path = self._side(line[4:], b"b/")
            return
        if file.plus_seen or line.startswith(b"@@ "):
            if not file.plus_seen or not line.startswith(b"@@ "):
                self._fail("patch header from Git is malformed")
            file.in_header = False
            self._open_hunk(file, line, file.size <= self._file_cap)
            return
        if line.startswith(b"--- "):
            file.minus_seen = True
            file.minus_path = self._side(line[4:], b"a/")
            return
        if line.startswith(b"Binary files ") and line.endswith(b" differ"):
            file.binary = True
            file.in_header = False
            return
        self._extended(file, line)

    def _extended(self, file: _FileState, line: bytes) -> None:
        if file.minus_seen:
            self._fail("patch header from Git is malformed")
        file.extended += 1
        if line.startswith((b"old mode ", b"new mode ")):
            if MODE.fullmatch(line[9:]) is None:
                self._fail("patch header from Git is malformed")
        elif line.startswith(b"new file mode "):
            if MODE.fullmatch(line[14:]) is None:
                self._fail("patch header from Git is malformed")
            file.new_file = True
        elif line.startswith(b"deleted file mode "):
            if MODE.fullmatch(line[18:]) is None:
                self._fail("patch header from Git is malformed")
            file.deleted = True
        elif line.startswith(b"similarity index "):
            if SCORE.fullmatch(line[17:]) is None:
                self._fail("patch header from Git is malformed")
        elif line.startswith(b"dissimilarity index "):
            if SCORE.fullmatch(line[20:]) is None:
                self._fail("patch header from Git is malformed")
        elif line.startswith(b"rename from "):
            file.rename_from = self._name(line[12:])
        elif line.startswith(b"rename to "):
            file.rename_to = self._name(line[10:])
        elif line.startswith(b"copy from "):
            file.copy_from = self._name(line[10:])
        elif line.startswith(b"copy to "):
            file.copy_to = self._name(line[8:])
        elif line.startswith(b"index "):
            found = self._index.fullmatch(line)
            if found is None:
                self._fail("patch header from Git is malformed")
            file.index = (found.group(1).decode("ascii"), found.group(2).decode("ascii"))
        else:
            self._fail("patch header from Git is malformed")

    def _open_hunk(self, file: _FileState, line: bytes, fits: bool) -> None:
        found = HUNK_HEADER.fullmatch(line)
        if found is None:
            self._fail("patch hunk header from Git is malformed")
        self._close_hunk(file, not file.cap_hit)
        if not fits:
            return
        old_count = found.group(2)
        new_count = found.group(4)
        file.hunk = _HunkState(
            int(found.group(1)),
            1 if old_count is None else int(old_count),
            int(found.group(3)),
            1 if new_count is None else int(new_count),
            found.group(5) or b"",
        )

    def _close_hunk(self, file: _FileState, check: bool) -> None:
        hunk = file.hunk
        if hunk is None:
            return
        if check and (hunk.old_left or hunk.new_left):
            self._fail("patch hunk from Git is incomplete")
        file.hunks.append(
            Hunk(
                hunk.old_start,
                hunk.old_count,
                hunk.new_start,
                hunk.new_count,
                hunk.section,
                tuple(hunk.lines),
            )
        )
        file.hunk = None

    def _body(self, file: _FileState, line: bytes) -> None:
        if file.binary:
            self._fail("patch from Git has text after a binary notice")
        if line.startswith(b"@@ "):
            self._open_hunk(file, line, True)
            return
        hunk = file.hunk
        if hunk is None:
            self._fail("patch line from Git is outside a hunk")
        marker = line[:1]
        content = line[1:]
        if marker == b"\\":
            if not hunk.lines:
                self._fail("patch line from Git is outside a hunk")
            hunk.lines.append(PatchLine(PatchLineKind.NO_NEWLINE, content, None, None))
        elif marker in (b" ", b""):
            if hunk.old_left <= 0 or hunk.new_left <= 0:
                self._fail("patch hunk from Git has too many lines")
            hunk.lines.append(
                PatchLine(PatchLineKind.CONTEXT, content, hunk.old_number, hunk.new_number)
            )
            hunk.old_number += 1
            hunk.new_number += 1
            hunk.old_left -= 1
            hunk.new_left -= 1
        elif marker == b"-":
            if hunk.old_left <= 0:
                self._fail("patch hunk from Git has too many lines")
            hunk.lines.append(PatchLine(PatchLineKind.DELETED, content, hunk.old_number, None))
            hunk.old_number += 1
            hunk.old_left -= 1
        elif marker == b"+":
            if hunk.new_left <= 0:
                self._fail("patch hunk from Git has too many lines")
            hunk.lines.append(PatchLine(PatchLineKind.ADDED, content, None, hunk.new_number))
            hunk.new_number += 1
            hunk.new_left -= 1
        else:
            self._fail("patch line from Git is malformed")

    def _normal(self, object_id: str) -> str:
        return self._empty if object_id == self._zero else object_id

    def _check_complete(self, file: _FileState) -> None:
        if file.git_names is None or (
            not file.extended and not file.minus_seen and not file.binary
        ):
            self._fail("patch header from Git is incomplete")
        if file.minus_seen and (not file.plus_seen or file.in_header):
            self._fail("patch header from Git is incomplete")
        if (file.rename_from is None) != (file.rename_to is None) or (file.copy_from is None) != (
            file.copy_to is None
        ):
            self._fail("patch header from Git is incomplete")
        if file.new_file and file.deleted:
            self._fail("patch header from Git is malformed")
        if file.in_header and file.index is not None:
            old, new = file.index
            if self._normal(old) != self._normal(new):
                self._fail("patch header from Git is incomplete")

    def _strict(self, file: _FileState) -> ParsedFilePatch:
        self._check_complete(file)
        built = self._build(file, strict=True, truncation=None)
        if built is None:
            self._fail("patch header from Git is incomplete")
        return built

    def _build(
        self, file: _FileState, *, strict: bool, truncation: LimitRecord | None
    ) -> ParsedFilePatch | None:
        self._close_hunk(file, strict and not file.cap_hit)
        old_absent = file.new_file or (file.minus_seen and file.minus_path is None)
        new_absent = file.deleted or (file.plus_seen and file.plus_path is None)
        old_raw = None if old_absent else file.rename_from or file.copy_from or file.minus_path
        new_raw = None if new_absent else file.rename_to or file.copy_to or file.plus_path
        if (not old_absent and old_raw is None) or (not new_absent and new_raw is None):
            names = None if file.git_names is None else _git_names(file.git_names)
            if names is None:
                if strict:
                    self._fail("patch header path from Git is malformed")
                return None
            if not old_absent and old_raw is None:
                old_raw = names[0]
            if not new_absent and new_raw is None:
                new_raw = names[1]
        if truncation is None and file.cap_hit:
            truncation = self._file_record
        return ParsedFilePatch(
            None if old_raw is None else RepoPath.from_bytes(old_raw),
            None if new_raw is None else RepoPath.from_bytes(new_raw),
            file.binary,
            tuple(file.hunks),
            bytes(file.raw),
            truncation,
        )

    def _cut(self, kind: LimitKind) -> None:
        cap = self._byte_cap if kind is LimitKind.PATCH_REQUEST_SIZE else self._line_cap
        record = LimitRecord(kind, cap, "patch")
        self.request_truncation = record
        self._closed = True
        file = self._file
        self._file = None
        if file is None:
            return
        if self._pending:
            self._append_raw(file, bytes(self._pending))
            self._pending.clear()
        built = self._build(file, strict=False, truncation=record)
        if built is not None:
            self._done.append(built)
