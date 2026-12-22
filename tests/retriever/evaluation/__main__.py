from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from tests.analysers.evaluation.__main__ import DEFAULT_FOLDER
from tests.retriever.evaluation.measure import REPOSITORIES, TOP, measure_repository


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
        f"found {found['targets_found']}/{found['targets_judged']}; "
        f"leader first {found['leaders_first']}/{found['leaders_judged']}, "
        f"listed {found['leaders_listed']}/{found['leaders_expected']}"
    )
    print(
        f"    recall in top {TOP}: before {_number(found['recall_before'])}, "
        f"after {_number(found['recall_after'])} "
        f"({found['commits_before']} then {found['commits_after']} of "
        f"{found['commits_expected']} commits; below {found['commits_below']}, "
        f"only leads {found['commits_only_leads']}, absent {found['commits_absent']})"
    )
    print(
        f"    read {_number(found['read_mean'])} commits, most {found['read_most']}; "
        f"{_number(found['seconds_mean'])} s, most {_number(found['seconds_most'])} s"
    )
    print(f"    stops: {_counts(found['stops'])}; failures: {_counts(found['failures'])}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m tests.retriever.evaluation")
    parser.add_argument("--folder", type=Path, default=DEFAULT_FOLDER)
    parser.add_argument("--repository", choices=sorted(REPOSITORIES), action="append")
    chosen = parser.parse_args()
    for name in chosen.repository or REPOSITORIES:
        report = measure_repository(chosen.folder, name)
        print(name)
        _show("tuning", report["tuning"])
        for intent, found in report["tuning_by_intent"].items():
            _show(f"tuning, {intent}", found)
        _show("held out", report["held_out"])
        for item in report["questions"]:
            print(
                f"  {item['key']:<12} {item['failure'] or 'ok':<15} {item['outcome']:<14} "
                f"asked={','.join(item['asked'])} planned={','.join(item['planned'])} "
                f"target={item['target_found']} leader={item['leader_first']} "
                f"before={list(item['before'])} after={list(item['after'])} "
                f"read={item['read']} {item['stop']} {item['seconds']:.2f} s"
            )
        target = chosen.folder / "results" / f"retriever-{name}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"saved to {target}")


if __name__ == "__main__":
    main()
