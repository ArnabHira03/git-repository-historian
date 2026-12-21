from __future__ import annotations

import ast
import re
from pathlib import Path

from tests.redaction.test_enforcement import PACKAGE, names_used

ANALYSERS = PACKAGE / "analysers"
ROOT = "git_repository_historian"
STORE = f"{ROOT}.store"
READER = f"{ROOT}.reader"
WRAPPER = f"{ROOT}.redaction.wrapper"
ALLOWED_STORE = {f"{STORE}.aggregates", f"{STORE}.models"}
FORBIDDEN_NAMES = {"RedactingReader", "LocalGitReader", "OpenedRepository"}
SQL = re.compile(r"\b(SELECT|INSERT|UPDATE|DELETE)\b\s")


def package_of(path: Path) -> list[str]:
    parts = [ROOT, *path.relative_to(PACKAGE).with_suffix("").parts]
    return parts[:-1]


def imports(source: str, package: list[str]) -> list[tuple[str, str | None]]:
    found: list[tuple[str, str | None]] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.extend((alias.name, None) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            module = ".".join([*base, *([node.module] if node.module else [])])
            found.extend((module, alias.name) for alias in node.names)
    return found


def inside(module: str, parent: str) -> bool:
    return module == parent or module.startswith(f"{parent}.")


def violations(source: str, package: list[str]) -> list[str]:
    problems: list[str] = []
    for module, name in imports(source, package):
        full = module if name is None else f"{module}.{name}"
        if any(inside(item, banned) for item in (module, full) for banned in (READER, WRAPPER)):
            problems.append(full)
        elif name is None:
            if inside(module, STORE) and module not in ALLOWED_STORE:
                problems.append(full)
        elif module == STORE:
            if full not in ALLOWED_STORE:
                problems.append(full)
        elif inside(module, STORE):
            allowed = module in ALLOWED_STORE or (
                module == f"{STORE}.queries" and name == "HistoryIndex"
            )
            if not allowed:
                problems.append(full)
    return problems


def sources() -> list[Path]:
    found = sorted(ANALYSERS.rglob("*.py"))
    assert found
    return found


def test_analysers_reach_only_allowed_modules() -> None:
    problems = {
        path.relative_to(PACKAGE).as_posix(): found
        for path in sources()
        if (found := violations(path.read_text(encoding="utf-8"), package_of(path)))
    }
    assert problems == {}


def test_analysers_never_name_the_reader() -> None:
    users = {
        path.relative_to(PACKAGE).as_posix(): sorted(names_used(path) & FORBIDDEN_NAMES)
        for path in sources()
        if names_used(path) & FORBIDDEN_NAMES
    }
    assert users == {}


def test_analysers_contain_no_sql() -> None:
    found = {
        path.relative_to(PACKAGE).as_posix()
        for path in sources()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and SQL.search(node.value)
    }
    assert found == set()


def test_the_scan_finds_forbidden_imports() -> None:
    package = [ROOT, "analysers"]
    bad = """
import git_repository_historian.reader.local
from git_repository_historian.redaction import wrapper
from git_repository_historian.store import database
from ..store.sync import refresh
from git_repository_historian.store.queries import open_updated


def later() -> None:
    from ..reader import LocalGitReader
    import git_repository_historian.store
"""
    assert violations(bad, package) == [
        f"{READER}.local",
        WRAPPER,
        f"{STORE}.database",
        f"{STORE}.sync.refresh",
        f"{STORE}.queries.open_updated",
        f"{READER}.LocalGitReader",
        STORE,
    ]


def test_the_scan_allows_the_store_surface() -> None:
    good = """
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.models import Stamp
from git_repository_historian.store.queries import HistoryIndex
from git_repository_historian.store import models
from ..store import aggregates
import git_repository_historian.store.models
from . import models as local
from .models import Evidence
"""
    assert violations(good, [ROOT, "analysers"]) == []
