from __future__ import annotations

import json
import re
import signal
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import FrameType
from typing import Any

from git_repository_historian.analysers.cochange import pairs, partners
from git_repository_historian.analysers.events import DETECTORS, events
from git_repository_historian.analysers.models import Events
from git_repository_historian.analysers.ownership import ownership
from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.models import PathKey
from git_repository_historian.store.sync import IndexOptions, open_updated

_STATUS = Path("/proc/self/status")


def _kilobytes(name: str) -> int:
    found = re.search(name + r":\s+(\d+)", _STATUS.read_text())
    assert found is not None
    return int(found[1])


def _measure(action: Callable[[], int]) -> dict[str, Any]:
    Path("/proc/self/clear_refs").write_text("5")
    base = _kilobytes("VmRSS")
    wall, cpu = time.perf_counter(), time.process_time()
    count = action()
    wall, cpu = time.perf_counter() - wall, time.process_time() - cpu
    return {
        "seconds": round(wall, 4),
        "cpu": round(cpu, 4),
        "peak_kb": _kilobytes("VmHWM") - base,
        "process_peak_kb": _kilobytes("VmHWM"),
        "rows": count,
    }


def _found(result: Events) -> int:
    return sum(detection.found for detection in result.detections)


def calls(
    view: ReadView, settings: AnalyserSettings, folder: str, whole: str, file: PathKey
) -> dict[str, Callable[[], int]]:
    return {
        "ownership_file": lambda: ownership(view, settings, path=file).people,
        "ownership_folder": lambda: ownership(view, settings, folder=folder).people,
        "ownership_whole": lambda: ownership(view, settings, folder=whole).people,
        "partners_file": lambda: partners(view, settings, path=file).found,
        "partners_folder": lambda: partners(view, settings, folder=folder).found,
        "partners_whole": lambda: partners(view, settings, folder=whole).found,
        "pairs_folder": lambda: pairs(view, settings, folder).found,
        "pairs_whole": lambda: pairs(view, settings, whole).found,
        "events_file": lambda: _found(events(view, settings, path=file)),
        "events_folder": lambda: _found(events(view, settings, folder=folder)),
        "events_whole": lambda: _found(events(view, settings)),
    }


def _add_commits(path: Path, count: int) -> None:
    stamp = int(time.time())
    parts: list[bytes] = []
    for number in range(count):
        text = f"added {number}\n".encode()
        parts.append(
            b"commit refs/heads/main\n"
            + b"committer Added <added@example.com> %d +0000\n" % (stamp + number)
            + b"data 5\nadded\n"
            + (b"from refs/heads/main^0\n" if number == 0 else b"")
            + b"M 100644 inline added/f%d.txt\ndata %d\n%s\n" % (number, len(text), text)
        )
    command = ["git", "-C", str(path), "fast-import", "--quiet"]
    subprocess.run(command, input=b"".join(parts), check=True)


def _database(folder: Path) -> Path:
    (database,) = (folder / "index").rglob("*.db")
    return database


def _wal(database: Path) -> int:
    wal = database.with_name(database.name + "-wal")
    return wal.stat().st_size if wal.exists() else 0


def _folds(database: Path) -> bool:
    connection = sqlite3.connect(database)
    try:
        busy, log, done = connection.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
    finally:
        connection.close()
    return bool(busy == 0 and log == done)


def _interrupt(_signal: int, _frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def _options(folder: Path) -> IndexOptions:
    return IndexOptions(
        index_folder=folder / "index",
        key_folder=folder / "keys",
        settings_folder=folder / "settings",
    )


def measure_calls(
    repository: Path, folder: Path, area: str, whole: str, file: str
) -> dict[str, Any]:
    settings = AnalyserSettings()
    options = _options(folder)
    begun = time.perf_counter()
    open_updated(repository, options).close()
    indexed = time.perf_counter() - begun
    results: dict[str, Any] = {"index_seconds": round(indexed, 3)}
    begun = time.perf_counter()
    with open_updated(repository, options) as index:
        results["open_seconds"] = round(time.perf_counter() - begun, 4)
        with index.read_view() as view:
            results["commits"] = view.counted().commits
            for name, action in calls(view, settings, area, whole, PathKey(file)).items():
                results[name] = _measure(action)
            detectors: dict[str, float] = {}
            for detector in DETECTORS:
                begun = time.perf_counter()
                events(view, settings, detectors=(detector,))
                detectors[detector.value] = round(time.perf_counter() - begun, 4)
            results["events_whole_by_detector"] = detectors
    return results


def measure_updates(repository: Path, folder: Path, area: str) -> dict[str, Any]:
    settings = AnalyserSettings()
    options = _options(folder)
    database = _database(folder)
    with open_updated(repository, options) as index:
        _add_commits(repository, 200)
        begun = time.perf_counter()
        open_updated(repository, options).close()
        quiet = round(time.perf_counter() - begun, 4)
        before = _wal(database)
        with index.read_view() as view:
            first = events(view, settings, folder=area)
            _add_commits(repository, 200)
            begun = time.perf_counter()
            open_updated(repository, options).close()
            during = round(time.perf_counter() - begun, 4)
            grown = _wal(database)
            second = events(view, settings, folder=area)
            held = _folds(database)
        released = _folds(database)
        after = _wal(database)

        outcomes: dict[str, bool] = {}
        try:
            with index.read_view() as view:
                events(view, settings)
                raise ValueError("stop")
        except ValueError:
            outcomes["error"] = _folds(database)
        previous = signal.signal(signal.SIGALRM, _interrupt)
        try:
            interrupted = False
            try:
                with index.read_view() as view:
                    signal.setitimer(signal.ITIMER_REAL, 0.05)
                    while True:
                        events(view, settings)
            except KeyboardInterrupt:
                interrupted = True
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
        finally:
            signal.signal(signal.SIGALRM, previous)
        outcomes["interrupt"] = interrupted and _folds(database)
        with index.read_view() as view:
            outcomes["usable_after"] = _found(events(view, settings, folder=area)) >= 0
    return {
        "update_seconds_quiet": quiet,
        "update_seconds_with_view": during,
        "wal_bytes": {"before": before, "grown": grown, "after": after},
        "view_kept_its_snapshot": first == second,
        "folds_while_held": held,
        "folds_after_close": released,
        "folds_after": outcomes,
    }


def main(argv: list[str]) -> None:
    repository, folder = Path(argv[0]), Path(argv[1])
    area, whole, file = argv[2], argv[3], argv[4]
    found = measure_calls(repository, folder, area, whole, file)
    if len(argv) > 5 and argv[5] == "updates":
        found["updates"] = measure_updates(repository, folder, area)
    print(json.dumps(found))


if __name__ == "__main__":
    main(sys.argv[1:])
