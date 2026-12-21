from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final

from git_repository_historian.analysers.models import Weighted

DAY_SECONDS: Final = 86_400


def weight(author_seconds: int, newest_seconds: int, half_life_days: float) -> float:
    if half_life_days <= 0:
        raise ValueError("half_life_days must be positive")
    age_days = max(0, newest_seconds - author_seconds) / DAY_SECONDS
    return float(0.5 ** (age_days / half_life_days))


@dataclass(frozen=True, slots=True)
class Weigher:
    newest_seconds: int | None
    half_life_days: float = 365.0

    def __post_init__(self) -> None:
        if self.half_life_days <= 0:
            raise ValueError("half_life_days must be positive")

    def of(self, author_seconds: int) -> float:
        if self.newest_seconds is None:
            return 1.0
        return weight(author_seconds, self.newest_seconds, self.half_life_days)


@dataclass(slots=True)
class Tally:
    weigher: Weigher
    _weighted: float = field(default=0.0, init=False)
    _unweighted: int = field(default=0, init=False)

    def add(self, author_seconds: int, amount: int = 1) -> None:
        self._unweighted += amount
        self._weighted += amount * self.weigher.of(author_seconds)

    def merge(self, other: Tally) -> None:
        self._unweighted += other._unweighted
        self._weighted += other._weighted

    @property
    def value(self) -> Weighted:
        return Weighted(self._weighted, self._unweighted)
