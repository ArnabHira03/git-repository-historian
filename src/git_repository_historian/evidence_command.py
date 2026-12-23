from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Annotated, Final

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from git_repository_historian.command_common import (
    DEFAULT_LIMIT,
    AllowOption,
    JsonOption,
    LimitOption,
    RepoOption,
    SinceOption,
    UntilOption,
    count_text,
    guarded,
    parse_date,
    percent_text,
    print_json,
    short_commit,
    show_hidden_rows,
)
from git_repository_historian.retriever.models import (
    EvidenceItem,
    Findings,
    Outcome,
    QuestionPlan,
    Requirement,
    Retrieval,
    StopReason,
    Verification,
)
from git_repository_historian.retriever.retrieve import retrieve
from git_repository_historian.store.models import StoredCommit
from git_repository_historian.store.sync import IndexOptions
from git_repository_historian.wording import (
    BASIS_TEXTS,
    INTENT_TEXTS,
    NOTE_TEXTS,
    REQUIREMENT_TEXTS,
    note_text,
    path_text,
    person_text,
    target_text,
    visible,
)

LISTED: Final = 3

STOP_TEXTS: Final[Mapping[StopReason, str]] = {
    StopReason.REQUIREMENTS_MET: "every requirement was met",
    StopReason.CANDIDATES_RAN_OUT: "there were no more commits to read",
    StopReason.COMMIT_LIMIT: "the commit limit was reached",
    StopReason.TIME_LIMIT: "the time limit was reached",
}


def evidence_command(
    question: Annotated[str, typer.Argument(help="Question about the history, in plain words.")],
    *,
    repo: RepoOption = Path("."),
    path: Annotated[
        str | None,
        typer.Option("--path", help="File or folder the question is about."),
    ] = None,
    since: SinceOption = None,
    until: UntilOption = None,
    limit: LimitOption = DEFAULT_LIMIT,
    as_json: JsonOption = False,
    allow_path: AllowOption = None,
) -> None:
    def work() -> None:
        first, last = parse_date(since, "--since"), parse_date(until, "--until")
        with Console(stderr=True, highlight=False).status("Gathering evidence"):
            result = retrieve(
                repo,
                question,
                path=path,
                since=first,
                until=last,
                options=IndexOptions(allow_paths=tuple(allow_path or ())),
            )
        if as_json:
            print_json(result)
        else:
            _show(Console(highlight=False), result, limit)

    guarded(work)


def _show(console: Console, result: Retrieval, limit: int) -> None:
    _line(console, f"[bold]Read as[/] {escape(_plan(result.plan))}")
    if result.outcome is Outcome.TARGET_NEEDED:
        _line(console, "Name a file, folder or topic to answer this.")
    elif result.not_found is not None:
        asked = ", ".join(result.not_found.asked)
        searched = result.not_found.commits_searched
        _line(console, f"Nothing found for {escape(asked)} in {searched} commits.")
        if result.not_found.similar:
            similar = ", ".join(map(path_text, result.not_found.similar))
            _line(console, f"Similar paths: {escape(similar)}")
    else:
        _show_evidence(console, result, limit)
    for history_note in result.history_notes:
        text = NOTE_TEXTS[history_note.kind].format(count=history_note.count)
        _line(console, f"[yellow]{escape(text)}[/]")
    for note in result.notes:
        _line(console, f"[yellow]{escape(note_text(note))}[/]")


def _show_evidence(console: Console, result: Retrieval, limit: int) -> None:
    if result.searched:
        targets = ", ".join(target_text(item.target) for item in result.searched)
        _line(console, f"[bold]Searched[/] {escape(targets)}")
    if result.not_searched:
        others = ", ".join(target_text(item.target) for item in result.not_searched[:LISTED])
        count = len(result.not_searched)
        _line(console, f"[bold]Also possible, not searched:[/] {count}, such as {escape(others)}")
    if result.items:
        console.print(_commits(result.items[:limit]))
        show_hidden_rows(console, min(limit, len(result.items)), len(result.items), "commits")
    found = [line for finding in result.findings for line in _finding_lines(finding)]
    for line in found:
        _line(console, escape(line))
    if found:
        _line(console, "Weighted values, favouring recent work, are in brackets.")
    if result.leads:
        _line(console, f"[bold]Leads, not evidence:[/] {len(result.leads)}")
        for lead in result.leads[:LISTED]:
            state = "missing from Git" if lead.missing_from_git else lead.stored.visibility.value
            text = (
                f"{short_commit(lead.stored.commit.sha)} {_words(state)}: {_subject(lead.stored)}"
            )
            _line(console, f"  {escape(text)}")
    console.print(_requirements(result.requirements))
    if result.stop is not None:
        _line(
            console,
            f"Read {result.commits_read} commits and stopped because {STOP_TEXTS[result.stop]}.",
        )
    _line(console, "Requirements show how much evidence was found, not that an answer is correct.")


