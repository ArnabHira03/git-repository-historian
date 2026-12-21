from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, fields, is_dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, Final

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from git_repository_historian.analysers.cochange import MINIMUM_SHARED, pairs, partners
from git_repository_historian.analysers.errors import AnalyserSettingsError
from git_repository_historian.analysers.events import DETECTORS, events
from git_repository_historian.analysers.models import (
    Analyser,
    DependencyChangeDetail,
    Detail,
    Evidence,
    Exclusion,
    LargeChangeDetail,
    ModuleSplitDetail,
    NoteKind,
    OwnershipShiftDetail,
    Person,
    ReleaseDetail,
    RestructureDetail,
    RevertDetail,
    Scale,
    Share,
    Weighted,
)
from git_repository_historian.analysers.ownership import ownership
from git_repository_historian.analysers.settings import load_settings
from git_repository_historian.redaction.errors import RedactionError
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.errors import StoreError
from git_repository_historian.store.models import PathKey, Visibility
from git_repository_historian.store.sync import IndexOptions, open_updated

ERROR_EXIT: Final = 1
INTERRUPTED_EXIT: Final = 130
DEFAULT_LIMIT: Final = 20
SHORT: Final = 10
REACHABLE: Final = frozenset({Visibility.REACHABLE})
EVERY_VISIBILITY: Final = frozenset(Visibility)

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

analyse_app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Measure ownership, files that change together and significant events.",
)

PathArgument = Annotated[
    str, typer.Argument(help="File or folder, relative to the top of the repository.")
]
RepoOption = Annotated[Path, typer.Option("--repo", "-C", help="Top folder of the repository.")]
SinceOption = Annotated[
    str | None, typer.Option("--since", help="Only commits from this date (ISO 8601).")
]
UntilOption = Annotated[
    str | None, typer.Option("--until", help="Only commits up to this date (ISO 8601).")
]
LeadsOption = Annotated[
    bool,
    typer.Option("--leads", help="Also count unreachable, not visible and gone commits."),
]
LimitOption = Annotated[int, typer.Option("--limit", min=0, help="Most rows to show.")]
JsonOption = Annotated[bool, typer.Option("--json", help="Print the result as JSON.")]
AllowOption = Annotated[
    list[Path] | None,
    typer.Option("--allow-path", help="Authorise a location outside the repository."),
]


class _Refused(Exception):
    pass


@dataclass(frozen=True, slots=True)
class _Request:
    repo: Path
    since: datetime | None
    until: datetime | None
    visibility: frozenset[Visibility]
    limit: int
    as_json: bool
    allow_paths: tuple[Path, ...]


@dataclass(frozen=True, slots=True)
class _Target:
    path: PathKey | None
    folder: str | None


def _date(text: str | None, name: str) -> datetime | None:
    if text is None:
        return None
    try:
        found = datetime.fromisoformat(text)
    except ValueError:
        raise _Refused(f"{name} is not an ISO 8601 date") from None
    return found if found.utcoffset() is not None else found.replace(tzinfo=UTC)


def _request(
    *,
    repo: Path,
    since: str | None,
    until: str | None,
    leads: bool,
    limit: int,
    as_json: bool,
    allow_path: list[Path] | None,
) -> _Request:
    return _Request(
        repo,
        _date(since, "--since"),
        _date(until, "--until"),
        EVERY_VISIBILITY if leads else REACHABLE,
        limit,
        as_json,
        tuple(allow_path or ()),
    )


def _clean(text: str) -> str:
    cleaned = text.strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.strip("/")


def _resolve(view: ReadView, text: str, *, whole: bool = False) -> _Target:
    cleaned = _clean(text)
    if cleaned in ("", "."):
        if whole:
            return _Target(None, None)
        raise _Refused("name a file or folder inside the repository")
    known = view.paths()
    key = PathKey(cleaned)
    if key in known:
        return _Target(key, None)
    prefix = cleaned + "/"
    if any(path.text is not None and path.text.startswith(prefix) for path in known):
        return _Target(None, cleaned)
    raise _Refused(f"no file or folder named {cleaned} is in the index")


