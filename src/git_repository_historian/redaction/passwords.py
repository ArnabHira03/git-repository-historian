from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Final

from git_repository_historian.redaction.detectors import Detector, Needs, Span
from git_repository_historian.redaction.models import MARKER, Category

_HUMAN_NAMES: Final = r"(?:passwords?|passwd|passphrase|pwd)"
_NAME: Final = (
    rf"(?:(?P<password>{_HUMAN_NAMES})|secret(?:[_-]?(?:access[_-]?)?key)?|token"
    r"|(?:api|access|private|auth|encryption)[_-]?key)"
    r"(?:[_-]?[0-9]{1,4}|[_-](?:prod|production|dev|development|test|staging|live|value|root"
    r"|admin|user|default))?"
)
_NAME_PARTS: Final = ("pass", "pwd", "secret", "token", "key")
_IDENTIFIER: Final = r"(?:[A-Za-z_]+|[A-Z_][A-Z0-9_]*|[a-z_][a-z0-9_]*)"
_AFTER_IDENTIFIER: Final = r"(?:(?:[.(\[:=/]|->).*)?"
_TEMPLATE: Final = (
    r"\{.*\}|<.*>|\[[\w .\-]*\]|\$[{($].*|\$[0-9]"
    r"|%[sdrvq]|%[({].*|%[A-Za-z_]+%|\*+"
    rf"|\${_IDENTIFIER}{_AFTER_IDENTIFIER}"
)
_QUOTED_REFERENCE: Final = re.compile(_TEMPLATE)
_REFERENCE: Final = re.compile(
    rf"{_TEMPLATE}|[<({{\[].*|%[sdrvq]\b.*"
    rf"|(?:[*&@]|!{{1,2}}[$(]?){_IDENTIFIER}{_AFTER_IDENTIFIER}"
    rf"|[|>]{{1,2}}[+\-]?[0-9]?(?:{_IDENTIFIER})?|[;,]{_IDENTIFIER}=.*"
    r"|\\[nrt].*|/.*/[a-z]*|![01](?:\W.*)?"
)
_CLOSING: Final = "),;]}:"
_CALL_OR_INDEX: Final = re.compile(r"[A-Za-z_][\w.:]*[(\[<]")
_DOTTED_NAME: Final = re.compile(r"[A-Za-z_]\w*(?:(?:\.|->|::)[A-Za-z_]\w*)+")
_WORDS: Final = re.compile(r"[A-Za-z_\-]+")
_LOWER_WORD: Final = re.compile(r"[a-z]+")
_DIGIT: Final = re.compile(r"[0-9]")
_LOCATION: Final = re.compile(
    r"[A-Za-z][A-Za-z0-9+.\-]*://.*|(?:~|\.{1,2})?/(?:[\w.\-]+/)+[\w.\-]*"
)
_VERSION: Final = re.compile(r"[\^~<>=]{0,2}v?[0-9]+(?:\.[0-9]+)+(?:-[a-z]+[.0-9]*)?")
_PLACEHOLDER: Final = re.compile(
    r"(.)\1*|.*(?:example|change[_\-]?me|placeholder|your[_\-]|dummy|redacted|x{4}|\.{3}|\*{3}).*"
    r"|none|null|nil|true|false|undefined|empty|todo|tbd|required|optional|default|unknown|never"
    r"|symbol|hidden|missing|invalid|enabled|disabled"
    r"|str(?:ing)?|bytes|bool(?:ean)?|any|object|number|int(?:eger|8|16|32|64)?|text|varchar"
    r"|pass(?:word|wd|phrase)?|pwd|secret|token",
    re.IGNORECASE,
)
_MINIMUM: Final = 6
_TOKEN_MINIMUM: Final = 8
_ENVIRONMENT_MINIMUM: Final = 4


def _is_ordinary(
    value: str, *, minimum: int = _MINIMUM, reference: re.Pattern[str] = _REFERENCE
) -> bool:
    visible = value.replace(MARKER, "")
    return len(visible) < minimum or any(
        pattern.fullmatch(visible) is not None
        for pattern in (_PLACEHOLDER, reference, _LOCATION, _VERSION)
    )


def _is_code(value: str) -> bool:
    visible = value.replace(MARKER, "")
    return _CALL_OR_INDEX.match(visible) is not None or _DOTTED_NAME.fullmatch(visible) is not None


def _has_digit(value: str) -> bool:
    return _DIGIT.search(value.replace(MARKER, "")) is not None


