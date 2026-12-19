from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, suppress
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Final

from git_repository_historian.models import Completeness
from git_repository_historian.reader.limits import Limits
from git_repository_historian.redaction.errors import (
    KeyMissingError,
    RedactedReadError,
    RedactionError,
    UnexpectedFailureError,
)
from git_repository_historian.redaction.fingerprints import KeyStore
from git_repository_historian.redaction.models import (
    RedactedCommit,
    RedactedSnapshot,
    RedactedStreamSummary,
)
from git_repository_historian.redaction.policy import RedactionLimits
from git_repository_historian.redaction.restore import restore
from git_repository_historian.redaction.wrapper import OpenedRepository, RedactingReader
from git_repository_historian.store.database import (
    create_database,
    guarded,
    open_database,
    read_meta,
    transaction,
    write_meta,
)
from git_repository_historian.store.errors import (
    IndexAccessError,
    IndexBusyError,
    IndexDamagedError,
    IndexTablesError,
    StoreError,
)
from git_repository_historian.store.location import Current, IndexFolder
from git_repository_historian.store.models import (
    CodeStatus,
    IndexStatus,
    Note,
    Outdated,
    Stage,
    Visibility,
)
from git_repository_historian.store.queries import HistoryIndex
from git_repository_historian.store.records import Records, from_blob, saved_fields

BUSY_SECONDS: Final = 10.0
BATCH_COMMITS: Final = 200
REPORT_EVERY: Final = 500

Progress = Callable[[Stage, int, int | None], None]


@dataclass(frozen=True, slots=True, kw_only=True)
class IndexOptions:
    allow_paths: tuple[str | os.PathLike[str], ...] = ()
    git_path: str | os.PathLike[str] | None = None
    limits: Limits | None = None
    redaction_limits: RedactionLimits | None = None
    key_folder: Path | None = None
    settings_folder: Path | None = None
    index_folder: Path | None = None
    busy_seconds: float = BUSY_SECONDS


class _DifferentRepositoryError(Exception):
    pass


def _ignore(stage: Stage, done: int, total: int | None) -> None:
    return None


@dataclass(slots=True)
class _Place:
    options: IndexOptions
    opened: OpenedRepository
    folder: IndexFolder
    keys: KeyStore


def _locate(path: str | os.PathLike[str], options: IndexOptions) -> _Place:
    opened = OpenedRepository(
        path,
        allow_paths=options.allow_paths,
        limits=options.limits,
        git_path=options.git_path,
    )
    outside = (*opened.folders, opened.shared_folder)
    return _Place(
        options,
        opened,
        IndexFolder(options.index_folder, opened.shared_folder, outside),
        KeyStore(options.key_folder, outside=outside),
    )


def _open_reader(place: _Place, repository_id: str | None) -> RedactingReader:
    return RedactingReader(
        place.opened,
        repository_id=repository_id,
        key_folder=place.options.key_folder,
        settings_folder=place.options.settings_folder,
        redaction_limits=place.options.redaction_limits,
    )


def open_updated(
    path: str | os.PathLike[str],
    options: IndexOptions | None = None,
    *,
    progress: Progress = _ignore,
    retry_missing: bool = False,
) -> HistoryIndex:
    place = _locate(path, options or IndexOptions())
    seconds = place.options.busy_seconds
    while True:
        try:
            with place.folder.writer(seconds, lambda: progress(Stage.WAITING, 0, None)):
                return _Updater(place, progress).run(retry_missing)
        except IndexBusyError:
            found = _open_usable(place)
            if found is not None:
                return found


def _open_usable(place: _Place) -> HistoryIndex | None:
    found: HistoryIndex | None = None
    try:
        found = _open_index(place.folder, Outdated.BUSY)
        if found is not None:
            repository_id = found.repository_id
            if _open_reader(place, repository_id).policy_version == found.policy_version:
                return found
    except (IndexDamagedError, IndexTablesError, KeyMissingError):
        pass
    if found is not None:
        found.close()
    return None


def _open_index(
    folder: IndexFolder, outdated: Outdated | None = None, notes: Sequence[Note] = ()
) -> HistoryIndex | None:
    lease = folder.reading()
    current = lease.__enter__()
    if current is None:
        lease.__exit__(None, None, None)
        return None
    try:
        return HistoryIndex(folder, lease, current, outdated=outdated, notes=tuple(notes))
    except BaseException:
        lease.__exit__(None, None, None)
        raise


def read_status(
    path: str | os.PathLike[str], options: IndexOptions | None = None
) -> IndexStatus | None:
    place = _locate(path, options or IndexOptions())
    index = _open_index(place.folder)
    if index is None:
        return None
    with index:
        try:
            version = _open_reader(place, index.repository_id).policy_version
        except KeyMissingError:
            version = ""
        needs_rebuild = version != index.policy_version
        return IndexStatus(place.folder.path, place.folder.size(), index.state(), needs_rebuild)


