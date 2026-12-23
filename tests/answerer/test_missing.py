from __future__ import annotations

from dataclasses import replace

import pytest

from git_repository_historian.analysers.models import Note as HistoryNote
from git_repository_historian.analysers.models import NoteKind as HistoryNoteKind
from git_repository_historian.answerer.missing import (
    STOPS,
    missing_information,
    not_found_text,
    reading_notes,
)
from git_repository_historian.answerer.models import LeftOut, Selection, Writing
from git_repository_historian.answerer.selection import select
from git_repository_historian.answerer.settings import AnswererSettings
from git_repository_historian.retriever.models import (
    Candidate,
    Intent,
    Lead,
    MatchKind,
    Note,
    NoteKind,
    Requirement,
    RequirementKind,
    RequirementStatus,
    Retrieval,
    StopReason,
    Target,
    TargetKind,
    Verification,
)
from git_repository_historian.store.models import CodeStatus, PathKey
from tests.answerer.conftest import Ask
from tests.conftest import TestRepo
from tests.redaction.test_wrapper import token

TARGET = Target(TargetKind.FILE, path=PathKey("a.py"))


@pytest.fixture
def found(repo: TestRepo, ask: Ask) -> Retrieval:
    repo.commit_file("a.py", "x = 1\n", "Add it because of load")
    repo.commit_file("a.py", "x = 2\n", "Tune it")
    return ask("Why does a.py exist?")


def missing(
    found: Retrieval, selection: Selection | None = None, writing: Writing | None = None
) -> tuple[str, ...]:
    return missing_information(found, selection, writing)


def test_a_complete_retrieval_has_nothing_missing(found: Retrieval) -> None:
    selection = select(found, AnswererSettings(), 2500)
    assert missing(found, selection, Writing.WRITTEN) == ()


def need(kind: RequirementKind, available: int, count: int, **values: object) -> Requirement:
    chosen = {"status": RequirementStatus.NOT_MET, "target": TARGET, **values}
    return Requirement(
        Intent.WHY_EXISTS, kind, available=available, found=count, needed=3, **chosen
    )


@pytest.mark.parametrize(
    ("requirement", "text"),
    [
        (
            need(RequirementKind.INTRODUCTION, 1, 0),
            "No introducing commit for a.py was confirmed.",
        ),
        (
            need(RequirementKind.INTRODUCTION, 1, 1, status=RequirementStatus.UNKNOWN),
            "An earlier introducing commit for a.py may exist, as the history is incomplete.",
        ),
        (
            need(RequirementKind.REASON, 9, 0),
            "No commit with a possible reason for a.py was found.",
        ),
        (
            need(RequirementKind.REASON, 9, 1, file=PathKey("b.py")),
            "Commits with a possible reason for a.py in b.py: 1 found of 3 wanted.",
        ),
        (
            need(RequirementKind.TOP_EVENTS, 3, 1, target=None),
            "Main events: 1 of 3 confirmed.",
        ),
        (
            need(RequirementKind.STRUCTURE_EVENTS, 0, 0),
            "No structural events for a.py were found.",
        ),
        (
            need(RequirementKind.SHARED_COMMITS, 2, 2, status=RequirementStatus.UNKNOWN),
            "More shared commits of partner files for a.py may exist, "
            "as the history is incomplete.",
        ),
    ],
)
def test_unmet_requirements_are_named(
    found: Retrieval, requirement: Requirement, text: str
) -> None:
    assert missing(replace(found, requirements=(requirement, requirement))) == (text,)
    met = replace(requirement, status=RequirementStatus.MET)
    assert missing(replace(found, requirements=(met,))) == ()


def test_a_missing_ownership_result_is_left_to_its_section(found: Retrieval) -> None:
    owned = need(RequirementKind.OWNERSHIP_RESULT, 0, 0)
    assert missing(replace(found, requirements=(owned,))) == ()


@pytest.mark.parametrize("stop", StopReason)
def test_unread_commits_say_why_reading_stopped(found: Retrieval, stop: StopReason) -> None:
    first, second = found.items
    unread = replace(second, verification=Verification.NOT_READ, patch=None, move=None)
    [text] = missing(replace(found, items=(first, unread), stop=stop))
    assert text == f"1 matching commit was not read, because {STOPS[stop]}."


