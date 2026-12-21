from __future__ import annotations

import pytest

from git_repository_historian.redaction.errors import RestoreError
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.database import read_revision, transaction
from git_repository_historian.store.errors import ViewClosedError, ViewOpenError
from git_repository_historian.store.models import ViewState
from git_repository_historian.store.queries import HistoryIndex
from tests.conftest import TestRepo
from tests.store.conftest import Store


def commits_seen(view: ReadView) -> int:
    return int(view._reading().execute("SELECT count(*) FROM commits").fetchone()[0])


def view_state(index: HistoryIndex) -> ViewState:
    with index.read_view() as view:
        return view.state()


def test_each_completed_write_advances_the_revision(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a.txt", "one\n")
    with store.open() as index:
        first = view_state(index).stamp
    assert first.revision > 0
    assert first.database == store.database.stem
    repo.commit_file("a.txt", "two\n")
    with store.open() as index:
        second = view_state(index).stamp
    assert second.database == first.database
    assert second.revision > first.revision
    with store.open() as index:
        assert view_state(index).stamp.revision > second.revision


def test_a_rebuild_starts_a_new_database(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a.txt", "one\n")
    with store.open() as index:
        before = view_state(index).stamp
    store.database.unlink()
    with store.open() as index:
        assert view_state(index).stamp.database != before.database


def test_reading_the_revision(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a.txt", "one\n")
    store.update()
    connection = store.connect()
    try:
        assert read_revision(connection) > 0
        connection.execute("DELETE FROM meta WHERE name = 'revision'")
        assert read_revision(connection) == 0
        with transaction(connection):
            pass
        assert read_revision(connection) == 1
        with transaction(connection, writing=False):
            pass
        assert read_revision(connection) == 1
        with pytest.raises(ValueError), transaction(connection):
            raise ValueError
        assert read_revision(connection) == 1
        for value in ("", "-1", "x", "\u0663"):
            connection.execute("UPDATE meta SET value = ? WHERE name = 'revision'", (value,))
            with pytest.raises(RestoreError):
                read_revision(connection)
    finally:
        connection.close()


def test_the_view_does_not_see_an_update_made_during_it(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a.txt", "one\n")
    with store.open() as index, index.read_view() as view:
        entered = view.state()
        repo.commit_file("a.txt", "two\n")
        assert store.update().commits == 2
        assert commits_seen(view) == 1
        assert view.state() == entered
        assert entered.index.coverage.commits == 1
    with store.open() as index:
        later = view_state(index)
    assert later.index.coverage.commits == 2
    assert later.stamp.revision > entered.stamp.revision


def test_the_snapshot_starts_on_entry(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a.txt", "one\n")
    with store.open() as index, index.read_view() as view:
        repo.commit_file("a.txt", "two\n")
        store.update()
        assert commits_seen(view) == 1


def test_a_closed_view_refuses_to_read(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a.txt", "one\n")
    with store.open() as index:
        with index.read_view() as view:
            assert not view.closed
        assert view.closed
        with pytest.raises(ViewClosedError):
            view.state()
        with pytest.raises(ViewClosedError):
            view._reading()


def test_other_reads_wait_for_the_view_to_close(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a.txt", "one\n")
    with store.open() as index:
        with index.read_view():
            with pytest.raises(ViewOpenError):
                index.state()
            with pytest.raises(ViewOpenError), index.read_view():
                pass
        assert index.state().coverage.commits == 1


@pytest.mark.parametrize("failure", [ValueError("stop"), KeyboardInterrupt()])
def test_the_transaction_ends_after_a_failure(
    repo: TestRepo, store: Store, failure: BaseException
) -> None:
    repo.commit_file("a.txt", "one\n")
    with store.open() as index:
        with pytest.raises(type(failure)), index.read_view() as view:
            raise failure
        assert view.closed
        assert not index._connection.in_transaction
        assert index.state().coverage.commits == 1
        with index.read_view() as again:
            assert commits_seen(again) == 1


def test_the_transaction_ends_when_the_view_is_abandoned(repo: TestRepo, store: Store) -> None:
    repo.commit_file("a.txt", "one\n")
    with store.open() as index:
        opened = index.read_view()
        view = opened.__enter__()
        opened.__exit__(GeneratorExit, GeneratorExit(), None)
        assert view.closed
        assert not index._connection.in_transaction
        assert index.state().coverage.commits == 1
