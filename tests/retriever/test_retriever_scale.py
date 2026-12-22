from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.analysers.scale_history import FOLDER, generate_history
from tests.conftest import isolated_git_env
from tests.test_scale import Recorder, report

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(sys.platform != "linux", reason="peak memory is read from /proc"),
]

COMMITS = 20_000
FIRST_SECONDS = 5.0
SECONDS = 15.0
PEAK_KB = 200 * 1024
ROOT = Path(__file__).resolve().parents[2]
FILE = f"{FOLDER}/s0/f1.py"
QUESTIONS = (
    f"Why does {FILE} exist?",
    f"When did {FILE} change?",
    f"How has {FOLDER} evolved over time?",
    f"What changes together with {FILE}?",
    f"What changes together with {FOLDER}?",
    f"Who knows {FOLDER} best?",
    "Why does the line rev text exist?",
    "How has the line rev text evolved, who owns it and what changes together with it?",
    "What have been the big changes to the architecture?",
)


def _run(repository: Path, work: Path, questions: tuple[str, ...], env: dict[str, str]) -> str:
    done = subprocess.run(
        [sys.executable, "-m", "tests.retriever.scale_measure", repository, work, *questions],
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
        env=os.environ | env,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_retriever_meets_the_pass_marks(
    tmp_path_factory: pytest.TempPathFactory, tmp_path: Path, record_property: Recorder
) -> None:
    base = tmp_path_factory.mktemp("retriever-scale")
    env = isolated_git_env(base / "home")
    generate_history(base / "repo", COMMITS, env)
    _run(base / "repo", tmp_path, (), env)
    found: list[dict[str, Any]] = [
        item
        for question in QUESTIONS
        for item in json.loads(_run(base / "repo", tmp_path, (question,), env))
    ]
    for item in found:
        report(record_property, "retriever", item)
    assert all(item["outcome"] == "retrieved" for item in found)
    late = [item for item in found if item["first_seconds"] >= FIRST_SECONDS]
    slow = [item for item in found if item["seconds"] >= SECONDS]
    large = [item for item in found if item["process_peak_kb"] >= PEAK_KB]
    assert (late, slow, large) == ([], [], [])
