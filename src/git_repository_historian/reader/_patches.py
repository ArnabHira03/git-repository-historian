from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import suppress
from typing import NoReturn

from git_repository_historian.models import (
    COMPLETE,
    FileChange,
    Gap,
    ObjectFormat,
    ObjectType,
    PatchEntry,
    PatchResult,
    PatchSkip,
    Snapshot,
)
from git_repository_historian.reader._batch import batch_check
from git_repository_historian.reader._commits import tree_of
from git_repository_historian.reader._context import RepoContext
from git_repository_historian.reader._git_input import object_id_lines
from git_repository_historian.reader._objects import read_objects
from git_repository_historian.reader._patch import OPERATION as PATCH
from git_repository_historian.reader._patch import (
    PatchMatcher,
    change_blobs,
    finish_patch,
    matched_files,
    object_gap,
    read_patch,
    truncation_gaps,
)
from git_repository_historian.reader._repo_state import COMMIT_HEADER_BYTES, commit_parents
from git_repository_historian.reader.coverage import (
    limit_gap,
    missing_object_gap,
    unknown,
    with_gaps,
)
from git_repository_historian.reader.errors import (
    BusyError,
    DamagedObjectError,
    GitFailureError,
    LimitReachedError,
    MissingObjectError,
    ParseError,
)
from git_repository_historian.reader.git import GitStream, cmd_diff_tree_bulk
from git_repository_historian.reader.patch_parser import PatchParser, parse_raw_changes

OPERATION = "patches"
BATCH_COMMITS = 200
_PAIRED = (b"R", b"C")


def read_patches(
    context: RepoContext, snapshot: Snapshot, commits: Sequence[str]
) -> Generator[PatchEntry, None, None]:
    for start in range(0, len(commits), BATCH_COMMITS):
        yield from _read_batch(context, snapshot, commits[start : start + BATCH_COMMITS])


def _read_batch(
    context: RepoContext, snapshot: Snapshot, commits: Sequence[str]
) -> Generator[PatchEntry, None, None]:
    parents, merges, absent = _ordinary_commits(context, snapshot, commits)
    changes = _readable_changes(context, list(parents))
    bulk = _BulkPatches(context, [sha for sha in commits if changes.get(sha)])
    try:
        for sha in commits:
            if sha in merges:
                yield PatchEntry(sha, None, PatchSkip.MERGE)
                continue
            if sha in absent:
                yield _unreadable(sha, missing_object_gap(PATCH, sha))
                continue
            found: PatchResult | None = None
            if sha in changes:
                listed = changes[sha]
                parent = parents[sha]
                found = (
                    bulk.read(sha, parent, listed)
                    if listed
                    else PatchResult(sha, parent, 1, (), COMPLETE)
                )
            yield _read_alone(context, snapshot, sha) if found is None else PatchEntry(sha, found)
    finally:
        bulk.close()


def _ordinary_commits(
    context: RepoContext, snapshot: Snapshot, commits: Sequence[str]
) -> tuple[dict[str, str | None], set[str], set[str]]:
    fmt = context.object_format
    objects = read_objects(
        context.runner, commits, fmt, keep=COMMIT_HEADER_BYTES, operation=OPERATION
    )
    boundary = frozenset(snapshot.shallow_boundary)
    parents: dict[str, str | None] = {}
    merges: set[str] = set()
    absent: set[str] = set()
    needed: dict[str, list[str]] = {}
    for sha, item in objects.items():
        if not item.present:
            absent.add(sha)
        if item.type is not ObjectType.COMMIT:
            continue
        try:
            found = commit_parents(item, operation=OPERATION)
        except ParseError:
            continue
        if len(found) > 1:
            merges.add(sha)
            continue
        tree = tree_of(item, fmt)
        if tree is None or sha in boundary:
            continue
        parents[sha] = found[0] if found else None
        needed[sha] = [tree, *found]
    infos = batch_check(
        context.runner, [oid for ids in needed.values() for oid in ids], fmt, operation=OPERATION
    )
    readable = {
        sha: parent
        for sha, parent in parents.items()
        if all(infos[oid].present for oid in needed[sha])
    }
    return readable, merges, absent


def _readable_changes(
    context: RepoContext, commits: list[str]
) -> dict[str, tuple[FileChange, ...]]:
    listed: dict[str, tuple[FileChange, ...]] = {}
    start = 0
    while start < len(commits):
        found, done = _list_changes(context, commits[start:])
        listed.update(found)
        start += done
    blobs = {
        sha: [oid for c in changes for oid in change_blobs(c)] for sha, changes in listed.items()
    }
    infos = batch_check(
        context.runner,
        [oid for ids in blobs.values() for oid in ids],
        context.object_format,
        operation=OPERATION,
    )
    largest = context.limits.diff_file_bytes
    return {
        sha: changes
        for sha, changes in listed.items()
        if all(infos[oid].present and (infos[oid].size or 0) <= largest for oid in blobs[sha])
    }


