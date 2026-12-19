from __future__ import annotations

import dataclasses
import re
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
    RenameDetection,
    Snapshot,
    StreamSummary,
    WarningCode,
)
from git_repository_historian.reader._batch import ObjectInfo, batch_check, unique_ids
from git_repository_historian.reader._context import RepoContext
from git_repository_historian.reader._failures import (
    classify_failure,
    ids_in_stderr,
    repository_opens,
)
from git_repository_historian.reader._git_input import revision_lines
from git_repository_historian.reader._objects import ObjectData, header_lines, read_objects
from git_repository_historian.reader._refs import reachable_tips, read_refs
from git_repository_historian.reader._repo_state import (
    COMMIT_HEADER_BYTES,
    commit_parents,
    has_promisor_packs,
)
from git_repository_historian.reader.coverage import (
    combine,
    damaged_object_gap,
    merge_gaps,
    missing_object_gap,
    shallow_gap,
    unknown,
    with_gaps,
)
from git_repository_historian.reader.errors import (
    DamagedObjectError,
    LimitReachedError,
    MissingObjectError,
    ParseError,
    ReaderError,
    RequestError,
)
from git_repository_historian.reader.git import (
    GitRunner,
    GitStream,
    LogChanges,
    cmd_log_commits,
    cmd_rev_list_missing,
    stderr_reports_damaged_object,
    stderr_reports_out_of_memory,
)
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.log_parser import LogParser

