from __future__ import annotations

import dataclasses
import os
from collections.abc import Generator, Iterable, Sequence
from pathlib import Path

from git_repository_historian.models import (
    BaselineResult,
    BlameMode,
    BlameResult,
    BranchStatusResult,
    ChosenCommit,
    CommitDetail,
    CommitPaths,
    FileContent,
    FileHistoryResult,
    InspectResult,
    LandedEvidence,
    LineHistoryResult,
    ObjectFormat,
    PatchEntry,
    PatchResult,
    RefChanges,
    RefsContainingResult,
    RefsResult,
    Snapshot,
)
from git_repository_historian.reader._baseline import choose_baseline
from git_repository_historian.reader._blame import blame
from git_repository_historian.reader._branches import branch_status, refs_containing
from git_repository_historian.reader._chosen_commits import read_chosen_commits
from git_repository_historian.reader._commits import CommitStream, parse_detail
from git_repository_historian.reader._context import RepoContext, open_repository, recheck_access
from git_repository_historian.reader._file_history import file_history
from git_repository_historian.reader._files import file_at
from git_repository_historian.reader._landed import landed_evidence
from git_repository_historian.reader._line_history import line_history
from git_repository_historian.reader._patch import read_patch
from git_repository_historian.reader._patches import read_patches
from git_repository_historian.reader._paths import paths_at
from git_repository_historian.reader._ref_changes import ref_changes
from git_repository_historian.reader._refs import (
    CommitCount,
    count_reachable,
    reachable_tips,
    read_refs,
)
from git_repository_historian.reader._repo_state import (
    NO_SIGNALS,
    boundary_parents,
    clone_gaps,
    clone_warnings,
    detect_clone,
    inspect_repository,
)
from git_repository_historian.reader._snapshot import (
    check_shallow_unchanged,
    check_snapshot,
    take_snapshot,
)
from git_repository_historian.reader.arguments import check_object_id
from git_repository_historian.reader.coverage import with_gaps
from git_repository_historian.reader.errors import RequestError
from git_repository_historian.reader.git import Deadline, GitRunner
from git_repository_historian.reader.limits import Limits

__all__ = ["CommitCount", "CommitStream", "LocalGitReader"]


