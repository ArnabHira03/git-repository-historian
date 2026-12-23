from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime
from itertools import chain, zip_longest
from typing import Final

from git_repository_historian.analysers.cochange import pairs, partners
from git_repository_historian.analysers.events import events
from git_repository_historian.analysers.lineage import follow
from git_repository_historian.analysers.models import Analyser, Event, Events, FileLineage, Partner
from git_repository_historian.analysers.ownership import ownership
from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.retriever.fusion import best_positions, first_ranking, fused_score
from git_repository_historian.retriever.models import (
    EvidenceItem,
    Expected,
    Family,
    Findings,
    Intent,
    Lead,
    Note,
    NoteKind,
    QuestionPlan,
    Representative,
    RequirementKind,
    Target,
    TargetKind,
)
from git_repository_historian.retriever.paths import FileNames, stem
from git_repository_historian.retriever.representatives import by_words, topic_files
from git_repository_historian.retriever.requirements import reasons_in
from git_repository_historian.retriever.settings import RetrieverSettings
from git_repository_historian.retriever.targets import Resolution
from git_repository_historian.retriever.terms import tiers
from git_repository_historian.store.aggregates import SEARCH_LIMIT, ReadView
from git_repository_historian.store.models import (
    CodeSide,
    PathKey,
    Search,
    SearchOrder,
    Selection,
    StoredCommit,
    Visibility,
)
from git_repository_historian.store.search import MAXIMUM_LIMIT

FAMILIES: Final = {
    Intent.WHY_EXISTS: frozenset({Family.MESSAGE, Family.CONTENT}),
    Intent.WHEN_CHANGED: frozenset({Family.STRUCTURE, Family.MESSAGE, Family.CONTENT}),
    Intent.EVOLUTION: frozenset({Family.STRUCTURE, Family.MESSAGE, Family.CONTENT}),
    Intent.CHANGES_TOGETHER: frozenset({Family.PARTNERS}),
    Intent.OWNERSHIP: frozenset[Family](),
}
EVENTS: Final = {
    Intent.WHEN_CHANGED: (
        Analyser.LARGE_CHANGE,
        Analyser.RESTRUCTURE,
        Analyser.MODULE_SPLIT,
        Analyser.REVERT,
        Analyser.DEPENDENCY_CHANGE,
    ),
    Intent.EVOLUTION: (Analyser.RESTRUCTURE, Analyser.MODULE_SPLIT, Analyser.LARGE_CHANGE),
}
TOP_EVENTS: Final = {Intent.WHEN_CHANGED: 3, Intent.EVOLUTION: 10}
TOP_PARTNERS: Final = 3
REQUIREMENTS: Final = {
    Intent.WHY_EXISTS: (RequirementKind.INTRODUCTION, RequirementKind.REASON),
    Intent.WHEN_CHANGED: (RequirementKind.TOP_EVENTS,),
    Intent.EVOLUTION: (RequirementKind.STRUCTURE_EVENTS,),
    Intent.CHANGES_TOGETHER: (RequirementKind.SHARED_COMMITS,),
    Intent.OWNERSHIP: (RequirementKind.OWNERSHIP_RESULT,),
}
SHARED_COMMITS: Final = 2
LISTED_PARTNERS: Final = 10
EXPLANATIONS: Final = 3
MAXIMUM_LEADS: Final = 20
COUNTED_LINES: Final = 200

_REACHABLE: Final = frozenset({Visibility.REACHABLE})
_ELSEWHERE: Final = frozenset(Visibility) - _REACHABLE
_NEEDS_FILES: Final = frozenset(Intent) - {Intent.WHY_EXISTS}


@dataclass(frozen=True, slots=True)
class Gathered:
    items: tuple[EvidenceItem, ...]
    leads: tuple[Lead, ...]
    findings: tuple[Findings, ...]
    expected: tuple[Expected, ...]
    notes: tuple[Note, ...]


@dataclass(slots=True)
class _Signals:
    target: Target | None
    rankings: dict[Family, list[tuple[str, ...]]] = field(default_factory=dict)
    expected: list[Expected] = field(default_factory=list)
    findings: list[Findings] = field(default_factory=list)
    leads: list[str] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    cut: bool = False

    def add(self, family: Family, ranking: Iterable[str]) -> None:
        self.rankings.setdefault(family, []).append(tuple(dict.fromkeys(ranking)))

    @property
    def commits(self) -> set[str]:
        ranked = chain.from_iterable(chain.from_iterable(self.rankings.values()))
        return {*ranked, *chain.from_iterable(item.required for item in self.expected)}


