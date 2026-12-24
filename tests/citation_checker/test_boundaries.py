from __future__ import annotations

from pathlib import Path

import pytest

from tests.analysers.test_boundaries import (
    FORBIDDEN_NAMES,
    PACKAGE,
    READER,
    ROOT,
    STORE,
    WRAPPER,
    imports,
    inside,
    package_of,
)
from tests.redaction.test_enforcement import names_used
from tests.retriever.test_boundaries import OPENING

CHECKER = PACKAGE / "citation_checker"
READS_GIT = "source.py"
OPTIONS = f"{STORE}.sync.IndexOptions"
ALLOWED = {
    f"{ROOT}.answerer",
    f"{ROOT}.citation_checker",
    f"{ROOT}.models",
    f"{ROOT}.redaction.errors",
    f"{ROOT}.redaction.models",
    f"{ROOT}.retriever.models",
    OPTIONS,
}
OUTSIDE = {"openai", "rich", "sqlite3", "subprocess", "typer"}


def sources() -> dict[str, Path]:
    found = {path.name: path for path in CHECKER.rglob("*.py")}
    assert {READS_GIT, "compare.py", "remove.py", "check.py"} <= set(found)
    return found


def violations(name: str, source: str, package: list[str]) -> list[str]:
    allowed = ALLOWED | ({f"{WRAPPER}.RedactingReader"} if name == READS_GIT else set())
    problems: list[str] = []
    for module, imported in imports(source, package):
        full = module if imported is None else f"{module}.{imported}"
        if inside(full, ROOT):
            if not any(inside(full, item) for item in allowed):
                problems.append(full)
        elif any(inside(full, banned) for banned in OUTSIDE):
            problems.append(full)
    return problems


def test_the_checker_reaches_only_allowed_modules() -> None:
    problems = {
        name: found
        for name, path in sources().items()
        if (found := violations(name, path.read_text(encoding="utf-8"), package_of(path)))
    }
    assert problems == {}


def test_only_the_source_reaches_git() -> None:
    users = {name for name, path in sources().items() if names_used(path) & FORBIDDEN_NAMES}
    assert users == {READS_GIT}
    assert names_used(CHECKER / READS_GIT) & FORBIDDEN_NAMES == {"RedactingReader"}


def test_the_checker_never_opens_the_index() -> None:
    used = {name: names_used(path) & OPENING for name, path in sources().items()}
    assert not any(used.values()), used


def test_the_answerer_does_not_know_the_checker() -> None:
    for path in (PACKAGE / "answerer").rglob("*.py"):
        assert "citation_checker" not in path.read_text(encoding="utf-8"), path


@pytest.mark.parametrize("name", [READS_GIT, "check.py"])
def test_the_scan_finds_forbidden_imports(name: str) -> None:
    bad = """
import sqlite3
from ..reader.local import LocalGitReader
from ..redaction.wrapper import RedactingReader
from ..store.sync import IndexOptions, open_updated
from ..llm import ollama
from ..answerer.models import Answer
"""
    git = [] if name == READS_GIT else [f"{WRAPPER}.RedactingReader"]
    assert violations(name, bad, [ROOT, "citation_checker"]) == [
        "sqlite3",
        f"{READER}.local.LocalGitReader",
        *git,
        f"{STORE}.sync.open_updated",
        f"{ROOT}.llm.ollama",
    ]
