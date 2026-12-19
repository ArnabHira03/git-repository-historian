from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from git_repository_historian.reader.arguments import (
    check_any_object_id,
    check_int,
    check_line_range,
    check_ref_name,
    check_repo_path,
    check_revision_text,
)
from git_repository_historian.reader.errors import RequestError

ALLOWED_SUBCOMMANDS = frozenset(
    {
        "version",
        "rev-parse",
        "symbolic-ref",
        "for-each-ref",
        "rev-list",
        "merge-base",
        "log",
        "diff-tree",
        "patch-id",
        "blame",
        "ls-tree",
        "cat-file",
        "config",
    }
)

RENAME_LIMIT = 1000
MAX_IGNORE_REVS = 10_000

COMMIT_FORMAT = (
    "%x1e%H%x00%P%x00%T%x00%an%x00%ae%x00%aN%x00%aE%x00%ad"
    "%x00%cn%x00%ce%x00%cN%x00%cE%x00%cd%x00%e%x00%B%x00"
)
FILE_HISTORY_FORMAT = "%x1e%H%x00%P%x00%T%x00"
LINE_HISTORY_FORMAT = "%x1e%H%x00%P%x00"
REFLOG_FORMAT = "%H%x00%gd%x00%gs"
SNAPSHOT_REF_FORMAT = "%(refname)%00%(objectname)%00%(symref)"
BATCH_CHECK_FORMAT = "%(objectname) %(objecttype) %(objectsize)"

DIFF_SAFETY = ("--no-ext-diff", "--no-textconv", "--no-color", "--diff-algorithm=myers")
PATCH_SHAPE = ("-U3", "--inter-hunk-context=0", "--src-prefix=a/", "--dst-prefix=b/")


class Scope(StrEnum):
    REPOSITORY = "repository"
    STANDALONE = "standalone"


class StdinKind(StrEnum):
    NONE = "none"
    OBJECT_IDS = "object_ids"
    REVISIONS = "revisions"
    BATCH = "batch"
    PATCH = "patch"


class RevParseQuery(StrEnum):
    OBJECT_FORMAT = "--show-object-format"
    IS_SHALLOW = "--is-shallow-repository"
    IS_BARE = "--is-bare-repository"
    ABSOLUTE_GIT_DIR = "--absolute-git-dir"
    COMMON_DIR = "--git-common-dir"


class ObjectKind(StrEnum):
    COMMIT = "commit"
    TAG = "tag"
    TREE = "tree"
    BLOB = "blob"


class LogChanges(StrEnum):
    NONE = "none"
    RAW_NO_RENAMES = "raw_no_renames"
    RAW_EXACT_RENAMES = "raw_exact_renames"
    RAW_RENAMES = "raw_renames"
    RAW_NUMSTAT_RENAMES = "raw_numstat_renames"


class RenameMode(StrEnum):
    OFF = "off"
    EXACT = "exact"
    DETECT = "detect"


class PatchIdMode(StrEnum):
    VERBATIM = "verbatim"
    STABLE = "stable"


class BlameMode(StrEnum):
    STRICT = "strict"
    SEMANTIC = "semantic"
    WHITESPACE = "whitespace"
    ORIGIN = "origin"


BLAME_MODE_OPTIONS: dict[BlameMode, tuple[str, ...]] = {
    BlameMode.STRICT: (),
    BlameMode.SEMANTIC: ("-w", "-M", "-C"),
    BlameMode.WHITESPACE: ("-w",),
    BlameMode.ORIGIN: ("-M", "-C", "-C"),
}

RENAME_OPTIONS: dict[RenameMode, tuple[str, ...]] = {
    RenameMode.OFF: ("--no-renames",),
    RenameMode.EXACT: ("-M100%", f"-l{RENAME_LIMIT}"),
    RenameMode.DETECT: ("-M", f"-l{RENAME_LIMIT}"),
}

LOG_CHANGE_OPTIONS: dict[LogChanges, tuple[str, ...]] = {
    LogChanges.NONE: ("--no-patch", "--diff-merges=off"),
    LogChanges.RAW_NO_RENAMES: ("--raw", "--no-renames"),
    LogChanges.RAW_EXACT_RENAMES: ("--raw", "-M100%", f"-l{RENAME_LIMIT}"),
    LogChanges.RAW_RENAMES: ("--raw", "-M", f"-l{RENAME_LIMIT}"),
    LogChanges.RAW_NUMSTAT_RENAMES: ("--raw", "--numstat", "-M", f"-l{RENAME_LIMIT}"),
}

_TEMPLATE_KEY = object()

Arg = str | bytes


