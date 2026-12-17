from __future__ import annotations

from dataclasses import dataclass

from git_repository_historian.models import ObjectFormat, RepoPath
from git_repository_historian.reader.errors import ParseError

_HEX = frozenset(b"0123456789abcdef")
_ESCAPES = {
    ord("a"): 7,
    ord("b"): 8,
    ord("t"): 9,
    ord("n"): 10,
    ord("v"): 11,
    ord("f"): 12,
    ord("r"): 13,
    ord('"'): 34,
    ord("\\"): 92,
}
_OCTAL = frozenset(b"01234567")


@dataclass(frozen=True, slots=True)
class PorcelainLine:
    final_line: int
    origin_commit: str
    origin_path: RepoPath
    origin_line: int
    content: bytes
    ignored: bool
    unblamable: bool
    boundary: bool


def unquote_path(value: bytes, *, operation: str) -> bytes:
    if not value.startswith(b'"'):
        if not value:
            raise ParseError("empty file name in blame output", operation=operation)
        return value
    if len(value) < 2 or not value.endswith(b'"'):
        raise ParseError("unterminated quoted file name in blame output", operation=operation)
    body = value[1:-1]
    out = bytearray()
    index = 0
    while index < len(body):
        byte = body[index]
        if byte == ord('"'):
            raise ParseError("unescaped quote in blame output", operation=operation)
        if byte != ord("\\"):
            out.append(byte)
            index += 1
            continue
        if index + 1 >= len(body):
            raise ParseError("bad escape in blame output", operation=operation)
        code = body[index + 1]
        if code in _ESCAPES:
            out.append(_ESCAPES[code])
            index += 2
            continue
        digits = body[index + 1 : index + 4]
        if len(digits) != 3 or not _OCTAL.issuperset(digits):
            raise ParseError("bad escape in blame output", operation=operation)
        number = int(digits, 8)
        if number > 255:
            raise ParseError("bad escape in blame output", operation=operation)
        out.append(number)
        index += 4
    if not out:
        raise ParseError("empty file name in blame output", operation=operation)
    return bytes(out)


def _number(value: bytes, operation: str) -> int:
    if not value.isdigit() or value.startswith(b"0"):
        raise ParseError("bad line number in blame output", operation=operation)
    return int(value)


def _header(line: bytes, fmt: ObjectFormat, operation: str) -> tuple[str, int, int, int | None]:
    parts = line.split(b" ")
    if len(parts) not in (3, 4):
        raise ParseError("bad group header in blame output", operation=operation)
    oid = parts[0]
    if len(oid) != fmt.hex_length or not _HEX.issuperset(oid):
        raise ParseError("bad commit ID in blame output", operation=operation)
    origin = _number(parts[1], operation)
    final = _number(parts[2], operation)
    count = _number(parts[3], operation) if len(parts) == 4 else None
    return oid.decode("ascii"), origin, final, count


def parse_porcelain(data: bytes, fmt: ObjectFormat, *, operation: str) -> tuple[PorcelainLine, ...]:
    if not data:
        return ()
    rows = data.split(b"\n")
    if rows[-1] == b"":
        rows.pop()
    commit_paths: dict[str, RepoPath] = {}
    boundaries: set[str] = set()
    parsed: list[PorcelainLine] = []
    remaining = 0
    group_commit = ""
    group_path: RepoPath | None = None
    expected_origin = 0
    expected_final = 0
    current: tuple[str, int, int] | None = None
    ignored = False
    unblamable = False
    filename: RepoPath | None = None
    for row in rows:
        if current is None:
            oid, origin, final, count = _header(row, fmt, operation)
            if count is None:
                if remaining <= 0 or oid != group_commit:
                    raise ParseError("unexpected line in blame output", operation=operation)
                if origin != expected_origin or final != expected_final:
                    raise ParseError(
                        "line numbers out of order in blame output", operation=operation
                    )
            else:
                if remaining > 0:
                    raise ParseError("blame output group ended early", operation=operation)
                remaining = count
                group_commit = oid
                group_path = None
            if parsed and final != parsed[-1].final_line + 1:
                raise ParseError("line numbers out of order in blame output", operation=operation)
            current = (oid, origin, final)
            ignored = False
            unblamable = False
            filename = None
            continue
        if row.startswith(b"\t"):
            oid, origin, final = current
            if filename is not None:
                commit_paths[oid] = filename
                group_path = filename
            path = group_path or commit_paths.get(oid)
            if path is None:
                raise ParseError("blame output has no file name for a line", operation=operation)
            group_path = path
            parsed.append(
                PorcelainLine(
                    final, oid, path, origin, row[1:], ignored, unblamable, oid in boundaries
                )
            )
            remaining -= 1
            expected_origin = origin + 1
            expected_final = final + 1
            current = None
            continue
        key, _, value = row.partition(b" ")
        if key == b"filename":
            filename = RepoPath.from_bytes(unquote_path(value, operation=operation))
        elif key == b"boundary":
            boundaries.add(current[0])
        elif key == b"ignored":
            ignored = True
        elif key == b"unblamable":
            unblamable = True
        elif not key:
            raise ParseError("unexpected line in blame output", operation=operation)
    if current is not None or remaining != 0:
        raise ParseError("blame output ended early", operation=operation)
    return tuple(parsed)
