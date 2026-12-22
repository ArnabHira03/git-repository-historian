from __future__ import annotations

import subprocess
import time
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from pathlib import Path
from statistics import fmean
from types import MappingProxyType, ModuleType
from typing import Any, Final
from unittest.mock import patch

from git_repository_historian.retriever import retrieve as module
from git_repository_historian.retriever.models import (
    Findings,
    Intent,
    Interpreter,
    Outcome,
    QuestionPlan,
    Retrieval,
    StopReason,
    TargetKind,
    Verification,
)
from git_repository_historian.retriever.questions import clean_path, interpret
from git_repository_historian.retriever.settings import RetrieverSettings
from git_repository_historian.store.sync import IndexOptions, open_updated
from tests.retriever.evaluation import gson_questions, requests_questions
from tests.retriever.evaluation.question import Asked, Question

TOP: Final = 20
LISTED: Final = 5
LED: Final = frozenset({Asked.CHANGES_TOGETHER, Asked.OWNERSHIP})
REPOSITORIES: Final[Mapping[str, ModuleType]] = MappingProxyType(
    {"gson": gson_questions, "requests": requests_questions}
)


class Failure(StrEnum):
    INTERPRETATION = "interpretation"
    RETRIEVAL = "retrieval"
    RANKING = "ranking"


@dataclass(frozen=True, slots=True)
class Observed:
    outcome: str
    intents: tuple[str, ...]
    places: tuple[str, ...]
    leading: tuple[str, ...]
    before: tuple[str, ...]
    after: tuple[str, ...]
    leads: tuple[str, ...]
    stop: str | None
    read: int
    seconds: float
    verified: tuple[str, ...] = ()
    first_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class Score:
    key: str
    asked: tuple[str, ...]
    planned: tuple[str, ...]
    outcome: str
    intents_exact: bool
    intents_covered: bool
    places: tuple[str, ...]
    targeted: bool
    target_first: bool | None
    target_found: bool | None
    leaders: int
    leaders_listed: int
    leader_first: bool | None
    leading: tuple[str, ...]
    before: tuple[int | None, ...]
    after: tuple[int | None, ...]
    only_leads: int
    facts_before: tuple[int | None, ...]
    facts_after: tuple[int | None, ...]
    facts_read: int
    stopped_early: bool | None
    stop: str | None
    read: int
    first_seconds: float
    seconds: float
    failure: str | None


def observe(
    retrieval: Retrieval, before: Iterable[str], seconds: float, first_seconds: float = 0.0
) -> Observed:
    return Observed(
        outcome=retrieval.outcome.value,
        intents=tuple(intent.value for intent in retrieval.plan.intents),
        places=tuple(dict.fromkeys(_places(retrieval))),
        leading=next(filter(None, map(_leading, retrieval.findings)), ()),
        before=tuple(before),
        after=tuple(item.stored.commit.sha for item in retrieval.items),
        leads=tuple(lead.stored.commit.sha for lead in retrieval.leads),
        stop=None if retrieval.stop is None else retrieval.stop.value,
        read=retrieval.commits_read,
        seconds=seconds,
        verified=tuple(
            item.stored.commit.sha
            for item in retrieval.items
            if item.verification is Verification.VERIFIED
        ),
        first_seconds=first_seconds,
    )


def _places(retrieval: Retrieval) -> Iterator[str]:
    for candidate in retrieval.searched:
        target = candidate.target
        if target.path is not None:
            yield target.path.text or ""
        elif target.kind is TargetKind.FOLDER:
            yield f"{(target.text or '').rstrip('/')}/"
        else:
            for findings in retrieval.findings:
                if findings.target == target and findings.representative is not None:
                    yield findings.representative.path.text or ""


def _leading(findings: Findings) -> tuple[str, ...]:
    if findings.ownership is not None:
        return tuple(owner.person.name or "" for owner in findings.ownership.owners)
    if findings.partners is not None:
        return tuple(item.path.text or "" for item in findings.partners.partners)
    return ()


