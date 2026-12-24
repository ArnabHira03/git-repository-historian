from __future__ import annotations

import os
import re
import stat
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType

from git_repository_historian.models import LimitKind, LimitRecord
from git_repository_historian.reader._git_commands import (
    ALLOWED_SUBCOMMANDS,
    BATCH_CHECK_FORMAT,
    COMMIT_FORMAT,
    FILE_HISTORY_FORMAT,
    LINE_HISTORY_FORMAT,
    REFLOG_FORMAT,
    SNAPSHOT_REF_FORMAT,
    TEMPLATES,
    BlameMode,
    GitCommand,
    LogChanges,
    ObjectKind,
    PatchIdMode,
    RenameMode,
    RevParseQuery,
    Scope,
    StdinKind,
    check_allowed,
    cmd_absolute_git_dir,
    cmd_blame,
    cmd_cat_file_batch,
    cmd_cat_file_batch_check,
    cmd_cat_file_object,
    cmd_config_list_file,
    cmd_config_safe_directories,
    cmd_diff_tree_bulk,
    cmd_diff_tree_candidate,
    cmd_diff_tree_changes,
    cmd_diff_tree_patch,
    cmd_diff_tree_patches_stdin,
    cmd_log_commits,
    cmd_log_file_history,
    cmd_log_line_history,
    cmd_ls_tree_entry,
    cmd_ls_tree_paths,
    cmd_merge_base_all,
    cmd_merge_base_is_ancestor,
    cmd_patch_id,
    cmd_reflog_latest,
    cmd_resolve_commit,
    cmd_resolve_ref,
    cmd_rev_list,
    cmd_rev_list_left_right_count,
    cmd_rev_list_missing,
    cmd_rev_parse_query,
    cmd_snapshot_refs,
    cmd_symbolic_ref_head,
    cmd_version,
)
from git_repository_historian.reader._git_input import (
    PassThrough,
    RecordFilter,
    batch_object_records,
    batch_path_records,
    check_batch_record,
    check_id_record,
    check_revision_record,
    object_id_lines,
    revision_lines,
)
from git_repository_historian.reader._git_process import (
    CancelToken,
    Deadline,
    Execution,
    InputFilter,
    ProcessSpec,
    SlotPool,
)
from git_repository_historian.reader.arguments import HEX_DIGITS
from git_repository_historian.reader.errors import (
    GitFailureError,
    LimitReachedError,
    NotARepositoryError,
    RepositoryError,
    RequestError,
    UnsupportedGitError,
    UntrustedRepositoryError,
)
from git_repository_historian.reader.limits import Limits

__all__ = [
    "ALLOWED_SUBCOMMANDS",
    "BATCH_CHECK_FORMAT",
    "COMMIT_FORMAT",
    "ENVIRONMENT_KEYS",
    "FILE_HISTORY_FORMAT",
    "LINE_HISTORY_FORMAT",
    "MIN_GIT_VERSION",
    "NULL_DEVICE",
    "REFLOG_FORMAT",
    "SNAPSHOT_REF_FORMAT",
    "STANDARD_GIT_LOCATIONS",
    "TEMPLATES",
    "BlameMode",
    "CancelToken",
    "Deadline",
    "GitCommand",
    "GitExecutable",
    "GitResult",
    "GitRunner",
    "GitStream",
    "LogChanges",
    "ObjectKind",
    "PatchIdMode",
    "RenameMode",
    "RevParseQuery",
    "StdinKind",
    "batch_object_records",
    "batch_path_records",
    "build_environment",
    "cmd_absolute_git_dir",
    "cmd_blame",
    "cmd_cat_file_batch",
    "cmd_cat_file_batch_check",
    "cmd_cat_file_object",
    "cmd_config_list_file",
    "cmd_config_safe_directories",
    "cmd_diff_tree_bulk",
    "cmd_diff_tree_candidate",
    "cmd_diff_tree_changes",
    "cmd_diff_tree_patch",
    "cmd_diff_tree_patches_stdin",
    "cmd_log_commits",
    "cmd_log_file_history",
    "cmd_log_line_history",
    "cmd_ls_tree_entry",
    "cmd_ls_tree_paths",
    "cmd_merge_base_all",
    "cmd_merge_base_is_ancestor",
    "cmd_patch_id",
    "cmd_reflog_latest",
    "cmd_resolve_commit",
    "cmd_resolve_ref",
    "cmd_rev_list",
    "cmd_rev_list_left_right_count",
    "cmd_rev_list_missing",
    "cmd_rev_parse_query",
    "cmd_snapshot_refs",
    "cmd_symbolic_ref_head",
    "cmd_version",
    "config_list_file",
    "find_git",
    "object_id_lines",
    "read_safe_directories",
    "revision_lines",
    "stderr_reports_damaged_object",
    "stderr_reports_out_of_memory",
    "verify_trusted",
]

