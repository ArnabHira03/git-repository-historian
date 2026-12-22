from __future__ import annotations

from collections.abc import Callable, Generator, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest

from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.retriever.models import (
    Intent,
    RequirementKind,
    RequirementStatus,
    StopReason,
    Verification,
)
from git_repository_historian.retriever.patches import PatchRead, PatchSource, focus, open_patches
from git_repository_historian.retriever.questions import prepare
from git_repository_historian.retriever.retrieve import Reading, read_evidence
from git_repository_historian.retriever.settings import RetrieverSettings
from git_repository_historian.retriever.signals import gather
from git_repository_historian.retriever.targets import resolve
from tests.conftest import TestRepo
from tests.store.conftest import Store


@dataclass
class Watched:
    real: PatchSource
    seconds: float = 0.0
    missing: frozenset[str] = frozenset()
    now: float = 0.0
    batches: list[int] = field(default_factory=list)
    closed: int = 0

    @property
    def policy_version(self) -> str:
        return self.real.policy_version

    def clock(self) -> float:
        return self.now

    def read(self, commits: Sequence[str], /) -> Generator[PatchRead, None, None]:
        self.batches.append(len(commits))
        try:
            for found in self.real.read(commits):
                self.now += self.seconds
                gone = found.commit in self.missing
                yield PatchRead(found.commit, missing=True) if gone else found
        finally:
            self.closed += 1


Run = Callable[..., tuple[Reading, Watched]]


@pytest.fixture
def run(store: Store) -> Run:
    def ask(
        question: str, *, seconds: float = 0.0, missing: Sequence[str] = (), **settings: Any
    ) -> tuple[Reading, Watched]:
        chosen, analysers = RetrieverSettings(**settings), AnalyserSettings()
        plan = prepare(question)
        with store.open() as index:
            repository_id = index.repository_id
            with index.read_view() as view:
                found = resolve(view, plan, chosen)
                gathered = gather(view, plan, found, chosen, analysers)
                targets = [item.target for item in found.searched]
                wanted = focus(view, plan, targets, gathered.findings, analysers)
                state = view.state().index
        real = open_patches(store.repo.path, repository_id, store.options)
        source = Watched(real, seconds, frozenset(missing))
        return read_evidence(gathered, wanted, source, state, chosen, clock=source.clock), source

    return ask


def statuses(found: Reading) -> dict[RequirementKind, RequirementStatus]:
    return {item.kind: item.status for item in found.requirements}


def read_count(found: Reading) -> int:
    return sum(item.verification is not Verification.NOT_READ for item in found.items)


def changes(repo: TestRepo, count: int, message: str = "Change") -> list[str]:
    return [
        repo.commit_file("engine.py", f"x = {number}\n", f"{message} {number}")
        for number in range(count)
    ]


def test_stops_after_the_first_batch_when_all_is_met(repo: TestRepo, run: Run) -> None:
    first = changes(repo, 8)[0]
    reason = repo.commit_file("engine.py", "y\n", "Keep it because of tests")
    found, source = run("Why does engine.py exist?", batch_commits=3, minimum_commits=0)
    assert found.stop is StopReason.REQUIREMENTS_MET
    assert (source.batches, found.commits_read, read_count(found)) == ([3], 3, 3)
    assert source.closed == 1
    assert {item.stored.commit.sha for item in found.items[:3]} >= {first, reason}
    assert all(item.verification is Verification.NOT_READ for item in found.items[3:])
    assert len(found.items) == 9


def test_reads_more_batches_only_when_needed(repo: TestRepo, run: Run) -> None:
    changes(repo, 4)
    repo.commit_file("engine.py", "y\n", "Keep it because of tests")
    found, source = run("Why does engine.py exist?", batch_commits=1, minimum_commits=0)
    assert found.stop is StopReason.REQUIREMENTS_MET
    assert source.batches == [1, 1, 1]


def test_reads_the_minimum_even_when_all_is_met(repo: TestRepo, run: Run) -> None:
    changes(repo, 8)
    repo.commit_file("engine.py", "y\n", "Keep it because of tests")
    found, source = run("Why does engine.py exist?", batch_commits=3, minimum_commits=5)
    assert found.stop is StopReason.REQUIREMENTS_MET
    assert source.batches == [3, 3]
    every, _ = run("Why does engine.py exist?", batch_commits=3, minimum_commits=50)
    assert (every.stop, every.commits_read) == (StopReason.REQUIREMENTS_MET, 9)


