from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass

from git_repository_historian.retriever.models import (
    EvidenceItem,
    Lead,
    Requirement,
    RequirementStatus,
    StopReason,
)
from git_repository_historian.retriever.patches import Focus, PatchSource, refine, verify
from git_repository_historian.retriever.requirements import check
from git_repository_historian.retriever.settings import RetrieverSettings
from git_repository_historian.retriever.signals import Gathered
from git_repository_historian.store.models import IndexState


@dataclass(frozen=True, slots=True)
class Reading:
    items: tuple[EvidenceItem, ...]
    leads: tuple[Lead, ...]
    requirements: tuple[Requirement, ...]
    stop: StopReason
    commits_read: int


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
    while True:
        requirements = check(
            gathered.expected, done, gathered.findings, state, settings.reason_words
        )
        stop: StopReason | None = None
        if all(item.status is RequirementStatus.MET for item in requirements):
            stop = StopReason.REQUIREMENTS_MET
        elif count >= len(gathered.items):
            stop = StopReason.CANDIDATES_RAN_OUT
        elif count >= settings.maximum_commits:
            stop = StopReason.COMMIT_LIMIT
        elif clock() >= deadline:
            stop = StopReason.TIME_LIMIT
        if stop is not None:
            return Reading(
                refine((*done, *gathered.items[count:])),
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
