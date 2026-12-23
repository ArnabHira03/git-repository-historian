from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

from git_repository_historian.answerer.errors import AnswererSettingsError
from git_repository_historian.answerer.models import Shares
from git_repository_historian.redaction.settings import default_settings_folder
from git_repository_historian.retriever.models import Intent
from git_repository_historian.settings_file import parse_settings_table, read_settings_file

SETTINGS_FILE: Final = "answerer.toml"
TABLE: Final = "answerer"
LARGEST_LABEL: Final = 99
WHY_SHARES: Final = Shares(message=60, code=35, events=5)
WHEN_SHARES: Final = Shares(message=45, code=30, events=25)
EVOLUTION_SHARES: Final = Shares(message=35, code=5, events=60)

Check = Callable[[object, str], Any]


@dataclass(frozen=True, slots=True)
class AnswererSettings:
    evidence_tokens: int = 2500
    reply_tokens: int = 1024
    maximum_commits: int = 15
    why_shares: Shares = WHY_SHARES
    when_shares: Shares = WHEN_SHARES
    evolution_shares: Shares = EVOLUTION_SHARES

    def shares(self, intents: Iterable[Intent]) -> Shares:
        rows = {
            Intent.WHY_EXISTS: self.why_shares,
            Intent.WHEN_CHANGED: self.when_shares,
            Intent.EVOLUTION: self.evolution_shares,
        }
        chosen = [rows[intent] for intent in intents]
        return Shares(
            message=sum(row.message for row in chosen) / len(chosen),
            code=sum(row.code for row in chosen) / len(chosen),
            events=sum(row.events for row in chosen) / len(chosen),
        )


def load_settings(folder: Path | None = None) -> AnswererSettings:
    chosen = default_settings_folder() if folder is None else folder
    content = read_settings_file(chosen / SETTINGS_FILE, AnswererSettingsError)
    return AnswererSettings() if content is None else parse_settings(content)


def parse_settings(content: str) -> AnswererSettings:
    table = parse_settings_table(
        content,
        file=SETTINGS_FILE,
        table=TABLE,
        keys=frozenset(_CHECKS),
        error=AnswererSettingsError,
    )
    return AnswererSettings(
        **{key: _CHECKS[key](value, f"{TABLE}.{key}") for key, value in table.items()}
    )


def _whole(lowest: int, highest: int | None = None) -> Check:
    wanted = f"of {lowest} or more" if highest is None else f"from {lowest} to {highest}"

    def check(value: object, name: str) -> int:
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or value < lowest
            or (highest is not None and value > highest)
        ):
            raise AnswererSettingsError(f"{name} must be a whole number {wanted}")
        return value

    return check


def _shares(value: object, name: str) -> Shares:
    if (
        not isinstance(value, list)
        or len(value) != 3
        or any(isinstance(item, bool) or not isinstance(item, int | float) for item in value)
        or not all(item >= 0 for item in value)
        or not math.isclose(sum(value), 100)
    ):
        raise AnswererSettingsError(
            f"{name} must be three numbers of 0 or more that add up to 100, "
            "for message text, code changes and events"
        )
    return Shares(*value)


_CHECKS: Final[Mapping[str, Check]] = MappingProxyType(
    {
        "evidence_tokens": _whole(200),
        "reply_tokens": _whole(100),
        "maximum_commits": _whole(1, LARGEST_LABEL),
        "why_shares": _shares,
        "when_shares": _shares,
        "evolution_shares": _shares,
    }
)
