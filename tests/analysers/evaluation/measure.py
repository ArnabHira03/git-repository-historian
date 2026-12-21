from __future__ import annotations

import subprocess
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from git_repository_historian.analysers.events import events
from git_repository_historian.analysers.models import (
    Analyser,
    Detection,
    Event,
    OwnershipShiftDetail,
    ReleaseDetail,
)
from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.store.sync import IndexOptions, open_updated
from tests.analysers.evaluation.labels import (
    COMMIT_DETECTORS,
    REPOSITORIES,
    Judged,
    Labels,
    Release,
    Shift,
)

_OTHERS = (Analyser.DEPENDENCY_CHANGE, Analyser.OWNERSHIP_SHIFT, Analyser.RELEASE)


@dataclass(slots=True)
class Score:
    detector: str
    ran: bool
    found: int
    right: int = 0
    wrong: int = 0
    positives: int = 0
    caught: int = 0
    seconds: float = 0.0
    wrong_events: list[str] = field(default_factory=list)
    unjudged: list[str] = field(default_factory=list)
    missed: list[str] = field(default_factory=list)
    kinds: dict[str, list[int]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def precision(self) -> float | None:
        judged = self.right + self.wrong
        return self.right / judged if judged else None

    @property
    def recall(self) -> float | None:
        return self.caught / self.positives if self.positives else None

    def as_dict(self) -> dict[str, Any]:
        return {
            "detector": self.detector,
            "ran": self.ran,
            "found": self.found,
            "precision": self.precision,
            "recall": self.recall,
            "right": self.right,
            "wrong": self.wrong,
            "positives": self.positives,
            "caught": self.caught,
            "seconds": round(self.seconds, 3),
            "wrong_events": self.wrong_events,
            "unjudged": self.unjudged,
            "missed": self.missed,
            "kinds": self.kinds,
            "notes": self.notes,
        }


def _match(commit: str, labels: Iterable[Judged]) -> Judged | None:
    return next((label for label in labels if commit.startswith(label.commit)), None)


def score_commits(score: Score, events: Iterable[Event], labels: tuple[Judged, ...]) -> Score:
    caught: set[str] = set()
    for event in events:
        label = _match(event.commit, labels)
        if label is None:
            score.unjudged.append(event.commit)
        elif label.event:
            score.right += 1
            caught.add(label.commit)
        else:
            score.wrong += 1
            score.wrong_events.append(f"{label.commit} {label.reason}")
    _recall(score, [label.commit for label in labels if label.event], caught)
    return score


def score_sample(score: Score, events: Iterable[Event], labels: tuple[Judged, ...]) -> Score:
    detected = {commit for event in events for commit in event.commits}
    caught: set[str] = set()
    for label in labels:
        hit = any(commit.startswith(label.commit) for commit in detected)
        if label.kind is not None:
            counts = score.kinds.setdefault(label.kind.value, [0, 0])
            counts[1] += 1
            counts[0] += hit
        if not hit:
            continue
        if label.event:
            score.right += 1
            caught.add(label.commit)
        else:
            score.wrong += 1
            score.wrong_events.append(f"{label.commit} {label.reason}")
    _recall(score, [label.commit for label in labels if label.event], caught)
    return score


def score_shifts(score: Score, events: Iterable[Event], labels: tuple[Shift, ...]) -> Score:
    caught: set[int] = set()
    for event in events:
        detail = event.detail
        assert isinstance(detail, OwnershipShiftDetail)
        name = detail.after.name or ""
        year = datetime.fromtimestamp(event.seconds, UTC).year
        number = next(
            (
                number
                for number, label in enumerate(labels)
                if name in label.after and label.first_year <= year <= label.last_year
            ),
            None,
        )
        if number is None:
            score.unjudged.append(f"{name} {year} {event.commit}")
        elif labels[number].event:
            score.right += 1
            caught.add(number)
        else:
            score.wrong += 1
            score.wrong_events.append(f"{name} {year} {labels[number].reason}")
    positives = [number for number, label in enumerate(labels) if label.event]
    score.positives = len(positives)
    score.caught = len(caught)
    score.missed = [
        f"{' or '.join(labels[number].after)} {labels[number].first_year}"
        for number in positives
        if number not in caught
    ]
    return score


def score_releases(score: Score, events: Iterable[Event], labels: tuple[Release, ...]) -> Score:
    named = {label.name: label for label in labels}
    caught: set[str] = set()
    for event in events:
        detail = event.detail
        assert isinstance(detail, ReleaseDetail)
        label = named.get(detail.name)
        if label is None:
            score.unjudged.append(detail.name)
        elif label.event:
            score.right += 1
            caught.add(label.name)
        else:
            score.wrong += 1
            score.wrong_events.append(f"{label.name} {label.reason}")
    _recall(score, [label.name for label in labels if label.event], caught)
    return score


def _start(detection: Detection) -> Score:
    return Score(
        detection.detector.value,
        detection.ran,
        detection.found,
        notes=[note.kind.value for note in detection.evidence.notes],
    )


def _recall(score: Score, positives: list[str], caught: set[str]) -> None:
    score.positives = len(positives)
    score.caught = len(caught)
    score.missed = [name for name in positives if name not in caught]


def score_detection(detection: Detection, labels: Labels) -> Score:
    detector = detection.detector
    score = _start(detection)
    if detector in COMMIT_DETECTORS:
        return score_commits(score, detection.events, labels.commits[detector])
    if detector is Analyser.DEPENDENCY_CHANGE:
        return score_sample(score, detection.events, labels.dependencies)
    if detector is Analyser.OWNERSHIP_SHIFT:
        return score_shifts(score, detection.events, labels.shifts)
    return score_releases(score, detection.events, labels.releases)


def labelled_commits(labels: Labels) -> set[str]:
    return {
        *(label.commit for judged in labels.commits.values() for label in judged),
        *(label.commit for label in labels.dependencies),
    }


def check_labels(repository: Path, labels: Labels) -> list[str]:
    git = ["git", "--git-dir", str(repository)]
    problems: list[str] = []
    head = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
    if head.stdout.strip() != labels.pin:
        problems.append(f"{repository.name} is not at {labels.pin}")
    for commit in sorted(labelled_commits(labels)):
        found = subprocess.run(
            [*git, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}"],
            check=False,
            capture_output=True,
            text=True,
        )
        if found.returncode != 0:
            problems.append(f"{repository.name} has no single commit {commit}")
    return problems


def measure_repository(
    folder: Path, name: str, settings: AnalyserSettings | None = None
) -> dict[str, Any]:
    labels = REPOSITORIES[name]
    repository = folder / f"{name}.git"
    problems = check_labels(repository, labels)
    if problems:
        raise ValueError("; ".join(problems))
    work = folder / "work" / name
    options = IndexOptions(
        index_folder=work / "index",
        key_folder=work / "keys",
        settings_folder=work / "settings",
    )
    chosen = settings or AnalyserSettings()
    started = time.perf_counter()
    with open_updated(repository, options) as index:
        indexed = time.perf_counter() - started
        with index.read_view() as view:
            scores: list[Score] = []
            for detector in (*COMMIT_DETECTORS, *_OTHERS):
                begun = time.perf_counter()
                (detection,) = events(view, chosen, detectors=(detector,)).detections
                score = score_detection(detection, labels)
                score.seconds = time.perf_counter() - begun
                scores.append(score)
    return {
        "repository": name,
        "pin": labels.pin,
        "index_seconds": round(indexed, 3),
        "scores": [score.as_dict() for score in scores],
    }