MIN_GIT_VERSION = (2, 45, 0)
STANDARD_GIT_LOCATIONS: tuple[Path, ...] = (
    Path("/usr/bin/git"),
    Path("/usr/local/bin/git"),
    Path("/opt/homebrew/bin/git"),
    Path("/opt/local/bin/git"),
    Path("/bin/git"),
)
NULL_DEVICE = os.devnull
ENVIRONMENT_KEYS = frozenset(
    {
        "GIT_CONFIG_NOSYSTEM",
        "GIT_CONFIG_GLOBAL",
        "GIT_ATTR_NOSYSTEM",
        "GIT_NO_LAZY_FETCH",
        "GIT_ALLOW_PROTOCOL",
        "GIT_OPTIONAL_LOCKS",
        "GIT_NO_REPLACE_OBJECTS",
        "GIT_GRAFT_FILE",
        "GIT_TERMINAL_PROMPT",
        "GIT_LITERAL_PATHSPECS",
        "LC_ALL",
        "GIT_CONFIG_COUNT",
    }
)
VERSION_PATTERN = re.compile(rb"^git version (\d+)\.(\d+)(?:\.(\d+))?")
OUT_OF_MEMORY_MARKERS = (b"out of memory", b"cannot allocate memory", b"mmap failed")
DAMAGE_MARKERS = (
    b"corrupt",
    b"inflate",
    b"unable to unpack",
    b"hash mismatch",
    b"bad object",
    b"invalid object",
    b"is not a valid",
)
UNTRUSTED_MARKER = b"dubious ownership"


@dataclass(frozen=True, slots=True)
class GitExecutable:
    path: Path
    version: tuple[int, int, int]


@dataclass(frozen=True, slots=True)
class GitResult:
    returncode: int
    stdout: bytes
    stderr: bytes

    @property
    def ok(self) -> bool:
        return self.returncode == 0


def stderr_reports_out_of_memory(stderr: bytes) -> bool:
    lowered = stderr.lower()
    return any(marker in lowered for marker in OUT_OF_MEMORY_MARKERS)


def stderr_reports_damaged_object(stderr: bytes) -> bool:
    lowered = stderr.lower()
    return any(marker in lowered for marker in DAMAGE_MARKERS)


def build_environment(safe_directories: tuple[str, ...]) -> dict[str, str]:
    env = {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": NULL_DEVICE,
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_GRAFT_FILE": NULL_DEVICE,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_LITERAL_PATHSPECS": "1",
        "LC_ALL": "C",
        "GIT_CONFIG_COUNT": str(len(safe_directories)),
    }
    for index, value in enumerate(safe_directories):
        if not isinstance(value, str) or "\0" in value:
            raise RepositoryError("safe.directory entry cannot be forwarded")
        env[f"GIT_CONFIG_KEY_{index}"] = "safe.directory"
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    return env


