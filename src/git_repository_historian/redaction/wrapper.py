from __future__ import annotations

import os
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from types import TracebackType
from typing import TypeVar

from git_repository_historian.models import CommitDetail, PatchEntry
from git_repository_historian.reader.errors import FailureClass, ReaderError
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import CommitStream, LocalGitReader
from git_repository_historian.redaction.convert import Cleaner, Converter, StandIns
from git_repository_historian.redaction.engine import PIECE_RULES, Redactor
from git_repository_historian.redaction.errors import (
    RedactedReadError,
    RedactionError,
    UnexpectedFailureError,
)
from git_repository_historian.redaction.fingerprints import KeyStore
from git_repository_historian.redaction.lookup import find_paths
from git_repository_historian.redaction.models import (
    IdentifierType,
    LookupFailure,
    RedactedChosenCommit,
    RedactedCommit,
    RedactedPatchEntry,
    RedactedPatchResult,
    RedactedRefChanges,
    RedactedRefsResult,
    RedactedSnapshot,
    RedactedStreamSummary,
    SafeName,
    contains_marker,
)
from git_repository_historian.redaction.policy import (
    LOCAL_POLICY,
    RedactionLimits,
    policy_version,
)
from git_repository_historian.redaction.restore import Renewer
from git_repository_historian.redaction.settings import load_settings

T = TypeVar("T")


def _safely(action: Callable[[], T]) -> T:
    failure: RedactionError
    try:
        return action()
    except ReaderError as error:
        failure = RedactedReadError.from_reader(error)
    except RedactionError:
        raise
    except Exception as error:
        failure = UnexpectedFailureError(type(error).__name__)
    raise failure


class RedactedCommitStream:
    def __init__(self, stream: CommitStream, converter: Converter) -> None:
        self._stream = stream
        self._converter = converter
        self._entered = False
        self._started = False
        self._closed = False
        self._summary: RedactedStreamSummary | None = None

    @property
    def summary(self) -> RedactedStreamSummary | None:
        return self._summary

    def __enter__(self) -> RedactedCommitStream:
        if self._entered:
            raise RuntimeError("commit stream already started")
        self._entered = True
        _safely(self._stream.__enter__)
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
        _safely(self._stream.close)

    def __iter__(self) -> Iterator[RedactedCommit]:
        if not self._entered:
            raise RuntimeError("commit stream must be used in a with block")
        if self._closed:
            raise RuntimeError("commit stream is closed")
        if self._started:
            raise RuntimeError("commit stream can only be iterated once")
        self._started = True
        return self._commits()

    def _commits(self) -> Iterator[RedactedCommit]:
        commits = _safely(lambda: iter(self._stream))

        def following() -> RedactedCommit | None:
            commit = next(commits, None)
            return None if commit is None else self._converter.commit(commit)

        while (found := _safely(following)) is not None:
            yield found
        _safely(self._finish)

    def _finish(self) -> None:
        summary = self._stream.summary
        if summary is not None:
            self._summary = self._converter.summary(summary)


class OpenedRepository:
    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        allow_paths: Iterable[str | os.PathLike[str]] = (),
        limits: Limits | None = None,
        git_path: str | os.PathLike[str] | None = None,
    ) -> None:
        self._reader = _safely(
            lambda: LocalGitReader(path, allow_paths=allow_paths, limits=limits, git_path=git_path)
        )

    @property
    def reader(self) -> LocalGitReader:
        return self._reader

    @property
    def shared_folder(self) -> Path:
        return Path(os.path.realpath(self._reader.common_dir))

    @property
    def folders(self) -> tuple[Path, ...]:
        return (self._reader.top, self._reader.git_dir, self._reader.common_dir)