def delete_index(path: str | os.PathLike[str], options: IndexOptions | None = None) -> bool:
    place = _locate(path, options or IndexOptions())
    if not place.folder.exists():
        return False
    with place.folder.writer(place.options.busy_seconds):
        current: Current | None = None
        with suppress(IndexDamagedError):
            current = place.folder.current()
        place.folder.remove_all()
        if current is not None:
            place.keys.delete(current.repository_id)
    return True


def _pointing_at(snapshot: RedactedSnapshot, commits: Sequence[str]) -> RedactedSnapshot:
    refs = [
        {
            "name": {"identifier": "branch", "text": f"refs/heads/stored-{number}"},
            "kind": "branch",
            "target": sha,
        }
        for number, sha in enumerate(commits)
    ]
    fields = saved_fields(snapshot) | {
        "refs": refs,
        "head": {"sha": None, "symbolic_target": None, "detached": False},
    }
    return restore(RedactedSnapshot, fields)


def _limits_digest(limits: Limits) -> str:
    return hashlib.sha256(json.dumps(asdict(limits), sort_keys=True).encode()).hexdigest()


@dataclass(slots=True)
class _Updater:
    place: _Place
    progress: Progress
    notes: list[Note] = field(default_factory=list)

    def run(self, retry_missing: bool) -> HistoryIndex:
        folder = self.place.folder
        current = self._current()
        folder.clean(None if current is None else current.name)
        outdated: Outdated | None = None
        if current is None:
            self._build(None, None)
        else:
            try:
                outdated = self._use(current, retry_missing)
            except IndexDamagedError:
                self.notes += [Note.INDEX_DAMAGED, Note.COMMITS_LOST]
                self._build(current.repository_id, None)
        found = _open_index(folder, outdated, self.notes)
        if found is None:
            raise IndexAccessError
        return found

    def _current(self) -> Current | None:
        try:
            return self.place.folder.current()
        except IndexDamagedError:
            self.notes += [Note.INDEX_DAMAGED, Note.COMMITS_LOST]
            return None

    def _use(self, current: Current, retry_missing: bool) -> Outdated | None:
        folder = self.place.folder
        path = folder.file(current.name)
        if folder.is_marked_damaged(current.name) or not path.exists():
            raise IndexDamagedError
        folder.check_file(path)
        try:
            connection = open_database(path, writable=True)
        except IndexTablesError:
            self.notes.append(Note.TABLES_CHANGED)
            self._rebuild(current, current.repository_id)
            return None
        with closing(connection):
            with guarded():
                meta = read_meta(connection)
                if retry_missing and connection.execute("PRAGMA quick_check(1)").fetchone() != (
                    "ok",
                ):
                    raise IndexDamagedError
            if meta.get("repository") != current.repository_id:
                raise IndexDamagedError
            reader: RedactingReader | None = None
            with suppress(KeyMissingError):
                reader = _open_reader(self.place, current.repository_id)
            if reader is not None and reader.policy_version == meta.get("policy"):
                return self._update(current, connection, reader, meta, retry_missing)
        if reader is None:
            self.notes.append(Note.KEY_MISSING)
            self._rebuild(current, None)
        else:
            self.notes.append(Note.RULES_CHANGED)
            self._rebuild(current, current.repository_id)
        return None

    def _rebuild(self, current: Current, repository_id: str | None) -> None:
        path = self.place.folder.file(current.name)
        connection: sqlite3.Connection | None = None
        with suppress(IndexDamagedError):
            connection = open_database(path, writable=False, any_version=True)
        if connection is None:
            self.notes.append(Note.COMMITS_LOST)
            self._build(repository_id, None)
            return
        with closing(connection):
            self._build(repository_id, connection)

    def _build(self, repository_id: str | None, old: sqlite3.Connection | None) -> None:
        reader: RedactingReader | None = None
        if repository_id is not None:
            with suppress(KeyMissingError):
                reader = _open_reader(self.place, repository_id)
        created = reader is None
        if reader is None:
            reader = _open_reader(self.place, None)
        folder = self.place.folder
        name = ""
        switched = False
        try:
            name = folder.new_database()
            connection = create_database(folder.file(name))
            with closing(connection):
                work = _Work(self.place, connection, reader, self.progress)
                with guarded(), transaction(connection):
                    write_meta(
                        connection,
                        repository=reader.repository_id,
                        path=os.fsencode(self.place.opened.shared_folder).hex(),
                        policy=reader.policy_version,
                        limits=_limits_digest(work.limits),
                    )
                    snapshot = reader.snapshot()
                    work.full_read(snapshot)
                    if old is not None and not work.carry_over(old, snapshot):
                        self.notes.append(Note.COMMITS_LOST)
                folder.switch(Current(name, reader.repository_id))
                switched = True
                if old is not None:
                    old.close()
                folder.clean(name)
                self._index_code(work, snapshot)
        except BaseException:
            if not switched:
                if name:
                    folder.remove_database(name)
                if created:
                    with suppress(RedactionError):
                        self.place.keys.delete(reader.repository_id)
            raise

    def _update(
        self,
        current: Current,
        connection: sqlite3.Connection,
        reader: RedactingReader,
        meta: dict[str, str],
        retry_missing: bool,
    ) -> Outdated | None:
        work = _Work(self.place, connection, reader, self.progress)
        failed = False
        try:
            snapshot = work.update_commits(
                retry_missing, meta.get("limits") != _limits_digest(work.limits)
            )
        except _DifferentRepositoryError:
            failed = False
            snapshot = None
        except (RedactedReadError, UnexpectedFailureError, IndexAccessError):
            failed = True
            snapshot = None
        if failed:
            with suppress(StoreError), guarded(), transaction(connection):
                write_meta(connection, failed="1")
            return Outdated.UPDATE_FAILED
        if snapshot is None:
            self.notes.append(Note.DIFFERENT_REPOSITORY)
            connection.close()
            self._build(None, None)
            self.place.keys.delete(current.repository_id)
            return None
        self._index_code(work, snapshot)
        return None

    def _index_code(self, work: _Work, snapshot: RedactedSnapshot) -> None:
        try:
            work.index_code(snapshot)
        except KeyboardInterrupt:
            self.notes.append(Note.CODE_INTERRUPTED)
        except (RedactedReadError, UnexpectedFailureError, IndexAccessError):
            self.notes.append(Note.CODE_STOPPED)


