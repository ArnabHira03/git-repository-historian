from __future__ import annotations

import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import NoReturn

from git_repository_historian.models import (
    COMPLETE,
    CandidatePath,
    Certainty,
    ChangeKind,
    FileChange,
    FileHistoryEntry,
    FileHistoryResult,
    Gap,
    LimitKind,
    LimitRecord,
    ObjectFormat,
    ObjectType,
    RepoPath,
    Snapshot,
)
from git_repository_historian.reader import _baseline
from git_repository_historian.reader._batch import batch_check
from git_repository_historian.reader._context import RepoContext, read_config_entries
from git_repository_historian.reader._failures import classify_failure, run_checked
from git_repository_historian.reader._files import read_tree_entry
from git_repository_historian.reader._objects import header_lines, read_objects
from git_repository_historian.reader._repo_state import (
    COMMIT_HEADER_BYTES,
    boundary_parents,
    has_promisor_packs,
)
from git_repository_historian.reader.arguments import check_repo_path
from git_repository_historian.reader.coverage import (
    damaged_object_gap,
    missing_object_gap,
    partial,
    partial_clone_configured,
    shallow_gap,
    unknown,
)
from git_repository_historian.reader.errors import (
    DamagedObjectError,
    MissingObjectError,
    ParseError,
    RequestError,
)
from git_repository_historian.reader.git import (
    RenameMode,
    cmd_diff_tree_candidate,
    cmd_log_file_history,
)
from git_repository_historian.reader.patch_parser import parse_raw_changes

OPERATION = "file history"
RECORD_START = 0x1E
ENTRY_START = ord(":")
NEWLINE = ord("\n")
HEADER_FIELDS = 3
MAX_TOKEN_BYTES = 1 << 20
MIN_CANDIDATE_SCORE = 30
SPOOL_BYTES = 8 << 20
PAIRED = (b"R", b"C")
MOVED = (ChangeKind.RENAMED, ChangeKind.COPIED)
EDITED = (ChangeKind.MODIFIED, ChangeKind.TYPE_CHANGED)
_START = "start"
_HEADER = "header"
_TERMINATOR = "terminator"
_AFTER = "after"
_ENTRIES = "entries"
_PATHS = "paths"


@dataclass(slots=True)
class _Group:
    commit: str
    parents: tuple[str, ...]
    tree: str
    wanted: bool
    blocks: list[bytes] = field(default_factory=list)


@dataclass(slots=True)
class _Pending:
    commit: str
    path: bytes
    change: ChangeKind
    parent: str | None
    previous_path: bytes | None = None
    score: int | None = None
    is_merge: bool = False
    others: tuple[bytes, ...] = ()
    boundary: bool = False
    blob: str | None = None
    other_objects: tuple[str, ...] = ()


