from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Any

from git_repository_historian.llm.errors import Failure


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


class Writing(StrEnum):
    WRITTEN = "written"
    NO_EVIDENCE = "no_evidence"
    NO_MODEL = "no_model"
    NO_ROOM = "no_room"
    MODEL_FAILED = "model_failed"
    UNUSABLE = "unusable"


@dataclass(frozen=True, slots=True)
class Claim:
    text: str = field(repr=False)
    commits: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Quote:
    text: str = field(repr=False)
    commit: str
    number: int


@dataclass(frozen=True, slots=True)
class Checked:
    facts: tuple[Claim, ...] = ()
    reasons: tuple[Quote, ...] = ()
    inferences: tuple[Claim, ...] = ()
    no_reason_found: bool = False
    removed: int = 0

    @property
    def usable(self) -> bool:
        if self.facts or self.reasons or self.inferences:
            return True
        return self.no_reason_found and not self.removed


@dataclass(frozen=True, slots=True)
class ModelUse:
    model: str
    input_tokens: int
    output_tokens: int
    estimated_tokens: int
    seconds: float


@dataclass(frozen=True, slots=True)
class ModelProblem:
    failure: Failure
    message: str
    command: str | None = None


@dataclass(frozen=True, slots=True)
class Explanation:
    writing: Writing
    selection: Selection
    content: Checked = Checked()
    removed: int = 0
    retried: bool = False
    use: ModelUse | None = None
    problem: ModelProblem | None = None

    def __post_init__(self) -> None:
        if (self.writing is Writing.MODEL_FAILED) is not (self.problem is not None):
            raise ValueError("a problem is given exactly when the model failed")
        if self.writing is not Writing.WRITTEN and self.content != Checked():
            raise ValueError("only a written explanation has content")
