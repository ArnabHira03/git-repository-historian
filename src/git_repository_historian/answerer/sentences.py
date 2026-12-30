from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Final

_LINE: Final = re.compile(r"[^\n]*(?:\n|\Z)")
_OPENS_ITEM: Final = re.compile(r"\s*(?:[-*+•#]+\s|\d+[.)]\s)")
_TRAILER: Final = re.compile(
    r"\s*(?:signed-off-by|co-authored-by|reviewed-by|acked-by|tested-by|reported-by|"
    r"change-id|git-svn-id|cc|reviewed-on|piperorigin-revid)\s*:",
    re.IGNORECASE,
)
_END: Final = re.compile(r"[.!?]+[\"')\]]*\s+(?=\S)|[\u3002\uff01\uff1f]+\s*(?=\S)")
_SHORTENED: Final = re.compile(
    r"(?:^|[\s(\[])(?:e\.g|i\.e|etc|vs|cf|al|approx|incl|mr|mrs|dr|[a-z])$", re.IGNORECASE
)
_MERGE: Final = re.compile(
    r"merged? (?:remote[- ]tracking )?(?:branch|pull request|pr|tag|commit|remote)\b", re.IGNORECASE
)
_WORD: Final = re.compile(r"[^\W\d_]+")
_GENERIC: Final = frozenset(
    re.findall(
        r"\w+",
        "a an and again bug bugs bugfix bugfixes change changed changes cleanup clean code commit "
        "fix fixed fixes for in it issue issues merge minor misc more of on oops small some stuff "
        "the things this to tweak tweaks up update updated updates various wip work",
    )
)


def sentences_in(message: str) -> tuple[str, ...]:
    found = (
        message[begin:stop].strip()
        for start, end in _blocks(message)
        for begin, stop in _split(message, start, end)
    )
    return tuple(text for text in found if any(map(str.isalnum, text)))


def complete_sentences(texts: tuple[str, ...], *, cut: bool) -> tuple[str, ...]:
    return texts[:-1] if cut else texts


def is_merge(text: str) -> bool:
    return _MERGE.match(text) is not None


def says_something(message: str) -> bool:
    return any(
        word.lower() not in _GENERIC
        for text in sentences_in(message)
        if not is_merge(text)
        for word in _WORD.findall(text)
    )


def _blocks(message: str) -> Iterator[tuple[int, int]]:
    start: int | None = None
    subject = True
    for match in _LINE.finditer(message):
        line = match.group()
        ends = not line.strip() or _TRAILER.match(line) is not None
        opens = _OPENS_ITEM.match(line) is not None or (subject and not line.lstrip()[:1].islower())
        if start is not None:
            if ends or opens:
                yield start, match.start()
                start = None
            subject = False
        if start is None and not ends:
            start = match.start()
    if start is not None:
        yield start, len(message)


def _split(message: str, start: int, end: int) -> Iterator[tuple[int, int]]:
    begin = start
    for match in _END.finditer(message, start, end):
        following = next((char for char in message[match.end() : end] if char.isalnum()), "")
        if following.islower() and match.group()[0] in ".!?":
            continue
        if match.group()[0] == "." and _SHORTENED.search(message[begin : match.start()]):
            continue
        yield begin, match.end()
        begin = match.end()
    yield begin, end
