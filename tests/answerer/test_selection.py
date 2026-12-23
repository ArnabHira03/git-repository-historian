from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from git_repository_historian.answerer.models import EvidenceCommit, LeftOut, Selection, Shares
from git_repository_historian.answerer.prompt import commit_lines, tokens
from git_repository_historian.answerer.selection import select
from git_repository_historian.answerer.settings import AnswererSettings
from git_repository_historian.models import LimitKind
from git_repository_historian.redaction.models import SEAL, RedactedLimit, RedactedText
from git_repository_historian.retriever.models import (
    Candidate,
    EvidenceItem,
    MatchKind,
    Move,
    RequirementKind,
    Retrieval,
    Target,
    TargetKind,
    Verification,
)
from tests.answerer.conftest import Ask
from tests.conftest import TestRepo

WHY = "Why does engine.py exist?"


def pick(found: Retrieval, room: int = 2500, **values: Any) -> Selection:
    chosen = select(found, AnswererSettings(**values), room)
    shown = sum(tokens(line) for commit in chosen.commits for line in commit_lines(commit))
    assert shown == chosen.tokens <= room
    return chosen


def ids(chosen: Selection) -> list[str]:
    return [commit.sha for commit in chosen.commits]


def ranked(chosen: Selection) -> list[str]:
    labels = {commit.label: commit.sha for commit in chosen.commits}
    return [labels[label] for label in chosen.ranked]


def only(chosen: Selection, sha: str) -> EvidenceCommit:
    (found,) = [commit for commit in chosen.commits if commit.sha == sha]
    return found


def with_message(item: EvidenceItem, message: RedactedText) -> EvidenceItem:
    commit = replace(item.stored.commit, seal=SEAL, message=message)
    return replace(item, stored=replace(item.stored, commit=commit))


def busy(repo: TestRepo, count: int) -> list[str]:
    return [
        repo.commit_file("engine.py", f"speed = {number}\n", f"Set engine speed {number}")
        for number in range(count)
    ]


def test_commits_are_labelled_oldest_first(repo: TestRepo, ask: Ask) -> None:
    made = busy(repo, 4)
    chosen = pick(ask(WHY))
    assert ids(chosen) == made
    assert [commit.label for commit in chosen.commits] == ["C1", "C2", "C3", "C4"]
    assert set(chosen.ranked) == {"C1", "C2", "C3", "C4"}
    assert (chosen.commits_left_out, chosen.reduced) == (0, False)


def test_requirement_commits_come_first_then_the_ranking(repo: TestRepo, ask: Ask) -> None:
    made = busy(repo, 6)
    found = ask(WHY)
    found = replace(
        found,
        items=tuple(sorted(found.items, key=lambda i: -i.stored.commit.author.when.timestamp())),
    )
    (intro,) = [n for n in found.requirements if n.kind is RequirementKind.INTRODUCTION]
    assert intro.commits == (made[0],)
    chosen = pick(found, maximum_commits=3)
    assert ranked(chosen) == [made[0], made[5], made[4]]
    assert chosen.commits_left_out == 3


def test_requirements_of_code_written_parts_do_not_count(repo: TestRepo, ask: Ask) -> None:
    made = busy(repo, 3)
    found = ask("Why does engine.py exist and what changes together with it?")
    best = found.items[0].stored.commit.sha
    others = tuple(
        replace(need, kind=RequirementKind.SHARED_COMMITS, commits=(made[2],))
        for need in found.requirements
        if need.kind is RequirementKind.SHARED_COMMITS
    )
    assert others
    assert ranked(pick(replace(found, requirements=others)))[0] == best


def test_unread_unreadable_and_leads_are_never_evidence(repo: TestRepo, ask: Ask) -> None:
    busy(repo, 3)
    found = ask(WHY)
    first, second, third = found.items
    unread = replace(first, verification=Verification.NOT_READ, patch=None, move=None)
    broken = replace(
        second,
        verification=Verification.UNREADABLE,
        patch=None,
        unreadable="damaged",
        move=Move.SAME,
    )
    chosen = pick(replace(found, items=(unread, broken, third)))
    assert ids(chosen) == [third.stored.commit.sha]
    assert chosen.commits_left_out == 0
    assert pick(replace(found, items=(unread, broken))).commits == ()


def test_every_searched_target_gets_a_commit(repo: TestRepo, ask: Ask) -> None:
    busy(repo, 5)
    found = ask(WHY)
    other = Target(TargetKind.TOPIC, "other")
    last = replace(found.items[-1], targets=(other,))
    found = replace(
        found,
        items=(*found.items[:-1], last),
        searched=(*found.searched, Candidate(other, MatchKind.TOPIC, 1)),
        requirements=(),
    )
    chosen = pick(found, maximum_commits=2)
    assert ranked(chosen) == [found.items[0].stored.commit.sha, last.stored.commit.sha]


def test_no_sentence_or_change_is_cut(repo: TestRepo, ask: Ask) -> None:
    body = "\n".join(f"Sentence number {number} tells a part of it." for number in range(60))
    code = "".join(f"value_{number} = {number}\n" for number in range(40))
    made = repo.commit_file("engine.py", code, f"Add the engine\n\n{body}")
    chosen = pick(ask(WHY), room=700)
    commit = only(chosen, made)
    whole = {f"Sentence number {number} tells a part of it." for number in range(60)}
    texts = [sentence.text for sentence in commit.sentences]
    assert texts[0] == "Add the engine"
    assert set(texts[1:]) < whole
    assert commit.left_out.sentences == 60 - len(texts[1:])
    assert [sentence.number for sentence in commit.sentences] == sorted(
        sentence.number for sentence in commit.sentences
    )
    assert (commit.changes, commit.left_out.changes) == ((), 1)
    (change,) = only(pick(ask(WHY)), made).changes
    assert change.lines == tuple(f"+{line}" for line in code.splitlines())


