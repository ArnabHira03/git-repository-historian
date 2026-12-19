from __future__ import annotations

import dataclasses
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from git_repository_historian.store.models import Coverage, StoredCommit
from git_repository_historian.store.queries import HistoryIndex
from git_repository_historian.store.sync import IndexOptions, open_updated
from tests.conftest import TestRepo

CodeEntry = tuple[str, str, str, str, int]


@dataclass
class Store:
    repo: TestRepo
    options: IndexOptions

    def open(self, *, retry_missing: bool = False, **changes: Any) -> HistoryIndex:
        options = dataclasses.replace(self.options, **changes)
        return open_updated(self.repo.path, options, retry_missing=retry_missing)

    def update(self, **changes: Any) -> Coverage:
        with self.open(**changes) as index:
            return index.state().coverage

    @property
    def indexes(self) -> Path:
        assert self.options.index_folder is not None
        return self.options.index_folder

    @property
    def keys(self) -> Path:
        assert self.options.key_folder is not None
        return self.options.key_folder

    @property
    def repository_keys(self) -> list[str]:
        return [path.name for path in self.keys.iterdir() if path.name != "user"]

    @property
    def folder(self) -> Path:
        [found] = self.indexes.iterdir()
        return found

    @property
    def database(self) -> Path:
        [found] = self.folder.glob("*.db")
        return found

    def files(self) -> bytes:
        return b"".join(
            path.read_bytes() for path in sorted(self.indexes.rglob("*")) if path.is_file()
        )

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.database, isolation_level=None)

    def elsewhere(self, folder: Path) -> Store:
        options = dataclasses.replace(
            self.options, index_folder=folder / "indexes", key_folder=folder / "keys"
        )
        return Store(self.repo, options)


@pytest.fixture
def store(repo: TestRepo, tmp_path: Path) -> Store:
    return Store(
        repo,
        IndexOptions(
            key_folder=tmp_path / "keys",
            settings_folder=tmp_path / "settings",
            index_folder=tmp_path / "indexes",
        ),
    )


def all_commits(index: HistoryIndex) -> dict[str, StoredCommit]:
    page = index.find_commits(limit=10_000)
    assert page.following is None
    return {item.commit.sha: item for item in page.items}


def code_entries(store: Store) -> set[CodeEntry]:
    connection = store.connect()
    try:
        connection.execute(
            "CREATE VIRTUAL TABLE temp.words USING fts5vocab (main, code_search, instance)"
        )
        rows = connection.execute(
            "SELECT hex(c.sha), coalesce(n.text, o.text), w.col, w.term, w.offset "
            "FROM temp.words w JOIN code_files f ON f.id = w.doc "
            "JOIN commits c ON c.id = f.commit_id "
            "LEFT JOIN paths n ON n.id = f.new_path LEFT JOIN paths o ON o.id = f.old_path"
        ).fetchall()
        files = connection.execute("SELECT count(*) FROM code_files").fetchone()[0]
        entries = connection.execute("SELECT count(*) FROM code_search").fetchone()[0]
        assert files == entries
    finally:
        connection.close()
    found = {(sha.lower(), *rest) for sha, *rest in rows}
    assert len(found) == len(rows)
    return found