_ASSIGNMENT: Final = re.compile(
    rf"{_NAME}[\"'\]]{{0,2}}[ \t]{{0,20}}(?::=|[=:])(?![=>:])[ \t]{{0,20}}(?P<value>[^\s\"'`]+)",
    re.IGNORECASE,
)
_ENVIRONMENT_LINE: Final = re.compile(
    r"\s*(?:[\-*+]\s+)?(?:(?:export|ENV|ARG|set)\s+)?[\w.\-]+=\S+(?:\s+\\)?\s*"
)
_YAML_LINE: Final = re.compile(r"\s*(?:-\s+)?[\w.\-]+:[ \t]+[a-z]+\s*")
_OPTION_BEFORE: Final = re.compile(r"(?:^|\s)(?:--|-D|-e[ \t]+|--env[ \t=]+)[\w.\-]*\Z")
_EXPANSION_BEFORE: Final = re.compile(r"\$\{[\w.\-]*\Z")
_REACH: Final = 80


def _names_a_password(text: str, match: re.Match[str], end: int) -> bool:
    line_start = text.rfind("\n", 0, match.start()) + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end < 0 else line_end
    if _ENVIRONMENT_LINE.fullmatch(text, line_start, line_end) is not None:
        return True
    if match["password"] is None or _LOWER_WORD.fullmatch(text, match.start("value"), end) is None:
        return False
    before = text[max(line_start, match.start() - _REACH) : match.start()]
    return (
        _YAML_LINE.fullmatch(text, line_start, line_end) is not None
        or _OPTION_BEFORE.search(before) is not None
    )


@dataclass(frozen=True, slots=True)
class UnquotedPasswordRule:
    name: str = "unquoted_password"
    category: Category = Category.PASSWORD
    needs: Needs = (_NAME_PARTS, ("=", ":"))
    same_line: bool = True

    def find(self, text: str) -> Iterator[Span]:
        for match in _ASSIGNMENT.finditer(text):
            start, stop = match.span("value")
            end = start + len(match["value"].rstrip(_CLOSING))
            value = text[start:end]
            if value[:1] in ("-", "?", "+") and _EXPANSION_BEFORE.search(
                text[max(0, match.start() - _REACH) : match.start()]
            ):
                continue
            named = end == stop and _names_a_password(text, match, end)
            if _is_ordinary(value, minimum=_ENVIRONMENT_MINIMUM if named else _MINIMUM):
                continue
            visible = value.replace(MARKER, "")
            if _CALL_OR_INDEX.match(visible) is not None:
                continue
            if named or not (_WORDS.fullmatch(visible) or _DOTTED_NAME.fullmatch(visible)):
                yield Span(start, end, self.category, self.name)


@dataclass(frozen=True, slots=True)
class ContextRule:
    name: str
    patterns: tuple[re.Pattern[str], ...]
    accept: Callable[[re.Match[str]], bool]
    needs: Needs
    category: Category = Category.PASSWORD
    same_line: bool = True

    def find(self, text: str) -> Iterator[Span]:
        for pattern in self.patterns:
            for match in pattern.finditer(text):
                if self.accept(match):
                    start, end = match.span("value")
                    yield Span(start, end, self.category, self.name)


_TYPE: Final = (
    r"(?:[ \t]{0,5}:[ \t]{0,5}[A-Za-z_][\w.]{0,40}(?:\[[\w., ]{0,40}\])?(?:[ \t]?\|[ \t]?None)?)?"
)
_QUOTED: Final = re.compile(
    rf"{_NAME}[\"'\]]{{0,2}}{_TYPE}[ \t]{{0,20}}(?::=|=>|[=:])[ \t]{{0,20}}[rRbBuUfF@]{{0,2}}"
    r"(?P<quote>[\"'`])(?P<value>(?:\\.|(?!(?P=quote))[^\\\r\n]){1,1000})(?P=quote)",
    re.IGNORECASE,
)
_ESCAPED: Final = re.compile(
    rf"{_NAME}\\[\"'][ \t]{{0,5}}:[ \t]{{0,5}}\\(?P<quote>[\"'])"
    r"(?P<value>(?:(?!\\?(?P=quote))[^\r\n]){1,1000})\\(?P=quote)",
    re.IGNORECASE,
)


def _accepts_quoted(match: re.Match[str]) -> bool:
    value = match["value"]
    if any(map(str.isspace, value)):
        return False
    if match["password"] is not None:
        return not _is_ordinary(value, reference=_QUOTED_REFERENCE)
    return (
        not _is_ordinary(value, minimum=_TOKEN_MINIMUM, reference=_QUOTED_REFERENCE)
        and not _is_code(value)
        and _has_digit(value)
    )


