from __future__ import annotations

from collections.abc import Sequence

from git_repository_historian.models import (
    COMPLETE,
    BlameLine,
    BlameMode,
    BlameResult,
    Certainty,
    IgnoreRevsReport,
    LimitKind,
    LimitRecord,
    ObjectFormat,
    ObjectType,
    ReaderWarning,
    RepoPath,
    Snapshot,
    WarningCode,
)
from git_repository_historian.reader import _baseline
from git_repository_historian.reader._batch import batch_check
from git_repository_historian.reader._context import RepoContext
from git_repository_historian.reader._failures import classify_failure
from git_repository_historian.reader._files import TreeEntry, read_tree_entry
from git_repository_historian.reader._git_commands import BLAME_MODE_OPTIONS, cmd_blame
from git_repository_historian.reader._git_commands import BlameMode as CommandBlameMode
from git_repository_historian.reader._objects import read_objects
from git_repository_historian.reader.arguments import (
    check_line_range,
    check_object_id,
    check_repo_path,
)
from git_repository_historian.reader.blame_parser import PorcelainLine, parse_porcelain
from git_repository_historian.reader.coverage import (
    damaged_object_gap,
    missing_object_gap,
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
from git_repository_historian.reader.git import GitCommand

OPERATION = "blame"
IGNORE_REVS_FILE = b".git-blame-ignore-revs"
REGULAR_MODES = frozenset({b"100644", b"100755"})
TIME_KINDS = frozenset({LimitKind.COMMAND_TIME, LimitKind.SEMANTIC_BLAME_TIME, LimitKind.BULK_TIME})
MARKS_VERSION = (2, 23, 0)


def _mode(mode: BlameMode | str) -> BlameMode:
    if isinstance(mode, BlameMode):
        return mode
    if isinstance(mode, str):
        try:
            return BlameMode(mode)
        except ValueError:
            pass
    raise RequestError("unknown blame mode", operation=OPERATION)


def _range(start: int | None, end: int | None) -> tuple[int, int] | None:
    if start is None and end is None:
        return None
    if start is None or end is None:
        raise RequestError("give both start and end lines, or neither", operation=OPERATION)
    try:
        return check_line_range(start, end)
    except RequestError as error:
        raise RequestError(error.message, operation=OPERATION) from None


def _ignore_ids(ignore_revs: Sequence[str], fmt: ObjectFormat) -> list[str]:
    if isinstance(ignore_revs, (str, bytes)) or not isinstance(ignore_revs, Sequence):
        raise RequestError("ignore_revs must be a sequence of commit IDs", operation=OPERATION)
    found: list[str] = []
    for value in ignore_revs:
        try:
            oid = check_object_id(value, fmt)
        except RequestError as error:
            raise RequestError(error.message, operation=OPERATION) from None
        if oid not in found:
            found.append(oid)
    return found


def _check_commits(context: RepoContext, ids: list[str]) -> None:
    if not ids:
        return
    infos = batch_check(
        context.runner, ids, context.object_format, operation=f"{OPERATION}: ignored commits"
    )
    for oid in ids:
        if infos[oid].type is not ObjectType.COMMIT:
            raise RequestError(
                "an ignored revision is not a commit in this repository", operation=OPERATION
            )


def _line_count(data: bytes) -> int:
    count = data.count(b"\n")
    if data and not data.endswith(b"\n"):
        count += 1
    return count


def _parse_ignore_file(data: bytes, fmt: ObjectFormat) -> tuple[tuple[str, ...], int]:
    valid: list[str] = []
    invalid = 0
    for line in data.split(b"\n"):
        text = line.split(b"#", 1)[0].strip()
        if not text:
            continue
        if len(text) == fmt.hex_length and frozenset(b"0123456789abcdef").issuperset(text):
            oid = text.decode("ascii")
            if oid not in valid:
                valid.append(oid)
        else:
            invalid += 1
    return tuple(valid), invalid


def _ignore_revs_file(
    context: RepoContext, commit: str, ignored: Sequence[str]
) -> tuple[IgnoreRevsReport | None, ReaderWarning | None]:
    entry = read_tree_entry(context, commit, IGNORE_REVS_FILE, operation=OPERATION)
    if entry is None:
        return None, None
    skipped = ReaderWarning(
        WarningCode.BLAME_IGNORE_REVS_IGNORED,
        "the repository's blame ignore-revisions file could not be read and was not used",
        entry.object_id,
    )
    cap = context.limits.small_file_bytes
    if (
        entry.type != b"blob"
        or entry.mode not in REGULAR_MODES
        or entry.size is None
        or entry.size > cap
    ):
        return None, skipped
    found = read_objects(
        context.runner,
        [entry.object_id],
        context.object_format,
        keep=cap,
        operation=f"{OPERATION}: ignore-revisions file",
    )
    item = found[entry.object_id]
    if not item.present or not item.complete or item.type is not ObjectType.BLOB:
        return None, skipped
    valid, invalid = _parse_ignore_file(item.data, context.object_format)
    report = IgnoreRevsReport(
        RepoPath.from_bytes(IGNORE_REVS_FILE),
        valid,
        invalid,
        used=bool(set(valid) & set(ignored)),
    )
    warning = ReaderWarning(
        WarningCode.BLAME_IGNORE_REVS_FILE_PRESENT,
        "the repository has a blame ignore-revisions file; it is reported but not applied",
        entry.object_id,
    )
    return report, warning


def _checked_entry(context: RepoContext, commit: str, raw: bytes) -> TreeEntry:
    entry = read_tree_entry(context, commit, raw, operation=OPERATION)
    if entry is None:
        raise RequestError("the path is not in this commit", operation=OPERATION)
    if entry.type == b"tree":
        raise RequestError("the path is a folder, not a file", operation=OPERATION)
    if entry.type == b"commit":
        raise RequestError("the path is a submodule, not a file", operation=OPERATION)
    if entry.type != b"blob":
        raise ParseError("unexpected tree entry type from Git", operation=OPERATION)
    cap = context.limits.content_file_bytes
    if entry.size is not None and entry.size > cap:
        raise LimitReachedError(
            "the file is larger than the content size limit",
            LimitRecord(LimitKind.CONTENT_FILE_SIZE, cap, f"blob {entry.object_id}"),
            operation=OPERATION,
            object_id=entry.object_id,
        )
    return entry


def _run(
    context: RepoContext, command: GitCommand, *, needed: list[str], timeout: float | None
) -> bytes:
    runner = context.runner
    kind = LimitKind.COMMAND_TIME if timeout is None else LimitKind.SEMANTIC_BLAME_TIME
    result = runner.run(command, operation=OPERATION, timeout=timeout, time_limit_kind=kind)
    if result.returncode == 0:
        return result.stdout
    raise classify_failure(
        runner,
        operation=OPERATION,
        returncode=result.returncode,
        stderr=result.stderr,
        fmt=context.object_format,
        needed=needed,
    )


def _lines(
    parsed: tuple[PorcelainLine, ...], first: int, last: int, boundary: frozenset[str]
) -> tuple[BlameLine, ...]:
    if [line.final_line for line in parsed] != list(range(first, last + 1)):
        raise ParseError("blame output does not cover the requested lines", operation=OPERATION)
    return tuple(
        BlameLine(
            line.final_line,
            line.origin_commit,
            line.origin_path,
            line.origin_line,
            line.content,
            line.ignored,
            line.unblamable,
            line.boundary and line.origin_commit in boundary,
        )
        for line in parsed
    )


def blame(
    context: RepoContext,
    snapshot: Snapshot,
    path: str | bytes,
    revision: str,
    *,
    start: int | None,
    end: int | None,
    mode: BlameMode | str,
    ignore_revs: Sequence[str],
) -> BlameResult:
    commit = _baseline.resolve_in_snapshot(context, snapshot, revision, operation=OPERATION)
    raw = check_repo_path(path)
    requested = _mode(mode)
    line_range = _range(start, end)
    fmt = context.object_format
    limits = context.limits
    ignored = _ignore_ids(ignore_revs, fmt)
    template = CommandBlameMode.STRICT
    if requested is BlameMode.SEMANTIC:
        template = CommandBlameMode.SEMANTIC
    version = context.git.version
    marks_supported = version >= MARKS_VERSION
    try:
        entry = _checked_entry(context, commit, raw)
    except (MissingObjectError, DamagedObjectError) as error:
        ids = (error.object_id,) if error.object_id else ()
        tree_affected = f"commit {commit}"
        gap = (
            missing_object_gap(tree_affected, *ids)
            if isinstance(error, MissingObjectError)
            else damaged_object_gap(tree_affected, *ids)
        )
        return BlameResult(
            RepoPath.from_bytes(raw),
            commit,
            requested,
            BLAME_MODE_OPTIONS[template] + tuple(f"--ignore-rev={oid}" for oid in ignored),
            tuple(ignored),
            version,
            (),
            unknown(gap),
            marks_supported=marks_supported,
        )
    _check_commits(context, ignored)
    warnings: list[ReaderWarning] = []
    report, file_warning = _ignore_revs_file(context, commit, ignored)
    if file_warning is not None:
        warnings.append(file_warning)
    if ignored and not marks_supported:
        warnings.append(
            ReaderWarning(
                WarningCode.GIT_MARKS_UNSUPPORTED,
                "this Git version does not mark ignored or unblamable lines",
            )
        )

    def result(
        lines: tuple[BlameLine, ...],
        certainty: Certainty,
        used: CommandBlameMode = template,
        fallback: bool = False,
        extra: tuple[ReaderWarning, ...] = (),
    ) -> BlameResult:
        options = BLAME_MODE_OPTIONS[used] + tuple(f"--ignore-rev={oid}" for oid in ignored)
        return BlameResult(
            RepoPath.from_bytes(raw),
            commit,
            requested,
            options,
            tuple(ignored),
            version,
            lines,
            certainty,
            whitespace_only_fallback=fallback,
            marks_supported=marks_supported,
            ignore_revs_file=report,
            warnings=(*warnings, *extra),
        )

    affected = f"blob {entry.object_id}"
    missing = unknown(missing_object_gap(affected, entry.object_id))
    if entry.size is None:
        return result((), missing)
    found = read_objects(
        context.runner, [entry.object_id], fmt, keep=limits.content_file_bytes, operation=OPERATION
    )
    item = found[entry.object_id]
    if not item.present:
        return result((), missing)
    if item.type is not ObjectType.BLOB or not item.complete:
        raise ParseError("the file's content from Git is incomplete", operation=OPERATION)
    count = _line_count(item.data)
    if line_range is not None and line_range[1] > count:
        raise RequestError(f"the file has {count} lines", operation=OPERATION)
    first, last = line_range if line_range is not None else (1, count)
    if count == 0:
        return result((), COMPLETE)
    if last - first + 1 > limits.blame_lines:
        raise RequestError(
            f"too many lines to blame at once (limit {limits.blame_lines}); give a line range",
            operation=OPERATION,
        )
    needed = [commit, entry.object_id, *ignored]
    used = template
    fallback = False
    extra: tuple[ReaderWarning, ...] = ()

    def run(used: CommandBlameMode, timeout: float | None) -> bytes:
        command = cmd_blame(commit, raw, mode=used, line_range=line_range, ignore_revs=ignored)
        return _run(context, command, needed=needed, timeout=timeout)

    try:
        try:
            if template is CommandBlameMode.SEMANTIC:
                output = run(template, limits.semantic_blame_seconds)
            else:
                output = run(template, None)
        except LimitReachedError as error:
            if template is not CommandBlameMode.SEMANTIC or error.kind not in TIME_KINDS:
                raise
            used = CommandBlameMode.WHITESPACE
            fallback = True
            extra = (
                ReaderWarning(
                    WarningCode.BLAME_SEMANTIC_FALLBACK,
                    "semantic blame took too long; only whitespace changes were ignored",
                ),
            )
            output = run(used, limits.semantic_blame_fallback_seconds)
    except MissingObjectError as error:
        ids = (error.object_id,) if error.object_id else ()
        return result((), unknown(missing_object_gap(affected, *ids)), used, fallback, extra)
    except DamagedObjectError as error:
        ids = (error.object_id,) if error.object_id else ()
        return result((), unknown(damaged_object_gap(affected, *ids)), used, fallback, extra)
    parsed = parse_porcelain(output, fmt, operation=OPERATION)
    lines = _lines(parsed, first, last, frozenset(snapshot.shallow_boundary))
    unknown_origins = list(
        dict.fromkeys(line.origin_commit for line in lines if line.origin_unknown)
    )
    certainty = COMPLETE
    if unknown_origins:
        certainty = partial(shallow_gap(affected, *unknown_origins))
    return result(lines, certainty, used, fallback, extra)
