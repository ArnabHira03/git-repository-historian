from __future__ import annotations

import re
from typing import Final

from git_repository_historian.reader.errors import FailureClass, LimitReachedError, ReaderError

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


def _checked_id(value: str | None) -> str | None:
    return value if value is not None and _OBJECT_ID.fullmatch(value) else None


class RedactionError(Exception):
    pass


class DirectConstructionError(RedactionError):
    def __init__(self) -> None:
        super().__init__("redacted values can only be created by the redaction layer")


class ExternalLevelUnavailableError(RedactionError):
    def __init__(self) -> None:
        super().__init__("the external redaction level is not available yet")


class UnexpectedFailureError(RedactionError):
    def __init__(self, kind: str) -> None:
        super().__init__(f"reading or redacting failed unexpectedly: {kind}")
        self.kind = kind


class RestoreError(RedactionError):
    def __init__(self) -> None:
        super().__init__("a saved value is damaged")


class KeyStoreError(RedactionError):
    pass


class KeyMissingError(KeyStoreError):
    def __init__(self) -> None:
        super().__init__("the fingerprint key for this repository is missing")


class UserKeyMissingError(KeyStoreError):
    def __init__(self) -> None:
        super().__init__(
            "the key for allowed values is missing; "
            "delete the allowed-values file and add them again"
        )


class KeyRefusedError(KeyStoreError):
    pass


class SettingsError(RedactionError):
    pass


class RedactedReadError(RedactionError):
    def __init__(
        self,
        failure_class: FailureClass,
        *,
        operation: str | None = None,
        object_id: str | None = None,
        last_delivered: str | None = None,
    ) -> None:
        super().__init__(_MESSAGES[failure_class])
        self.failure_class = failure_class
        self.operation = operation
        self.object_id = object_id
        self.last_delivered = last_delivered

    @classmethod
    def from_reader(cls, error: ReaderError) -> RedactedReadError:
        last = error.last_delivered if isinstance(error, LimitReachedError) else None
        return cls(
            error.failure_class,
            operation=error.operation,
            object_id=_checked_id(error.object_id),
            last_delivered=_checked_id(last),
        )

    def __str__(self) -> str:
        parts = [_MESSAGES[self.failure_class]]
        if self.operation:
            parts.append(f"operation={self.operation}")
        if self.object_id:
            parts.append(f"object={self.object_id}")
        return " ".join(parts)
