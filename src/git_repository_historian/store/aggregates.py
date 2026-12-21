from __future__ import annotations

import sqlite3

from git_repository_historian.store.errors import ViewClosedError
from git_repository_historian.store.models import ViewState


class ReadView:
    __slots__ = ("_connection", "_state")

    def __init__(self, connection: sqlite3.Connection, state: ViewState) -> None:
        self._connection: sqlite3.Connection | None = connection
        self._state = state

    @property
    def closed(self) -> bool:
        return self._connection is None

    def close(self) -> None:
        self._connection = None

    def _reading(self) -> sqlite3.Connection:
        connection = self._connection
        if connection is None or not connection.in_transaction:
            raise ViewClosedError
        return connection

    def state(self) -> ViewState:
        self._reading()
        return self._state