def _repository_config(mailmap_blob: str | None, limits: Limits) -> list[tuple[str, str]]:
    return [
        ("advice.graftFileDeprecated", "false"),
        ("core.attributesFile", NULL_DEVICE),
        ("diff.orderFile", NULL_DEVICE),
        ("core.commitGraph", "false"),
        ("core.bigFileThreshold", str(limits.diff_file_bytes)),
        ("core.fsmonitor", "false"),
        ("core.untrackedCache", "false"),
        ("core.quotePath", "true"),
        ("color.ui", "false"),
        ("color.diff", "false"),
        ("log.showSignature", "false"),
        ("log.showRoot", "true"),
        ("log.follow", "false"),
        ("log.decorate", "false"),
        ("log.abbrevCommit", "false"),
        ("log.mailmap", "false"),
        ("diff.noprefix", "false"),
        ("diff.mnemonicPrefix", "false"),
        ("diff.relative", "false"),
        ("diff.algorithm", "myers"),
        ("diff.renames", "false"),
        ("diff.renameLimit", "1000"),
        ("diff.context", "3"),
        ("diff.interHunkContext", "0"),
        ("diff.suppressBlankEmpty", "false"),
        ("diff.indentHeuristic", "true"),
        ("diff.colorMoved", "false"),
        ("diff.ignoreSubmodules", "none"),
        ("diff.submodule", "short"),
        ("i18n.logOutputEncoding", "UTF-8"),
        ("mailmap.file", ""),
        ("mailmap.blob", mailmap_blob or ""),
        ("gc.auto", "0"),
        ("maintenance.auto", "false"),
        ("protocol.allow", "never"),
    ]


def _config_args(pairs: Iterable[tuple[str, str]]) -> list[str]:
    args: list[str] = []
    for key, value in pairs:
        args += ["-c", f"{key}={value}"]
    return args


def _check_mailmap_blob(value: str | None) -> str | None:
    if value is None:
        return None
    oid, colon, path = value.partition(":")
    if len(oid) not in (40, 64) or not HEX_DIGITS.issuperset(oid) or (colon and path != ".mailmap"):
        raise RequestError("mailmap blob must be a full object ID, optionally with :.mailmap")
    return value


def _input_filter(kind: StdinKind) -> InputFilter:
    if kind is StdinKind.OBJECT_IDS:
        return RecordFilter(b"\n", check_id_record)
    if kind is StdinKind.REVISIONS:
        return RecordFilter(b"\n", check_revision_record)
    if kind is StdinKind.BATCH:
        return RecordFilter(b"\0", check_batch_record)
    return PassThrough()


def _standalone(
    git: GitExecutable,
    command: GitCommand,
    *,
    env: dict[str, str],
    cwd: str,
    limits: Limits,
    operation: str,
    max_output: int | None = None,
) -> GitResult:
    check_allowed(command)
    argv: tuple[str | bytes, ...] = (
        str(git.path),
        "--no-pager",
        *_config_args(command.config),
        command.subcommand,
        *command.args,
    )
    execution = Execution(
        [ProcessSpec(argv, env, cwd)],
        operation=operation,
        limits=limits,
        timeout=limits.command_seconds,
        time_kind=LimitKind.COMMAND_TIME,
        max_output=limits.command_output_bytes if max_output is None else max_output,
        cancel=None,
        stdin=None,
        input_filter=None,
        slots=None,
    )
    output = bytearray()
    try:
        execution.start()
        execution.drain(output.extend)
    finally:
        execution.close()
    return GitResult(execution.returncodes[0], bytes(output), execution.stderr())


def _check_owner_and_mode(path: Path, info: os.stat_result) -> None:
    if info.st_uid not in (0, os.getuid()):
        raise UnsupportedGitError(f"Git executable or its folder has an untrusted owner: {path}")
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise UnsupportedGitError(f"Git executable or its folder is writable by others: {path}")


def _parse_version(output: bytes) -> tuple[int, int, int] | None:
    match = VERSION_PATTERN.match(output.strip())
    if match is None:
        return None
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch or b"0")


