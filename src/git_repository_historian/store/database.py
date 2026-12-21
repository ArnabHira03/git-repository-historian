from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final

from git_repository_historian.redaction.errors import RestoreError
from git_repository_historian.store.errors import (
    IndexAccessError,
    IndexDamagedError,
    IndexTablesError,
    UnsupportedDatabaseError,
)
from git_repository_historian.store.schema import APPLICATION_ID, TABLE_VERSION, TABLES

MINIMUM_SQLITE: Final = (3, 43, 0)
WAIT_SECONDS: Final = 10.0
_DAMAGE: Final = frozenset({sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB})
_PRIMARY: Final = 0xFF
REVISION: Final = "revision"


@contextmanager
def guarded() -> Iterator[None]:
    failure: IndexDamagedError | IndexAccessError
    try:
        yield
        return
    except RestoreError:
        failure = IndexDamagedError()
    except sqlite3.Error as error:
        code = getattr(error, "sqlite_errorcode", None)
        undecodable = code is None and isinstance(error, sqlite3.OperationalError)
        damaged = undecodable or (code is not None and code & _PRIMARY in _DAMAGE)
        failure = IndexDamagedError() if damaged else IndexAccessError()
    raise failure


def check_sqlite() -> None:
    if sqlite3.sqlite_version_info < MINIMUM_SQLITE:
        needed = ".".join(map(str, MINIMUM_SQLITE))
        raise UnsupportedDatabaseError(
            f"SQLite {needed} or later is needed; this Python uses {sqlite3.sqlite_version}"
        )
    connection = sqlite3.connect(":memory:")
    try:
        options = {row[0] for row in connection.execute("PRAGMA compile_options")}
    finally:
        connection.close()
    if "ENABLE_FTS5" not in options:
        raise UnsupportedDatabaseError("SQLite with FTS5 is needed for searching")


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(
        f"{path.as_uri()}?mode=rw", uri=True, isolation_level=None, timeout=WAIT_SECONDS
    )
    connection.execute("PRAGMA temp_store = MEMORY")
    connection.execute("PRAGMA trusted_schema = OFF")
    return connection


def create_database(path: Path) -> sqlite3.Connection:
    check_sqlite()
    with guarded():
        connection = _connect(path)
        try:
            connection.execute(f"PRAGMA application_id = {APPLICATION_ID}")
            connection.execute(f"PRAGMA user_version = {TABLE_VERSION}")
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = NORMAL")
            with transaction(connection):
                for statement in TABLES:
                    connection.execute(statement)
        except BaseException:
            connection.close()
            raise
    return connection


def open_database(path: Path, *, writable: bool, any_version: bool = False) -> sqlite3.Connection:
    check_sqlite()
    with guarded():
        connection = _connect(path)
        try:
            connection.execute("PRAGMA synchronous = NORMAL")
            if connection.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
                raise IndexDamagedError
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version != TABLE_VERSION and not any_version:
                raise IndexTablesError
            if not writable:
                connection.execute("PRAGMA query_only = ON")
        except BaseException:
            connection.close()
            raise
    return connection


@contextmanager
def transaction(connection: sqlite3.Connection, *, writing: bool = True) -> Iterator[None]:
    connection.execute("BEGIN IMMEDIATE" if writing else "BEGIN")
    try:
        yield
        if writing:
            _advance(connection)
    except BaseException:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")


def _advance(connection: sqlite3.Connection) -> None:
    connection.execute(
        "INSERT INTO meta (name, value) VALUES (?, '1') "
        "ON CONFLICT (name) DO UPDATE SET value = CAST(value AS INTEGER) + 1",
        (REVISION,),
    )


def read_revision(connection: sqlite3.Connection) -> int:
    row = connection.execute("SELECT value FROM meta WHERE name = ?", (REVISION,)).fetchone()
    if row is None:
        return 0
    if type(row[0]) is not str or not row[0].isascii() or not row[0].isdigit():
        raise RestoreError
    return int(row[0])


def read_meta(connection: sqlite3.Connection) -> dict[str, str]:
    return dict(connection.execute("SELECT name, value FROM meta"))


def write_meta(connection: sqlite3.Connection, **values: str) -> None:
    connection.executemany(
        "INSERT INTO meta (name, value) VALUES (?, ?) "
        "ON CONFLICT (name) DO UPDATE SET value = excluded.value",
        values.items(),
    )
