from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum, auto
from itertools import zip_longest
from typing import Final, TypeAlias, TypeVar

from git_repository_historian.analysers.models import (
    DependencyChangeDetail,
    Event,
    LargeChangeDetail,
    ModuleSplitDetail,
    OwnershipShiftDetail,
    ReleaseDetail,
    RestructureDetail,
    RevertDetail,
)
from git_repository_historian.answerer.models import (
    EvidenceCommit,
    Excerpt,
    HistoryEvent,
    LeftOut,
    Selection,
    Sentence,
)
from git_repository_historian.answerer.prompt import (
    change_lines,
    commit_lines,
    event_line,
    model_intents,
    sentence_line,
    tokens,
)
from git_repository_historian.answerer.sentences import (
    complete_sentences,
    says_something,
    sentences_in,
)
from git_repository_historian.answerer.settings import LARGEST_LABEL, AnswererSettings
from git_repository_historian.models import ChangeKind, PatchLineKind
from git_repository_historian.redaction.models import MARKER, RedactedFileChange
from git_repository_historian.retriever.models import (
    EvidenceItem,
    KeptPatch,
    RequirementKind,
    Retrieval,
    Verification,
)
from git_repository_historian.retriever.requirements import reasons_in
from git_repository_historian.store.models import PathKey

LISTED_FILES: Final = 3
LINE_TOKENS: Final = 80
COMPACT_SHARE: Final = 0.65

T = TypeVar("T")

_LONGEST_LABEL: Final = f"C{LARGEST_LABEL}"

_FILE_EVENTS: Final = {
    ChangeKind.ADDED: "file added",
    ChangeKind.DELETED: "file deleted",
    ChangeKind.RENAMED: "file renamed",
    ChangeKind.COPIED: "file copied",
}


@dataclass(frozen=True, slots=True)
class _Content:
    when: datetime
    sentences: tuple[Sentence, ...]
    changes: tuple[Excerpt, ...]
    events: tuple[HistoryEvent, ...]
    compact: EvidenceCommit
    reasons: frozenset[int]
    introduces: bool
    useful: bool


class _Column(Enum):
    MESSAGE = auto()
    CODE = auto()
    EVENTS = auto()


_Key: TypeAlias = tuple[str, _Column, int]


@dataclass(frozen=True, slots=True)
class _Piece:
    order: tuple[bool, int, int]
    cost: int
    key: _Key


def select(retrieval: Retrieval, settings: AnswererSettings, room: int) -> Selection:
    ordered = _ordered(retrieval)
    chosen = _chosen(retrieval, ordered, settings, room)
    dated = sorted(chosen, key=lambda content: content.when)
    labels = {content.compact.sha: f"C{number}" for number, content in enumerate(dated, 1)}
    labelled = [
        replace(content, compact=replace(content.compact, label=labels[content.compact.sha]))
        for content in chosen
    ]
    commits = _filled(retrieval, labelled, settings, room) if labelled else {}
    shown = tuple(commits[content.compact.sha] for content in dated)
    return Selection(
        commits=shown,
        ranked=tuple(labels[content.compact.sha] for content in chosen),
        commits_left_out=len(ordered) - len(chosen),
        room=room,
        tokens=sum(map(_cost, shown)),
        reduced=room < settings.evidence_tokens,
    )


def _ordered(retrieval: Retrieval) -> tuple[EvidenceItem, ...]:
    verified = {
        item.stored.commit.sha: item
        for item in retrieval.items
        if item.verification is Verification.VERIFIED
    }
    wanted = set(model_intents(retrieval))
    supporting = []
    for need in retrieval.requirements:
        if need.intent in wanted:
            named = set(need.commits)
            ranked = [commit for commit in verified if commit in named]
            limit = need.needed if need.kind is RequirementKind.REASON else len(ranked)
            supporting.append(ranked[:limit])
    first = [commit for turn in zip_longest(*supporting) for commit in turn if commit is not None]
    return tuple(verified[commit] for commit in dict.fromkeys((*first, *verified)))