def _run(request: _Request, work: Callable[[ReadView], Any]) -> Any:
    with (
        open_updated(request.repo, IndexOptions(allow_paths=request.allow_paths)) as index,
        index.read_view() as view,
    ):
        return work(view)


def _guarded(request: Callable[[], None]) -> None:
    errors = Console(stderr=True, highlight=False)
    try:
        request()
    except (_Refused, AnalyserSettingsError, StoreError, RedactionError, ValueError) as error:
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


def _print_json(result: Any) -> None:
    typer.echo(json.dumps(plain(result), indent=2, ensure_ascii=False))


def _path(path: PathKey | None) -> str:
    if path is None:
        return "-"
    if path.text is None:
        return f"hidden path {path.fingerprint}"
    return path.text


def _people(count: int) -> str:
    return "1 person" if count == 1 else f"{count} people"


def _person(person: Person) -> str:
    return person.name or person.email or f"person {person.key}"


def _count(value: Weighted) -> str:
    return f"{value.unweighted} ({value.weighted:.1f})"


def _percent(share: Share) -> str:
    return f"{share.unweighted:.0%} ({share.weighted:.0%})"


def _day(seconds: int | None) -> str:
    if seconds is None:
        return "-"
    return datetime.fromtimestamp(seconds, UTC).date().isoformat()


def _short(commit: str) -> str:
    return commit[:SHORT]


def _show_evidence(console: Console, evidence: Evidence, heading: str = "Evidence") -> None:
    left_out = ", ".join(
        f"{count} {kind.value.replace('_', ' ')}"
        for kind, count in evidence.left_out.items()
        if count and kind is not Exclusion.VISIBILITY
    )
    console.print(
        f"[bold]{escape(heading)}[/] {evidence.level.value}, "
        f"{len(evidence.commits)} commits behind it"
        + (f"; left out: {escape(left_out)}" if left_out else ""),
        soft_wrap=True,
    )
    for note in evidence.notes:
        text = NOTE_TEXTS.get(note.kind, note.kind.value).format(count=note.count)
        console.print(f"[yellow]{escape(text)}[/]", soft_wrap=True)


def _leads(console: Console, leads: bool) -> None:
    if leads:
        console.print("[yellow]Counts include commits outside the reachable history.[/]")


def _shown(console: Console, shown: int, found: int, what: str) -> None:
    if shown < found:
        console.print(f"Showing {shown} of {found} {what}. Use --limit to see more.")


@analyse_app.command("ownership")
def ownership_command(
    path: PathArgument,
    *,
    repo: RepoOption = Path("."),
    since: SinceOption = None,
    until: UntilOption = None,
    leads: LeadsOption = False,
    limit: LimitOption = DEFAULT_LIMIT,
    as_json: JsonOption = False,
    allow_path: AllowOption = None,
) -> None:
    def work() -> None:
        request = _request(
            repo=repo,
            since=since,
            until=until,
            leads=leads,
            limit=limit,
            as_json=as_json,
            allow_path=allow_path,
        )
        settings = load_settings()

        def measure(view: ReadView) -> Any:
            target = _resolve(view, path)
            return ownership(
                view,
                settings,
                path=target.path,
                folder=target.folder,
                since=request.since,
                until=request.until,
                visibility=request.visibility,
                limit=request.limit,
            )

        result = _run(request, measure)
        if request.as_json:
            _print_json(result)
            return
        console = Console(highlight=False)
        name = _path(result.path) if result.path is not None else f"{result.folder}/"
        console.print(
            f"[bold]Ownership of[/] {escape(name)}: {_count(result.commits)} commits, "
            f"{_people(result.people)}",
            soft_wrap=True,
        )
        if result.concentration is not None:
            console.print(
                f"Top person holds {_percent(result.concentration.top)} of commits; "
                f"the majority is held by {_people(result.concentration.majority_unweighted)}",
                soft_wrap=True,
            )
        table = Table()
        for column in ("Person", "Commits", "Share", "Lines", "Line share", "Last commit"):
            table.add_column(column)
        for owner in result.owners:
            table.add_row(
                escape(_person(owner.person)),
                _count(owner.commits),
                _percent(owner.commit_share),
                str(owner.added_lines.unweighted + owner.deleted_lines.unweighted),
                _percent(owner.line_share),
                _day(owner.last_author_seconds),
            )
        console.print(table)
        _shown(console, len(result.owners), result.people, "people")
        console.print("Weighted values, favouring recent work, are in brackets.")
        _leads(console, result.leads)
        _show_evidence(console, result.evidence)

    _guarded(work)