class _Work:
    def __init__(
        self,
        place: _Place,
        connection: sqlite3.Connection,
        reader: RedactingReader,
        progress: Progress,
    ) -> None:
        self.limits = place.options.limits or Limits()
        self._connection = connection
        self._reader = reader
        self._progress = progress
        self._records = Records(connection, reader.policy_version)

    def _now(self) -> int:
        return int(time.time())

    def update_commits(self, retry_missing: bool, limits_changed: bool) -> RedactedSnapshot:
        with guarded():
            saved = self._records.snapshot()
            history = self._records.history()
        snapshot = self._reader.snapshot()
        repeat = history.completeness is not Completeness.COMPLETE and (
            retry_missing or limits_changed
        )
        with guarded(), transaction(self._connection):
            if limits_changed:
                self._wait_again(CodeStatus.LIMIT_REACHED)
            if retry_missing:
                self._wait_again(CodeStatus.CONTENT_MISSING)
            if repeat:
                self.full_read(snapshot)
            elif snapshot != saved:
                self._read_difference(saved, snapshot)
            write_meta(
                self._connection,
                checked=str(self._now()),
                failed="",
                limits=_limits_digest(self.limits),
            )
        return snapshot

    def _wait_again(self, status: CodeStatus) -> None:
        self._connection.execute(
            "UPDATE commits SET code_status = ? WHERE code_status = ? AND visibility <> ?",
            (CodeStatus.WAITING.value, status.value, Visibility.GONE.value),
        )

    def _read_difference(self, saved: RedactedSnapshot, snapshot: RedactedSnapshot) -> None:
        changes = self._reader.ref_changes(saved, snapshot)
        if changes.full_read_required is not None or changes.mailmap_changed:
            self.full_read(snapshot)
            return
        expected = set(changes.newly_reachable)
        delivered: set[str] = set()
        with self._reader.commits(snapshot, since=saved) as stream:
            for commit in stream:
                self._records.put(commit, Visibility.REACHABLE)
                delivered.add(commit.sha)
        summary = stream.summary
        if summary is None or delivered != expected:
            self.full_read(snapshot)
            return
        self._connection.executemany(
            "UPDATE commits SET visibility = ? WHERE sha = ? AND visibility <> ?",
            [
                (Visibility.UNREACHABLE.value, bytes.fromhex(sha), Visibility.GONE.value)
                for sha in changes.newly_unreachable
            ],
        )
        self._save_snapshot(snapshot, summary)

    def _save_snapshot(self, snapshot: RedactedSnapshot, summary: RedactedStreamSummary) -> None:
        refs = self._reader.refs(snapshot)
        self._records.put_snapshot(snapshot, summary, refs, self._now())
        write_meta(self._connection, checked=str(self._now()), failed="")

    def full_read(self, snapshot: RedactedSnapshot) -> None:
        connection = self._connection
        stored = connection.execute("SELECT count(*) FROM commits").fetchone()[0]
        connection.execute("DROP TABLE IF EXISTS temp.seen")
        connection.execute("CREATE TEMP TABLE seen (id INTEGER PRIMARY KEY)")
        known = delivered = 0
        with self._reader.commits(snapshot) as stream:
            for commit in stream:
                row, added = self._records.put(commit, Visibility.REACHABLE)
                connection.execute("INSERT OR IGNORE INTO temp.seen VALUES (?)", (row,))
                known += not added
                delivered += 1
                if delivered % REPORT_EVERY == 0:
                    self._progress(Stage.COMMITS, delivered, None)
        self._progress(Stage.COMMITS, delivered, delivered)
        summary = stream.summary
        if summary is None:
            raise IndexAccessError
        if stored and not known and not self._finds_any(snapshot):
            raise _DifferentRepositoryError
        complete = summary.certainty.completeness is Completeness.COMPLETE
        seen = [Visibility.REACHABLE.value]
        if complete:
            seen.append(Visibility.NOT_VISIBLE.value)
        unseen = Visibility.UNREACHABLE if complete else Visibility.NOT_VISIBLE
        marks = ", ".join("?" * len(seen))
        connection.execute(
            f"UPDATE commits SET visibility = ? WHERE visibility IN ({marks}) "  # noqa: S608
            "AND id NOT IN (SELECT id FROM temp.seen)",
            (unseen.value, *seen),
        )
        connection.execute("DROP TABLE temp.seen")
        self._wait_again(CodeStatus.CONTENT_MISSING)
        self._save_snapshot(snapshot, summary)

    def _finds_any(self, snapshot: RedactedSnapshot) -> bool:
        rows = self._connection.execute(
            "SELECT sha FROM commits WHERE id NOT IN (SELECT id FROM temp.seen)"
        )
        commits = [from_blob(sha) for (sha,) in rows]
        return next(self._by_id(snapshot, commits), None) is not None

    def _by_id(
        self, snapshot: RedactedSnapshot, commits: Sequence[str]
    ) -> Iterator[RedactedCommit]:
        if not commits:
            return
        wanted = set(commits)
        with self._reader.commits(_pointing_at(snapshot, commits), since=snapshot) as stream:
            for commit in stream:
                if commit.sha in wanted:
                    yield commit

    def carry_over(self, old: sqlite3.Connection, snapshot: RedactedSnapshot) -> bool:
        complete = self._records.history().completeness is Completeness.COMPLETE
        hidden = Visibility.UNREACHABLE if complete else Visibility.NOT_VISIBLE
        try:
            with guarded():
                version = read_meta(old).get("policy", "")
                rows = [
                    (row, from_blob(sha)) for row, sha in old.execute("SELECT id, sha FROM commits")
                ]
                here = self._records.ids([sha for _, sha in rows])
                lost = {sha: row for row, sha in rows if sha not in here}
        except (IndexDamagedError, IndexAccessError):
            return False
        for commit in self._by_id(snapshot, list(lost)):
            self._records.put(commit, hidden)
            del lost[commit.sha]
        source = Records(old, version)
        for row in lost.values():
            try:
                with guarded():
                    [stored] = source.load([row])
            except (IndexDamagedError, IndexAccessError):
                return False
            renewed = self._reader.renew(stored.commit)
            found, _ = self._records.put(renewed, Visibility.GONE, redacted_again=True)
            self._connection.execute(
                "UPDATE commits SET code_status = ? WHERE id = ? AND code_status = ?",
                (CodeStatus.CONTENT_MISSING.value, found, CodeStatus.WAITING.value),
            )
        return True

    def index_code(self, snapshot: RedactedSnapshot) -> None:
        connection = self._connection
        with guarded():
            total = connection.execute(
                "SELECT count(*) FROM commits WHERE code_status = ?", (CodeStatus.WAITING.value,)
            ).fetchone()[0]
        done = 0
        while True:
            with guarded():
                rows = connection.execute(
                    "SELECT id, sha FROM commits WHERE code_status = ? "
                    "ORDER BY committer_seconds DESC, id LIMIT ?",
                    (CodeStatus.WAITING.value, BATCH_COMMITS),
                ).fetchall()
                batch = {from_blob(sha): row for row, sha in rows}
            if not batch:
                return
            self._progress(Stage.CODE, done, total)
            self._index_batch(snapshot, batch)
            done += len(batch)
            self._progress(Stage.CODE, done, total)

    def _index_batch(self, snapshot: RedactedSnapshot, batch: dict[str, int]) -> None:
        waiting = dict(batch)
        try:
            with guarded(), transaction(self._connection):
                with closing(self._reader.patches(snapshot, list(batch))) as entries:
                    for entry in entries:
                        self._records.put_code(waiting.pop(entry.commit), entry)
                if waiting:
                    raise IndexAccessError
        except BaseException:
            self._records.forget_cached_rows()
            raise