@dataclass(frozen=True, slots=True)
class GitCommand:
    name: str
    subcommand: str
    args: tuple[Arg, ...]
    stdin_kind: StdinKind = StdinKind.NONE
    config: tuple[tuple[str, str], ...] = ()
    scope: Scope = Scope.REPOSITORY
    key: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.key is not _TEMPLATE_KEY:
            raise TypeError("GitCommand is built only by command templates")
        check_allowed(self)

    @property
    def needs_stdin(self) -> bool:
        return self.stdin_kind is not StdinKind.NONE


def check_allowed(command: GitCommand) -> None:
    if command.key is not _TEMPLATE_KEY:
        raise RequestError("command was not built by a template")
    if command.subcommand not in ALLOWED_SUBCOMMANDS:
        raise RequestError("Git subcommand is not allowed")
    if command.subcommand == "symbolic-ref" and command.args != ("--quiet", "HEAD"):
        raise RequestError("symbolic-ref may only read HEAD")
    if command.subcommand == "config" and command.scope is not Scope.STANDALONE:
        raise RequestError("config runs only outside the repository")


def _command(
    name: str,
    subcommand: str,
    args: Sequence[Arg],
    *,
    stdin: StdinKind = StdinKind.NONE,
    config: Sequence[tuple[str, str]] = (),
    scope: Scope = Scope.REPOSITORY,
) -> GitCommand:
    return GitCommand(
        name=name,
        subcommand=subcommand,
        args=tuple(args),
        stdin_kind=stdin,
        config=tuple(config),
        scope=scope,
        key=_TEMPLATE_KEY,
    )


def _oid(value: str) -> str:
    return check_any_object_id(value)


def _paths(paths: Sequence[str | bytes]) -> list[bytes]:
    if isinstance(paths, (str, bytes)):
        raise RequestError("paths must be a sequence")
    return [check_repo_path(path) for path in paths]


def cmd_version() -> GitCommand:
    return _command("version", "version", (), scope=Scope.STANDALONE)


def cmd_absolute_git_dir() -> GitCommand:
    return _command(
        "absolute_git_dir", "rev-parse", ("--absolute-git-dir",), scope=Scope.STANDALONE
    )


def cmd_config_list_file(path: Path) -> GitCommand:
    if not isinstance(path, Path) or not path.is_absolute():
        raise RequestError("configuration file path must be absolute")
    return _command(
        "config_list_file",
        "config",
        (b"--file=" + os.fsencode(path), "--no-includes", "--list", "-z"),
        scope=Scope.STANDALONE,
    )


def cmd_config_safe_directories() -> GitCommand:
    return _command(
        "config_safe_directories",
        "config",
        ("--includes", "--get-all", "-z", "safe.directory"),
        scope=Scope.STANDALONE,
    )


def cmd_rev_parse_query(*queries: RevParseQuery) -> GitCommand:
    if not queries:
        raise RequestError("no rev-parse query given")
    return _command(
        "rev_parse_query", "rev-parse", [RevParseQuery(query).value for query in queries]
    )


def cmd_resolve_commit(revision: str) -> GitCommand:
    text = check_revision_text(revision)
    return _command(
        "resolve_commit",
        "rev-parse",
        ("--verify", "--quiet", "--end-of-options", f"{text}^{{commit}}"),
    )


def cmd_resolve_ref(refname: str) -> GitCommand:
    name = check_ref_name(refname)
    return _command("resolve_ref", "rev-parse", ("--verify", "--quiet", "--end-of-options", name))


def cmd_symbolic_ref_head() -> GitCommand:
    return _command("symbolic_ref_head", "symbolic-ref", ("--quiet", "HEAD"))


def cmd_snapshot_refs() -> GitCommand:
    return _command(
        "snapshot_refs",
        "for-each-ref",
        ("--include-root-refs", f"--format={SNAPSHOT_REF_FORMAT}"),
    )


def cmd_cat_file_batch_check() -> GitCommand:
    return _command(
        "cat_file_batch_check",
        "cat-file",
        (f"--batch-check={BATCH_CHECK_FORMAT}", "--buffer", "-Z"),
        stdin=StdinKind.BATCH,
    )


def cmd_cat_file_batch() -> GitCommand:
    return _command(
        "cat_file_batch", "cat-file", ("--batch", "--buffer", "-Z"), stdin=StdinKind.BATCH
    )


def cmd_cat_file_object(kind: ObjectKind, object_id: str) -> GitCommand:
    return _command("cat_file_object", "cat-file", (ObjectKind(kind).value, _oid(object_id)))


