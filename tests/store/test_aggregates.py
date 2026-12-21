from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

from git_repository_historian.models import ChangeKind, CommitReferenceKind, RenameDetection
from git_repository_historian.redaction.models import MARKER, RedactedFileChange, SafeName
from git_repository_historian.store import aggregates
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.errors import SearchRequestError, ViewClosedError
from git_repository_historian.store.models import (
    AreaCommit,
    ChangeRow,
    CommitChanges,
    CommitSize,
    LeftOut,
    PathKey,
    Selection,
    StoredCommit,
    Visibility,
)
from tests.conftest import BASE_EPOCH, TestRepo
from tests.redaction.test_wrapper import token
from tests.store.conftest import Store, all_commits

EVERY = frozenset(Visibility)


@dataclass
class History:
    commits: dict[str, StoredCommit]
    hidden: str
    lost: str
    merge: str
    revert: str
    reverted: str
    picked: str
    source: str
    second_author: str


def dated(repo: TestRepo, *args: str) -> str:
    stamp = repo.tick()
    saved = dict(repo.env)
    repo.env |= {"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
    try:
        repo.git(*args)
    finally:
        repo.env = saved
    return repo.rev()


@pytest.fixture
def history(repo: TestRepo, store: Store) -> History:
    repo.commit_file("a.txt", "one\n")
    repo.write("src/x.py", "x = 1\n")
    repo.write("src/y.py", "y = 1\n")
    repo.commit("start src")
    reverted = repo.commit_file("src/y.py", "y = 2\n")
    revert = dated(repo, "revert", "--no-edit", "HEAD")
    (repo.path / "lib").mkdir()
    repo.git("mv", "src/x.py", "lib/x.py")
    repo.commit("move x")
    repo.git("rm", "-q", "a.txt")
    repo.commit("drop a")
    repo.commit_file("a.txt", "again\n")
    repo.write("image.bin", b"\0\1\2\3" * 10)
    repo.write("uv.lock", "lock\n")
    repo.commit("binary and lock")
    hidden = token("P")
    repo.commit_file(f"{hidden}.txt", "secret path\n")
    repo.git("checkout", "-q", "-b", "side")
    repo.commit_file("lib/z.py", "z = 1\n")
    repo.git("checkout", "-q", "-b", "other", "main")
    source = repo.commit_file("lib/w.py", "w = 1\n")
    repo.git("checkout", "-q", "main")
    repo.commit_file("lib/x.py", "x = 2\nx = 3\n")
    merge = repo.merge("side")
    picked = dated(repo, "cherry-pick", "-x", source)
    repo.git("tag", "v1.0")
    repo.git("tag", "-a", "v1.1", "-m", "release", "HEAD~1")
    repo.git("tag", "notes")
    repo.env |= {"GIT_AUTHOR_NAME": "Second", "GIT_AUTHOR_EMAIL": "Second@Example.com"}
    repo.write("a.txt", "third\n")
    second_author = repo.commit_file("lib/x.py", "x = 4\n")
    repo.git("checkout", "-q", "-b", "temporary")
    lost = repo.commit_file("lost.txt", "lost\n")
    repo.git("checkout", "-q", "main")
    store.update()
    repo.git("branch", "-q", "-D", "temporary")
    with store.open() as index:
        commits = all_commits(index)
    assert commits[lost].visibility is not Visibility.REACHABLE
    return History(commits, hidden, lost, merge, revert, reverted, picked, source, second_author)


@pytest.fixture
def view(store: Store, history: History) -> Iterator[ReadView]:
    with store.open() as index, index.read_view() as opened:
        yield opened


def key(name: SafeName | None) -> PathKey | None:
    if name is None:
        return None
    return PathKey(None if name.hidden else name.text, name.fingerprint)


def change_row(change: RedactedFileChange) -> ChangeRow:
    return ChangeRow(
        change.kind,
        key(change.old_path),
        key(change.new_path),
        change.score,
        change.added_lines,
        change.deleted_lines,
        change.line_counts_missing,
    )


def emails(view: ReadView) -> dict[int, str | None]:
    return {person.key: person.email for person in view.people()}


def expected(
    view: ReadView,
    history: History,
    selection: Selection,
    keep: Callable[[StoredCommit], bool] = lambda _: True,
) -> list[CommitChanges]:
    by_email = {email: row for row, email in emails(view).items()}
    left_out = selection.leave_out_paths
    found = []
    for stored in history.commits.values():
        commit = stored.commit
        merge = len(commit.parents) > 1
        if stored.visibility not in selection.visibility or (merge and not selection.merges):
            continue
        if commit.sha in selection.leave_out_commits or not keep(stored):
            continue
        changes = tuple(
            change_row(change)
            for change in commit.changes
            if key(change.new_path or change.old_path) not in left_out
        )
        found.append(
            CommitChanges(
                commit.sha,
                by_email[commit.author.mapped.email.text],
                int(commit.author.when.timestamp()),
                int(commit.committer.when.timestamp()),
                merge,
                stored.visibility,
                changes,
                commit.changes_total,
                commit.changes_truncation is not None,
                commit.changes_unknown,
                commit.rename_detection,
            )
        )
    return sorted(found, key=lambda item: item.author_seconds)


def touches(*paths: str) -> Callable[[StoredCommit], bool]:
    def check(stored: StoredCommit) -> bool:
        return any(
            name is not None and name.text.startswith(paths)
            for change in stored.commit.changes
            for name in (change.old_path, change.new_path)
        )

    return check


def test_the_stream_matches_stored_commits(view: ReadView, history: History) -> None:
    every = Selection(visibility=EVERY, merges=True)
    assert list(view.commit_changes(every)) == expected(view, history, every)
    assert list(view.commit_changes()) == expected(view, history, Selection())
    shas = [item.commit for item in view.commit_changes()]
    assert history.merge not in shas
    assert history.lost not in shas
    assert len(shas) == len(history.commits) - 2


def test_the_stream_reads_in_batches(
    view: ReadView, history: History, monkeypatch: pytest.MonkeyPatch
) -> None:
    every = Selection(visibility=EVERY, merges=True)
    monkeypatch.setattr(aggregates, "BATCH", 1)
    assert list(view.commit_changes(every)) == expected(view, history, every)


def test_filters_and_left_out_paths(view: ReadView, history: History) -> None:
    lock = PathKey("uv.lock")
    selection = Selection(
        folders=frozenset({"lib/"}),
        leave_out_paths=frozenset({lock}),
        leave_out_commits=frozenset({history.picked}),
    )
    found = list(view.commit_changes(selection))
    assert found == expected(view, history, selection, touches("lib/"))
    assert all(lock not in (row.old_path, row.new_path) for item in found for row in item.changes)
    start = datetime.fromtimestamp(BASE_EPOCH + 300, UTC)
    end = datetime.fromtimestamp(BASE_EPOCH + 600, UTC)
    timed = Selection(since=start, until=end)
    assert list(view.commit_changes(timed)) == expected(
        view,
        history,
        timed,
        lambda stored: start <= stored.commit.author.when <= end,
    )
    second = {row for row, email in emails(view).items() if email == "Second@Example.com"}
    others = list(view.commit_changes(Selection(leave_out_authors=frozenset(second))))
    assert history.second_author not in [item.commit for item in others]
    assert len(others) == len(list(view.commit_changes())) - 1


def test_paths_are_keys_and_hidden_paths_carry_no_text(view: ReadView, history: History) -> None:
    keys = view.paths()
    assert all(item.text != MARKER for item in keys)
    [hidden] = [item for item in keys if item.hidden]
    assert hidden.fingerprint is not None
    assert all(history.hidden not in (item.text or "") for item in keys)
    found = list(view.commit_changes(Selection(paths=frozenset({hidden}))))
    assert [row.new_path for item in found for row in item.changes] == [hidden]
    assert list(view.commit_changes(Selection(paths=frozenset({PathKey("nothing")})))) == []


def sizes(view: ReadView, history: History, selection: Selection) -> list[CommitSize]:
    found = []
    for item in expected(view, history, selection):
        if not item.changes:
            continue
        counted = [row for row in item.changes if row.added_lines is not None]
        found.append(
            CommitSize(
                item.commit,
                item.author,
                item.author_seconds,
                len(item.changes),
                sum(row.added_lines or 0 for row in counted)
                + sum(row.deleted_lines or 0 for row in counted),
                len(item.changes) - len(counted),
                item.changes_cut,
            )
        )
    return found


def test_commit_sizes_match_the_stream(view: ReadView, history: History) -> None:
    assert list(view.commit_sizes()) == sizes(view, history, Selection())
    lock = Selection(leave_out_paths=frozenset({PathKey("uv.lock")}))
    assert list(view.commit_sizes(lock)) == sizes(view, history, lock)
    binary = [item for item in view.commit_sizes() if item.files_without_lines]
    assert [(item.files, item.files_without_lines) for item in binary] == [(2, 1)]


def test_area_commits_count_only_the_area(view: ReadView, history: History) -> None:
    found = view.area_commits(Selection(folders=frozenset({"lib"})))
    wanted = []
    for item in view.commit_changes(Selection(folders=frozenset({"lib"}))):
        inside = [
            row
            for row in item.changes
            if any(
                path is not None and (path.text or "").startswith("lib/")
                for path in (row.old_path, row.new_path)
            )
        ]
        wanted.append(
            AreaCommit(
                item.commit,
                item.author,
                item.author_seconds,
                len(inside),
                sum(row.added_lines or 0 for row in inside),
                sum(row.deleted_lines or 0 for row in inside),
                sum(row.added_lines is None for row in inside),
            )
        )
    assert list(found) == wanted
    assert history.second_author in [item.commit for item in found]
    assert sum(item.files for item in found) < sum(
        size.files for size in view.commit_sizes(Selection(folders=frozenset({"lib"})))
    )


def test_counted_gives_reasons(view: ReadView, history: History) -> None:
    whole = view.counted()
    assert whole.left_out[LeftOut.VISIBILITY] == 1
    assert whole.left_out[LeftOut.MERGE] == 1
    assert whole.commits == len(list(view.commit_sizes()))
    assert whole.changes_unknown == 0
    assert whole.line_counts_missing == 1
    second = {row for row, email in emails(view).items() if email == "Second@Example.com"}
    narrowed = view.counted(
        Selection(
            folders=frozenset({"lib"}),
            leave_out_commits=frozenset({history.picked}),
            leave_out_authors=frozenset(second),
            leave_out_paths=frozenset({PathKey("lib/z.py")}),
        )
    )
    assert narrowed.left_out[LeftOut.COMMIT] == 1
    assert narrowed.left_out[LeftOut.AUTHOR] == 1
    assert narrowed.left_out[LeftOut.MERGE] == 1
    assert narrowed.left_out[LeftOut.NO_CHANGES] == 1
    assert narrowed.left_out[LeftOut.VISIBILITY] == 0
    assert narrowed.commits == len(
        view.commit_sizes(
            Selection(
                folders=frozenset({"lib"}),
                leave_out_commits=frozenset({history.picked}),
                leave_out_authors=frozenset(second),
                leave_out_paths=frozenset({PathKey("lib/z.py")}),
            )
        )
    )


def test_lineage_follows_renames_deletes_and_additions(view: ReadView, history: History) -> None:
    rows = list(view.path_lineage([PathKey("lib/x.py"), PathKey("a.txt")]))
    assert [(row.kind, row.old_path, row.new_path) for row in rows] == [
        (ChangeKind.ADDED, None, PathKey("a.txt")),
        (ChangeKind.RENAMED, PathKey("src/x.py"), PathKey("lib/x.py")),
        (ChangeKind.DELETED, PathKey("a.txt"), None),
        (ChangeKind.ADDED, None, PathKey("a.txt")),
    ]
    assert all(row.rename_detection is RenameDetection.FULL for row in rows)
    assert [row.author_seconds for row in rows] == sorted(row.author_seconds for row in rows)
    assert list(view.path_lineage([PathKey("lost.txt")])) == []
    assert len(list(view.path_lineage([PathKey("lost.txt")], EVERY))) == 1


def test_references_link_to_their_targets(view: ReadView, history: History) -> None:
    found = {(item.commit, item.kind): item for item in view.references()}
    revert = found[(history.revert, CommitReferenceKind.REVERTS)]
    assert revert.target == history.reverted
    assert revert.target_visibility is Visibility.REACHABLE
    assert revert.target_author_seconds == int(
        history.commits[history.reverted].commit.author.when.timestamp()
    )
    picked = found[(history.picked, CommitReferenceKind.CHERRY_PICKED_FROM)]
    assert picked.target == history.source
    assert view.references(Selection(folders=frozenset({"nothing"}))) == ()


def test_tags_point_to_commits(view: ReadView, history: History) -> None:
    tags = {item.name: item for item in view.tags()}
    head = history.commits[history.picked]
    assert {"v1.0", "v1.1", "notes"} <= {(name or "").removeprefix("refs/tags/") for name in tags}
    for name, item in tags.items():
        short = (name or "").removeprefix("refs/tags/")
        wanted = history.merge if short == "v1.1" else history.picked
        assert item.commit == wanted
        assert item.visibility is Visibility.REACHABLE
        stored = history.commits[wanted].commit
        assert item.committer_seconds == int(stored.committer.when.timestamp())
    assert head.commit.sha == history.picked


def test_people_and_newest_time(view: ReadView, history: History) -> None:
    assert "Second@Example.com" in emails(view).values()
    newest = max(
        int(stored.commit.author.when.timestamp())
        for stored in history.commits.values()
        if stored.visibility is Visibility.REACHABLE
    )
    assert view.newest_author_seconds() == newest
    assert view.newest_author_seconds(EVERY) == int(
        history.commits[history.lost].commit.author.when.timestamp()
    )


def test_streams_stop_when_the_view_closes(store: Store, history: History) -> None:
    with store.open() as index:
        with index.read_view() as view:
            stream = view.commit_changes()
            next(stream)
            lineage = view.path_lineage([PathKey("a.txt")])
        with pytest.raises(ViewClosedError):
            next(stream)
        with pytest.raises(ViewClosedError):
            next(lineage)
        for call in (view.commit_sizes, view.counted, view.tags, view.paths, view.people):
            with pytest.raises(ViewClosedError):
                call()
        assert index.state().coverage.commits == len(history.commits)


@pytest.mark.parametrize(
    "selection",
    [
        Selection(since=datetime(2024, 1, 1)),
        Selection(folders=frozenset({"/"})),
        Selection(folders=frozenset({MARKER})),
        Selection(leave_out_commits=frozenset({"abc"})),
        Selection(paths=frozenset({"a.txt"})),  # type: ignore[arg-type]
    ],
)
def test_bad_selections_are_refused(view: ReadView, selection: Selection) -> None:
    with pytest.raises(SearchRequestError):
        view.commit_sizes(selection)
