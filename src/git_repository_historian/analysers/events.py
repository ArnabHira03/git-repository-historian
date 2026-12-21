from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from statistics import median
from typing import Final

from git_repository_historian.analysers.eligibility import Eligibility, eligibility
from git_repository_historian.analysers.evidence import build_evidence, counted_notes
from git_repository_historian.analysers.lineage import follow
from git_repository_historian.analysers.models import (
    Analyser,
    DependencyChangeDetail,
    Detection,
    Event,
    Events,
    EventTime,
    FileLineage,
    LargeChangeDetail,
    Link,
    ModuleSplitDetail,
    Moment,
    NoiseKind,
    Note,
    NoteKind,
    OwnershipShiftDetail,
    Person,
    ReleaseDetail,
    RestructureDetail,
    RevertDetail,
    Rule,
    Scale,
)
from git_repository_historian.analysers.noise import NoiseRules
from git_repository_historian.analysers.people import group_people
from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.analysers.weighting import DAY_SECONDS
from git_repository_historian.models import ChangeKind, CommitReferenceKind
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.models import CommitChanges, PathKey, Selection, Visibility

REACHABLE: Final = frozenset({Visibility.REACHABLE})
MAD_SCALE: Final = 0.6745
TAG_PREFIX: Final = "refs/tags/"
DETECTORS: Final = (
    Analyser.LARGE_CHANGE,
    Analyser.REVERT,
    Analyser.RESTRUCTURE,
    Analyser.MODULE_SPLIT,
    Analyser.DEPENDENCY_CHANGE,
    Analyser.OWNERSHIP_SHIFT,
    Analyser.RELEASE,
)


class _Target:
    __slots__ = ("folder", "lineage")

    def __init__(self, lineage: FileLineage | None, folder: str | None) -> None:
        self.lineage = lineage
        self.folder = None if folder is None else folder.strip("/")

    @property
    def whole(self) -> bool:
        return self.lineage is None and self.folder is None

    def selection(self, base: Selection) -> Selection:
        if self.lineage is not None:
            return replace(base, paths=self.lineage.names)
        if self.folder is not None:
            return replace(base, folders=frozenset({self.folder}))
        return base

    def holds(self, path: PathKey, author_seconds: int) -> bool:
        if self.lineage is not None:
            return self.lineage.holds(path, author_seconds)
        if self.folder is not None:
            return path.text is not None and path.text.startswith(self.folder + "/")
        return True

    def touched(self, item: CommitChanges) -> bool:
        return any(
            self.holds(path, item.author_seconds)
            for change in item.changes
            for path in (change.old_path, change.new_path)
            if path is not None
        )


@dataclass(frozen=True, slots=True)
class _Context:
    view: ReadView
    settings: AnalyserSettings
    base: Selection
    target: _Target

    def eligible(self, analyser: Analyser, *, area: bool = True) -> Eligibility:
        chosen = self.target.selection(self.base) if area else self.base
        return eligibility(self.view, analyser, self.settings, chosen)

    def touching(self, selection: Selection) -> Iterator[CommitChanges]:
        for item in self.view.commit_changes(selection):
            if item.changes and (self.target.lineage is None or self.target.touched(item)):
                yield item

    def detection(
        self,
        analyser: Analyser,
        found: list[Event],
        target: Eligibility | None,
        notes: Iterable[Note] = (),
        *,
        ran: bool = True,
        limit: int | None,
    ) -> Detection:
        shown = tuple(found if limit is None else found[:limit])
        supporting = (commit for event in found for commit in event.commits)
        if target is None:
            evidence = build_evidence(self.view.state(), supporting, notes=notes)
        else:
            evidence = build_evidence(
                self.view.state(),
                supporting,
                target.left_out,
                [*counted_notes(target.counted), *notes],
            )
        return Detection(analyser, ran, shown, len(found), evidence)


class _Baseline:
    __slots__ = ("centre", "cutoff", "minimum", "ordered", "spread", "typical")

    def __init__(self, values: Iterable[int], cutoff: float, minimum: int) -> None:
        self.ordered = sorted(values)
        logs = [math.log1p(value) for value in self.ordered]
        self.centre = median(logs)
        self.spread = median(abs(value - self.centre) for value in logs)
        self.typical = float(median(self.ordered))
        self.cutoff = cutoff
        self.minimum = minimum

    def measure(self, value: int) -> Scale:
        score: float | None = None
        threshold: float | None = None
        passed = value >= self.minimum
        if self.spread > 0:
            score = MAD_SCALE * (math.log1p(value) - self.centre) / self.spread
            threshold = math.expm1(self.centre + self.cutoff * self.spread / MAD_SCALE)
            passed = passed and score > self.cutoff
        percentile = 100 * bisect_right(self.ordered, value) / len(self.ordered)
        return Scale(value, passed, score, threshold, self.minimum, self.typical, percentile)


