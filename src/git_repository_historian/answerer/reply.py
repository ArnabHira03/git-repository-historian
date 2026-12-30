from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import ValidationError

from git_repository_historian.answerer.models import Checked, Claim, Quote, Selection
from git_repository_historian.answerer.prompt import ReplyForm, Statement, one_line
from git_repository_historian.answerer.reasons import CAUSE_WORDS, states_reason
from git_repository_historian.retriever.requirements import reasons_in


def check_reply(data: Mapping[str, Any], selection: Selection) -> Checked | None:
    try:
        reply = ReplyForm.model_validate(data)
    except ValidationError:
        return None
    labels = {commit.label: commit.sha for commit in selection.commits}
    quotes = {
        f"{commit.label}.{sentence.number}": Quote(sentence.text, commit.sha, sentence.number)
        for commit in selection.commits
        for sentence in commit.sentences
    }
    cited = labels | {number: quote.commit for number, quote in quotes.items()}
    facts = [
        None if reasons_in(item.text, CAUSE_WORDS) else _claim(item, cited) for item in reply.facts
    ]
    picked = [quotes.get(number.strip()) for number in reply.reasons]
    known = [quote for quote in picked if quote is not None]
    reasons = [quote for quote in known if states_reason(quote.text)]
    inferences = [_claim(item, cited) for item in reply.inferences]
    kept = tuple(dict.fromkeys(reasons))
    descriptive = len(known) - len(reasons)
    return Checked(
        facts=_distinct(facts),
        reasons=kept,
        inferences=_distinct(inferences),
        no_reason_found=(reply.no_reason_found or bool(picked)) and not kept,
        removed=sum(item is None for item in (*facts, *picked, *inferences)) + descriptive,
        descriptive=descriptive,
    )


def _claim(item: Statement, cited: Mapping[str, str]) -> Claim | None:
    text = one_line(item.text)
    commits = [cited.get(label.strip()) for label in item.commits]
    known = tuple(dict.fromkeys(commit for commit in commits if commit is not None))
    if not known or None in commits or not any(map(str.isalnum, text)):
        return None
    return Claim(text, known)


def _distinct(claims: Iterable[Claim | None]) -> tuple[Claim, ...]:
    return tuple(dict.fromkeys(claim for claim in claims if claim is not None))
