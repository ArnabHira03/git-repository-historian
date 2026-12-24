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

from git_repository_historian.analyse_command import analyse_app
from git_repository_historian.ask_command import ask_command
from git_repository_historian.evidence_command import evidence_command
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
from git_repository_historian.redaction.errors import RedactionError
from git_repository_historian.store.errors import StoreError
from git_repository_historian.store.models import (
    CodeStatus,
    IndexState,
    IndexStatus,
    Note,
    Outdated,
    Stage,
)
from git_repository_historian.store.sync import (
    IndexOptions,
    delete_index,
    open_updated,
    read_status,
)

INTERRUPTED_EXIT = 130
ERROR_EXIT = 1

STATUS_LABELS = {
    CodeStatus.INDEXED: "Code searched",
    CodeStatus.WAITING: "Code not read yet",
    CodeStatus.MERGE: "Merges, code not searched",
    CodeStatus.CONTENT_MISSING: "Code missing in this clone",
    CodeStatus.LIMIT_REACHED: "Code over a size or time limit",
    CodeStatus.WITHHELD: "Code withheld by redaction",
}
NOTE_TEXTS = {
    Note.RULES_CHANGED: "The redaction rules changed, so the index was built again.",
    Note.KEY_MISSING: "The fingerprint key was missing, so the index was built again.",
    Note.INDEX_DAMAGED: "The index was damaged, so it was built again.",
    Note.TABLES_CHANGED: "The index came from a different version, so it was built again.",
    Note.DIFFERENT_REPOSITORY: (
        "A different repository is at this path now, so the old index was deleted."
    ),
    Note.COMMITS_LOST: "Commits that existed only in the old index may be lost.",
    Note.CODE_STOPPED: "Reading code stopped early. Run index again to continue.",
    Note.CODE_INTERRUPTED: "Interrupted while reading code. Run index again to continue.",
}
OUTDATED_TEXTS = {
    Outdated.BUSY: "Another process is updating the index, so this may be out of date.",
    Outdated.UPDATE_FAILED: "The update failed, so the index may be out of date.",
}

app = typer.Typer(add_completion=False, no_args_is_help=True)
app.add_typer(analyse_app, name="analyse")
app.command("evidence", help="Find and check the commits that bear on a question.")(
    evidence_command
)

app.command("ask", help="Answer a question about the history, citing commits.")(ask_command)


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


def _size(value: int) -> str:
    return f"{value / 1_000_000:.1f} MB"


def _state_table(state: IndexState) -> Table:
    table = Table(show_header=False, box=None, pad_edge=False)
    table.add_column(style="bold")
    table.add_column()
    coverage = state.coverage
    table.add_row("Commits", str(coverage.commits))
    if coverage.gone:
        table.add_row("No longer in Git", str(coverage.gone))
    for status, label in STATUS_LABELS.items():
        if coverage.code[status] or status is CodeStatus.INDEXED:
            table.add_row(label, str(coverage.code[status]))
    table.add_row("History", state.history.completeness.value)
    table.add_row("Snapshot", state.snapshot_time.isoformat())
    table.add_row("Last checked", state.checked_time.isoformat())
    return table


def _show_status(console: Console, status: IndexStatus | None) -> None:
    if status is None:
        console.print("There is no index for this repository.")
        return
    table = _state_table(status.state)
    table.add_row("Size", _size(status.size))
    console.print(table)
    console.print(f"[bold]Folder[/] {escape(str(status.folder))}", soft_wrap=True)
    if status.state.last_update_failed:
        console.print("[bold yellow]The last update failed.[/]")
    if status.needs_rebuild:
        console.print("[bold yellow]The index will be built again on its next use.[/]")


def _build_index(console: Console, errors: Console, path: Path, options: IndexOptions) -> None:
    with errors.status("Opening the repository") as shown:

        def progress(stage: Stage, done: int, total: int | None) -> None:
            if stage is Stage.WAITING:
                shown.update("Waiting for another process that is updating the index")
            elif stage is Stage.COMMITS:
                shown.update(f"Reading commits: {done}")
            else:
                shown.update(f"Reading code: {done} of {total} commits")

        index = open_updated(path, options, progress=progress, retry_missing=True)
    with index:
        state = index.state()
    console.print(_state_table(state))
    for note in index.notes:
        console.print(f"[bold yellow]{NOTE_TEXTS[note]}[/]")
    if state.outdated is not None:
        console.print(f"[bold yellow]{OUTDATED_TEXTS[state.outdated]}[/]")
        raise typer.Exit(ERROR_EXIT)
    if Note.CODE_INTERRUPTED in index.notes:
        raise typer.Exit(INTERRUPTED_EXIT)
    if Note.CODE_STOPPED in index.notes:
        raise typer.Exit(ERROR_EXIT)


@app.command()
def index(
    path: Annotated[Path, typer.Argument(help="Top folder of the repository.")] = Path("."),
    status: Annotated[
        bool, typer.Option("--status", help="Show the index without updating it.")
    ] = False,
    delete: Annotated[
        bool, typer.Option("--delete", help="Delete the index and its fingerprint key.")
    ] = False,
    allow_path: Annotated[
        list[Path] | None,
        typer.Option("--allow-path", help="Authorise a location outside the repository."),
    ] = None,
) -> None:
    console = Console(highlight=False)
    errors = Console(stderr=True, highlight=False)
    if status and delete:
        errors.print("[bold red]Error:[/] use either --status or --delete")
        raise typer.Exit(ERROR_EXIT)
    options = IndexOptions(allow_paths=tuple(allow_path or ()))
    try:
        if status:
            _show_status(console, read_status(path, options))
        elif delete:
            typer.confirm("Delete the index and its key for this repository?", abort=True)
            deleted = delete_index(path, options)
            console.print(
                "The index and its key were deleted."
                if deleted
                else "There is no index for this repository."
            )
        else:
            _build_index(console, errors, path, options)
    except (RedactionError, StoreError) as error:
        errors.print(f"[bold red]Error:[/] {escape(str(error))}")
        raise typer.Exit(ERROR_EXIT) from None
    except KeyboardInterrupt:
        errors.print("Interrupted.")
        raise typer.Exit(INTERRUPTED_EXIT) from None


def _interrupt(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def main() -> None:
    previous = signal.signal(signal.SIGTERM, _interrupt)
    try:
        app()
    finally:
        signal.signal(signal.SIGTERM, previous)
