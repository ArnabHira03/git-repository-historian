from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from typing import Final

from git_repository_historian.analysers.models import Note as HistoryNote
from git_repository_historian.answerer.computed import counted
from git_repository_historian.answerer.models import Selection, Writing
from git_repository_historian.answerer.prompt import one_line
from git_repository_historian.redaction.models import RedactedText, SafeName
from git_repository_historian.retriever.models import (
    EvidenceItem,
    NoteKind,
    NotFound,
    Outcome,
    Requirement,
    RequirementKind,
    RequirementStatus,
    Retrieval,
    StopReason,
    Verification,
)
from git_repository_historian.store.models import CodeStatus
from git_repository_historian.wording import (
    NOTE_TEXTS,
    REQUIREMENT_TEXTS,
    note_text,
    path_text,
    target_text,
)

LISTED: Final = 3
READING_NOTES: Final = frozenset({NoteKind.RENAMED, NoteKind.WHOLE_FILE})
SHOWN_TO_MODEL: Final = frozenset({Writing.WRITTEN, Writing.UNUSABLE})
UNREAD_CODE: Final = (
    CodeStatus.WAITING,
    CodeStatus.CONTENT_MISSING,
    CodeStatus.LIMIT_REACHED,
    CodeStatus.WITHHELD,
)
STOPS: Final[Mapping[StopReason, str]] = {
    StopReason.REQUIREMENTS_MET: "reading stopped once enough evidence was found",
    StopReason.CANDIDATES_RAN_OUT: "there were no more commits to read",
    StopReason.COMMIT_LIMIT: "the commit limit was reached",
    StopReason.TIME_LIMIT: "the time limit was reached",
}


def not_found_text(found: NotFound) -> str:
    asked = ", ".join(found.asked)
    searched = counted(found.commits_searched, "commit was", "commits were")
    return one_line(f"Nothing in the history matches {asked}. {searched} searched.")


def reading_notes(retrieval: Retrieval) -> tuple[str, ...]:
    return _lines(note_text(note) for note in retrieval.notes if note.kind in READING_NOTES)


def missing_information(
    retrieval: Retrieval, selection: Selection | None, writing: Writing | None
) -> tuple[str, ...]:
    return _lines(_found(retrieval, selection, writing))


def _lines(texts: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(map(one_line, texts)))


def _found(
    retrieval: Retrieval, selection: Selection | None, writing: Writing | None
) -> Iterator[str]:
    for need in retrieval.requirements:
        if (
            need.status is not RequirementStatus.MET
            and need.kind is not RequirementKind.OWNERSHIP_RESULT
        ):
            yield _requirement(need)
    yield from _reading(retrieval)
    yield from _history(retrieval)
    if selection is not None:
        yield from _evidence(retrieval, selection, writing)
    if retrieval.leads:
        leads = counted(len(retrieval.leads), "commit")
        yield (
            f"Leads, not evidence: {leads} also matched, but outside the current history "
            "or missing from Git."
        )


def _requirement(need: Requirement) -> str:
    about = "" if need.target is None else f" for {target_text(need.target)}"
    if need.file is not None and (need.target is None or need.target.path != need.file):
        about += f" in {path_text(need.file)}"
    if need.kind is RequirementKind.INTRODUCTION:
        if need.found:
            return f"An earlier introducing commit{about} may exist, as the history is incomplete."
        return f"No introducing commit{about} was confirmed."
    name = REQUIREMENT_TEXTS[need.kind]
    if need.kind is RequirementKind.REASON:
        if not need.found:
            return f"No commit with a possible reason{about} was found."
        return f"Commits with a possible reason{about}: {need.found} found of {need.needed} wanted."
    if not need.available:
        return f"No {name}{about} were found."
    if need.found >= need.available:
        return f"More {name}{about} may exist, as the history is incomplete."
    return f"{name.capitalize()}{about}: {need.found} of {need.available} confirmed."


def _reading(retrieval: Retrieval) -> Iterator[str]:
    unread = sum(item.verification is Verification.NOT_READ for item in retrieval.items)
    if unread and retrieval.stop is not None:
        commits = counted(unread, "matching commit was", "matching commits were")
        yield f"{commits} not read, because {STOPS[retrieval.stop]}."
    unreadable = sum(item.verification is Verification.UNREADABLE for item in retrieval.items)
    if unreadable:
        yield f"{counted(unreadable, 'matching commit')} could not be read."
    others = retrieval.not_searched
    if others:
        named = ", ".join(target_text(item.target) for item in others[:LISTED])
        such = ": " if len(others) <= LISTED else ", such as "
        matches = counted(len(others), "possible match was", "possible matches were")
        yield f"{matches} not searched{such}{named}."


def _history(retrieval: Retrieval) -> Iterator[str]:
    notes: dict[tuple[str, str], HistoryNote] = {}
    analysed = (
        result.evidence.notes
        for finding in retrieval.findings
        for result in (finding.ownership, finding.partners, finding.pairs)
        if result is not None
    )
    for note in (*retrieval.history_notes, *(note for found in analysed for note in found)):
        about = "" if note.path is None else f"{path_text(note.path)}: "
        key = about, note.kind.value
        if key not in notes or notes[key].count < note.count:
            notes[key] = note
    for (about, _), note in notes.items():
        yield about + NOTE_TEXTS[note.kind].format(count=note.count)
    if retrieval.outcome is Outcome.TARGET_NEEDED:
        return
    code = retrieval.state.coverage.code
    unsearched = sum(code.get(status, 0) for status in UNREAD_CODE)
    if unsearched:
        yield f"The code of {counted(unsearched, 'commit')} was not fully searched."
    for unmet in retrieval.notes:
        repeated = unmet.kind is NoteKind.NAME_NOT_FOUND and retrieval.outcome is Outcome.NOT_FOUND
        if unmet.kind not in READING_NOTES and not repeated:
            yield note_text(unmet)


def _evidence(retrieval: Retrieval, selection: Selection, writing: Writing | None) -> Iterator[str]:
    if selection.commits_left_out:
        commits = counted(
            selection.commits_left_out, "confirmed commit was", "confirmed commits were"
        )
        yield f"{commits} left out to keep the evidence small."
    if writing in SHOWN_TO_MODEL:
        parts = [
            counted(sum(getattr(commit.left_out, name) for commit in selection.commits), one)
            for name, one in (
                ("sentences", "message sentence"),
                ("changes", "code change"),
                ("events", "event detail"),
            )
        ]
        parts = [part for part in parts if not part.startswith("0 ")]
        if parts:
            yield f"Not shown to the model, for space: {', '.join(parts)}."
        if selection.reduced:
            yield "The evidence was made smaller, because the model can read only a short text."
    shown = {commit.sha for commit in selection.commits}
    removed = sum(_redacted(item) for item in retrieval.items if item.stored.commit.sha in shown)
    if removed:
        yield f"Redaction removed content from {counted(removed, 'commit')} used here."
    partial = sum(not commit.complete for commit in selection.commits)
    if partial:
        yield f"{counted(partial, 'commit')} used here could be read only in part."


def _redacted(item: EvidenceItem) -> bool:
    files = () if item.patch is None else item.patch.files
    texts: list[RedactedText | SafeName | None] = [item.stored.commit.message]
    for file in files:
        texts.extend((file.change.old_path, file.change.new_path))
        for hunk in file.hunks:
            texts.append(hunk.section)
            texts.extend(line.content for line in hunk.lines)
    return any(text is not None and (text.removals or text.withheld) for text in texts)