class RedactingReader:
    def __init__(
        self,
        path: str | os.PathLike[str] | OpenedRepository,
        *,
        repository_id: str | None = None,
        key_folder: Path | None = None,
        settings_folder: Path | None = None,
        allow_paths: Iterable[str | os.PathLike[str]] = (),
        limits: Limits | None = None,
        redaction_limits: RedactionLimits | None = None,
        git_path: str | os.PathLike[str] | None = None,
    ) -> None:
        opened = (
            path
            if isinstance(path, OpenedRepository)
            else OpenedRepository(path, allow_paths=allow_paths, limits=limits, git_path=git_path)
        )
        outside = opened.folders
        keys = KeyStore(key_folder, outside=outside)
        chosen = redaction_limits or RedactionLimits()
        settings = load_settings(
            settings_folder, keys, outside=outside, piece_characters=chosen.piece_characters
        )
        self._repository_id = keys.create() if repository_id is None else repository_id
        self._reader = opened.reader
        self._cleaner = Cleaner(
            Redactor(
                chosen,
                piece_rules=(*PIECE_RULES, *settings.patterns),
                allows=settings.allows if settings.allowed else None,
            ),
            keys.load(self._repository_id),
            policy_version(LOCAL_POLICY, chosen, settings.digest()),
        )

    @property
    def repository_id(self) -> str:
        return self._repository_id

    @property
    def policy_version(self) -> str:
        return self._cleaner.version

    def snapshot(self) -> RedactedSnapshot:
        return _safely(lambda: Converter(self._cleaner).snapshot(self._reader.snapshot()))

    def refs(self, snapshot: RedactedSnapshot) -> RedactedRefsResult:
        _check_snapshot(snapshot, "refs")

        def read() -> RedactedRefsResult:
            stand_ins = StandIns(self._cleaner, snapshot)
            result = self._reader.refs(stand_ins.snapshot(snapshot))
            return Converter(self._cleaner, stand_ins.names).refs(result)

        return _safely(read)

    def commits(
        self,
        snapshot: RedactedSnapshot,
        since: RedactedSnapshot | None = None,
        detail: CommitDetail | str = CommitDetail.FULL,
    ) -> RedactedCommitStream:
        _check_snapshot(snapshot, "commits")
        if since is not None:
            _check_snapshot(since, "commits")

        def open_stream() -> RedactedCommitStream:
            known = (snapshot,) if since is None else (since, snapshot)
            stand_ins = StandIns(self._cleaner, *known)
            current = stand_ins.snapshot(snapshot)
            earlier = None if since is None else stand_ins.snapshot(since)
            stream = self._reader.commits(current, earlier, detail)
            return RedactedCommitStream(stream, Converter(self._cleaner, stand_ins.names))

        return _safely(open_stream)

    def ref_changes(
        self, since: RedactedSnapshot, snapshot: RedactedSnapshot
    ) -> RedactedRefChanges:
        _check_snapshot(since, "ref changes")
        _check_snapshot(snapshot, "ref changes")

        def read() -> RedactedRefChanges:
            stand_ins = StandIns(self._cleaner, since, snapshot)
            result = self._reader.ref_changes(
                stand_ins.snapshot(since), stand_ins.snapshot(snapshot)
            )
            return Converter(self._cleaner, stand_ins.names).ref_changes(result)

        return _safely(read)

    def patch(
        self,
        snapshot: RedactedSnapshot,
        revision: str,
        parent: int = 1,
        paths: Sequence[str | SafeName] | None = None,
    ) -> RedactedPatchResult | LookupFailure:
        _check_snapshot(snapshot, "patch")
        _check_revision(revision, "patch")
        chosen = None if paths is None else _checked_paths(paths, "patch")

        def read() -> RedactedPatchResult | LookupFailure:
            stand_ins = StandIns(self._cleaner, snapshot)
            current = stand_ins.snapshot(snapshot)
            commit = revision
            wanted: list[str | bytes] | None = None
            if chosen is not None:
                found = find_paths(self._reader, self._cleaner, current, revision, chosen)
                if isinstance(found, LookupFailure):
                    return found
                commit, wanted = found.revision, list(found.paths)
            result = self._reader.patch(current, commit, parent, wanted)
            return Converter(self._cleaner, stand_ins.names).patch(result)

        return _safely(read)

    def patches(
        self, snapshot: RedactedSnapshot, commits: Sequence[str]
    ) -> Generator[RedactedPatchEntry, None, None]:
        _check_snapshot(snapshot, "patches")

        def start() -> tuple[Generator[PatchEntry, None, None], Mapping[str, SafeName]]:
            stand_ins = StandIns(self._cleaner, snapshot)
            return self._reader.patches(stand_ins.snapshot(snapshot), commits), stand_ins.names

        return self._entries(*_safely(start))

    def _entries(
        self, source: Generator[PatchEntry, None, None], names: Mapping[str, SafeName]
    ) -> Generator[RedactedPatchEntry, None, None]:
        def following() -> RedactedPatchEntry | None:
            entry = next(source, None)
            return None if entry is None else Converter(self._cleaner, names).patch_entry(entry)

        try:
            while (found := _safely(following)) is not None:
                yield found
        finally:
            _safely(source.close)

    def chosen_commits(
        self, snapshot: RedactedSnapshot, commits: Sequence[str], *, seconds: float
    ) -> tuple[RedactedChosenCommit, ...]:
        _check_snapshot(snapshot, "chosen commits")

        def read() -> tuple[RedactedChosenCommit, ...]:
            stand_ins = StandIns(self._cleaner, snapshot)
            current = stand_ins.snapshot(snapshot)
            found = self._reader.chosen_commits(current, commits, seconds=seconds)
            converter = Converter(self._cleaner, stand_ins.names)
            return tuple([converter.chosen_commit(commit) for commit in found])

        return _safely(read)

    def renew(self, commit: RedactedCommit) -> RedactedCommit:
        return _safely(lambda: Renewer(self._cleaner).commit(commit))


def _check_snapshot(snapshot: RedactedSnapshot, operation: str) -> None:
    if not isinstance(snapshot, RedactedSnapshot):
        raise RedactedReadError(FailureClass.REQUEST, operation=operation)


def _check_revision(revision: str, operation: str) -> None:
    if not isinstance(revision, str) or contains_marker(revision):
        raise RedactedReadError(FailureClass.REQUEST, operation=operation)


def _checked_paths(paths: Sequence[str | SafeName], operation: str) -> tuple[str | SafeName, ...]:
    if isinstance(paths, (list, tuple)) and all(map(_is_usable_path, paths)):
        return tuple(paths)
    raise RedactedReadError(FailureClass.REQUEST, operation=operation)


def _is_usable_path(path: object) -> bool:
    if isinstance(path, SafeName):
        return path.identifier is IdentifierType.PATH
    return isinstance(path, str) and not contains_marker(path)
