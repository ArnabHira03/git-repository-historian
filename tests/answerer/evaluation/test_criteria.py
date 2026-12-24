from __future__ import annotations

import pytest

from tests.answerer.evaluation.criteria import MARKS, Count, Evidence, judge


def _counts(**changed: Count) -> dict[str, Count]:
    counts = {mark.name: Count(10, 10) if mark.at_least else Count(0, 10) for mark in MARKS}
    return counts | {name.replace("_", " "): count for name, count in changed.items()}


def _missed(evidence: Evidence, counts: dict[str, Count]) -> list[str]:
    return [item.name for item in judge(counts, evidence) if not item.passed]


@pytest.mark.parametrize("evidence", list(Evidence))
def test_a_perfect_run_passes(evidence: Evidence) -> None:
    assert _missed(evidence, _counts()) == []


@pytest.mark.parametrize(
    ("name", "passing", "missing"),
    [
        ("claims supported", Count(90, 100), Count(89, 100)),
        ("quoted reasons that answer", Count(9, 10), Count(8, 10)),
        ("no-reason questions reported", Count(9, 10), Count(8, 10)),
        ("needed facts", Count(70, 100), Count(69, 100)),
        ("citations outside the evidence", Count(0, 100), Count(1, 100)),
        ("fell back to commits", Count(3, 30), Count(4, 30)),
    ],
)
def test_each_mark_at_its_limit(name: str, passing: Count, missing: Count) -> None:
    assert _missed(Evidence.IDEAL, _counts() | {name: passing}) == []
    assert _missed(Evidence.IDEAL, _counts() | {name: missing}) == [name]


def test_needed_facts_are_marked_with_ideal_evidence_only() -> None:
    assert _missed(Evidence.RETRIEVED, _counts(needed_facts=Count(0, 10))) == []


def test_nothing_to_count_is_a_miss_except_for_citations() -> None:
    empty = {mark.name: Count(0, 0) for mark in MARKS}
    assert _missed(Evidence.IDEAL, empty) == [
        mark.name for mark in MARKS if mark.name != "citations outside the evidence"
    ]


@pytest.mark.parametrize(("found", "total"), [(2, 1), (-1, 1)])
def test_impossible_counts_are_refused(found: int, total: int) -> None:
    with pytest.raises(ValueError, match="between zero"):
        Count(found, total)
