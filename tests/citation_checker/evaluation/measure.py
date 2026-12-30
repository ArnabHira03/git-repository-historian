from __future__ import annotations

import random
import re
import subprocess
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from typing import Any, Final
from unittest.mock import patch

from git_repository_historian.answerer.answer import answer
from git_repository_historian.answerer.models import (
    Answer,
    AnswerCommit,
    CitationResult,
    CitationStatus,
    Quote,
)
from git_repository_historian.answerer.settings import AnswererSettings
from git_repository_historian.citation_checker.check import check_citations
from git_repository_historian.llm.models import Reply
from git_repository_historian.redaction.models import MARKER
from git_repository_historian.retriever.retrieve import retrieve
from git_repository_historian.store.sync import IndexOptions
from tests.citation_checker.conftest import REASON_CHECK, with_commit, with_id

QUESTIONS: Final = (
    "Why does {} exist?",
    "How has {} evolved over time?",
    "When did {} change?",
    "Who owns {} and what changes together with it?",
)
SEED: Final = 7
_COMMIT: Final = re.compile(r"^commit (C\d+),", re.MULTILINE)
_SENTENCE: Final = re.compile(r"^(C\d+\.\d+) \|", re.MULTILINE)


class CitesEverything:
    def context(self) -> int:
        return 20_480

    def ask(self, instruction: str, text: str, schema: Mapping[str, Any]) -> Reply:
        labels = _COMMIT.findall(text)
        reply = {
            "facts": [{"text": f"Fact {label}.", "commits": [label]} for label in labels],
            "reasons": _SENTENCE.findall(text),
            "inferences": [{"text": "All of them.", "commits": labels}],
            "no_reason_found": False,
        }
        return Reply(reply, "everything", 1, 1, 0.0)


@dataclass
class Tally:
    repository: str
    index_seconds: float = 0.0
    questions: int = 0
    empty: int = 0
    commits: int = 0
    quotes: int = 0
    redacted: int = 0
    seconds: list[float] = field(default_factory=list)
    planted: Counter[str] = field(default_factory=Counter)
    caught: Counter[str] = field(default_factory=Counter)
    wrong: list[str] = field(default_factory=list)


def git(repository: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repository), *args], capture_output=True, check=True, timeout=60
    )
    return done.stdout.decode("utf-8", "replace")


def paths(repository: Path, count: int) -> list[str]:
    names = [
        name
        for name in git(repository, "ls-tree", "-r", "-z", "--name-only", "HEAD").split("\0")
        if re.fullmatch(r"[\w./-]+\.\w+", name)
    ]
    return random.Random(SEED).sample(sorted(names), min(count, len(names)))


def confirmed_by_git(repository: Path, checked: Answer) -> Iterator[str]:
    for commit in checked.commits:
        shown = git(
            repository, "show", "-s", "--no-show-signature", "--format=%ad%n%B",
            "--date=format:%Y-%m-%d", commit.sha,
        )  # fmt: skip
        day, message = shown.split("\n", 1)
        words = _words(message)
        if day != commit.date.isoformat():
            yield f"{commit.sha} date"
        subject = _words(message.strip().splitlines()[0]) if message.strip() else ""
        if MARKER not in commit.subject and _words(commit.subject) != subject:
            yield f"{commit.sha} subject"
        for quote in checked.reasons:
            visible = MARKER not in quote.text
            if quote.commit == commit.sha and visible and _words(quote.text) not in words:
                yield f"{commit.sha} quote {quote.number}"


def _words(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text).split())


Plant = tuple[str, Answer, Callable[[Answer], bool]]


