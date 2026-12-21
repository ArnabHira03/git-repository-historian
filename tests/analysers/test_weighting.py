from __future__ import annotations

import pytest

from git_repository_historian.analysers.models import Weighted
from git_repository_historian.analysers.weighting import DAY_SECONDS, Tally, Weigher, weight

NEWEST = 2_000_000_000


def test_weight_halves_each_half_life() -> None:
    assert weight(NEWEST, NEWEST, 10) == 1.0
    assert weight(NEWEST - 10 * DAY_SECONDS, NEWEST, 10) == pytest.approx(0.5)
    assert weight(NEWEST - 20 * DAY_SECONDS, NEWEST, 10) == pytest.approx(0.25)


def test_future_commits_clamp_to_one() -> None:
    assert weight(NEWEST + DAY_SECONDS, NEWEST, 10) == 1.0


def test_weigher_without_newest_is_flat() -> None:
    assert Weigher(None).of(0) == 1.0
    assert Weigher(NEWEST, 1.0).of(NEWEST - DAY_SECONDS) == pytest.approx(0.5)


@pytest.mark.parametrize("half_life", [0.0, -1.0])
def test_bad_half_life_raises(half_life: float) -> None:
    with pytest.raises(ValueError):
        weight(0, 0, half_life)
    with pytest.raises(ValueError):
        Weigher(NEWEST, half_life)


def test_tally_sums() -> None:
    tally = Tally(Weigher(NEWEST, 1.0))
    assert tally.value == Weighted(0.0, 0)
    tally.add(NEWEST)
    tally.add(NEWEST - DAY_SECONDS, 2)
    tally.add(NEWEST - 2 * DAY_SECONDS, 4)
    value = tally.value
    assert value.unweighted == 7
    assert value.weighted == pytest.approx(3.0)


def test_tally_merge_adds_both_totals() -> None:
    weigher = Weigher(10 * DAY_SECONDS, 10.0)
    first, second = Tally(weigher), Tally(weigher)
    first.add(10 * DAY_SECONDS, 2)
    second.add(0, 3)
    first.merge(second)
    assert first.value.unweighted == 5
    assert first.value.weighted == pytest.approx(2 + 1.5)
