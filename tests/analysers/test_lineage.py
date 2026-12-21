from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

import pytest

from git_repository_historian.analysers.lineage import follow
from git_repository_historian.analysers.models import FileLineage, Note, NoteKind
from git_repository_historian.models import ChangeKind, RenameDetection
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.models import LineageRow, PathKey, Selection, Visibility
from tests.conftest import TestRepo
from tests.redaction.test_wrapper import token
from tests.store.conftest import Store


def key(text: str) -> PathKey:
    return PathKey(text)


@dataclass
class Built:
    started: str
    to_b: str
    to_c: str
    edited: str
    copied: str
    first_x: str
    dropped_x: str
    second_x: str
    first_p: str
    p_to_q: str
    second_p: str
    m_to_n: str
    n_to_m: str
    hidden_start: str
    hidden_move: str
    lost_move: str
    hidden: tuple[str, str]


def moved(repo: TestRepo, old: str, new: str) -> str:
    repo.git("mv", old, new)
    return repo.commit(f"move {old}")


@pytest.fixture
def built(repo: TestRepo, store: Store) -> Built:
    started = repo.commit_file("a.txt", "one\ntwo\nthree\n")
    to_b = moved(repo, "a.txt", "b.txt")
    repo.commit_file("b.txt", "one\ntwo\nthree\nfour\n")
    to_c = moved(repo, "b.txt", "c.txt")
    edited = repo.commit_file("c.txt", "one\ntwo\nthree\nfour\nfive\n")
    copied = repo.commit_file("copy.txt", "one\ntwo\nthree\nfour\nfive\n")
    first_x = repo.commit_file("x.txt", "x\n")
    repo.git("rm", "-q", "x.txt")
    dropped_x = repo.commit("drop x")
    second_x = repo.commit_file("x.txt", "x again\n")
    first_p = repo.commit_file("p.txt", "p\np\np\n")
    p_to_q = moved(repo, "p.txt", "q.txt")
    second_p = repo.commit_file("p.txt", "new p\n")
    repo.commit_file("m.txt", "m\nm\nm\n")
    m_to_n = moved(repo, "m.txt", "n.txt")
    n_to_m = moved(repo, "n.txt", "m.txt")
    names = (f"{token('P')}.txt", f"{token('Q')}.txt")
    hidden_start = repo.commit_file(names[0], "hidden\nhidden\n")
    hidden_move = moved(repo, names[0], names[1])
    repo.git("checkout", "-q", "-b", "temporary")
    lost_move = moved(repo, "c.txt", "lost.txt")
    repo.git("checkout", "-q", "main")
    store.update()
    repo.git("branch", "-q", "-D", "temporary")
    return Built(
        started,
        to_b,
        to_c,
        edited,
        copied,
        first_x,
        dropped_x,
        second_x,
        first_p,
        p_to_q,
        second_p,
        m_to_n,
        n_to_m,
        hidden_start,
        hidden_move,
        lost_move,
        names,
    )


@pytest.fixture
def view(store: Store, built: Built) -> Iterator[ReadView]:
    with store.open() as index, index.read_view() as opened:
        yield opened


def only(view: ReadView, path: PathKey) -> FileLineage:
    (found,) = follow(view, [path])
    return found


def spans(found: FileLineage) -> list[tuple[str | None, str | None, str | None]]:
    return [
        (segment.path.text, segment.since_commit, segment.until_commit)
        for segment in found.segments
    ]


def test_renames_are_followed_newest_first(view: ReadView, built: Built) -> None:
    found = only(view, key("c.txt"))
    assert spans(found) == [
        ("c.txt", built.to_c, None),
        ("b.txt", built.to_b, built.to_c),
        ("a.txt", built.started, built.to_b),
    ]
    assert found.known
    assert not found.gone
    assert found.limited_at is None
    assert found.notes() == ()
    assert found.names == {key("a.txt"), key("b.txt"), key("c.txt")}


def test_lineage_selects_the_commits_of_the_file(view: ReadView, built: Built) -> None:
    found = only(view, key("c.txt"))
    touched = set()
    for item in view.commit_changes(Selection(paths=found.names)):
        for change in item.changes:
            if any(
                path is not None and found.holds(path, item.author_seconds)
                for path in (change.old_path, change.new_path)
            ):
                touched.add(item.commit)
    assert built.started in touched
    assert built.edited in touched
    assert built.copied not in touched
    assert built.lost_move not in touched
    assert len(touched) == 5


def test_copies_are_not_followed(view: ReadView, built: Built) -> None:
    assert spans(only(view, key("copy.txt"))) == [("copy.txt", built.copied, None)]