class _RecordReader:
    def __init__(
        self, fmt: ObjectFormat, wanted: Callable[[str], bool], done: Callable[[_Group], None]
    ) -> None:
        self._hex = re.compile(rb"[0-9a-f]{%d}" % fmt.hex_length)
        self._wanted = wanted
        self._done = done
        self._buffer = bytearray()
        self._pos = 0
        self._state = _START
        self._fields: list[bytes] = []
        self._group: _Group | None = None
        self._block = bytearray()
        self._need = 0

    def feed(self, chunk: bytes) -> None:
        self._buffer += chunk
        while self._step():
            pass
        del self._buffer[: self._pos]
        self._pos = 0

    def finish(self) -> None:
        if self._pos < len(self._buffer) or self._state not in (_START, _AFTER, _ENTRIES):
            self._fail("file history output from Git ended early")
        if self._state != _START:
            self._close_record()
        self._close_group()

    def _fail(self, message: str) -> NoReturn:
        raise ParseError(message, operation=OPERATION)

    def _byte(self) -> int | None:
        if self._pos >= len(self._buffer):
            return None
        value = self._buffer[self._pos]
        self._pos += 1
        return value

    def _token(self) -> bytes | None:
        end = self._buffer.find(b"\0", self._pos)
        if end < 0:
            if len(self._buffer) - self._pos > MAX_TOKEN_BYTES:
                self._fail("field from Git is too long")
            return None
        token = bytes(self._buffer[self._pos : end])
        self._pos = end + 1
        return token

    def _step(self) -> bool:
        state = self._state
        if state == _HEADER:
            return self._read_header()
        if state == _PATHS:
            return self._read_path()
        value = self._byte()
        if value is None:
            return False
        if state == _START:
            if value != RECORD_START:
                self._fail("file history output from Git does not start with a record")
            self._state = _HEADER
        elif state == _TERMINATOR:
            if value != 0:
                self._fail("commit record from Git is not terminated")
            self._state = _AFTER
        elif value == RECORD_START:
            self._close_record()
            self._state = _HEADER
        elif state == _AFTER:
            if value != NEWLINE:
                self._fail("commit record from Git has unexpected trailing data")
            self._state = _ENTRIES
        elif value == ENTRY_START:
            return self._read_entry()
        else:
            self._fail("change entry from Git has an unknown form")
        return True

    def _read_header(self) -> bool:
        token = self._token()
        if token is None:
            return False
        self._fields.append(token)
        if len(self._fields) < HEADER_FIELDS:
            return True
        commit, parents, tree = self._fields
        self._fields = []
        parent_ids = tuple(parents.split(b" ")) if parents else ()
        if not all(self._hex.fullmatch(value) for value in (commit, tree, *parent_ids)):
            self._fail("commit record from Git is malformed")
        sha = commit.decode("ascii")
        if self._group is None or self._group.commit != sha:
            self._close_group()
            self._group = _Group(
                sha,
                tuple(value.decode("ascii") for value in parent_ids),
                tree.decode("ascii"),
                self._wanted(sha),
            )
        self._state = _TERMINATOR
        return True

    def _read_entry(self) -> bool:
        self._pos -= 1
        token = self._token()
        if token is None:
            return False
        parts = token[1:].split(b" ")
        if len(parts) != 5 or not parts[4]:
            self._fail("raw change entry from Git is malformed")
        self._need = 2 if parts[4][:1] in PAIRED else 1
        self._keep(token)
        self._state = _PATHS
        return True

    def _read_path(self) -> bool:
        token = self._token()
        if token is None:
            return False
        self._keep(token)
        self._need -= 1
        if self._need == 0:
            self._state = _ENTRIES
        return True

    def _keep(self, token: bytes) -> None:
        if self._group is not None and self._group.wanted:
            self._block += token
            self._block += b"\0"

    def _close_record(self) -> None:
        if self._group is not None and self._group.wanted:
            self._group.blocks.append(bytes(self._block))
        self._block = bytearray()

    def _close_group(self) -> None:
        group = self._group
        self._group = None
        if group is not None and group.wanted:
            self._done(group)


def _find(changes: tuple[FileChange, ...], path: bytes) -> FileChange | None:
    for change in changes:
        if (
            change.kind is not ChangeKind.DELETED
            and change.new_path is not None
            and change.new_path.raw == path
        ):
            return change
    return None


def _others(
    changes: tuple[FileChange, ...], skip: tuple[bytes | None, ...]
) -> dict[bytes, str | None]:
    found: dict[bytes, str | None] = {}
    for change in changes:
        if change.kind is ChangeKind.DELETED and change.old_path is not None:
            name = change.old_path.raw
        elif change.kind in EDITED and change.new_path is not None:
            name = change.new_path.raw
        else:
            continue
        if name not in skip:
            found[name] = change.old_object
    return found


