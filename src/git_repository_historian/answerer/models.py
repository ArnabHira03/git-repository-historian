from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import Any

from git_repository_historian.llm.errors import Failure
from git_repository_historian.models import Reachability
from git_repository_historian.retriever.models import Intent, Outcome, Target
from git_repository_historian.store.models import PathKey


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
    descriptive: int = 0

    @property
    def usable(self) -> bool:
        if self.facts or self.reasons or self.inferences:
            return True
        return self.no_reason_found and self.removed == self.descriptive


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


class CitationStatus(StrEnum):
    NOT_CHECKED = "not_checked"
    PARTLY_CHECKED = "partly_checked"
    CHECKED = "checked"


class CitationResult(StrEnum):
    VERIFIED = "verified"
    VERIFIED_WITH_REDACTIONS = "verified_with_redactions"
    MISSING = "missing"
    DIFFERENT = "different"
    UNCHECKED = "unchecked"

    @property
    def failed(self) -> bool:
        return self in (CitationResult.MISSING, CitationResult.DIFFERENT)


@dataclass(frozen=True, slots=True)
class CommitCheck:
    commit: str
    result: CitationResult
    reachability: Reachability | None = None


@dataclass(frozen=True, slots=True)
class QuoteCheck:
    commit: str
    number: int
    result: CitationResult


@dataclass(frozen=True, slots=True)
class Citations:
    status: CitationStatus = CitationStatus.NOT_CHECKED
    commits: tuple[CommitCheck, ...] = ()
    quotes: tuple[QuoteCheck, ...] = ()
    removed: int = 0
    rules_changed: bool = False


@dataclass(frozen=True, slots=True)
class Section:
    intent: Intent
    statements: tuple[Claim, ...]


@dataclass(frozen=True, slots=True)
class AnswerCommit:
    label: str
    sha: str
    date: date
    subject: str = field(repr=False)
    cited: bool


@dataclass(frozen=True, slots=True)
class Answer:
    question: str = field(repr=False)
    outcome: Outcome
    intents: tuple[Intent, ...]
    assumed: bool
    since: datetime | None
    until: datetime | None
    searched: tuple[Target, ...]
    commits_searched: int
    message: str | None = field(default=None, repr=False)
    similar: tuple[PathKey, ...] = ()
    writing: Writing | None = None
    facts: tuple[Claim, ...] = ()
    reasons: tuple[Quote, ...] = ()
    inferences: tuple[Claim, ...] = ()
    no_reason_found: bool = False
    sections: tuple[Section, ...] = ()
    missing: tuple[str, ...] = field(default=(), repr=False)
    notes: tuple[str, ...] = field(default=(), repr=False)
    commits: tuple[AnswerCommit, ...] = ()
    use: ModelUse | None = None
    problem: ModelProblem | None = None
    removed: int = 0
    retried: bool = False
    citations: Citations = Citations()

    def __post_init__(self) -> None:
        if (self.outcome is Outcome.RETRIEVED) is not (self.message is None):
            raise ValueError("a fixed reply is given exactly when nothing was retrieved")
        claims = (*self.facts, *self.inferences, *(s for x in self.sections for s in x.statements))
        cited = {commit for claim in claims for commit in claim.commits}
        cited.update(quote.commit for quote in self.reasons)
        if cited != {commit.sha for commit in self.commits if commit.cited}:
            raise ValueError("the cited commits are listed exactly")
        failed = {item.commit for item in self.citations.commits if item.result.failed}
        checks = self.citations.quotes
        altered = {(item.commit, item.number) for item in checks if item.result.failed}
        allowed = Counter((x.commit, x.number) for x in checks if not x.result.failed)
        shown = Counter((quote.commit, quote.number) for quote in self.reasons)
        if any(commit.sha in failed for commit in self.commits) or any(
            shown[place] > allowed[place] for place in altered
        ):
            raise ValueError("nothing that failed the check is shown")
