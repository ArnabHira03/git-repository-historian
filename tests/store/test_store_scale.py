from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.test_scale import Built, Recorder, build, git, report

pytestmark = pytest.mark.slow

MEASURE = """
import json, re, sys, time
from pathlib import Path
from git_repository_historian.store.models import CodeStatus, Stage
from git_repository_historian.store.sync import IndexOptions, open_updated, read_status

path, folder = Path(sys.argv[1]), Path(sys.argv[2])
options = IndexOptions(
    key_folder=folder / "keys", settings_folder=folder / "settings", index_folder=folder / "indexes"
)
ready = []

def progress(stage, done, total):
    if stage is Stage.CODE and not ready:
        ready.append(time.perf_counter() - start)

def fastest(action):
    times = []
    for _ in range(5):
        begin = time.perf_counter()
        action()
        times.append(time.perf_counter() - begin)
    return min(times)

start = time.perf_counter()
with open_updated(path, options, progress=progress) as index:
    seconds = time.perf_counter() - start
    state = index.state()
    peak = int(re.search(r"VmHWM:\\s+(\\d+)", Path("/proc/self/status").read_text())[1])
    searches = {
        "code": fastest(lambda: index.search_code("line")),
        "phrase": fastest(lambda: index.search_code("rev 500", phrase=True)),
        "prefix": fastest(lambda: index.search_code("s", prefix=True)),
        "message": fastest(lambda: index.search_messages("change")),
        "path": fastest(lambda: index.search_paths("src")),
        "commits_by_path": fastest(lambda: index.find_commits(path="src")),
        "commits_by_person": fastest(lambda: index.find_commits(person="test")),
    }
print(json.dumps({
    "ready": ready[0],
    "build": seconds,
    "peak_kb": peak,
    "commits": state.coverage.commits,
    "complete": state.history_complete,
    "waiting": state.coverage.code[CodeStatus.WAITING],
    "check": fastest(lambda: open_updated(path, options).close()),
    "size": read_status(path, options).size,
    "searches": searches,
}))
"""


def measure(built: Built, folder: Path) -> dict[str, Any]:
    command = [sys.executable, "-c", MEASURE, str(built.path), str(folder)]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


@pytest.mark.skipif(sys.platform != "linux", reason="peak memory is read from /proc")
def test_pass_marks(
    tmp_path_factory: pytest.TempPathFactory, tmp_path: Path, record_property: Recorder
) -> None:
    small = build(tmp_path_factory, 2_000)
    large = build(tmp_path_factory, 20_000)
    commits = git(large.env, "-C", str(large.path), "rev-list", "-1000", "main").split()
    refs = "".join(f"create refs/heads/many-{n} {sha}\n" for n, sha in enumerate(commits))
    git(large.env, "-C", str(large.path), "update-ref", "--stdin", input=refs.encode())
    first = measure(small, tmp_path / "small")
    second = measure(large, tmp_path / "large")
    report(record_property, "store_2000", first)
    report(record_property, "store_20000", second)
    assert (first["commits"], second["commits"]) == (2_000, 20_000)
    assert second["complete"] and second["waiting"] == 0
    assert second["ready"] < 10
    assert second["build"] < 180
    assert second["check"] < 0.2
    assert second["size"] < 150_000_000
    assert max(second["searches"].values()) < 0.1
    assert second["peak_kb"] <= 1.5 * first["peak_kb"]