@dataclass(frozen=True, slots=True)
class _Scope:
    path: PathKey | None = None
    folder: str | None = None
    representative: Representative | None = None


def gather(
    view: ReadView,
    plan: QuestionPlan,
    resolution: Resolution,
    settings: RetrieverSettings,
    analyser_settings: AnalyserSettings,
) -> Gathered:
    recipes = _Recipes(view, plan, settings, analyser_settings)
    targets = [item.target for item in resolution.searched]
    signals = [recipes.run(target) for target in targets]
    if not targets and not resolution.required_commits and not resolution.lead_commits:
        signals = [recipes.run(None)]

    wanted = dict.fromkeys(
        (
            *resolution.required_commits,
            *chain.from_iterable(sorted(item.commits) for item in signals),
            *resolution.lead_commits,
            *chain.from_iterable(item.leads for item in signals),
        )
    )
    loaded = {item.commit.sha: item for item in view.load_commits(wanted)}
    for item in signals:
        _add_explanations(item, plan, loaded, settings)

    required = {
        *resolution.required_commits,
        *(commit for item in signals for need in item.expected for commit in need.required),
    }
    positions = {
        family: best_positions(
            chain.from_iterable(item.rankings.get(family, ()) for item in signals)
        )
        for family in Family
    }
    members = [(item.target, item.commits, frozenset(item.leads)) for item in signals]
    items: list[EvidenceItem] = []
    leads: list[Lead] = []
    for commit in wanted:
        stored = loaded.get(commit)
        if stored is None:
            continue
        matched = tuple(
            target
            for target, ranked, led in members
            if target is not None and (commit in ranked or commit in led)
        )
        if stored.visibility is not Visibility.REACHABLE:
            leads.append(Lead(stored, matched))
            continue
        found = {family: ranks[commit] for family, ranks in positions.items() if commit in ranks}
        score = fused_score(found, settings.fusion_constant)
        items.append(EvidenceItem(stored, matched, found, score, commit in required))
    return Gathered(
        first_ranking(items),
        tuple(leads[:MAXIMUM_LEADS]),
        tuple(chain.from_iterable(item.findings for item in signals)),
        (
            *chain.from_iterable(item.expected for item in signals),
            *_not_covered(plan, resolution, signals),
        ),
        tuple(chain.from_iterable(item.notes for item in signals)),
    )


def _not_covered(
    plan: QuestionPlan, resolution: Resolution, signals: list[_Signals]
) -> Iterator[Expected]:
    if not signals:
        named = resolution.required_commits
        for intent in plan.intents:
            if intent is Intent.WHY_EXISTS:
                yield Expected(intent, RequirementKind.REASON, groups=(named,), required=named)
            elif intent in EVENTS:
                (kind,) = REQUIREMENTS[intent]
                yield Expected(
                    intent,
                    kind,
                    groups=tuple((commit,) for commit in named),
                    required=named,
                    asked=len(named),
                )
            else:
                yield from _impossible(intent, None)
        return
    for item in signals:
        covered = {need.intent for need in item.expected if need.kind in REQUIREMENTS[need.intent]}
        for intent in plan.intents:
            if intent not in covered:
                yield from _impossible(intent, item.target)
        introducing = _introducing(plan)
        if item.target is None and introducing is Intent.WHEN_CHANGED:
            yield Expected(introducing, RequirementKind.INTRODUCTION, possible=False)


def _introducing(plan: QuestionPlan) -> Intent | None:
    if Intent.WHY_EXISTS in plan.intents:
        return Intent.WHY_EXISTS
    if plan.introduction and Intent.WHEN_CHANGED in plan.intents:
        return Intent.WHEN_CHANGED
    return None


def _impossible(intent: Intent, target: Target | None) -> Iterator[Expected]:
    for kind in REQUIREMENTS[intent]:
        yield Expected(intent, kind, target, possible=False)