def faults(repository: Path, given: Answer, tree: str, chosen: random.Random) -> Iterator[Plant]:
    commit = chosen.choice(given.commits)
    label = commit.label

    def commit_gone(sha: str) -> Callable[[Answer], bool]:
        return lambda found: (
            label not in {item.label for item in found.commits}
            and not any(
                sha in claim.commits
                for claim in (
                    *found.facts,
                    *found.inferences,
                    *(claim for section in found.sections for claim in section.statements),
                )
            )
            and all(quote.commit != sha for quote in found.reasons)
        )

    absent = f"{chosen.getrandbits(160):040x}"
    yield "missing commit", with_id(given, label, absent), commit_gone(absent)
    yield "not a commit", with_id(given, label, tree), commit_gone(tree)
    for days in (-1, 1):
        date = commit.date + timedelta(days=days)
        yield "altered date", with_commit(given, label, date=date), commit_gone(commit.sha)
    subject = _altered(commit.subject, chosen)
    yield "altered subject", with_commit(given, label, subject=subject), commit_gone(commit.sha)
    other = _different(given, commit, chosen)
    if other is not None:
        exchanged = with_commit(given, label, subject=other.subject, date=other.date)
        yield "another commit's subject", exchanged, commit_gone(commit.sha)
    if not given.reasons:
        return
    place = chosen.randrange(len(given.reasons))
    quote = given.reasons[place]
    texts = {(item.commit, item.number): item.text for item in given.reasons}

    def with_quote(changed: Quote) -> tuple[Answer, Callable[[Answer], bool]]:
        reasons = (*given.reasons[:place], changed, *given.reasons[place + 1 :])
        return replace(given, reasons=reasons), lambda found: changed not in found.reasons

    yield ("altered quote", *with_quote(replace(quote, text=_altered(quote.text, chosen))))
    following = (quote.commit, quote.number + 1)
    if texts.get(following) != quote.text:
        yield ("wrong sentence number", *with_quote(replace(quote, number=following[1])))
    elsewhere = [item.sha for item in given.commits if item.cited and item.sha != quote.commit]
    if elsewhere:
        moved = replace(quote, commit=chosen.choice(elsewhere))
        message = git(repository, "show", "-s", "--format=%B", moved.commit)
        if _words(quote.text) not in _words(message):
            changed, gone = with_quote(moved)
            yield "quote of another commit", changed, gone


def _altered(text: str, chosen: random.Random) -> str:
    if not text:
        return "x"
    place = chosen.randrange(len(text))
    return f"{text[:place]}{'y' if text[place] == 'x' else 'x'}{text[place + 1 :]}"


def _different(given: Answer, commit: AnswerCommit, chosen: random.Random) -> AnswerCommit | None:
    others = [
        item for item in given.commits if (item.subject, item.date) != (commit.subject, commit.date)
    ]
    return chosen.choice(others) if others else None


def measure(repository: Path, work: Path, files: int) -> Tally:
    found = Tally(repository.name.removesuffix(".git"))
    options = IndexOptions(
        index_folder=work / "index", key_folder=work / "keys", settings_folder=work / "settings"
    )
    chosen = random.Random(SEED)
    tree = git(repository, "rev-parse", "HEAD^{tree}").strip()
    begun = time.perf_counter()
    retrieve(repository, "Why does README.md exist?", options=options)
    found.index_seconds = time.perf_counter() - begun
    for path in paths(repository, files):
        for text in QUESTIONS:
            question = text.format(path)
            retrieval = retrieve(repository, question, options=options)
            with patch(REASON_CHECK, return_value=True):
                given = answer(retrieval, CitesEverything(), AnswererSettings())
            found.questions += 1
            if not given.commits:
                found.empty += 1
                continue
            begun = time.perf_counter()
            checked = check_citations(given, retrieval, repository, options)
            found.seconds.append(time.perf_counter() - begun)
            citations = checked.citations
            results = [item.result for item in (*citations.commits, *citations.quotes)]
            found.commits += len(citations.commits)
            found.quotes += len(citations.quotes)
            found.redacted += results.count(CitationResult.VERIFIED_WITH_REDACTIONS)
            kept = replace(checked, citations=given.citations, notes=given.notes) == given
            if citations.status is not CitationStatus.CHECKED or not kept:
                found.wrong.append(f"{question}: {citations.status}, {Counter(results)}")
            found.wrong.extend(
                f"{question}: Git differs, {item}" for item in confirmed_by_git(repository, checked)
            )
            for kind, altered, gone in faults(repository, given, tree, chosen):
                found.planted[kind] += 1
                if gone(check_citations(altered, retrieval, repository, options)):
                    found.caught[kind] += 1
                else:
                    found.wrong.append(f"{question}: {kind} not caught")
    return found
