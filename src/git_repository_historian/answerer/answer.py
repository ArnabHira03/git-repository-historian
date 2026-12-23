from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Final

from git_repository_historian.answerer.computed import counted, sections
from git_repository_historian.answerer.missing import (
    missing_information,
    not_found_text,
    reading_notes,
)
from git_repository_historian.answerer.models import (
    Answer,
    AnswerCommit,
    Checked,
    Explanation,
    ModelProblem,
    ModelUse,
    Selection,
    Writing,
)
from git_repository_historian.answerer.prompt import build, model_intents, one_line, room
from git_repository_historian.answerer.reply import check_reply
from git_repository_historian.answerer.selection import select
from git_repository_historian.answerer.settings import AnswererSettings
from git_repository_historian.llm.errors import Failure, ModelError
from git_repository_historian.llm.models import ChatModel, Reply
from git_repository_historian.retriever.models import Outcome, Retrieval
from git_repository_historian.store.models import StoredCommit
from git_repository_historian.wording import target_text

ATTEMPTS: Final = 2
KEY_COMMITS: Final = 10
NAME_A_TARGET: Final = "Name a file, folder or topic to answer this."

_WRITING_TEXTS: Final[Mapping[Writing, str]] = {
    Writing.NO_MODEL: "No model was used, so there is no explanation, only the key commits.",
    Writing.NO_ROOM: "There was too little room for the evidence, so no explanation was written.",
    Writing.UNUSABLE: "The model gave no usable reply, so only the key commits are shown.",
}


def answer(
    retrieval: Retrieval,
    model: ChatModel | None,
    settings: AnswererSettings,
    *,
    clock: Callable[[], float] = time.perf_counter,
) -> Answer:
    plan = retrieval.plan
    found = retrieval.not_found
    written = None
    message = None
    if retrieval.outcome is Outcome.TARGET_NEEDED:
        message = NAME_A_TARGET
    elif found is not None:
        message = not_found_text(found)
    elif model_intents(retrieval):
        written = explain(retrieval, model, settings, clock=clock)
    content = Checked() if written is None else written.content
    computed = sections(retrieval) if message is None else ()
    claims = (*content.facts, *content.inferences, *(s for x in computed for s in x.statements))
    cited = {quote.commit for quote in content.reasons}
    cited.update(commit for claim in claims for commit in claim.commits)
    selection = None if written is None else written.selection
    writing = None if written is None else written.writing
    return Answer(
        question=retrieval.question,
        outcome=retrieval.outcome,
        intents=plan.intents,
        assumed=plan.assumed,
        since=plan.since,
        until=plan.until,
        searched=tuple(item.target for item in retrieval.searched),
        commits_searched=retrieval.state.coverage.commits,
        message=message,
        similar=() if found is None else found.similar,
        writing=writing,
        facts=content.facts,
        reasons=content.reasons,
        inferences=content.inferences,
        no_reason_found=content.no_reason_found,
        sections=computed,
        missing=missing_information(retrieval, selection, writing),
        notes=(*reading_notes(retrieval), *_writing_notes(retrieval, written)),
        commits=_commits(retrieval, written, cited),
        use=None if written is None else written.use,
        problem=None if written is None else written.problem,
        removed=0 if written is None else written.removed,
        retried=written is not None and written.retried,
    )


def _writing_notes(retrieval: Retrieval, written: Explanation | None) -> tuple[str, ...]:
    if written is None:
        return ()
    notes: list[str] = []
    if written.problem is not None:
        notes.append(f"{written.problem.message}, so only the key commits are shown.")
    elif written.writing is Writing.NO_EVIDENCE:
        targets = ", ".join(target_text(item.target) for item in retrieval.searched)
        commits = counted(retrieval.state.coverage.commits, "commit")
        about = f" for {targets}" if targets else ""
        notes.append(f"No commit was confirmed as evidence{about}. {commits} searched.")
    elif written.writing in _WRITING_TEXTS:
        notes.append(_WRITING_TEXTS[written.writing])
    if written.removed:
        notes.append(f"Claims by the model that did not pass the checks: {written.removed}.")
    return tuple(map(one_line, notes))


