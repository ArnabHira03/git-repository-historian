from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from types import TracebackType
from typing import TypeVar

from git_repository_historian.models import CommitDetail
from git_repository_historian.reader.errors import FailureClass, ReaderError
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import CommitStream, LocalGitReader
from git_repository_historian.redaction.convert import Cleaner, Converter, StandIns
from git_repository_historian.redaction.engine import Redactor
from git_repository_historian.redaction.errors import (
    RedactedReadError,
    RedactionError,
    UnexpectedFailureError,
)
from git_repository_historian.redaction.fingerprints import KeyStore
from git_repository_historian.redaction.models import (
    RedactedCommit,
    RedactedRefsResult,
    RedactedSnapshot,
    RedactedStreamSummary,
)
from git_repository_historian.redaction.policy import DRAFT_POLICY_VERSION, RedactionLimits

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


class RedactingReader:
    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        repository_id: str | None = None,
        key_folder: Path | None = None,
        allow_paths: Iterable[str | os.PathLike[str]] = (),
        limits: Limits | None = None,
        redaction_limits: RedactionLimits | None = None,
        git_path: str | os.PathLike[str] | None = None,
    ) -> None:
        reader = _safely(
            lambda: LocalGitReader(path, allow_paths=allow_paths, limits=limits, git_path=git_path)
        )
        keys = KeyStore(key_folder, outside=(reader.top, reader.git_dir, reader.common_dir))
        self._repository_id = keys.create() if repository_id is None else repository_id
        self._reader = reader
        self._cleaner = Cleaner(
            Redactor(redaction_limits), keys.load(self._repository_id), DRAFT_POLICY_VERSION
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
            stand_ins = StandIns()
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
            stand_ins = StandIns()
            current = stand_ins.snapshot(snapshot)
            earlier = None if since is None else stand_ins.snapshot(since)
            stream = self._reader.commits(current, earlier, detail)
            return RedactedCommitStream(stream, Converter(self._cleaner, stand_ins.names))

        return _safely(open_stream)


def _check_snapshot(snapshot: RedactedSnapshot, operation: str) -> None:
    if not isinstance(snapshot, RedactedSnapshot):
        raise RedactedReadError(FailureClass.REQUEST, operation=operation)