class _Walker:
    def __init__(self, context: RepoContext, snapshot: Snapshot, commit: str, raw: bytes) -> None:
        self._context = context
        self._fmt = context.object_format
        self._boundary = frozenset(snapshot.shallow_boundary)
        self.wanted: dict[str, set[bytes]] = {commit: {raw}}
        self.pending: list[_Pending] = []

    def is_wanted(self, commit: str) -> bool:
        return commit in self.wanted

    def process(self, group: _Group) -> None:
        paths = self.wanted.pop(group.commit, set())
        if not paths:
            return
        sides = self._sides(group)
        for path in sorted(paths):
            if not group.parents:
                self._root(group, sides[0] if sides else (), path)
            elif len(group.parents) == 1:
                self._single(group, sides[0], path)
            else:
                self._merge(group, sides, path)

    def _parse(self, block: bytes) -> tuple[FileChange, ...]:
        return parse_raw_changes(block, self._fmt, operation=OPERATION)

    def _sides(self, group: _Group) -> list[tuple[FileChange, ...]]:
        blocks = [block for block in group.blocks if block]
        count = max(len(group.parents), 1)
        if len(blocks) == count:
            return [self._parse(block) for block in blocks]
        if len(blocks) > count:
            raise ParseError("file history from Git has too many change lists", operation=OPERATION)
        if len(group.parents) <= 1:
            return [() for _ in range(count)]
        trees = self._parent_trees(group.parents)
        differing = [
            index for index, parent in enumerate(group.parents) if trees[parent] != group.tree
        ]
        if len(differing) != len(blocks):
            raise ParseError(
                "file history from Git does not match the merge parents", operation=OPERATION
            )
        sides: list[tuple[FileChange, ...]] = [() for _ in group.parents]
        for index, block in zip(differing, blocks, strict=True):
            sides[index] = self._parse(block)
        return sides

    def _parent_trees(self, parents: tuple[str, ...]) -> dict[str, str]:
        objects = read_objects(
            self._context.runner,
            parents,
            self._fmt,
            keep=COMMIT_HEADER_BYTES,
            operation=OPERATION,
        )
        trees: dict[str, str] = {}
        for parent in dict.fromkeys(parents):
            item = objects[parent]
            if not item.present:
                raise MissingObjectError(
                    "a parent commit is not available here", operation=OPERATION, object_id=parent
                )
            if item.type is not ObjectType.COMMIT:
                raise ParseError("a parent is not a commit", operation=OPERATION)
            parsed = header_lines(item.data)
            lines = parsed[0] if parsed is not None else item.data.split(b"\n")
            tree = next((line[5:] for line in lines if line.startswith(b"tree ")), None)
            if tree is None:
                raise ParseError("commit header has no tree", operation=OPERATION)
            trees[parent] = tree.decode("ascii")
        return trees

    def _follow(self, parent: str, change: FileChange | None, path: bytes) -> None:
        if change is None:
            self.wanted.setdefault(parent, set()).add(path)
        elif change.kind in MOVED and change.old_path is not None:
            self.wanted.setdefault(parent, set()).add(change.old_path.raw)
        elif change.kind is not ChangeKind.ADDED:
            self.wanted.setdefault(parent, set()).add(path)

    def _root(self, group: _Group, changes: tuple[FileChange, ...], path: bytes) -> None:
        change = _find(changes, path)
        if change is None:
            raise ParseError(
                "file history from Git does not show where the file began", operation=OPERATION
            )
        self.pending.append(
            _Pending(
                group.commit,
                path,
                change.kind,
                None,
                boundary=group.commit in self._boundary,
            )
        )

    def _single(self, group: _Group, changes: tuple[FileChange, ...], path: bytes) -> None:
        parent = group.parents[0]
        change = _find(changes, path)
        self._follow(parent, change, path)
        if change is None:
            return
        previous = (
            change.old_path.raw if change.kind in MOVED and change.old_path is not None else None
        )
        others = (
            _others(changes, (path, previous))
            if change.kind in (ChangeKind.ADDED, ChangeKind.RENAMED)
            else {}
        )
        self.pending.append(
            _Pending(
                group.commit,
                path,
                change.kind,
                parent,
                previous,
                change.score if previous is not None else None,
                others=tuple(others),
                blob=change.new_object,
                other_objects=tuple(oid for oid in others.values() if oid is not None),
            )
        )

    def _merge(self, group: _Group, sides: list[tuple[FileChange, ...]], path: bytes) -> None:
        found = [_find(changes, path) for changes in sides]
        for parent, change in zip(group.parents, found, strict=True):
            self._follow(parent, change, path)
        first = found[0]
        if first is None or any(change is None for change in found):
            return
        previous = (
            first.old_path.raw if first.kind in MOVED and first.old_path is not None else None
        )
        self.pending.append(
            _Pending(
                group.commit,
                path,
                first.kind,
                None,
                previous,
                first.score if previous is not None else None,
                is_merge=True,
            )
        )