def score(question: Question, observed: Observed) -> Score:
    asked = {intent.value for intent in question.asked}
    planned = set(observed.intents)
    hits = [_inside(place, question.targets) for place in observed.places]
    judged = bool(question.targets and hits)
    ranks = [_position(observed.leading, names) for names in question.leaders]
    before = tuple(_position(observed.before, (commit,)) for commit in question.commits)
    after = tuple(_position(observed.after, (commit,)) for commit in question.commits)
    facts_before = tuple(_position(observed.before, fact) for fact in question.facts)
    facts_after = tuple(_position(observed.after, fact) for fact in question.facts)
    read = [not set(fact).isdisjoint(observed.verified) for fact in question.facts]
    leads = set(observed.leads)
    led = bool(LED.intersection(question.asked))
    return Score(
        key=question.key,
        asked=tuple(sorted(asked)),
        planned=tuple(sorted(planned)),
        outcome=observed.outcome,
        intents_exact=asked == planned,
        intents_covered=asked <= planned,
        places=observed.places,
        targeted=bool(question.targets),
        target_first=hits[0] if judged else None,
        target_found=any(hits) if judged else None,
        leaders=len(ranks),
        leaders_listed=sum(_within(rank, LISTED) for rank in ranks),
        leader_first=ranks[0] == 1 if ranks else None,
        leading=observed.leading[:LISTED],
        before=before,
        after=after,
        only_leads=sum(
            rank is None and commit in leads
            for commit, rank in zip(question.commits, after, strict=True)
        ),
        facts_before=facts_before,
        facts_after=facts_after,
        facts_read=sum(read),
        stopped_early=(
            observed.stop == StopReason.REQUIREMENTS_MET.value
            and any(
                rank is not None and not seen for rank, seen in zip(facts_before, read, strict=True)
            )
            if question.facts
            else None
        ),
        stop=observed.stop,
        read=observed.read,
        first_seconds=round(observed.first_seconds, 3),
        seconds=round(observed.seconds, 3),
        failure=_failure(
            understood=observed.outcome == Outcome.RETRIEVED.value
            and asked <= planned
            and not (judged and not any(hits)),
            leader=ranks[:1] if led else [],
            facts=facts_after,
        ),
    )


def _failure(
    *, understood: bool, leader: Iterable[int | None], facts: Iterable[int | None]
) -> str | None:
    if not understood:
        return Failure.INTERPRETATION.value
    leading, found = tuple(leader), tuple(facts)
    if None in leading or None in found:
        return Failure.RETRIEVAL.value
    if not all(rank == 1 for rank in leading) or not all(_within(rank, TOP) for rank in found):
        return Failure.RANKING.value
    return None


def _inside(place: str, targets: Iterable[str]) -> bool:
    return any(
        place == target or (target.endswith("/") and place.startswith(target)) for target in targets
    )


def _position(ranking: tuple[str, ...], names: Iterable[str]) -> int | None:
    wanted = set(names)
    return next((place for place, name in enumerate(ranking, 1) if name in wanted), None)


def _within(rank: int | None, limit: int) -> bool:
    return rank is not None and rank <= limit


def summarise(scores: Iterable[Score]) -> dict[str, Any]:
    chosen = tuple(scores)
    located = [item for item in chosen if item.target_found is not None]
    led = [item for item in chosen if item.leader_first is not None]
    labelled = [item for item in chosen if item.after]
    explained = [item for item in chosen if item.facts_after]
    seconds = [item.seconds for item in chosen]
    return {
        "questions": len(chosen),
        "outcomes": _counts(item.outcome for item in chosen),
        "intents_exact": sum(item.intents_exact for item in chosen),
        "intents_covered": sum(item.intents_covered for item in chosen),
        "targets_expected": sum(item.targeted for item in chosen),
        "targets_judged": len(located),
        "targets_first": sum(item.target_first is True for item in located),
        "targets_found": sum(item.target_found is True for item in located),
        "leaders_judged": len(led),
        "leaders_first": sum(item.leader_first is True for item in led),
        "leaders_expected": sum(item.leaders for item in led),
        "leaders_listed": sum(item.leaders_listed for item in led),
        "recall_questions": len(labelled),
        "recall_before": _mean(_recall(item.before) for item in labelled),
        "recall_after": _mean(_recall(item.after) for item in labelled),
        "commits_expected": sum(len(item.after) for item in labelled),
        "commits_before": sum(_within(rank, TOP) for item in labelled for rank in item.before),
        "commits_after": sum(_within(rank, TOP) for item in labelled for rank in item.after),
        "commits_below": sum(
            rank is not None and rank > TOP for item in labelled for rank in item.after
        ),
        "commits_only_leads": sum(item.only_leads for item in labelled),
        "commits_absent": sum(item.after.count(None) - item.only_leads for item in labelled),
        "facts_questions": len(explained),
        "facts_expected": sum(len(item.facts_after) for item in explained),
        "facts_candidates": sum(
            rank is not None for item in explained for rank in item.facts_before
        ),
        "facts_before": sum(_within(rank, TOP) for item in explained for rank in item.facts_before),
        "facts_after": sum(_within(rank, TOP) for item in explained for rank in item.facts_after),
        "facts_read": sum(item.facts_read for item in explained),
        "facts_rank_before": _mean(_reciprocal(item.facts_before) for item in explained),
        "facts_rank_after": _mean(_reciprocal(item.facts_after) for item in explained),
        "sufficient": sum(_recall(item.facts_after) == 1 for item in explained),
        "stopped_early": sum(item.stopped_early is True for item in explained),
        "read_mean": _mean(item.read for item in chosen),
        "read_most": max((item.read for item in chosen), default=0),
        "stops": _counts(item.stop or "none" for item in chosen),
        "first_seconds_mean": _mean(item.first_seconds for item in chosen),
        "first_seconds_most": max((item.first_seconds for item in chosen), default=0.0),
        "seconds_mean": _mean(seconds),
        "seconds_most": max(seconds, default=0.0),
        "failures": _counts(item.failure or "none" for item in chosen),
    }


