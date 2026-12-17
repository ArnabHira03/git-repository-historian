from __future__ import annotations

import dataclasses
from collections.abc import Callable, Generator, Iterator
from types import TracebackType

from git_repository_historian.models import (
    COMPLETE,
    Certainty,
    ChangeBase,
    Commit,
    CommitDetail,
    FileChange,
    Gap,
    GapCause,
    LineCountGap,
    ObjectFormat,
    ObjectType,
    ReaderWarning,
    RefsResult,
    Snapshot,
    StreamSummary,
    WarningCode,
)
from git_repository_historian.reader._batch import ObjectInfo, batch_check
from git_repository_historian.reader._context import RepoContext
from git_repository_historian.reader._failures import classify_failure
from git_repository_historian.reader._git_input import revision_lines
from git_repository_historian.reader._objects import read_objects
from git_repository_historian.reader._refs import reachable_tips, read_refs
from git_repository_historian.reader._repo_state import COMMIT_HEADER_BYTES, commit_parents
from git_repository_historian.reader.coverage import shallow_gap, with_gaps
from git_repository_historian.reader.errors import LimitReachedError, ParseError, RequestError
from git_repository_historian.reader.git import GitRunner, GitStream, LogChanges, cmd_log_commits
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.log_parser import LogParser

OPERATION = "commits"
BATCH_COMMITS = 1_000
BATCH_OBJECT_IDS = 10_000

_LOG_CHANGES = {
    CommitDetail.FULL: LogChanges.RAW_NUMSTAT_RENAMES,
    CommitDetail.FILES: LogChanges.RAW_EXACT_RENAMES,
}


def parse_detail(detail: CommitDetail | str) -> CommitDetail:
    try:
        return CommitDetail(detail)
    except ValueError:
        raise RequestError("unknown commit detail", operation=OPERATION) from None


@dataclasses.dataclass(frozen=True, slots=True)
class _Boundary:
    parents: tuple[str, ...]
    missing: tuple[str, ...]


