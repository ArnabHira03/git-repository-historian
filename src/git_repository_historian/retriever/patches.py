from __future__ import annotations

import math
import os
import re
import unicodedata
from collections.abc import Generator, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from itertools import chain
from typing import Final, Protocol

from git_repository_historian.analysers.lineage import follow
from git_repository_historian.analysers.models import Analyser
from git_repository_historian.analysers.noise import NoiseRules
from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.models import (
    ChangeKind,
    Completeness,
    GapCause,
    PatchLineKind,
    PatchSkip,
)
from git_repository_historian.reader.errors import FailureClass
from git_repository_historian.redaction.errors import RedactedReadError
from git_repository_historian.redaction.models import (
    MARKER,
    LookupFailure,
    RedactedFileChange,
    RedactedFilePatch,
    RedactedHunk,
    RedactedPatchLine,
    RedactedPatchResult,
    SafeName,
    contains_marker,
)
from git_repository_historian.redaction.wrapper import RedactingReader
from git_repository_historian.retriever.models import (
    EvidenceItem,
    Findings,
    KeptFile,
    KeptPatch,
    Lead,
    Move,
    QuestionPlan,
    Target,
    TargetKind,
    Verification,
)
from git_repository_historian.retriever.paths import stem
from git_repository_historian.retriever.representatives import by_words
from git_repository_historian.retriever.terms import tiers
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.models import PathKey, Search
from git_repository_historian.store.search import MAXIMUM_LIMIT
from git_repository_historian.store.sync import IndexOptions

UNREADABLE: Final = "unreadable"

_CHANGED: Final = frozenset({PatchLineKind.ADDED, PatchLineKind.DELETED})
_WORD: Final = re.compile(r"[^\W_]+")
_ONE_COMMIT: Final = {
    FailureClass.MISSING_OBJECT: GapCause.MISSING_OBJECT.value,
    FailureClass.DAMAGED_OBJECT: GapCause.DAMAGED_OBJECT.value,
    FailureClass.LIMIT: GapCause.LIMIT_REACHED.value,
    FailureClass.PARSING: UNREADABLE,
    FailureClass.GIT_FAILURE: UNREADABLE,
}


@dataclass(frozen=True, slots=True)
class PatchRead:
    commit: str
    result: RedactedPatchResult | None = None
    unreadable: str | None = None
    missing: bool = False

    def __post_init__(self) -> None:
        if [self.result is not None, self.unreadable is not None, self.missing].count(True) != 1:
            raise ValueError("a read gives a patch, a reason it was unreadable, or missing")


class PatchSource(Protocol):
    @property
    def policy_version(self) -> str: ...

    def read(self, commits: Sequence[str], /) -> Generator[PatchRead, None, None]: ...


class GitPatches:
    __slots__ = ("_reader", "_snapshot")

    def __init__(self, reader: RedactingReader) -> None:
        self._reader = reader
        self._snapshot = reader.snapshot()

    @property
    def policy_version(self) -> str:
        return self._reader.policy_version

    def read(self, commits: Sequence[str], /) -> Generator[PatchRead, None, None]:
        entries = self._reader.patches(self._snapshot, commits)
        try:
            for entry in entries:
                if entry.result is not None:
                    yield _outcome(entry.commit, entry.result)
                elif entry.skipped is PatchSkip.MERGE:
                    yield self._merge(entry.commit)
                else:
                    yield PatchRead(entry.commit, unreadable=UNREADABLE)
        finally:
            entries.close()

    def _merge(self, commit: str) -> PatchRead:
        try:
            result = self._reader.patch(self._snapshot, commit)
        except RedactedReadError as error:
            reason = _ONE_COMMIT.get(error.failure_class)
            if reason is None:
                raise
            return PatchRead(commit, unreadable=reason)
        if isinstance(result, LookupFailure):
            return PatchRead(commit, unreadable=UNREADABLE)
        return _outcome(commit, result)


def open_patches(
    path: str | os.PathLike[str], repository_id: str, options: IndexOptions
) -> GitPatches:
    return GitPatches(
        RedactingReader(
            path,
            repository_id=repository_id,
            key_folder=options.key_folder,
            settings_folder=options.settings_folder,
            allow_paths=options.allow_paths,
            limits=options.limits,
            redaction_limits=options.redaction_limits,
            git_path=options.git_path,
        )
    )


def _outcome(commit: str, result: RedactedPatchResult) -> PatchRead:
    certainty = result.certainty
    if certainty.completeness is not Completeness.UNKNOWN:
        return PatchRead(commit, result)
    for gap in certainty.reasons:
        if gap.cause is GapCause.MISSING_OBJECT and commit in gap.object_ids:
            return PatchRead(commit, missing=True)
    reasons = [gap.cause.value for gap in certainty.reasons]
    return PatchRead(commit, unreadable=reasons[0] if reasons else UNREADABLE)