_URL: Final = re.compile(
    r"://[^\s/?#:@\"'`<>]{0,256}:(?P<value>[^\s/?#\"'`<>]{1,1000})@(?=[^\s/?#@])"
)
_URL_TEMPLATE: Final = re.compile(
    rf"(?:\{{[^{{}}]*\}}|\{{\{{.*\}}\}}|\$[{{(].*[}})]|\${_IDENTIFIER}|%[sdrvq]|%\(.*\)s"
    r"|\[\w*\]|\*+|\.{3})"
)


def _accepts_url(match: re.Match[str]) -> bool:
    value = match["value"].replace(MARKER, "")
    return value != "" and _URL_TEMPLATE.fullmatch(value) is None


_DEFAULT: Final = re.compile(
    rf"\$\{{[\w.\-]{{0,60}}?{_NAME}(?::[\-=]?|[\-=])(?P<value>[^\s{{}}\"'`$]{{1,1000}})\}}",
    re.IGNORECASE,
)


def _accepts_named(match: re.Match[str]) -> bool:
    return not _is_ordinary(match["value"], minimum=_ENVIRONMENT_MINIMUM)


_AUTHORIZATION: Final = re.compile(
    r"authorization[\"'\]]{0,2}[ \t]{0,5}[:=,][ \t]{0,5}[\"'`]?"
    r"(?P<scheme>basic|bearer|token)[ \t]{1,5}(?P<value>[^\s\"'`<>\\]{8,4000})",
    re.IGNORECASE,
)


def _accepts_header(match: re.Match[str]) -> bool:
    value = match["value"]
    if _is_ordinary(value) or _is_code(value):
        return False
    mixed = any(map(str.islower, value)) and any(map(str.isupper, value))
    return _has_digit(value) or (match["scheme"].lower() == "basic" and mixed)


_CURL: Final = re.compile(
    r"\bcurl\b[^\r\n]{0,300}?[ \t](?:-u|--user)[ \t=]{0,3}[\"']?[^\s:\"']{1,100}:"
    r"(?P<value>[^\s\"']{1,1000})"
)
_OPTION: Final = re.compile(
    rf"(?:^|\s)--(?:[\w\-]{{0,40}}[_\-])?{_NAME}[ \t]{{1,5}}[\"']?(?P<value>[^\s\"'`]{{1,1000}})",
    re.IGNORECASE,
)
_DOCKERFILE: Final = re.compile(
    rf"^[ \t]{{0,20}}ENV[ \t]{{1,5}}\w{{0,60}}?{_NAME}[ \t]{{1,5}}(?P<value>[^\s\"'`=]{{1,1000}})"
    r"[ \t]{0,20}$",
    re.MULTILINE | re.IGNORECASE,
)
_XML: Final = re.compile(
    rf"<[\w.:\-]{{0,60}}?{_NAME}>(?P<value>[^\s<>]{{1,1000}})</", re.IGNORECASE
)


def _accepts_option(match: re.Match[str]) -> bool:
    value = match["value"]
    return not _is_ordinary(value) and not _is_code(value) and _has_digit(value)


def _accepts_xml(match: re.Match[str]) -> bool:
    value = match["value"]
    if _is_ordinary(value) or _is_code(value):
        return False
    return _WORDS.fullmatch(value) is None or (
        match["password"] is not None and _LOWER_WORD.fullmatch(value) is not None
    )


PASSWORD_RULES: Final[tuple[Detector, ...]] = (
    UnquotedPasswordRule(),
    ContextRule(
        "quoted_password",
        (_QUOTED, _ESCAPED),
        _accepts_quoted,
        (_NAME_PARTS, ("=", ":"), ('"', "'", "`")),
    ),
    ContextRule("url_password", (_URL,), _accepts_url, (("://",), ("@",))),
    ContextRule("default_password", (_DEFAULT,), _accepts_named, (_NAME_PARTS, ("${",))),
    ContextRule(
        "authorization_header",
        (_AUTHORIZATION,),
        _accepts_header,
        (("authorization",), ("basic", "bearer", "token")),
    ),
    ContextRule("curl_password", (_CURL,), _accepts_named, (("curl",), (" -u", "\t-u", "--user"))),
    ContextRule("option_password", (_OPTION,), _accepts_option, (_NAME_PARTS, ("--",))),
    ContextRule("dockerfile_password", (_DOCKERFILE,), _accepts_named, (_NAME_PARTS, ("env",))),
    ContextRule("xml_password", (_XML,), _accepts_xml, (_NAME_PARTS, ("</",))),
)
