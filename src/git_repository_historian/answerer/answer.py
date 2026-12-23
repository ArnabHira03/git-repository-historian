from __future__ import annotations

import time
from collections.abc import Callable
from typing import Final

from git_repository_historian.answerer.models import (
    Checked,
    Explanation,
    ModelProblem,
    ModelUse,
    Selection,
    Writing,
)
from git_repository_historian.answerer.prompt import build, room
from git_repository_historian.answerer.reply import check_reply
from git_repository_historian.answerer.selection import select
from git_repository_historian.answerer.settings import AnswererSettings
from git_repository_historian.llm.errors import Failure, ModelError
from git_repository_historian.llm.models import ChatModel, Reply
from git_repository_historian.retriever.models import Retrieval

ATTEMPTS: Final = 2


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
