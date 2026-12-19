from __future__ import annotations

from enum import StrEnum
from typing import ClassVar

from git_repository_historian.models import LimitKind, LimitRecord, RefusedReference


class FailureClass(StrEnum):
    REPOSITORY = "repository"
    REQUEST = "request"
    MISSING_OBJECT = "missing_object"
    DAMAGED_OBJECT = "damaged_object"
    LIMIT = "limit"
    CANCELLED = "cancelled"
    PARSING = "parsing"
    REPOSITORY_CHANGED = "repository_changed"
    GIT_FAILURE = "git_failure"


class ReaderError(Exception):
    failure_class: ClassVar[FailureClass] = FailureClass.GIT_FAILURE

    def __init__(
        self,
        message: str,
        *,
        operation: str | None = None,
        object_id: str | None = None,
        limit: LimitRecord | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.operation = operation
        self.object_id = object_id
        self.limit = limit

    def __str__(self) -> str:
        parts = [self.message]
        if self.operation:
            parts.append(f"operation={self.operation}")
        if self.object_id:
            parts.append(f"object={self.object_id}")
        return " ".join(parts)


class RepositoryError(ReaderError):
    failure_class = FailureClass.REPOSITORY


class NotARepositoryError(RepositoryError):
    pass


class UntrustedRepositoryError(RepositoryError):
    pass


class UnsupportedGitError(RepositoryError):
    pass


class AccessRefusedError(RepositoryError):
    def __init__(
        self,
        message: str,
        references: tuple[RefusedReference, ...],
        *,
        operation: str | None = None,
    ) -> None:
        super().__init__(message, operation=operation)
        self.references = references


class RequestError(ReaderError):
    failure_class = FailureClass.REQUEST


class AmbiguousRevisionError(RequestError):
    pass


class MissingObjectError(ReaderError):
    failure_class = FailureClass.MISSING_OBJECT


class DamagedObjectError(ReaderError):
    failure_class = FailureClass.DAMAGED_OBJECT


class LimitReachedError(ReaderError):
    failure_class = FailureClass.LIMIT

    def __init__(
        self,
        message: str,
        limit: LimitRecord,
        *,
        operation: str | None = None,
        object_id: str | None = None,
        last_delivered: str | None = None,
    ) -> None:
        super().__init__(message, operation=operation, object_id=object_id, limit=limit)
        self.last_delivered = last_delivered

    @property
    def kind(self) -> LimitKind:
        assert self.limit is not None
        return self.limit.kind


class BusyError(LimitReachedError):
    pass


class OperationCancelledError(ReaderError):
    failure_class = FailureClass.CANCELLED


class ParseError(ReaderError):
    failure_class = FailureClass.PARSING


class RepositoryChangedError(ReaderError):
    failure_class = FailureClass.REPOSITORY_CHANGED


class GitFailureError(ReaderError):
    failure_class = FailureClass.GIT_FAILURE
