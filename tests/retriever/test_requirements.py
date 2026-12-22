from __future__ import annotations

from typing import Any, cast

import pytest

from git_repository_historian.analysers.models import Ownership
from git_repository_historian.retriever.models import (
    EvidenceItem,
    Expected,
    Family,
    Findings,
    Intent,
    KeptFile,
    KeptPatch,
    Move,
    Representative,
    Requirement,
    RequirementKind,
    RequirementStatus,
    Target,
    TargetKind,
    Verification,
)
from git_repository_historian.retriever.requirements import check, reasons_in
from git_repository_historian.retriever.settings import DEFAULT_REASON_WORDS
from git_repository_historian.store.models import (
    CodeStatus,
    Coverage,
    IndexState,
    PathKey,
    StoredCommit,
)

MET, NOT_MET, UNKNOWN = RequirementStatus
TARGET = Target(TargetKind.TOPIC, "retry")
TOUCHED = KeptPatch((cast(KeptFile, object()),), 0)


class Named:
    def __init__(self, **values: Any) -> None:
        self.__dict__.update(values)


def state(*, history: bool = True, **code: int) -> IndexState:
    counts = {status: code.get(status.value, 0) for status in CodeStatus}
    return cast(
        IndexState,
        Named(history_complete=history, coverage=Coverage(sum(code.values()), 0, counts)),
    )


def item(
    sha: str,
    message: str = "Change",
    *,
    read: Verification = Verification.VERIFIED,
    patch: KeptPatch = TOUCHED,
    positions: dict[Family, int] | None = None,
) -> EvidenceItem:
    stored = Named(commit=Named(sha=sha, message=Named(text=message)))
    return EvidenceItem(
        cast(StoredCommit, stored),
        (TARGET,),
        positions or {},
        0.0,
        False,
        verification=read,
        unreadable="damaged" if read is Verification.UNREADABLE else None,
        patch=patch if read is Verification.VERIFIED else None,
        move=None if read is Verification.NOT_READ else Move.SAME,
    )


def judge(
    need: Expected,
    *items: EvidenceItem,
    findings: tuple[Findings, ...] = (),
    index: IndexState | None = None,
) -> Requirement:
    (result,) = check([need], items, findings, index or state(), DEFAULT_REASON_WORDS)
    return result


def need(kind: RequirementKind, *groups: tuple[str, ...], **values: Any) -> Expected:
    return Expected(Intent.WHY_EXISTS, kind, values.pop("target", TARGET), groups=groups, **values)


def test_reason_words_are_whole_words() -> None:
    text = "Fixes a leak\nin  order\nto help; because, BECAUSE"
    assert reasons_in(text, DEFAULT_REASON_WORDS) == ("fixes", "in order to", "because")
    assert reasons_in("prefixes and becauses", DEFAULT_REASON_WORDS) == ()


def test_introduction() -> None:
    wanted = need(RequirementKind.INTRODUCTION, ("a",))
    result = judge(wanted, item("a"))
    assert (result.status, result.found, result.commits) == (MET, 1, ("a",))
    assert judge(wanted, item("b")).status is UNKNOWN
    assert judge(wanted, item("a", read=Verification.UNREADABLE)).status is UNKNOWN
    assert judge(wanted, item("a", read=Verification.NOT_READ)).status is UNKNOWN
    assert judge(wanted, item("a"), index=state(history=False)).status is UNKNOWN


def test_an_introduction_that_was_never_found_is_not_met() -> None:
    wanted = need(RequirementKind.INTRODUCTION)
    assert judge(wanted).status is NOT_MET
    assert judge(wanted, index=state(waiting=1)).status is UNKNOWN


def test_a_long_message_without_reason_wording_never_counts() -> None:
    wanted = need(RequirementKind.REASON, ("a", "b"))
    long = item("a", "Explain everything\n\n" + "many words here\n" * 200)
    assert judge(wanted, long, item("b")).status is NOT_MET
    result = judge(wanted, long, item("b", "Short because of b, to avoid c"))
    assert (result.status, result.commits) == (MET, ("b",))
    assert result.reason_words == ("because", "to avoid")


