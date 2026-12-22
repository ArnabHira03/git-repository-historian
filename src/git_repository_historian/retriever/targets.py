from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Final

from git_repository_historian.models import ChangeKind
from git_repository_historian.retriever.models import (
    Candidate,
    Intent,
    MatchKind,
    Note,
    NoteKind,
    NotFound,
    Outcome,
    QuestionPlan,
    Target,
    TargetKind,
)
from git_repository_historian.retriever.settings import RetrieverSettings
from git_repository_historian.retriever.terms import variants
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.models import (
    LineageRow,
    PathKey,
    Search,
    Selection,
    Visibility,
)

SIMILAR_PATHS: Final = 5
SIMILARITY: Final = 0.75
WHOLE_REPOSITORY: Final = frozenset({Intent.WHEN_CHANGED, Intent.EVOLUTION})

_REACHABLE: Final = frozenset({Visibility.REACHABLE})
_EVERY: Final = frozenset(Visibility)
_ORDER: Final = {kind: position for position, kind in enumerate(MatchKind)}


@dataclass(frozen=True, slots=True)
class Resolution:
    outcome: Outcome
    searched: tuple[Candidate, ...] = ()
    not_searched: tuple[Candidate, ...] = ()
    required_commits: tuple[str, ...] = ()
    lead_commits: tuple[str, ...] = ()
    not_found: NotFound | None = None
    notes: tuple[Note, ...] = ()


def resolve(view: ReadView, plan: QuestionPlan, settings: RetrieverSettings) -> Resolution:
    paths = _Paths(view)
    notes: list[Note] = []
    unmatched: list[str] = []
    absent: list[str] = []
    candidates: list[Candidate] = []

    for asked in plan.paths:
        found = paths.matching(asked) or _in_code(view, asked)
        if not found:
            unmatched.append(asked)
        for candidate in found:
            if candidate.match is MatchKind.EXACT_PATH and candidate.target.path != PathKey(asked):
                notes.append(Note(NoteKind.RENAMED, target=candidate.target, asked=asked))
        candidates.extend(found)

    if not any(item.match is MatchKind.EXACT_PATH for item in candidates):
        for name in plan.names:
            found = [*paths.named(name), *_named(view, name)]
            if not found:
                unmatched.append(name)
            candidates.extend(found)
        for phrase in plan.phrases:
            found = _topic(view, phrase, [item.search for item in variants(phrase)])
            if not found:
                unmatched.append(phrase)
            candidates.extend(found)
        candidates.extend(_words(view, plan.words, alone=not candidates and not unmatched))
        absent = [
            word for word in plan.words if not _found(view, Search(word, prefix=True), _EVERY)
        ]

    required, leads, unknown = _commits(view, plan.commits, settings.searched_targets)
    unmatched.extend(unknown)
    ordered = _ordered(candidates)
    notes.extend(Note(NoteKind.NAME_NOT_FOUND, asked=text) for text in (*unmatched, *absent))
    asked_for = tuple(unmatched) or ((" ".join(plan.words),) if plan.words else ())

    if ordered or required or leads:
        return Resolution(
            Outcome.RETRIEVED,
            ordered[: settings.searched_targets],
            ordered[settings.searched_targets :],
            required,
            leads,
            notes=tuple(notes),
        )
    if asked_for:
        searched = view.state().index.coverage.commits
        similar = paths.similar((*plan.paths, *plan.names))
        return Resolution(Outcome.NOT_FOUND, not_found=NotFound(asked_for, similar, searched))
    if WHOLE_REPOSITORY.isdisjoint(plan.intents):
        return Resolution(Outcome.TARGET_NEEDED)
    return Resolution(Outcome.RETRIEVED)


