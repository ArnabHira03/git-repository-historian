from __future__ import annotations

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from tests.redaction.evaluation.accuracy import measure_accuracy
from tests.redaction.evaluation.history import REPOSITORIES, check_pinned, measure_repository
from tests.redaction.evaluation.planted import Part
from tests.redaction.evaluation.speed import measure_speed

DEFAULT_FOLDER = Path.home() / ".cache" / "git-repository-historian-evaluation"
WORKERS = 4


def measure_history(folder: Path, part: Part) -> dict[str, Any]:
    check_pinned(folder, part)
    with ProcessPoolExecutor(WORKERS) as pool:
        started = {
            name: pool.submit(measure_repository, folder, name) for name in REPOSITORIES[part]
        }
        return {name: task.result() for name, task in started.items()}


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m tests.redaction.evaluation")
    parser.add_argument("measure", choices=("accuracy", "history", "speed"))
    parser.add_argument("--folder", type=Path, default=DEFAULT_FOLDER)
    parser.add_argument("--final", action="store_true")
    chosen = parser.parse_args()
    part = Part.FINAL if chosen.final else Part.DEVELOPMENT
    if chosen.measure == "accuracy":
        report = measure_accuracy(part)
    elif chosen.measure == "history":
        report = measure_history(chosen.folder, part)
    else:
        report = measure_speed(
            chosen.folder if chosen.folder.is_dir() else None, next(iter(REPOSITORIES[part]))
        )
    target = chosen.folder / "results" / f"{chosen.measure}-{part}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"saved to {target}")


if __name__ == "__main__":
    main()