def _commits(
    retrieval: Retrieval, written: Explanation | None, cited: set[str]
) -> tuple[AnswerCommit, ...]:
    selected = () if written is None else written.selection.commits
    labels = {commit.sha: commit.label for commit in selected}
    stored = {item.stored.commit.sha: item.stored for item in retrieval.items}
    shown = set(cited)
    if written is not None and not _explained(written):
        keys = set(written.selection.ranked[:KEY_COMMITS])
        shown.update(sha for sha, label in labels.items() if label in keys)
    others = sorted(shown - set(labels), key=lambda sha: (stored[sha].commit.author.when, sha))
    labels.update((sha, f"C{number}") for number, sha in enumerate(others, len(labels) + 1))
    return tuple(
        _listed(label, stored[sha], sha in cited) for sha, label in labels.items() if sha in shown
    )


def _explained(written: Explanation) -> set[str]:
    content = written.content
    claimed = {sha for claim in (*content.facts, *content.inferences) for sha in claim.commits}
    return claimed | {quote.commit for quote in content.reasons}


def _listed(label: str, stored: StoredCommit, cited: bool) -> AnswerCommit:
    commit = stored.commit
    lines = commit.message.text.strip().splitlines()
    subject = one_line(lines[0]) if lines else ""
    return AnswerCommit(label, commit.sha, commit.author.when.date(), subject, cited)


def explain(
    retrieval: Retrieval,
    model: ChatModel | None,
    settings: AnswererSettings,
    *,
    clock: Callable[[], float] = time.perf_counter,
) -> Explanation:
    preferred = select(retrieval, settings, settings.evidence_tokens)
    if not preferred.commits:
        nothing = not preferred.commits_left_out
        return Explanation(Writing.NO_EVIDENCE if nothing else Writing.NO_ROOM, preferred)
    if model is None:
        return Explanation(Writing.NO_MODEL, preferred)
    try:
        size = room(retrieval, settings, model.context())
    except ModelError as error:
        return Explanation(Writing.MODEL_FAILED, preferred, problem=_problem(error))
    fits = size == settings.evidence_tokens
    selection = preferred if fits else select(retrieval, settings, size)
    if not selection.commits:
        return Explanation(Writing.NO_ROOM, preferred)
    return _written(retrieval, model, selection, clock)


def _written(
    retrieval: Retrieval, model: ChatModel, selection: Selection, clock: Callable[[], float]
) -> Explanation:
    replies: list[Reply] = []
    estimated = removed = 0
    seconds = 0.0
    writing, content = Writing.UNUSABLE, Checked()
    problem: ModelProblem | None = None
    retried = False
    for attempt in range(ATTEMPTS):
        retried = attempt > 0
        prompt = build(retrieval, selection, retry=retried)
        started = clock()
        try:
            reply = model.ask(prompt.instruction, prompt.text, prompt.schema)
        except ModelError as error:
            if error.failure is Failure.INVALID_REPLY:
                continue
            writing, problem = Writing.MODEL_FAILED, _problem(error)
            break
        finally:
            seconds += clock() - started
        replies.append(reply)
        estimated += prompt.tokens
        checked = check_reply(reply.data, selection)
        if checked is not None:
            removed += checked.removed
            if checked.usable:
                writing, content = Writing.WRITTEN, checked
                break
    use = (
        ModelUse(
            model=replies[-1].model,
            input_tokens=sum(reply.input_tokens for reply in replies),
            output_tokens=sum(reply.output_tokens for reply in replies),
            estimated_tokens=estimated,
            seconds=seconds,
        )
        if replies
        else None
    )
    return Explanation(writing, selection, content, removed, retried, use, problem)


def _problem(error: ModelError) -> ModelProblem:
    return ModelProblem(error.failure, str(error), error.command)
