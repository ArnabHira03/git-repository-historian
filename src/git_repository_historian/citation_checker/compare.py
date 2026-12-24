from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

from git_repository_historian.answerer.models import AnswerCommit, CitationResult, Quote
from git_repository_historian.answerer.prompt import subject_line
from git_repository_historian.answerer.sentences import complete_sentences, sentences_in
from git_repository_historian.models import CommitReading, GapCause, Reachability
from git_repository_historian.redaction.models import RedactedChosenCommit, contains_marker

NO_RESULT: Final = "Git gave no usable result"
NOT_REDACTED: Final = "secrets could not be removed from the message safely"
GAP_REASONS: Final[Mapping[GapCause, str]] = {
    GapCause.MISSING_OBJECT: "missing from this partial clone",
    GapCause.DAMAGED_OBJECT: "the Git data is damaged",
    GapCause.LIMIT_REACHED: "a time or size limit was reached",
}


@dataclass(frozen=True, slots=True)
class Compared:
    commit: str
    result: CitationResult
    reachability: Reachability | None = None
    subject: str | None = field(default=None, repr=False)
    reason: str | None = None


def compare_commit(
    shown: AnswerCommit,
    read: RedactedChosenCommit | None,
    rules_changed: bool,
    failure: str | None = None,
) -> Compared:
    if read is None:
        return Compared(shown.sha, CitationResult.UNCHECKED, reason=failure or NO_RESULT)
    if read.reading in (CommitReading.MISSING, CommitReading.WRONG_TYPE):
        return Compared(shown.sha, CitationResult.MISSING)
    if read.text is None:
        reason = NO_RESULT if read.gap is None else GAP_REASONS.get(read.gap.cause, NO_RESULT)
        return Compared(shown.sha, CitationResult.UNCHECKED, reason=reason)
    message = read.text.message
    if read.text.author.when.date() != shown.date:
        return Compared(shown.sha, CitationResult.DIFFERENT, read.reachability)
    if message.withheld is not None:
        return Compared(shown.sha, CitationResult.UNCHECKED, read.reachability, reason=NOT_REDACTED)
    subject = subject_line(message.text)
    if subject == shown.subject:
        return Compared(shown.sha, _matching(subject), read.reachability)
    if rules_changed:
        return Compared(shown.sha, CitationResult.VERIFIED, read.reachability, subject)
    return Compared(shown.sha, CitationResult.DIFFERENT, read.reachability)


def compare_quote(
    quote: Quote, commit: Compared, read: RedactedChosenCommit | None
) -> CitationResult:
    if commit.result.failed or commit.result is CitationResult.UNCHECKED:
        return commit.result
    if read is None or read.text is None:
        return CitationResult.UNCHECKED
    message = read.text.message
    texts = complete_sentences(sentences_in(message.text), cut=message.truncation is not None)
    if 1 <= quote.number <= len(texts) and texts[quote.number - 1] == quote.text:
        return _matching(quote.text)
    return CitationResult.DIFFERENT


def _matching(text: str) -> CitationResult:
    if contains_marker(text):
        return CitationResult.VERIFIED_WITH_REDACTIONS
    return CitationResult.VERIFIED