class _Paths:
    __slots__ = ("_folders", "_known", "_rows", "_view")

    def __init__(self, view: ReadView) -> None:
        self._view = view
        self._known = {key.text: key for key in view.paths() if key.text is not None}
        self._folders = {
            text[:position]
            for text in self._known
            for position, character in enumerate(text)
            if character == "/"
        }
        self._rows: dict[PathKey, list[LineageRow]] = {}

    def matching(self, asked: str) -> list[Candidate]:
        if asked in self._known:
            return self._files((self._known[asked],), MatchKind.EXACT_PATH)
        if asked in self._folders:
            return [self._folder(asked, MatchKind.EXACT_FOLDER)]
        for fold in (False, True):
            wanted = asked.casefold() if fold else asked
            texts = {text: text.casefold() if fold else text for text in self._known}
            ending = [text for text, seen in texts.items() if _ends(seen, wanted)]
            if not ending and "." not in wanted.rpartition("/")[2]:
                ending = [text for text, seen in texts.items() if _ends(_stem(seen), wanted)]
            if ending:
                keys = [self._known[text] for text in ending]
                return self._files(keys, MatchKind.PATH_ENDING)
            folders = [
                text for text in self._folders if _ends(text.casefold() if fold else text, wanted)
            ]
            if folders:
                return [self._folder(text, MatchKind.PATH_ENDING) for text in folders]
        return []

    def named(self, name: str) -> list[Candidate]:
        if name.startswith("_"):
            return []
        wanted = name.replace("::", "/").replace(".", "/")
        found = [key for text, key in self._known.items() if _ends(_stem(text), wanted)]
        return self._files(found, MatchKind.PATH_ENDING)

    def similar(self, asked: Iterable[str]) -> tuple[PathKey, ...]:
        scores: dict[str, float] = {}
        for wanted in asked:
            last = _stem(wanted).rpartition("/")[2].casefold()
            matcher = SequenceMatcher(autojunk=False)
            matcher.set_seq2(last)
            by_name: dict[str, float] = {}
            for text in self._known:
                compared = _stem(text).rpartition("/")[2].casefold()
                if compared not in by_name:
                    matcher.set_seq1(compared)
                    close = (
                        matcher.real_quick_ratio() >= SIMILARITY
                        and matcher.quick_ratio() >= SIMILARITY
                    )
                    by_name[compared] = matcher.ratio() if close else 0.0
                if by_name[compared] >= SIMILARITY:
                    scores[text] = max(scores.get(text, 0.0), by_name[compared])
        self._read(self._known[text] for text in scores)
        best: dict[PathKey, float] = {}
        for text, score in scores.items():
            current = self._names(self._known[text])[-1]
            best[current] = max(best.get(current, 0.0), score)
        ordered = sorted(best, key=lambda key: (-best[key], self._left(key), key.text or ""))
        return tuple(key for key in ordered if not key.hidden)[:SIMILAR_PATHS]

    def _files(self, keys: Iterable[PathKey], match: MatchKind) -> list[Candidate]:
        chosen = tuple(keys)
        if not chosen:
            return []
        self._read(chosen)
        commits: dict[PathKey, set[str]] = {}
        owners: dict[PathKey, set[PathKey]] = defaultdict(set)
        for key in chosen:
            names = self._names(key)
            commits[names[-1]] = set()
            for name in names:
                owners[name].add(names[-1])
        for row in self._view.commit_changes(Selection(paths=frozenset(owners))):
            for change in row.changes:
                for side in {change.old_path, change.new_path}:
                    if side is not None:
                        for current in owners.get(side, ()):
                            commits[current].add(row.commit)
        return [
            Candidate(Target(TargetKind.FILE, path=key), match, len(found))
            for key, found in commits.items()
        ]

    def _folder(self, folder: str, match: MatchKind) -> Candidate:
        commits = self._view.counted(Selection(folders=frozenset({folder}))).commits
        return Candidate(Target(TargetKind.FOLDER, folder), match, commits)

    def _read(self, keys: Iterable[PathKey]) -> None:
        wanted = [key for key in dict.fromkeys(keys) if key not in self._rows]
        if not wanted:
            return
        for key in wanted:
            self._rows[key] = []
        fresh = frozenset(wanted)
        for row in self._view.path_lineage(wanted, _REACHABLE):
            for side in {row.old_path, row.new_path}:
                if side is not None and side in fresh:
                    self._rows[side].append(row)

    def _names(self, key: PathKey) -> tuple[PathKey, ...]:
        names = [key]
        while True:
            self._read((names[-1],))
            rows = self._rows[names[-1]]
            if (
                not rows
                or rows[-1].kind is not ChangeKind.RENAMED
                or rows[-1].old_path != names[-1]
            ):
                return tuple(names)
            following = rows[-1].new_path
            if following is None or following in names:
                return tuple(names)
            names.append(following)

    def _left(self, key: PathKey) -> bool:
        rows = self._rows.get(key, [])
        return bool(rows) and rows[-1].kind is ChangeKind.DELETED