def _chosen(
    retrieval: Retrieval,
    ordered: Sequence[EvidenceItem],
    settings: AnswererSettings,
    room: int,
) -> list[_Content]:
    places = {item.stored.commit.sha: place for place, item in enumerate(ordered)}
    covering = [
        next((item for item in ordered if candidate.target in item.targets), None)
        for candidate in retrieval.searched
    ]
    wanted = {item.stored.commit.sha: item for item in (*covering, *ordered) if item is not None}
    events = _events(retrieval)
    left = int(room * COMPACT_SHARE)
    found: list[_Content] = []
    for commit, item in wanted.items():
        if len(found) == settings.maximum_commits:
            break
        content = _content(retrieval, item, events.get(commit, ()))
        cost = _cost(content.compact)
        if cost <= left:
            left -= cost
            found.append(content)
    return sorted(found, key=lambda content: places[content.compact.sha])


def _content(
    retrieval: Retrieval, item: EvidenceItem, detected: Iterable[HistoryEvent]
) -> _Content:
    commit = item.stored.commit
    message = commit.message
    texts = sentences_in(message.text)
    whole = complete_sentences(texts, cut=message.truncation is not None)
    sentences = tuple(Sentence(number, text) for number, text in enumerate(whole, 1))
    patch = item.patch or KeptPatch((), 0)
    changes = tuple(_excerpts(patch))
    events = tuple(
        dict.fromkeys(
            (
                *(
                    HistoryEvent(_FILE_EVENTS[file.change.kind], _moved(file.change))
                    for file in patch.files
                    if file.change.kind in _FILE_EVENTS
                ),
                *detected,
            )
        )
    )
    detailed = tuple(event for event in events if event.text)
    names = dict.fromkeys(
        _path(change)
        for change in (*(file.change for file in patch.files), *commit.changes)
        if change.new_path is not None or change.old_path is not None
    )
    files = _within_line(list(names)[:LISTED_FILES])
    subject = tuple(
        sentence
        for sentence in sentences[:1]
        if tokens(sentence_line(_LONGEST_LABEL, sentence)) <= LINE_TOKENS
    )
    lines = message.text.strip().splitlines()
    compact = EvidenceCommit(
        label=_LONGEST_LABEL,
        sha=commit.sha,
        date=commit.author.when.date(),
        subject=lines[0] if lines else "",
        files=files,
        more_files=max(len(names), commit.changes_total or 0) - len(files),
        event_names=tuple(dict.fromkeys(event.name for event in events)),
        sentences=subject,
        left_out=LeftOut(len(texts) - len(subject), len(changes), len(detailed)),
        complete=patch.complete and message.truncation is None and message.withheld is None,
    )
    needs = [need for need in retrieval.requirements if commit.sha in need.commits]
    wording = tuple(dict.fromkeys(word for need in needs for word in need.reason_words))
    return _Content(
        when=commit.author.when,
        sentences=sentences[len(subject) :],
        changes=changes,
        events=detailed,
        compact=compact,
        reasons=frozenset(
            sentence.number
            for sentence in sentences
            if wording and reasons_in(sentence.text, wording)
        ),
        introduces=any(need.kind is RequirementKind.INTRODUCTION for need in needs),
        useful=says_something(message.text),
    )


def _within_line(names: Iterable[str]) -> tuple[str, ...]:
    kept: list[str] = []
    left = LINE_TOKENS
    for name in names:
        left -= tokens(name)
        if left < 0:
            break
        kept.append(name)
    return tuple(kept)


def _excerpts(patch: KeptPatch) -> Iterator[Excerpt]:
    for file in patch.files:
        for hunk in file.hunks:
            yield Excerpt(
                _path(file.change),
                tuple(
                    line.kind.value + line.content.text
                    for line in hunk.lines
                    if line.kind is not PatchLineKind.NO_NEWLINE
                ),
            )


def _path(change: RedactedFileChange) -> str:
    name = change.new_path or change.old_path
    return MARKER if name is None else name.text


def _moved(change: RedactedFileChange) -> str:
    if change.kind in (ChangeKind.RENAMED, ChangeKind.COPIED) and change.old_path is not None:
        return f"{change.old_path.text} -> {_path(change)}"
    return _path(change)


def _events(retrieval: Retrieval) -> dict[str, list[HistoryEvent]]:
    found: dict[str, list[HistoryEvent]] = {}
    for finding in retrieval.findings:
        for moment in () if finding.events is None else finding.events.timeline:
            found.setdefault(moment.event.commit, []).append(_described(moment.event))
    return found