def _candidate_score(
    context: RepoContext, parent: str, commit: str, old: bytes, new: bytes
) -> int | None:
    result = run_checked(
        context.runner,
        cmd_diff_tree_candidate(parent, commit, old, new),
        operation=OPERATION,
        fmt=context.object_format,
        needed=[parent, commit],
    )
    for change in parse_raw_changes(result.stdout, context.object_format, operation=OPERATION):
        if (
            change.kind in MOVED
            and change.old_path is not None
            and change.new_path is not None
            and change.old_path.raw == old
            and change.new_path.raw == new
        ):
            return change.score
    return None


def _candidates(
    context: RepoContext, item: _Pending
) -> tuple[tuple[CandidatePath, ...], LimitRecord | None]:
    if item.parent is None or not item.others:
        return (), None
    cap = context.limits.candidate_paths_per_step
    found: list[CandidatePath] = []
    for old in item.others[:cap]:
        score = _candidate_score(context, item.parent, item.commit, old, item.path)
        if score is not None and score >= MIN_CANDIDATE_SCORE:
            found.append(CandidatePath(RepoPath.from_bytes(old), score, item.parent))
    rest = item.others[cap:]
    if not rest:
        return tuple(found), None
    found.extend(CandidatePath(RepoPath.from_bytes(old), None, item.parent) for old in rest)
    return tuple(found), LimitRecord(LimitKind.CANDIDATE_PATHS, cap, f"commit {item.commit}")


def _path_reused(context: RepoContext, parent: str, path: bytes) -> bool:
    runner = context.runner
    with runner.stream(
        cmd_log_file_history(parent, paths=[path]),
        operation=OPERATION,
        timeout=context.limits.bulk_seconds,
    ) as stream:
        for chunk in stream:
            if chunk:
                return True
        returncode = stream.returncode
        stderr = stream.stderr
    if returncode != 0:
        raise classify_failure(
            runner,
            operation=OPERATION,
            returncode=returncode,
            stderr=stderr,
            fmt=context.object_format,
            needed=[parent],
        )
    return False


def _walk(context: RepoContext, walker: _Walker, commit: str, renames: RenameMode) -> None:
    runner = context.runner
    with tempfile.SpooledTemporaryFile(max_size=SPOOL_BYTES) as spool:
        with runner.stream(
            cmd_log_file_history(commit, renames=renames),
            operation=OPERATION,
            timeout=context.limits.bulk_seconds,
        ) as stream:
            for chunk in stream:
                spool.write(chunk)
            returncode = stream.returncode
            stderr = stream.stderr
        if returncode != 0:
            raise classify_failure(
                runner,
                operation=OPERATION,
                returncode=returncode,
                stderr=stderr,
                fmt=context.object_format,
                needed=[commit],
            )
        spool.seek(0)
        reader = _RecordReader(context.object_format, walker.is_wanted, walker.process)
        size = max(context.limits.read_chunk_bytes, 1)
        while chunk := spool.read(size):
            reader.feed(chunk)
    reader.finish()