def find_git(configured: Path | None = None, *, limits: Limits | None = None) -> GitExecutable:
    if configured is not None:
        if not Path(configured).is_absolute():
            raise UnsupportedGitError("configured Git path must be absolute")
        candidate = Path(configured)
    else:
        found = next((p for p in STANDARD_GIT_LOCATIONS if os.path.lexists(p)), None)
        if found is None:
            raise UnsupportedGitError("Git was not found in any standard location")
        candidate = found
    try:
        resolved = candidate.resolve(strict=True)
        info = resolved.stat()
        folder_info = resolved.parent.stat()
    except OSError as error:
        raise UnsupportedGitError(f"Git executable cannot be resolved: {candidate}") from error
    if not stat.S_ISREG(info.st_mode) or not os.access(resolved, os.X_OK):
        raise UnsupportedGitError(f"Git path is not an executable file: {resolved}")
    _check_owner_and_mode(resolved, info)
    _check_owner_and_mode(resolved.parent, folder_info)
    probe = GitExecutable(resolved, (0, 0, 0))
    try:
        result = _standalone(
            probe,
            cmd_version(),
            env=build_environment(()),
            cwd="/",
            limits=limits or Limits(),
            operation="version",
            max_output=4096,
        )
    except Exception as error:
        raise UnsupportedGitError(f"Git version could not be read: {resolved}") from error
    version = _parse_version(result.stdout) if result.returncode == 0 else None
    if version is None:
        raise UnsupportedGitError(f"Git version could not be read: {resolved}")
    if version < MIN_GIT_VERSION:
        needed = ".".join(map(str, MIN_GIT_VERSION))
        found_text = ".".join(map(str, version))
        raise UnsupportedGitError(f"Git {found_text} is too old; {needed} or newer is required")
    return GitExecutable(resolved, version)


def _expand_home(value: str, home: str | None) -> str:
    if home and (value == "~" or value.startswith("~/")):
        return home + value[1:]
    if value.startswith("~"):
        return os.path.expanduser(value)
    return value