@dataclass(frozen=True, slots=True)
class Term:
    every: tuple[re.Pattern[str], ...]
    some: re.Pattern[str]


@dataclass(frozen=True, slots=True)
class Word:
    pattern: re.Pattern[str]
    weight: float


@dataclass(frozen=True, slots=True)
class Focus:
    terms: tuple[Term, ...]
    words: tuple[Word, ...]
    files: frozenset[PathKey]
    folders: tuple[str, ...]
    noise: NoiseRules

    def holds(self, path: PathKey) -> bool:
        if path in self.files:
            return True
        text = path.text
        return text is not None and any(
            not folder or text.startswith(f"{folder}/") for folder in self.folders
        )


def focus(
    view: ReadView,
    plan: QuestionPlan,
    targets: Iterable[Target],
    findings: Iterable[Findings],
    analyser_settings: AnalyserSettings,
) -> Focus:
    chosen = tuple(targets)
    texts = [(text, False) for text in (*plan.names, *plan.phrases)]
    if plan.words:
        texts.append((" ".join(plan.words), True))
    texts.extend(
        (name, by_words(target, plan))
        for target in chosen
        if (name := _target_name(target)) is not None
    )
    terms = (_term(text, words) for text, words in dict.fromkeys(texts))
    paths = {
        *(target.path for target in chosen if target.path is not None),
        *(item.representative.path for item in findings if item.representative is not None),
    }
    lineages = follow(view, paths) if paths else ()
    return Focus(
        terms=tuple(term for term in terms if term is not None),
        words=tuple(_asked_words(view, plan)),
        files=frozenset(chain(paths, *(item.names for item in lineages))),
        folders=tuple(
            (target.text or "").strip("/") for target in chosen if target.kind is TargetKind.FOLDER
        ),
        noise=analyser_settings.noise_for(Analyser.OWNERSHIP),
    )


def _asked_words(view: ReadView, plan: QuestionPlan) -> Iterator[Word]:
    whole = max(view.state().index.coverage.commits, 1)
    asked = [
        *((word, True) for word in plan.words),
        *((text, False) for text in (*plan.names, *plan.phrases)),
    ]
    for text, words in asked:
        exact, *begun = tiers(text, words=words, any_word=False)
        pattern = _alternatives(chain(exact, *begun))
        if pattern:
            searches = (*exact, *chain.from_iterable(begun))
            matched = {
                item.commit
                for search in searches
                for item in view.matching_code(search, limit=MAXIMUM_LIMIT).items
            }
            yield Word(_pattern(pattern), math.log(1 + whole / (1 + len(matched))))


def _target_name(target: Target) -> str | None:
    if target.kind in (TargetKind.NAME, TargetKind.TOPIC):
        return target.text
    text = target.text if target.path is None else target.path.text
    if text is None:
        return None
    folder, _, name = text.strip("/").rpartition("/")
    if target.kind is TargetKind.FILE:
        name = stem(name)
        if name.startswith("__") and name.endswith("__"):
            name = folder.rpartition("/")[2]
    return name or None


def _term(text: str, words: bool) -> Term | None:
    pieces = text.split() if words else [text]
    every: list[re.Pattern[str]] = []
    looser: list[str] = []
    for piece in pieces:
        exact, *begun = tiers(piece, words=False, any_word=False)
        loose = _alternatives(chain(exact, *begun))
        if not loose:
            continue
        looser.append(loose)
        every.append(_pattern(loose if words else _alternatives(exact)))
    return Term(tuple(every), _pattern("|".join(looser))) if every else None


def _alternatives(searches: Iterable[Search]) -> str:
    found: dict[str, None] = {}
    for search in searches:
        parts = [re.escape(part) for part in _WORD.findall(_plain(search.text))]
        if parts:
            end = "" if search.prefix else r"(?![^\W_])"
            found[r"(?:[^\w\n]|_)+".join(parts) + end] = None
    return "|".join(found)


def _pattern(alternatives: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![^\W_])(?:{alternatives})", re.IGNORECASE)


def _plain(text: str) -> str:
    if text.isascii():
        return text
    split = unicodedata.normalize("NFKD", text)
    return "".join(char for char in split if not unicodedata.combining(char))


def verify(item: EvidenceItem, read: PatchRead, focus: Focus) -> EvidenceItem | Lead:
    if item.stored.commit.sha != read.commit:
        raise ValueError("the patch belongs to another commit")
    if read.missing:
        return Lead(item.stored, item.targets, missing_from_git=True)
    if read.result is None:
        return replace(
            item,
            verification=Verification.UNREADABLE,
            unreadable=read.unreadable,
            move=Move.SAME,
        )
    move, patch = _examined(read.result, focus)
    strength = _strength(item.stored.commit.message.text, read.result, focus)
    if item.required and move is Move.DOWN:
        move = Move.SAME
    return replace(
        item, verification=Verification.VERIFIED, move=move, patch=patch, strength=strength
    )


