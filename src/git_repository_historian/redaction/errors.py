from __future__ import annotations

import re
from typing import Final

from git_repository_historian.reader.errors import FailureClass, ReaderError

_OBJECT_ID: Final = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

_MESSAGES: Final[dict[FailureClass, str]] = {
    FailureClass.REPOSITORY: "the repository could not be used",
    FailureClass.REQUEST: "the request was refused",
    FailureClass.MISSING_OBJECT: "a needed Git object is missing",
    FailureClass.DAMAGED_OBJECT: "a needed Git object is damaged",
    FailureClass.LIMIT: "a reading limit was reached",
    FailureClass.CANCELLED: "the operation was cancelled",
    FailureClass.PARSING: "Git returned output that could not be read",
    FailureClass.REPOSITORY_CHANGED: "the repository changed during the operation",
    FailureClass.GIT_FAILURE: "Git failed",
}


class RedactionError(Exception):
    pass


class DirectConstructionError(RedactionError):
    def __init__(self) -> None:
        super().__init__("redacted values can only be created by the redaction layer")


class ExternalLevelUnavailableError(RedactionError):
    def __init__(self) -> None:
        super().__init__("the external redaction level is not available yet")


class KeyStoreError(RedactionError):
    pass


class KeyMissingError(KeyStoreError):
    def __init__(self) -> None:
        super().__init__("the fingerprint key for this repository is missing")


class KeyRefusedError(KeyStoreError):
    pass


class RedactedReadError(RedactionError):
    def __init__(
        self,
        failure_class: FailureClass,
        *,
        operation: str | None = None,
        object_id: str | None = None,
    ) -> None:
        super().__init__(_MESSAGES[failure_class])
        self.failure_class = failure_class
        self.operation = operation
        self.object_id = object_id

    @classmethod
    def from_reader(cls, error: ReaderError) -> RedactedReadError:
        object_id = error.object_id
        if object_id is not None and _OBJECT_ID.fullmatch(object_id) is None:
            object_id = None
        return cls(error.failure_class, operation=error.operation, object_id=object_id)

    def __str__(self) -> str:
        parts = [_MESSAGES[self.failure_class]]
        if self.operation:
            parts.append(f"operation={self.operation}")
        if self.object_id:
            parts.append(f"object={self.object_id}")
        return " ".join(parts)
