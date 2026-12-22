from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Final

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
from git_repository_historian.retriever.paths import FileNames, stem, touching_commits
from git_repository_historian.retriever.representatives import is_prose, topic_folder
from git_repository_historian.retriever.settings import RetrieverSettings
from git_repository_historian.retriever.terms import tiers
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.models import (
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
    alone = False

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
            found = _topic(view, phrase, tiers(phrase, words=False, any_word=False))
            if not found:
                unmatched.append(phrase)
            candidates.extend(found)
        alone = not candidates and not unmatched
        if alone and (folder := topic_folder(view, plan.words)) is not None:
            candidates.append(paths.folder(folder, MatchKind.TOPIC_FOLDER))
        candidates.extend(_words(view, plan.words, alone=alone))
        absent = [
            word for word in plan.words if not _found(view, Search(word, prefix=True), _EVERY)
        ]

    required, leads, unknown = _commits(view, plan.commits, settings.searched_targets)
    unmatched.extend(unknown)
    ordered = _ordered(candidates)
    aside: tuple[Candidate, ...] = ()
    if not alone:
        loose = " ".join(plan.words)
        aside = tuple(
            item for item in ordered if item.match is MatchKind.TOPIC and _is(item, loose)
        )
        if len(aside) < len(ordered):
            ordered = tuple(item for item in ordered if item not in aside)
        else:
            aside = ()
    notes.extend(Note(NoteKind.NAME_NOT_FOUND, asked=text) for text in (*unmatched, *absent))
    asked_for = tuple(unmatched) or ((" ".join(plan.words),) if plan.words else ())

    if ordered or required or leads:
        return Resolution(
            Outcome.RETRIEVED,
            ordered[: settings.searched_targets],
            (*ordered[settings.searched_targets :], *aside),
            required,
            leads,
            notes=tuple(notes),
        )
    if asked_for:
        searched = view.state().index.coverage.commits
        similar = paths.similar((*plan.paths, *plan.names))
        return Resolution(Outcome.NOT_FOUND, not_found=NotFound(asked_for, similar, searched))
    whole = WHOLE_REPOSITORY | ({Intent.OWNERSHIP} if plan.whole else frozenset())
    if whole.isdisjoint(plan.intents):
        return Resolution(Outcome.TARGET_NEEDED)
    return Resolution(Outcome.RETRIEVED)


class _Paths:
    __slots__ = ("_folders", "_known", "_names", "_view")

    def __init__(self, view: ReadView) -> None:
        self._view = view
        self._known = {key.text: key for key in view.paths() if key.text is not None}
        self._folders = {
            text[:position]
            for text in self._known
            for position, character in enumerate(text)
            if character == "/"
        }
        self._names = FileNames(view)

    def matching(self, asked: str) -> list[Candidate]:
        if asked in self._known:
            return self._files((self._known[asked],), MatchKind.EXACT_PATH)
        if asked in self._folders:
            return [self.folder(asked, MatchKind.EXACT_FOLDER)]
        for fold in (False, True):
            wanted = asked.casefold() if fold else asked
            texts = {text: text.casefold() if fold else text for text in self._known}
            ending = [text for text, seen in texts.items() if _ends(seen, wanted)]
            if not ending and "." not in wanted.rpartition("/")[2]:
                ending = [text for text, seen in texts.items() if _ends(stem(seen), wanted)]
            if ending:
                keys = [self._known[text] for text in ending]
                return self._files(keys, MatchKind.PATH_ENDING)
            folders = [
                text for text in self._folders if _ends(text.casefold() if fold else text, wanted)
            ]
            if folders:
                return [self.folder(text, MatchKind.PATH_ENDING) for text in folders]
        return []

    def named(self, name: str) -> list[Candidate]:
        if name.startswith("_"):
            return []
        wanted = name.replace("::", "/").replace(".", "/")
        found = [
            key
            for text, key in self._known.items()
            if _ends(stem(text), wanted) or _ends(text, name)
        ]
        spoken = [key for key in found if not is_prose(key)]
        found = spoken or found
        return self._files(found, MatchKind.PATH_ENDING)

    def similar(self, asked: Iterable[str]) -> tuple[PathKey, ...]:
        scores: dict[str, float] = {}
        for wanted in asked:
            last = stem(wanted).rpartition("/")[2].casefold()
            matcher = SequenceMatcher(autojunk=False)
            matcher.set_seq2(last)
            by_name: dict[str, float] = {}
            for text in self._known:
                compared = stem(text).rpartition("/")[2].casefold()
                if compared not in by_name:
                    matcher.set_seq1(compared)
                    close = (
                        matcher.real_quick_ratio() >= SIMILARITY
                        and matcher.quick_ratio() >= SIMILARITY
                    )
                    by_name[compared] = matcher.ratio() if close else 0.0
                if by_name[compared] >= SIMILARITY:
                    scores[text] = max(scores.get(text, 0.0), by_name[compared])
        self._names.read(self._known[text] for text in scores)
        best: dict[PathKey, float] = {}
        for text, score in scores.items():
            current = self._names.current(self._known[text])
            best[current] = max(best.get(current, 0.0), score)
        ordered = sorted(
            best, key=lambda key: (-best[key], self._names.deleted(key), key.text or "")
        )
        return tuple(key for key in ordered if not key.hidden)[:SIMILAR_PATHS]

    def _files(self, keys: Iterable[PathKey], match: MatchKind) -> list[Candidate]:
        chosen = tuple(keys)
        self._names.read(chosen)
        onward = [self._names.onward(key) for key in chosen]
        commits = touching_commits(self._view, ((names[-1], names) for names in onward))
        return [
            Candidate(Target(TargetKind.FILE, path=key), match, len(found))
            for key, found in commits.items()
        ]

    def folder(self, folder: str, match: MatchKind) -> Candidate:
        commits = self._view.counted(Selection(folders=frozenset({folder}))).commits
        return Candidate(Target(TargetKind.FOLDER, folder), match, commits)


def _is(item: Candidate, text: str) -> bool:
    return item.target.text == text


def _ends(text: str, wanted: str) -> bool:
    return text == wanted or text.endswith("/" + wanted)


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
    chosen = tiers(name, words=False, any_word=False)
    return _searched(view, Target(TargetKind.NAME, name), MatchKind.CODE_NAME, chosen)


def _topic(view: ReadView, text: str, chosen: tuple[tuple[Search, ...], ...]) -> list[Candidate]:
    return _searched(view, Target(TargetKind.TOPIC, text), MatchKind.TOPIC, chosen)


def _words(view: ReadView, words: tuple[str, ...], *, alone: bool) -> list[Candidate]:
    if not words:
        return []
    text = " ".join(words)
    return _topic(view, text, tiers(text, words=True, any_word=alone))


def _searched(
    view: ReadView, target: Target, match: MatchKind, chosen: tuple[tuple[Search, ...], ...]
) -> list[Candidate]:
    for visibility in (_REACHABLE, _EVERY):
        for search in (search for tier in chosen for search in tier):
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
