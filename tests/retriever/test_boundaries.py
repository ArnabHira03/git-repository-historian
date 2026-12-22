from __future__ import annotations

import ast
from pathlib import Path

from tests.analysers.test_boundaries import (
    FORBIDDEN_NAMES,
    PACKAGE,
    READER,
    SQL,
    STORE,
    WRAPPER,
    imports,
    inside,
    package_of,
)
from tests.redaction.test_enforcement import names_used

RETRIEVER = PACKAGE / "retriever"
READS_GIT = "patches.py"
OPENS_INDEX = "retrieve.py"
OPENING = {"open_updated", "HistoryIndex", "refresh", "delete_index", "read_status"}
SHARED_STORE = {f"{STORE}.aggregates", f"{STORE}.models", f"{STORE}.search"}
SYNC = {
    READS_GIT: {"IndexOptions"},
    OPENS_INDEX: {"IndexOptions", "Progress", "open_updated"},
}


def sources() -> dict[str, Path]:
    found = {path.relative_to(RETRIEVER).as_posix(): path for path in RETRIEVER.rglob("*.py")}
    assert {READS_GIT, OPENS_INDEX, "signals.py"} <= set(found)
    return found


def violations(name: str, source: str, package: list[str]) -> list[str]:
    problems: list[str] = []
    for module, imported in imports(source, package):
        full = module if imported is None else f"{module}.{imported}"
        if any(inside(item, banned) for item in (module, full) for banned in (READER, WRAPPER)):
            if name != READS_GIT:
                problems.append(full)
        elif inside(full, "sqlite3"):
            problems.append(full)
        elif inside(module, STORE):
            allowed = (
                module in SHARED_STORE
                or full in SHARED_STORE
                or (module == f"{STORE}.sync" and imported in SYNC.get(name, set()))
            )
            if not allowed:
                problems.append(full)
    return problems


def test_only_two_modules_reach_git_or_the_index() -> None:
    problems = {
        name: found
        for name, path in sources().items()
        if (found := violations(name, path.read_text(encoding="utf-8"), package_of(path)))
    }
    assert problems == {}


def test_only_patches_uses_the_reader() -> None:
    users = {name for name, path in sources().items() if names_used(path) & FORBIDDEN_NAMES}
    assert users == {READS_GIT}
    assert names_used(RETRIEVER / READS_GIT) & FORBIDDEN_NAMES == {"RedactingReader"}


def test_only_retrieve_opens_the_index() -> None:
    users = {name for name, path in sources().items() if names_used(path) & OPENING}
    assert users == {OPENS_INDEX}


def test_the_retriever_contains_no_sql() -> None:
    found = {
        name
        for name, path in sources().items()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and SQL.search(node.value)
    }
    assert found == set()


def test_the_scan_finds_forbidden_imports() -> None:
    bad = """
import sqlite3
from ..reader.errors import FailureClass
from ..redaction.wrapper import RedactingReader
from ..store.sync import IndexOptions, open_updated
from ..store.queries import HistoryIndex
from ..store.models import PathKey
from ..store import database
"""
    package = ["git_repository_historian", "retriever"]
    git = [f"{READER}.errors.FailureClass", f"{WRAPPER}.RedactingReader"]
    store = [f"{STORE}.queries.HistoryIndex", f"{STORE}.database"]
    options, opening = f"{STORE}.sync.IndexOptions", f"{STORE}.sync.open_updated"
    assert violations("signals.py", bad, package) == ["sqlite3", *git, options, opening, *store]
    assert violations(READS_GIT, bad, package) == ["sqlite3", opening, *store]
    assert violations(OPENS_INDEX, bad, package) == ["sqlite3", *git, *store]
