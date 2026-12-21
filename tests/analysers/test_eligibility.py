from __future__ import annotations

from dataclasses import dataclass, replace

import pytest

from git_repository_historian.analysers.eligibility import eligibility
from git_repository_historian.analysers.models import Analyser, Exclusion
from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.models import Selection
from tests.conftest import TestRepo
from tests.store.conftest import Store


@dataclass
class Built:
    first: str
    bulk: str
    ignored: str
    lock: str
    bot: str
    side: str
    merge: str
    last: str
    lost: str


@pytest.fixture
def built(repo: TestRepo, store: Store) -> Built:
    first = repo.commit_file("a.txt", "a\n")
    for number in range(51):
        repo.write(f"many/f{number}.txt", f"{number}\n")
    bulk = repo.commit("bulk")
    ignored = repo.commit_file("b.txt", "b\n")
    lock = repo.commit_file("uv.lock", "lock\n")
    saved = dict(repo.env)
    repo.env |= {"GIT_AUTHOR_NAME": "dependabot[bot]", "GIT_AUTHOR_EMAIL": "bot@example.com"}
    bot = repo.commit_file("c.txt", "c\n")
    repo.env = saved
    repo.git("checkout", "-q", "-b", "side")
    side = repo.commit_file("d.txt", "d\n")
    repo.git("checkout", "-q", "main")
    merge = repo.merge("side")
    last = repo.commit_file("e.txt", "e\n")
    repo.git("checkout", "-q", "-b", "temporary")
    lost = repo.commit_file("lost.txt", "lost\n")
    repo.git("checkout", "-q", "main")
    store.update()
    repo.git("branch", "-q", "-D", "temporary")
    return Built(first, bulk, ignored, lock, bot, side, merge, last, lost)


def changed(view: ReadView, selection: Selection) -> set[str]:
    return {item.commit for item in view.commit_changes(selection) if item.changes}


def expected(**counts: int) -> dict[Exclusion, int]:
    return {item: counts.get(item.value, 0) for item in Exclusion}


def test_ownership_leaves_out_each_kind(store: Store, built: Built) -> None:
    settings = AnalyserSettings(ignored_commits=frozenset({built.ignored}))
    with store.open() as index, index.read_view() as view:
        found = eligibility(view, Analyser.OWNERSHIP, settings)
        assert dict(found.left_out) == expected(
            visibility=1, merge=1, ignored=1, bulk=1, noise_author=1, no_changes=1
        )
        assert found.eligible == found.counted.commits == 3
        assert found.noise_paths == 1
        assert found.noise_people == 1
        assert found.selection.leave_out_commits == frozenset({built.ignored, built.bulk})
        assert changed(view, found.selection) == {built.first, built.side, built.last}


def test_dependency_change_keeps_noise(store: Store, built: Built) -> None:
    settings = AnalyserSettings(ignored_commits=frozenset({built.ignored}))
    with store.open() as index, index.read_view() as view:
        found = eligibility(view, Analyser.DEPENDENCY_CHANGE, settings)
        assert dict(found.left_out) == expected(visibility=1, merge=1, ignored=1, bulk=1)
        assert found.eligible == 5
        assert (found.noise_paths, found.noise_people) == (0, 0)
        assert changed(view, found.selection) == {
            built.first,
            built.lock,
            built.bot,
            built.side,
            built.last,
        }


def test_large_change_keeps_bulk(store: Store, built: Built) -> None:
    settings = AnalyserSettings(ignored_commits=frozenset({built.ignored}))
    with store.open() as index, index.read_view() as view:
        found = eligibility(view, Analyser.LARGE_CHANGE, settings)
        assert found.left_out[Exclusion.BULK] == 0
        assert built.bulk not in found.selection.leave_out_commits
        assert built.bulk in changed(view, found.selection)


def test_bulk_setting_and_base_selection(store: Store, built: Built) -> None:
    settings = AnalyserSettings(bulk_files=51)
    base = Selection(leave_out_commits=frozenset({built.last}))
    with store.open() as index, index.read_view() as view:
        found = eligibility(view, Analyser.OWNERSHIP, settings, base)
        assert dict(found.left_out) == expected(
            visibility=1, merge=1, ignored=1, noise_author=1, no_changes=1
        )
        assert found.eligible == 4
        assert changed(view, found.selection) == {
            built.first,
            built.bulk,
            built.ignored,
            built.side,
        }
        wider = eligibility(view, Analyser.OWNERSHIP, settings, replace(base, merges=True))
        assert wider.left_out[Exclusion.MERGE] == 0
        assert wider.eligible == 5


def test_noise_files_count_toward_bulk(repo: TestRepo, store: Store) -> None:
    first = repo.commit_file("a.txt", "a\n")
    for number in range(45):
        repo.write(f"src/f{number}.txt", f"{number}\n")
    for number in range(10):
        repo.write(f"vendor/v{number}.txt", f"{number}\n")
    bulk = repo.commit("mixed")
    store.update()
    with store.open() as index, index.read_view() as view:
        found = eligibility(view, Analyser.OWNERSHIP, AnalyserSettings())
        assert found.selection.leave_out_commits == frozenset({bulk})
        assert dict(found.left_out) == expected(bulk=1)
        assert changed(view, found.selection) == {first}