def _large_changes(context: _Context, limit: int | None) -> Detection:
    rules = context.settings.detectors.large_change
    whole = context.eligible(Analyser.LARGE_CHANGE, area=False)
    target = whole if context.target.whole else context.eligible(Analyser.LARGE_CHANGE)
    sizes = context.view.commit_sizes(whole.selection)
    notes: list[Note] = []
    if len(sizes) < rules.minimum_commits:
        notes.append(Note(NoteKind.TOO_FEW_COMMITS, len(sizes)))
        return context.detection(Analyser.LARGE_CHANGE, [], target, notes, ran=False, limit=limit)
    files = _Baseline((size.files for size in sizes), rules.cutoff, rules.minimum_files)
    counted_lines = [size.lines for size in sizes if size.files_without_lines == 0]
    lines: _Baseline | None = None
    if len(counted_lines) >= rules.minimum_commits:
        lines = _Baseline(counted_lines, rules.cutoff, rules.minimum_lines)
        if lines.spread == 0:
            notes.append(Note(NoteKind.NO_SPREAD_LINES))
    else:
        notes.append(Note(NoteKind.LINES_UNCHECKED, len(counted_lines)))
    if files.spread == 0:
        notes.append(Note(NoteKind.NO_SPREAD_FILES))
    inside: frozenset[str] | None = None
    if not context.target.whole:
        inside = frozenset(
            item.commit for item in context.touching(context.target.selection(whole.selection))
        )
    found: list[Event] = []
    for size in sizes:
        if inside is not None and size.commit not in inside:
            continue
        by_files = files.measure(size.files)
        by_lines = None
        if lines is not None and size.files_without_lines == 0:
            by_lines = lines.measure(size.lines)
        fired = [
            rule
            for rule, scale in ((Rule.LARGE_LINES, by_lines), (Rule.LARGE_FILES, by_files))
            if scale is not None and scale.passed
        ]
        if fired:
            found.append(
                Event(
                    Analyser.LARGE_CHANGE,
                    tuple(fired),
                    size.commit,
                    size.author_seconds,
                    EventTime.AUTHOR,
                    (size.commit,),
                    LargeChangeDetail(by_lines, by_files),
                )
            )
    found.sort(key=_large_order)
    return context.detection(Analyser.LARGE_CHANGE, found, target, notes, limit=limit)


def _large_order(event: Event) -> tuple[int, int, int, str]:
    detail = event.detail
    assert isinstance(detail, LargeChangeDetail)
    lines = detail.lines.value if detail.lines is not None else 0
    return (-lines, -detail.files.value, -event.seconds, event.commit)


def _reverts(context: _Context, limit: int | None) -> Detection:
    target = context.eligible(Analyser.REVERT)
    references = context.view.references(target.selection)
    if context.target.lineage is not None:
        allowed = frozenset(item.commit for item in context.touching(target.selection))
        references = tuple(item for item in references if item.commit in allowed)
    found = [
        Event(
            Analyser.REVERT,
            (Rule.REVERT_REFERENCE,),
            item.commit,
            item.author_seconds,
            EventTime.AUTHOR,
            (item.commit, item.target),
            RevertDetail(
                item.target, item.available, item.target_visibility, item.target_author_seconds
            ),
        )
        for item in references
        if item.kind is CommitReferenceKind.REVERTS
    ]
    found.sort(key=lambda event: (-event.seconds, event.commit))
    return context.detection(Analyser.REVERT, found, target, limit=limit)


@dataclass(frozen=True, slots=True)
class _Restructure:
    commit: str
    seconds: int
    moves: tuple[tuple[PathKey, PathKey], ...]
    changes: int
    rule: Rule


