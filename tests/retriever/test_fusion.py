from __future__ import annotations

from dataclasses import replace
from itertools import permutations

import pytest

from git_repository_historian.retriever.fusion import best_positions, first_ranking, fused_score
from git_repository_historian.retriever.models import EvidenceItem, Family
from git_repository_historian.retriever.requirements import reasons_in
from git_repository_historian.retriever.settings import DEFAULT_REASON_WORDS
from tests.conftest import TestRepo
from tests.store.conftest import Store


def test_a_commit_keeps_its_best_position_across_rankings() -> None:
    assert best_positions([("a", "b", "c"), ("c", "a", "d")]) == {"a": 1, "b": 2, "c": 1, "d": 3}
    assert best_positions([("a", "a", "b")]) == {"a": 1, "b": 2}
    assert best_positions([]) == {}


def test_scores_counted_by_hand() -> None:
    assert fused_score({}, 60) == 0
    assert fused_score({Family.MESSAGE: 1}, 60) == pytest.approx(1 / 61)
    assert fused_score({Family.MESSAGE: 1, Family.CONTENT: 3}, 60) == pytest.approx(1 / 61 + 1 / 63)
    both = fused_score({Family.MESSAGE: 10, Family.CONTENT: 10}, 60)
    assert both > fused_score({Family.MESSAGE: 1}, 60)


def test_required_then_score_then_body_then_newer_then_id(repo: TestRepo, store: Store) -> None:
    names = ["plain", "bodied", "newer"]
    commits = [
        repo.commit_file("a.py", "1\n", "Plain"),
        repo.commit_file("a.py", "2\n", "Bodied\n\nWith a body"),
        repo.commit_file("a.py", "3\n", "Newer"),
    ]
    with store.open() as index, index.read_view() as view:
        stored = dict(zip(names, view.load_commits(commits), strict=True))
    base = {name: EvidenceItem(item, (), {}, 0.1, False) for name, item in stored.items()}
    items = [
        base["plain"],
        base["bodied"],
        base["newer"],
        replace(base["plain"], score=0.2),
        replace(base["plain"], score=0.0, required=True),
    ]
    expected = (items[4], items[3], items[1], items[2], items[0])
    for order in permutations(items):
        assert first_ranking(order) == expected


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("Drop it because it broke", ("because",)),
        ("This is done IN  ORDER\nTO win, so that it works", ("in order to", "so that")),
        ("Fixes #12, fixes #13", ("fixes",)),
        ("prefixes and becauses", ()),
        ("A very long message " * 200, ()),
    ],
)
def test_reason_wording(text: str, found: tuple[str, ...]) -> None:
    assert reasons_in(text, DEFAULT_REASON_WORDS) == found
