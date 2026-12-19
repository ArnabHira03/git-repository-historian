from __future__ import annotations

import re
from dataclasses import dataclass, field

from git_repository_historian.models import (
    COMPLETE,
    Certainty,
    Gap,
    LimitKind,
    LimitRecord,
    LineHistoryEntry,
    LineHistoryResult,
    LineHistoryStatus,
    LineOrigin,
    ObjectFormat,
    ObjectType,
    RepoPath,
    Snapshot,
)
from git_repository_historian.reader import _baseline, _repo_state
from git_repository_historian.reader._context import RepoContext
from git_repository_historian.reader._failures import classify_failure, run_checked
from git_repository_historian.reader._files import _ids_in, read_tree_entry
from git_repository_historian.reader._git_commands import (
    BlameMode,
    cmd_blame,
    cmd_log_line_history,
)
from git_repository_historian.reader._objects import read_objects
from git_repository_historian.reader.arguments import check_repo_path, is_object_id_bytes
from git_repository_historian.reader.blame_parser import parse_porcelain
from git_repository_historian.reader.coverage import (
    damaged_object_gap,
    missing_object_gap,
    other_file_gap,
    partial,
    shallow_gap,
    unknown,
)
from git_repository_historian.reader.errors import (
    DamagedObjectError,
    LimitReachedError,
    MissingObjectError,
    ParseError,
    RequestError,
)
from git_repository_historian.reader.patch_parser import _unquote_all

