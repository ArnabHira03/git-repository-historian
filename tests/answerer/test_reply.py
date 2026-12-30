from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from git_repository_historian.answerer.models import (
    Checked,
    Claim,
    EvidenceCommit,
    Quote,
    Selection,
    Sentence,
)
from git_repository_historian.answerer.reply import CAUSE_WORDS, check_reply

FIRST, SECOND = "a" * 40, "b" * 40
RAW = "It exists\n  because of load."


def commit(label: str, sha: str, *texts: str) -> EvidenceCommit:
    sentences = tuple(Sentence(number, text) for number, text in enumerate(texts, 1))
    return EvidenceCommit(label, sha, date(2020, 1, 1), "s", (), 0, (), sentences)


SELECTION = Selection(
    (commit("C1", FIRST, "Add it", RAW), commit("C2", SECOND, "Change it")), ("C1",), 0, 1, 1, False
)


def said(text: str, *commits: str) -> dict[str, Any]:
    return {"text": text, "commits": list(commits)}


def reply(**values: Any) -> dict[str, Any]:
    return {"facts": [], "reasons": [], "inferences": [], "no_reason_found": False, **values}


def checked(**values: Any) -> Checked:
    found = check_reply(reply(**values), SELECTION)
    assert found is not None
    return found


def test_a_good_reply_keeps_everything_with_full_commit_ids() -> None:
    found = checked(
        facts=[said("It was added.", "C1")],
        reasons=["C1.2"],
        inferences=[said("It was likely needed because of load.", "C1", "C2")],
    )
    assert found == Checked(
        facts=(Claim("It was added.", (FIRST,)),),
        reasons=(Quote(RAW, FIRST, 2),),
        inferences=(Claim("It was likely needed because of load.", (FIRST, SECOND)),),
    )
    assert found.usable


@pytest.mark.parametrize(
    "bad",
    [
        said("It was added."),
        said("It was added.", "C3"),
        said("It was added.", "C1", "C3"),
        said("It was added.", "C1.9"),
        said("It was added.", FIRST),
        said("It was added.", ""),
        said(" \n ", "C1"),
        said("...", "C1"),
    ],
)
def test_a_claim_with_missing_or_invented_labels_is_dropped(bad: dict[str, Any]) -> None:
    good = said("It was changed.", "C2")
    found = checked(facts=[bad, good], inferences=[bad])
    assert (found.facts, found.inferences) == ((Claim("It was changed.", (SECOND,)),), ())
    assert found.removed == 2


@pytest.mark.parametrize("words", CAUSE_WORDS)
def test_a_cause_is_dropped_from_facts_only(words: str) -> None:
    text = f"It was added {words.upper()} something."
    found = checked(facts=[said(text, "C1")], inferences=[said(text, "C1")])
    assert (found.facts, len(found.inferences), found.removed) == ((), 1, 1)


def test_plain_facts_are_not_read_as_causes() -> None:
    texts = ("It was moved to a new folder.", "The because_of option was added in 2020.")
    found = checked(facts=[said(text, "C1") for text in texts])
    assert tuple(claim.text for claim in found.facts) == texts


def test_only_shown_sentences_can_be_quoted() -> None:
    found = checked(reasons=["C1.2", "C1.3", "C1", "C3.1", "because of load", " C1.2 "])
    assert [quote.text for quote in found.reasons] == [RAW]
    assert (found.removed, found.descriptive) == (4, 0)


def test_repeats_are_merged_and_not_counted() -> None:
    fact = said("It was added.", "C1", "C1", "C1.1")
    found = checked(facts=[fact, fact], reasons=["C1.2", "C1.2"])
    assert (len(found.facts), len(found.reasons), found.removed) == (1, 1, 0)
    assert found.facts[0].commits == (FIRST,)


def test_claim_text_is_kept_on_one_safe_line() -> None:
    found = checked(facts=[said("It was\n\nadded.\u202e\x1b[31m", "C1")])
    assert found.facts[0].text == "It was added. [31m"


def test_no_reason_found_gives_way_to_a_quoted_reason() -> None:
    assert checked(no_reason_found=True).no_reason_found
    assert not checked(no_reason_found=True, reasons=["C1.2"]).no_reason_found
    assert checked(no_reason_found=True, reasons=["C9.1"]).no_reason_found


def test_a_descriptive_sentence_is_not_kept_as_a_reason() -> None:
    found = checked(reasons=["C1.1", "C1.2", "C2.1"])
    assert [quote.text for quote in found.reasons] == [RAW]
    assert (found.removed, found.descriptive, found.no_reason_found) == (2, 2, False)


def test_only_descriptive_sentences_mean_no_reason_was_found() -> None:
    found = checked(reasons=["C1.1", "C2.1"])
    assert found == Checked(no_reason_found=True, removed=2, descriptive=2)
    assert found.usable
    assert not checked(reasons=["C1.1", "C9.1"]).usable


def test_what_is_usable() -> None:
    assert not checked().usable
    assert checked(no_reason_found=True).usable
    assert not checked(no_reason_found=True, facts=[said("It was added.", "C9")]).usable


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"facts": []},
        reply(facts="It was added."),
        reply(facts=["It was added."]),
        reply(facts=[{"text": 1, "commits": ["C1"]}]),
        reply(facts=[{"text": "It was added.", "commits": "C1"}]),
        reply(reasons=[1.2]),
        reply(no_reason_found="false"),
        reply(notes="more"),
    ],
)
def test_a_reply_in_another_form_is_invalid(data: dict[str, Any]) -> None:
    assert check_reply(data, SELECTION) is None