OPERATION = "commits"
BATCH_COMMITS = 1_000
BATCH_OBJECT_IDS = 10_000
MAX_FAILURES = 1_000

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
        self._excluded: tuple[str, ...] = ()
        self._partial = False
        self._fingerprint = 0
        self._modulus = 1 << (4 * self._fmt.hex_length)
        self._unknown: list[Gap] = []
        self._missing_commits: frozenset[str] = frozenset()
        self._failures = 0
        self._hex = re.compile(rb"[0-9a-f]{%d}" % self._fmt.hex_length)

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
        self._excluded = excluded
        self._warnings = (*refs.warnings, *dropped)
        self._boundary = self._read_boundary()
        if not self._tips:
            return
        self._partial = has_promisor_packs(self._context)
        if self._partial:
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
        if self._git is not None:
            yield from self._read_normal(self._git)
        elif self._partial:
            yield from self._recover()
        self._end()
        certainty = with_gaps(self._certainty, *self._gaps)
        if self._unknown:
            certainty = combine(certainty, unknown(*self._unknown))
        self._summary = StreamSummary(
            delivered=self._delivered,
            last_delivered=self._last,
            certainty=certainty,
            warnings=self._warnings,
        )

    def _read_normal(self, stream: GitStream) -> Iterator[Commit]:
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
            error = classify_failure(
                self._runner,
                operation=OPERATION,
                returncode=returncode,
                stderr=stderr,
                fmt=self._fmt,
                needed=self._tips,
            )
            if not isinstance(error, (MissingObjectError, DamagedObjectError)):
                raise error
            stream.close()
            yield from self._recover(error)
            return
        pending.extend(self._at_boundary(commit) for commit in parser.finish())
        yield from self._deliver(pending)

    def _recover(self, failure: ReaderError | None = None) -> Iterator[Commit]:
        listed, missing = self._list_commits()
        self._missing_commits = frozenset(missing)
        if missing:
            self._unknown.append(missing_object_gap("history behind missing commits", *missing))
        done = self._delivered
        ids = listed[done:]
        if done and (
            len(listed) < done or _fingerprint(listed[:done], self._modulus) != self._fingerprint
        ):
            ids = []
            last = (self._last,) if self._last else ()
            affected = "commits after the last delivered commit"
            gap = missing_object_gap(affected, *last)
            if failure is not None:
                gap = _object_gap(failure, affected, *last)
            self._unknown.append(gap)
        for start in range(0, len(ids), BATCH_COMMITS):
            yield from self._deliver(self._recover_batch(ids[start : start + BATCH_COMMITS]))

    def _list_commits(self) -> tuple[list[str], list[str]]:
        output = bytearray()
        with self._runner.stream(
            cmd_rev_list_missing(),
            operation=OPERATION,
            stdin=[revision_lines(self._tips, self._fmt, self._excluded)],
            timeout=self._limits.bulk_seconds,
        ) as stream:
            for chunk in stream:
                output += chunk
            returncode = stream.returncode
            stderr = stream.stderr
        lines = bytes(output).split(b"\n")
        lines.pop()
        listed: list[str] = []
        missing: list[str] = []
        for line in lines:
            target = missing if line.startswith(b"?") else listed
            value = line[1:] if target is missing else line
            if self._hex.fullmatch(value) is None:
                raise ParseError("unexpected commit list from Git", operation=OPERATION)
            target.append(value.decode("ascii"))
        if returncode != 0:
            error = classify_failure(
                self._runner,
                operation=OPERATION,
                returncode=returncode,
                stderr=stderr,
                fmt=self._fmt,
            )
            last = (listed[-1],) if listed else ()
            self._gaps.append(_object_gap(error, "commits after the last listed commit", *last))
        return listed, list(dict.fromkeys(missing))

    def _recover_batch(self, ids: list[str]) -> list[Commit]:
        read, lost = self._read_changes(ids, LogChanges.NONE, limited=False)
        self._gaps.extend(lost.values())
        commits = [read[sha] for sha in ids if sha in read]
        commits = [self._at_boundary(self._with_missing_parents(c)) for c in commits]
        pending = [c for c in commits if not c.changes_unknown]
        found: dict[str, Commit] = {}
        failed: dict[str, Gap] = {}
        if self._failures >= MAX_FAILURES:
            failed = {c.sha: missing_object_gap(f"commit {c.sha}") for c in pending}
        elif pending:
            readable, failed = self._check_trees(commits, pending)
            found = self._read_readable(readable, failed)
        result: list[Commit] = []
        for commit in commits:
            if commit.sha in found:
                result.append(found[commit.sha])
            elif commit.sha in failed:
                result.append(_unknown_changes(commit, failed[commit.sha]))
            else:
                result.append(commit)
        return result

    def _read_readable(self, readable: list[str], failed: dict[str, Gap]) -> dict[str, Commit]:
        if self._detail is CommitDetail.FILES:
            found, lost = self._read_changes(readable, LogChanges.RAW_EXACT_RENAMES)
            failed.update(lost)
            return found
        raw, lost = self._read_changes(readable, LogChanges.RAW_NO_RENAMES)
        failed.update(lost)
        blobs = {sha: _blobs(commit, self._fmt) for sha, commit in raw.items()}
        infos = batch_check(
            self._runner,
            [oid for ids in blobs.values() for oid in ids],
            self._fmt,
            operation=OPERATION,
        )
        complete: list[str] = []
        short: dict[str, tuple[str, ...]] = {}
        for sha in readable:
            if sha not in blobs:
                continue
            absent = tuple(oid for oid in blobs[sha] if not infos[oid].present)
            if absent:
                short[sha] = absent
            else:
                complete.append(sha)
        found, lost = self._read_changes(complete, _LOG_CHANGES[CommitDetail.FULL])
        failed.update(lost)
        exact, lost = self._read_changes(list(short), LogChanges.RAW_EXACT_RENAMES)
        failed.update(lost)
        for sha, commit in exact.items():
            found[sha] = _content_missing(commit, short[sha])
        return found

    def _with_missing_parents(self, commit: Commit) -> Commit:
        absent = tuple(p for p in commit.parents if p in self._missing_commits)
        if not absent:
            return commit
        return dataclasses.replace(
            commit,
            missing_parents=absent,
            gaps=merge_gaps(commit.gaps, (missing_object_gap(f"commit {commit.sha}", *absent),)),
        )

    def _check_trees(
        self, commits: list[Commit], pending: list[Commit]
    ) -> tuple[list[str], dict[str, Gap]]:
        trees: dict[str, str | None] = {c.sha: c.tree for c in commits}
        outside = [
            c.parents[0]
            for c in pending
            if c.parents and c.parents[0] not in trees and c.parents[0] not in self._missing_commits
        ]
        if outside:
            objects = read_objects(
                self._runner, outside, self._fmt, keep=COMMIT_HEADER_BYTES, operation=OPERATION
            )
            for oid, item in objects.items():
                trees[oid] = _tree_of(item, self._fmt)
        wanted = [t for t in trees.values() if t is not None]
        infos = batch_check(self._runner, wanted, self._fmt, operation=OPERATION)
        readable: list[str] = []
        failed: dict[str, Gap] = {}
        for commit in pending:
            absent: list[str] = []
            for oid in (commit.sha, *commit.parents[:1]):
                tree = trees.get(oid)
                if tree is None:
                    absent.append(oid)
                elif not infos[tree].present:
                    absent.append(tree)
            if absent:
                failed[commit.sha] = missing_object_gap(f"commit {commit.sha}", *absent)
            else:
                readable.append(commit.sha)
        return readable, failed

    def _read_changes(
        self, ids: list[str], changes: LogChanges, *, limited: bool = True
    ) -> tuple[dict[str, Commit], dict[str, Gap]]:
        detail = CommitDetail.FILES
        if changes is LogChanges.NONE or changes is _LOG_CHANGES[CommitDetail.FULL]:
            detail = self._detail
        found: dict[str, Commit] = {}
        failed: dict[str, Gap] = {}
        failures: list[tuple[str, int | None, bytes]] = []
        start = 0
        while start < len(ids):
            if limited and self._failures >= MAX_FAILURES:
                for sha in ids[start:]:
                    failed[sha] = missing_object_gap(f"commit {sha}")
                break
            commits, returncode, _ = self._log(ids[start:], changes, detail)
            found.update((c.sha, c) for c in commits)
            if returncode == 0:
                break
            position = start + len(commits)
            for sha in ids[position : position + 2]:
                if limited and self._failures >= MAX_FAILURES:
                    failed[sha] = missing_object_gap(f"commit {sha}")
                    continue
                single, code, stderr = self._log([sha], changes, detail)
                if code == 0:
                    found[sha] = single[0]
                    continue
                self._failures += int(limited)
                failures.append((sha, code, stderr))
            start = position + 2
        failed.update(self._classify(failures))
        return found, failed

    def _classify(self, failures: list[tuple[str, int | None, bytes]]) -> dict[str, Gap]:
        if not failures:
            return {}
        if not repository_opens(self._runner, operation=OPERATION):
            return {sha: self._classify_one(sha, code, stderr) for sha, code, stderr in failures}
        wanted: dict[str, list[str]] = {}
        for sha, _, stderr in failures:
            if stderr_reports_out_of_memory(stderr) or stderr_reports_damaged_object(stderr):
                continue
            wanted[sha] = unique_ids([sha, *ids_in_stderr(stderr, self._fmt)])
        ids = unique_ids(oid for found in wanted.values() for oid in found)
        infos: dict[str, ObjectInfo] = {}
        if ids:
            infos = batch_check(
                self._runner, ids, self._fmt, operation=f"{OPERATION}: object check"
            )
        result: dict[str, Gap] = {}
        for sha, code, stderr in failures:
            missing = [oid for oid in wanted.get(sha, ()) if not infos[oid].present]
            if missing:
                result[sha] = missing_object_gap(f"commit {sha}", missing[0])
            else:
                result[sha] = self._classify_one(sha, code, stderr)
        return result

    def _classify_one(self, sha: str, code: int | None, stderr: bytes) -> Gap:
        error = classify_failure(
            self._runner,
            operation=OPERATION,
            returncode=code,
            stderr=stderr,
            fmt=self._fmt,
            needed=(sha,),
        )
        return _object_gap(error, f"commit {sha}")

    def _log(
        self, ids: list[str], changes: LogChanges, detail: CommitDetail
    ) -> tuple[list[Commit], int | None, bytes]:
        parser = LogParser(self._fmt, self._limits, detail=detail, operation=OPERATION)
        done: list[Commit] = []
        with self._runner.stream(
            cmd_log_commits(changes, walk=False),
            operation=OPERATION,
            stdin=[revision_lines(ids, self._fmt)],
            timeout=self._limits.bulk_seconds,
        ) as stream:
            for chunk in stream:
                done.extend(parser.feed(chunk))
            returncode = stream.returncode
            stderr = stream.stderr
        if returncode == 0:
            done.extend(parser.finish())
        complete = returncode != 0 or len(done) == len(ids)
        if not complete or [c.sha for c in done] != ids[: len(done)]:
            raise ParseError("commit output does not match the request", operation=OPERATION)
        return done, returncode, stderr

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
            self._gaps.extend(done.gaps)
            self._fingerprint = (self._fingerprint + int(done.sha, 16)) % self._modulus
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


