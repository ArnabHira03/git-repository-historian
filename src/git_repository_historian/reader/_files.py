from __future__ import annotations

import re
from dataclasses import dataclass

from git_repository_historian.models import (
    FileContent,
    LimitKind,
    LimitRecord,
    ObjectFormat,
    ObjectType,
    RepoPath,
    Snapshot,
)
from git_repository_historian.reader import _baseline
from git_repository_historian.reader._context import RepoContext
from git_repository_historian.reader._failures import classify_failure
from git_repository_historian.reader._objects import read_objects
from git_repository_historian.reader.arguments import check_repo_path
from git_repository_historian.reader.errors import (
    LimitReachedError,
    MissingObjectError,
    ParseError,
    RequestError,
)
from git_repository_historian.reader.git import cmd_ls_tree_entry

OPERATION = "file at"
_HEX = re.compile(rb"\b[0-9a-f]{40,64}\b")


@dataclass(frozen=True, slots=True)
class TreeEntry:
    mode: bytes
    type: bytes
    object_id: str
    size: int | None


def _ids_in(stderr: bytes, fmt: ObjectFormat) -> list[str]:
    found = [match.decode("ascii") for match in _HEX.findall(stderr)]
    return [oid for oid in found if len(oid) == fmt.hex_length]


def _parse_entry(output: bytes, raw: bytes, fmt: ObjectFormat, operation: str) -> TreeEntry:
    records = output.split(b"\0")
    if len(records) != 2 or records[1] != b"":
        raise ParseError("unexpected tree listing from Git", operation=operation)
    header, tab, name = records[0].partition(b"\t")
    parts = header.split()
    if not tab or name != raw or len(parts) != 4:
        raise ParseError("unexpected tree listing from Git", operation=operation)
    mode, kind, oid_raw, size_raw = parts
    oid = oid_raw.decode("ascii", "replace")
    if len(oid) != fmt.hex_length or not re.fullmatch(r"[0-9a-f]+", oid):
        raise ParseError("unexpected tree listing from Git", operation=operation)
    size = int(size_raw) if size_raw.isdigit() else None
    return TreeEntry(mode, kind, oid, size)


def read_tree_entry(
    context: RepoContext, commit: str, raw: bytes, *, operation: str
) -> TreeEntry | None:
    runner = context.runner
    fmt = context.object_format
    result = runner.run(cmd_ls_tree_entry(commit, raw), operation=operation)
    if result.returncode != 0:
        raise classify_failure(
            runner,
            operation=operation,
            returncode=result.returncode,
            stderr=result.stderr,
            fmt=fmt,
            needed=[commit, *_ids_in(result.stderr, fmt)],
        )
    if not result.stdout:
        return None
    return _parse_entry(result.stdout, raw, fmt, operation)


def file_at(
    context: RepoContext, snapshot: Snapshot, path: str | bytes, revision: str
) -> FileContent:
    commit = _baseline.resolve_in_snapshot(context, snapshot, revision, operation=OPERATION)
    raw = check_repo_path(path)
    runner = context.runner
    fmt = context.object_format
    limits = context.limits
    entry = read_tree_entry(context, commit, raw, operation=OPERATION)
    if entry is None:
        raise RequestError("the path is not in this commit", operation=OPERATION)
    if entry.type == b"tree":
        raise RequestError("the path is a folder, not a file", operation=OPERATION)
    if entry.type == b"commit":
        raise RequestError("the path is a submodule, not a file", operation=OPERATION)
    if entry.type != b"blob":
        raise ParseError("unexpected tree entry type from Git", operation=OPERATION)
    if entry.size is None:
        raise MissingObjectError(
            "the file's content is not available here",
            operation=OPERATION,
            object_id=entry.object_id,
        )
    cap = limits.content_file_bytes
    if entry.size > cap:
        raise LimitReachedError(
            "the file is larger than the content size limit",
            LimitRecord(LimitKind.CONTENT_FILE_SIZE, cap, f"blob {entry.object_id}"),
            operation=OPERATION,
            object_id=entry.object_id,
        )
    found = read_objects(runner, [entry.object_id], fmt, keep=cap, operation=OPERATION)
    item = found[entry.object_id]
    if not item.present:
        raise MissingObjectError(
            "the file's content is not available here",
            operation=OPERATION,
            object_id=entry.object_id,
        )
    if item.type is not ObjectType.BLOB or not item.complete or item.size is None:
        raise ParseError("the file's content from Git is incomplete", operation=OPERATION)
    return FileContent(RepoPath.from_bytes(raw), commit, entry.object_id, item.data, item.size)