def test_a_reason_is_kept_before_other_text(repo: TestRepo, ask: Ask) -> None:
    filler = "\n".join(f"Detail number {number} is not important here." for number in range(80))
    message = f"Add the engine\n\n{filler}\nThis exists because of load."
    made = repo.commit_file("engine.py", "x = 1\n", message)
    commit = only(pick(ask(WHY), room=500), made)
    assert commit.left_out.sentences > 0
    assert commit.sentences[-1].text == "This exists because of load."
    assert commit.sentences[-1].number == 82


def test_shares_decide_and_unused_share_passes_on(repo: TestRepo, ask: Ask) -> None:
    body = "\n".join(f"Sentence number {number} tells a part of it." for number in range(60))
    code = "".join(f"value_{number} = {number}\n" for number in range(60))
    made = repo.commit_file("engine.py", code, f"Add the engine\n\n{body}")
    found = ask(WHY)
    talk = only(pick(found, 900, why_shares=Shares(100, 0, 0)), made)
    work = only(pick(found, 900, why_shares=Shares(0, 100, 0)), made)
    assert (len(talk.changes), len(work.changes)) == (0, 1)
    assert len(talk.sentences) > len(work.sentences) > 1
    assert only(pick(found, 2500, why_shares=Shares(100, 0, 0)), made).changes


def test_an_unhelpful_message_passes_its_share_to_code(repo: TestRepo, ask: Ask) -> None:
    code = "".join(f"value_{number} = {number}\n" for number in range(40))
    long = "\n".join(f"Sentence number {number} tells a part of it." for number in range(99))
    silent = repo.commit_file("engine.py", code, "fix")
    talks = repo.commit_file("engine.py", code.replace("=", "=="), f"Compare values\n\n{long}")
    found = ask(WHY)
    found = replace(found, requirements=())
    chosen = pick(found, 1600, why_shares=Shares(80, 20, 0))
    assert (len(only(chosen, silent).changes), len(only(chosen, talks).changes)) == (1, 0)
    assert only(chosen, talks).sentences


def test_introducing_code_comes_first_for_why(repo: TestRepo, ask: Ask) -> None:
    code = "".join(f"value_{number} = {number}\n" for number in range(20))
    first = repo.commit_file("engine.py", code, "Add the engine")
    later = repo.commit_file("engine.py", code.replace("=", "=="), "Compare engine values")
    found = ask(WHY)
    found = replace(
        found,
        items=tuple(sorted(found.items, key=lambda item: item.stored.commit.sha == first)),
        requirements=tuple(
            need for need in found.requirements if need.kind is RequirementKind.INTRODUCTION
        ),
    )
    chosen = pick(found, room=380)
    assert (len(only(chosen, first).changes), len(only(chosen, later).changes)) == (1, 0)


def test_events_and_renames_are_named(repo: TestRepo, ask: Ask) -> None:
    first = repo.commit_file("motor.py", "".join(f"x{n} = {n}\n" for n in range(9)), "Add it")
    repo.git("mv", "motor.py", "engine.py")
    renamed = repo.commit("Rename it")
    chosen = pick(ask("How did engine.py evolve?"))
    assert only(chosen, first).event_names == ("file added",)
    assert only(chosen, first).events[0].text == "motor.py"
    assert only(chosen, renamed).events[0].text == "motor.py -> engine.py"


def test_detected_events_are_named(repo: TestRepo, ask: Ask) -> None:
    made = busy(repo, 3)
    message = f"Undo it\n\nThis reverts commit {made[-1]}."
    undone = repo.commit_file("engine.py", "speed = 1\n", message)
    chosen = pick(ask("When and why did engine.py change?"))
    assert only(chosen, undone).event_names == ("reverts an earlier commit",)


def test_an_oversized_first_sentence_leaves_the_compact_line(repo: TestRepo, ask: Ask) -> None:
    made = repo.commit_file("engine.py", "x = 1\n", "Add the engine " + "again and " * 400)
    commit = only(pick(ask(WHY), room=300), made)
    assert commit.sentences == ()
    assert commit.left_out.sentences == 1
    assert commit.subject.startswith("Add the engine again")


def test_a_shortened_message_loses_its_cut_sentence(repo: TestRepo, ask: Ask) -> None:
    busy(repo, 1)
    found = ask(WHY)
    text = RedactedText(seal=SEAL, text="x")
    limit = RedactedLimit(seal=SEAL, kind=next(iter(LimitKind)), value=1, affected=text)
    message = RedactedText(seal=SEAL, text="Add it. This was cut off in the mid", truncation=limit)
    found = replace(found, items=(with_message(found.items[0], message),))
    (commit,) = pick(found).commits
    assert [sentence.text for sentence in commit.sentences] == ["Add it."]
    assert (commit.left_out, commit.complete) == (LeftOut(sentences=1), False)


@pytest.mark.parametrize("room", [0, 1, 10, 30, 60, 120, 250])
def test_a_small_room_is_never_exceeded(repo: TestRepo, ask: Ask, room: int) -> None:
    busy(repo, 5)
    chosen = pick(ask(WHY), room=room)
    assert chosen.reduced
    assert len(chosen.commits) + chosen.commits_left_out == 5
    assert bool(chosen.commits) is (room >= 120)


def test_the_same_retrieval_gives_the_same_selection(repo: TestRepo, ask: Ask) -> None:
    busy(repo, 5)
    found = ask(WHY)
    assert pick(found) == pick(found)
