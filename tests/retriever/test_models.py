from __future__ import annotations

import dataclasses
import inspect
from typing import Any, cast

import pytest

from git_repository_historian.retriever import models
from git_repository_historian.retriever.models import (
    EvidenceItem,
    Intent,
    KeptPatch,
    Move,
    NotFound,
    Outcome,
    QuestionPlan,
    Retrieval,
    StopReason,
    Target,
    TargetKind,
    Verification,
)
from git_repository_historian.store.models import IndexState, PathKey, Stamp, StoredCommit
from tests.retriever.evaluation.question import Asked

PATCH = KeptPatch((), 0)


def item(**values: Any) -> EvidenceItem:
    given: dict[str, Any] = {"required": False, **values}
    return EvidenceItem(cast(StoredCommit, object()), (), {}, 0.0, **given)


def retrieval(outcome: Outcome, **values: Any) -> Retrieval:
    plan = QuestionPlan((Intent.WHY_EXISTS,))
    return Retrieval(
        "why is SECRET here",
        outcome,
        plan,
        cast(IndexState, None),
        Stamp("d", 1),
        "0" * 32,
        "local-1",
        **values,
    )


def test_every_result_is_frozen_and_slotted() -> None:
    found = [
        value
        for _, value in inspect.getmembers(models, inspect.isclass)
        if value.__module__ == models.__name__ and dataclasses.is_dataclass(value)
    ]
    assert Retrieval in found
    for value in found:
        assert value.__dataclass_params__.frozen, value
        assert "__slots__" in vars(value), value


def test_labelled_intents_match_the_plan_intents() -> None:
    assert {asked.value for asked in Asked} == {intent.value for intent in Intent}


def test_file_targets_hold_a_path_and_others_a_text() -> None:
    path = PathKey(None, "abc")
    assert Target(TargetKind.FILE, path=path).path == path
    assert Target(TargetKind.TOPIC, "retry").text == "retry"
    for kind in TargetKind:
        with pytest.raises(ValueError, match="target"):
            Target(kind)
        with pytest.raises(ValueError, match="target"):
            Target(kind, "text", path)
    with pytest.raises(ValueError, match="target"):
        Target(TargetKind.FILE, "a.py")
    with pytest.raises(ValueError, match="target"):
        Target(TargetKind.FOLDER, path=path)


def test_consistent_items_accepted() -> None:
    assert item().verification is Verification.NOT_READ
    item(verification=Verification.VERIFIED, patch=PATCH, move=Move.DOWN)
    item(verification=Verification.VERIFIED, patch=PATCH, move=Move.UP, required=True)
    item(verification=Verification.UNREADABLE, unreadable="damaged", move=Move.SAME)


@pytest.mark.parametrize(
    "values",
    [
        {"patch": PATCH},
        {"verification": Verification.VERIFIED},
        {"verification": Verification.UNREADABLE},
        {"unreadable": "damaged"},
        {"move": Move.SAME},
        {
            "verification": Verification.VERIFIED,
            "patch": PATCH,
            "move": Move.DOWN,
            "required": True,
        },
    ],
)
def test_contradicting_items_refused(values: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="commit"):
        item(**values)


def test_outcome_decides_what_a_retrieval_holds() -> None:
    missing = NotFound(("adaptors.py",), (PathKey("adapters.py"),), 10)
    found = retrieval(Outcome.RETRIEVED, stop=StopReason.REQUIREMENTS_MET)
    assert found.question == "why is SECRET here"
    assert "SECRET" not in repr(found)
    retrieval(Outcome.NOT_FOUND, not_found=missing)
    retrieval(Outcome.TARGET_NEEDED)
    with pytest.raises(ValueError, match="stop reason"):
        retrieval(Outcome.RETRIEVED)
    with pytest.raises(ValueError, match="stop reason"):
        retrieval(Outcome.TARGET_NEEDED, stop=StopReason.TIME_LIMIT)
    with pytest.raises(ValueError, match="not found"):
        retrieval(Outcome.NOT_FOUND)
    with pytest.raises(ValueError, match="not found"):
        retrieval(Outcome.TARGET_NEEDED, not_found=missing)
