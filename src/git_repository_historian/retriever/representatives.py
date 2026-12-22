from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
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
from git_repository_historian.retriever.terms import (
    MINIMUM_ROOT,
    Form,
    parts,
    root,
    tiers,
    variants,
)
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.models import PathKey, Search
from git_repository_historian.store.search import MAXIMUM_LIMIT

MINIMUM_INSIDE: Final = 4
OWN_NAME: Final = 2.0
PARENT_NAME: Final = 0.75
QUIET: Final = 0.5
GENERATED: Final = 0.1
HALF_COMMITS: Final = 2.0
TOPIC_SHARE: Final = 0.5
FOLDER_SHARE: Final = 0.6

PROSE: Final = frozenset({"adoc", "htm", "html", "markdown", "md", "rst", "txt"})
PROSE_WORDS: Final = frozenset(
    {"changelog", "doc", "docs", "documentation", "guide", "manual", "readme", "tutorial", "wiki"}
)
TEST_NAMES: Final = frozenset({"spec", "specs", "test", "testing", "tests"})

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
    terms = tuple(dict.fromkeys(target.text.split())) if words else (target.text,)
    names = FileNames(view)
    found = {term: _term_matches(view, names, term, words=words) for term in terms}
    weights = _weights(view, found)
    held: dict[str, float] = defaultdict(float)
    for term, matches in found.items():
        for commit in matches.commits:
            held[commit] += weights[term]
    enough = TOPIC_SHARE * sum(weights.values())
    commits = {commit for commit, weight in held.items() if weight >= enough}

    noise = analyser_settings.noise_for(Analyser.OWNERSHIP)
    asked = frozenset(term.lower() for term in terms)
    shapes = {term: _shapes(term, words=words) for term in terms}
    scores: dict[PathKey, float] = {}
    code: dict[PathKey, set[str]] = {}
    named: dict[PathKey, bool] = {}
    for file in {file for matches in found.values() for file in matches.code}:
        if noise.path_is_noise(file):
            continue
        code[file] = {commit for matches in found.values() for commit in matches.code.get(file, ())}
        named[file] = any(_named(file, shapes[term]) for term in terms)
        needed = settings.topic_commits_with_path if named[file] else settings.topic_commits
        if len(code[file]) >= needed:
            scores[file] = _score(file, found, weights, shapes) * _loudness(names, file, asked)
    best = sorted(scores, key=lambda file: (-scores[file], file.text or "", file.fingerprint or ""))
    chosen = _described(view, best[: settings.topic_files * 2], code, commits, named)
    order = sorted(
        chosen,
        key=lambda item: (
            -round(scores[item.path], 6),
            -item.topic_commits,
            item.path.text or "",
            item.path.fingerprint or "",
        ),
    )
    files = tuple(order[: settings.topic_files])

    cut = any(matches.cut for matches in found.values())
    notes = [Note(NoteKind.SEARCH_CUT, MAXIMUM_LIMIT, target)] if cut else []
    if files:
        notes.append(Note(NoteKind.WHOLE_FILE, len(files), target))
    else:
        notes.append(Note(NoteKind.NO_TOPIC_FILES, target=target))
    return TopicFiles(files, frozenset(commits), tuple(notes))


def topic_folder(view: ReadView, words: Iterable[str]) -> str | None:
    terms = tuple(dict.fromkeys(words))
    shapes = {term: _shapes(term, words=True) for term in terms}
    folders = {
        text[:position]
        for key in view.paths()
        if (text := key.text) is not None
        for position, character in enumerate(text)
        if character == "/"
    }
    pieces: dict[str, frozenset[str]] = {}
    hits: dict[str, dict[str, bool]] = {}
    for folder in folders:
        segments = folder.split("/")
        for segment in segments:
            if segment not in pieces:
                pieces[segment] = frozenset(
                    term for term in terms if _matches_name(segment, shapes[term])
                )
        own = pieces[segments[-1]]
        if own:
            every = own.union(*(pieces[segment] for segment in segments))
            hits[folder] = {term: term in own for term in every}
    if not hits:
        return None
    names = {segment for folder in folders for segment in folder.split("/")}
    weights = {
        term: math.log(1 + len(names) / (1 + sum(term in pieces[name] for name in names)))
        for term in terms
    }
    whole = sum(weights.values())

    def held(folder: str) -> float:
        return sum(weights[term] for term in hits[folder])

    best = min(
        hits,
        key=lambda folder: (
            -held(folder),
            -sum(weights[term] for term, own in hits[folder].items() if own),
            folder.count("/"),
            folder,
        ),
    )
    return best if held(best) >= FOLDER_SHARE * whole else None


