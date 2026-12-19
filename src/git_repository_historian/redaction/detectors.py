from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Final, Protocol

from detect_secrets.plugins import keyword
from detect_secrets.plugins.artifactory import ArtifactoryDetector
from detect_secrets.plugins.aws import AWSKeyDetector
from detect_secrets.plugins.azure_storage_key import AzureStorageKeyDetector
from detect_secrets.plugins.basic_auth import BasicAuthDetector
from detect_secrets.plugins.cloudant import CloudantDetector
from detect_secrets.plugins.discord import DiscordBotTokenDetector
from detect_secrets.plugins.github_token import GitHubTokenDetector
from detect_secrets.plugins.gitlab_token import GitLabTokenDetector
from detect_secrets.plugins.ibm_cloud_iam import IbmCloudIamDetector
from detect_secrets.plugins.ibm_cos_hmac import IbmCosHmacDetector
from detect_secrets.plugins.jwt import JwtTokenDetector
from detect_secrets.plugins.mailchimp import MailchimpDetector
from detect_secrets.plugins.npm import NpmDetector
from detect_secrets.plugins.openai import OpenAIDetector
from detect_secrets.plugins.pypi_token import PypiTokenDetector
from detect_secrets.plugins.sendgrid import SendGridDetector
from detect_secrets.plugins.slack import SlackDetector
from detect_secrets.plugins.softlayer import SoftlayerDetector
from detect_secrets.plugins.square_oauth import SquareOAuthDetector
from detect_secrets.plugins.stripe import StripeDetector
from detect_secrets.plugins.telegram_token import TelegramBotTokenDetector
from detect_secrets.plugins.twilio import TwilioKeyDetector

from git_repository_historian.redaction.models import Category


@dataclass(frozen=True, slots=True)
class Span:
    start: int
    end: int
    category: Category
    detector: str


Needs = tuple[tuple[str, ...], ...]


def fold(text: str) -> str:
    lowered = text.lower()
    if text.isascii():
        return lowered
    return lowered.replace("\u017f", "s").replace("\u0131", "i").replace("\u0307", "")


def may_match(needs: Needs, text: str, folded: str) -> bool:
    for group in needs:
        for part in group:
            if part in (folded if part.islower() else text):
                break
        else:
            return False
    return True