def _ends(text: str, wanted: str) -> bool:
    return text == wanted or text.endswith("/" + wanted)


def _stem(text: str) -> str:
    folder, slash, name = text.rpartition("/")
    stem = name[: name.rindex(".")] if "." in name[1:] else name
    return folder + slash + stem


def _found(
    view: ReadView,
    search: Search,
    visibility: frozenset[Visibility],
    *,
    messages: bool = True,
) -> frozenset[str]:
    code = view.matching_code(search, visibility=visibility).items
    commits = {item.commit for item in code}
    if messages:
        found = view.matching_messages(search, visibility=visibility).items
        commits |= {item.commit for item in found}
    return frozenset(commits)


def _in_code(view: ReadView, asked: str) -> list[Candidate]:
    if "/" in asked:
        return []
    commits = _found(view, Search(asked, phrase=True), _REACHABLE, messages=False)
    target = Target(TargetKind.NAME, asked)
    return [Candidate(target, MatchKind.CODE_NAME, len(commits))] if commits else []


def _named(view: ReadView, name: str) -> list[Candidate]:
    searches = [item.search for item in variants(name)]
    return _searched(view, Target(TargetKind.NAME, name), MatchKind.CODE_NAME, searches)


def _topic(view: ReadView, text: str, searches: Iterable[Search]) -> list[Candidate]:
    return _searched(view, Target(TargetKind.TOPIC, text), MatchKind.TOPIC, searches)


def _words(view: ReadView, words: tuple[str, ...], *, alone: bool) -> list[Candidate]:
    if not words:
        return []
    text = " ".join(words)
    searches = [Search(text), Search(text, prefix=True)]
    if alone:
        searches += [Search(text, any_word=True), Search(text, prefix=True, any_word=True)]
    return _topic(view, text, searches)


def _searched(
    view: ReadView, target: Target, match: MatchKind, searches: Iterable[Search]
) -> list[Candidate]:
    chosen = tuple(searches)
    for visibility in (_REACHABLE, _EVERY):
        for search in chosen:
            commits = _found(view, search, visibility)
            if commits:
                count = len(commits) if visibility is _REACHABLE else 0
                return [Candidate(target, match, count)]
    return []


def _commits(
    view: ReadView, asked: tuple[str, ...], limit: int
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    required: list[str] = []
    leads: list[str] = []
    unknown: list[str] = []
    for prefix in asked:
        found = view.commits_starting(prefix, limit=limit).items
        if not found:
            unknown.append(prefix)
        for item in found:
            chosen = required if item.visibility is Visibility.REACHABLE else leads
            chosen.append(item.commit)
    return tuple(dict.fromkeys(required)), tuple(dict.fromkeys(leads)), tuple(unknown)


def _ordered(candidates: Iterable[Candidate]) -> tuple[Candidate, ...]:
    best: dict[Target, Candidate] = {}
    for item in sorted(candidates, key=_position):
        best.setdefault(item.target, item)
    return tuple(best.values())


def _position(item: Candidate) -> tuple[int, int, str]:
    path = item.target.path
    text = item.target.text if path is None else path.text
    return _ORDER[item.match], -item.matches, text or ""