def test_ownership_alone_needs_no_minimum(repo: TestRepo, run: Run) -> None:
    changes(repo, 3)
    found, source = run("Who owns engine.py?")
    assert (found.stop, source.batches) == (StopReason.REQUIREMENTS_MET, [])


def test_stops_when_candidates_run_out(repo: TestRepo, run: Run) -> None:
    changes(repo, 5)
    found, source = run("Why does engine.py exist?", batch_commits=2)
    assert found.stop is StopReason.CANDIDATES_RAN_OUT
    assert (source.batches, found.commits_read) == ([2, 2, 1], 5)
    assert statuses(found) == {
        RequirementKind.INTRODUCTION: RequirementStatus.MET,
        RequirementKind.REASON: RequirementStatus.NOT_MET,
    }


def test_stops_at_the_commit_limit(repo: TestRepo, run: Run) -> None:
    changes(repo, 9)
    found, source = run("Why does engine.py exist?", batch_commits=3, maximum_commits=5)
    assert found.stop is StopReason.COMMIT_LIMIT
    assert (source.batches, found.commits_read, len(found.items)) == ([3, 2], 5, 9)


def test_stops_at_the_time_limit_inside_a_batch(repo: TestRepo, run: Run) -> None:
    changes(repo, 9)
    found, source = run("Why does engine.py exist?", seconds=1.0, maximum_seconds=3.5)
    assert found.stop is StopReason.TIME_LIMIT
    assert (found.commits_read, read_count(found), source.closed) == (4, 4, 1)


def test_requirements_met_on_the_last_read_beat_the_time_limit(repo: TestRepo, run: Run) -> None:
    repo.commit_file("engine.py", "y\n", "Add it because of tests")
    changes(repo, 3)
    found, _ = run("Why does engine.py exist?", seconds=5.0, maximum_seconds=5.0)
    assert (found.stop, found.commits_read) == (StopReason.REQUIREMENTS_MET, 1)


def test_missing_commits_become_leads_and_meet_nothing(repo: TestRepo, run: Run) -> None:
    changes(repo, 3)
    reason = repo.commit_file("engine.py", "y\n", "Keep it because of tests")
    found, _ = run("Why does engine.py exist?", missing=[reason])
    assert [(lead.stored.commit.sha, lead.missing_from_git) for lead in found.leads] == [
        (reason, True)
    ]
    assert reason not in {item.stored.commit.sha for item in found.items}
    assert (found.commits_read, len(found.items)) == (4, 3)
    assert statuses(found)[RequirementKind.REASON] is RequirementStatus.UNKNOWN


def test_ownership_needs_no_reading(repo: TestRepo, run: Run) -> None:
    changes(repo, 6)
    found, source = run("Who owns engine.py?")
    assert (found.stop, found.commits_read) == (StopReason.REQUIREMENTS_MET, 0)
    assert source.batches == []


def test_a_named_commit_is_its_own_evidence(repo: TestRepo, run: Run) -> None:
    changes(repo, 2)
    commit = repo.commit_file("engine.py", "y\n", "Keep it because of tests")
    found, _ = run(f"Why was {commit[:10]} made?")
    (result,) = found.requirements
    assert (result.kind, result.status) == (RequirementKind.REASON, RequirementStatus.MET)
    assert (result.commits, result.target) == ((commit,), None)


def test_every_intent_is_reported(repo: TestRepo, run: Run) -> None:
    changes(repo, 4)
    found, _ = run("Who owns the repository and how has the architecture evolved?")
    reported = {item.intent: item.status for item in found.requirements}
    assert reported[Intent.OWNERSHIP] is RequirementStatus.MET
    assert reported[Intent.EVOLUTION] is RequirementStatus.MET


def test_the_same_reading_twice(repo: TestRepo, run: Run) -> None:
    changes(repo, 7)
    first, _ = run("Why does engine.py exist?")
    second, _ = run("Why does engine.py exist?")
    assert [item.stored.commit.sha for item in first.items] == [
        item.stored.commit.sha for item in second.items
    ]
    assert first.requirements == second.requirements