def _commits(items: Iterable[EvidenceItem]) -> Table:
    table = Table()
    for column in ("#", "Date", "Commit", "Checked", "Moved", "Found by", "Message"):
        table.add_column(column)
    for number, item in enumerate(items, start=1):
        commit = item.stored.commit
        checked = _words(item.verification.value)
        if item.verification is Verification.UNREADABLE:
            checked = f"{checked}: {_words(item.unreadable or '')}"
        found = [f"{family.value} {position}" for family, position in item.positions.items()]
        if item.required:
            found.insert(0, "required")
        table.add_row(
            str(number),
            commit.author.when.date().isoformat(),
            short_commit(commit.sha),
            checked,
            "-" if item.move is None else item.move.value,
            ", ".join(found),
            escape(_subject(item.stored)),
        )
    return table


def _requirements(requirements: Iterable[Requirement]) -> Table:
    table = Table()
    for column in ("Requirement", "Target", "Status", "Asked", "Exist", "Verified", "Commits"):
        table.add_column(column)
    for item in requirements:
        name = REQUIREMENT_TEXTS[item.kind]
        if item.reason_words:
            name += f" ({', '.join(item.reason_words)})"
        target = "-" if item.target is None else target_text(item.target)
        if item.file is not None and (item.target is None or item.target.path != item.file):
            target += f" in {path_text(item.file)}"
        commits = ", ".join(map(short_commit, item.commits[:LISTED]))
        if len(item.commits) > LISTED:
            commits += f" and {len(item.commits) - LISTED} more"
        table.add_row(
            escape(name),
            escape(target),
            _words(item.status.value),
            str(item.needed),
            str(item.available),
            str(item.found),
            commits or "-",
        )
    return table


def _finding_lines(finding: Findings) -> Iterable[str]:
    name = "the repository" if finding.target is None else target_text(finding.target)
    if finding.representative is not None:
        name = path_text(finding.representative.path)
    if finding.ownership is not None and finding.ownership.owners:
        owners = ", ".join(
            f"{person_text(owner.person)} {count_text(owner.commits)} commits, "
            f"{percent_text(owner.commit_share)}"
            for owner in finding.ownership.owners[:LISTED]
        )
        yield f"Most history in {name} ({BASIS_TEXTS[finding.ownership.basis]}): {owners}"
    if finding.partners is not None and finding.partners.partners:
        partners = ", ".join(
            f"{path_text(item.path)} {count_text(item.shared)}"
            for item in finding.partners.partners[:LISTED]
        )
        yield f"Changes together with {name}: {partners}"
    if finding.pairs is not None and finding.pairs.pairs:
        pairs = ", ".join(
            f"{path_text(item.first)} and {path_text(item.second)} {count_text(item.shared)}"
            for item in finding.pairs.pairs[:LISTED]
        )
        yield f"Change together inside {name}: {pairs}"


def _plan(plan: QuestionPlan) -> str:
    text = " and ".join(INTENT_TEXTS[intent] for intent in plan.intents)
    if plan.assumed:
        text += " (assumed)"
    if plan.since is not None:
        text += f", from {plan.since.date().isoformat()}"
    if plan.until is not None:
        text += f", up to {plan.until.date().isoformat()}"
    return text


def _subject(stored: StoredCommit) -> str:
    lines = stored.commit.message.text.strip().splitlines()
    return visible(lines[0]) if lines else "(no message)"


def _words(text: str) -> str:
    return text.replace("_", " ")


def _line(console: Console, text: str) -> None:
    console.print(visible(text), soft_wrap=True)
