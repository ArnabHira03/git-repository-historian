from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import Final

from git_repository_historian.models import (
    ChosenCommit,
    Commit,
    CommitDetail,
    CommitReading,
    CommitText,
    Completeness,
    Gap,
    LimitKind,
    LimitRecord,
    ObjectType,
    Reachability,
    Snapshot,
)
from git_repository_historian.reader._batch import batch_check, unique_ids
from git_repository_historian.reader._context import RepoContext
from git_repository_historian.reader._failures import classify_failure, repository_opens
from git_repository_historian.reader._git_input import batch_object_records, revision_lines
from git_repository_historian.reader._refs import reachable_tips, read_refs
from git_repository_historian.reader._repo_state import has_promisor_packs
from git_repository_historian.reader.coverage import (
    damaged_object_gap,
    limit_gap,
    missing_object_gap,
)
from git_repository_historian.reader.errors import (
    BusyError,
    DamagedObjectError,
    GitFailureError,
    LimitReachedError,
    MissingObjectError,
    ParseError,
    ReaderError,
    RepositoryError,
)
from git_repository_historian.reader.git import (
    GitRunner,
    LogChanges,
    cmd_cat_file_batch_check,
    cmd_log_commits,
    cmd_rev_list,
)
from git_repository_historian.reader.log_parser import LogParser

OPERATION: Final = "chosen commits"
BATCH_COMMITS: Final = 200


def read_chosen_commits(
    context: RepoContext, runner: GitRunner, snapshot: Snapshot, commits: Sequence[str]
) -> tuple[ChosenCommit, ...]:
    bounded = dataclasses.replace(context, runner=runner)
    wanted = unique_ids(commits)
    reading = _Reading(bounded)
    for start in range(0, len(wanted), BATCH_COMMITS):
        reading.read(wanted[start : start + BATCH_COMMITS])
    reached = _reachability(bounded, snapshot, list(reading.found))
    return tuple(
        ChosenCommit(sha, CommitReading.FOUND, reading.found[sha], reached[sha])
        if sha in reading.found
        else reading.lost[sha]
        for sha in wanted
    )


