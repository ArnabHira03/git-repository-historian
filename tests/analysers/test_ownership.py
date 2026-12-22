from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

from git_repository_historian.analysers.models import (
    EvidenceLevel,
    Exclusion,
    NoteKind,
    Ownership,
    OwnershipBasis,
)
from git_repository_historian.analysers.ownership import ownership
from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.analysers.weighting import DAY_SECONDS
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.models import PathKey, Visibility
from tests.conftest import BASE_EPOCH, TestRepo
from tests.store.conftest import Store

YEAR = 365 * DAY_SECONDS


def author(repo: TestRepo, name: str, email: str) -> None:
    repo.env |= {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email}


@dataclass
class Built:
    alice: list[str]
    bob: list[str]
    bot: str
    lock: str
    merge: str
    side: str
    lost: str
    start_seconds: int


@pytest.fixture
def built(repo: TestRepo, store: Store) -> Built:
    author(repo, "Alice", "alice@example.com")
    repo.write("src/old.py", "a\nb\nc\n")
    repo.write("src/two.py", "1\n2\n")
    first = repo.commit("start")
    start_seconds = BASE_EPOCH + repo.clock
    repo.clock += YEAR
    author(repo, "Bob", "Bob@Example.com")
    bob_first = repo.commit_file("src/two.py", "1\n2\n3\n")
    repo.clock += YEAR
    author(repo, "Alice", "alice@example.com")
    repo.git("mv", "src/old.py", "src/new.py")
    moved = repo.commit("move old")
    repo.write("src/new.py", "a\nb\nc\nd\n")
    repo.write("src/two.py", "1\n2\n3\n4\n")
    both = repo.commit("both files")
    author(repo, "Robert", "bob@EXAMPLE.com")
    image = repo.commit_file("src/image.bin", b"\0\1\2" * 9)
    edited = repo.commit_file("src/new.py", "a\nb\nc\nd\ne\n")
    author(repo, "dependabot[bot]", "bot@example.com")
    bot = repo.commit_file("src/new.py", "a\nb\nc\nd\ne\nf\n")
    author(repo, "Alice", "alice@example.com")
    lock = repo.commit_file("src/uv.lock", "lock\n")
    repo.git("checkout", "-q", "-b", "side")
    side = repo.commit_file("src/side.py", "s\n")
    repo.git("checkout", "-q", "main")
    merge = repo.merge("side")
    repo.commit_file("docs/readme.md", "docs\n")
    repo.git("checkout", "-q", "-b", "temporary")
    lost = repo.commit_file("src/new.py", "lost\n")
    repo.git("checkout", "-q", "main")
    store.update()
    repo.git("branch", "-q", "-D", "temporary")
    return Built(
        [first, moved, both, side],
        [bob_first, image, edited],
        bot,
        lock,
        merge,
        side,
        lost,
        start_seconds,
    )


@pytest.fixture
def view(store: Store, built: Built) -> Iterator[ReadView]:
    with store.open() as index, index.read_view() as opened:
        yield opened


SETTINGS = AnalyserSettings()


def emails(result: Ownership) -> list[str | None]:
    return [owner.person.email for owner in result.owners]


def test_folder_ownership(view: ReadView, built: Built) -> None:
    result = ownership(view, SETTINGS, folder="src")
    assert emails(result) == ["alice@example.com", "bob@EXAMPLE.com"]
    alice, bob = result.owners
    assert bob.person.name == "Robert"
    assert bob.person.key == "bob@example.com"
    assert len(bob.person.identities) == 2
    assert (bob.commits.unweighted, alice.commits.unweighted) == (3, 4)
    assert result.commits.unweighted == 7
    assert set(result.evidence.commits) == {*built.alice, *built.bob}
    assert result.evidence.level is EvidenceLevel.FAIR
    assert alice.added_lines.unweighted == 3 + 2 + 1 + 1 + 1
    assert alice.deleted_lines.unweighted == 0
    assert bob.added_lines.unweighted == 1 + 1
    assert result.files_without_lines == 1
    assert result.lines.unweighted == 10
    assert result.people == 2
    assert not result.leads
    assert result.lineage is None


def test_shares_add_up_and_are_not_blended(view: ReadView) -> None:
    result = ownership(view, SETTINGS, folder="src")
    assert sum(owner.commit_share.unweighted for owner in result.owners) == pytest.approx(1)
    assert sum(owner.commit_share.weighted for owner in result.owners) == pytest.approx(1)
    assert sum(owner.line_share.unweighted for owner in result.owners) == pytest.approx(1)
    assert sum(owner.line_share.weighted for owner in result.owners) == pytest.approx(1)
    alice, bob = result.owners
    assert alice.commit_share.unweighted == pytest.approx(4 / 7)
    assert bob.commit_share.unweighted == pytest.approx(3 / 7)
    assert alice.line_share.unweighted == pytest.approx(8 / 10)
    assert alice.commits.weighted == pytest.approx(3.25, rel=0.01)
    assert bob.commits.weighted == pytest.approx(2.5, rel=0.01)
    assert alice.commit_share.weighted == pytest.approx(3.25 / 5.75, rel=0.01)
    assert result.concentration is not None
    assert result.concentration.top == alice.commit_share
    assert result.concentration.majority_weighted == 1
    assert result.concentration.majority_unweighted == 1