def _list_changes(
    context: RepoContext, commits: list[str]
) -> tuple[dict[str, tuple[FileChange, ...]], int]:
    fmt = context.object_format
    output = bytearray()
    try:
        with context.runner.stream(
            cmd_diff_tree_bulk(patch=False),
            operation=OPERATION,
            stdin=[object_id_lines(commits, fmt)],
        ) as stream:
            for chunk in stream:
                output += chunk
            returncode = stream.returncode
    except BusyError:
        raise
    except LimitReachedError:
        returncode = None
    parts = _split_listing(bytes(output), fmt)
    if returncode == 0 and [sha for sha, _ in parts] == commits:
        done = len(commits)
    else:
        usable = 0
        for (sha, _), expected in zip(parts, commits, strict=False):
            if sha != expected:
                break
            usable += 1
        parts = parts[: max(0, usable - 1)]
        done = len(parts) + 2
    found: dict[str, tuple[FileChange, ...]] = {}
    for sha, data in parts:
        with suppress(ParseError):
            found[sha] = parse_raw_changes(data, fmt, operation=OPERATION)
    return found, done


def _split_listing(output: bytes, fmt: ObjectFormat) -> list[tuple[str, bytes]]:
    tokens = output.split(b"\0")
    tokens.pop()
    found: list[tuple[str, bytes]] = []
    index = 0
    while index < len(tokens):
        header = tokens[index]
        if len(header) != fmt.hex_length or header.startswith(b":"):
            break
        index += 1
        start = index
        while index < len(tokens) and tokens[index].startswith(b":"):
            status = tokens[index].rpartition(b" ")[2]
            index += 3 if status.startswith(_PAIRED) else 2
        data = b"".join(token + b"\0" for token in tokens[start:index])
        found.append((header.decode("ascii", "replace"), data))
    return found


def _read_alone(context: RepoContext, snapshot: Snapshot, commit: str) -> PatchEntry:
    try:
        return PatchEntry(commit, read_patch(context, snapshot, commit, 1, None))
    except BusyError:
        raise
    except (MissingObjectError, DamagedObjectError) as error:
        gap = object_gap(error, commit)
    except LimitReachedError as error:
        assert error.limit is not None
        gap = limit_gap(error.limit)
    except (ParseError, GitFailureError):
        return PatchEntry(commit, None, PatchSkip.UNREADABLE)
    return _unreadable(commit, gap)


def _unreadable(commit: str, gap: Gap) -> PatchEntry:
    return PatchEntry(commit, PatchResult(commit, None, 1, (), unknown(gap)))


class _BulkPatches:
    def __init__(self, context: RepoContext, commits: list[str]) -> None:
        self._context = context
        self._commits = commits
        self._position = 0
        self._stream: GitStream | None = None
        self._buffer = b""

    def close(self) -> None:
        stream, self._stream, self._buffer = self._stream, None, b""
        if stream is not None:
            stream.close()

    def read(
        self, commit: str, parent: str | None, changes: tuple[FileChange, ...]
    ) -> PatchResult | None:
        try:
            return self._read(commit, parent, changes)
        except BusyError:
            raise
        except (LimitReachedError, ParseError):
            self.close()
            return None
        finally:
            self._position += 1

    def _read(
        self, commit: str, parent: str | None, changes: tuple[FileChange, ...]
    ) -> PatchResult:
        fmt = self._context.object_format
        stream = self._stream or self._open()
        header = commit.encode() + b"\n"
        while len(self._buffer) < len(header):
            chunk = next(stream, None)
            if chunk is None:
                self._fail()
            self._buffer += chunk
        if not self._buffer.startswith(header):
            self._fail()
        following = self._commits[self._position + 1 : self._position + 2]
        end = b"\n" + following[0].encode() + b"\n" if following else None
        parser = PatchParser(fmt, self._context.limits)
        matcher = PatchMatcher(list(changes), set())

        def feed(data: bytes) -> None:
            for parsed in parser.feed(data):
                matcher.add(parsed)

        data = self._buffer[len(header) - 1 :]
        skip = 1
        while True:
            found = -1 if end is None else data.find(end)
            if found >= 0:
                feed(data[skip : found + 1])
                self._buffer = data[found + 1 :]
                break
            cut = max(skip, len(data) - (0 if end is None else len(end)))
            if cut > skip:
                feed(data[skip:cut])
                data = data[cut:]
                skip = 0
            chunk = next(stream, None)
            if chunk is None:
                if end is not None or stream.returncode != 0:
                    self._fail()
                feed(data[skip:])
                self.close()
                break
            data += chunk
        truncation = finish_patch(parser, matcher, changes, parser.request_truncation)
        return PatchResult(
            commit,
            parent,
            1,
            tuple(matched_files(changes, matcher, truncation)),
            with_gaps(COMPLETE, *truncation_gaps(matcher, truncation)),
            truncation,
        )

    def _open(self) -> GitStream:
        wanted = self._commits[self._position :]
        stream = self._context.runner.stream(
            cmd_diff_tree_bulk(patch=True),
            operation=OPERATION,
            stdin=[object_id_lines(wanted, self._context.object_format)],
        )
        self._buffer = b""
        self._stream = stream
        return stream.__enter__()

    def _fail(self) -> NoReturn:
        raise ParseError("bulk patch output does not match the request", operation=OPERATION)
