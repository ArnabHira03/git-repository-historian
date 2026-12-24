from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Annotated, Final

import typer
from rich.console import Console
from rich.markup import escape

from git_repository_historian.answerer.answer import answer
from git_repository_historian.answerer.models import (
    Answer,
    AnswerCommit,
    CitationStatus,
    Claim,
    ModelUse,
)
from git_repository_historian.answerer.settings import AnswererSettings, load_settings
from git_repository_historian.command_common import (
    AllowOption,
    JsonOption,
    QuestionArgument,
    QuestionPathOption,
    RefusedError,
    RepoOption,
    SinceOption,
    UntilOption,
    guarded,
    parse_date,
    print_json,
    read_as,
    short_commit,
)
from git_repository_historian.llm.models import DEFAULT_MODEL, ChatModel
from git_repository_historian.retriever.models import Intent
from git_repository_historian.retriever.retrieve import retrieve
from git_repository_historian.store.sync import IndexOptions
from git_repository_historian.wording import path_text, target_text, visible

SECTION_TITLES: Final[Mapping[Intent, str]] = {
    Intent.CHANGES_TOGETHER: "What changes together",
    Intent.OWNERSHIP: "Who has the most history",
}
CITATION_TEXTS: Final[Mapping[CitationStatus, str]] = {
    CitationStatus.NOT_CHECKED: "Citations not yet checked against Git.",
    CitationStatus.PARTLY_CHECKED: "Citations partly checked against Git.",
    CitationStatus.CHECKED: "Citations checked against Git.",
}


def ask_command(
    question: QuestionArgument,
    *,
    repo: RepoOption = Path("."),
    path: QuestionPathOption = None,
    since: SinceOption = None,
    until: UntilOption = None,
    allow_path: AllowOption = None,
    as_json: JsonOption = False,
    model: Annotated[
        str | None,
        typer.Option("--model", help=f"Installed Ollama model to use instead of {DEFAULT_MODEL}."),
    ] = None,
    no_model: Annotated[
        bool,
        typer.Option("--no-model", help="Show the key commits and counts without using a model."),
    ] = False,
) -> None:
    def work() -> None:
        if no_model and model is not None:
            raise RefusedError("use either --model or --no-model")
        name = DEFAULT_MODEL if model is None else model.strip()
        if not name:
            raise RefusedError("--model needs the name of a model")
        first, last = parse_date(since, "--since"), parse_date(until, "--until")
        settings = load_settings()
        with Console(stderr=True, highlight=False).status("Gathering evidence") as shown:
            found = retrieve(
                repo,
                question,
                path=path,
                since=first,
                until=last,
                options=IndexOptions(allow_paths=tuple(allow_path or ())),
            )
            shown.update("Writing the answer")
            result = answer(found, None if no_model else local_model(name, settings), settings)
        if as_json:
            print_json(result)
        else:
            _show(Console(highlight=False, emoji=False), result)

    guarded(work)


def local_model(name: str, settings: AnswererSettings) -> ChatModel:
    from git_repository_historian.llm.ollama import OllamaModel

    return OllamaModel(name, maximum_output=settings.reply_tokens)


def _show(console: Console, result: Answer) -> None:
    labels = {commit.sha: commit.label for commit in result.commits}
    asked = read_as(result.intents, result.assumed, result.since, result.until)
    _line(console, f"[bold]Read as:[/] {escape(asked)}")
    if result.message is not None:
        _line(console, escape(result.message))
    if result.similar:
        _line(console, f"Similar paths: {escape(', '.join(map(path_text, result.similar)))}")
    if result.searched:
        targets = ", ".join(map(target_text, result.searched))
        _line(console, f"[bold]Searched:[/] {escape(targets)}")
    facts = [_claim(claim, labels) for claim in result.facts]
    facts.extend(
        f'Stated reason: "{" ".join(quote.text.split())}"{_cited((quote.commit,), labels)}'
        for quote in result.reasons
    )
    _block(console, "Facts", facts)
    if result.no_reason_found:
        _block(console, "Reason", ["The evidence shown to the model gives no reason."])
    _block(console, "Inference", (_claim(claim, labels) for claim in result.inferences))
    for section in result.sections:
        title = SECTION_TITLES[section.intent]
        _block(console, title, (_claim(claim, labels) for claim in section.statements))
    _block(console, "Missing information", result.missing)
    _block(console, "Notes", result.notes)
    if result.problem is not None and result.problem.command is not None:
        _line(console, f"To fix this, run: {escape(result.problem.command)}")
    if result.commits:
        _heading(console, "Commits")
        width = max(len(commit.label) for commit in result.commits)
        for commit in result.commits:
            _line(console, escape(_commit(commit, width)))
    ending = [] if result.use is None else [_use(result.use)]
    if any(commit.cited for commit in result.commits):
        ending.append(CITATION_TEXTS[result.citations.status])
    if ending:
        console.print()
    for text in ending:
        _line(console, escape(text))


def _claim(claim: Claim, labels: Mapping[str, str]) -> str:
    return claim.text + _cited(claim.commits, labels)


def _cited(commits: Iterable[str], labels: Mapping[str, str]) -> str:
    found = ", ".join(labels[commit] for commit in commits)
    return f" [{found}]" if found else ""


def _commit(commit: AnswerCommit, width: int) -> str:
    subject = commit.subject or "(no message)"
    return f"{commit.label:<{width}}  {short_commit(commit.sha)}  {commit.date}  {subject}"


def _use(use: ModelUse) -> str:
    return (
        f"Model: {use.model}, {use.seconds:.0f} s, "
        f"{use.input_tokens:,} tokens read and {use.output_tokens:,} written."
    )


def _heading(console: Console, title: str) -> None:
    console.print()
    _line(console, f"[bold]{title}[/]")


def _block(console: Console, title: str, lines: Iterable[str]) -> None:
    found = list(lines)
    if not found:
        return
    _heading(console, title)
    for text in found:
        _line(console, f"- {escape(text)}")


def _line(console: Console, text: str) -> None:
    console.print(visible(text), soft_wrap=True)
