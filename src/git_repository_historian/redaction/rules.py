from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final

from git_repository_historian.redaction.detectors import Span
from git_repository_historian.redaction.models import MARKER, Category

_KEY_LABEL: Final = r"(?:[A-Z0-9]{1,20} ){0,4}PRIVATE KEY(?: BLOCK)?"
_KEY_BEGIN: Final = re.compile(
    rf"-{{4,5}} ?BEGIN {_KEY_LABEL} ?-{{4,5}}|PuTTY-User-Key-File-[0-9]+:"
)
_KEY_END: Final = re.compile(
    rf"-{{4,5}} ?END {_KEY_LABEL} ?-{{4,5}}|Private-MAC:[ \t]*[0-9A-Fa-f]*"
)
_KEY_LINE: Final = re.compile(r"[ \t\"'+]{0,40}[A-Za-z0-9+/=]{40,}(?:\\[nr]|[\"',;+ \t\r\\]){0,40}")
_SHORT_KEY_LINE: Final = re.compile(r"[ \t\"'+]{0,40}[A-Za-z0-9+/=]{1,}[\"',;+ \t\r\\]{0,40}")
_KEY_DETAIL: Final = re.compile(
    r"(?:Proc-Type|DEK-Info|Comment|Encryption|Public-Lines|Private-Lines|Version):.*"
)
_PUBLIC_BLOCK: Final = re.compile(
    r"-----BEGIN (?P<label>[A-Z0-9 ]{0,40}(?:CERTIFICATE|PUBLIC KEY|REQUEST|PARAMETERS|CRL))-----"
)
_HEX_KEY: Final = re.compile(r"\s*[0-9A-Fa-f]{32,}\s*")
_REACH_AFTER_BEGIN: Final = 2048


def has_private_key_marker(text: str) -> bool:
    return _KEY_BEGIN.search(text) is not None or _KEY_END.search(text) is not None


def _lines(text: str, start: int, end: int) -> Iterator[tuple[int, int]]:
    while start < end:
        newline = text.find("\n", start, end)
        stop = end if newline < 0 else newline
        yield start, stop
        start = stop + 1


def _key_follows(key_lines: list[int], start: int) -> bool:
    index = bisect_left(key_lines, start)
    return index < len(key_lines) and key_lines[index] - start <= _REACH_AFTER_BEGIN


def _key_lines_before(text: str, end: int) -> int | None:
    found: int | None = None
    stop = text.rfind("\n", 0, end)
    while stop >= 0:
        start = text.rfind("\n", 0, stop) + 1
        line = text[start:stop]
        pattern = _SHORT_KEY_LINE if found is None else _KEY_LINE
        if pattern.fullmatch(line) is None:
            break
        found = start
        stop = start - 1
    return found


@dataclass(frozen=True, slots=True)
class PrivateKeyRule:
    name: str = "private_key"
    category: Category = Category.PRIVATE_KEY

    def find(self, text: str) -> Iterator[Span]:
        if not has_private_key_marker(text):
            return
        ends = [match.span() for match in _KEY_END.finditer(text)]
        starts = [start for start, _ in ends]
        key_lines = [match.start() for match in _KEY_LINE.finditer(text)]
        position = 0
        used = 0
        while (begin := _KEY_BEGIN.search(text, position)) is not None:
            yield from self._unopened(text, ends[used : bisect_left(starts, begin.start())])
            used = bisect_left(starts, begin.end())
            if used < len(ends):
                position = ends[used][1]
                used += 1
                yield self._span(begin.start(), position)
            elif _key_follows(key_lines, begin.end()):
                yield self._span(begin.start(), len(text))
                return
            else:
                position = begin.end()
        yield from self._unopened(text, ends[used:])

    def _unopened(self, text: str, ends: list[tuple[int, int]]) -> Iterator[Span]:
        for start, end in ends:
            first = _key_lines_before(text, start)
            if first is not None:
                yield self._span(first, end)

    def _span(self, start: int, end: int) -> Span:
        return Span(start, end, self.category, self.name)


def find_key_lines(text: str) -> Iterator[Span]:
    after_key_line = False
    for start, end in _lines(text, 0, len(text)):
        line = text[start:end]
        if _KEY_LINE.fullmatch(line) is not None:
            after_key_line = True
            yield Span(start, end, Category.PRIVATE_KEY, "private_key")
            continue
        if after_key_line and _SHORT_KEY_LINE.fullmatch(line) is not None:
            yield Span(start, end, Category.PRIVATE_KEY, "private_key")
        after_key_line = False


def looks_like_key_material(text: str) -> bool:
    if has_private_key_marker(text):
        return True
    kept: list[str] = []
    position = 0
    while (block := _PUBLIC_BLOCK.search(text, position)) is not None:
        kept.append(text[position : block.start()])
        closing = f"-----END {block['label']}-----"
        end = text.find(closing, block.end())
        if end < 0:
            position = len(text)
            break
        position = end + len(closing)
    kept.append(text[position:])
    rest = "".join(kept)
    return _HEX_KEY.fullmatch(rest) is not None or any(
        _KEY_LINE.fullmatch(line) is not None for line in rest.split("\n")
    )


