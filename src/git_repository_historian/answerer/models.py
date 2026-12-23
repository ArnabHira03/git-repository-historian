from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any


@dataclass(frozen=True, slots=True)
class Shares:
    message: float
    code: float
    events: float


@dataclass(frozen=True, slots=True)
class Sentence:
    number: int
    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Excerpt:
    path: str = field(repr=False)
    lines: tuple[str, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class HistoryEvent:
    name: str
    text: str = field(default="", repr=False)


@dataclass(frozen=True, slots=True)
class LeftOut:
    sentences: int = 0
    changes: int = 0
    events: int = 0


@dataclass(frozen=True, slots=True)
class EvidenceCommit:
    label: str
    sha: str
    date: date
    subject: str = field(repr=False)
    files: tuple[str, ...] = field(repr=False)
    more_files: int
    event_names: tuple[str, ...]
    sentences: tuple[Sentence, ...] = ()
    changes: tuple[Excerpt, ...] = ()
    events: tuple[HistoryEvent, ...] = ()
    left_out: LeftOut = LeftOut()
    complete: bool = True


@dataclass(frozen=True, slots=True)
class Selection:
    commits: tuple[EvidenceCommit, ...]
    ranked: tuple[str, ...]
    commits_left_out: int
    room: int
    tokens: int
    reduced: bool


@dataclass(frozen=True, slots=True)
class Prompt:
    instruction: str
    text: str = field(repr=False)
    schema: Mapping[str, Any] = field(repr=False)
    tokens: int
