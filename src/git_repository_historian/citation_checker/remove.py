from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import replace
from typing import Final

from git_repository_historian.answerer.computed import counted
from git_repository_historian.answerer.models import (
    Answer,
    CitationResult,
    Citations,
    CitationStatus,
    Claim,
    CommitCheck,
    QuoteCheck,
)
from git_repository_historian.answerer.prompt import one_line
from git_repository_historian.citation_checker.compare import Compared
from git_repository_historian.models import Reachability

REBUILD: Final = (
    "The index may be damaged or out of date. "
    "To rebuild it, run git-repository-historian index --delete, then index."
)


def checked_answer(
    answer: Answer,
    commits: Sequence[Compared],
    quotes: Sequence[CitationResult],
    rules_changed: bool,
) -> Answer:
    failed = {item.commit for item in commits if item.result.failed}
    subjects = {item.commit: item.subject for item in commits if item.subject is not None}
    facts = _kept(answer.facts, failed)
    inferences = _kept(answer.inferences, failed)
    reasons = tuple(
        quote for quote, result in zip(answer.reasons, quotes, strict=True) if not result.failed
    )
    sections = tuple(
        replace(section, statements=statements)
        for section in answer.sections
        if (statements := _kept(section.statements, failed))
    )
    claims = (*facts, *inferences, *(claim for item in sections for claim in item.statements))
    cited = {sha for claim in claims for sha in claim.commits}
    cited.update(quote.commit for quote in reasons)
    before = _statements(answer)
    after = len(claims) + len(reasons)
    citations = Citations(
        status=_status(commits),
        commits=tuple(CommitCheck(item.commit, item.result, item.reachability) for item in commits),
        quotes=tuple(
            QuoteCheck(quote.commit, quote.number, result)
            for quote, result in zip(answer.reasons, quotes, strict=True)
        ),
        removed=before - after,
        rules_changed=rules_changed,
    )
    checked = replace(
        answer,
        facts=facts,
        reasons=reasons,
        inferences=inferences,
        sections=sections,
        commits=tuple(
            replace(
                commit,
                cited=commit.sha in cited,
                subject=subjects.get(commit.sha, commit.subject),
            )
            for commit in answer.commits
            if commit.sha not in failed
        ),
        citations=citations,
    )
    notes = map(one_line, _notes(answer, checked, commits))
    return replace(checked, notes=tuple(dict.fromkeys((*answer.notes, *notes))))


def _kept(claims: Iterable[Claim], failed: set[str]) -> tuple[Claim, ...]:
    return tuple(claim for claim in claims if failed.isdisjoint(claim.commits))


def _statements(answer: Answer) -> int:
    computed = sum(len(section.statements) for section in answer.sections)
    return len(answer.facts) + len(answer.reasons) + len(answer.inferences) + computed


def _status(commits: Sequence[Compared]) -> CitationStatus:
    unchecked = sum(item.result is CitationResult.UNCHECKED for item in commits)
    if not unchecked:
        return CitationStatus.CHECKED
    if unchecked < len(commits):
        return CitationStatus.PARTLY_CHECKED
    return CitationStatus.NOT_CHECKED


def _notes(before: Answer, after: Answer, commits: Sequence[Compared]) -> Iterator[str]:
    results = Counter(item.result for item in commits)
    missing, different = results[CitationResult.MISSING], results[CitationResult.DIFFERENT]
    failed = {item.commit for item in commits if item.result.failed}
    found = after.citations
    altered = sum(item.result.failed and item.commit not in failed for item in found.quotes)
    if missing:
        yield f"{counted(missing, 'commit')} removed: not found as a commit in Git."
    if different:
        yield f"{counted(different, 'commit')} removed: the date or subject differs in Git."
    if altered and not found.rules_changed:
        yield f"{counted(altered, 'quote')} removed: the text differs in Git."
    if following := found.removed - altered:
        yield f"{counted(following, 'statement')} removed for citing a removed commit."
    if failed or (altered and not found.rules_changed):
        yield REBUILD
    if found.rules_changed:
        yield (
            "The redaction rules changed while this question was answered. "
            "Ask again to use the new rules everywhere."
        )
        if altered:
            yield f"Quotes hidden, because they do not match under the new rules: {altered}."
    if before.reasons and not after.reasons:
        yield (
            "Every quoted reason was removed, so this answer cannot tell "
            "whether a reason was recorded."
        )
    if _written(before) and not _written(after):
        yield "Nothing the model wrote is left after the check."
    yield from _limits(after, commits)


def _limits(after: Answer, commits: Sequence[Compared]) -> Iterator[str]:
    lost = {item.commit for item in commits if item.reachability is Reachability.UNREACHABLE}
    labels = [commit.label for commit in after.commits if commit.sha in lost]
    if labels:
        yield (
            f"Not reached by any branch or tag: {', '.join(labels)}. "
            "Git may delete such commits later."
        )
    found = after.citations
    results = [item.result for item in found.commits] + [item.result for item in found.quotes]
    hidden = results.count(CitationResult.VERIFIED_WITH_REDACTIONS)
    if hidden:
        yield (
            f"{counted(hidden, 'match', 'matches')} with removed content: "
            "only the visible text was compared."
        )
    reasons = Counter(item.reason for item in commits if item.reason is not None)
    for reason, count in reasons.items():
        yield f"{counted(count, 'commit')} not checked against Git: {reason}."


def _written(answer: Answer) -> bool:
    return bool(answer.facts or answer.reasons or answer.inferences)
