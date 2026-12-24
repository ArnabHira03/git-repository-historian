from __future__ import annotations

import os
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from git_repository_historian.analysers.evidence import state_notes
from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.analysers.settings import load_settings as load_analyser_settings
from git_repository_historian.retriever.models import (
    EvidenceItem,
    Family,
    Interpreter,
    Lead,
    Note,
    NoteKind,
    Outcome,
    Requirement,
    RequirementStatus,
    Retrieval,
    StopReason,
)
from git_repository_historian.retriever.patches import (
    Focus,
    PatchSource,
    focus,
    open_patches,
    refine,
    verify,
)
from git_repository_historian.retriever.questions import prepare
from git_repository_historian.retriever.requirements import check
from git_repository_historian.retriever.settings import RetrieverSettings, load_settings
from git_repository_historian.retriever.signals import Gathered, gather
from git_repository_historian.retriever.targets import resolve
from git_repository_historian.store.models import CodeStatus, IndexState, Stage
from git_repository_historian.store.sync import IndexOptions, Progress, open_updated

EXPLAINING: Final = frozenset({Family.MESSAGE, Family.CONTENT, Family.STRUCTURE})


@dataclass(frozen=True, slots=True)
class Reading:
    items: tuple[EvidenceItem, ...]
    leads: tuple[Lead, ...]
    requirements: tuple[Requirement, ...]
    stop: StopReason
    commits_read: int


def _quiet(stage: Stage, done: int, total: int | None) -> None:
    return None


def retrieve(
    repository: str | os.PathLike[str],
    question: str,
    *,
    path: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    interpreter: Interpreter | None = None,
    options: IndexOptions | None = None,
    settings: RetrieverSettings | None = None,
    analyser_settings: AnalyserSettings | None = None,
    progress: Progress = _quiet,
    clock: Callable[[], float] = time.monotonic,
) -> Retrieval:
    chosen = options or IndexOptions()
    limits = settings or load_settings(chosen.settings_folder)
    analysers = analyser_settings or load_analyser_settings(chosen.settings_folder)
    plan = prepare(question, interpreter=interpreter, path=path, since=since, until=until)

    with open_updated(repository, chosen, progress=progress) as index:
        repository_id, policy = index.repository_id, index.policy_version
        with index.read_view() as view:
            state = view.state()
            found = resolve(view, plan, limits)
            gathered: Gathered | None = None
            if found.outcome is Outcome.RETRIEVED:
                gathered = gather(view, plan, found, limits, analysers)
                targets = [item.target for item in found.searched]
                wanted = focus(view, plan, targets, gathered.findings, analysers)

    merges = state.index.coverage.code.get(CodeStatus.MERGE, 0)
    notes = [*found.notes]
    if merges and found.outcome is not Outcome.TARGET_NEEDED:
        notes.append(Note(NoteKind.MERGE_CODE_NOT_SEARCHED, merges))
    if gathered is None:
        return Retrieval(
            question=question,
            outcome=found.outcome,
            plan=plan,
            state=state.index,
            stamp=state.stamp,
            repository_id=repository_id,
            policy_version=policy,
            not_found=found.not_found,
            history_notes=state_notes(state.index),
            notes=tuple(dict.fromkeys(notes)),
        )

    source = open_patches(repository, repository_id, chosen)
    if source.policy_version != policy:
        notes.append(Note(NoteKind.POLICY_CHANGED))
    reading = read_evidence(gathered, wanted, source, state.index, limits, clock=clock)
    return Retrieval(
        question=question,
        outcome=found.outcome,
        plan=plan,
        state=state.index,
        stamp=state.stamp,
        repository_id=repository_id,
        policy_version=policy,
        searched=found.searched,
        not_searched=found.not_searched,
        items=reading.items,
        leads=reading.leads,
        findings=gathered.findings,
        requirements=reading.requirements,
        stop=reading.stop,
        commits_read=reading.commits_read,
        history_notes=state_notes(state.index),
        notes=tuple(dict.fromkeys((*notes, *gathered.notes))),
    )


def _explains(gathered: Gathered) -> bool:
    return any(EXPLAINING.intersection(item.positions) for item in gathered.items)


def read_evidence(
    gathered: Gathered,
    focus: Focus,
    source: PatchSource,
    state: IndexState,
    settings: RetrieverSettings,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> Reading:
    deadline = clock() + settings.maximum_seconds
    done: list[EvidenceItem] = []
    missing: list[Lead] = []
    count = 0
    least = settings.minimum_commits if _explains(gathered) else 0
    while True:
        requirements = check(
            gathered.expected, done, gathered.findings, state, settings.reason_words
        )
        stop: StopReason | None = None
        ended = count >= min(least, len(gathered.items)) or clock() >= deadline
        if ended and all(item.status is RequirementStatus.MET for item in requirements):
            stop = StopReason.REQUIREMENTS_MET
        elif count >= len(gathered.items):
            stop = StopReason.CANDIDATES_RAN_OUT
        elif count >= settings.maximum_commits:
            stop = StopReason.COMMIT_LIMIT
        elif clock() >= deadline:
            stop = StopReason.TIME_LIMIT
        if stop is not None:
            return Reading(
                refine((*done, *gathered.items[count:]), settings.fusion_constant),
                (*gathered.leads, *missing),
                requirements,
                stop,
                count,
            )
        end = min(count + settings.batch_commits, settings.maximum_commits)
        batch = gathered.items[count:end]
        with closing(source.read([item.stored.commit.sha for item in batch])) as reads:
            for item, read in zip(batch, reads, strict=True):
                found = verify(item, read, focus)
                count += 1
                if isinstance(found, Lead):
                    missing.append(found)
                else:
                    done.append(found)
                if clock() >= deadline:
                    break
