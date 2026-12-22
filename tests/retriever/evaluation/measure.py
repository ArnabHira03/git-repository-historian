from __future__ import annotations

import subprocess
import time
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from statistics import fmean
from types import MappingProxyType, ModuleType
from typing import Any, Final
from unittest.mock import patch

from git_repository_historian.retriever import retrieve as module
from git_repository_historian.retriever.models import Findings, Outcome, Retrieval, TargetKind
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


@dataclass(frozen=True, slots=True)
class Score:
    key: str
    asked: tuple[str, ...]
    planned: tuple[str, ...]
    outcome: str
    intents_exact: bool
    intents_covered: bool
    places: tuple[str, ...]
    target_first: bool | None
    target_found: bool | None
    leaders: int
    leaders_listed: int
    leader_first: bool | None
    leading: tuple[str, ...]
    before: tuple[int | None, ...]
    after: tuple[int | None, ...]
    only_leads: int
    stop: str | None
    read: int
    seconds: float
    failure: str | None


def observe(retrieval: Retrieval, before: Iterable[str], seconds: float) -> Observed:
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
    leads = set(observed.leads)
    return Score(
        key=question.key,
        asked=tuple(sorted(asked)),
        planned=tuple(sorted(planned)),
        outcome=observed.outcome,
        intents_exact=asked == planned,
        intents_covered=asked <= planned,
        places=observed.places,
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
        stop=observed.stop,
        read=observed.read,
        seconds=round(observed.seconds, 3),
        failure=_failure(
            understood=observed.outcome == Outcome.RETRIEVED.value
            and asked <= planned
            and not (judged and not any(hits)),
            ranks=ranks[:1] if LED.intersection(question.asked) else after,
            limit=1 if LED.intersection(question.asked) else TOP,
        ),
    )


def _failure(*, understood: bool, ranks: Iterable[int | None], limit: int) -> str | None:
    if not understood:
        return Failure.INTERPRETATION.value
    found = tuple(ranks)
    if None in found:
        return Failure.RETRIEVAL.value
    if not all(_within(rank, limit) for rank in found):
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
    seconds = [item.seconds for item in chosen]
    return {
        "questions": len(chosen),
        "outcomes": _counts(item.outcome for item in chosen),
        "intents_exact": sum(item.intents_exact for item in chosen),
        "intents_covered": sum(item.intents_covered for item in chosen),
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
        "read_mean": _mean(item.read for item in chosen),
        "read_most": max((item.read for item in chosen), default=0),
        "stops": _counts(item.stop or "none" for item in chosen),
        "seconds_mean": _mean(seconds),
        "seconds_most": max(seconds, default=0.0),
        "failures": _counts(item.failure or "none" for item in chosen),
    }


def _recall(ranks: tuple[int | None, ...]) -> float:
    return sum(_within(rank, TOP) for rank in ranks) / len(ranks)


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


def ask(
    repository: Path,
    questions: Iterable[Question],
    options: IndexOptions,
    settings: RetrieverSettings,
) -> Iterator[Score]:
    read_evidence = module.read_evidence
    ranked: list[str] = []

    def watched(gathered: Any, *rest: Any, **named: Any) -> Any:
        ranked.extend(item.stored.commit.sha for item in gathered.items)
        return read_evidence(gathered, *rest, **named)

    with patch.object(module, "read_evidence", watched):
        for question in questions:
            ranked.clear()
            started = time.perf_counter()
            retrieval = module.retrieve(
                repository, question.text, options=options, settings=settings
            )
            seconds = time.perf_counter() - started
            yield score(question, observe(retrieval, ranked, seconds))


def measure_repository(
    folder: Path, name: str, settings: RetrieverSettings | None = None
) -> dict[str, Any]:
    labels = REPOSITORIES[name]
    questions: tuple[Question, ...] = labels.QUESTIONS
    repository = folder / f"{name}.git"
    problems = check_labels(repository, labels.PIN, questions)
    if problems:
        raise ValueError("; ".join(problems))
    work = folder / "work" / name
    options = IndexOptions(
        index_folder=work / "index",
        key_folder=work / "keys",
        settings_folder=work / "settings",
    )
    with open_updated(repository, options):
        pass
    chosen = settings or RetrieverSettings()
    scores = tuple(ask(repository, questions, options, chosen))
    held = {question.key for question in questions if question.held_out}
    tuning = tuple(item for item in scores if item.key not in held)
    return {
        "repository": name,
        "pin": labels.PIN,
        "tuning": summarise(tuning),
        "tuning_by_intent": {
            intent.value: summarise(item for item in tuning if intent.value in item.asked)
            for intent in Asked
        },
        "held_out": summarise(item for item in scores if item.key in held),
        "questions": [asdict(item) for item in tuning],
    }