def _add_explanations(
    signals: _Signals,
    plan: QuestionPlan,
    loaded: dict[str, StoredCommit],
    settings: RetrieverSettings,
) -> None:
    if Intent.WHY_EXISTS not in plan.intents or signals.target is None:
        return
    positions = {family: best_positions(ranks) for family, ranks in signals.rankings.items()}
    scores = {
        commit: fused_score(
            {family: ranks[commit] for family, ranks in positions.items() if commit in ranks},
            settings.fusion_constant,
        )
        for commit in signals.commits
    }
    explaining = [
        commit
        for commit in sorted(scores, key=lambda commit: (-scores[commit], commit))
        if (stored := loaded.get(commit)) is not None
        and stored.visibility is Visibility.REACHABLE
        and reasons_in(stored.commit.message.text, settings.reason_words)
    ]
    signals.expected.append(
        Expected(
            Intent.WHY_EXISTS,
            RequirementKind.REASON,
            signals.target,
            groups=(tuple(explaining),),
            required=tuple(explaining[:EXPLANATIONS]),
        )
    )


class _Recipes:
    __slots__ = (
        "_analysers",
        "_families",
        "_files",
        "_names",
        "_plan",
        "_settings",
        "_since",
        "_until",
        "_view",
    )

    def __init__(
        self,
        view: ReadView,
        plan: QuestionPlan,
        settings: RetrieverSettings,
        analyser_settings: AnalyserSettings,
    ) -> None:
        self._view = view
        self._plan = plan
        self._settings = settings
        self._analysers = analyser_settings
        self._since: datetime | None = plan.since
        self._until: datetime | None = plan.until
        self._names = FileNames(view)
        self._families = frozenset(family for intent in plan.intents for family in FAMILIES[intent])
        self._files = {item.commit: item.files for item in view.commit_sizes()}

    def run(self, target: Target | None) -> _Signals:
        found = _Signals(target)
        topical: frozenset[str] | None = None
        if target is None:
            scopes: tuple[_Scope, ...] = (_Scope(),)
        elif target.kind is TargetKind.FILE:
            scopes = (_Scope(path=target.path),)
        elif target.kind is TargetKind.FOLDER:
            scopes = (_Scope(folder=target.text),)
        else:
            scopes, topical = self._topic_scopes(target, found)
        if target is not None:
            if target.kind in (TargetKind.FILE, TargetKind.FOLDER):
                self._area(target, scopes[0], found)
            else:
                self._topic(target, scopes, found)
        if not _NEEDS_FILES.isdisjoint(self._plan.intents) or topical is not None:
            self._analyse(scopes, topical, found)
        if found.cut:
            found.notes.append(Note(NoteKind.SEARCH_CUT, SEARCH_LIMIT, target))
        return found

    def _topic_scopes(
        self, target: Target, found: _Signals
    ) -> tuple[tuple[_Scope, ...], frozenset[str]]:
        chosen = topic_files(self._view, target, self._plan, self._settings, self._analysers)
        found.notes.extend(chosen.notes)
        if not chosen.files:
            found.findings.append(Findings(target))
        return tuple(_Scope(item.path, None, item) for item in chosen.files), chosen.commits

    def _topic(self, target: Target, scopes: tuple[_Scope, ...], found: _Signals) -> None:
        chosen = tiers(target.text or "", words=by_words(target, self._plan), any_word=True)
        exact = [tier for tier in chosen if not tier[0].any_word]
        used = tuple(chain.from_iterable(chosen))
        for tier in chosen:
            messages = [commit for search in tier for commit in self._messages(search, found)]
            code = [commit for search in tier for commit in self._code(search, found)]
            if Family.MESSAGE in self._families:
                found.add(Family.MESSAGE, messages)
            if Family.CONTENT in self._families:
                found.add(Family.CONTENT, code)
        files = follow(self._view, [scope.path for scope in scopes if scope.path is not None])
        if files and by_words(target, self._plan):
            held = frozenset(chain.from_iterable(item.names for item in files))
            near = frozenset(self._focused(Selection(paths=held), None))
            for messages, code in self._narrowed(near, held):
                found.add(Family.MESSAGE, messages[:SEARCH_LIMIT])
                found.add(Family.CONTENT, code[:SEARCH_LIMIT])
        if target.kind is TargetKind.NAME:
            about = frozenset(chain.from_iterable(chain.from_iterable(found.rankings.values())))
            for messages, code in self._narrowed(about, None, names=False):
                found.add(Family.MESSAGE, messages[:SEARCH_LIMIT])
                found.add(Family.CONTENT, code[:SEARCH_LIMIT])
        if Family.CONTENT in self._families:
            keys = {key for search in used for key in self._view.matching_paths(search).items}
            if keys:
                focused = self._focused(Selection(paths=frozenset(keys)), None)
                found.add(Family.CONTENT, focused[:SEARCH_LIMIT])
        for search in used:
            led = self._view.matching_messages(
                search, visibility=_ELSEWHERE, since=self._since, until=self._until
            )
            coded = self._view.matching_code(
                search, visibility=_ELSEWHERE, since=self._since, until=self._until
            )
            found.leads.extend(item.commit for item in led.items)
            found.leads.extend(item.commit for item in coded.items)
        introduced = self._edge(exact, CodeSide.ADDED, SearchOrder.OLDEST)
        self._introduction(target, introduced, found)
        if Intent.WHEN_CHANGED in self._plan.intents:
            removed = self._edge(exact, CodeSide.DELETED, SearchOrder.NEWEST)
            found.add(Family.STRUCTURE, (*_present(introduced), *_present(removed)))

    def _area(self, target: Target, scope: _Scope, found: _Signals) -> None:
        lineage: FileLineage | None = None
        if scope.path is not None:
            (lineage,) = follow(self._view, [scope.path])
            selection = Selection(paths=lineage.names)
        else:
            selection = Selection(folders=frozenset({scope.folder or ""}))
        touching = self._focused(selection, lineage)
        inside = frozenset(touching)
        for messages, code in self._narrowed(
            inside, None if lineage is None else frozenset(lineage.names)
        ):
            if Family.MESSAGE in self._families:
                found.add(Family.MESSAGE, messages[:SEARCH_LIMIT])
            if Family.CONTENT in self._families:
                found.add(Family.CONTENT, code[:SEARCH_LIMIT])
        if Family.MESSAGE in self._families:
            named = tuple(dict.fromkeys(self._naming(target, inside)))
            found.add(Family.MESSAGE, named[:SEARCH_LIMIT])
        if Family.CONTENT in self._families:
            found.add(Family.CONTENT, touching[:SEARCH_LIMIT])
            found.cut = found.cut or len(touching) > SEARCH_LIMIT
        elsewhere = Selection(
            paths=selection.paths,
            folders=selection.folders,
            since=self._since,
            until=self._until,
            visibility=_ELSEWHERE,
        )
        found.leads.extend(item.commit for item in self._view.area_commits(elsewhere))
        introduced = (
            self._first_in(scope.folder or "")
            if lineage is None
            else lineage.segments[-1].since_commit
        )
        self._introduction(target, introduced, found)
        if Intent.WHEN_CHANGED in self._plan.intents:
            removed = (
                self._names.last_commit(scope.path)
                if scope.path is not None and lineage is not None and lineage.gone
                else None
            )
            found.add(Family.STRUCTURE, (*_present(introduced), *_present(removed)))

    def _introduction(self, target: Target, introduced: str | None, found: _Signals) -> None:
        intent = _introducing(self._plan)
        if intent is not None:
            commits = _present(introduced)
            found.expected.append(
                Expected(
                    intent,
                    RequirementKind.INTRODUCTION,
                    target,
                    groups=(commits,) if commits else (),
                    required=commits,
                )
            )

    def _analyse(
        self, scopes: tuple[_Scope, ...], topical: frozenset[str] | None, found: _Signals
    ) -> None:
        timelines: list[Events] = []
        for scope in scopes:
            timeline = self._events(scope)
            if timeline is not None:
                timelines.append(timeline)
            self._findings(scope, timeline, found)
        for intent, detectors in EVENTS.items():
            if intent not in self._plan.intents or (found.target is not None and not scopes):
                continue
            ordered = _strongest(timelines, detectors, topical)
            chosen = ordered[: TOP_EVENTS[intent]]
            kind = (
                RequirementKind.TOP_EVENTS
                if intent is Intent.WHEN_CHANGED
                else RequirementKind.STRUCTURE_EVENTS
            )
            found.expected.append(
                Expected(
                    intent,
                    kind,
                    found.target,
                    groups=tuple(item.commits for item in chosen),
                    required=tuple(item.commit for item in chosen),
                    asked=TOP_EVENTS[intent],
                )
            )
            listed = {item.commit for item in ordered}
            linked = [
                link.target
                for timeline in timelines
                for moment in timeline.timeline
                if moment.event.commit in listed
                for link in moment.links
            ]
            ranking = [*(item.commit for item in ordered), *linked]
            found.cut = found.cut or len(ranking) > SEARCH_LIMIT
            found.add(Family.STRUCTURE, ranking[:SEARCH_LIMIT])

    def _events(self, scope: _Scope) -> Events | None:
        detectors = dict.fromkeys(
            detector
            for intent, chosen in EVENTS.items()
            if intent in self._plan.intents
            for detector in chosen
        )
        if not detectors:
            return None
        return events(
            self._view,
            self._analysers,
            path=scope.path,
            folder=scope.folder,
            since=self._since,
            until=self._until,
            detectors=detectors,
        )

    def _findings(self, scope: _Scope, timeline: Events | None, found: _Signals) -> None:
        target = found.target
        owned = shared = paired = None
        if target is None:
            if self._plan.whole and Intent.OWNERSHIP in self._plan.intents:
                owned = ownership(
                    self._view,
                    self._analysers,
                    whole=True,
                    since=self._since,
                    until=self._until,
                    basis=self._plan.basis,
                )
                found.expected.append(Expected(Intent.OWNERSHIP, RequirementKind.OWNERSHIP_RESULT))
            found.findings.append(Findings(None, ownership=owned, events=timeline))
            return
        if Intent.OWNERSHIP in self._plan.intents:
            owned = ownership(
                self._view,
                self._analysers,
                path=scope.path,
                folder=scope.folder,
                since=self._since,
                until=self._until,
                basis=self._plan.basis,
            )
            found.expected.append(
                Expected(Intent.OWNERSHIP, RequirementKind.OWNERSHIP_RESULT, target, scope.path)
            )
        if Intent.CHANGES_TOGETHER in self._plan.intents:
            shared = partners(
                self._view,
                self._analysers,
                path=scope.path,
                folder=scope.folder,
                since=self._since,
                until=self._until,
            )
            shared = replace(shared, partners=tuple(sorted(shared.partners, key=_most_shared)))
            backing = [item.shared_commits for item in shared.partners[:LISTED_PARTNERS]]
            if scope.folder is not None:
                paired = pairs(
                    self._view, self._analysers, scope.folder, since=self._since, until=self._until
                )
                if not backing:
                    backing = [item.shared_commits for item in paired.pairs[:LISTED_PARTNERS]]
            self._partners(scope, backing, found)
        found.findings.append(
            Findings(target, scope.representative, owned, shared, paired, timeline)
        )

    def _partners(self, scope: _Scope, backing: list[tuple[str, ...]], found: _Signals) -> None:
        newest = [tuple(reversed(commits)) for commits in backing]
        focused = [
            sorted(commits, key=lambda commit: self._files.get(commit, 0)) for commits in newest
        ]
        found.expected.append(
            Expected(
                Intent.CHANGES_TOGETHER,
                RequirementKind.SHARED_COMMITS,
                found.target,
                scope.path,
                groups=tuple(backing[:TOP_PARTNERS]),
                each=SHARED_COMMITS,
                required=tuple(
                    dict.fromkeys(
                        commit
                        for commits in focused[:TOP_PARTNERS]
                        for commit in commits[:SHARED_COMMITS]
                    )
                ),
                asked=TOP_PARTNERS,
            )
        )
        found.add(Family.PARTNERS, tuple(_interleaved(focused))[:SEARCH_LIMIT])

    def _messages(self, search: Search, found: _Signals) -> list[str]:
        result = self._view.matching_messages(search, since=self._since, until=self._until)
        found.cut = found.cut or result.cut
        return [item.commit for item in result.items]

    def _code(self, search: Search, found: _Signals) -> list[str]:
        result = self._view.matching_code(search, since=self._since, until=self._until)
        found.cut = found.cut or result.cut
        return [item.commit for item in result.items]

    def _narrowed(
        self, inside: frozenset[str], held: frozenset[PathKey] | None, *, names: bool = True
    ) -> Iterator[tuple[list[str], list[str]]]:
        plan = self._plan
        texts = [(text, False) for text in (*plan.names, *plan.phrases) if names]
        if plan.words:
            texts.append((" ".join(plan.words), True))
        for text, words in texts:
            for tier in tiers(text, words=words, any_word=True):
                messages: list[str] = []
                code: list[str] = []
                for search in tier:
                    messages.extend(self._inside(search, inside))
                    matches = self._view.matching_code(
                        search, since=self._since, until=self._until, limit=MAXIMUM_LIMIT
                    )
                    code.extend(
                        item.commit
                        for item in matches.items
                        if item.commit in inside
                        and (held is None or item.new_path in held or item.old_path in held)
                    )
                yield list(dict.fromkeys(messages)), list(dict.fromkeys(code))

    def _naming(self, target: Target, inside: frozenset[str]) -> Iterator[str]:
        text = target.text if target.path is None else target.path.text
        if text is None:
            return
        name = text.rpartition("/")[2]
        for tier in tiers(stem(name), words=False, any_word=False):
            for search in tier:
                yield from self._inside(search, inside)
        if "." in name:
            full = Search(name, phrase=True)
            yield from (
                item.commit
                for item in self._view.matching_messages(
                    full, since=self._since, until=self._until
                ).items
            )

    def _inside(self, search: Search, inside: frozenset[str]) -> Iterator[str]:
        matches = self._view.matching_messages(
            search, since=self._since, until=self._until, limit=MAXIMUM_LIMIT
        )
        return (item.commit for item in matches.items if item.commit in inside)

    def _focused(self, selection: Selection, lineage: FileLineage | None) -> list[str]:
        chosen = Selection(
            paths=selection.paths,
            folders=selection.folders,
            since=self._since,
            until=self._until,
        )
        lines: dict[str, int] = defaultdict(int)
        seconds: dict[str, int] = {}
        for row in self._view.commit_changes(chosen):
            for change in row.changes:
                sides = [side for side in (change.old_path, change.new_path) if side is not None]
                if lineage is None or any(
                    lineage.holds(side, row.author_seconds) for side in sides
                ):
                    seconds[row.commit] = row.author_seconds
                    lines[row.commit] += (change.added_lines or 0) + (change.deleted_lines or 0)
        return sorted(
            seconds,
            key=lambda commit: (
                -min(lines[commit], COUNTED_LINES) / max(self._files.get(commit, 1), 1),
                -seconds[commit],
                commit,
            ),
        )

    def _first_in(self, folder: str) -> str | None:
        found = self._view.area_commits(Selection(folders=frozenset({folder})))
        first = min(found, key=lambda item: (item.author_seconds, item.commit), default=None)
        return None if first is None else first.commit

    def _edge(
        self, chosen: Iterable[tuple[Search, ...]], side: CodeSide, order: SearchOrder
    ) -> str | None:
        for tier in chosen:
            found = [
                item.commit
                for search in tier
                for item in self._view.matching_code(search, side, order=order, limit=1).items
            ]
            if found:
                dated = {
                    item.commit.sha: item.commit.author.when
                    for item in self._view.load_commits(found)
                }
                ordered = sorted(dated, key=lambda commit: (dated[commit], commit))
                return ordered[0 if order is SearchOrder.OLDEST else -1]
        return None


def _most_shared(partner: Partner) -> tuple[int, float, str, str]:
    path = partner.path
    counted = partner.shared
    return -counted.unweighted, -counted.weighted, path.text or "", path.fingerprint or ""


def _present(commit: str | None) -> tuple[str, ...]:
    return () if commit is None else (commit,)


def _interleaved(rankings: Iterable[Iterable[str]]) -> Iterator[str]:
    for row in zip_longest(*rankings):
        yield from (item for item in row if item is not None)


def _strongest(
    timelines: Iterable[Events], detectors: tuple[Analyser, ...], topical: frozenset[str] | None
) -> tuple[Event, ...]:
    ranked: list[list[Event]] = []
    for timeline in timelines:
        for detector in detectors:
            for detection in timeline.detections:
                if detection.detector is detector:
                    ranked.append(
                        [
                            item
                            for item in detection.events
                            if topical is None or item.commit in topical
                        ]
                    )
    found: dict[str, Event] = {}
    for row in zip_longest(*ranked):
        for item in row:
            if item is not None:
                found.setdefault(item.commit, item)
    return tuple(found.values())
