from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.analysers.evaluation.__main__ import DEFAULT_FOLDER
from tests.analysers.scale_history import FOLDER, generate_history
from tests.conftest import isolated_git_env
from tests.test_scale import Recorder, report

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(sys.platform != "linux", reason="peak memory is read from /proc"),
]

COMMITS = 20_000
FOLDER_SECONDS = 2.0
WHOLE_SECONDS = 10.0
PEAK_KB = 200 * 1024
ROOT = Path(__file__).resolve().parents[2]
REAL = {
    "requests": ("src/requests", "src", "src/requests/models.py"),
    "gson": (
        "gson/src/main/java/com/google/gson",
        "gson",
        "gson/src/main/java/com/google/gson/Gson.java",
    ),
}


def run(
    repository: Path,
    work: Path,
    target: tuple[str, str, str],
    *extra: str,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    command = [
        sys.executable,
        "-m",
        "tests.analysers.scale_measure",
        str(repository),
        str(work),
        *target,
        *extra,
    ]
    done = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
        env=os.environ | (env or {}),
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


def check_pass_marks(found: dict[str, Any]) -> None:
    for name, value in found.items():
        if not isinstance(value, dict) or "seconds" not in value:
            continue
        limit = WHOLE_SECONDS if name.endswith("_whole") else FOLDER_SECONDS
        assert value["seconds"] < limit, name
        assert value["process_peak_kb"] < PEAK_KB, name


def test_analysers_meet_the_pass_marks(
    tmp_path_factory: pytest.TempPathFactory, tmp_path: Path, record_property: Recorder
) -> None:
    base = tmp_path_factory.mktemp("analysers-scale")
    repository = base / "repo"
    env = isolated_git_env(base / "home")
    shape = generate_history(repository, COMMITS, env)
    report(record_property, "analysers_history", shape)
    target = (FOLDER, "src", f"{FOLDER}/s0/f1.py")
    found = run(repository, tmp_path / "work", target, "updates", env=env)
    for name, value in found.items():
        report(record_property, f"analysers_{name}", value)
    check_pass_marks(found)
    assert found["commits"] > COMMITS * 0.99
    assert found["events_whole"]["rows"] > 0
    assert found["pairs_whole"]["rows"] > 0
    assert found["ownership_whole"]["rows"] == shape.authors
    updates = found["updates"]
    assert updates["view_kept_its_snapshot"]
    assert not updates["folds_while_held"]
    assert updates["folds_after_close"]
    assert all(updates["folds_after"].values())


@pytest.mark.parametrize("name", sorted(REAL))
def test_real_history_meets_the_pass_marks(
    name: str, tmp_path: Path, record_property: Recorder
) -> None:
    repository = DEFAULT_FOLDER / f"{name}.git"
    if not repository.exists():
        pytest.skip(f"{repository} is not cloned")
    found = run(repository, tmp_path / "work", REAL[name])
    for key, value in found.items():
        report(record_property, f"analysers_{name}_{key}", value)
    check_pass_marks(found)
