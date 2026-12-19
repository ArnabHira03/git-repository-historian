from __future__ import annotations

from collections.abc import Sequence

from git_repository_historian.models import (
    COMPLETE,
    SUBMODULE_MODE,
    ChangeKind,
    FileChange,
    FilePatch,
    Gap,
    LimitKind,
    LimitRecord,
    PatchResult,
    ReaderWarning,
    RepoPath,
    Snapshot,
    WarningCode,
)
from git_repository_historian.reader import _baseline, _repo_state
from git_repository_historian.reader._batch import batch_check
from git_repository_historian.reader._context import RepoContext
from git_repository_historian.reader._failures import classify_failure, run_checked
from git_repository_historian.reader._objects import read_objects
from git_repository_historian.reader.arguments import check_repo_path
from git_repository_historian.reader.coverage import (
    damaged_object_gap,
    limit_gap,
    missing_object_gap,
    shallow_gap,
    unknown,
    with_gaps,
)
from git_repository_historian.reader.errors import (
    DamagedObjectError,
    MissingObjectError,
    ParseError,
    RequestError,
)
from git_repository_historian.reader.git import (
    RenameMode,
    cmd_diff_tree_changes,
    cmd_diff_tree_patch,
)
from git_repository_historian.reader.patch_parser import (
    ParsedFilePatch,
    PatchParser,
    parse_raw_changes,
)

OPERATION = "patch"
MAX_PATHSPEC = 5000

Key = tuple[bytes | None, bytes | None]


def _raw(value: RepoPath | None) -> bytes | None:
    return None if value is None else value.raw


def _change_key(change: FileChange) -> Key:
    return _raw(change.old_path), _raw(change.new_path)


def _parsed_key(parsed: ParsedFilePatch) -> Key:
    return _raw(parsed.old_path), _raw(parsed.new_path)


def _selected(change: FileChange, wanted: list[bytes]) -> bool:
    for side in _change_key(change):
        if side is None:
            continue
        for path in wanted:
            if side == path or side.startswith(path + b"/"):
                return True
    return False


def change_blobs(change: FileChange) -> list[str]:
    found: list[str] = []
    for oid, mode in (
        (change.old_object, change.old_mode),
        (change.new_object, change.new_mode),
    ):
        if oid is None or mode == SUBMODULE_MODE or not oid.strip("0"):
            continue
        found.append(oid)
    return found


def _check_parent(parent: int, count: int) -> int:
    if type(parent) is not int:
        raise RequestError("parent must be an integer", operation=OPERATION)
    if parent < 1 or parent > max(count, 1):
        raise RequestError("parent is out of range", operation=OPERATION)
    return parent


def _pathspec_calls(changes: list[FileChange]) -> list[list[bytes]]:
    calls: list[list[bytes]] = []
    current: list[bytes] = []
    for change in changes:
        group = list(dict.fromkeys(side for side in _change_key(change) if side is not None))
        if current and len(current) + len(group) > MAX_PATHSPEC:
            calls.append(current)
            current = []
        current.extend(group)
    if current:
        calls.append(current)
    return calls


def _is_half(parsed: ParsedFilePatch, change: FileChange) -> bool:
    if change.kind is not ChangeKind.TYPE_CHANGED:
        return False
    path = change.path.raw
    old, new = _parsed_key(parsed)
    return old in (path, None) and new in (path, None) and (old, new) != (None, None)


def _merge(change: FileChange, parts: list[ParsedFilePatch]) -> FilePatch:
    if len(parts) == 1:
        only = parts[0]
        return FilePatch(change, only.binary, tuple(only.hunks), only.raw, only.truncation)
    return FilePatch(
        change,
        any(part.binary for part in parts),
        tuple(hunk for part in parts for hunk in part.hunks),
        b"".join(part.raw for part in parts),
        next((part.truncation for part in parts if part.truncation is not None), None),
    )