def cmd_log_commits(
    changes: LogChanges = LogChanges.RAW_NUMSTAT_RENAMES, *, walk: bool = True
) -> GitCommand:
    args: list[Arg] = [
        "--stdin",
        "-z",
        "--no-decorate",
        "--no-abbrev",
        "--no-show-signature",
        "--date=raw",
        f"--format={COMMIT_FORMAT}",
        *DIFF_SAFETY,
        "--diff-merges=first-parent",
        *LOG_CHANGE_OPTIONS[LogChanges(changes)],
    ]
    if not walk:
        args.insert(0, "--no-walk=unsorted")
    return _command("log_commits", "log", args, stdin=StdinKind.REVISIONS)


def cmd_rev_list_missing() -> GitCommand:
    return _command(
        "rev_list_missing", "rev-list", ("--missing=print", "--stdin"), stdin=StdinKind.REVISIONS
    )


def cmd_rev_list() -> GitCommand:
    return _command("rev_list", "rev-list", ("--stdin",), stdin=StdinKind.REVISIONS)


def cmd_rev_list_left_right_count(left: str, right: str) -> GitCommand:
    return _command(
        "rev_list_left_right_count",
        "rev-list",
        ("--left-right", "--count", f"{_oid(left)}...{_oid(right)}", "--"),
    )


def cmd_merge_base_all(first: str, second: str) -> GitCommand:
    return _command("merge_base_all", "merge-base", ("--all", _oid(first), _oid(second)))


def cmd_merge_base_is_ancestor(ancestor: str, descendant: str) -> GitCommand:
    return _command(
        "merge_base_is_ancestor",
        "merge-base",
        ("--is-ancestor", _oid(ancestor), _oid(descendant)),
    )


def _diff_tree_endpoints(commit: str, parent: str | None) -> list[Arg]:
    if parent is None:
        return ["--root", _oid(commit)]
    return [_oid(parent), _oid(commit)]


def cmd_diff_tree_changes(
    commit: str,
    parent: str | None = None,
    *,
    renames: RenameMode = RenameMode.DETECT,
    line_counts: bool = False,
) -> GitCommand:
    args: list[Arg] = ["-r", "-z", "--no-commit-id", "--raw", *DIFF_SAFETY]
    if line_counts:
        args.append("--numstat")
    args += RENAME_OPTIONS[RenameMode(renames)]
    args += _diff_tree_endpoints(commit, parent)
    args.append("--")
    return _command("diff_tree_changes", "diff-tree", args)


def cmd_diff_tree_patch(
    commit: str,
    parent: str | None = None,
    *,
    paths: Sequence[str | bytes] = (),
    renames: RenameMode = RenameMode.DETECT,
) -> GitCommand:
    checked = _paths(paths)
    args: list[Arg] = [
        "-r",
        "-p",
        "--no-commit-id",
        "--full-index",
        *PATCH_SHAPE,
        *DIFF_SAFETY,
        *RENAME_OPTIONS[RenameMode(renames)],
        *_diff_tree_endpoints(commit, parent),
        "--",
        *checked,
    ]
    return _command("diff_tree_patch", "diff-tree", args)


def cmd_diff_tree_candidate(
    parent: str, commit: str, old_path: str | bytes, new_path: str | bytes
) -> GitCommand:
    old, new = _paths((old_path, new_path))
    args: list[Arg] = [
        "-r",
        "-z",
        "--no-commit-id",
        "--raw",
        *DIFF_SAFETY,
        "-M1%",
        "-C1%",
        f"-l{RENAME_LIMIT}",
        _oid(parent),
        _oid(commit),
        "--",
        old,
        new,
    ]
    return _command("diff_tree_candidate", "diff-tree", args)


def cmd_diff_tree_patches_stdin() -> GitCommand:
    args: list[Arg] = [
        "--stdin",
        "--root",
        "-r",
        "-p",
        "--full-index",
        *PATCH_SHAPE,
        *DIFF_SAFETY,
        "--no-renames",
    ]
    return _command("diff_tree_patches_stdin", "diff-tree", args, stdin=StdinKind.OBJECT_IDS)


def cmd_diff_tree_bulk(*, patch: bool) -> GitCommand:
    shape = ("-p", "--full-index", *PATCH_SHAPE) if patch else ("-z", "--raw")
    args: list[Arg] = [
        "--stdin",
        "--always",
        "--root",
        "-r",
        *shape,
        *DIFF_SAFETY,
        *RENAME_OPTIONS[RenameMode.DETECT],
    ]
    return _command("diff_tree_bulk", "diff-tree", args, stdin=StdinKind.OBJECT_IDS)


def cmd_patch_id(mode: PatchIdMode) -> GitCommand:
    return _command(
        "patch_id", "patch-id", (f"--{PatchIdMode(mode).value}",), stdin=StdinKind.PATCH
    )


