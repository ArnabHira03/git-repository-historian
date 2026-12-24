from __future__ import annotations

from enum import StrEnum


class Failure(StrEnum):
    ADDRESS_REFUSED = "address_refused"
    UNREACHABLE = "unreachable"
    MODEL_MISSING = "model_missing"
    REMOTE_MODEL = "remote_model"
    TIMED_OUT = "timed_out"
    UNAVAILABLE = "unavailable"
    REQUEST_REFUSED = "request_refused"
    INVALID_REPLY = "invalid_reply"


class ModelError(Exception):
    def __init__(self, failure: Failure, message: str, *, command: str | None = None) -> None:
        super().__init__(message)
        self.failure = failure
        self.command = command
