from __future__ import annotations

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from enum import StrEnum
from importlib import import_module
from pathlib import Path
from typing import Any

from tests.analysers.evaluation.__main__ import DEFAULT_FOLDER
from tests.retriever.evaluation.criteria import judge
from tests.retriever.evaluation.measure import (
    REPOSITORIES,
    TOP,
    Score,
    details,
    measure_questions,
    summarise_groups,
)

ACCEPTANCE = ("gin", "gson", "requests", "ripgrep")


class Part(StrEnum):
    TUNING = "tuning"
    HELD_OUT = "held_out"
    ACCEPTANCE = "acceptance"


def repositories(part: Part) -> tuple[str, ...]:
    return ACCEPTANCE if part is Part.ACCEPTANCE else tuple(REPOSITORIES)


def clone(folder: Path, name: str) -> Path:
    inside = folder / f"{name}.git"
    return inside if inside.exists() else folder.parent / f"{name}.git"


def measure(folder: Path, name: str, part: Part, supplied: bool) -> tuple[Score, ...]:
    if part is Part.ACCEPTANCE:
        labels = import_module(f"tests.retriever.evaluation.acceptance.{name}")
        questions = tuple(labels.QUESTIONS)
    else:
        labels = REPOSITORIES[name]
        held = part is Part.HELD_OUT
        questions = tuple(item for item in labels.QUESTIONS if item.held_out is held)
    return measure_questions(
        clone(folder, name), labels.PIN, questions, folder / "work" / name, supplied=supplied
    )


def _number(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}"


def _counts(values: dict[str, int]) -> str:
    return ", ".join(f"{name} {count}" for name, count in values.items())


def _show(title: str, found: dict[str, Any]) -> None:
    asked = found["questions"]
    print(f"  {title}: {asked} questions ({_counts(found['outcomes'])})")
    print(
        f"    intents exact {found['intents_exact']}/{asked}, "
        f"covered {found['intents_covered']}/{asked}; "
        f"target first {found['targets_first']}/{found['targets_judged']}, "
        f"found {found['targets_found']}/{found['targets_judged']} "
        f"of {found['targets_expected']}"
    )
    if found["leaders_judged"]:
        print(
            f"    leader first {found['leaders_first']}/{found['leaders_judged']}, "
            f"listed {found['leaders_listed']}/{found['leaders_expected']}"
        )
    if found["facts_questions"]:
        print(
            f"    facts {found['facts_expected']}: candidates {found['facts_candidates']}, "
            f"top {TOP} before {found['facts_before']} after {found['facts_after']}, "
            f"read {found['facts_read']}; mean reciprocal rank "
            f"{_number(found['facts_rank_before'])} then {_number(found['facts_rank_after'])}; "
            f"sufficient {found['sufficient']}/{found['facts_questions']}, "
            f"stopped early {found['stopped_early']}"
        )
    print(
        f"    commits in top {TOP}: {found['commits_before']} then {found['commits_after']} of "
        f"{found['commits_expected']}; read {_number(found['read_mean'])}, "
        f"most {found['read_most']}; {_number(found['first_seconds_mean'])} s before patches, "
        f"{_number(found['seconds_mean'])} s in all, most {_number(found['seconds_most'])} s"
    )
    print(f"    stops: {_counts(found['stops'])}; failures: {_counts(found['failures'])}")


def _list(items: list[dict[str, Any]]) -> None:
    for item in items:
        print(
            f"  {item['key']:<12} {item['failure'] or 'ok':<15} "
            f"asked={','.join(item['asked'])} planned={','.join(item['planned'])} "
            f"target={item['target_found']} leader={item['leader_first']} "
            f"facts={list(item['facts_before'])}->{list(item['facts_after'])} "
            f"early={item['stopped_early']} read={item['read']} {item['stop']} "
            f"{item['seconds']:.2f} s"
        )


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m tests.retriever.evaluation")
    parser.add_argument("--folder", type=Path, default=DEFAULT_FOLDER)
    parser.add_argument("--part", type=Part, choices=tuple(Part), default=Part.TUNING)
    parser.add_argument("--supplied", action="store_true")
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--save", type=Path)
    chosen = parser.parse_args()
    part: Part = chosen.part
    names = repositories(part)
    with ProcessPoolExecutor(chosen.jobs) as pool:
        waiting = [
            pool.submit(measure, chosen.folder, name, part, chosen.supplied) for name in names
        ]
        scores = dict(zip(names, (item.result() for item in waiting), strict=True))
    report: dict[str, Any] = {
        "part": part.value,
        "supplied": chosen.supplied,
        "overall": summarise_groups(item for found in scores.values() for item in found),
        "repositories": {},
    }
    if part is Part.TUNING:
        report["repositories"] = {name: summarise_groups(found) for name, found in scores.items()}
        report["questions"] = {name: details(found) for name, found in scores.items()}
    for name, groups in (("overall", report["overall"]), *report["repositories"].items()):
        print(name)
        for title, found in groups.items():
            if found["questions"]:
                _show(title, found)
        if part is Part.TUNING and name in scores:
            _list(report["questions"][name])
    print("criteria")
    for result in judge(report["overall"], supplied=chosen.supplied):
        mark = "pass" if result.passed else "MISS"
        print(f"  {mark} {result.name}: {result.value:g} (limit {result.limit:g})")
    suffix = "-supplied" if chosen.supplied else ""
    target = chosen.save or chosen.folder / "results" / f"retriever-{part.value}{suffix}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"saved to {target}")


if __name__ == "__main__":
    main()
