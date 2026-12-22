from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from git_repository_historian.analysers.lineage import follow
from git_repository_historian.analysers.models import Analyser
from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.retriever.models import (
    Note,
    NoteKind,
    QuestionPlan,
    Representative,
    Target,
    TargetKind,
)
from git_repository_historian.retriever.paths import FileNames, stem, touching_commits
from git_repository_historian.retriever.settings import RetrieverSettings
from git_repository_historian.retriever.terms import Form, parts, tiers, variants
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.models import PathKey, Search
from git_repository_historian.store.search import MAXIMUM_LIMIT

MINIMUM_INSIDE: Final = 4

PROSE: Final = frozenset({"adoc", "htm", "html", "markdown", "md", "rst", "txt"})

_BREAKS: Final = re.compile(r"[\W_]+")


@dataclass(frozen=True, slots=True)
class TopicFiles:
    files: tuple[Representative, ...]
    commits: frozenset[str]
    notes: tuple[Note, ...]


@dataclass(slots=True)
class _Matches:
    commits: set[str]
    code: dict[PathKey, set[str]]
    cut: bool


def topic_files(
    view: ReadView,
    target: Target,
    plan: QuestionPlan,
    settings: RetrieverSettings,
    analyser_settings: AnalyserSettings,
) -> TopicFiles:
    if target.text is None or target.kind not in (TargetKind.TOPIC, TargetKind.NAME):
        raise ValueError("only a topic or a code name is represented by files")
    words = by_words(target, plan)
    noise = analyser_settings.noise_for(Analyser.OWNERSHIP)
    shapes = _shapes(target.text.split() if words else (target.text,))
    names = FileNames(view)
    commits: set[str] = set()
    cut = False
    found: tuple[Representative, ...] = ()

    for tier in tiers(target.text, words=words, any_word=True):
        if commits and tier[0].any_word:
            break
        matches = _matches(view, names, tier)
        commits |= matches.commits
        cut = cut or matches.cut
        chosen: dict[PathKey, bool] = {}
        for file, code in matches.code.items():
            if noise.path_is_noise(file):
                continue
            named = _named(file, shapes)
            if len(code) >= settings.topic_commits or (
                named and len(code) >= settings.topic_commits_with_path
            ):
                chosen[file] = named
        if chosen:
            found = _ranked(view, matches, commits, chosen)[: settings.topic_files]
            break

    notes = [Note(NoteKind.SEARCH_CUT, MAXIMUM_LIMIT, target)] if cut else []
    if found:
        notes.append(Note(NoteKind.WHOLE_FILE, len(found), target))
    else:
        notes.append(Note(NoteKind.NO_TOPIC_FILES, target=target))
    return TopicFiles(found, frozenset(commits), tuple(notes))


def by_words(target: Target, plan: QuestionPlan) -> bool:
    return target.kind is TargetKind.TOPIC and target.text not in plan.phrases


def _matches(view: ReadView, names: FileNames, tier: Iterable[Search]) -> _Matches:
    found = _Matches(set(), defaultdict(set), False)
    by_path: dict[PathKey, set[str]] = defaultdict(set)
    for search in tier:
        messages = view.matching_messages(search, limit=MAXIMUM_LIMIT)
        code = view.matching_code(search, limit=MAXIMUM_LIMIT)
        found.cut = found.cut or messages.cut or code.cut
        found.commits |= {item.commit for item in messages.items}
        for item in code.items:
            path = item.old_path if item.new_path is None else item.new_path
            if path is not None:
                by_path[path].add(item.commit)
    names.read(by_path)
    for path, commits in by_path.items():
        found.commits |= commits
        found.code[names.current(path)] |= commits
    return found


def _ranked(
    view: ReadView, matches: _Matches, topic: set[str], chosen: dict[PathKey, bool]
) -> tuple[Representative, ...]:
    lineages = follow(view, chosen)
    touching = touching_commits(view, ((item.path, item.names) for item in lineages))
    found = [
        Representative(
            path=file,
            code_commits=len(matches.code[file]),
            topic_commits=len(matches.code[file] | (touching[file] & topic)),
            path_match=named,
        )
        for file, named in chosen.items()
    ]
    return tuple(sorted(found, key=_position))


def _is_prose(path: PathKey) -> bool:
    return path.text is not None and path.text.rpartition(".")[2].lower() in PROSE


def _position(item: Representative) -> tuple[bool, int, bool, int, str, str]:
    return (
        _is_prose(item.path),
        -item.code_commits,
        not item.path_match,
        -item.topic_commits,
        item.path.text or "",
        item.path.fingerprint or "",
    )


def _shapes(terms: Iterable[str]) -> frozenset[str]:
    return frozenset(
        _BREAKS.sub("", item.search.text).casefold()
        for term in terms
        for item in variants(term)
        if item.form is not Form.PREFIX
    )


def _named(file: PathKey, shapes: frozenset[str]) -> bool:
    if file.text is None:
        return False
    name = stem(file.text).rpartition("/")[2]
    whole = _BREAKS.sub("", name).casefold()
    pieces = {piece.casefold() for word in _BREAKS.split(name) for piece in parts(word)}
    return any(
        shape == whole or shape in pieces or (len(shape) >= MINIMUM_INSIDE and shape in whole)
        for shape in shapes
    )
