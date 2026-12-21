from __future__ import annotations

import argparse
import json
from pathlib import Path

from tests.analysers.evaluation.labels import REPOSITORIES
from tests.analysers.evaluation.measure import measure_repository

DEFAULT_FOLDER = Path.home() / ".cache" / "git-repository-historian-evaluation" / "analysers"


def _number(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}"


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m tests.analysers.evaluation")
    parser.add_argument("--folder", type=Path, default=DEFAULT_FOLDER)
    chosen = parser.parse_args()
    report = [measure_repository(chosen.folder, name) for name in REPOSITORIES]
    for found in report:
        print(f"{found['repository']}: indexed in {found['index_seconds']} s")
        for score in found["scores"]:
            print(
                f"  {score['detector']:<18} ran={score['ran']!s:<5} found={score['found']:<4} "
                f"precision={_number(score['precision'])} recall={_number(score['recall'])} "
                f"({score['caught']}/{score['positives']}) unjudged={len(score['unjudged'])} "
                f"{score['seconds']} s"
            )
    target = chosen.folder / "results" / "detectors.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"saved to {target}")


if __name__ == "__main__":
    main()
