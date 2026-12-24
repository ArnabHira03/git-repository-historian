from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from typing import Any, get_args, get_type_hints

import pytest

from git_repository_historian import models as reader
from git_repository_historian.redaction import models as redacted
from git_repository_historian.redaction.policy import FIELD_DECISIONS, FieldDecision

ROOTS = (
    reader.Snapshot,
    reader.Commit,
    reader.StreamSummary,
    reader.RefsResult,
    reader.RefChanges,
    reader.PatchResult,
    reader.PatchEntry,
    reader.ChosenCommit,
)

COUNTERPARTS: dict[type, type] = {
    reader.LimitRecord: redacted.RedactedLimit,
    reader.Gap: redacted.RedactedGap,
    reader.Certainty: redacted.RedactedCertainty,
    reader.ReaderWarning: redacted.RedactedWarning,
    reader.RepoPath: redacted.SafeName,
    reader.Message: redacted.RedactedText,
    reader.RefPosition: redacted.RedactedRefPosition,
    reader.HeadState: redacted.RedactedHeadState,
    reader.Snapshot: redacted.RedactedSnapshot,
    reader.Ref: redacted.RedactedRef,
    reader.RefsResult: redacted.RedactedRefsResult,
    reader.Identity: redacted.RedactedIdentity,
    reader.Person: redacted.RedactedPerson,
    reader.FileChange: redacted.RedactedFileChange,
    reader.CommitReference: reader.CommitReference,
    reader.Commit: redacted.RedactedCommit,
    reader.StreamSummary: redacted.RedactedStreamSummary,
    reader.RefChange: redacted.RedactedRefChange,
    reader.HeadChange: redacted.RedactedHeadChange,
    reader.RefChanges: redacted.RedactedRefChanges,
    reader.PatchLine: redacted.RedactedPatchLine,
    reader.Hunk: redacted.RedactedHunk,
    reader.FilePatch: redacted.RedactedFilePatch,
    reader.PatchResult: redacted.RedactedPatchResult,
    reader.PatchEntry: redacted.RedactedPatchEntry,
    reader.CommitText: redacted.RedactedCommitText,
    reader.ChosenCommit: redacted.RedactedChosenCommit,
}

COPIED_TEXT = {
    (reader.Gap, "object_ids"),
    (reader.ReaderWarning, "object_id"),
    (reader.RefPosition, "target"),
    (reader.HeadState, "sha"),
    (reader.Snapshot, "shallow_boundary"),
    (reader.Snapshot, "mailmap_blob"),
    (reader.Ref, "target"),
    (reader.Ref, "peeled_commit"),
    (reader.FileChange, "old_mode"),
    (reader.FileChange, "new_mode"),
    (reader.FileChange, "old_object"),
    (reader.FileChange, "new_object"),
    (reader.CommitReference, "object_id"),
    (reader.Commit, "sha"),
    (reader.Commit, "tree"),
    (reader.Commit, "parents"),
    (reader.Commit, "missing_parents"),
    (reader.StreamSummary, "last_delivered"),
    (reader.RefChange, "old_target"),
    (reader.RefChange, "new_target"),
    (reader.RefChanges, "newly_reachable"),
    (reader.RefChanges, "newly_unreachable"),
    (reader.PatchResult, "commit"),
    (reader.PatchResult, "parent"),
    (reader.PatchEntry, "commit"),
    (reader.ChosenCommit, "sha"),
}

LEAVES = {reader.RepoPath, reader.Message}
RESULTS = {COUNTERPARTS[root] for root in ROOTS}


def types_in(hint: Any) -> Iterator[Any]:
    arguments = get_args(hint)
    if not arguments:
        yield hint
    for argument in arguments:
        yield from types_in(argument)


def field_types(owner: type) -> dict[str, set[Any]]:
    hints = get_type_hints(owner)
    return {f.name: set(types_in(hints[f.name])) for f in dataclasses.fields(owner)}


def records_in(found: set[Any]) -> set[type]:
    return {item for item in found if dataclasses.is_dataclass(item)}


def covered_types() -> set[type]:
    found: set[type] = set()
    waiting: list[type] = list(ROOTS)
    while waiting:
        current = waiting.pop()
        if current in found:
            continue
        found.add(current)
        for kinds in field_types(current).values():
            waiting.extend(records_in(kinds))
    return found


COVERED = sorted(covered_types(), key=lambda item: item.__name__)


def test_every_covered_type_has_decisions_and_a_counterpart() -> None:
    assert set(FIELD_DECISIONS) == set(COVERED)
    assert set(COUNTERPARTS) == set(COVERED)


@pytest.mark.parametrize("owner", COVERED)
def test_every_field_has_a_decision(owner: type) -> None:
    assert set(FIELD_DECISIONS[owner]) == {f.name for f in dataclasses.fields(owner)}


@pytest.mark.parametrize("owner", COVERED)
def test_decisions_fit_the_field_types(owner: type) -> None:
    for name, kinds in field_types(owner).items():
        decision = FIELD_DECISIONS[owner][name]
        assert (decision is FieldDecision.CONVERT) == bool(records_in(kinds)), name
        if decision in (FieldDecision.SCAN, FieldDecision.FINGERPRINT):
            assert kinds & {str, bytes}, name
        if decision is FieldDecision.COPY and kinds & {str, bytes}:
            assert (owner, name) in COPIED_TEXT, name


def test_copied_text_list_has_no_stale_entries() -> None:
    for owner, name in COPIED_TEXT:
        assert FIELD_DECISIONS[owner][name] is FieldDecision.COPY


@pytest.mark.parametrize("owner", COVERED)
def test_counterpart_matches_decisions(owner: type) -> None:
    source = field_types(owner)
    target = field_types(COUNTERPARTS[owner])
    for name, decision in FIELD_DECISIONS[owner].items():
        if decision is FieldDecision.DROP:
            assert name not in target, name
        elif decision is FieldDecision.COPY:
            assert target[name] == source[name], name
        elif decision is FieldDecision.CONVERT:
            assert records_in(target[name]) == {
                COUNTERPARTS[item] for item in records_in(source[name])
            }, name
        elif owner in LEAVES:
            assert target[name] == {str}, name
        elif decision is FieldDecision.SCAN:
            assert target[name] - {type(None)} == {redacted.RedactedText}, name
        else:
            assert target[name] - {type(None)} == {redacted.SafeName}, name


@pytest.mark.parametrize("owner", COVERED)
def test_added_fields_are_known(owner: type) -> None:
    if owner in LEAVES:
        return
    counterpart = COUNTERPARTS[owner]
    added = set(field_types(counterpart)) - set(FIELD_DECISIONS[owner])
    expected = {"policy_version"} if counterpart in RESULTS else set()
    if counterpart is redacted.RedactedCertainty:
        expected = {"redaction_gaps"}
    assert added == expected
