from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from git_repository_historian.models import ObjectFormat, ObjectType
from git_repository_historian.reader.errors import GitFailureError, ParseError
from git_repository_historian.reader.git import (
    CancelToken,
    GitRunner,
    batch_object_records,
    cmd_cat_file_batch_check,
)

_TYPES = {member.value.encode(): member for member in ObjectType}


@dataclass(frozen=True, slots=True)
class ObjectInfo:
    object_id: str
    type: ObjectType | None
    size: int | None

    @property
    def present(self) -> bool:
        return self.type is not None


def unique_ids(ids: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(ids))


def parse_batch_header(header: bytes, fmt: ObjectFormat, operation: str) -> ObjectInfo:
    parts = header.split(b" ")
    oid = parts[0].decode("ascii", "replace")
    if len(oid) != fmt.hex_length:
        raise ParseError("unexpected object header from Git", operation=operation)
    if len(parts) == 2 and parts[1] == b"missing":
        return ObjectInfo(oid, None, None)
    if len(parts) != 3 or parts[1] not in _TYPES or not parts[2].isdigit():
        raise ParseError("unexpected object header from Git", operation=operation)
    return ObjectInfo(oid, _TYPES[parts[1]], int(parts[2]))


def batch_check(
    runner: GitRunner,
    ids: Iterable[str],
    fmt: ObjectFormat,
    *,
    operation: str,
    cancel: CancelToken | None = None,
) -> dict[str, ObjectInfo]:
    wanted = unique_ids(ids)
    if not wanted:
        return {}
    result = runner.run(
        cmd_cat_file_batch_check(),
        operation=operation,
        stdin=batch_object_records(wanted, fmt),
        cancel=cancel,
    )
    if not result.ok:
        raise GitFailureError("object check failed", operation=operation)
    records = result.stdout.split(b"\0")
    if records[-1] != b"" or len(records) - 1 != len(wanted):
        raise ParseError("object check output does not match the request", operation=operation)
    found: dict[str, ObjectInfo] = {}
    for oid, record in zip(wanted, records[:-1], strict=True):
        info = parse_batch_header(record, fmt, operation)
        if info.object_id != oid:
            raise ParseError("object check output is out of order", operation=operation)
        found[oid] = info
    return found