class LocalGitReader:
    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        allow_paths: Iterable[str | os.PathLike[str]] = (),
        limits: Limits | None = None,
        git_path: str | os.PathLike[str] | None = None,
    ) -> None:
        self._limits = limits or Limits()
        self._context: RepoContext = open_repository(
            Path(path),
            tuple(Path(entry) for entry in allow_paths),
            self._limits,
            None if git_path is None else Path(git_path),
        )

    @property
    def top(self) -> Path:
        return self._context.top

    @property
    def git_dir(self) -> Path:
        return self._context.git_dir

    @property
    def common_dir(self) -> Path:
        return self._context.report.common_dir

    @property
    def object_format(self) -> ObjectFormat:
        return self._context.object_format

    @property
    def git_version(self) -> tuple[int, int, int]:
        return self._context.git.version

    @property
    def limits(self) -> Limits:
        return self._limits

    def _runner_for(self, snapshot: Snapshot) -> GitRunner:
        return self._context.runner.with_mailmap(snapshot.mailmap_blob)

    def _begin(self, snapshot: Snapshot | None, operation: str) -> None:
        recheck_access(self._context)
        if snapshot is not None:
            check_snapshot(self._context, snapshot, operation=operation)
            check_shallow_unchanged(self._context, snapshot, operation=operation)

    def _end(self, snapshot: Snapshot, operation: str) -> None:
        check_shallow_unchanged(self._context, snapshot, operation=operation)

    def inspect(self) -> InspectResult:
        self._begin(None, "inspect")
        result, _ = inspect_repository(self._context)
        return result

    def snapshot(self) -> Snapshot:
        self._begin(None, "snapshot")
        read = take_snapshot(self._context)
        signals = detect_clone(self._context, read.snapshot.shallow_boundary)
        extra = clone_warnings(signals, read.replace_refs)
        return dataclasses.replace(read.snapshot, warnings=(*read.snapshot.warnings, *extra))

    def refs(self, snapshot: Snapshot) -> RefsResult:
        self._begin(snapshot, "refs")
        result = read_refs(self._context, snapshot)
        self._end(snapshot, "refs")
        return result

    def baseline(self, snapshot: Snapshot, name: str | None = None) -> BaselineResult:
        self._begin(snapshot, "baseline")
        result = choose_baseline(self._context, snapshot, name)
        self._end(snapshot, "baseline")
        return result

    def count_commits(self, snapshot: Snapshot) -> CommitCount:
        self._begin(snapshot, "count commits")
        refs = read_refs(self._context, snapshot)
        tips = reachable_tips(refs)
        count = count_reachable(self._context, tips)
        boundary = boundary_parents(self._context, snapshot.shallow_boundary)
        gaps = clone_gaps(NO_SIGNALS, boundary)
        certainty = with_gaps(refs.certainty, *gaps)
        self._end(snapshot, "count commits")
        return CommitCount(count, tips, certainty, refs.warnings)

    def commits(
        self,
        snapshot: Snapshot,
        since: Snapshot | None = None,
        detail: CommitDetail | str = CommitDetail.FULL,
    ) -> CommitStream:
        chosen = parse_detail(detail)
        return CommitStream(
            context=self._context,
            runner=self._runner_for(snapshot),
            limits=self._limits,
            snapshot=snapshot,
            since=since,
            detail=chosen,
            begin=lambda: self._begin(snapshot, "commits"),
            end=lambda: self._end(snapshot, "commits"),
        )

    def chosen_commits(
        self, snapshot: Snapshot, commits: Sequence[str], *, seconds: float
    ) -> tuple[ChosenCommit, ...]:
        operation = "chosen commits"
        if isinstance(commits, (str, bytes)):
            raise RequestError("commits must be a sequence", operation=operation)
        if not seconds >= 0:
            raise RequestError("seconds must be 0 or more", operation=operation)
        wanted = [check_object_id(commit, self.object_format) for commit in commits]
        deadline = Deadline(seconds)
        self._begin(snapshot, operation)
        runner = self._runner_for(snapshot).within(deadline)
        result = read_chosen_commits(self._context, runner, snapshot, wanted)
        self._end(snapshot, operation)
        return result

    def branch_status(
        self, snapshot: Snapshot, baseline: BaselineResult | str | None = None
    ) -> BranchStatusResult:
        self._begin(snapshot, "branch status")
        result = branch_status(self._context, snapshot, baseline)
        self._end(snapshot, "branch status")
        return result

    def refs_containing(self, snapshot: Snapshot, commit: str) -> RefsContainingResult:
        self._begin(snapshot, "refs containing")
        result = refs_containing(self._context, snapshot, commit)
        self._end(snapshot, "refs containing")
        return result

    def ref_changes(self, since: Snapshot, snapshot: Snapshot) -> RefChanges:
        self._begin(snapshot, "ref changes")
        result = ref_changes(self._context, since, snapshot)
        self._end(snapshot, "ref changes")
        return result

    def patch(
        self,
        snapshot: Snapshot,
        revision: str,
        parent: int = 1,
        paths: Sequence[str | bytes] | None = None,
    ) -> PatchResult:
        self._begin(snapshot, "patch")
        result = read_patch(self._context, snapshot, revision, parent, paths)
        self._end(snapshot, "patch")
        return result

    def patches(
        self, snapshot: Snapshot, commits: Sequence[str]
    ) -> Generator[PatchEntry, None, None]:
        operation = "patches"
        if isinstance(commits, (str, bytes)):
            raise RequestError("commits must be a sequence", operation=operation)
        wanted = [check_object_id(commit, self.object_format) for commit in commits]
        self._begin(snapshot, operation)

        def read() -> Generator[PatchEntry, None, None]:
            yield from read_patches(self._context, snapshot, wanted)
            self._end(snapshot, operation)

        return read()

    def file_at(self, snapshot: Snapshot, path: str | bytes, revision: str) -> FileContent:
        self._begin(snapshot, "file at")
        result = file_at(self._context, snapshot, path, revision)
        self._end(snapshot, "file at")
        return result

    def paths_at(self, snapshot: Snapshot, revision: str) -> CommitPaths:
        self._begin(snapshot, "paths at")
        result = paths_at(self._context, snapshot, revision)
        self._end(snapshot, "paths at")
        return result

    def file_history(
        self, snapshot: Snapshot, path: str | bytes, revision: str = "HEAD"
    ) -> FileHistoryResult:
        self._begin(snapshot, "file history")
        result = file_history(self._context, snapshot, path, revision)
        self._end(snapshot, "file history")
        return result

    def line_history(
        self,
        snapshot: Snapshot,
        path: str | bytes,
        start: int,
        end: int,
        revision: str = "HEAD",
    ) -> LineHistoryResult:
        self._begin(snapshot, "line history")
        result = line_history(
            self._context, snapshot, path, start=start, end=end, revision=revision
        )
        self._end(snapshot, "line history")
        return result

    def blame(
        self,
        snapshot: Snapshot,
        path: str | bytes,
        revision: str = "HEAD",
        *,
        start: int | None = None,
        end: int | None = None,
        mode: BlameMode | str = BlameMode.STRICT,
        ignore_revs: Sequence[str] = (),
    ) -> BlameResult:
        self._begin(snapshot, "blame")
        result = blame(
            self._context,
            snapshot,
            path,
            revision,
            start=start,
            end=end,
            mode=mode,
            ignore_revs=ignore_revs,
        )
        self._end(snapshot, "blame")
        return result

    def landed_evidence(
        self, snapshot: Snapshot, branch: str, baseline: BaselineResult | str | None = None
    ) -> LandedEvidence:
        self._begin(snapshot, "landed evidence")
        result = landed_evidence(self._context, snapshot, branch, baseline)
        self._end(snapshot, "landed evidence")
        return result
