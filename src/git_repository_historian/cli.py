from __future__ import annotations

import signal
import time
from pathlib import Path
from types import FrameType
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from git_repository_historian.models import (
    BaselineResult,
    Certainty,
    CloneState,
    Completeness,
    InspectResult,
    RefKind,
    Snapshot,
)
from git_repository_historian.reader.errors import AccessRefusedError, ReaderError
from git_repository_historian.reader.local import CommitCount, LocalGitReader

INTERRUPTED_EXIT = 130
ERROR_EXIT = 1

app = typer.Typer(add_completion=False, no_args_is_help=True)


@app.callback()
def _root() -> None:
    pass


def _yes_no(value: bool | None) -> str:
    if value is None:
        return "unknown"
    return "yes" if value else "no"


def _certainty(certainty: Certainty) -> str:
    if certainty.completeness is Completeness.COMPLETE:
        return ""
    return f" ({certainty.completeness.value})"


def _state_rows(table: Table, state: CloneState) -> None:
    table.add_row("Empty", _yes_no(state.empty))
    table.add_row("Bare", _yes_no(state.bare))
    table.add_row("Shallow", _yes_no(state.shallow))
    table.add_row("Partial", _yes_no(state.partial))
    table.add_row("Single-branch", _yes_no(state.single_branch))


def _head_text(snapshot: Snapshot) -> str:
    head = snapshot.head
    if head.detached:
        return f"detached at {head.sha}"
    if head.sha is None:
        target = head.symbolic_target or "unknown"
        return f"{escape(target)} (no commits yet)"
    return f"{escape(head.symbolic_target or '')} at {head.sha}"


def _baseline_text(baseline: BaselineResult) -> str:
    name = baseline.branch or "(revision)"
    commit = baseline.commit or "none"
    parts = [f"{escape(name)} at {commit}", f"reason: {baseline.reason.value}"]
    parts.append(f"staleness: {baseline.staleness.value}")
    if baseline.last_updated is not None:
        parts.append(f"last local update: {baseline.last_updated.isoformat()}")
    return ", ".join(parts) + _certainty(baseline.certainty)


def _count(snapshot: Snapshot, kind: RefKind) -> int:
    return sum(
        1
        for position in snapshot.refs
        if position.kind is kind and not position.name.endswith("/HEAD")
    )


def render(
    console: Console,
    *,
    reader: LocalGitReader,
    result: InspectResult,
    snapshot: Snapshot,
    baseline: BaselineResult,
    commits: CommitCount,
    seconds: float,
) -> None:
    table = Table(show_header=False, box=None, pad_edge=False)
    table.add_column(style="bold")
    table.add_column()
    table.add_row("Repository", escape(str(reader.top)))
    table.add_row("Git", ".".join(map(str, result.git_version)))
    table.add_row("Object format", result.object_format.value)
    _state_rows(table, result.state)
    table.add_row("HEAD", _head_text(snapshot))
    table.add_row("Baseline", _baseline_text(baseline))
    table.add_row("Commits", f"{commits.count}{_certainty(commits.certainty)}")
    table.add_row("Branches", str(_count(snapshot, RefKind.BRANCH)))
    table.add_row("Remote branches", str(_count(snapshot, RefKind.REMOTE_BRANCH)))
    table.add_row("Tags", str(_count(snapshot, RefKind.TAG)))
    table.add_row("Completeness", result.certainty.completeness.value)
    table.add_row("Read time", f"{seconds:.2f} s")
    console.print(table)
    warnings = list(dict.fromkeys((*result.warnings, *baseline.warnings, *commits.warnings)))
    if warnings:
        console.print("[bold yellow]Warnings[/]")
        for warning in warnings:
            console.print(f"  - {warning.code.value}: {escape(warning.message)}")
    if result.gaps:
        console.print("[bold yellow]Gaps[/]")
        for gap in result.gaps:
            ids = f" ({len(gap.object_ids)} object(s))" if gap.object_ids else ""
            console.print(f"  - {gap.cause.value}: {escape(gap.affected)}{ids}")


def _report_error(console: Console, error: ReaderError) -> None:
    console.print(f"[bold red]Error:[/] {escape(error.message)}")
    if isinstance(error, AccessRefusedError):
        for reference in error.references:
            console.print(
                f"  - {escape(reference.kind)}: {escape(reference.source)} -> "
                f"{escape(reference.destination)}"
            )
        console.print("Authorise a location with --allow-path to read this repository.")


@app.command()
def inspect(
    path: Annotated[Path, typer.Argument(help="Top folder of the repository.")] = Path("."),
    allow_path: Annotated[
        list[Path] | None,
        typer.Option("--allow-path", help="Authorise a location outside the repository."),
    ] = None,
) -> None:
    console = Console(highlight=False)
    errors = Console(stderr=True, highlight=False)
    started = time.monotonic()
    try:
        reader = LocalGitReader(path, allow_paths=allow_path or ())
        result = reader.inspect()
        snapshot = reader.snapshot()
        baseline = reader.baseline(snapshot)
        commits = reader.count_commits(snapshot)
    except ReaderError as error:
        _report_error(errors, error)
        raise typer.Exit(ERROR_EXIT) from None
    except KeyboardInterrupt:
        errors.print("Interrupted.")
        raise typer.Exit(INTERRUPTED_EXIT) from None
    render(
        console,
        reader=reader,
        result=result,
        snapshot=snapshot,
        baseline=baseline,
        commits=commits,
        seconds=time.monotonic() - started,
    )


def _interrupt(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def main() -> None:
    previous = signal.signal(signal.SIGTERM, _interrupt)
    try:
        app()
    finally:
        signal.signal(signal.SIGTERM, previous)