OPERATION = "line history"
BINARY_PROBE = 8000
LINK_MODE = b"120000"
_HUNK = re.compile(rb"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@dataclass(slots=True)
class _Record:
    commit: str
    new_path: bytes | None = None
    renamed_to: bytes | None = None
    old_path: bytes | None = None
    added: bool = False
    ranges: list[tuple[int, int]] = field(default_factory=list)


def _bad_output() -> ParseError:
    return ParseError("unexpected line history output from Git", operation=OPERATION)


def _name(value: bytes, prefix: bytes) -> bytes:
    if value.startswith(b'"'):
        unquoted = _unquote_all(value)
        if unquoted is None:
            raise _bad_output()
        name = unquoted
    else:
        name = value[:-1] if value.endswith(b"\t") else value
    if not name.startswith(prefix) or len(name) == len(prefix):
        raise _bad_output()
    return name[len(prefix) :]


def _header(line: bytes, fmt: ObjectFormat) -> _Record:
    parts = line[1:].split(b"\0")
    if len(parts) != 3 or parts[2] != b"":
        raise _bad_output()
    commit = parts[0]
    if len(commit) != fmt.hex_length or not is_object_id_bytes(commit):
        raise _bad_output()
    return _Record(commit.decode("ascii"))


def _count(value: bytes | None) -> int:
    return 1 if value is None else int(value)


def parse_line_log(data: bytes, fmt: ObjectFormat) -> list[_Record]:
    records: list[_Record] = []
    current: _Record | None = None
    old_left = 0
    new_left = 0
    lines = data.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    for line in lines:
        if old_left > 0 or new_left > 0:
            if line.startswith(b"\\"):
                continue
            tag = line[:1]
            if tag == b" ":
                old_left -= 1
                new_left -= 1
            elif tag == b"-":
                old_left -= 1
            elif tag == b"+":
                new_left -= 1
            else:
                raise _bad_output()
            if old_left < 0 or new_left < 0:
                raise _bad_output()
            continue
        if line.startswith(b"\x1e"):
            current = _header(line, fmt)
            records.append(current)
            continue
        if current is None:
            raise _bad_output()
        if line.startswith(b"@@ "):
            match = _HUNK.match(line)
            if match is None:
                raise _bad_output()
            old_left = _count(match[2])
            new_left = _count(match[4])
            current.ranges.append((int(match[3]), new_left))
        elif line.startswith(b"+++ "):
            current.new_path = _name(line[4:], b"b/")
        elif line.startswith(b"--- "):
            if line[4:] == b"/dev/null":
                current.added = True
            else:
                current.old_path = _name(line[4:], b"a/")
        elif line.startswith(b"rename to "):
            current.renamed_to = _name(line[10:], b"")
    if old_left or new_left:
        raise _bad_output()
    return records


def _line_count(data: bytes) -> int:
    count = data.count(b"\n")
    if data and not data.endswith(b"\n"):
        count += 1
    return count


def _origin(
    context: RepoContext, record: _Record, path: bytes, fmt: ObjectFormat
) -> LineOrigin | None:
    for first, count in record.ranges:
        if count <= 0:
            continue
        command = cmd_blame(
            record.commit, path, mode=BlameMode.ORIGIN, line_range=(first, first + count - 1)
        )
        result = run_checked(
            context.runner, command, operation=OPERATION, fmt=fmt, needed=[record.commit]
        )
        for line in parse_porcelain(result.stdout, fmt, operation=OPERATION):
            if line.origin_path.raw != path:
                return LineOrigin(line.origin_path, line.origin_commit)
    return None


def _run_log(context: RepoContext, commit: str, raw: bytes, start: int, end: int) -> bytes:
    runner = context.runner
    fmt = context.object_format
    result = runner.run(cmd_log_line_history(commit, raw, start, end), operation=OPERATION)
    if result.returncode != 0:
        raise classify_failure(
            runner,
            operation=OPERATION,
            returncode=result.returncode,
            stderr=result.stderr,
            fmt=fmt,
            needed=[commit, *_ids_in(result.stderr, fmt)],
        )
    return result.stdout


def line_history(
    context: RepoContext,
    snapshot: Snapshot,
    path: str | bytes,
    *,
    start: int,
    end: int,
    revision: str,
) -> LineHistoryResult:
    commit = _baseline.resolve_in_snapshot(context, snapshot, revision, operation=OPERATION)
    raw = check_repo_path(path)
    if type(start) is not int or type(end) is not int:
        raise RequestError("start and end lines must be integers", operation=OPERATION)

    def result(
        status: LineHistoryStatus,
        certainty: Certainty,
        *,
        entries: tuple[LineHistoryEntry, ...] = (),
        line_count: int | None = None,
        origin: LineOrigin | None = None,
    ) -> LineHistoryResult:
        return LineHistoryResult(
            path=RepoPath.from_bytes(raw),
            revision=commit,
            start=start,
            end=end,
            status=status,
            entries=entries,
            line_count=line_count,
            origin_elsewhere=origin,
            certainty=certainty,
        )

    fmt = context.object_format
    try:
        entry = read_tree_entry(context, commit, raw, operation=OPERATION)
        if entry is None:
            raise RequestError("the path is not in this commit", operation=OPERATION)
        if entry.type in (b"tree", b"commit") or entry.mode == LINK_MODE:
            return result(LineHistoryStatus.UNSUPPORTED, COMPLETE)
        if entry.type != b"blob":
            raise ParseError("unexpected tree entry type from Git", operation=OPERATION)
        blob = entry.object_id
        missing_blob = unknown(missing_object_gap(f"blob {blob}", blob))
        if entry.size is None:
            return result(LineHistoryStatus.UNKNOWN, missing_blob)
        cap = context.limits.content_file_bytes
        if entry.size > cap:
            raise LimitReachedError(
                "the file is larger than the content size limit",
                LimitRecord(LimitKind.CONTENT_FILE_SIZE, cap, f"blob {blob}"),
                operation=OPERATION,
                object_id=blob,
            )
        item = read_objects(context.runner, [blob], fmt, keep=cap, operation=OPERATION)[blob]
        if not item.present:
            return result(LineHistoryStatus.UNKNOWN, missing_blob)
        if item.type is not ObjectType.BLOB or not item.complete:
            raise ParseError("the file's content from Git is incomplete", operation=OPERATION)
        data = item.data
        if b"\0" in data[:BINARY_PROBE]:
            return result(LineHistoryStatus.UNSUPPORTED, COMPLETE)
        line_count = _line_count(data)
        if start < 1 or end < start or start > line_count or end > line_count:
            return result(LineHistoryStatus.INVALID_RANGE, COMPLETE, line_count=line_count)
        records = parse_line_log(_run_log(context, commit, raw, start, end), fmt)
        if not records:
            raise _bad_output()
        expected = raw
        entries: list[LineHistoryEntry] = []
        for record in records:
            at = record.new_path or record.renamed_to or expected
            entries.append(LineHistoryEntry(record.commit, RepoPath.from_bytes(at)))
            expected = record.old_path or at
        last = records[-1]
        origin = _origin(context, last, entries[-1].path.raw, fmt)
        gaps: list[Gap] = []
        if last.commit in snapshot.shallow_boundary:
            parents = _repo_state.boundary_parents(context, (last.commit,)).missing_parents
            if parents:
                gaps.append(shallow_gap(f"commit {last.commit}", *parents))
    except MissingObjectError as error:
        gap = missing_object_gap(f"commit {commit}", error.object_id or commit)
        return result(LineHistoryStatus.UNKNOWN, unknown(gap))
    except DamagedObjectError as error:
        gap = damaged_object_gap(f"commit {commit}", error.object_id or commit)
        return result(LineHistoryStatus.UNKNOWN, unknown(gap))
    if origin is not None:
        gaps.append(other_file_gap(f"commit {origin.commit}", origin.commit))
    if origin is None and not gaps:
        status, certainty = LineHistoryStatus.COMPLETE, COMPLETE
    else:
        status = LineHistoryStatus.PARTIAL
        certainty = partial(*gaps)
    return result(status, certainty, entries=tuple(entries), line_count=line_count, origin=origin)