def _restructures(context: _Context, selection: Selection) -> list[_Restructure]:
    rules = context.settings.detectors.restructure
    found: list[_Restructure] = []
    for item in context.touching(selection):
        moves = tuple(
            (change.old_path, change.new_path)
            for change in item.changes
            if change.kind is ChangeKind.RENAMED
            and change.old_path is not None
            and change.new_path is not None
        )
        count = len(moves)
        if count >= rules.renames:
            rule = Rule.MANY_RENAMES
        elif count >= rules.some_renames and count / len(item.changes) >= rules.share:
            rule = Rule.MOSTLY_RENAMES
        else:
            continue
        found.append(_Restructure(item.commit, item.author_seconds, moves, len(item.changes), rule))
    return found


def _restructure_events(context: _Context, limit: int | None) -> Detection:
    target = context.eligible(Analyser.RESTRUCTURE)
    found = [
        Event(
            Analyser.RESTRUCTURE,
            (item.rule,),
            item.commit,
            item.seconds,
            EventTime.AUTHOR,
            (item.commit,),
            RestructureDetail(len(item.moves), item.changes, len(item.moves) / item.changes),
        )
        for item in _restructures(context, target.selection)
    ]
    found.sort(key=_restructure_order)
    return context.detection(Analyser.RESTRUCTURE, found, target, limit=limit)


def _restructure_order(event: Event) -> tuple[int, int, str]:
    detail = event.detail
    assert isinstance(detail, RestructureDetail)
    return (-detail.renames, -event.seconds, event.commit)


def _parent(path: PathKey) -> str | None:
    if path.text is None:
        return None
    return path.text.rpartition("/")[0]


def _ancestors(text: str) -> Iterator[str]:
    parts = text.split("/")[:-1]
    for end in range(1, len(parts) + 1):
        yield "/".join(parts[:end])


class _Live:
    __slots__ = ("_counts",)

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}

    def change(self, path: PathKey | None, step: int) -> None:
        if path is None or path.text is None:
            return
        for folder in _ancestors(path.text):
            self._counts[folder] = self._counts.get(folder, 0) + step

    def empty(self, folder: str) -> bool:
        return self._counts.get(folder, 0) <= 0


def _outermost(folders: Iterable[str]) -> tuple[str, ...]:
    ordered = sorted(set(folders))
    kept: list[str] = []
    for folder in ordered:
        if not any(folder.startswith(outer + "/") for outer in kept):
            kept.append(folder)
    return tuple(kept)


def _split(item: _Restructure, live: _Live, new_folders: int) -> list[ModuleSplitDetail]:
    targets: dict[str, list[str]] = {}
    moved: dict[str, int] = {}
    for old, new in item.moves:
        source, destination = _parent(old), _parent(new)
        if source is None or destination is None or destination in ("", source):
            continue
        if live.empty(destination):
            targets.setdefault(source, []).append(destination)
            moved[source] = moved.get(source, 0) + 1
    found: list[ModuleSplitDetail] = []
    for source, chosen in sorted(targets.items()):
        kept = _outermost(chosen)
        if len(kept) >= new_folders:
            found.append(ModuleSplitDetail(source, kept, moved[source]))
    return found


def _module_splits(context: _Context, limit: int | None) -> Detection:
    target = context.eligible(Analyser.MODULE_SPLIT)
    candidates = {item.commit: item for item in _restructures(context, target.selection)}
    found: list[Event] = []
    if candidates:
        new_folders = context.settings.detectors.module_split.new_folders
        live = _Live()
        rows = context.view.path_lineage(context.view.paths(), context.base.visibility)
        current: str | None = None
        pending: list[tuple[PathKey | None, int]] = []
        for row in rows:
            if row.commit != current:
                _apply(live, pending)
                pending = []
                current = row.commit
                item = candidates.get(row.commit)
                if item is not None:
                    found.extend(
                        Event(
                            Analyser.MODULE_SPLIT,
                            (Rule.SPLIT_FOLDER,),
                            item.commit,
                            item.seconds,
                            EventTime.AUTHOR,
                            (item.commit,),
                            detail,
                        )
                        for detail in _split(item, live, new_folders)
                    )
            if row.kind is ChangeKind.RENAMED:
                pending.extend(((row.old_path, -1), (row.new_path, 1)))
            elif row.kind is ChangeKind.ADDED:
                pending.append((row.new_path, 1))
            else:
                pending.append((row.old_path, -1))
    found.sort(key=_split_order)
    return context.detection(Analyser.MODULE_SPLIT, found, target, limit=limit)


def _apply(live: _Live, pending: list[tuple[PathKey | None, int]]) -> None:
    for path, step in pending:
        live.change(path, step)


