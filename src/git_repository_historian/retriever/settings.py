from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

from git_repository_historian.redaction.settings import default_settings_folder
from git_repository_historian.retriever.errors import RetrieverSettingsError
from git_repository_historian.settings_file import parse_settings_table, read_settings_file

SETTINGS_FILE: Final = "retriever.toml"
TABLE: Final = "retriever"

DEFAULT_REASON_WORDS: Final = (
    "because",
    "so that",
    "to avoid",
    "instead of",
    "in order to",
    "fixes",
)

Check = Callable[[object, str], Any]


@dataclass(frozen=True, slots=True)
class RetrieverSettings:
    searched_targets: int = 5
    topic_files: int = 3
    topic_commits: int = 2
    topic_commits_with_path: int = 1
    fusion_constant: int = 20
    batch_commits: int = 20
    minimum_commits: int = 40
    maximum_commits: int = 100
    maximum_seconds: float = 10.0
    reason_words: tuple[str, ...] = DEFAULT_REASON_WORDS


def load_settings(folder: Path | None = None) -> RetrieverSettings:
    chosen = default_settings_folder() if folder is None else folder
    content = read_settings_file(chosen / SETTINGS_FILE, RetrieverSettingsError)
    return RetrieverSettings() if content is None else parse_settings(content)


def parse_settings(content: str) -> RetrieverSettings:
    table = parse_settings_table(
        content,
        file=SETTINGS_FILE,
        table=TABLE,
        keys=frozenset(_CHECKS),
        error=RetrieverSettingsError,
    )
    return RetrieverSettings(
        **{key: _CHECKS[key](value, f"{TABLE}.{key}") for key, value in table.items()}
    )


def _at_least(lowest: int) -> Check:
    def check(value: object, name: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < lowest:
            raise RetrieverSettingsError(f"{name} must be a whole number of {lowest} or more")
        return value

    return check


def _above_zero(value: object, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(value)
        or value <= 0
    ):
        raise RetrieverSettingsError(f"{name} must be a number above 0")
    return float(value)


def _reason_words(value: object, name: str) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(item, str) and any(map(str.isalnum, item)) for item in value)
    ):
        raise RetrieverSettingsError(f"{name} must be a list of one or more words or phrases")
    return tuple(dict.fromkeys(" ".join(item.lower().split()) for item in value))


_CHECKS: Final[Mapping[str, Check]] = MappingProxyType(
    {
        "searched_targets": _at_least(1),
        "topic_files": _at_least(1),
        "topic_commits": _at_least(1),
        "topic_commits_with_path": _at_least(0),
        "fusion_constant": _at_least(1),
        "batch_commits": _at_least(1),
        "minimum_commits": _at_least(0),
        "maximum_commits": _at_least(1),
        "maximum_seconds": _above_zero,
        "reason_words": _reason_words,
    }
)
