from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import fields, is_dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, Final

import typer
from rich.console import Console
from rich.markup import escape

from git_repository_historian.analysers.errors import AnalyserSettingsError
from git_repository_historian.analysers.models import NoteKind, Person, Share, Weighted
from git_repository_historian.redaction.errors import RedactionError
from git_repository_historian.retriever.errors import RetrieverError
from git_repository_historian.store.errors import StoreError
from git_repository_historian.store.models import PathKey

ERROR_EXIT: Final = 1
INTERRUPTED_EXIT: Final = 130
DEFAULT_LIMIT: Final = 20
SHORT: Final = 10

NOTE_TEXTS: Final[Mapping[NoteKind, str]] = {
    NoteKind.HISTORY_INCOMPLETE: "The index does not hold the whole history.",
    NoteKind.OUTDATED: "The index may be out of date.",
    NoteKind.LAST_UPDATE_FAILED: "The last update of the index failed.",
    NoteKind.CHANGES_UNKNOWN: "Commits whose changed files are unknown: {count}.",
    NoteKind.CHANGES_CUT: "Commits whose list of changed files was cut short: {count}.",
    NoteKind.RENAMES_LIMITED: "Commits with limited rename detection: {count}.",
    NoteKind.LINE_COUNTS_MISSING: "Commits without line counts for some files: {count}.",
    NoteKind.RECREATED: "The file was deleted and created again {count} times.",
    NoteKind.PATH_GONE: "The file no longer exists.",
    NoteKind.TOO_FEW_COMMITS: "Too few eligible commits to run: {count}.",
    NoteKind.LINES_UNCHECKED: "Too few commits with line counts to check lines: {count}.",
    NoteKind.NO_SPREAD_LINES: "Commit sizes in lines do not vary, so only the minimum applies.",
    NoteKind.NO_SPREAD_FILES: "Commit sizes in files do not vary, so only the minimum applies.",
}

RepoOption = Annotated[Path, typer.Option("--repo", "-C", help="Top folder of the repository.")]
SinceOption = Annotated[
    str | None, typer.Option("--since", help="Only commits from this date (ISO 8601).")
]
UntilOption = Annotated[
    str | None, typer.Option("--until", help="Only commits up to this date (ISO 8601).")
]
LimitOption = Annotated[int, typer.Option("--limit", min=0, help="Most rows to show.")]
JsonOption = Annotated[bool, typer.Option("--json", help="Print the result as JSON.")]
AllowOption = Annotated[
    list[Path] | None,
    typer.Option("--allow-path", help="Authorise a location outside the repository."),
]


_UNSAFE: Final = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]"
)


class RefusedError(Exception):
    pass


REFUSALS: Final = (
    RefusedError,
    AnalyserSettingsError,
    RetrieverError,
    StoreError,
    RedactionError,
    ValueError,
)


def visible(text: str) -> str:
    return _UNSAFE.sub("\N{REPLACEMENT CHARACTER}", text)


def parse_date(text: str | None, name: str) -> datetime | None:
    if text is None:
        return None
    try:
        found = datetime.fromisoformat(text)
    except ValueError:
        raise RefusedError(f"{name} is not an ISO 8601 date") from None
    return found if found.utcoffset() is not None else found.replace(tzinfo=UTC)


def guarded(request: Callable[[], None]) -> None:
    errors = Console(stderr=True, highlight=False)
    try:
        request()
    except (
        RefusedError,
        AnalyserSettingsError,
        RetrieverError,
        StoreError,
        RedactionError,
        ValueError,
    ) as error:
        errors.print(f"[bold red]Error:[/] {escape(str(error))}")
        raise typer.Exit(ERROR_EXIT) from None
    except KeyboardInterrupt:
        errors.print("Interrupted.")
        raise typer.Exit(INTERRUPTED_EXIT) from None


def plain(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: plain(getattr(value, item.name)) for item in fields(value)}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {
            key.value if isinstance(key, Enum) else str(key): plain(item)
            for key, item in value.items()
        }
    if isinstance(value, tuple | list):
        return [plain(item) for item in value]
    if isinstance(value, frozenset | set):
        return sorted((plain(item) for item in value), key=repr)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    return value


def print_json(result: Any) -> None:
    text = json.dumps(plain(result), indent=2, ensure_ascii=False)
    typer.echo(_UNSAFE.sub(lambda found: f"\\u{ord(found[0]):04x}", text))


def path_text(path: PathKey | None) -> str:
    if path is None:
        return "-"
    if path.text is None:
        return f"hidden path {path.fingerprint}"
    return visible(path.text)


def person_text(person: Person) -> str:
    return visible(person.name or person.email or f"person {person.key}")


def count_text(value: Weighted) -> str:
    return f"{value.unweighted} ({value.weighted:.1f})"


def percent_text(share: Share) -> str:
    return f"{share.unweighted:.0%} ({share.weighted:.0%})"


def day_text(seconds: int | None) -> str:
    if seconds is None:
        return "-"
    return datetime.fromtimestamp(seconds, UTC).date().isoformat()


def short_commit(commit: str) -> str:
    return commit[:SHORT]


def show_hidden_rows(console: Console, shown: int, found: int, what: str) -> None:
    if shown < found:
        console.print(f"Showing {shown} of {found} {what}. Use --limit to see more.")