class PatchMatcher:
    def __init__(self, expected: list[FileChange], skipped: set[Key]) -> None:
        self._expected = expected
        self._skipped = skipped
        self._index = 0
        self._pending: list[ParsedFilePatch] = []
        self.found: list[FilePatch] = []

    @property
    def reached(self) -> int:
        return len(self.found)

    def _flush(self) -> None:
        if self._pending:
            self.found.append(_merge(self._expected[self._index], self._pending))
            self._pending = []
            self._index += 1

    def add(self, parsed: ParsedFilePatch) -> None:
        if self._pending:
            change = self._expected[self._index]
            if _is_half(parsed, change) and len(self._pending) == 1:
                self._pending.append(parsed)
                self._flush()
                return
            self._flush()
        key = _parsed_key(parsed)
        if self._index < len(self._expected):
            change = self._expected[self._index]
            if key == _change_key(change) and change.kind is not ChangeKind.TYPE_CHANGED:
                self._pending.append(parsed)
                self._flush()
                return
            if key == _change_key(change) or _is_half(parsed, change):
                self._pending.append(parsed)
                if parsed.truncation is not None:
                    self._flush()
                return
        if key in self._skipped:
            return
        raise ParseError("patch output does not match the changed files", operation=OPERATION)

    def finish(self) -> None:
        self._flush()


def object_gap(error: MissingObjectError | DamagedObjectError, commit: str) -> Gap:
    ids = (error.object_id,) if error.object_id else (commit,)
    if isinstance(error, MissingObjectError):
        return missing_object_gap(OPERATION, *ids)
    return damaged_object_gap(OPERATION, *ids)


def finish_patch(
    parser: PatchParser,
    matcher: PatchMatcher,
    expected: Sequence[FileChange],
    truncation: LimitRecord | None,
) -> LimitRecord | None:
    if truncation is None:
        for parsed in parser.finish():
            matcher.add(parsed)
        truncation = parser.request_truncation
    matcher.finish()
    if truncation is None and matcher.reached != len(expected):
        raise ParseError("patch output does not match the changed files", operation=OPERATION)
    return truncation


def matched_files(
    expected: Sequence[FileChange], matcher: PatchMatcher, truncation: LimitRecord | None
) -> list[FilePatch]:
    cut = [
        FilePatch(change, False, (), b"", truncation=truncation)
        for change in expected[matcher.reached :]
    ]
    return [*matcher.found, *cut]


def truncation_gaps(matcher: PatchMatcher, truncation: LimitRecord | None) -> list[Gap]:
    gaps = [] if truncation is None else [limit_gap(truncation)]
    for found in matcher.found:
        if found.truncation is not None and found.truncation != truncation:
            gaps.append(limit_gap(found.truncation))
    return gaps


def _list_changes(
    context: RepoContext,
    commit: str,
    parent_id: str | None,
    renames: RenameMode,
    needed: list[str],
) -> bytes:
    listed = run_checked(
        context.runner,
        cmd_diff_tree_changes(commit, parent_id, renames=renames),
        operation=OPERATION,
        fmt=context.object_format,
        needed=needed,
    )
    return listed.stdout


