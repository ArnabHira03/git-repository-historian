from __future__ import annotations

import argparse
import subprocess
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path
from typing import Final

from tests.answerer.evaluation.question import Question
from tests.retriever.evaluation.question import Asked

SEALED: Final = ("click", "express", "fd", "logrus")
NO_REASON: Final = {"click": 2, "express": 3, "fd": 2, "logrus": 3}
EACH: Final = 10
MAXIMUM_COMMITS: Final = 8
MAXIMUM_FACTS: Final = 4
DEFAULT_FOLDER: Final = Path.home() / ".cache" / "git-repository-historian-evaluation"
RANKED: Final = frozenset({Asked.OWNERSHIP, Asked.CHANGES_TOGETHER})


def questions(name: str) -> tuple[Question, ...]:
    return tuple(import_module(f"tests.answerer.evaluation.sealed.{name}").QUESTIONS)


def pin(name: str) -> str:
    return str(import_module(f"tests.answerer.evaluation.sealed.{name}").PIN)


def clone(folder: Path, name: str) -> Path:
    places = (folder / f"{name}.git", folder / "versus" / f"{name}.git")
    return next((place for place in places if place.exists()), places[0])


def form_problems(name: str) -> Iterator[str]:
    found = questions(name)
    if [item.key for item in found] != [f"{name}-{number:02}" for number in range(1, EACH + 1)]:
        yield f"{name}: keys must be {name}-01 to {name}-{EACH}"
    if sum(item.no_reason for item in found) != NO_REASON[name]:
        yield f"{name}: {NO_REASON[name]} questions need no_reason"
    for item in found:
        for problem in _problems(item):
            yield f"{item.key}: {problem}"


def _problems(item: Question) -> Iterator[str]:
    explained = not RANKED.issuperset(item.asked)
    if not item.asked or not item.text.strip() or not item.note.strip():
        yield "asked, text and note are needed"
    if len(set(item.commits)) != len(item.commits) or len(item.commits) > MAXIMUM_COMMITS:
        yield f"commits must be at most {MAXIMUM_COMMITS}, without repeats"
    if explained and not item.commits:
        yield "commits are needed"
    if explained is not bool(item.facts) or len(item.facts) > MAXIMUM_FACTS:
        yield f"1 to {MAXIMUM_FACTS} facts are needed for why, when and evolution, else none"
    for fact in item.facts:
        if not fact.statement.strip() or not fact.commits:
            yield "a fact needs a statement and commits"
        if not set(fact.commits) <= set(item.commits):
            yield "a fact names a commit outside commits"
    if any(reason.commit not in item.commits for reason in item.reasons):
        yield "a reason names a commit outside commits"
    if item.no_reason and (item.reasons or Asked.WHY_EXISTS not in item.asked):
        yield "no_reason needs a why question without reasons"
    if (Asked.WHY_EXISTS in item.asked) and not (item.no_reason or item.reasons):
        yield "a why question needs reasons or no_reason"
    if bool(item.leaders) is RANKED.isdisjoint(item.asked):
        yield "leaders are needed exactly for ownership and co-change"
    if (item.basis is not None) is not (Asked.OWNERSHIP in item.asked):
        yield "basis is needed exactly for ownership"


def git_problems(name: str, repository: Path) -> Iterator[str]:
    kept = set(_git(repository, "rev-list", "--no-merges", pin(name)).split())
    touched = _git(repository, "log", "--format=", "--name-only", "--no-renames", pin(name))
    paths = set(touched.splitlines())
    for item in questions(name):
        for commit in item.commits:
            if commit not in kept:
                yield f"{item.key}: {commit[:10]} is not a non-merge commit reachable from the pin"
        for target in item.targets:
            known = any(path.startswith(target) for path in paths)
            if not (known if target.endswith("/") else target in paths):
                yield f"{item.key}: a target was never in the history"
        for reason in item.reasons:
            message = _git(repository, "show", "-s", "--format=%B", reason.commit)
            if " ".join(reason.text.split()) not in " ".join(message.split()):
                yield f"{item.key}: a reason is not in the message of {reason.commit[:10]}"


def _git(repository: Path, *arguments: str) -> str:
    done = subprocess.run(
        ("git", "-C", str(repository), *arguments), check=True, capture_output=True
    )
    return done.stdout.decode("utf-8", "replace")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m tests.answerer.evaluation.check")
    parser.add_argument("names", nargs="*", default=list(SEALED))
    parser.add_argument("--folder", type=Path, default=DEFAULT_FOLDER)
    chosen = parser.parse_args()
    failed = False
    for name in chosen.names:
        found = [*form_problems(name), *git_problems(name, clone(chosen.folder, name))]
        failed = failed or bool(found)
        print("\n".join(found) or f"{name}: ok")
    raise SystemExit(failed)


if __name__ == "__main__":
    main()