def cmd_log_file_history(
    commit: str,
    *,
    paths: Sequence[str | bytes] = (),
    renames: RenameMode = RenameMode.DETECT,
) -> GitCommand:
    checked = _paths(paths)
    args: list[Arg] = [
        "-z",
        "--raw",
        *RENAME_OPTIONS[RenameMode(renames)],
        "--diff-merges=separate",
        "--topo-order",
        "--no-decorate",
        "--no-abbrev",
        "--no-show-signature",
        f"--format={FILE_HISTORY_FORMAT}",
        *DIFF_SAFETY,
        _oid(commit),
        "--",
        *checked,
    ]
    return _command("log_file_history", "log", args)


def cmd_log_line_history(commit: str, path: str | bytes, start: int, end: int) -> GitCommand:
    first, last = check_line_range(start, end)
    raw_path = check_repo_path(path)
    args: list[Arg] = [
        f"-L{first},{last}:".encode() + raw_path,
        "-M",
        f"-l{RENAME_LIMIT}",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        "--no-decorate",
        "--no-abbrev",
        "--no-show-signature",
        f"--format={LINE_HISTORY_FORMAT}",
        *DIFF_SAFETY,
        _oid(commit),
    ]
    return _command("log_line_history", "log", args)


def cmd_ls_tree_entry(commit: str, path: str | bytes) -> GitCommand:
    raw_path = check_repo_path(path)
    return _command(
        "ls_tree_entry",
        "ls-tree",
        ("-l", "-z", "--full-tree", _oid(commit), "--", raw_path),
    )


def cmd_ls_tree_paths(commit: str) -> GitCommand:
    return _command(
        "ls_tree_paths",
        "ls-tree",
        ("-r", "-z", "--name-only", "--full-tree", _oid(commit)),
    )


def cmd_blame(
    commit: str,
    path: str | bytes,
    *,
    mode: BlameMode = BlameMode.STRICT,
    line_range: tuple[int, int] | None = None,
    ignore_revs: Sequence[str] = (),
) -> GitCommand:
    raw_path = check_repo_path(path)
    if isinstance(ignore_revs, str):
        raise RequestError("ignore_revs must be a sequence")
    if len(ignore_revs) > MAX_IGNORE_REVS:
        raise RequestError("too many ignored commits")
    args: list[Arg] = [
        "--porcelain",
        "--no-textconv",
        "--no-ignore-revs-file",
        "--ignore-revs-file=",
    ]
    for oid in ignore_revs:
        args.append(f"--ignore-rev={_oid(oid)}")
    args += BLAME_MODE_OPTIONS[BlameMode(mode)]
    if line_range is not None:
        first, last = check_line_range(*line_range)
        args.append(f"-L{first},{last}")
    args += [_oid(commit), "--", raw_path]
    config = (
        ("blame.markIgnoredLines", "true"),
        ("blame.markUnblamableLines", "true"),
        ("blame.blankBoundary", "false"),
        ("blame.showRoot", "false"),
        ("blame.showEmail", "false"),
        ("blame.coloring", "none"),
    )
    return _command("blame", "blame", args, config=config)


def cmd_reflog_latest(refname: str, *, count: int = 1) -> GitCommand:
    name = check_ref_name(refname)
    number = check_int(count, minimum=1, maximum=1_000_000, name="count")
    args: list[Arg] = [
        "-g",
        f"--max-count={number}",
        "--date=unix",
        "--no-decorate",
        "--no-abbrev",
        f"--format={REFLOG_FORMAT}",
        "--end-of-options",
        name,
        "--",
    ]
    return _command("reflog_latest", "log", args)


TEMPLATES = (
    cmd_version,
    cmd_absolute_git_dir,
    cmd_config_list_file,
    cmd_config_safe_directories,
    cmd_rev_parse_query,
    cmd_resolve_commit,
    cmd_resolve_ref,
    cmd_symbolic_ref_head,
    cmd_snapshot_refs,
    cmd_cat_file_batch_check,
    cmd_cat_file_batch,
    cmd_cat_file_object,
    cmd_log_commits,
    cmd_rev_list_missing,
    cmd_rev_list,
    cmd_rev_list_left_right_count,
    cmd_merge_base_all,
    cmd_merge_base_is_ancestor,
    cmd_diff_tree_changes,
    cmd_diff_tree_patch,
    cmd_diff_tree_candidate,
    cmd_diff_tree_patches_stdin,
    cmd_diff_tree_bulk,
    cmd_patch_id,
    cmd_log_file_history,
    cmd_log_line_history,
    cmd_ls_tree_entry,
    cmd_ls_tree_paths,
    cmd_blame,
    cmd_reflog_latest,
)
