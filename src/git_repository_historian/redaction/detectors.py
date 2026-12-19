from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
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


class Detector(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def category(self) -> Category: ...

    def find(self, text: str) -> Iterator[Span]: ...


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

    def find(self, text: str) -> Iterator[Span]:
        for rule in self.rules:
            if rule.pattern.search(text) is None:
                continue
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
    name: str, patterns: Sequence[re.Pattern[str]], rules: Sequence[PatternRule]
) -> PatternDetector:
    if [rule.pattern for rule in rules] != list(patterns):
        raise RuntimeError(f"detector {name} does not cover the installed patterns")
    return PatternDetector(name, Category.TOKEN, tuple(rules))


def _grouped(
    name: str,
    patterns: Sequence[re.Pattern[str]],
    *groups: int,
    tail: re.Pattern[str] = _WORD_TAIL,
) -> PatternDetector:
    rules = [
        PatternRule(pattern, group=group, tail=tail)
        for pattern, group in zip(patterns, groups, strict=True)
    ]
    return _detector(name, patterns, rules)


def _has_jwt_header(token: str) -> bool:
    return JwtTokenDetector.is_formally_valid(token.split(".", 1)[0])


_ARTIFACTORY: Final = ArtifactoryDetector.denylist
_AWS: Final = AWSKeyDetector.denylist
_AZURE: Final = AzureStorageKeyDetector.denylist
_JWT: Final = JwtTokenDetector.denylist

DETECTORS: Final[tuple[Detector, ...]] = (
    _detector(
        "artifactory",
        _ARTIFACTORY,
        [PatternRule(pattern, trim=' \t\r\n\f\v=:"') for pattern in _ARTIFACTORY],
    ),
    _detector(
        "aws",
        _AWS,
        [PatternRule(_AWS[0], tail=None), PatternRule(_AWS[1], group=1, tail=None)],
    ),
    _detector(
        "azure_storage_key",
        _AZURE,
        [PatternRule(_AZURE[0], skip="AccountKey=", tail=_BASE64_TAIL)],
    ),
    PatternDetector(
        "basic_auth",
        Category.PASSWORD,
        (PatternRule(BasicAuthDetector.denylist[0], group=1, tail=_URL_PASSWORD_TAIL),),
    ),
    _grouped("cloudant", CloudantDetector.denylist, 1, 1, 1, 1),
    _grouped("discord", DiscordBotTokenDetector.denylist, 0),
    _grouped("github", GitHubTokenDetector.denylist, 0),
    _grouped("gitlab", GitLabTokenDetector.denylist, 0, 0, 0, 0, 0, 0, 0, tail=_DOTTED_TAIL),
    _grouped("ibm_cloud_iam", IbmCloudIamDetector.denylist, 1),
    _grouped("ibm_cos_hmac", IbmCosHmacDetector.denylist, 1),
    _detector(
        "jwt",
        _JWT,
        [PatternRule(_JWT[0], tail=_JWT_TAIL, accept=_has_jwt_header)],
    ),
    _grouped("mailchimp", MailchimpDetector.denylist, 0),
    _grouped("npm", NpmDetector.denylist, 1),
    _grouped("openai", OpenAIDetector.denylist, 0),
    _grouped("pypi", PypiTokenDetector.denylist, 0, 0),
    _grouped("sendgrid", SendGridDetector.denylist, 0),
    _grouped("slack", SlackDetector.denylist, 0, 0),
    _grouped("softlayer", SoftlayerDetector.denylist, 1, 1),
    _grouped("square", SquareOAuthDetector.denylist, 0),
    _grouped("stripe", StripeDetector.denylist, 0),
    _grouped("telegram", TelegramBotTokenDetector.denylist, 0),
    _grouped("twilio", TwilioKeyDetector.denylist, 0, 0),
    KeywordDetector("keyword", Category.PASSWORD),
)
