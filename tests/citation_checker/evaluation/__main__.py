from __future__ import annotations

import argparse
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from tests.analysers.evaluation.__main__ import DEFAULT_FOLDER
from tests.citation_checker.evaluation.measure import Tally, measure

NAMES = ("express", "gin", "gson", "requests", "ripgrep", "awesome-compose")


def show(found: Tally) -> None:
    print(
        f"{found.repository}: first question {found.index_seconds:.1f} s, "
        f"{found.questions} questions ({found.empty} without commits), "
        f"{found.commits} commits and {found.quotes} quotes checked, {found.redacted} redacted"
    )
    if found.seconds:
        mean = sum(found.seconds) / len(found.seconds)
        print(f"  check: mean {mean:.2f} s, most {max(found.seconds):.2f} s")
    print(f"  faults caught: {found.caught.total()} of {found.planted.total()}")
    for item in found.wrong:
        print(f"  WRONG {item}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m tests.citation_checker.evaluation")
    parser.add_argument("repositories", type=Path, nargs="*")
    parser.add_argument("--files", type=int, default=3)
    parser.add_argument("--jobs", type=int, default=6)
    chosen = parser.parse_args()
    repositories = chosen.repositories or [DEFAULT_FOLDER.parent / f"{name}.git" for name in NAMES]
    planted: Counter[str] = Counter()
    caught: Counter[str] = Counter()
    wrong = 0
    with (
        tempfile.TemporaryDirectory() as work,
        ProcessPoolExecutor(min(chosen.jobs, len(repositories))) as pool,
    ):
        waiting = [
            pool.submit(measure, path.resolve(), Path(work) / str(number), chosen.files)
            for number, path in enumerate(repositories)
        ]
        for done in as_completed(waiting):
            found = done.result()
            show(found)
            planted += found.planted
            caught += found.caught
            wrong += len(found.wrong)
    for kind, count in sorted(planted.items()):
        print(f"{kind}: {caught[kind]} of {count}")
    print("pass" if not wrong else f"MISS: {wrong} problems")
    raise SystemExit(bool(wrong))


if __name__ == "__main__":
    main()
