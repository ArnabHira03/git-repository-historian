from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from git_repository_historian.models import CommitPaths, LimitKind, Snapshot
from git_repository_historian.reader.arguments import HEX_DIGITS
from git_repository_historian.reader.errors import (
    LimitReachedError,
    MissingObjectError,
    RequestError,
)
from git_repository_historian.reader.local import LocalGitReader
from git_repository_historian.redaction.convert import Cleaner
from git_repository_historian.redaction.models import (
    IdentifierType,
    LookupFailure,
    LookupFailureReason,
    SafeName,
)


@dataclass(frozen=True, slots=True)
class FoundPaths:
    revision: str
    paths: tuple[str | bytes, ...]


@dataclass(frozen=True, slots=True)
class _Unlisted:
    reason: LookupFailureReason
    object_id: str | None


def find_paths(
    reader: LocalGitReader,
    cleaner: Cleaner,
    snapshot: Snapshot,
    revision: str,
    paths: Sequence[str | SafeName],
) -> FoundPaths | LookupFailure:
    hidden = {
        path.fingerprint: path
        for path in paths
        if isinstance(path, SafeName) and path.fingerprint is not None
    }
    found: dict[str, bytes] = {}
    if hidden:
        listed = _list_paths(reader, snapshot, revision)
        if isinstance(listed, _Unlisted):
            return _failure(listed, hidden.values())
        revision = listed.commit
        missing = set(hidden)
        _match(cleaner, listed.paths, missing, found)
        problem = _Unlisted(LookupFailureReason.NO_MATCH, listed.commit)
        for parent in listed.parents:
            if not missing:
                break
            earlier = _list_paths(reader, snapshot, parent)
            if isinstance(earlier, CommitPaths):
                _match(cleaner, earlier.paths, missing, found)
            elif problem.reason is LookupFailureReason.NO_MATCH:
                problem = earlier
        if missing:
            return _failure(
                problem, (hidden[fingerprint] for fingerprint in hidden if fingerprint in missing)
            )
    return FoundPaths(revision, tuple(_original(path, found) for path in paths))


def _failure(problem: _Unlisted, names: Iterable[SafeName]) -> LookupFailure:
    return LookupFailure(reason=problem.reason, names=tuple(names), object_id=problem.object_id)


def _original(path: str | SafeName, found: dict[str, bytes]) -> str | bytes:
    if isinstance(path, str):
        return path
    return path.text if path.fingerprint is None else found[path.fingerprint]


def _match(
    cleaner: Cleaner, paths: Iterable[bytes], missing: set[str], found: dict[str, bytes]
) -> None:
    for path in paths:
        if not missing:
            return
        fingerprint = cleaner.fingerprint(IdentifierType.PATH, path)
        if fingerprint in missing:
            missing.remove(fingerprint)
            found[fingerprint] = path


def _list_paths(
    reader: LocalGitReader, snapshot: Snapshot, revision: str
) -> CommitPaths | _Unlisted:
    try:
        return reader.paths_at(snapshot, revision)
    except RequestError:
        if snapshot.object_format is not reader.object_format or not _is_full_id(
            revision, snapshot
        ):
            raise
        return _Unlisted(LookupFailureReason.COMMIT_MISSING, revision)
    except MissingObjectError as error:
        tips = {position.target for position in snapshot.refs}
        if error.object_id is not None and error.object_id in {revision, *tips}:
            return _Unlisted(LookupFailureReason.COMMIT_MISSING, error.object_id)
        return _Unlisted(LookupFailureReason.FOLDER_DATA_MISSING, error.object_id)
    except LimitReachedError as error:
        if error.kind is LimitKind.PROCESS_SLOTS:
            raise
        return _Unlisted(LookupFailureReason.LIMIT_REACHED, error.object_id)


def _is_full_id(revision: str, snapshot: Snapshot) -> bool:
    return len(revision) == snapshot.object_format.hex_length and HEX_DIGITS.issuperset(revision)
