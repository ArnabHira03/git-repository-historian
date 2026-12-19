from __future__ import annotations

import statistics
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from git_repository_historian.reader.local import LocalGitReader
from git_repository_historian.redaction.engine import PIECE_RULES, WHOLE_TEXT_RULES
from git_repository_historian.redaction.instructions import has_instructions
from git_repository_historian.redaction.wrapper import RedactingReader
from tests.conftest import isolated_git_env
from tests.test_scale import generate

COMMITS = 20_000
PATCH_COMMITS = 400
ROUNDS = 7


def _open(repository: Path, folder: Path) -> RedactingReader:
    return RedactingReader(
        repository, key_folder=folder / "keys", settings_folder=folder / "settings"
    )


def _read_raw(repository: Path) -> int:
    reader = LocalGitReader(repository)
    with reader.commits(reader.snapshot()) as stream:
        return sum(1 for _ in stream)


def _read_redacted(repository: Path, folder: Path) -> int:
    reader = _open(repository, folder)
    with reader.commits(reader.snapshot()) as stream:
        return sum(1 for _ in stream)


def _shas(repository: Path, count: int) -> list[str]:
    reader = LocalGitReader(repository)
    with reader.commits(reader.snapshot()) as stream:
        found = [commit.sha for commit in stream]
    return found[:: max(1, len(found) // count)][:count]


def _patch_raw(repository: Path, shas: list[str]) -> int:
    reader = LocalGitReader(repository)
    snapshot = reader.snapshot()
    results = (reader.patch(snapshot, sha) for sha in shas)
    return sum(len(hunk.lines) for done in results for file in done.files for hunk in file.hunks)


def _patch_redacted(repository: Path, folder: Path, shas: list[str]) -> int:
    reader = _open(repository, folder)
    snapshot = reader.snapshot()
    lines = 0
    for sha in shas:
        done = reader.patch(snapshot, sha)
        assert not hasattr(done, "reason")
        lines += sum(len(hunk.lines) for file in done.files for hunk in file.hunks)
    return lines


def _timed(action: Callable[[], int]) -> tuple[float, int]:
    started = time.perf_counter()
    count = action()
    return time.perf_counter() - started, count


def compare(raw: Callable[[], int], redacted: Callable[[], int]) -> dict[str, Any]:
    raw()
    redacted()
    first: list[float] = []
    second: list[float] = []
    count = 0
    for number in range(ROUNDS):
        pair = [(first, raw), (second, redacted)]
        for times, action in pair if number % 2 == 0 else reversed(pair):
            seconds, count = _timed(action)
            times.append(seconds)
    added = [after / before - 1 for before, after in zip(first, second, strict=True)]
    return {
        "items": count,
        "raw_seconds": round(statistics.median(first), 3),
        "redacted_seconds": round(statistics.median(second), 3),
        "added": round(statistics.median(added), 3),
        "added_range": [round(min(added), 3), round(max(added), 3)],
    }


def time_rules(repository: Path) -> dict[str, float]:
    reader = LocalGitReader(repository)
    with reader.commits(reader.snapshot()) as stream:
        messages = [commit.message.text for commit in stream]
    found: dict[str, float] = {}
    for rule in (*WHOLE_TEXT_RULES, *PIECE_RULES):
        started = time.perf_counter()
        for text in messages:
            for _ in rule.find(text):
                pass
        found[rule.name] = round(time.perf_counter() - started, 4)
    started = time.perf_counter()
    for text in messages:
        has_instructions(text)
    found["instructions"] = round(time.perf_counter() - started, 4)
    return dict(sorted(found.items(), key=lambda item: -item[1]))


def measure_speed(history: Path | None, real: str) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        made = folder / "repo"
        generate(made, COMMITS, isolated_git_env(folder / "home"))
        report: dict[str, Any] = {
            "generated commits": compare(
                lambda: _read_raw(made), lambda: _read_redacted(made, folder)
            )
        }
        if history is not None:
            repository = history / f"{real}.git"
            report["real commits"] = compare(
                lambda: _read_raw(repository), lambda: _read_redacted(repository, folder)
            )
            shas = _shas(repository, PATCH_COMMITS)
            report["real patch lines"] = compare(
                lambda: _patch_raw(repository, shas),
                lambda: _patch_redacted(repository, folder, shas),
            )
            report["seconds per rule, real messages"] = time_rules(repository)
        return report