class CommitStream:
    def __init__(
        self,
        *,
        context: RepoContext,
        runner: GitRunner,
        limits: Limits,
        snapshot: Snapshot,
        since: Snapshot | None,
        detail: CommitDetail,
        begin: Callable[[], None],
        end: Callable[[], None],
    ) -> None:
        self._context = context
        self._runner = runner
        self._limits = limits
        self._snapshot = snapshot
        self._since = since
        self._detail = detail
        self._begin = begin
        self._end = end
        self._fmt = context.object_format
        self._entered = False
        self._started = False
        self._closed = False
        self._git: GitStream | None = None
        self._generator: Generator[Commit, None, None] | None = None
        self._tips: tuple[str, ...] = ()
        self._certainty: Certainty = COMPLETE
        self._warnings: tuple[ReaderWarning, ...] = ()
        self._boundary: dict[str, _Boundary] = {}
        self._gaps: list[Gap] = []
        self._delivered = 0
        self._last: str | None = None
        self._summary: StreamSummary | None = None

    @property
    def summary(self) -> StreamSummary | None:
        return self._summary

    def __enter__(self) -> CommitStream:
        if self._entered:
            raise RuntimeError("commit stream already started")
        self._entered = True
        try:
            self._open()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._closed = True
        try:
            if self._generator is not None:
                self._generator.close()
        finally:
            if self._git is not None:
                self._git.close()

    def __iter__(self) -> Iterator[Commit]:
        if not self._entered:
            raise RuntimeError("commit stream must be used in a with block")
        if self._closed:
            raise RuntimeError("commit stream is closed")
        if self._started:
            raise RuntimeError("commit stream can only be iterated once")
        self._started = True
        self._generator = self._generate()
        return self._generator

    def _open(self) -> None:
        self._begin()
        refs = read_refs(self._context, self._snapshot)
        self._tips = reachable_tips(refs)
        self._certainty = refs.certainty
        excluded, dropped = self._since_tips()
        self._warnings = (*refs.warnings, *dropped)
        self._boundary = self._read_boundary()
        if not self._tips:
            return
        command = cmd_log_commits(_LOG_CHANGES[self._detail])
        self._git = self._runner.stream(
            command,
            operation=OPERATION,
            stdin=[revision_lines(self._tips, self._fmt, excluded)],
            timeout=self._limits.bulk_seconds,
        )
        self._git.__enter__()

    def _since_tips(self) -> tuple[tuple[str, ...], tuple[ReaderWarning, ...]]:
        if self._since is None:
            return (), ()
        result: RefsResult = read_refs(self._context, self._since)
        candidates = reachable_tips(result)
        infos = batch_check(self._runner, candidates, self._fmt, operation=OPERATION)
        present = tuple(oid for oid in candidates if infos[oid].present)
        absent = [oid for oid in candidates if not infos[oid].present]
        for gap in result.certainty.reasons:
            if gap.cause is GapCause.MISSING_OBJECT:
                absent.extend(gap.object_ids)
        warnings = tuple(
            ReaderWarning(
                WarningCode.OTHER,
                "an earlier snapshot's commit is not available here",
                oid,
            )
            for oid in dict.fromkeys(absent)
        )
        return present, warnings

    def _read_boundary(self) -> dict[str, _Boundary]:
        boundary = self._snapshot.shallow_boundary
        if not boundary:
            return {}
        objects = read_objects(
            self._runner, boundary, self._fmt, keep=COMMIT_HEADER_BYTES, operation=OPERATION
        )
        found: dict[str, tuple[str, ...]] = {}
        for oid in boundary:
            item = objects[oid]
            if not item.present:
                continue
            if item.type is not ObjectType.COMMIT:
                raise ParseError(
                    "shallow boundary names an object that is not a commit", operation=OPERATION
                )
            found[oid] = commit_parents(item, operation=OPERATION)
        wanted = [p for parents in found.values() for p in parents]
        infos = batch_check(self._runner, wanted, self._fmt, operation=OPERATION)
        return {
            oid: _Boundary(parents, tuple(p for p in parents if not infos[p].present))
            for oid, parents in found.items()
        }

    def _generate(self) -> Generator[Commit, None, None]:
        try:
            yield from self._run()
        except LimitReachedError as exc:
            exc.last_delivered = self._last
            raise

    def _run(self) -> Iterator[Commit]:
        stream = self._git
        if stream is not None:
            parser = LogParser(self._fmt, self._limits, detail=self._detail, operation=OPERATION)
            pending: list[Commit] = []
            pending_ids = 0
            for chunk in stream:
                for parsed in parser.feed(chunk):
                    commit = self._at_boundary(parsed)
                    pending.append(commit)
                    pending_ids += len(_check_ids(commit, self._fmt))
                    if len(pending) >= BATCH_COMMITS or pending_ids >= BATCH_OBJECT_IDS:
                        yield from self._deliver(pending)
                        pending = []
                        pending_ids = 0
            returncode = stream.returncode
            stderr = stream.stderr
            if returncode != 0:
                yield from self._deliver(pending)
                raise classify_failure(
                    self._runner,
                    operation=OPERATION,
                    returncode=returncode,
                    stderr=stderr,
                    fmt=self._fmt,
                    needed=self._tips,
                )
            pending.extend(self._at_boundary(commit) for commit in parser.finish())
            yield from self._deliver(pending)
        self._end()
        self._summary = StreamSummary(
            delivered=self._delivered,
            last_delivered=self._last,
            certainty=with_gaps(self._certainty, *self._gaps),
            warnings=self._warnings,
        )

    def _at_boundary(self, commit: Commit) -> Commit:
        found = self._boundary.get(commit.sha)
        if found is None:
            return commit
        gaps = commit.gaps
        if found.missing:
            gaps = (*gaps, shallow_gap(f"commit {commit.sha}", *found.missing))
        if not found.parents:
            base = ChangeBase.ROOT
        elif len(found.parents) > 1:
            base = ChangeBase.FIRST_PARENT_OF_MERGE
        else:
            base = ChangeBase.PARENT
        return dataclasses.replace(
            commit,
            parents=found.parents,
            missing_parents=found.missing,
            changes_unknown=True,
            changes=(),
            changes_total=None,
            changes_truncation=None,
            changes_base=base,
            gaps=gaps,
        )

    def _deliver(self, batch: list[Commit]) -> Iterator[Commit]:
        if not batch:
            return
        wanted = [oid for commit in batch for oid in _check_ids(commit, self._fmt)]
        infos: dict[str, ObjectInfo] = {}
        if wanted and self._runner.free_slots == 0:
            self._skip_checks()
        elif wanted:
            infos = batch_check(self._runner, wanted, self._fmt, operation=OPERATION)
        for commit in batch:
            done = self._complete(commit, infos)
            if done.missing_parents:
                self._gaps.extend(g for g in done.gaps if g.cause is GapCause.SHALLOW_BOUNDARY)
            self._delivered += 1
            self._last = done.sha
            yield done

    def _skip_checks(self) -> None:
        if any(w.code is WarningCode.CHECKS_SKIPPED_BUSY for w in self._warnings):
            return
        self._warnings = (
            *self._warnings,
            ReaderWarning(
                WarningCode.CHECKS_SKIPPED_BUSY,
                "every Git process slot was in use, so file sizes and referenced commits "
                "were not checked for some commits",
            ),
        )

    def _complete(self, commit: Commit, infos: dict[str, ObjectInfo]) -> Commit:
        changes = tuple(self._sized(change, infos) for change in commit.changes)
        references = tuple(
            dataclasses.replace(ref, available=infos[ref.object_id].present)
            if ref.object_id in infos
            else ref
            for ref in commit.references
        )
        warnings = commit.warnings + tuple(
            ReaderWarning(
                WarningCode.REFERENCED_COMMIT_NOT_AVAILABLE,
                "a referenced commit is not available here",
                ref.object_id,
            )
            for ref in references
            if ref.available is False
        )
        return dataclasses.replace(
            commit, changes=changes, references=references, warnings=warnings
        )

    def _sized(self, change: FileChange, infos: dict[str, ObjectInfo]) -> FileChange:
        blob = _blob_to_check(change, self._fmt)
        if blob is None:
            return change
        info = infos.get(blob)
        if info is None:
            return change
        if info.size is not None and info.size > self._limits.diff_file_bytes:
            return dataclasses.replace(change, line_counts_missing=LineCountGap.TOO_LARGE)
        return change


def _real_id(oid: str | None, fmt: ObjectFormat) -> str | None:
    if oid is None or oid == "0" * fmt.hex_length:
        return None
    return oid


def _blob_to_check(change: FileChange, fmt: ObjectFormat) -> str | None:
    if change.line_counts_missing is not LineCountGap.NO_LINE_COUNTS or change.is_submodule:
        return None
    return _real_id(change.new_object, fmt) or _real_id(change.old_object, fmt)


def _check_ids(commit: Commit, fmt: ObjectFormat) -> list[str]:
    ids = [ref.object_id for ref in commit.references]
    for change in commit.changes:
        blob = _blob_to_check(change, fmt)
        if blob is not None:
            ids.append(blob)
    return ids