def _described(event: Event) -> HistoryEvent:
    match event.detail:
        case LargeChangeDetail():
            return HistoryEvent("unusually large change")
        case RestructureDetail():
            return HistoryEvent("many files renamed together")
        case RevertDetail():
            return HistoryEvent("reverts an earlier commit")
        case OwnershipShiftDetail():
            return HistoryEvent("main contributor changed around this time")
        case ModuleSplitDetail(source=source, targets=targets):
            return HistoryEvent("folder split", f"{source} -> {', '.join(targets)}")
        case DependencyChangeDetail(files=files):
            return HistoryEvent("dependency files changed", ", ".join(map(_key, files)))
        case ReleaseDetail(name=name):
            return HistoryEvent("release", name)


def _key(path: PathKey) -> str:
    return path.text or MARKER


def _filled(
    retrieval: Retrieval, contents: Sequence[_Content], settings: AnswererSettings, room: int
) -> dict[str, EvidenceCommit]:
    shares = settings.shares(model_intents(retrieval))
    rest = room - sum(_cost(content.compact) for content in contents)
    message, code, events = (
        int(rest * share / 100) for share in (shares.message, shares.code, shares.events)
    )
    unhelpful = [content for content in contents if not content.useful]
    moved = message * len(unhelpful) // len(contents)
    taken: set[_Key] = set()
    code += _take(_code_pieces(unhelpful), moved, taken)
    columns = (
        (message - moved, tuple(_message_pieces(contents))),
        (code, tuple(_code_pieces(contents))),
        (events, tuple(_event_pieces(contents))),
    )
    unused = rest - message - code - events
    unused += sum(_take(pieces, size, taken) for size, pieces in columns)
    for _, pieces in sorted(columns, key=lambda column: -column[0]):
        unused = _take(pieces, unused, taken)
    return {content.compact.sha: _with(content, taken) for content in contents}


def _message_pieces(contents: Iterable[_Content]) -> Iterator[_Piece]:
    for rank, content in enumerate(contents):
        for depth, sentence in enumerate(content.sentences):
            yield _Piece(
                (sentence.number not in content.reasons, depth + rank, rank),
                tokens(sentence_line(content.compact.label, sentence)),
                (content.compact.sha, _Column.MESSAGE, depth),
            )


def _code_pieces(contents: Iterable[_Content]) -> Iterator[_Piece]:
    for rank, content in enumerate(contents):
        for depth, change in enumerate(content.changes):
            yield _Piece(
                (not content.introduces, depth + rank, rank),
                sum(map(tokens, change_lines(change))),
                (content.compact.sha, _Column.CODE, depth),
            )


def _event_pieces(contents: Iterable[_Content]) -> Iterator[_Piece]:
    for rank, content in enumerate(contents):
        for depth, event in enumerate(content.events):
            yield _Piece(
                (False, depth + rank, rank),
                tokens(event_line(event)),
                (content.compact.sha, _Column.EVENTS, depth),
            )


def _take(pieces: Iterable[_Piece], size: int, taken: set[_Key]) -> int:
    for piece in sorted(pieces, key=lambda piece: piece.order):
        if piece.key not in taken and piece.cost <= size:
            taken.add(piece.key)
            size -= piece.cost
    return size


def _with(content: _Content, taken: set[_Key]) -> EvidenceCommit:
    compact = content.compact

    def kept(column: _Column, parts: Sequence[T]) -> tuple[T, ...]:
        return tuple(
            part for place, part in enumerate(parts) if (compact.sha, column, place) in taken
        )

    sentences = kept(_Column.MESSAGE, content.sentences)
    changes = kept(_Column.CODE, content.changes)
    events = kept(_Column.EVENTS, content.events)
    return replace(
        compact,
        sentences=(*compact.sentences, *sentences),
        changes=changes,
        events=events,
        left_out=LeftOut(
            compact.left_out.sentences - len(sentences),
            compact.left_out.changes - len(changes),
            compact.left_out.events - len(events),
        ),
    )


def _cost(commit: EvidenceCommit) -> int:
    return sum(map(tokens, commit_lines(commit)))