@analyse_app.command("cochange")
def cochange_command(
    path: PathArgument,
    *,
    repo: RepoOption = Path("."),
    with_pairs: Annotated[
        bool, typer.Option("--pairs", help="Pairs of files inside the folder instead.")
    ] = False,
    minimum_shared: Annotated[
        int, typer.Option("--minimum-shared", min=1, help="Fewest shared commits to report.")
    ] = MINIMUM_SHARED,
    since: SinceOption = None,
    until: UntilOption = None,
    leads: LeadsOption = False,
    limit: LimitOption = DEFAULT_LIMIT,
    as_json: JsonOption = False,
    allow_path: AllowOption = None,
) -> None:
    def work() -> None:
        request = _request(
            repo=repo,
            since=since,
            until=until,
            leads=leads,
            limit=limit,
            as_json=as_json,
            allow_path=allow_path,
        )
        settings = load_settings()

        def measure(view: ReadView) -> Any:
            target = _resolve(view, path)
            if with_pairs:
                if target.folder is None:
                    raise _Refused("--pairs needs a folder")
                return pairs(
                    view,
                    settings,
                    target.folder,
                    since=request.since,
                    until=request.until,
                    visibility=request.visibility,
                    minimum_shared=minimum_shared,
                    limit=request.limit,
                )
            return partners(
                view,
                settings,
                path=target.path,
                folder=target.folder,
                since=request.since,
                until=request.until,
                visibility=request.visibility,
                minimum_shared=minimum_shared,
                limit=request.limit,
            )

        result = _run(request, measure)
        if request.as_json:
            _print_json(result)
            return
        console = Console(highlight=False)
        table = Table()
        if with_pairs:
            console.print(
                f"[bold]Files in[/] {escape(result.folder)}/ [bold]that change together[/]",
                soft_wrap=True,
            )
            for column in ("First", "Second", "Shared", "Second given first", "First given second"):
                table.add_column(column)
            for pair in result.pairs:
                table.add_row(
                    escape(_path(pair.first)),
                    escape(_path(pair.second)),
                    _count(pair.shared),
                    _percent(pair.second_given_first),
                    _percent(pair.first_given_second),
                )
            rows, what = len(result.pairs), "pairs"
        else:
            name = _path(result.path) if result.path is not None else f"{result.folder}/"
            console.print(
                f"[bold]Files that change with[/] {escape(name)}: "
                f"{_count(result.target_commits)} commits",
                soft_wrap=True,
            )
            for column in ("File", "Shared", "Its commits", "With target", "Target with it"):
                table.add_column(column)
            for partner in result.partners:
                table.add_row(
                    escape(_path(partner.path)),
                    _count(partner.shared),
                    _count(partner.commits),
                    _percent(partner.partner_given_target),
                    _percent(partner.target_given_partner),
                )
            rows, what = len(result.partners), "files"
        console.print(table)
        _shown(console, rows, result.found, what)
        console.print("Weighted values, favouring recent work, are in brackets.")
        _leads(console, result.leads)
        _show_evidence(console, result.evidence)

    _guarded(work)


def _scale(scale: Scale, unit: str) -> str:
    text = f"{scale.value:,} {unit}"
    if scale.threshold is not None:
        text += f", threshold {scale.threshold:,.0f}"
    else:
        text += f", minimum {scale.minimum:,}"
    return f"{text}, median {scale.median:,.0f}, {scale.percentile:.1f}th percentile"