def _needed_objects(item: _Pending) -> tuple[str, ...]:
    if item.parent is None or not item.others:
        return ()
    found = list(item.other_objects)
    if item.blob is not None:
        found.append(item.blob)
    return tuple(found)


def _missing_content(context: RepoContext, pending: list[_Pending]) -> set[str]:
    ids = [oid for item in pending for oid in _needed_objects(item)]
    infos = batch_check(context.runner, ids, context.object_format, operation=OPERATION)
    return {oid for oid, info in infos.items() if not info.present}


def _finish(
    context: RepoContext, pending: list[_Pending], check_content: bool
) -> tuple[tuple[FileHistoryEntry, ...], list[Gap]]:
    gaps: list[Gap] = []
    entries: list[FileHistoryEntry] = []
    absent = _missing_content(context, pending) if check_content else set()
    for item in pending:
        change = item.change
        if item.boundary:
            missing = boundary_parents(context, (item.commit,)).missing_parents
            if missing:
                change = ChangeKind.UNKNOWN
                gaps.append(shallow_gap(f"commit {item.commit}", *missing))
        missing = tuple(dict.fromkeys(oid for oid in _needed_objects(item) if oid in absent))
        if missing:
            gaps.append(missing_object_gap(f"commit {item.commit}", *missing))
            candidates: tuple[CandidatePath, ...] = ()
            truncation: LimitRecord | None = None
        else:
            candidates, truncation = _candidates(context, item)
        reused = (
            change is ChangeKind.ADDED
            and item.parent is not None
            and _path_reused(context, item.parent, item.path)
        )
        entries.append(
            FileHistoryEntry(
                item.commit,
                RepoPath.from_bytes(item.path),
                change,
                item.parent,
                None if item.previous_path is None else RepoPath.from_bytes(item.previous_path),
                item.score,
                item.is_merge,
                candidates,
                truncation,
                reused,
            )
        )
    return tuple(entries), gaps


def _partial_clone(context: RepoContext) -> bool:
    return has_promisor_packs(context) or partial_clone_configured(read_config_entries(context))


def file_history(
    context: RepoContext, snapshot: Snapshot, path: str | bytes, revision: str
) -> FileHistoryResult:
    commit = _baseline.resolve_in_snapshot(context, snapshot, revision, operation=OPERATION)
    raw = check_repo_path(path)
    repo_path = RepoPath.from_bytes(raw)
    try:
        entry = read_tree_entry(context, commit, raw, operation=OPERATION)
    except MissingObjectError as error:
        gap = missing_object_gap(OPERATION, error.object_id or commit)
        return FileHistoryResult(repo_path, commit, (), False, unknown(gap))
    except DamagedObjectError as error:
        gap = damaged_object_gap(OPERATION, error.object_id or commit)
        return FileHistoryResult(repo_path, commit, (), False, unknown(gap))
    if entry is None:
        raise RequestError("the path is not in this commit", operation=OPERATION)
    if entry.type == b"tree":
        raise RequestError("the path is a folder", operation=OPERATION)
    exact = False
    try:
        try:
            walker = _Walker(context, snapshot, commit, raw)
            _walk(context, walker, commit, RenameMode.DETECT)
        except MissingObjectError:
            exact = True
            walker = _Walker(context, snapshot, commit, raw)
            _walk(context, walker, commit, RenameMode.EXACT)
    except MissingObjectError as error:
        gap = missing_object_gap(OPERATION, error.object_id or commit)
        return FileHistoryResult(repo_path, commit, (), False, unknown(gap))
    except DamagedObjectError:
        gap = damaged_object_gap(OPERATION, commit)
        return FileHistoryResult(repo_path, commit, (), False, unknown(gap))
    check_content = exact or _partial_clone(context)
    entries, gaps = _finish(context, walker.pending, check_content)
    certainty: Certainty = partial(*gaps) if gaps else COMPLETE
    ambiguous = any(item.candidates for item in entries)
    return FileHistoryResult(repo_path, commit, entries, ambiguous, certainty)
