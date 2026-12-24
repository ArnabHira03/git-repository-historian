from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import fields, is_dataclass
from datetime import UTC, date, datetime
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, Final

import typer
from rich.console import Console
from rich.markup import escape

from git_repository_historian.analysers.errors import AnalyserSettingsError
from git_repository_historian.analysers.models import Share, Weighted
from git_repository_historian.answerer.errors import AnswererError
from git_repository_historian.redaction.errors import RedactionError
from git_repository_historian.retriever.errors import RetrieverError
from git_repository_historian.retriever.models import Intent
from git_repository_historian.store.errors import StoreError
from git_repository_historian.wording import INTENT_TEXTS, UNSAFE

ERROR_EXIT: Final = 1
INTERRUPTED_EXIT: Final = 130
DEFAULT_LIMIT: Final = 20
SHORT: Final = 10


QuestionArgument = Annotated[
    str, typer.Argument(help="Question about the history, in plain words.")
]
QuestionPathOption = Annotated[
    str | None, typer.Option("--path", help="File or folder the question is about.")
]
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


class RefusedError(Exception):
    pass


REFUSALS: Final = (
    RefusedError,
    AnalyserSettingsError,
    AnswererError,
    RetrieverError,
    StoreError,
    RedactionError,
    ValueError,
)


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
    except REFUSALS as error:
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
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    return value


def print_json(result: Any, *, leave_out: frozenset[str] = frozenset()) -> None:
    shown = plain(result)
    if leave_out:
        shown = {name: value for name, value in shown.items() if name not in leave_out}
    text = json.dumps(shown, indent=2, ensure_ascii=False)
    typer.echo(UNSAFE.sub(lambda found: f"\\u{ord(found[0]):04x}", text))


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


def read_as(
    intents: Iterable[Intent], assumed: bool, since: datetime | None, until: datetime | None
) -> str:
    text = " and ".join(INTENT_TEXTS[intent] for intent in intents)
    if assumed:
        text += " (assumed)"
    if since is not None:
        text += f", from {since.date().isoformat()}"
    if until is not None:
        text += f", up to {until.date().isoformat()}"
    return text


def show_hidden_rows(console: Console, shown: int, found: int, what: str) -> None:
    if shown < found:
        console.print(f"Showing {shown} of {found} {what}. Use --limit to see more.")
