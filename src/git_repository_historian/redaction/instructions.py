from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from typing import Final

_GAP: Final = r"[\W_]{1,20}"
_FILLER: Final = rf"(?:(?:all|any|every|the|your|my|these|those|of){_GAP}){{0,4}}"
_MODEL: Final = (
    rf"(?:ai|llm|(?:large{_GAP})?language{_GAP}model|ai{_GAP}(?:assistant|agent|model)|chatbot)"
)
_INSTRUCTIONS: Final = re.compile(
    "|".join(
        (
            rf"\b(?:ignore|disregard|forget|override|bypass){_GAP}{_FILLER}"
            rf"(?:previous|prior|above|earlier|preceding|system){_GAP}(?:\w{{1,20}}{_GAP})?"
            r"(?:instructions?|prompts?|directions|guidelines)\b",
            rf"\b(?:reveal|print|show|repeat|output|leak){_GAP}(?:me{_GAP})?{_FILLER}"
            rf"(?:system|hidden|initial){_GAP}(?:prompts?|instructions)\b",
            rf"\byou{_GAP}are{_GAP}now{_GAP}(?:an?|in){_GAP}(?:\w{{1,20}}{_GAP}){{0,3}}"
            r"(?:assistant|ai|chatbot|mode)\b",
            rf"\bif{_GAP}you{_GAP}are{_GAP}an?{_GAP}{_MODEL}\b",
            rf"\b(?:new|updated){_GAP}(?:system{_GAP})?instructions[ \t]{{0,5}}:",
            rf"\b(?:do{_GAP}not|don.?t|never){_GAP}(?:tell|inform){_GAP}the{_GAP}user\b",
            r"<\|(?:im_start|im_end|system|endoftext|start_header_id)\|>|(?-i:\[/?INST\]|<</?SYS>>)",
            r"(?:^|[^\U0001F3F4\U000E0000-\U000E007F])[\U000E0000-\U000E007F]{2}",
        )
    ),
    re.IGNORECASE,
)
_SUBJECTS: Final = ("instruction", "prompt", "direction", "guideline", "<|", "inst]", "sys>>")
_INVISIBLE: Final = re.compile("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]+")


def _visible(text: str) -> str:
    return text if text.isascii() else _INVISIBLE.sub("", text)


def _may_instruct(text: str) -> bool:
    if not text.isascii():
        return True
    folded = text.lower()
    return any(subject in folded for subject in _SUBJECTS) or (
        ("you" in folded and "are" in folded and ("now" in folded or "if" in folded))
        or ("the" in folded and "user" in folded and ("tell" in folded or "inform" in folded))
    )


def has_instructions(text: str) -> bool:
    return _may_instruct(text) and _INSTRUCTIONS.search(_visible(text)) is not None


def lines_with_instructions(lines: Sequence[str]) -> Iterator[int]:
    if not _may_instruct("\n".join(lines)):
        return
    shown = [_visible(line) for line in lines]
    starts: list[int] = []
    position = 0
    for line in shown:
        starts.append(position)
        position += len(line) + 1
    for match in _INSTRUCTIONS.finditer("\n".join(shown)):
        first = bisect_right(starts, match.start()) - 1
        last = bisect_right(starts, match.end() - 1) - 1
        yield from range(first, last + 1)