def test_unreadable_commits_are_counted(found: Retrieval) -> None:
    items = tuple(
        replace(item, verification=Verification.UNREADABLE, patch=None, unreadable="limit")
        for item in found.items
    )
    assert missing(replace(found, items=items)) == ("2 matching commits could not be read.",)


def test_targets_that_were_not_searched_are_named(found: Retrieval) -> None:
    others = tuple(
        Candidate(Target(TargetKind.NAME, f"n{number}"), MatchKind.CODE_NAME, 1)
        for number in range(4)
    )
    assert missing(replace(found, not_searched=others[:1])) == (
        '1 possible match was not searched: name "n0".',
    )
    assert missing(replace(found, not_searched=others)) == (
        '4 possible matches were not searched, such as name "n0", name "n1", name "n2".',
    )


def test_incomplete_history_and_code_are_reported(found: Retrieval) -> None:
    code = {**found.state.coverage.code, CodeStatus.WAITING: 2, CodeStatus.MERGE: 5}
    coverage = replace(found.state.coverage, code=code)
    changed = replace(
        found,
        state=replace(found.state, coverage=coverage),
        history_notes=(HistoryNote(HistoryNoteKind.HISTORY_INCOMPLETE),),
        notes=(Note(NoteKind.POLICY_CHANGED), Note(NoteKind.RENAMED, target=TARGET, asked="o")),
    )
    assert missing(changed) == (
        "The index does not hold the whole history.",
        "The code of 2 commits was not fully searched.",
        "The redaction rules changed after the index was read.",
    )
    assert reading_notes(changed) == ("o is now called a.py.",)


def test_analysis_notes_are_given_once_with_the_highest_count(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("a.py", "x = 1\n", "Add it")
    found = ask("Who owns a.py and what changes together with it?")
    [finding] = found.findings
    assert finding.ownership is not None and finding.partners is not None
    kind = HistoryNoteKind.CHANGES_CUT
    few, many = (
        replace(result.evidence, notes=(HistoryNote(kind, count),))
        for result, count in ((finding.ownership, 2), (finding.partners, 7))
    )
    changed = replace(
        finding,
        ownership=replace(finding.ownership, evidence=few),
        partners=replace(finding.partners, evidence=many),
    )
    assert missing(replace(found, findings=(changed,))) == (
        "Commits whose list of changed files was cut short: 7.",
    )


def test_leads_are_marked_as_not_evidence(found: Retrieval) -> None:
    lead = Lead(found.items[0].stored, (TARGET,))
    [text] = missing(replace(found, leads=(lead, lead)))
    assert text.startswith("Leads, not evidence: 2 commits also matched")


def test_trimmed_evidence_is_reported_only_when_a_model_saw_it(found: Retrieval) -> None:
    selection = select(found, AnswererSettings(), 2500)
    first, *rest = selection.commits
    trimmed = replace(
        selection,
        commits=(replace(first, left_out=LeftOut(2, 1, 0), complete=False), *rest),
        commits_left_out=3,
        reduced=True,
    )
    left, part = (
        "3 confirmed commits were left out to keep the evidence small.",
        "1 commit used here could be read only in part.",
    )
    assert missing(found, trimmed, Writing.NO_MODEL) == (left, part)
    assert missing(found, trimmed, Writing.WRITTEN) == (
        left,
        "Not shown to the model, for space: 2 message sentences, 1 code change.",
        "The evidence was made smaller, because the model can read only a short text.",
        part,
    )


@pytest.mark.parametrize("where", ["message", "code"])
def test_redacted_content_is_reported(repo: TestRepo, ask: Ask, where: str) -> None:
    secret = token("ghp_")
    message, code = ("Add it with " + secret, "x\n") if where == "message" else ("Add it", secret)
    repo.commit_file("a.py", code, message)
    found = ask("Why does a.py exist?")
    lines = missing(found, select(found, AnswererSettings(), 2500), Writing.WRITTEN)
    assert "Redaction removed content from 1 commit used here." in lines
    assert not any("ghp_" in line for line in lines)


def test_a_target_that_was_not_found_is_said_once(repo: TestRepo, ask: Ask) -> None:
    repo.commit_file("engine.py", "x = 1\n", "Add it")
    found = ask("Why does engin.py exist?")
    assert found.not_found is not None
    assert not_found_text(found.not_found) == (
        "Nothing in the history matches engin.py. 1 commit was searched."
    )
    assert missing(found) == ()