def read_patch(
    context: RepoContext,
    snapshot: Snapshot,
    revision: str,
    parent: int,
    paths: Sequence[str | bytes] | None,
) -> PatchResult:
    runner = context.runner
    fmt = context.object_format
    wanted: list[bytes] | None = None
    if paths is not None:
        if isinstance(paths, (str, bytes)):
            raise RequestError("paths must be a sequence", operation=OPERATION)
        wanted = [check_repo_path(path) for path in paths]
    commit = _baseline.resolve_in_snapshot(context, snapshot, revision, operation=OPERATION)
    try:
        item = read_objects(
            runner, [commit], fmt, keep=_repo_state.COMMIT_HEADER_BYTES, operation=OPERATION
        )[commit]
        parents = _repo_state.commit_parents(item, operation=OPERATION)
    except (MissingObjectError, DamagedObjectError) as error:
        return PatchResult(commit, None, parent, (), unknown(object_gap(error, commit)))
    number = _check_parent(parent, len(parents))
    parent_id = parents[number - 1] if parents else None

    if parent_id is not None:
        info = batch_check(runner, [parent_id], fmt, operation=OPERATION)[parent_id]
        if not info.present:
            gap = (
                shallow_gap(OPERATION, commit)
                if commit in snapshot.shallow_boundary
                else missing_object_gap(OPERATION, parent_id)
            )
            return PatchResult(commit, parent_id, number, (), unknown(gap))

    needed = [commit] if parent_id is None else [commit, parent_id]
    gaps: list[Gap] = []
    warnings: list[ReaderWarning] = []
    renames = RenameMode.DETECT
    try:
        listed = _list_changes(context, commit, parent_id, renames, needed)
    except DamagedObjectError as error:
        return PatchResult(commit, parent_id, number, (), unknown(object_gap(error, commit)))
    except MissingObjectError as error:
        renames = RenameMode.EXACT
        try:
            listed = _list_changes(context, commit, parent_id, renames, needed)
        except (MissingObjectError, DamagedObjectError) as retry:
            return PatchResult(commit, parent_id, number, (), unknown(object_gap(retry, commit)))
        gaps.append(object_gap(error, commit))
        warnings.append(
            ReaderWarning(
                WarningCode.RENAME_DETECTION_REDUCED,
                "only exact renames were detected because file content is not available here",
            )
        )
    changes = list(parse_raw_changes(listed, fmt, operation=OPERATION))
    if wanted is not None:
        changes = [change for change in changes if _selected(change, wanted)]

    blob_ids = [oid for change in changes for oid in change_blobs(change)]
    infos = batch_check(runner, blob_ids, fmt, operation=OPERATION)
    patches: dict[int, FilePatch] = {}
    for index, change in enumerate(changes):
        blobs = change_blobs(change)
        missing = [oid for oid in blobs if not infos[oid].present]
        if missing:
            patches[index] = FilePatch(change, False, (), b"", content_missing=True)
            gaps.append(missing_object_gap(OPERATION, *missing))
            warnings.extend(
                ReaderWarning(
                    WarningCode.CONTENT_MISSING,
                    "a file's content is not available here",
                    object_id=oid,
                )
                for oid in missing
            )
            continue
        large = [oid for oid in blobs if (infos[oid].size or 0) > context.limits.diff_file_bytes]
        if large:
            patches[index] = FilePatch(change, False, (), b"", too_large=True)
            for oid in large:
                record = LimitRecord(
                    LimitKind.DIFF_FILE_SIZE, context.limits.diff_file_bytes, f"blob {oid}"
                )
                gaps.append(limit_gap(record))

    remaining = [index for index in range(len(changes)) if index not in patches]
    expected = [changes[index] for index in remaining]
    skipped = {_change_key(found.change) for found in patches.values()}
    truncation: LimitRecord | None = None
    if expected:
        if wanted is None and not patches:
            calls: list[list[bytes]] = [[]]
        else:
            calls = _pathspec_calls(expected)
        parser = PatchParser(fmt, context.limits, operation=OPERATION)
        matcher = PatchMatcher(expected, skipped)
        for spec in calls:
            command = cmd_diff_tree_patch(commit, parent_id, paths=spec, renames=renames)
            with runner.stream(command, operation=OPERATION) as stream:
                for chunk in stream:
                    for parsed in parser.feed(chunk):
                        matcher.add(parsed)
                    if parser.request_truncation is not None:
                        stream.close()
                        break
                returncode = stream.returncode
                stderr = stream.stderr
            truncation = parser.request_truncation
            if truncation is not None:
                break
            if returncode != 0:
                raise classify_failure(
                    runner,
                    operation=OPERATION,
                    returncode=returncode,
                    stderr=stderr,
                    fmt=fmt,
                    needed=needed,
                )
        truncation = finish_patch(parser, matcher, expected, truncation)
        for index, found in zip(
            remaining, matched_files(expected, matcher, truncation), strict=True
        ):
            patches[index] = found
        gaps.extend(truncation_gaps(matcher, truncation))

    files = tuple(patches[index] for index in range(len(changes)))
    return PatchResult(
        commit,
        parent_id,
        number,
        files,
        with_gaps(COMPLETE, *gaps),
        truncation,
        tuple(warnings),
    )