class Detector(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def needs(self) -> Needs: ...

    @property
    def same_line(self) -> bool: ...

    @property
    def category(self) -> Category: ...

    def find(self, text: str) -> Iterator[Span]: ...


class RuleSet:
    def __init__(self, rules: Sequence[Detector]) -> None:
        self._rules = tuple(rules)
        self._always = [number for number, rule in enumerate(self._rules) if not rule.needs]
        self._numbers: dict[str, list[int]] = {}
        for number, rule in enumerate(self._rules):
            for part in rule.needs[0] if rule.needs else ():
                self._numbers.setdefault(part, []).append(number)
        self._lower = tuple(part for part in self._numbers if part.islower())
        self._exact = tuple(part for part in self._numbers if not part.islower())

    def prepare(self, text: str) -> Iterator[Callable[[], Iterator[Span]]]:
        folded = fold(text)
        present = [part for part in self._lower if part in folded]
        present += [part for part in self._exact if part in text]
        if not present and not self._always:
            return
        numbers = set(self._always)
        for part in present:
            numbers.update(self._numbers[part])
        piece = Piece(text, folded)
        for number in sorted(numbers):
            yield partial(piece.search, self._rules[number])


class Piece:
    def __init__(self, text: str, folded: str) -> None:
        self._text = text
        self._folded = folded
        self._lines: dict[tuple[str, ...], list[tuple[int, int]]] = {}

    def search(self, rule: Detector) -> Iterator[Span]:
        if not may_match(rule.needs, self._text, self._folded):
            return
        if not rule.same_line or len(self._folded) != len(self._text):
            yield from rule.find(self._text)
            return
        first, *others = rule.needs
        rest = tuple(others)
        for start, end in self._lines_with(first):
            line = self._text[start:end]
            if rest and not may_match(rest, line, self._folded[start:end]):
                continue
            for span in rule.find(line):
                yield Span(start + span.start, start + span.end, span.category, span.detector)

    def _lines_with(self, parts: tuple[str, ...]) -> list[tuple[int, int]]:
        known = self._lines.get(parts)
        if known is not None:
            return known
        found: set[tuple[int, int]] = set()
        for part in parts:
            text = self._folded if part.islower() else self._text
            position = text.find(part)
            while position >= 0:
                start = text.rfind("\n", 0, position) + 1
                end = text.find("\n", position)
                end = len(text) if end < 0 else end
                found.add((start, end))
                position = text.find(part, end)
        self._lines[parts] = lines = sorted(found)
        return lines


_WORD_TAIL: Final = re.compile(r"[A-Za-z0-9_\-]*")
_DOTTED_TAIL: Final = re.compile(r"[A-Za-z0-9_\-]*(?:\.[A-Za-z0-9_\-]+)*")
_JWT_TAIL: Final = re.compile(r"[A-Za-z0-9_\-+/=]*(?:\.[A-Za-z0-9_\-+/=]+)*")
_BASE64_TAIL: Final = re.compile(r"[A-Za-z0-9+/=]*")
_URL_PASSWORD_TAIL: Final = re.compile(r"(?:[^\s/?#\"'`<>]*(?=@))?")


@dataclass(frozen=True, slots=True)
class PatternRule:
    pattern: re.Pattern[str]
    group: int = 0
    trim: str = ""
    skip: str = ""
    tail: re.Pattern[str] | None = _WORD_TAIL
    accept: Callable[[str], bool] | None = None

    def find(self, text: str) -> Iterator[tuple[int, int]]:
        position = 0
        while (match := self.pattern.search(text, position)) is not None:
            start, end = match.span(self.group)
            if self.accept is not None and not self.accept(text[start:end]):
                position = max(match.end(), match.start() + 1)
                continue
            while start < end and text[start] in self.trim:
                start += 1
            while end > start and text[end - 1] in self.trim:
                end -= 1
            if text.startswith(self.skip, start, end):
                start += len(self.skip)
            if self.tail is not None:
                extended = self.tail.match(text, end)
                if extended is not None:
                    end = extended.end()
            yield start, end
            position = max(end if self.trim else match.end(), end, match.start() + 1)


@dataclass(frozen=True, slots=True)
class PatternDetector:
    name: str
    category: Category
    rules: tuple[PatternRule, ...]
    needs: Needs = ()
    same_line: bool = False

    def find(self, text: str) -> Iterator[Span]:
        for rule in self.rules:
            for start, end in rule.find(text):
                yield Span(start, end, self.category, self.name)


_KEYWORD: Final = re.compile("|".join(keyword.DENYLIST), re.IGNORECASE)
_WORD_RUN: Final = re.compile(r"\w*")
_LINE: Final = re.compile(r"[^\r\n]+")
_COMPARISON: Final = re.compile(r"[!=]{2}")
_QUOTED_REST: Final = {
    quote: re.compile(rf"(?:\\.|[^\\{quote}])*(?={quote})") for quote in ("'", '"', "`")
}


@dataclass(frozen=True, slots=True)
class KeywordRule:
    pattern: re.Pattern[str]
    quote_group: int
    value_group: int


KEYWORD_RULES: Final = (
    KeywordRule(keyword.FOLLOWED_BY_COLON_QUOTES_REQUIRED_REGEX, 4, 5),
    KeywordRule(keyword.FOLLOWED_BY_EQUAL_SIGNS_QUOTES_REQUIRED_REGEX, 4, 5),
    KeywordRule(keyword.FOLLOWED_BY_QUOTES_AND_SEMICOLON_REGEX, 2, 3),
    KeywordRule(keyword.FOLLOWED_BY_ARROW_FUNCTION_SIGN_QUOTES_REQUIRED_REGEX, 3, 4),
    KeywordRule(keyword.FOLLOWED_BY_COLON_EQUAL_SIGNS_REGEX, 3, 4),
    KeywordRule(
        keyword.FOLLOWED_BY_EQUAL_SIGNS_OPTIONAL_BRACKETS_OPTIONAL_AT_SIGN_QUOTES_REQUIRED_REGEX,
        5,
        6,
    ),
)
COMPARISON_RULE: Final = KeywordRule(
    keyword.PRECEDED_BY_EQUAL_COMPARISON_SIGNS_QUOTES_REQUIRED_REGEX, 1, 2
)


def _keyword_starts(line: str) -> list[int]:
    starts: list[int] = []
    position = 0
    while (match := _KEYWORD.search(line, position)) is not None:
        starts.append(match.start())
        run = _WORD_RUN.match(line, match.end())
        position = run.end() if run is not None else match.end()
    return starts


def _quoted_value(line: str, match: re.Match[str], rule: KeywordRule) -> tuple[int, int] | None:
    quote = match.group(rule.quote_group)
    if not quote:
        return None
    start, end = match.span(rule.value_group)
    rest = _QUOTED_REST[quote].match(line, start)
    if rest is not None:
        end = max(end, rest.end())
    return start, end


@dataclass(frozen=True, slots=True)
class KeywordDetector:
    name: str
    category: Category
    needs: Needs = (("key", "pass", "pwd", "secret", "contrase"), ("'", '"', "`"))
    same_line: bool = True

    def find(self, text: str) -> Iterator[Span]:
        if _KEYWORD.search(text) is None:
            return
        for found in _LINE.finditer(text):
            line = found.group()
            starts = _keyword_starts(line)
            if not starts:
                continue
            for start, end in self._find_in_line(line, starts):
                yield Span(found.start() + start, found.start() + end, self.category, self.name)

    def _find_in_line(self, line: str, starts: Sequence[int]) -> Iterator[tuple[int, int]]:
        for rule in KEYWORD_RULES:
            position = 0
            for start in starts:
                if start < position:
                    continue
                match = rule.pattern.match(line, start)
                if match is None:
                    continue
                value = _quoted_value(line, match, rule)
                if value is not None:
                    position = max(match.end(), value[1])
                    yield value
        if _COMPARISON.search(line) is not None:
            for match in COMPARISON_RULE.pattern.finditer(line):
                value = _quoted_value(line, match, COMPARISON_RULE)
                if value is not None:
                    yield value


def _detector(
    name: str,
    patterns: Sequence[re.Pattern[str]],
    rules: Sequence[PatternRule],
    *needs: tuple[str, ...],
    same_line: bool = False,
) -> PatternDetector:
    if [rule.pattern for rule in rules] != list(patterns):
        raise RuntimeError(f"detector {name} does not cover the installed patterns")
    return PatternDetector(name, Category.TOKEN, tuple(rules), needs, same_line)


def _grouped(
    name: str,
    patterns: Sequence[re.Pattern[str]],
    *groups: int,
    needs: Needs,
    tail: re.Pattern[str] = _WORD_TAIL,
    same_line: bool = False,
) -> PatternDetector:
    rules = [
        PatternRule(pattern, group=group, tail=tail)
        for pattern, group in zip(patterns, groups, strict=True)
    ]
    return _detector(name, patterns, rules, *needs, same_line=same_line)


def _has_jwt_header(token: str) -> bool:
    return JwtTokenDetector.is_formally_valid(token.split(".", 1)[0])


_TEMPLATE_VALUE: Final = re.compile(r"\{[^{}]*\}|%[sdrvq]")
_ARTIFACTORY_IN_NAMES: Final = re.compile(
    r"(?<![A-Za-z0-9+])(?:AKC[A-Za-z0-9]{17,}|AP[0-9A-F][A-Za-z0-9]{17,})"
)
_GITHUB_FINE_GRAINED: Final = re.compile(r"github_pat_[A-Za-z0-9_]{22,}")
_NPM_TOKEN: Final = re.compile(r"(?<![A-Za-z0-9])npm_[A-Za-z0-9]{36}")


def _is_not_template(value: str) -> bool:
    return _TEMPLATE_VALUE.fullmatch(value) is None


def _is_mixed(value: str) -> bool:
    rest = value[3:]
    return (
        any(map(str.isdigit, rest)) and any(map(str.islower, rest)) and any(map(str.isupper, rest))
    )


def _is_telegram_token(value: str) -> bool:
    secret = value.partition(":")[2]
    return secret.startswith("AA") or any(map(str.isdigit, secret))


_ARTIFACTORY: Final = ArtifactoryDetector.denylist
_AWS: Final = AWSKeyDetector.denylist
_AZURE: Final = AzureStorageKeyDetector.denylist
_JWT: Final = JwtTokenDetector.denylist
_TELEGRAM: Final = TelegramBotTokenDetector.denylist
_SECRET_WORDS: Final = ("key", "pw", "pass", "token")

DETECTORS: Final[tuple[Detector, ...]] = (
    _detector(
        "artifactory",
        _ARTIFACTORY,
        [PatternRule(pattern, trim=' \t\r\n\f\v=:"') for pattern in _ARTIFACTORY],
        ("AKC", "AP"),
    ),
    PatternDetector(
        "artifactory_in_names",
        Category.TOKEN,
        (PatternRule(_ARTIFACTORY_IN_NAMES, tail=None, accept=_is_mixed),),
        (("AKC", "AP"),),
    ),
    _detector(
        "aws",
        _AWS,
        [PatternRule(_AWS[0], tail=None), PatternRule(_AWS[1], group=1, tail=None)],
        ("A3T", "ABIA", "ACCA", "AKIA", "ASIA", "aws"),
    ),
    _detector(
        "azure_storage_key",
        _AZURE,
        [PatternRule(_AZURE[0], skip="AccountKey=", tail=_BASE64_TAIL)],
        ("AccountKey=",),
    ),
    PatternDetector(
        "basic_auth",
        Category.PASSWORD,
        (
            PatternRule(
                BasicAuthDetector.denylist[0],
                group=1,
                tail=_URL_PASSWORD_TAIL,
                accept=_is_not_template,
            ),
        ),
        (("://",), ("@",)),
    ),
    _grouped(
        "cloudant",
        CloudantDetector.denylist,
        1,
        1,
        1,
        1,
        needs=(("cl",), (*_SECRET_WORDS, "://")),
        same_line=True,
    ),
    _grouped("discord", DiscordBotTokenDetector.denylist, 0, needs=((".",), ("M", "N", "O"))),
    _grouped(
        "github",
        GitHubTokenDetector.denylist,
        0,
        needs=(("ghp_", "gho_", "ghu_", "ghs_", "ghr_"),),
    ),
    PatternDetector(
        "fine_grained_token",
        Category.TOKEN,
        (PatternRule(_GITHUB_FINE_GRAINED),),
        (("github_pat_",),),
    ),
    _grouped(
        "gitlab",
        GitLabTokenDetector.denylist,
        *(0, 0, 0, 0, 0, 0, 0),
        needs=(
            (
                *("glpat-", "gldt-", "glft-", "glsoat-", "glrt-", "GR1348941"),
                *("glcbt-", "glimt-", "glptt-", "glagent-", "gloas-"),
            ),
        ),
        tail=_DOTTED_TAIL,
    ),
    _grouped(
        "ibm_cloud_iam", IbmCloudIamDetector.denylist, 1, needs=(_SECRET_WORDS,), same_line=True
    ),
    _grouped(
        "ibm_cos_hmac",
        IbmCosHmacDetector.denylist,
        1,
        needs=(("secret",), ("key",)),
        same_line=True,
    ),
    _detector(
        "jwt",
        _JWT,
        [PatternRule(_JWT[0], tail=_JWT_TAIL, accept=_has_jwt_header)],
        ("eyJ",),
    ),
    _grouped("mailchimp", MailchimpDetector.denylist, 0, needs=(("-us",),)),
    _grouped("npm", NpmDetector.denylist, 1, needs=((":_authToken=",),)),
    PatternDetector("npm_anywhere", Category.TOKEN, (PatternRule(_NPM_TOKEN),), (("npm_",),)),
    _grouped("openai", OpenAIDetector.denylist, 0, needs=(("T3BlbkFJ",),)),
    _grouped("pypi", PypiTokenDetector.denylist, 0, 0, needs=(("pypi-AgE",),)),
    _grouped("sendgrid", SendGridDetector.denylist, 0, needs=(("SG.",),)),
    _grouped("slack", SlackDetector.denylist, 0, 0, needs=(("xox", "hooks.slack.com"),)),
    _grouped(
        "softlayer",
        SoftlayerDetector.denylist,
        1,
        1,
        needs=(("sl", "softlayer"), (*_SECRET_WORDS, "://")),
        same_line=True,
    ),
    _grouped("square", SquareOAuthDetector.denylist, 0, needs=(("sq0csp-",),)),
    _grouped("stripe", StripeDetector.denylist, 0, needs=(("k_live_",),)),
    _detector(
        "telegram", _TELEGRAM, [PatternRule(_TELEGRAM[0], accept=_is_telegram_token)], (":",)
    ),
    _grouped("twilio", TwilioKeyDetector.denylist, 0, 0, needs=(("AC", "SK"),)),
    KeywordDetector("keyword", Category.PASSWORD),
)