def read_safe_directories(
    git: GitExecutable,
    *,
    limits: Limits | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    source = os.environ if environ is None else environ
    env = build_environment(())
    del env["GIT_CONFIG_NOSYSTEM"]
    del env["GIT_CONFIG_GLOBAL"]
    env["GIT_DIR"] = NULL_DEVICE
    home = source.get("HOME")
    for key in ("HOME", "XDG_CONFIG_HOME"):
        value = source.get(key)
        if value is not None:
            env[key] = value
    result = _standalone(
        git,
        cmd_config_safe_directories(),
        env=env,
        cwd="/",
        limits=limits or Limits(),
        operation="read_safe_directories",
    )
    if result.returncode == 1 and not result.stdout:
        return ()
    values = result.stdout.split(b"\0")
    if result.returncode != 0 or values[-1] != b"":
        raise RepositoryError("safe.directory settings could not be read")
    entries = [_expand_home(raw.decode("utf-8", "surrogateescape"), home) for raw in values[:-1]]
    return tuple(entries)


def config_list_file(
    git: GitExecutable, path: Path, *, limits: Limits
) -> tuple[tuple[str, bytes], ...]:
    env = build_environment(())
    env["GIT_DIR"] = NULL_DEVICE
    try:
        result = _standalone(
            git,
            cmd_config_list_file(path),
            env=env,
            cwd="/",
            limits=limits,
            operation="config_list_file",
        )
    except RequestError as error:
        raise RepositoryError("configuration file could not be read") from error
    except RepositoryError:
        raise
    except Exception as error:
        raise RepositoryError("configuration file could not be read") from error
    if result.returncode != 0:
        raise RepositoryError("configuration file could not be read")
    records = result.stdout.split(b"\0")
    if records[-1] != b"":
        raise RepositoryError("configuration file listing is malformed")
    entries: list[tuple[str, bytes]] = []
    for record in records[:-1]:
        key, _newline, value = record.partition(b"\n")
        entries.append((key.decode("utf-8", "surrogateescape"), value))
    return tuple(entries)


def verify_trusted(
    git: GitExecutable,
    top: Path,
    safe_directories: tuple[str, ...],
    *,
    limits: Limits | None = None,
) -> Path:
    if not top.is_absolute():
        raise NotARepositoryError("repository path must be absolute")
    try:
        result = _standalone(
            git,
            cmd_absolute_git_dir(),
            env=build_environment(safe_directories),
            cwd=os.fspath(top),
            limits=limits or Limits(),
            operation="verify_trusted",
        )
    except GitFailureError as error:
        raise NotARepositoryError("not a Git repository", operation="verify_trusted") from error
    if result.returncode != 0:
        if UNTRUSTED_MARKER in result.stderr:
            raise UntrustedRepositoryError(
                "Git refuses this repository because it is owned by someone else; "
                "add it to safe.directory to trust it",
                operation="verify_trusted",
            )
        raise NotARepositoryError("not a Git repository", operation="verify_trusted")
    lines = result.stdout.split(b"\n")
    if len(lines) != 2 or lines[1] != b"" or not lines[0].startswith(b"/"):
        raise NotARepositoryError("Git returned no repository folder", operation="verify_trusted")
    return Path(os.fsdecode(lines[0]))


class GitStream:
    def __init__(self, execution: Execution) -> None:
        self._execution = execution
        self._entered = False
        self._done = False

    def __enter__(self) -> GitStream:
        if self._entered:
            raise RuntimeError("stream already started")
        self._entered = True
        self._execution.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def __iter__(self) -> Iterator[bytes]:
        return self

    def __next__(self) -> bytes:
        if not self._entered:
            raise RuntimeError("stream must be used in a with block")
        if self._done:
            raise StopIteration
        try:
            chunk = self._execution.read_chunk()
        except BaseException:
            self._done = True
            self._execution.close()
            raise
        if chunk is None:
            self._done = True
            self._execution.close()
            raise StopIteration
        return chunk

    def close(self) -> None:
        self._done = True
        self._execution.close()

    @property
    def finished(self) -> bool:
        return self._execution.finished

    @property
    def returncode(self) -> int | None:
        codes = self._execution.returncodes
        return codes[-1] if codes else None

    @property
    def stderr(self) -> bytes:
        return self._execution.stderr()

    @property
    def pids(self) -> tuple[int, ...]:
        return self._execution.pids


class GitRunner:
    def __init__(
        self,
        git: GitExecutable,
        git_dir: Path,
        *,
        limits: Limits,
        safe_directories: tuple[str, ...],
        mailmap_blob: str | None = None,
        deadline: Deadline | None = None,
        _slots: SlotPool | None = None,
    ) -> None:
        if not git_dir.is_absolute():
            raise RepositoryError("Git folder must be an absolute path")
        self.git = git
        self.git_dir = git_dir
        self.limits = limits
        self.safe_directories = tuple(safe_directories)
        self.mailmap_blob = _check_mailmap_blob(mailmap_blob)
        self.deadline = deadline
        self._env = build_environment(self.safe_directories)
        self._slots = _slots or SlotPool(limits.git_processes)

    @property
    def free_slots(self) -> int:
        return self._slots.free

    def with_mailmap(self, blob: str | None) -> GitRunner:
        return GitRunner(
            self.git,
            self.git_dir,
            limits=self.limits,
            safe_directories=self.safe_directories,
            mailmap_blob=blob,
            deadline=self.deadline,
            _slots=self._slots,
        )

    def within(self, deadline: Deadline) -> GitRunner:
        return GitRunner(
            self.git,
            self.git_dir,
            limits=self.limits,
            safe_directories=self.safe_directories,
            mailmap_blob=self.mailmap_blob,
            deadline=deadline,
            _slots=self._slots,
        )

    def _allowed(self, seconds: float, kind: LimitKind, operation: str) -> float:
        if self.deadline is None:
            return seconds
        if self.deadline.passed:
            raise LimitReachedError(
                "no time is left for Git",
                LimitRecord(kind, self.deadline.seconds, operation),
                operation=operation,
            )
        return min(seconds, self.deadline.remaining)

    def argv(self, command: GitCommand) -> tuple[str | bytes, ...]:
        check_allowed(command)
        if command.scope is not Scope.REPOSITORY:
            raise RequestError("command does not run inside the repository")
        config = [*_repository_config(self.mailmap_blob, self.limits), *command.config]
        return (
            str(self.git.path),
            "--no-pager",
            "--bare",
            b"--git-dir=" + os.fsencode(self.git_dir),
            *_config_args(config),
            command.subcommand,
            *command.args,
        )

    def _spec(self, command: GitCommand) -> ProcessSpec:
        return ProcessSpec(self.argv(command), dict(self._env), os.fspath(self.git_dir))

    def _check_stdin(self, command: GitCommand, has_stdin: bool) -> None:
        if has_stdin != command.needs_stdin:
            raise RequestError("Git input does not match the command template")

    def run(
        self,
        command: GitCommand,
        *,
        operation: str,
        stdin: bytes | None = None,
        timeout: float | None = None,
        max_output: int | None = None,
        cancel: CancelToken | None = None,
        time_limit_kind: LimitKind = LimitKind.COMMAND_TIME,
    ) -> GitResult:
        self._check_stdin(command, stdin is not None)
        data: tuple[bytes, ...] | None = None
        if stdin is not None:
            checker = _input_filter(command.stdin_kind)
            data = (checker.feed(bytes(stdin)),)
            checker.finish()
        execution = Execution(
            [self._spec(command)],
            operation=operation,
            limits=self.limits,
            timeout=self._allowed(
                self.limits.command_seconds if timeout is None else timeout,
                time_limit_kind,
                operation,
            ),
            time_kind=time_limit_kind,
            max_output=self.limits.command_output_bytes if max_output is None else max_output,
            cancel=cancel,
            stdin=data,
            input_filter=None,
            slots=self._slots,
        )
        output = bytearray()
        try:
            execution.start()
            execution.drain(output.extend)
        finally:
            execution.close()
        return GitResult(execution.returncodes[0], bytes(output), execution.stderr())

    def stream(
        self,
        command: GitCommand,
        *,
        operation: str,
        stdin: Iterable[bytes] | None = None,
        timeout: float | None = None,
        cancel: CancelToken | None = None,
        max_output: int | None = None,
        time_limit_kind: LimitKind = LimitKind.BULK_TIME,
    ) -> GitStream:
        self._check_stdin(command, stdin is not None)
        execution = Execution(
            [self._spec(command)],
            operation=operation,
            limits=self.limits,
            timeout=self._allowed(
                self.limits.bulk_seconds if timeout is None else timeout, time_limit_kind, operation
            ),
            time_kind=time_limit_kind,
            max_output=max_output,
            cancel=cancel,
            stdin=stdin,
            input_filter=_input_filter(command.stdin_kind) if stdin is not None else None,
            slots=self._slots,
        )
        return GitStream(execution)

    def pipeline(
        self,
        first: GitCommand,
        second: GitCommand,
        *,
        operation: str,
        stdin: bytes | None = None,
        timeout: float | None = None,
        max_output: int | None = None,
        cancel: CancelToken | None = None,
        time_limit_kind: LimitKind = LimitKind.BULK_TIME,
    ) -> tuple[GitResult, GitResult]:
        self._check_stdin(first, stdin is not None)
        if second.stdin_kind is not StdinKind.PATCH:
            raise RequestError("second command of a pipeline must read a patch")
        data: tuple[bytes, ...] | None = None
        if stdin is not None:
            checker = _input_filter(first.stdin_kind)
            data = (checker.feed(bytes(stdin)),)
            checker.finish()
        execution = Execution(
            [self._spec(first), self._spec(second)],
            operation=operation,
            limits=self.limits,
            timeout=self._allowed(
                self.limits.bulk_seconds if timeout is None else timeout, time_limit_kind, operation
            ),
            time_kind=time_limit_kind,
            max_output=self.limits.command_output_bytes if max_output is None else max_output,
            cancel=cancel,
            stdin=data,
            input_filter=None,
            slots=self._slots,
        )
        output = bytearray()
        try:
            execution.start()
            execution.drain(output.extend)
        finally:
            execution.close()
        first_code, second_code = execution.returncodes
        return (
            GitResult(first_code, b"", execution.stderr(0)),
            GitResult(second_code, bytes(output), execution.stderr(1)),
        )
