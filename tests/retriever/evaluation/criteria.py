from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final


@dataclass(frozen=True, slots=True)
class Criterion:
    name: str
    group: str
    count: str
    of: str
    least: float


@dataclass(frozen=True, slots=True)
class Result:
    name: str
    value: float
    limit: float
    passed: bool


NATURAL: Final = (
    Criterion("intents covered", "all", "intents_covered", "questions", 0.85),
    Criterion("target found", "all", "targets_found", "targets_expected", 0.80),
    Criterion("ownership leader first", "ownership", "leaders_first", "leaders_judged", 0.80),
    Criterion("co-change leader first", "changes_together", "leaders_first", "leaders_judged", 0.7),
    Criterion("facts in the top 20", "all", "facts_after", "facts_expected", 0.70),
    Criterion("sufficient questions", "all", "sufficient", "facts_questions", 0.60),
)
SUPPLIED: Final = (
    Criterion("supplied: facts found", "all", "facts_candidates", "facts_expected", 0.90),
    Criterion("supplied: facts in the top 20", "all", "facts_after", "facts_expected", 0.80),
    Criterion("supplied: ownership", "ownership", "leaders_first", "leaders_judged", 0.90),
    Criterion("supplied: co-change", "changes_together", "leaders_first", "leaders_judged", 0.80),
)
STOPPED_EARLY: Final = 0.10
LIMITS: Final[Mapping[str, float]] = MappingProxyType(
    {"seconds_mean": 3.0, "seconds_most": 12.0, "read_mean": 40.0}
)


def judge(found: Mapping[str, Mapping[str, Any]], *, supplied: bool) -> tuple[Result, ...]:
    results = [_least(item, found[item.group]) for item in (SUPPLIED if supplied else NATURAL)]
    whole = found["all"]
    if not supplied:
        early = _share(whole["stopped_early"], whole["facts_questions"])
        results.append(Result("stopped early", early, STOPPED_EARLY, early <= STOPPED_EARLY))
        for name, limit in LIMITS.items():
            value = float(whole[name] or 0.0)
            results.append(Result(name, value, limit, value <= limit))
    before, after = whole["facts_before"], whole["facts_after"]
    results.append(Result("facts kept by refinement", after, before, after >= before))
    return tuple(results)


def _least(item: Criterion, found: Mapping[str, Any]) -> Result:
    value = _share(found[item.count], found[item.of])
    return Result(item.name, value, item.least, value >= item.least)


def _share(count: float, of: float) -> float:
    return round(count / of, 3) if of else 0.0