class _Reading:
    def __init__(self, context: RepoContext) -> None:
        self._runner = context.runner
        self._fmt = context.object_format
        self._partial = has_promisor_packs(context)
        self.found: dict[str, CommitText] = {}
        self.lost: dict[str, ChosenCommit] = {}

    def read(self, ids: list[str]) -> None:
        try:
            infos = batch_check(self._runner, ids, self._fmt, operation=OPERATION)
        except BusyError:
            raise
        except (LimitReachedError, GitFailureError, ParseError) as error:
            if self._stopped(ids, error):
                return
            for half in _halves(ids):
                self.read(half)
            return
        present: list[str] = []
        for sha in ids:
            info = infos[sha]
            if info.type is ObjectType.COMMIT:
                present.append(sha)
            elif info.present:
                self.lost[sha] = ChosenCommit(sha, CommitReading.WRONG_TYPE)
            else:
                self._read_absent(sha)
        if present:
            self._read_texts(present)

    def _read_absent(self, sha: str) -> None:
        try:
            result = self._runner.run(
                cmd_cat_file_batch_check(),
                operation=OPERATION,
                stdin=batch_object_records([sha], self._fmt),
            )
        except BusyError:
            raise
        except (LimitReachedError, GitFailureError) as error:
            self._stopped([sha], error)
            return
        if not result.ok:
            self._stopped([sha], GitFailureError("object check failed", operation=OPERATION))
        elif result.stderr:
            self._unreadable(sha, damaged_object_gap(f"commit {sha}", sha))
        elif self._partial:
            self._unreadable(sha, missing_object_gap(f"commit {sha}", sha))
        else:
            self.lost[sha] = ChosenCommit(sha, CommitReading.MISSING)

    def _read_texts(self, ids: list[str]) -> None:
        error = self._log(ids)
        if error is None:
            return
        rest = [sha for sha in ids if sha not in self.found]
        if len(ids) > 1 and not self._late:
            for half in _halves(rest):
                self._read_texts(half)
        else:
            self._stopped(rest, error)

    def _log(self, ids: list[str]) -> ReaderError | None:
        limits = self._runner.limits
        parser = LogParser(self._fmt, limits, detail=CommitDetail.FILES, operation=OPERATION)
        waiting = iter(ids)
        try:
            with self._runner.stream(
                cmd_log_commits(LogChanges.NONE, walk=False),
                operation=OPERATION,
                stdin=[revision_lines(ids, self._fmt)],
            ) as stream:
                for chunk in stream:
                    for commit in parser.feed(chunk):
                        self._keep(commit, next(waiting, None))
                returncode = stream.returncode
                stderr = stream.stderr
            if returncode == 0:
                for commit in parser.finish():
                    self._keep(commit, next(waiting, None))
                if next(waiting, None) is not None:
                    raise ParseError("commit output ended early", operation=OPERATION)
                return None
        except BusyError:
            raise
        except (LimitReachedError, GitFailureError, ParseError) as error:
            return error
        if len(ids) > 1:
            return GitFailureError("a group of commits could not be read", operation=OPERATION)
        try:
            return classify_failure(
                self._runner,
                operation=OPERATION,
                returncode=returncode,
                stderr=stderr,
                fmt=self._fmt,
                needed=ids,
            )
        except BusyError:
            raise
        except (LimitReachedError, GitFailureError, ParseError) as error:
            return error

    def _keep(self, commit: Commit, expected: str | None) -> None:
        if commit.sha != expected:
            raise ParseError("commit output does not match the request", operation=OPERATION)
        self.found[commit.sha] = CommitText(commit.author, commit.message)

    @property
    def _late(self) -> bool:
        return self._runner.deadline is not None and self._runner.deadline.passed

    def _stopped(self, ids: list[str], error: ReaderError) -> bool:
        deadline = self._runner.deadline
        if deadline is not None and deadline.passed:
            for sha in ids:
                limit = LimitRecord(LimitKind.BULK_TIME, deadline.seconds, f"commit {sha}")
                self._unreadable(sha, limit_gap(limit))
            return True
        if len(ids) > 1:
            return False
        if isinstance(error, RepositoryError):
            raise error
        if isinstance(error, GitFailureError):
            opens = repository_opens(self._runner, operation=OPERATION)
            if not opens and not self._late:
                raise RepositoryError("Git can no longer open the repository", operation=OPERATION)
        for sha in ids:
            self._unreadable(sha, _gap(error, sha))
        return True

    def _unreadable(self, sha: str, gap: Gap | None) -> None:
        self.lost[sha] = ChosenCommit(sha, CommitReading.UNREADABLE, gap=gap)


def _halves(ids: list[str]) -> list[list[str]]:
    middle = (len(ids) + 1) // 2
    return [half for half in (ids[:middle], ids[middle:]) if half]


def _gap(error: ReaderError, sha: str) -> Gap | None:
    affected = f"commit {sha}"
    if isinstance(error, MissingObjectError):
        return missing_object_gap(affected, error.object_id or sha)
    if isinstance(error, DamagedObjectError):
        return damaged_object_gap(affected, sha)
    if isinstance(error, LimitReachedError) and error.limit is not None:
        return limit_gap(error.limit, affected)
    return None


def _reachability(
    context: RepoContext, snapshot: Snapshot, commits: list[str]
) -> dict[str, Reachability]:
    if not commits:
        return {}
    unknown = dict.fromkeys(commits, Reachability.UNKNOWN)
    try:
        refs = read_refs(context, snapshot)
        listed = _outside(context, commits, reachable_tips(refs))
    except (
        LimitReachedError,
        MissingObjectError,
        DamagedObjectError,
        GitFailureError,
        ParseError,
    ):
        return unknown
    if listed is None:
        return unknown
    certain = (
        refs.certainty.completeness is Completeness.COMPLETE
        and not snapshot.shallow_boundary
        and not has_promisor_packs(context)
    )
    outside = Reachability.UNREACHABLE if certain else Reachability.UNKNOWN
    return {sha: outside if sha in listed else Reachability.REACHABLE for sha in commits}


def _outside(context: RepoContext, commits: list[str], tips: Sequence[str]) -> set[str] | None:
    fmt = context.object_format
    wanted = {sha.encode(): sha for sha in commits}
    listed: set[str] = set()
    buffer = b""
    with context.runner.stream(
        cmd_rev_list(),
        operation=f"{OPERATION}: reachability",
        stdin=[revision_lines(commits, fmt, tips)],
    ) as stream:
        for chunk in stream:
            *lines, buffer = (buffer + chunk).split(b"\n")
            listed.update(wanted[line] for line in lines if line in wanted)
        return listed if stream.returncode == 0 else None
