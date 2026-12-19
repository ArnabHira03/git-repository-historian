from __future__ import annotations

import re
from collections.abc import Iterable

from git_repository_historian.models import LimitKind, LimitRecord, ObjectFormat, ObjectType
from git_repository_historian.reader._batch import ObjectInfo, batch_check, unique_ids
from git_repository_historian.reader.errors import (
    DamagedObjectError,
    GitFailureError,
    LimitReachedError,
    MissingObjectError,
    ReaderError,
    RepositoryError,
)
from git_repository_historian.reader.git import (
    CancelToken,
    GitCommand,
    GitResult,
    GitRunner,
    ObjectKind,
    RevParseQuery,
    cmd_cat_file_object,
    cmd_rev_parse_query,
    stderr_reports_damaged_object,
    stderr_reports_out_of_memory,
)

_HEX = re.compile(rb"\b[0-9a-f]{40,64}\b")


def ids_in_stderr(stderr: bytes, fmt: ObjectFormat) -> list[str]:
    found = [match.decode("ascii") for match in _HEX.findall(stderr)]
    return [oid for oid in found if len(oid) == fmt.hex_length]


TREE_CHECK_COMMITS = 8


def _commit_tree(runner: GitRunner, commit: str, fmt: ObjectFormat, operation: str) -> str | None:
    try:
        result = runner.run(
            cmd_cat_file_object(ObjectKind.COMMIT, commit),
            operation=f"{operation}: commit tree check",
            max_output=64 * 1024,
        )
    except ReaderError:
        return None
    first = result.stdout.split(b"\n", 1)[0]
    if not result.ok or not first.startswith(b"tree "):
        return None
    tree = first[5:].decode("ascii", "replace")
    return tree if len(tree) == fmt.hex_length else None


def _missing_trees(
    runner: GitRunner, infos: dict[str, ObjectInfo], fmt: ObjectFormat, operation: str
) -> list[str]:
    commits = [oid for oid, info in infos.items() if info.type is ObjectType.COMMIT]
    trees = [
        tree
        for commit in commits[:TREE_CHECK_COMMITS]
        if (tree := _commit_tree(runner, commit, fmt, operation)) is not None
    ]
    if not trees:
        return []
    found = batch_check(runner, trees, fmt, operation=f"{operation}: object check")
    return [oid for oid in unique_ids(trees) if not found[oid].present]


def repository_opens(runner: GitRunner, *, operation: str) -> bool:
    try:
        result = runner.run(
            cmd_rev_parse_query(RevParseQuery.ABSOLUTE_GIT_DIR),
            operation=f"{operation}: repository check",
        )
    except ReaderError:
        return False
    return result.ok


def classify_failure(
    runner: GitRunner,
    *,
    operation: str,
    returncode: int | None,
    stderr: bytes,
    fmt: ObjectFormat,
    needed: Iterable[str] = (),
) -> ReaderError:
    if not repository_opens(runner, operation=operation):
        return RepositoryError("Git can no longer open the repository", operation=operation)
    if stderr_reports_out_of_memory(stderr):
        limit = LimitRecord(LimitKind.GIT_MEMORY, runner.limits.git_memory_bytes, operation)
        return LimitReachedError("Git ran out of memory", limit, operation=operation)
    if stderr_reports_damaged_object(stderr):
        return DamagedObjectError("Git reported a damaged object", operation=operation)
    wanted = unique_ids([*needed, *ids_in_stderr(stderr, fmt)])
    if wanted:
        infos = batch_check(runner, wanted, fmt, operation=f"{operation}: object check")
        missing = [oid for oid in wanted if not infos[oid].present]
        if not missing:
            missing = _missing_trees(runner, infos, fmt, operation)
        if missing:
            return MissingObjectError(
                f"{len(missing)} object(s) needed by the operation are not available here",
                operation=operation,
                object_id=missing[0],
            )
    status = "unknown" if returncode is None else str(returncode)
    return GitFailureError(f"Git failed with status {status}", operation=operation)


def run_checked(
    runner: GitRunner,
    command: GitCommand,
    *,
    operation: str,
    fmt: ObjectFormat,
    needed: Iterable[str] = (),
    stdin: bytes | None = None,
    accept: tuple[int, ...] = (0,),
    cancel: CancelToken | None = None,
    max_output: int | None = None,
) -> GitResult:
    result = runner.run(
        command, operation=operation, stdin=stdin, cancel=cancel, max_output=max_output
    )
    if result.returncode in accept:
        return result
    raise classify_failure(
        runner,
        operation=operation,
        returncode=result.returncode,
        stderr=result.stderr,
        fmt=fmt,
        needed=needed,
    )
