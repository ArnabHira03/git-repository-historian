from __future__ import annotations

from pathlib import Path

import pytest

from tests.analysers.test_boundaries import (
    FORBIDDEN_NAMES,
    PACKAGE,
    ROOT,
    STORE,
    imports,
    inside,
    package_of,
)
from tests.redaction.test_enforcement import names_used
from tests.retriever.test_boundaries import OPENING

ANSWERER = f"{ROOT}.answerer"
LLM = f"{ROOT}.llm"
RETRIEVER = f"{ROOT}.retriever"
ALLOWED = {
    "answerer": {
        ANSWERER,
        f"{LLM}.errors",
        f"{LLM}.models",
        f"{ROOT}.analysers.cochange",
        f"{ROOT}.analysers.models",
        f"{ROOT}.models",
        f"{ROOT}.redaction.models",
        f"{ROOT}.redaction.settings",
        f"{RETRIEVER}.models",
        f"{RETRIEVER}.requirements",
        f"{ROOT}.settings_file",
        f"{STORE}.models",
        f"{ROOT}.wording",
    },
    "llm": {LLM},
}
OUTSIDE = {"openai", "rich", "sqlite3", "subprocess", "typer"}
ENTRY_POINTS = {*FORBIDDEN_NAMES, *OPENING, "open_patches", "retrieve"}


def sources(folder: str) -> dict[str, Path]:
    found = {path.name: path for path in (PACKAGE / folder).rglob("*.py")}
    assert {"models.py", "errors.py"} <= set(found)
    return found


def violations(source: str, folder: str, package: list[str]) -> list[str]:
    problems: list[str] = []
    for module, name in imports(source, package):
        full = module if name is None else f"{module}.{name}"
        if inside(full, ROOT):
            if not any(inside(full, allowed) for allowed in ALLOWED[folder]):
                problems.append(full)
        elif any(inside(full, banned) for banned in OUTSIDE):
            problems.append(full)
    return problems


def test_the_answerer_only_uses_finished_results() -> None:
    problems = {
        name: found
        for name, path in sources("answerer").items()
        if (found := violations(path.read_text(encoding="utf-8"), "answerer", package_of(path)))
    }
    assert problems == {}


def test_only_the_client_uses_the_network_library() -> None:
    problems = {
        name: {item.partition(".")[0] for item in found}
        for name, path in sources("llm").items()
        if (found := violations(path.read_text(encoding="utf-8"), "llm", package_of(path)))
    }
    assert problems == {"ollama.py": {"openai"}}


@pytest.mark.parametrize("folder", sorted(ALLOWED))
def test_no_entry_point_to_git_or_the_index_is_named(folder: str) -> None:
    used = {name: names_used(path) & ENTRY_POINTS for name, path in sources(folder).items()}
    assert not any(used.values()), used


def test_the_scan_finds_forbidden_imports() -> None:
    bad = """
import sqlite3
import openai
from ..reader.local import LocalGitReader
from ..redaction.wrapper import RedactingReader
from ..retriever.retrieve import retrieve
from ..retriever import patches
from ..retriever.models import Retrieval
from ..store.sync import open_updated
from ..store.models import PathKey
from ..llm import ollama
from .models import Answer
"""
    assert violations(bad, "answerer", [ROOT, "answerer"]) == [
        "sqlite3",
        "openai",
        f"{ROOT}.reader.local.LocalGitReader",
        f"{ROOT}.redaction.wrapper.RedactingReader",
        f"{RETRIEVER}.retrieve.retrieve",
        f"{RETRIEVER}.patches",
        f"{STORE}.sync.open_updated",
        f"{LLM}.ollama",
    ]
