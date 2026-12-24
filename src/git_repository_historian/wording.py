from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final

from git_repository_historian.analysers.models import NoteKind as HistoryNoteKind
from git_repository_historian.analysers.models import OwnershipBasis, Person
from git_repository_historian.retriever.models import (
    Intent,
    Note,
    NoteKind,
    RequirementKind,
    Target,
    TargetKind,
)
from git_repository_historian.store.models import PathKey

NOTE_TEXTS: Final[Mapping[HistoryNoteKind, str]] = {
    HistoryNoteKind.HISTORY_INCOMPLETE: "The index does not hold the whole history.",
    HistoryNoteKind.OUTDATED: "The index may be out of date.",
    HistoryNoteKind.LAST_UPDATE_FAILED: "The last update of the index failed.",
    HistoryNoteKind.CHANGES_UNKNOWN: "Commits whose changed files are unknown: {count}.",
    HistoryNoteKind.CHANGES_CUT: "Commits whose list of changed files was cut short: {count}.",
    HistoryNoteKind.RENAMES_LIMITED: "Commits with limited rename detection: {count}.",
    HistoryNoteKind.LINE_COUNTS_MISSING: "Commits without line counts for some files: {count}.",
    HistoryNoteKind.RECREATED: "The file was deleted and created again {count} times.",
    HistoryNoteKind.PATH_GONE: "The file no longer exists.",
    HistoryNoteKind.TOO_FEW_COMMITS: "Too few eligible commits to run: {count}.",
    HistoryNoteKind.LINES_UNCHECKED: "Too few commits with line counts to check lines: {count}.",
    HistoryNoteKind.NO_SPREAD_LINES: (
        "Commit sizes in lines do not vary, so only the minimum applies."
    ),
    HistoryNoteKind.NO_SPREAD_FILES: (
        "Commit sizes in files do not vary, so only the minimum applies."
    ),
}
INTENT_TEXTS: Final[Mapping[Intent, str]] = {
    Intent.WHY_EXISTS: "why it exists",
    Intent.WHEN_CHANGED: "when and why it changed",
    Intent.EVOLUTION: "how it evolved",
    Intent.CHANGES_TOGETHER: "what changes together",
    Intent.OWNERSHIP: "who has the most history",
}
REQUIREMENT_TEXTS: Final[Mapping[RequirementKind, str]] = {
    RequirementKind.INTRODUCTION: "introducing commit",
    RequirementKind.REASON: "possible reason",
    RequirementKind.TOP_EVENTS: "main events",
    RequirementKind.STRUCTURE_EVENTS: "structural events",
    RequirementKind.SHARED_COMMITS: "shared commits of partner files",
    RequirementKind.OWNERSHIP_RESULT: "ownership result",
}
RETRIEVER_NOTE_TEXTS: Final[Mapping[NoteKind, str]] = {
    NoteKind.POLICY_CHANGED: "The redaction rules changed after the index was read.",
    NoteKind.SEARCH_CUT: (
        "A search{target} matched more than {count} commits, so some are left out."
    ),
    NoteKind.MERGE_CODE_NOT_SEARCHED: "Merges whose own code was not searched: {count}.",
    NoteKind.WHOLE_FILE: "Findings{target} cover {count} whole files, not only the topic.",
    NoteKind.NO_TOPIC_FILES: "No file represents{target} well enough to analyse.",
    NoteKind.NAME_NOT_FOUND: "Nothing in the history matches {asked}.",
    NoteKind.RENAMED: "{asked} is now called{target}.",
}
BASIS_TEXTS: Final[Mapping[OwnershipBasis, str]] = {
    OwnershipBasis.WEIGHTED: "recent work counts more",
    OwnershipBasis.RECENT: "last year of history only",
    OwnershipBasis.ALL_TIME: "all of history counts equally",
}
UNSAFE: Final = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]"
)


def visible(text: str) -> str:
    return UNSAFE.sub("\N{REPLACEMENT CHARACTER}", text)


def path_text(path: PathKey | None) -> str:
    if path is None:
        return "-"
    if path.text is None:
        return f"hidden path {path.fingerprint}"
    return visible(path.text)


def person_text(person: Person) -> str:
    return visible(person.name or person.email or f"person {person.key}")


def target_text(target: Target) -> str:
    if target.path is not None:
        return path_text(target.path)
    text = visible(target.text or "")
    if target.kind is TargetKind.FOLDER:
        return f"{text}/"
    return f'{target.kind.value} "{text}"'


def note_text(note: Note) -> str:
    target = "" if note.target is None else target_text(note.target)
    if target:
        plain = note.kind in (NoteKind.RENAMED, NoteKind.NO_TOPIC_FILES)
        target = f" {target}" if plain else f" for {target}"
    return RETRIEVER_NOTE_TEXTS[note.kind].format(
        count=note.count, target=target, asked=note.asked or "the name"
    )
