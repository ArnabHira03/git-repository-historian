from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from git_repository_historian.models import LimitKind, LimitRecord, ObjectFormat
from git_repository_historian.reader.access import AccessReport, check_access
from git_repository_historian.reader.arguments import is_object_id_bytes
from git_repository_historian.reader.errors import (
    LimitReachedError,
    ParseError,
    RepositoryChangedError,
    RepositoryError,
    UnsupportedGitError,
)
from git_repository_historian.reader.git import (
    GitExecutable,
    GitRunner,
    RevParseQuery,
    cmd_rev_parse_query,
    config_list_file,
    find_git,
    read_safe_directories,
    verify_trusted,
)
from git_repository_historian.reader.limits import Limits

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_FORMATS = {member.value: member for member in ObjectFormat}


@dataclass(slots=True)
class RepoContext:
    git: GitExecutable
    limits: Limits
    safe_directories: tuple[str, ...]
    allowed: tuple[Path, ...]
    report: AccessReport
    runner: GitRunner
    object_format: ObjectFormat

    @property
    def top(self) -> Path:
        return self.report.top

    @property
    def git_dir(self) -> Path:
        return self.report.git_dir

    @property
    def bare(self) -> bool:
        return self.report.top == self.report.git_dir


def _same_folder(first: Path, second: Path) -> bool:
    return os.path.realpath(first) == os.path.realpath(second)


def _access(
    git: GitExecutable, top: Path, allowed: tuple[Path, ...], limits: Limits
) -> AccessReport:
    reader = partial(config_list_file, git, limits=limits)
    return check_access(top, allowed, reader, limits=limits)


def read_object_format(runner: GitRunner) -> ObjectFormat:
    result = runner.run(
        cmd_rev_parse_query(RevParseQuery.OBJECT_FORMAT), operation="read object format"
    )
    if not result.ok:
        raise RepositoryError("Git could not read the repository", operation="read object format")
    text = result.stdout.decode("ascii", "replace").strip()
    if text not in _FORMATS:
        raise UnsupportedGitError(
            "repository uses an unsupported object format", operation="read object format"
        )
    return _FORMATS[text]


def open_repository(
    path: Path,
    allowed: tuple[Path, ...],
    limits: Limits,
    git_path: Path | None,
) -> RepoContext:
    git = find_git(git_path, limits=limits)
    safe = read_safe_directories(git, limits=limits)
    top = Path(os.path.abspath(path))
    report = _access(git, top, allowed, limits)
    trusted = verify_trusted(git, report.top, safe, limits=limits)
    if not _same_folder(trusted, report.git_dir):
        raise RepositoryError(
            "Git opened a different Git folder than the one checked", operation="open"
        )
    runner = GitRunner(git, report.git_dir, limits=limits, safe_directories=safe)
    fmt = read_object_format(runner)
    return RepoContext(git, limits, safe, allowed, report, runner, fmt)


def recheck_access(context: RepoContext) -> None:
    report = _access(context.git, context.report.top, context.allowed, context.limits)
    if not _same_folder(report.git_dir, context.report.git_dir) or not _same_folder(
        report.common_dir, context.report.common_dir
    ):
        raise RepositoryChangedError(
            "the repository's Git folder changed; open it again", operation="access check"
        )
    context.report = report


def read_config_entries(context: RepoContext) -> tuple[tuple[str, bytes], ...]:
    entries: list[tuple[str, bytes]] = []
    for path in context.report.config_files:
        entries.extend(config_list_file(context.git, path, limits=context.limits))
    return tuple(entries)


def read_repository_file(path: Path, cap: int, *, operation: str) -> bytes | None:
    try:
        fd = os.open(path, os.O_RDONLY | _NOFOLLOW | _NONBLOCK | _CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise RepositoryError("a repository file could not be read", operation=operation) from error
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RepositoryError("a repository file is not a regular file", operation=operation)
        chunks: list[bytes] = []
        size = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            size += len(chunk)
            if size > cap:
                raise LimitReachedError(
                    "a repository file is too large",
                    _output_limit(cap, operation),
                    operation=operation,
                )
            chunks.append(chunk)
    finally:
        os.close(fd)
    return b"".join(chunks)


def _output_limit(cap: int, operation: str) -> LimitRecord:
    return LimitRecord(LimitKind.COMMAND_OUTPUT, cap, operation)


def read_shallow_file(context: RepoContext) -> tuple[str, ...]:
    operation = "read shallow boundary"
    data = read_repository_file(
        context.report.common_dir / "shallow",
        context.limits.command_output_bytes,
        operation=operation,
    )
    if not data:
        return ()
    found: list[str] = []
    for line in data.split(b"\n"):
        if not line:
            continue
        if len(line) != context.object_format.hex_length or not is_object_id_bytes(line):
            raise ParseError("the shallow file has an invalid entry", operation=operation)
        found.append(line.decode("ascii"))
    return tuple(sorted(set(found)))
