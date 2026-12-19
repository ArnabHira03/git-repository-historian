from __future__ import annotations

from collections.abc import Callable, Iterable

from git_repository_historian.models import ObjectFormat
from git_repository_historian.reader.arguments import (
    check_object_id,
    check_repo_path,
    is_object_id_bytes,
)
from git_repository_historian.reader.errors import RequestError

MAX_RECORD_BYTES = 70_000


def check_id_record(record: bytes) -> None:
    if not is_object_id_bytes(record):
        raise RequestError("Git input line is not a full object ID")


def check_revision_record(record: bytes) -> None:
    check_id_record(record[1:] if record.startswith(b"^") else record)


def check_batch_record(record: bytes) -> None:
    oid, colon, path = record.partition(b":")
    check_id_record(oid)
    if colon:
        check_repo_path(path)


class RecordFilter:
    def __init__(self, separator: bytes, check: Callable[[bytes], None]) -> None:
        self._separator = separator
        self._check = check
        self._buffer = bytearray()

    def feed(self, chunk: bytes) -> bytes:
        self._buffer += chunk
        end = self._buffer.rfind(self._separator)
        if end < 0:
            if len(self._buffer) > MAX_RECORD_BYTES:
                raise RequestError("Git input record is too long")
            return b""
        ready = bytes(self._buffer[: end + 1])
        del self._buffer[: end + 1]
        for record in ready[:-1].split(self._separator):
            self._check(record)
        if len(self._buffer) > MAX_RECORD_BYTES:
            raise RequestError("Git input record is too long")
        return ready

    def finish(self) -> None:
        if self._buffer:
            raise RequestError("Git input does not end with a separator")


class PassThrough:
    def feed(self, chunk: bytes) -> bytes:
        return chunk

    def finish(self) -> None:
        return None


def object_id_lines(object_ids: Iterable[str], fmt: ObjectFormat) -> bytes:
    return b"".join(check_object_id(oid, fmt).encode() + b"\n" for oid in object_ids)


def revision_lines(include: Iterable[str], fmt: ObjectFormat, exclude: Iterable[str] = ()) -> bytes:
    parts = [check_object_id(oid, fmt).encode() + b"\n" for oid in include]
    parts += [b"^" + check_object_id(oid, fmt).encode() + b"\n" for oid in exclude]
    return b"".join(parts)


def batch_object_records(object_ids: Iterable[str], fmt: ObjectFormat) -> bytes:
    return b"".join(check_object_id(oid, fmt).encode() + b"\0" for oid in object_ids)


def batch_path_records(entries: Iterable[tuple[str, str | bytes]], fmt: ObjectFormat) -> bytes:
    return b"".join(
        check_object_id(oid, fmt).encode() + b":" + check_repo_path(path) + b"\0"
        for oid, path in entries
    )
