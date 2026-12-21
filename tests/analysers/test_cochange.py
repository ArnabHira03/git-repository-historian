from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import pytest

from git_repository_historian.analysers.cochange import _Renames, pairs, partners
from git_repository_historian.analysers.models import Analyser, EvidenceLevel, Exclusion, Share
from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.models import PathKey
from tests.conftest import TestRepo
from tests.store.conftest import Store

SETTINGS = AnalyserSettings()
A = PathKey("src/a.py")
B = PathKey("src/lib/b2.py")
X = PathKey("docs/x.md")


@dataclass
class Built:
    commits: dict[str, str]


def change(repo: TestRepo, name: str, *paths: str) -> str:
    for path in paths:
        repo.write(path, f"{name} {path}\n" * 3)
    return repo.commit(name)


@pytest.fixture
def built(repo: TestRepo, store: Store) -> Built:
    made = {
        "c1": change(repo, "c1", "src/a.py", "src/b.py", "docs/x.md", "src/uv.lock"),
        "c2": change(repo, "c2", "src/a.py", "src/b.py", "docs/x.md", "src/uv.lock"),
        "c3": change(repo, "c3", "src/a.py", "src/b.py", "src/c.py", "src/uv.lock"),
        "c4": change(repo, "c4", "src/a.py", "src/c.py", "docs/x.md"),
        "c5": change(repo, "c5", "src/a.py"),
        "c6": change(repo, "c6", "src/b.py"),
        "c6b": change(repo, "c6b", "src/b.py"),
        "c7": change(repo, "c7", "src/a.py", "src/b.py"),
        "bulk": change(
            repo, "bulk", "src/a.py", "src/b.py", *(f"many/f{n}.txt" for n in range(49))
        ),
    }
    (repo.path / "src" / "lib").mkdir()
    repo.git("mv", "src/b.py", "src/lib/b2.py")
    made["c8"] = repo.commit("move b")
    made["c9"] = change(repo, "c9", "src/a.py", "src/lib/b2.py")
    store.update()
    return Built(made)


@pytest.fixture
def view(store: Store, built: Built) -> Iterator[ReadView]:
    with store.open() as index, index.read_view() as opened:
        yield opened


def ids(built: Built, *names: str) -> set[str]:
    return {built.commits[name] for name in names}


def close(share: Share, expected: float) -> bool:
    return share.unweighted == pytest.approx(expected) and share.weighted == pytest.approx(
        expected, rel=0.01
    )


def test_partners_of_a_file(view: ReadView, built: Built) -> None:
    result = partners(view, SETTINGS, path=A)
    assert [partner.path for partner in result.partners] == [B, X]
    b, x = result.partners
    assert (b.shared.unweighted, b.commits.unweighted) == (5, 8)
    assert set(b.shared_commits) == ids(built, "c1", "c2", "c3", "c7", "c9")
    assert close(b.partner_given_target, 5 / 7)
    assert close(b.target_given_partner, 5 / 8)
    assert (x.shared.unweighted, x.commits.unweighted) == (3, 3)
    assert close(x.partner_given_target, 3 / 7)
    assert close(x.target_given_partner, 1.0)
    assert result.target_commits.unweighted == 7
    assert result.found == 2
    assert set(result.evidence.commits) == ids(built, "c1", "c2", "c3", "c4", "c7", "c9")
    assert result.evidence.level is EvidenceLevel.FAIR
    assert result.evidence.left_out[Exclusion.BULK] == 1


def test_pairs_below_three_shared_commits_are_absent(view: ReadView) -> None:
    names = {partner.path.text for partner in partners(view, SETTINGS, path=A).partners}
    assert "src/c.py" not in names
    assert "src/uv.lock" not in names
    wider = partners(view, SETTINGS, path=A, minimum_shared=2)
    assert {partner.path.text for partner in wider.partners} == {
        "src/lib/b2.py",
        "docs/x.md",
        "src/c.py",
    }


def test_renamed_target_keeps_its_history(view: ReadView, built: Built) -> None:
    result = partners(view, SETTINGS, path=B)
    assert result.lineage is not None
    assert [segment.path.text for segment in result.lineage.segments] == [
        "src/lib/b2.py",
        "src/b.py",
    ]
    assert result.target_commits.unweighted == 8
    (a,) = result.partners
    assert a.path == A
    assert close(a.partner_given_target, 5 / 8)
    assert close(a.target_given_partner, 5 / 7)


def test_partners_of_a_folder(view: ReadView, built: Built) -> None:
    result = partners(view, SETTINGS, folder="src")
    (x,) = result.partners
    assert x.path == X
    assert result.target_commits.unweighted == 10
    assert close(x.partner_given_target, 3 / 10)
    assert close(x.target_given_partner, 1.0)
    assert set(x.shared_commits) == ids(built, "c1", "c2", "c4")


def test_pairs_within_a_folder(view: ReadView, built: Built) -> None:
    result = pairs(view, SETTINGS, "src")
    (pair,) = result.pairs
    assert (pair.first, pair.second) == (A, B)
    assert (pair.first_commits.unweighted, pair.second_commits.unweighted) == (7, 8)
    assert pair.shared.unweighted == 5
    assert close(pair.second_given_first, 5 / 7)
    assert close(pair.first_given_second, 5 / 8)
    assert set(result.evidence.commits) == ids(built, "c1", "c2", "c3", "c7", "c9")
    wider = pairs(view, SETTINGS, "src", minimum_shared=2)
    assert {(pair.first.text, pair.second.text) for pair in wider.pairs} == {
        ("src/a.py", "src/lib/b2.py"),
        ("src/a.py", "src/c.py"),
    }
    assert wider.found == 2
    assert len(pairs(view, SETTINGS, "src", minimum_shared=2, limit=1).pairs) == 1


def test_noise_kept_when_settings_ask(view: ReadView) -> None:
    settings = AnalyserSettings(leave_out={Analyser.COCHANGE: frozenset()})
    names = {partner.path.text for partner in partners(view, settings, path=A).partners}
    assert "src/uv.lock" in names


def test_bad_requests(view: ReadView) -> None:
    with pytest.raises(ValueError, match="path or a folder"):
        partners(view, SETTINGS)
    with pytest.raises(ValueError, match="at least 1"):
        pairs(view, SETTINGS, "src", minimum_shared=0)
    with pytest.raises(ValueError, match="negative"):
        pairs(view, SETTINGS, "src", limit=-1)


def test_renames_resolve_by_time() -> None:
    renames = _Renames()
    renames.add(20, PathKey("p"), PathKey("q"))
    renames.add(30, PathKey("q"), PathKey("r"))
    renames.settle()
    assert renames.resolve(PathKey("p"), 10) == PathKey("r")
    assert renames.resolve(PathKey("q"), 20) == PathKey("r")
    assert renames.resolve(PathKey("p"), 25) == PathKey("p")
    assert renames.resolve(PathKey("r"), 5) == PathKey("r")
