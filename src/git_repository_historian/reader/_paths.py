from __future__ import annotations

from git_repository_historian.models import CommitPaths, LimitKind, LimitRecord, Snapshot
from git_repository_historian.reader import _baseline, _repo_state
from git_repository_historian.reader._context import RepoContext
from git_repository_historian.reader._failures import run_checked
from git_repository_historian.reader._objects import read_objects
from git_repository_historian.reader.errors import LimitReachedError, ParseError
from git_repository_historian.reader.git import cmd_ls_tree_paths

OPERATION = "paths at"


def parse_paths(output: bytes, commit: str, limit: int) -> tuple[bytes, ...]:
    if not output:
        return ()
    if output.count(b"\0") > limit:
        raise LimitReachedError(
            "the commit has more paths than the limit",
            LimitRecord(LimitKind.COMMIT_PATHS, limit, f"commit {commit}"),
            operation=OPERATION,
            object_id=commit,
        )
    *paths, rest = output.split(b"\0")
    if rest or not all(paths):
        raise ParseError("unexpected path listing from Git", operation=OPERATION, object_id=commit)
    return tuple(paths)


def paths_at(context: RepoContext, snapshot: Snapshot, revision: str) -> CommitPaths:
    commit = _baseline.resolve_in_snapshot(context, snapshot, revision, operation=OPERATION)
    fmt = context.object_format
    item = read_objects(
        context.runner,
        [commit],
        fmt,
        keep=_repo_state.COMMIT_HEADER_BYTES,
        operation=OPERATION,
    )[commit]
    parents = _repo_state.commit_parents(item, operation=OPERATION)
    listed = run_checked(
        context.runner,
        cmd_ls_tree_paths(commit),
        operation=OPERATION,
        fmt=fmt,
        needed=[commit],
    )
    paths = parse_paths(listed.stdout, commit, context.limits.paths_per_commit)
    return CommitPaths(commit, parents, paths)
