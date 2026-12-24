from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Protocol

DEFAULT_MODEL: Final = "qwen3.5:4b"


@dataclass(frozen=True, slots=True)
class Reply:
    data: Mapping[str, Any]
    model: str
    input_tokens: int
    output_tokens: int
    seconds: float


class ChatModel(Protocol):
    def context(self) -> int: ...

    def ask(self, instruction: str, text: str, schema: Mapping[str, Any]) -> Reply: ...