def _fingerprint(ids: list[str], modulus: int) -> int:
    return sum(int(oid, 16) for oid in ids) % modulus


def _object_gap(error: ReaderError, affected: str, *object_ids: str) -> Gap:
    found = (*object_ids, error.object_id) if error.object_id else object_ids
    if isinstance(error, MissingObjectError):
        return missing_object_gap(affected, *found)
    if isinstance(error, DamagedObjectError):
        return damaged_object_gap(affected, *found)
    raise error


def _tree_of(item: ObjectData, fmt: ObjectFormat) -> str | None:
    if item.type is not ObjectType.COMMIT:
        return None
    parsed = header_lines(item.data)
    lines = parsed[0] if parsed is not None else item.data.split(b"\n")
    for line in lines:
        if line.startswith(b"tree "):
            tree = line[5:].decode("ascii", "replace")
            return tree if len(tree) == fmt.hex_length else None
    return None


def _blobs(commit: Commit, fmt: ObjectFormat) -> list[str]:
    found: list[str] = []
    for change in commit.changes:
        if change.is_submodule:
            continue
        for oid in (change.old_object, change.new_object):
            real = _real_id(oid, fmt)
            if real is not None:
                found.append(real)
    return found


def _unknown_changes(commit: Commit, gap: Gap) -> Commit:
    return dataclasses.replace(
        commit,
        changes_unknown=True,
        changes=(),
        changes_total=None,
        changes_truncation=None,
        gaps=merge_gaps(commit.gaps, (gap,)),
    )


def _content_missing(commit: Commit, blobs: tuple[str, ...]) -> Commit:
    changes = tuple(
        dataclasses.replace(
            change,
            added_lines=None,
            deleted_lines=None,
            line_counts_missing=LineCountGap.NO_LINE_COUNTS
            if change.is_submodule
            else LineCountGap.CONTENT_MISSING,
        )
        for change in commit.changes
    )
    return dataclasses.replace(
        commit,
        changes=changes,
        rename_detection=RenameDetection.EXACT_ONLY,
        gaps=merge_gaps(commit.gaps, (missing_object_gap(f"commit {commit.sha}", *blobs),)),
    )
