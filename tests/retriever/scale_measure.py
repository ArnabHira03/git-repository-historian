from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.retriever import retrieve as module
from git_repository_historian.retriever.settings import RetrieverSettings
from git_repository_historian.store.sync import IndexOptions, open_updated
from tests.analysers.scale_measure import _kilobytes


def _options(folder: Path) -> IndexOptions:
    return IndexOptions(
        index_folder=folder / "index",
        key_folder=folder / "keys",
        settings_folder=folder / "settings",
    )


def measure(repository: Path, folder: Path, question: str) -> dict[str, Any]:
    read_evidence = module.read_evidence
    reached: list[float] = []

    def watched(*given: Any, **named: Any) -> Any:
        reached.append(time.perf_counter())
        return read_evidence(*given, **named)

    Path("/proc/self/clear_refs").write_text("5")
    with patch.object(module, "read_evidence", watched):
        begun = time.perf_counter()
        found = module.retrieve(
            repository,
            question,
            options=_options(folder),
            settings=RetrieverSettings(),
            analyser_settings=AnalyserSettings(),
        )
        done = time.perf_counter()
    return {
        "question": question,
        "outcome": found.outcome.value,
        "stop": None if found.stop is None else found.stop.value,
        "candidates": len(found.items),
        "commits_read": found.commits_read,
        "first_seconds": round((reached[0] if reached else done) - begun, 3),
        "seconds": round(done - begun, 3),
        "process_peak_kb": _kilobytes("VmHWM"),
    }


def main(argv: list[str]) -> None:
    repository, folder = Path(argv[0]), Path(argv[1])
    if argv[2:]:
        print(json.dumps([measure(repository, folder, question) for question in argv[2:]]))
    else:
        open_updated(repository, _options(folder)).close()


if __name__ == "__main__":
    main(sys.argv[1:])
