from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from git_repository_historian.models import ObjectFormat, ObjectType
from git_repository_historian.reader._batch import ObjectInfo, parse_batch_header, unique_ids
from git_repository_historian.reader._failures import classify_failure
from git_repository_historian.reader.errors import ParseError
from git_repository_historian.reader.git import (
    CancelToken,
    GitRunner,
    batch_object_records,
    cmd_cat_file_batch,
)

MAX_HEADER_BYTES = 4096


@dataclass(frozen=True, slots=True)
class ObjectData:
    object_id: str
    type: ObjectType | None
    size: int | None
    data: bytes

    @property
    def present(self) -> bool:
        return self.type is not None

    @property
    def complete(self) -> bool:
        return self.size is not None and len(self.data) == self.size


class BatchParser:
    def __init__(self, fmt: ObjectFormat, keep: int, operation: str) -> None:
        self._fmt = fmt
        self._keep = keep
        self._operation = operation
        self._buffer = bytearray()
        self._current: ObjectInfo | None = None
        self._remaining = 0
        self._kept = bytearray()
        self.objects: list[ObjectData] = []

    def feed(self, chunk: bytes) -> None:
        self._buffer += chunk
        while self._step():
            pass

    def _step(self) -> bool:
        if self._current is None:
            return self._read_header()
        if self._remaining:
            return self._read_body()
        return self._read_trailer()

    def _read_header(self) -> bool:
        end = self._buffer.find(b"\0")
        if end < 0:
            if len(self._buffer) > MAX_HEADER_BYTES:
                raise ParseError("object header from Git is too long", operation=self._operation)
            return False
        info = parse_batch_header(bytes(self._buffer[:end]), self._fmt, self._operation)
        del self._buffer[: end + 1]
        if info.type is None or info.size is None:
            self.objects.append(ObjectData(info.object_id, None, None, b""))
            return True
        self._current = info
        self._remaining = info.size
        self._kept = bytearray()
        return True

    def _read_body(self) -> bool:
        if not self._buffer:
            return False
        taken = min(len(self._buffer), self._remaining)
        room = self._keep - len(self._kept)
        if room > 0:
            self._kept += self._buffer[: min(taken, room)]
        del self._buffer[:taken]
        self._remaining -= taken
        return True

    def _read_trailer(self) -> bool:
        if not self._buffer:
            return False
        if self._buffer[:1] != b"\0":
            raise ParseError("object content from Git is not terminated", operation=self._operation)
        del self._buffer[:1]
        info = self._current
        assert info is not None
        self.objects.append(ObjectData(info.object_id, info.type, info.size, bytes(self._kept)))
        self._current = None
        return True

    def finish(self) -> None:
        if self._buffer or self._current is not None:
            raise ParseError("object output from Git ended early", operation=self._operation)


def read_objects(
    runner: GitRunner,
    ids: Iterable[str],
    fmt: ObjectFormat,
    *,
    keep: int,
    operation: str,
    cancel: CancelToken | None = None,
) -> dict[str, ObjectData]:
    wanted = unique_ids(ids)
    if not wanted:
        return {}
    parser = BatchParser(fmt, keep, operation)
    with runner.stream(
        cmd_cat_file_batch(),
        operation=operation,
        stdin=[batch_object_records(wanted, fmt)],
        cancel=cancel,
    ) as stream:
        for chunk in stream:
            parser.feed(chunk)
        returncode = stream.returncode
        stderr = stream.stderr
    if returncode != 0:
        raise classify_failure(
            runner,
            operation=operation,
            returncode=returncode,
            stderr=stderr,
            fmt=fmt,
            needed=wanted,
        )
    parser.finish()
    found = {item.object_id: item for item in parser.objects}
    if list(found) != wanted:
        raise ParseError("object output does not match the request", operation=operation)
    return found


def header_lines(data: bytes) -> tuple[list[bytes], int] | None:
    end = data.find(b"\n\n")
    if end < 0:
        return None
    return data[:end].split(b"\n"), end + 2