def _recall(ranks: tuple[int | None, ...]) -> float:
    return sum(_within(rank, TOP) for rank in ranks) / len(ranks)


def _reciprocal(ranks: tuple[int | None, ...]) -> float:
    return sum(0.0 if rank is None else 1 / rank for rank in ranks) / len(ranks)


def _mean(values: Iterable[float]) -> float | None:
    chosen = tuple(values)
    return round(fmean(chosen), 3) if chosen else None


def _counts(values: Iterable[str]) -> dict[str, int]:
    return dict(sorted(Counter(values).items()))


def check_labels(repository: Path, pin: str, questions: Iterable[Question]) -> list[str]:
    git = ["git", "-C", str(repository)]
    head = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
    problems: list[str] = []
    if head.stdout.strip() != pin:
        problems.append(f"{repository.name} is not at {pin}")
    commits = sorted({commit for question in questions for commit in question.commits})
    found = subprocess.run(
        [*git, "cat-file", "--batch-check"],
        input="".join(f"{commit}\n" for commit in commits),
        capture_output=True,
        text=True,
        check=True,
    )
    for commit, line in zip(commits, found.stdout.splitlines(), strict=True):
        if line.split()[1] != "commit":
            problems.append(f"{repository.name} has no commit {commit}")
    return problems


def supplied_plan(question: Question) -> QuestionPlan:
    understood = interpret(question.text)
    whole = not question.targets and not question.commits
    return replace(
        understood,
        intents=tuple(Intent(asked.value) for asked in question.asked),
        assumed=False,
        paths=tuple(dict.fromkeys(map(clean_path, question.targets))),
        names=() if question.targets or whole else understood.names,
        phrases=() if question.targets or whole else understood.phrases,
        words=() if whole else understood.words,
    )


def ask(
    repository: Path,
    questions: Iterable[Question],
    options: IndexOptions,
    settings: RetrieverSettings,
    *,
    supplied: bool = False,
) -> Iterator[Score]:
    read_evidence = module.read_evidence
    ranked: list[str] = []
    reached: list[float] = []

    def watched(gathered: Any, *rest: Any, **named: Any) -> Any:
        reached.append(time.perf_counter())
        ranked.extend(item.stored.commit.sha for item in gathered.items)
        return read_evidence(gathered, *rest, **named)

    with patch.object(module, "read_evidence", watched):
        for question in questions:
            ranked.clear()
            reached.clear()
            interpreter: Interpreter | None = None
            if supplied:
                plan = supplied_plan(question)

                def interpreter(_text: str, plan: QuestionPlan = plan) -> QuestionPlan:
                    return plan

            started = time.perf_counter()
            retrieval = module.retrieve(
                repository,
                question.text,
                interpreter=interpreter,
                options=options,
                settings=settings,
            )
            seconds = time.perf_counter() - started
            first = reached[0] - started if reached else seconds
            yield score(question, observe(retrieval, ranked, seconds, first))


def measure_questions(
    repository: Path,
    pin: str,
    questions: tuple[Question, ...],
    work: Path,
    *,
    supplied: bool = False,
    settings: RetrieverSettings | None = None,
) -> tuple[Score, ...]:
    problems = check_labels(repository, pin, questions)
    if problems:
        raise ValueError("; ".join(problems))
    options = IndexOptions(
        index_folder=work / "index",
        key_folder=work / "keys",
        settings_folder=work / "settings",
    )
    with open_updated(repository, options):
        pass
    chosen = settings or RetrieverSettings()
    return tuple(ask(repository, questions, options, chosen, supplied=supplied))


def summarise_groups(scores: Iterable[Score]) -> dict[str, dict[str, Any]]:
    chosen = tuple(scores)
    led = {Asked.OWNERSHIP.value, Asked.CHANGES_TOGETHER.value}
    return {
        "all": summarise(chosen),
        "ownership": summarise(item for item in chosen if "ownership" in item.asked),
        "changes_together": summarise(item for item in chosen if "changes_together" in item.asked),
        "why_when_how": summarise(item for item in chosen if not led.issuperset(item.asked)),
    }


def details(scores: Iterable[Score]) -> list[dict[str, Any]]:
    return [asdict(item) for item in scores]