def test_recreated_file_is_one_file_with_a_gap(view: ReadView, built: Built) -> None:
    found = only(view, key("x.txt"))
    assert spans(found) == [("x.txt", built.first_x, None)]
    assert [(gap.deleted_commit, gap.created_commit) for gap in found.recreated] == [
        (built.dropped_x, built.second_x)
    ]
    assert found.notes() == (Note(NoteKind.RECREATED, 1, key("x.txt")),)
    assert not found.gone


def test_renamed_away_path_is_gone(view: ReadView, built: Built) -> None:
    found = only(view, key("a.txt"))
    assert spans(found) == [("a.txt", built.started, None)]
    assert found.gone
    assert found.notes() == (Note(NoteKind.PATH_GONE, 0, key("a.txt")),)


def test_new_file_at_a_renamed_path_is_a_new_file(view: ReadView, built: Built) -> None:
    assert spans(only(view, key("p.txt"))) == [("p.txt", built.second_p, None)]
    assert spans(only(view, key("q.txt"))) == [
        ("q.txt", built.p_to_q, None),
        ("p.txt", built.first_p, built.p_to_q),
    ]


def test_rename_and_back(view: ReadView, built: Built) -> None:
    found = only(view, key("m.txt"))
    assert [segment.path.text for segment in found.segments] == ["m.txt", "n.txt", "m.txt"]
    assert found.segments[0].since_commit == built.n_to_m
    assert found.segments[1].since_commit == built.m_to_n


def test_hidden_paths_are_followed_by_fingerprint(view: ReadView, built: Built) -> None:
    hidden = [path for path in view.paths() if path.hidden]
    assert len(hidden) == 2
    results = follow(view, hidden)
    longest = max(results, key=lambda found: len(found.segments))
    assert len(longest.segments) == 2
    assert all(segment.path.text is None for segment in longest.segments)
    assert longest.segments[0].since_commit == built.hidden_move
    assert longest.segments[1].since_commit == built.hidden_start


def test_leads_follow_unreachable_renames(view: ReadView, built: Built) -> None:
    assert spans(only(view, key("lost.txt"))) == [("lost.txt", None, None)]
    every = frozenset(Visibility)
    (found,) = follow(view, [key("lost.txt")], every)
    assert spans(found)[0] == ("lost.txt", built.lost_move, None)
    assert [segment.path.text for segment in found.segments][:2] == ["lost.txt", "c.txt"]


def test_unknown_path(view: ReadView) -> None:
    found = only(view, key("never.txt"))
    assert not found.known
    assert spans(found) == [("never.txt", None, None)]


@dataclass
class Rows:
    rows: list[LineageRow]
    asked: list[list[PathKey]]

    def paths(self) -> tuple[PathKey, ...]:
        return tuple({path for row in self.rows for path in (row.old_path, row.new_path) if path})

    def path_lineage(
        self, paths: Iterable[PathKey], visibility: frozenset[Visibility] = frozenset()
    ) -> Iterator[LineageRow]:
        wanted = list(paths)
        self.asked.append(wanted)
        return iter([row for row in self.rows if row.old_path in wanted or row.new_path in wanted])


def row(
    commit: str,
    seconds: int,
    kind: ChangeKind,
    old: str | None,
    new: str | None,
    detection: RenameDetection = RenameDetection.FULL,
) -> LineageRow:
    return LineageRow(
        commit,
        seconds,
        Visibility.REACHABLE,
        kind,
        None if old is None else key(old),
        None if new is None else key(new),
        detection,
    )


def test_following_stops_where_detection_was_limited() -> None:
    source = Rows(
        [
            row("c1", 10, ChangeKind.ADDED, None, "old.txt"),
            row("c2", 20, ChangeKind.DELETED, "old.txt", None, RenameDetection.EXACT_ONLY),
            row("c2", 20, ChangeKind.ADDED, None, "mid.txt", RenameDetection.EXACT_ONLY),
            row("c3", 30, ChangeKind.RENAMED, "mid.txt", "new.txt"),
        ],
        [],
    )
    (found,) = follow(source, [key("new.txt")])
    assert spans(found) == [("new.txt", "c3", None), ("mid.txt", "c2", "c3")]
    assert found.limited_at == "c2"
    assert found.notes() == (Note(NoteKind.RENAMES_LIMITED, 0, key("new.txt")),)


def test_each_name_is_read_once() -> None:
    source = Rows(
        [
            row("c1", 10, ChangeKind.ADDED, None, "a"),
            row("c2", 20, ChangeKind.RENAMED, "a", "b"),
            row("c3", 30, ChangeKind.RENAMED, "b", "c"),
        ],
        [],
    )
    first, second = follow(source, [key("c"), key("b")])
    assert [segment.path.text for segment in first.segments] == ["c", "b", "a"]
    assert second.gone
    assert source.asked == [[key("c"), key("b")], [key("a")]]
