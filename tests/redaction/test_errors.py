from __future__ import annotations

import pytest

from git_repository_historian.models import LimitKind, LimitRecord, RefusedReference
from git_repository_historian.reader.errors import (
    AccessRefusedError,
    FailureClass,
    LimitReachedError,
    ReaderError,
    RequestError,
)
from git_repository_historian.redaction.errors import RedactedReadError

SECRET = "feature/hidden-name"
SHA = "a" * 40


@pytest.mark.parametrize(
    "error",
    [
        RequestError(f"name '{SECRET}' is not in the snapshot", operation="baseline"),
        AccessRefusedError(SECRET, (RefusedReference("config", SECRET, SECRET),)),
        LimitReachedError(SECRET, LimitRecord(LimitKind.MESSAGE_SIZE, 1, SECRET)),
        ReaderError("failed", object_id=SECRET),
    ],
)
def test_raw_details_are_not_carried_over(error: ReaderError) -> None:
    converted = RedactedReadError.from_reader(error)
    assert SECRET not in f"{converted} {converted!r} {converted.args} {vars(converted)}"
    assert converted.failure_class is error.failure_class
    assert converted.operation == error.operation
    assert converted.__cause__ is None
    assert converted.__context__ is None


@pytest.mark.parametrize("object_id", [SHA, "b" * 64])
def test_object_ids_are_kept(object_id: str) -> None:
    error = ReaderError("failed", operation="commits", object_id=object_id)
    converted = RedactedReadError.from_reader(error)
    assert converted.object_id == object_id
    assert str(converted) == f"Git failed operation=commits object={object_id}"


@pytest.mark.parametrize("failure_class", list(FailureClass))
def test_every_failure_class_has_a_message(failure_class: FailureClass) -> None:
    assert str(RedactedReadError(failure_class))