def test_weighting_from_the_newest_commit(view: ReadView, built: Built) -> None:
    result = ownership(view, SETTINGS, folder="src")
    alice = result.owners[0]
    newest = view.newest_author_seconds()
    assert newest is not None
    age = (newest - built.start_seconds) / DAY_SECONDS
    oldest = 0.5 ** (age / 365)
    assert oldest == pytest.approx(0.25, rel=0.01)
    assert alice.commits.weighted == pytest.approx(oldest + 3, rel=0.01)
    assert alice.last_author_seconds > built.start_seconds


def test_left_out_and_notes(view: ReadView) -> None:
    result = ownership(view, SETTINGS, folder="src")
    left_out = result.evidence.left_out
    assert left_out[Exclusion.NOISE_AUTHOR] == 1
    assert left_out[Exclusion.NO_CHANGES] == 1
    assert left_out[Exclusion.MERGE] == 1
    assert left_out[Exclusion.VISIBILITY] == 1
    assert result.evidence.stamp.revision > 0
    assert NoteKind.LINE_COUNTS_MISSING in {note.kind for note in result.evidence.notes}


def test_file_follows_renames(view: ReadView, built: Built) -> None:
    result = ownership(view, SETTINGS, path=PathKey("src/new.py"))
    assert result.lineage is not None
    assert [segment.path.text for segment in result.lineage.segments] == [
        "src/new.py",
        "src/old.py",
    ]
    assert set(result.evidence.commits) == {
        built.alice[0],
        built.alice[1],
        built.alice[2],
        built.bob[2],
    }
    assert emails(result) == ["alice@example.com", "bob@EXAMPLE.com"]
    alice, bob = result.owners
    assert alice.added_lines.unweighted == 3 + 1
    assert bob.added_lines.unweighted == 1
    assert result.files_without_lines == 0
    assert result.evidence.level is EvidenceLevel.THIN


def test_leads_include_unreachable_commits(view: ReadView, built: Built) -> None:
    result = ownership(view, SETTINGS, path=PathKey("src/new.py"), visibility=frozenset(Visibility))
    assert built.lost in result.evidence.commits
    assert result.leads


def test_time_range_and_limit(view: ReadView, built: Built) -> None:
    since = datetime.fromtimestamp(built.start_seconds + 1, UTC)
    result = ownership(view, SETTINGS, folder="src", since=since, limit=1)
    assert len(result.owners) == 1
    assert result.people == 2
    assert built.alice[0] not in result.evidence.commits
    assert result.commits.unweighted == 6


def test_settings_change_what_is_left_out(view: ReadView, built: Built) -> None:
    settings = AnalyserSettings(ignored_commits=frozenset({built.bob[0]}))
    result = ownership(view, settings, folder="src")
    assert built.bob[0] not in result.evidence.commits
    assert result.evidence.left_out[Exclusion.IGNORED] == 1


def test_nothing_in_the_area(view: ReadView) -> None:
    result = ownership(view, SETTINGS, folder="nowhere")
    assert result.owners == ()
    assert result.concentration is None
    assert result.commits.unweighted == 0
    assert result.evidence.level is EvidenceLevel.THIN


def test_a_target_is_required(view: ReadView) -> None:
    with pytest.raises(ValueError, match="a path, a folder or the whole"):
        ownership(view, SETTINGS)
    with pytest.raises(ValueError, match="a path, a folder or the whole"):
        ownership(view, SETTINGS, path=PathKey("a"), folder="b")
    with pytest.raises(ValueError, match="a path, a folder or the whole"):
        ownership(view, SETTINGS, folder="b", whole=True)


def test_each_basis_ranks_its_own_way(repo: TestRepo, store: Store) -> None:
    author(repo, "Alice", "alice@example.com")
    for number in range(4):
        repo.commit_file("a.py", f"{number}\n", "Old work")
    repo.clock += 2 * YEAR
    author(repo, "Bob", "bob@example.com")
    for number in range(4, 7):
        repo.commit_file("a.py", f"{number}\n", "New work")

    def ranked(view: ReadView, basis: OwnershipBasis) -> list[tuple[str, int]]:
        result = ownership(view, SETTINGS, whole=True, basis=basis)
        assert result.basis is basis
        return [(owner.person.name, owner.commits.unweighted) for owner in result.owners]

    with store.open() as index, index.read_view() as view:
        assert ranked(view, OwnershipBasis.ALL_TIME) == [("Alice", 4), ("Bob", 3)]
        assert ranked(view, OwnershipBasis.WEIGHTED) == [("Bob", 3), ("Alice", 4)]
        assert ranked(view, OwnershipBasis.RECENT) == [("Bob", 3)]