def refine(items: Iterable[EvidenceItem], constant: int) -> tuple[EvidenceItem, ...]:
    listed = tuple(items)
    read = [item for item in listed if item.verification is not Verification.NOT_READ]
    levels = sorted({item.strength for item in read}, reverse=True)
    places = {level: 1 + sum(item.strength > level for item in read) for level in levels}

    def position(entry: tuple[int, EvidenceItem]) -> tuple[bool, float, int]:
        place, item = entry
        score = 1 / (constant + place) + 1 / (constant + places[item.strength])
        return item.move is Move.DOWN, -score, place

    ordered = [item for _, item in sorted(enumerate(read, start=1), key=position)]
    rest = [item for item in listed if item.verification is Verification.NOT_READ]
    return (*ordered, *rest)


def _strength(message: str, result: RedactedPatchResult, focus: Focus) -> float:
    if not focus.words:
        return 0.0
    lines = [
        line
        for file in result.files
        if not all(map(focus.noise.path_is_noise, map(_key, _sides(file.change))))
        for line in _changed_text(file).splitlines()
    ]
    said, hit = _plain(message), [False] * len(lines)
    changed = "\n".join(lines)
    in_message = in_patch = 0.0
    for word in focus.words:
        if word.pattern.search(said):
            in_message += word.weight
        if word.pattern.search(changed):
            in_patch += word.weight
            hit = [
                seen or bool(word.pattern.search(line))
                for seen, line in zip(hit, lines, strict=True)
            ]
    share = math.sqrt(sum(hit) / len(lines)) if lines else 0.0
    whole = sum(word.weight for word in focus.words)
    return round((in_message + in_patch * (1 + share) / 2) / (2 * whole), 6)


def _examined(result: RedactedPatchResult, focus: Focus) -> tuple[Move, KeptPatch]:
    kept: list[KeptFile] = []
    named = False
    slight = bool(result.files)
    for file in result.files:
        paths = tuple(map(_key, _sides(file.change)))
        target = any(map(focus.holds, paths))
        noise = not target and all(map(focus.noise.path_is_noise, paths))
        changed = "" if noise else _changed_text(file)
        if target or (changed and any(term.some.search(changed) for term in focus.terms)):
            kept.append(KeptFile(file.change, file.hunks))
        if not (noise or _only_moved(file) or _only_whitespace(file)):
            slight = False
            named = named or any(
                all(pattern.search(changed) for pattern in term.every) for term in focus.terms
            )
    complete = result.certainty.completeness is Completeness.COMPLETE and not any(
        hunk.section.withheld is not None
        or any(line.content.withheld is not None for line in hunk.lines)
        for file in result.files
        for hunk in file.hunks
    )
    move = Move.UP if named else Move.DOWN if slight and complete else Move.SAME
    return move, KeptPatch(tuple(kept), len(result.files) - len(kept), complete)


def _sides(change: RedactedFileChange) -> Iterator[SafeName]:
    for side in (change.old_path, change.new_path):
        if side is not None:
            yield side


def _key(name: SafeName) -> PathKey:
    return PathKey(None if name.hidden else name.text, name.fingerprint)


def _changed(hunk: RedactedHunk) -> Iterator[RedactedPatchLine]:
    return (line for line in hunk.lines if line.kind in _CHANGED)


def _changed_text(file: RedactedFilePatch) -> str:
    lines = (line.content.text for hunk in file.hunks for line in _changed(hunk))
    return _plain("\n".join(lines).replace(MARKER, " "))


def _fully_shown(file: RedactedFilePatch) -> bool:
    return not (file.binary or file.content_missing or file.too_large) and file.truncation is None


def _only_moved(file: RedactedFilePatch) -> bool:
    if file.change.kind is not ChangeKind.RENAMED:
        return False
    return file.change.score == 100 or (not file.hunks and _fully_shown(file))


def _only_whitespace(file: RedactedFilePatch) -> bool:
    return (
        file.change.kind in (ChangeKind.MODIFIED, ChangeKind.RENAMED)
        and bool(file.hunks)
        and _fully_shown(file)
        and all(map(_same_text, file.hunks))
    )


def _same_text(hunk: RedactedHunk) -> bool:
    sides: dict[PatchLineKind, list[str]] = {kind: [] for kind in _CHANGED}
    for line in _changed(hunk):
        if contains_marker(line.content.text) or line.content.truncation is not None:
            return False
        sides[line.kind].extend(line.content.text.split())
    return "".join(sides[PatchLineKind.ADDED]) == "".join(sides[PatchLineKind.DELETED])