def _split_order(event: Event) -> tuple[int, int, str]:
    detail = event.detail
    assert isinstance(detail, ModuleSplitDetail)
    return (-detail.moved, -event.seconds, event.commit)


def _month(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m")


def _dependency_event(
    items: list[tuple[CommitChanges, tuple[PathKey, ...]]], *, bot: bool
) -> Event:
    newest = items[-1][0]
    files = tuple(dict.fromkeys(path for _, paths in items for path in paths))
    return Event(
        Analyser.DEPENDENCY_CHANGE,
        (Rule.BOT_MONTH if bot else Rule.MANIFEST_CHANGED,),
        newest.commit,
        newest.author_seconds,
        EventTime.AUTHOR,
        tuple(item.commit for item, _ in items),
        DependencyChangeDetail(
            files, len(items), bot, _month(newest.author_seconds) if bot else None
        ),
    )


def _dependency_changes(context: _Context, limit: int | None) -> Detection:
    settings = context.settings
    target = context.eligible(Analyser.DEPENDENCY_CHANGE)
    manifests = NoiseRules(
        (
            *settings.detectors.dependency_change.manifests,
            *settings.noise.get(NoiseKind.LOCKFILES, ()),
        ),
        (),
        (),
        (),
    )
    bots = NoiseRules((), (), (), settings.noise.get(NoiseKind.AUTHORS, ()))
    authors = {identity.key: identity for identity in context.view.people()}
    found: list[Event] = []
    months: dict[str, list[tuple[CommitChanges, tuple[PathKey, ...]]]] = {}
    for item in context.touching(target.selection):
        paths = tuple(
            dict.fromkeys(
                path
                for change in item.changes
                for path in (change.new_path or change.old_path,)
                if path is not None
                and manifests.path_is_noise(path)
                and context.target.holds(path, item.author_seconds)
            )
        )
        if not paths:
            continue
        author = authors.get(item.author)
        if author is not None and bots.author_is_noise(author):
            months.setdefault(_month(item.author_seconds), []).append((item, paths))
        else:
            found.append(_dependency_event([(item, paths)], bot=False))
    found.extend(_dependency_event(items, bot=True) for items in months.values())
    found.sort(key=lambda event: (-event.seconds, event.commit))
    return context.detection(Analyser.DEPENDENCY_CHANGE, found, target, limit=limit)


@dataclass(frozen=True, slots=True)
class _Authored:
    commit: str
    person: Person
    seconds: int


def _top(rows: list[_Authored]) -> tuple[Person, float] | None:
    counts: dict[str, int] = {}
    persons: dict[str, Person] = {}
    for row in rows:
        counts[row.person.key] = counts.get(row.person.key, 0) + 1
        persons[row.person.key] = row.person
    ranked = sorted(counts.values(), reverse=True)
    if not ranked or (len(ranked) > 1 and ranked[0] == ranked[1]):
        return None
    key = next(key for key, count in counts.items() if count == ranked[0])
    return persons[key], ranked[0] / len(rows)


def _ownership_shifts(context: _Context, limit: int | None) -> Detection:
    rules = context.settings.detectors.ownership_shift
    view = context.view
    target = context.eligible(Analyser.OWNERSHIP_SHIFT)
    newest = view.newest_author_seconds(context.base.visibility)
    people = group_people(view.people())
    rows: list[tuple[str, int, int]]
    if context.target.lineage is not None:
        rows = [
            (item.commit, item.author, item.author_seconds)
            for item in context.touching(target.selection)
        ]
    else:
        rows = [
            (item.commit, item.author, item.author_seconds)
            for item in view.area_commits(target.selection)
        ]
    found: list[Event] = []
    if newest is not None and rows:
        span = rules.window_days * DAY_SECONDS
        windows: dict[int, list[_Authored]] = {}
        for commit, author, seconds in rows:
            windows.setdefault((newest - seconds) // span, []).append(
                _Authored(commit, people.of(author), seconds)
            )
        for index in sorted(windows):
            older, newer = windows.get(index + 1, []), windows[index]
            if min(len(older), len(newer)) < rules.minimum_commits:
                continue
            before, after = _top(older), _top(newer)
            if before is None or after is None or before[0].key == after[0].key:
                continue
            if after[1] < rules.minimum_share:
                continue
            gained = [row for row in newer if row.person.key == after[0].key]
            held = [row for row in older if row.person.key == before[0].key]
            first = min(gained, key=lambda row: (row.seconds, row.commit))
            found.append(
                Event(
                    Analyser.OWNERSHIP_SHIFT,
                    (Rule.NEW_TOP_HOLDER,),
                    first.commit,
                    first.seconds,
                    EventTime.AUTHOR,
                    tuple(row.commit for row in (*held, *gained)),
                    OwnershipShiftDetail(
                        before[0],
                        after[0],
                        before[1],
                        after[1],
                        len(older),
                        len(newer),
                        newest - (index + 1) * span,
                        newest - index * span,
                    ),
                )
            )
    found.sort(key=_shift_order)
    return context.detection(Analyser.OWNERSHIP_SHIFT, found, target, limit=limit)


def _shift_order(event: Event) -> tuple[float, int, str]:
    detail = event.detail
    assert isinstance(detail, OwnershipShiftDetail)
    return (-detail.after_share, -event.seconds, event.commit)


def _within(seconds: int, since: datetime | None, until: datetime | None) -> bool:
    for limit, later in ((since, True), (until, False)):
        if limit is None:
            continue
        if limit.utcoffset() is None:
            raise ValueError("dates need a time zone")
        bound = int(limit.timestamp())
        if (seconds < bound) if later else (seconds > bound):
            return False
    return True


def _releases(context: _Context, limit: int | None) -> Detection:
    pattern = context.settings.release_tags
    base = context.base
    found: list[Event] = []
    for tag in context.view.tags():
        if tag.name is None or tag.commit is None or tag.committer_seconds is None:
            continue
        name = tag.name.removeprefix(TAG_PREFIX)
        if (
            tag.visibility in base.visibility
            and pattern.fullmatch(name) is not None
            and _within(tag.committer_seconds, base.since, base.until)
        ):
            found.append(
                Event(
                    Analyser.RELEASE,
                    (Rule.VERSION_TAG,),
                    tag.commit,
                    tag.committer_seconds,
                    EventTime.COMMITTER,
                    (tag.commit,),
                    ReleaseDetail(name),
                )
            )
    found.sort(key=lambda event: (-event.seconds, event.commit))
    return context.detection(Analyser.RELEASE, found, None, limit=limit)


_RUNS: Final[dict[Analyser, Callable[[_Context, int | None], Detection]]] = {
    Analyser.LARGE_CHANGE: _large_changes,
    Analyser.REVERT: _reverts,
    Analyser.RESTRUCTURE: _restructure_events,
    Analyser.MODULE_SPLIT: _module_splits,
    Analyser.DEPENDENCY_CHANGE: _dependency_changes,
    Analyser.OWNERSHIP_SHIFT: _ownership_shifts,
    Analyser.RELEASE: _releases,
}


def _timeline(context: _Context, detections: Iterable[Detection]) -> tuple[Moment, ...]:
    shown = [event for detection in detections for event in detection.events]
    commits = {event.commit for event in shown}
    links: dict[str, list[Link]] = {}
    if commits:
        whole = replace(context.base, since=None, until=None)
        for reference in context.view.references(whole):
            if reference.commit in commits:
                links.setdefault(reference.commit, []).append(
                    Link(reference.kind, reference.commit, reference.target)
                )
    order = {detector: number for number, detector in enumerate(DETECTORS)}
    shown.sort(key=lambda event: (event.seconds, order[event.detector], event.commit))
    return tuple(Moment(event, tuple(links.get(event.commit, ()))) for event in shown)


def events(
    view: ReadView,
    settings: AnalyserSettings,
    *,
    path: PathKey | None = None,
    folder: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    visibility: frozenset[Visibility] = REACHABLE,
    detectors: Iterable[Analyser] = DETECTORS,
    limit: int | None = None,
) -> Events:
    if path is not None and folder is not None:
        raise ValueError("events need a path, a folder or neither, not both")
    if limit is not None and limit < 0:
        raise ValueError("the limit cannot be negative")
    chosen = tuple(dict.fromkeys(detectors))
    for detector in chosen:
        if detector not in _RUNS:
            raise ValueError(f"{detector} is not a detector")
    lineage: FileLineage | None = None
    if path is not None:
        (lineage,) = follow(view, [path], visibility)
    context = _Context(
        view,
        settings,
        Selection(since=since, until=until, visibility=visibility),
        _Target(lineage, folder),
    )
    detections = tuple(_RUNS[detector](context, limit) for detector in chosen)
    return Events(
        path,
        folder,
        detections,
        _timeline(context, detections),
        lineage,
        visibility != REACHABLE,
    )
