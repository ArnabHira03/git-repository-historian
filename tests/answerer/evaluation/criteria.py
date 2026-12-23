from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final


class Evidence(StrEnum):
    IDEAL = "ideal"
    RETRIEVED = "retrieved"


BOTH: Final = frozenset(Evidence)


@dataclass(frozen=True, slots=True)
class Count:
    found: int
    total: int

    def __post_init__(self) -> None:
        if not 0 <= self.found <= self.total:
            raise ValueError("a count must be between zero and its total")


@dataclass(frozen=True, slots=True)
class Mark:
    name: str
    percent: int
    at_least: bool
    evidence: frozenset[Evidence] = BOTH
    empty_passes: bool = False


@dataclass(frozen=True, slots=True)
class Result:
    name: str
    count: Count
    passed: bool


MARKS: Final = (
    Mark("claims supported", 90, True),
    Mark("quoted reasons that answer", 90, True),
    Mark("no-reason questions reported", 90, True),
    Mark("needed facts", 70, True, frozenset({Evidence.IDEAL})),
    Mark("citations outside the evidence", 0, False, empty_passes=True),
    Mark("fell back to commits", 10, False),
)


def judge(counts: Mapping[str, Count], evidence: Evidence) -> tuple[Result, ...]:
    return tuple(
        Result(mark.name, counts[mark.name], _passed(mark, counts[mark.name]))
        for mark in MARKS
        if evidence in mark.evidence
    )


def _passed(mark: Mark, count: Count) -> bool:
    if not count.total:
        return mark.empty_passes
    reached, needed = count.found * 100, count.total * mark.percent
    return reached >= needed if mark.at_least else reached <= needed
