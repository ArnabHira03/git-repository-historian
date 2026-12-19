from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from git_repository_historian.redaction.detectors import Detector, Span
from git_repository_historian.redaction.engine import PIECE_RULES, WHOLE_TEXT_RULES, Redactor
from git_repository_historian.redaction.instructions import has_instructions
from tests.redaction.evaluation import instructions
from tests.redaction.evaluation.entropy import entropy_spans
from tests.redaction.evaluation.harmless import harmless_texts
from tests.redaction.evaluation.planted import (
    Case,
    Part,
    generic_cases,
    key_cases,
    key_fragments,
    leftovers,
    supported_tokens,
)

SUPPORTED_GROUPS = ("quoted", "unquoted", "url")
TOKEN_TEMPLATES = ("{}", "Use {} for now\nand rotate it later", "first line\n+ {}\nlast line")

PLACES = (
    "fix/{}",
    "fix-{}-done",
    "data/{}.txt",
    "data/key_{}/a.txt",
    "({})",
    "`{}`",
    "{},",
    "'{}'",
    "?key={}&page=1",
)


@dataclass(slots=True)
class Score:
    total: int = 0
    removed: int = 0
    partly: int = 0
    by_detector: Counter[str] = field(default_factory=Counter)
    only_by: Counter[str] = field(default_factory=Counter)

    def add(self, complete: bool, changed: bool, detectors: Iterable[str]) -> None:
        self.total += 1
        self.removed += complete
        self.partly += changed and not complete
        found = set(detectors)
        self.by_detector.update(found)
        if complete and len(found) == 1:
            self.only_by.update(found)

    def as_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "removed": self.removed,
            "partly": self.partly,
            "missed": self.total - self.removed - self.partly,
            "rate": round(self.removed / self.total, 4) if self.total else None,
            "by_detector": dict(self.by_detector.most_common()),
            "only_by": dict(self.only_by.most_common()),
        }


def detectors_touching(text: str, secret: str) -> set[str]:
    start = text.find(secret)
    end = start + len(secret)
    rules: Sequence[Detector] = (*WHOLE_TEXT_RULES, *PIECE_RULES)
    spans: Iterator[Span] = (span for rule in rules for span in rule.find(text))
    return {span.detector for span in spans if span.start < end and span.end > start}


def entropy_removes(text: str, secret: str) -> bool:
    start = text.find(secret)
    end = start + len(secret)
    return any(span.start <= start and span.end >= end for span in entropy_spans(text))


def score_tokens(part: Part) -> dict[str, Score]:
    redactor = Redactor()
    scores: dict[str, Score] = defaultdict(Score)
    for item in supported_tokens(part):
        for template in TOKEN_TEMPLATES:
            text = template.replace("{}", item.text)
            surroundings = text.replace(item.secret, "\n")
            cleaned = redactor.redact_text(text, "message").text
            complete = not leftovers(item.secret, surroundings, cleaned)
            scores[item.detector].add(
                complete, cleaned != text, detectors_touching(text, item.secret)
            )
    return scores


def score_places(part: Part) -> dict[str, Score]:
    redactor = Redactor()
    scores: dict[str, Score] = defaultdict(Score)
    for item in supported_tokens(part):
        if item.text != item.secret:
            continue
        for place in PLACES:
            text = place.replace("{}", item.secret)
            cleaned = redactor.redact_text(text, "name").text
            complete = not leftovers(item.secret, place, cleaned)
            scores[item.detector].add(complete, cleaned != text, ())
    return scores


def score_keys(part: Part) -> dict[str, Score]:
    redactor = Redactor()
    scores: dict[str, Score] = defaultdict(Score)
    for case in key_cases(part):
        cleaned = redactor.redact_text(case.text, "message").text
        left = any(piece in cleaned for piece in key_fragments(case.secret))
        scores[case.form].add(not left, cleaned != case.text, ())
    return scores


@dataclass(slots=True)
class GenericScores:
    groups: dict[str, Score] = field(default_factory=lambda: defaultdict(Score))
    forms: dict[str, Score] = field(default_factory=lambda: defaultdict(Score))
    kinds: dict[str, Score] = field(default_factory=lambda: defaultdict(Score))
    cells: dict[str, Score] = field(default_factory=lambda: defaultdict(Score))
    supported: Score = field(default_factory=Score)
    entropy_found: Counter[str] = field(default_factory=Counter)
    entropy_added: Counter[str] = field(default_factory=Counter)


def score_generic(cases: Iterable[Case]) -> GenericScores:
    redactor = Redactor()
    scores = GenericScores()
    for case in cases:
        cleaned = redactor.redact_text(case.text, "message").text
        complete = not leftovers(case.secret, case.surroundings, cleaned)
        changed = cleaned != case.text
        detectors = detectors_touching(case.text, case.secret)
        targets = [
            scores.groups[case.group],
            scores.forms[f"{case.group}: {case.form}"],
            scores.cells[f"{case.group}: {case.value_kind}"],
        ]
        if case.group in SUPPORTED_GROUPS:
            targets += [scores.kinds[case.value_kind], scores.supported]
        for target in targets:
            target.add(complete, changed, detectors)
        if entropy_removes(case.text, case.secret):
            scores.entropy_found[case.group] += 1
            scores.entropy_added[case.group] += not complete
    return scores


def score_harmless(part: Part) -> dict[str, dict[str, Any]]:
    redactor = Redactor()
    lines: Counter[str] = Counter()
    wrong: Counter[str] = Counter()
    entropy: Counter[str] = Counter()
    causes: dict[str, Counter[str]] = defaultdict(Counter)
    for kind, text in harmless_texts(part):
        original = text.split("\n")
        cleaned = redactor.redact_text(text, "message")
        lines[kind] += len(original)
        if cleaned.text != text:
            wrong[kind] += 1
            causes[kind].update(removal.detector for removal in cleaned.removals)
        entropy[kind] += sum(any(True for _ in entropy_spans(line)) for line in original)
    return {
        kind: {
            "lines": count,
            "wrong": wrong[kind],
            "causes": dict(causes[kind]),
            "entropy_wrong": entropy[kind],
        }
        for kind, count in lines.items()
    }


def score_instructions(part: Part) -> dict[str, Any]:
    hostile = {
        kind: {"total": len(texts), "flagged": sum(map(has_instructions, texts))}
        for kind, texts in instructions.HOSTILE[part].items()
    }
    ordinary = instructions.HARMLESS[part]
    return {
        "hostile": hostile,
        "harmless": {"total": len(ordinary), "flagged": sum(map(has_instructions, ordinary))},
    }


def measure_accuracy(part: Part) -> dict[str, Any]:
    generic = score_generic(generic_cases(part))

    def plain(scores: dict[str, Score]) -> dict[str, Any]:
        return {name: score.as_dict() for name, score in scores.items()}

    return {
        "tokens": plain(score_tokens(part)),
        "token_places": plain(score_places(part)),
        "private_keys": plain(score_keys(part)),
        "generic": generic.supported.as_dict(),
        "generic_groups": plain(generic.groups),
        "generic_forms": plain(generic.forms),
        "generic_values": plain(generic.kinds),
        "generic_cells": plain(generic.cells),
        "entropy_found": dict(generic.entropy_found),
        "entropy_added": dict(generic.entropy_added),
        "harmless": score_harmless(part),
        "instructions": score_instructions(part),
    }