def test_a_reason_must_change_or_name_the_target() -> None:
    wanted = need(RequirementKind.REASON, ("a",))
    nothing = KeptPatch((), 3)
    assert judge(wanted, item("a", "because", patch=nothing)).status is NOT_MET
    named = item("a", "because", patch=nothing, positions={Family.MESSAGE: 1})
    assert judge(wanted, named).status is MET
    asked = need(RequirementKind.REASON, ("a",), target=None)
    assert judge(asked, item("a", "because", patch=nothing)).status is MET


def test_a_reason_stands_even_when_history_is_incomplete() -> None:
    wanted = need(RequirementKind.REASON, ("a",))
    incomplete = state(history=False)
    assert judge(wanted, item("a", "because"), index=incomplete).status is MET
    assert judge(wanted, item("a"), index=incomplete).status is UNKNOWN


def test_unread_reasons_are_unknown() -> None:
    wanted = need(RequirementKind.REASON, ("a", "b"))
    waiting = item("b", "because", read=Verification.NOT_READ)
    assert judge(wanted, item("a"), waiting).status is UNKNOWN


def test_each_event_needs_one_verified_commit() -> None:
    wanted = need(RequirementKind.TOP_EVENTS, ("a", "b"), ("c",), asked=3)
    result = judge(wanted, item("b"), item("c"))
    assert (result.status, result.needed, result.available, result.found) == (MET, 3, 2, 2)
    result = judge(wanted, item("b"))
    assert (result.status, result.found, result.commits) == (UNKNOWN, 1, ("b",))


def test_no_events_is_met_only_with_complete_history() -> None:
    wanted = need(RequirementKind.TOP_EVENTS, asked=3)
    result = judge(wanted)
    assert (result.status, result.available, result.found) == (MET, 0, 0)
    assert judge(wanted, index=state(history=False)).status is UNKNOWN


def test_partners_need_two_shared_commits_each() -> None:
    wanted = need(RequirementKind.SHARED_COMMITS, ("a", "b", "c"), ("b",), each=2, asked=3)
    assert judge(wanted, item("b")).found == 1
    assert judge(wanted, item("b"), item("c")).status is MET


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ({"merge": 5, "indexed": 5}, NOT_MET),
        ({"waiting": 1}, UNKNOWN),
        ({"content_missing": 1}, UNKNOWN),
        ({"limit_reached": 1}, UNKNOWN),
        ({"withheld": 1}, UNKNOWN),
    ],
)
def test_merges_alone_never_give_unknown(code: dict[str, int], expected: RequirementStatus) -> None:
    wanted = need(RequirementKind.REASON, ("a",))
    assert judge(wanted, item("a"), index=state(**code)).status is expected


def test_ownership_belongs_to_its_target_and_file() -> None:
    path, other = PathKey("a.py"), PathKey("b.py")

    def finding(file: PathKey | None, owners: tuple[str, ...]) -> Findings:
        shown = None if file is None else Representative(file, 1, 1, False)
        return Findings(TARGET, shown, cast(Ownership, Named(owners=owners)))

    wanted = need(RequirementKind.OWNERSHIP_RESULT, file=path)
    result = judge(wanted, findings=(finding(path, ("p",)),))
    assert (result.status, result.file) == (MET, path)
    assert judge(wanted, findings=(finding(None, ("p",)),)).status is MET
    assert judge(wanted, findings=(finding(other, ("p",)),)).status is NOT_MET
    assert judge(wanted, findings=(finding(path, ()),)).status is NOT_MET
    assert judge(wanted).status is NOT_MET
    partial = state(history=False)
    assert judge(wanted, findings=(finding(path, ("p",)),), index=partial).status is UNKNOWN


def test_what_could_not_be_looked_for_is_never_met() -> None:
    wanted = need(RequirementKind.TOP_EVENTS, possible=False)
    assert judge(wanted).status is NOT_MET
    assert judge(wanted, index=state(history=False)).status is UNKNOWN
