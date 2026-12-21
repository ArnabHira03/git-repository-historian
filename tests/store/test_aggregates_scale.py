from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.test_scale import Recorder, build, report

pytestmark = pytest.mark.slow

MEASURE = """
import json, re, sqlite3, subprocess, sys, time
from pathlib import Path
from git_repository_historian.store.models import PathKey, Selection, Visibility
from git_repository_historian.store.sync import IndexOptions, open_updated

path, folder = Path(sys.argv[1]), Path(sys.argv[2])
options = IndexOptions(
    key_folder=folder / "keys", settings_folder=folder / "settings", index_folder=folder / "indexes"
)
status = Path("/proc/self/status")

def kilobytes(name):
    return int(re.search(name + r":\\s+(\\d+)", status.read_text())[1])

def measure(action):
    Path("/proc/self/clear_refs").write_text("5")
    base = kilobytes("VmRSS")
    wall, cpu = time.perf_counter(), time.process_time()
    count = action()
    wall, cpu = time.perf_counter() - wall, time.process_time() - cpu
    return {
        "seconds": round(wall, 4),
        "cpu": round(cpu, 4),
        "peak_kb": kilobytes("VmHWM") - base,
        "rows": count,
    }

def consumed(stream):
    return sum(1 for _ in stream)

def add_commits(count):
    stamp = int(time.time())
    parts = []
    for number in range(count):
        text = f"added {number}\\n".encode()
        parts.append(
            b"commit refs/heads/main\\n"
            + b"committer Added <added@example.com> %d +0000\\n" % (stamp + number)
            + b"data 5\\nadded\\n"
            + (b"from refs/heads/main^0\\n" if number == 0 else b"")
            + b"M 100644 inline added/f%d.txt\\ndata %d\\n%s\\n" % (number, len(text), text)
        )
    command = ["git", "-C", str(path), "fast-import", "--quiet"]
    subprocess.run(command, input=b"".join(parts), check=True)

def wal_size():
    [database] = (folder / "indexes").rglob("*.db")
    wal = database.with_name(database.name + "-wal")
    return database, (wal.stat().st_size if wal.exists() else 0)

def folds(database):
    connection = sqlite3.connect(database)
    try:
        busy, log, done = connection.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
    finally:
        connection.close()
    return busy == 0 and log == done

def timed_update():
    begin = time.perf_counter()
    open_updated(path, options).close()
    return round(time.perf_counter() - begin, 4)

open_updated(path, options).close()
results = {}
area = Selection(folders=frozenset({"src/d0"}))
every = Selection(visibility=frozenset(Visibility), merges=True)
with open_updated(path, options) as index:
    with index.read_view() as view:
        results["paths"] = measure(lambda: len(view.paths()))
        sample = [key for key in view.paths() if key.text and key.text.startswith("src/d0/")][:10]
        operations = {
            "people": lambda: len(view.people()),
            "newest": lambda: int(view.newest_author_seconds() is not None),
            "stream_whole": lambda: consumed(view.commit_changes()),
            "stream_every": lambda: consumed(view.commit_changes(every)),
            "stream_folder": lambda: consumed(view.commit_changes(area)),
            "sizes_whole": lambda: len(view.commit_sizes()),
            "sizes_folder": lambda: len(view.commit_sizes(area)),
            "area_whole": lambda: len(view.area_commits()),
            "area_folder": lambda: len(view.area_commits(area)),
            "area_file": lambda: len(view.area_commits(Selection(paths=frozenset(sample[:1])))),
            "counted_whole": lambda: view.counted().commits,
            "counted_folder": lambda: view.counted(area).commits,
            "references": lambda: len(view.references()),
            "tags": lambda: len(view.tags()),
            "lineage": lambda: consumed(view.path_lineage(sample)),
        }
        for name, action in operations.items():
            results[name] = measure(action)
        counted = view.counted()
        whole_commits = counted.commits
        merges = counted.left_out
    add_commits(200)
    quiet = timed_update()
    database, before = wal_size()
    with index.read_view() as view:
        seen = (view.newest_author_seconds(), len(view.commit_sizes()))
        add_commits(200)
        during = timed_update()
        _, grown = wal_size()
        add_commits(200)
        during_again = timed_update()
        _, grown_again = wal_size()
        held = folds(database)
        still = (view.newest_author_seconds(), len(view.commit_sizes()))
    released = folds(database)
    _, after = wal_size()

    outcomes = {}
    for failure in (ValueError("stop"), KeyboardInterrupt()):
        try:
            with index.read_view() as view:
                consumed(view.commit_changes(area))
                raise failure
        except BaseException as caught:
            if caught is not failure:
                raise
        outcomes[type(failure).__name__] = folds(database)
    abandoned = index.read_view()
    abandoned.__enter__()
    abandoned.__exit__(GeneratorExit, GeneratorExit(), None)
    outcomes["abandoned"] = folds(database)

with open_updated(path, options) as index:
    after_updates = index.state().coverage.commits

print(json.dumps({
    "operations": results,
    "whole_commits": whole_commits,
    "left_out": {reason.value: count for reason, count in merges.items()},
    "update_seconds_quiet": quiet,
    "update_seconds_with_view": [during, during_again],
    "wal_bytes": {"before": before, "grown": grown, "grown_again": grown_again, "after": after},
    "view_kept_its_snapshot": seen == still,
    "commits_after_updates": after_updates,
    "folds_while_held": held,
    "folds_after_close": released,
    "folds_after": outcomes,
}))
"""


def measure(path: Path, folder: Path, env: dict[str, str]) -> dict[str, Any]:
    command = [sys.executable, "-c", MEASURE, str(path), str(folder)]
    done = subprocess.run(
        command, capture_output=True, text=True, check=False, env=os.environ | env
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


@pytest.mark.skipif(sys.platform != "linux", reason="peak memory is read from /proc")
def test_store_operation_baseline(
    tmp_path_factory: pytest.TempPathFactory, tmp_path: Path, record_property: Recorder
) -> None:
    large = build(tmp_path_factory, 20_000)
    found = measure(large.path, tmp_path / "index", large.env)
    for name, value in found.items():
        report(record_property, f"aggregates_{name}", value)
    operations = found["operations"]
    assert found["whole_commits"] == operations["sizes_whole"]["rows"]
    assert operations["stream_every"]["rows"] == 20_000
    assert operations["counted_folder"]["rows"] == operations["sizes_folder"]["rows"]
    assert found["whole_commits"] + found["left_out"]["merge"] == 20_000
    assert found["commits_after_updates"] == 20_600
    assert found["view_kept_its_snapshot"]
    assert found["folds_after_close"]
    assert all(found["folds_after"].values())