def describe(detail: Detail) -> str:
    if isinstance(detail, LargeChangeDetail):
        parts = [_scale(detail.files, "files")]
        if detail.lines is not None:
            parts.insert(0, _scale(detail.lines, "lines"))
        return "; ".join(parts)
    if isinstance(detail, RevertDetail):
        missing = " (not in the index)" if detail.visibility is None else ""
        return f"reverts {_short(detail.reverted)}{missing}"
    if isinstance(detail, RestructureDetail):
        return f"{detail.renames} of {detail.changes} changes are renames"
    if isinstance(detail, ModuleSplitDetail):
        targets = ", ".join(f"{target}/" for target in detail.targets)
        return f"{detail.source or '.'}/ split into {targets} ({detail.moved} files)"
    if isinstance(detail, DependencyChangeDetail):
        files = ", ".join(_path(path) for path in detail.files)
        if detail.bot:
            return f"{detail.commits} bot commits in {detail.month}: {files}"
        return files
    if isinstance(detail, OwnershipShiftDetail):
        return (
            f"{_person(detail.before)} ({detail.before_share:.0%}) to "
            f"{_person(detail.after)} ({detail.after_share:.0%})"
        )
    assert isinstance(detail, ReleaseDetail)
    return detail.name


def _detectors(chosen: Iterable[str] | None) -> tuple[Analyser, ...]:
    if not chosen:
        return DETECTORS
    names = {detector.value: detector for detector in DETECTORS}
    found: list[Analyser] = []
    for name in chosen:
        detector = names.get(name.replace("-", "_"))
        if detector is None:
            raise _Refused(f"{name} is not a detector; choose from {', '.join(names)}")
        found.append(detector)
    return tuple(found)


@analyse_app.command("events")
def events_command(
    path: Annotated[
        str,
        typer.Argument(help="File or folder, relative to the top of the repository, or '.'."),
    ] = ".",
    *,
    repo: RepoOption = Path("."),
    detector: Annotated[
        list[str] | None, typer.Option("--detector", help="Run only this detector.")
    ] = None,
    since: SinceOption = None,
    until: UntilOption = None,
    leads: LeadsOption = False,
    limit: LimitOption = DEFAULT_LIMIT,
    as_json: JsonOption = False,
    allow_path: AllowOption = None,
) -> None:
    def work() -> None:
        request = _request(
            repo=repo,
            since=since,
            until=until,
            leads=leads,
            limit=limit,
            as_json=as_json,
            allow_path=allow_path,
        )
        chosen = _detectors(detector)
        settings = load_settings()

        def measure(view: ReadView) -> Any:
            target = _resolve(view, path, whole=True)
            return events(
                view,
                settings,
                path=target.path,
                folder=target.folder,
                since=request.since,
                until=request.until,
                visibility=request.visibility,
                detectors=chosen,
                limit=request.limit,
            )

        result = _run(request, measure)
        if request.as_json:
            _print_json(result)
            return
        console = Console(highlight=False)
        if result.path is not None:
            name = _path(result.path)
        elif result.folder is not None:
            name = f"{result.folder}/"
        else:
            name = "the whole repository"
        console.print(f"[bold]Events in[/] {escape(name)}", soft_wrap=True)
        table = Table()
        for column in ("Date", "Detector", "Commit", "Measured", "Links"):
            table.add_column(column)
        for moment in result.timeline:
            event = moment.event
            table.add_row(
                _day(event.seconds),
                event.detector.value.replace("_", " "),
                _short(event.commit),
                escape(describe(event.detail)),
                ", ".join(f"{link.kind.value} {_short(link.target)}" for link in moment.links),
            )
        console.print(table)
        for detection in result.detections:
            label = detection.detector.value.replace("_", " ")
            if not detection.ran:
                status = "did not run"
            elif len(detection.events) < detection.found:
                status = f"{len(detection.events)} of {detection.found} shown"
            else:
                status = f"{detection.found} found"
            _show_evidence(console, detection.evidence, f"{label.capitalize()}: {status};")
        _leads(console, result.leads)

    _guarded(work)
