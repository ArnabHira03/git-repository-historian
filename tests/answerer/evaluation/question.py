from __future__ import annotations

from dataclasses import dataclass

from tests.retriever.evaluation.question import Asked, Basis


@dataclass(frozen=True, slots=True)
class Fact:
    statement: str
    commits: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class StatedReason:
    commit: str
    text: str


@dataclass(frozen=True, slots=True)
class Question:
    key: str
    text: str
    asked: tuple[Asked, ...]
    targets: tuple[str, ...]
    commits: tuple[str, ...]
    note: str
    facts: tuple[Fact, ...] = ()
    reasons: tuple[StatedReason, ...] = ()
    no_reason: bool = False
    leaders: tuple[tuple[str, ...], ...] = ()
    basis: Basis | None = None