_ASSIGNMENT: Final = re.compile(
    r"(?:passwords?|passwd|passphrase|pwd|secret(?:[_-]?(?:access[_-]?)?key)?|token"
    r"|(?:api|access|private|auth|encryption)[_-]?key)"
    r"(?:[_-]?[0-9]{1,4}|[_-](?:prod|production|dev|development|test|staging|live|value|root"
    r"|admin|user|default))?"
    r"[\"'\]]{0,2}[ \t]{0,20}(?::=|[=:])(?![=>:])[ \t]{0,20}(?P<value>[^\s\"'`]+)",
    re.IGNORECASE,
)
_OPEN_QUOTE: Final = re.compile(
    r"(?:password|passwd|passphrase|pwd|secret|token|key)[\w\-]{0,40}"
    r"[\"'\]]{0,2}[ \t]{0,20}(?::=|=>|[=:])[ \t]{0,20}(?P<quote>[\"'`])(?P<value>[^\r\n]+)",
    re.IGNORECASE,
)
_ENVIRONMENT_FORM: Final = re.compile(r"\s*(?:export\s+)?[\w.\-]+=\S+\s*")
_CLOSING: Final = "),;]}:"
_CALL_OR_INDEX: Final = re.compile(r"[A-Za-z_][\w.:]*[(\[<]")
_DOTTED_NAME: Final = re.compile(r"[A-Za-z_]\w*(?:(?:\.|->|::)[A-Za-z_]\w*)+")
_WORDS: Final = re.compile(r"[A-Za-z_\-]+")
_REFERENCE: Final = re.compile(r"[$%<({*&\[|>!].*|@\w+$")
_LOCATION: Final = re.compile(
    r"[A-Za-z][A-Za-z0-9+.\-]*://.*|(?:~|\.{1,2})?/(?:[\w.\-]+/)+[\w.\-]*"
)
_VERSION: Final = re.compile(r"v?[0-9]+(?:\.[0-9]+)+")
_PLACEHOLDER: Final = re.compile(
    r"(.)\1*|.*(?:example|change[_\-]?me|placeholder|your[_\-]|dummy|redacted|x{4}|\.{3}|\*{3}).*"
    r"|none|null|nil|true|false|undefined|empty|todo|tbd|required|optional"
    r"|str(?:ing)?|bytes|bool(?:ean)?|any|object|number|int(?:eger|8|16|32|64)?|text|varchar"
    r"|pass(?:word|wd)|pwd|secret|token",
    re.IGNORECASE,
)
_MINIMUM: Final = 6
_ENVIRONMENT_MINIMUM: Final = 4


def _is_secret_value(value: str, *, environment: bool) -> bool:
    visible = value.replace(MARKER, "")
    if len(visible) < (_ENVIRONMENT_MINIMUM if environment else _MINIMUM):
        return False
    if any(
        pattern.fullmatch(visible) is not None
        for pattern in (_PLACEHOLDER, _REFERENCE, _LOCATION, _VERSION)
    ):
        return False
    if _CALL_OR_INDEX.match(visible) is not None:
        return False
    return environment or (
        _WORDS.fullmatch(visible) is None and _DOTTED_NAME.fullmatch(visible) is None
    )


@dataclass(frozen=True, slots=True)
class UnquotedPasswordRule:
    name: str = "unquoted_password"
    category: Category = Category.PASSWORD

    def find(self, text: str) -> Iterator[Span]:
        for match in _ASSIGNMENT.finditer(text):
            start, stop = match.span("value")
            end = start + len(match["value"].rstrip(_CLOSING))
            line_start = text.rfind("\n", 0, match.start()) + 1
            line_end = text.find("\n", stop)
            environment = end == stop and (
                _ENVIRONMENT_FORM.fullmatch(
                    text, line_start, len(text) if line_end < 0 else line_end
                )
                is not None
            )
            if _is_secret_value(text[start:end], environment=environment):
                yield Span(start, end, self.category, self.name)


_UNFINISHED_WORD: Final = re.compile(r"[A-Za-z0-9_\-.+/=:@]{1,}\Z")


def find_unfinished(text: str) -> Iterator[Span]:
    last_line = max(text.rfind("\n"), text.rfind("\r")) + 1
    for match in _OPEN_QUOTE.finditer(text, last_line):
        if match["quote"] not in match["value"]:
            yield Span(match.start("value"), len(text), Category.UNFINISHED_TEXT, "reader_cut")
    start = len(text)
    while start > last_line and _UNFINISHED_WORD.match(text[start - 1]) is not None:
        start -= 1
    if start < len(text):
        yield Span(start, len(text), Category.UNFINISHED_TEXT, "reader_cut")