def by_words(target: Target, plan: QuestionPlan) -> bool:
    return target.kind is TargetKind.TOPIC and target.text not in plan.phrases


def _term_matches(view: ReadView, names: FileNames, term: str, *, words: bool) -> _Matches:
    found = _Matches(set(), {}, False)
    if words:
        base = root(term)
        searches = (Search(term), Search(base, prefix=len(base) >= MINIMUM_ROOT))
        return _matches(view, names, dict.fromkeys(searches))
    for tier in tiers(term, words=False, any_word=True):
        found = _matches(view, names, tier)
        if found.code:
            break
    return found


def _weights(view: ReadView, found: Mapping[str, _Matches]) -> dict[str, float]:
    whole = max(view.state().index.coverage.commits, 1)
    return {
        term: math.log(1 + whole / (1 + len(matches.commits))) for term, matches in found.items()
    }


def _score(
    file: PathKey,
    found: Mapping[str, _Matches],
    weights: Mapping[str, float],
    shapes: Mapping[str, frozenset[str]],
) -> float:
    folders = (file.text or "").split("/")[:-1]
    score = 0.0
    for term, matches in found.items():
        commits = len(matches.code.get(file, ()))
        part = commits / (commits + HALF_COMMITS)
        if _named(file, shapes[term]):
            part += OWN_NAME
        elif any(_matches_name(folder, shapes[term]) for folder in folders):
            part += PARENT_NAME
        score += weights[term] * part
    return score


def _loudness(names: FileNames, file: PathKey, asked: frozenset[str]) -> float:
    quiet = QUIET if names.deleted(file) else 1.0
    if is_test(file.text or "") and TEST_NAMES.isdisjoint(asked):
        quiet *= QUIET
    if PROSE_WORDS.isdisjoint(asked) and is_prose(file):
        generated = (file.text or "").lower().endswith((".htm", ".html"))
        quiet *= GENERATED if generated else QUIET
    return quiet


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


def _described(
    view: ReadView,
    files: Iterable[PathKey],
    code: Mapping[PathKey, set[str]],
    topic: set[str],
    named: Mapping[PathKey, bool],
) -> list[Representative]:
    chosen = tuple(files)
    if not chosen:
        return []
    lineages = follow(view, chosen)
    touching = touching_commits(view, ((item.path, item.names) for item in lineages))
    return [
        Representative(
            path=file,
            code_commits=len(code[file]),
            topic_commits=len(code[file] | (touching[file] & topic)),
            path_match=named[file],
        )
        for file in chosen
    ]


def is_test(text: str) -> bool:
    return any(
        piece.casefold() in TEST_NAMES for word in _BREAKS.split(text) for piece in parts(word)
    )


def is_prose(path: PathKey) -> bool:
    return path.text is not None and path.text.rpartition(".")[2].lower() in PROSE


def _shapes(term: str, *, words: bool) -> frozenset[str]:
    found = {
        _BREAKS.sub("", item.search.text).casefold()
        for item in variants(term)
        if item.form is not Form.PREFIX
    }
    if words:
        found.add(root(term).casefold())
    return frozenset(found)


def _named(file: PathKey, shapes: frozenset[str]) -> bool:
    return file.text is not None and _matches_name(stem(file.text).rpartition("/")[2], shapes)


def _matches_name(name: str, shapes: frozenset[str]) -> bool:
    whole = _BREAKS.sub("", name).casefold()
    pieces = {piece.casefold() for word in _BREAKS.split(name) for piece in parts(word)}
    return any(
        shape == whole
        or shape in pieces
        or (len(shape) >= MINIMUM_INSIDE and shape in whole)
        or any(len(piece) >= MINIMUM_INSIDE and shape.startswith(piece) for piece in pieces)
        for shape in shapes
    )
