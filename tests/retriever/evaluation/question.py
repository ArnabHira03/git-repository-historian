from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Asked(StrEnum):
    WHY_EXISTS = "why_exists"
    WHEN_CHANGED = "when_changed"
    EVOLUTION = "evolution"
    CHANGES_TOGETHER = "changes_together"
    OWNERSHIP = "ownership"


class Basis(StrEnum):
    ALL_TIME = "all_time"
    RECENT = "recent"
    WEIGHTED = "weighted"


@dataclass(frozen=True, slots=True)
class Question:
    key: str
    text: str
    asked: tuple[Asked, ...]
    targets: tuple[str, ...]
    commits: tuple[str, ...]
    held_out: bool
    reason: str
    leaders: tuple[tuple[str, ...], ...] = ()
    basis: Basis | None = None
    facts: tuple[tuple[str, ...], ...] = ()
