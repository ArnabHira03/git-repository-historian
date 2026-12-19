from __future__ import annotations

import hashlib
import importlib
import pkgutil
import re
import socket
import time
from collections.abc import Iterable
from typing import Any

import pytest
from detect_secrets import plugins
from detect_secrets.core import scan
from detect_secrets.plugins import keyword
from detect_secrets.plugins.base import BasePlugin

from git_repository_historian.redaction import detectors
from git_repository_historian.redaction.detectors import (
    COMPARISON_RULE,
    DETECTORS,
    KEYWORD_RULES,
    PatternDetector,
    Span,
)
from git_repository_historian.redaction.models import MARKER
from tests.redaction.secrets import ALNUM, Planted, planted_secrets

PLANTED = planted_secrets()
FRAGMENT = 6
PIECE = 16 * 1024
SECONDS = 8.0

NOT_USED = {
    "high_entropy_strings": "evaluation only",
    "ip_public": "external level",
    "private_key": "own rule for key bodies",
}
KEYWORD_PATTERNS_NOT_USED = {
    "FOLLOWED_BY_COLON_REGEX",
    "FOLLOWED_BY_EQUAL_SIGNS_REGEX",
    "FOLLOWED_BY_OPTIONAL_ASSIGN_QUOTES_REQUIRED_REGEX",
}
LIBRARY_DIGEST = "9c1fe00ccd6bfb74faa3f00be98b832409009054bbd8c5c32e68a0939ca6eece"


def find(text: str) -> list[Span]:
    return [span for detector in DETECTORS for span in detector.find(text)]


def redact(text: str, spans: Iterable[Span]) -> str:
    merged: list[tuple[int, int]] = []
    for start, end in sorted((span.start, span.end) for span in spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    for start, end in reversed(merged):
        text = text[:start] + MARKER + text[end:]
    return text


def fragments(secret: str) -> set[str]:
    return {secret[i : i + FRAGMENT] for i in range(len(secret) - FRAGMENT + 1)}


def library_patterns() -> dict[str, list[re.Pattern[str]]]:
    found: dict[str, list[re.Pattern[str]]] = {}
    for module_info in pkgutil.iter_modules(plugins.__path__):
        module = importlib.import_module(f"{plugins.__name__}.{module_info.name}")
        for item in vars(module).values():
            if (
                isinstance(item, type)
                and issubclass(item, BasePlugin)
                and item.__module__ == module.__name__
                and module_info.name not in ("base", "keyword")
            ):
                patterns: Any = getattr(item, "denylist", ())
                found.setdefault(module_info.name, []).extend(patterns)
    return found


def keyword_patterns() -> dict[str, re.Pattern[str]]:
    return {name: item for name, item in vars(keyword).items() if isinstance(item, re.Pattern)}


@pytest.mark.parametrize("item", PLANTED, ids=lambda item: f"{item.detector}-{item.label}")
@pytest.mark.parametrize(
    "template",
    ["{}", "before {} after", "first line\n{}\nlast line", "first\r\n{}\r\nlast", "\t{}", "{}\n{}"],
)
def test_planted_secret_is_fully_removed(item: Planted, template: str) -> None:
    text = template.replace("{}", item.text)
    spans = find(text)
    assert item.detector in {span.detector for span in spans}
    cleaned = redact(text, spans)
    assert not [part for part in fragments(item.secret) if part in cleaned]
    assert find(cleaned) == []


@pytest.mark.parametrize("item", PLANTED, ids=lambda item: f"{item.detector}-{item.label}")
def test_own_detector_removes_the_secret_alone(item: Planted) -> None:
    detector = next(found for found in DETECTORS if found.name == item.detector)
    cleaned = redact(item.text, detector.find(item.text))
    assert cleaned == item.text.replace(item.secret, MARKER)


def test_every_rule_has_a_planted_secret() -> None:
    for detector in DETECTORS:
        texts = [item.text for item in PLANTED if item.detector == detector.name]
        assert texts, detector.name
        if isinstance(detector, PatternDetector):
            for rule in detector.rules:
                assert any(list(rule.find(text)) for text in texts), rule.pattern.pattern
    texts = [item.text for item in PLANTED if item.detector == "keyword"]
    for rule in (*KEYWORD_RULES, COMPARISON_RULE):
        assert any(rule.pattern.search(text) for text in texts), rule.pattern.pattern


def test_every_library_pattern_is_used_or_listed_as_unused() -> None:
    used = {
        rule.pattern
        for detector in DETECTORS
        if isinstance(detector, PatternDetector)
        for rule in detector.rules
    }
    library = library_patterns()
    assert set(NOT_USED) <= set(library)
    for module, patterns in library.items():
        if module in NOT_USED:
            assert not used & set(patterns), module
        else:
            assert patterns, module
            assert set(patterns) <= used, module


def test_every_keyword_pattern_is_used_or_listed_as_unused() -> None:
    used = {rule.pattern for rule in (*KEYWORD_RULES, COMPARISON_RULE)}
    for name, pattern in keyword_patterns().items():
        assert (pattern in used) != (name in KEYWORD_PATTERNS_NOT_USED), name


def test_library_patterns_are_the_reviewed_ones() -> None:
    sources = [
        f"{module}:{pattern.flags}:{pattern.pattern}"
        for module, patterns in sorted(library_patterns().items())
        for pattern in patterns
    ]
    sources += [
        f"{name}:{pattern.flags}:{pattern.pattern}"
        for name, pattern in sorted(keyword_patterns().items())
    ]
    digest = hashlib.sha256("\n".join(sources).encode()).hexdigest()
    assert digest == LIBRARY_DIGEST


@pytest.mark.parametrize(
    "text",
    [
        "password = get_password()",
        'password = ""',
        "reset the password for the user",
        'name = "ordinary value"',
        "commit 3f786850e387550fdab836ed7e6dc881de23001b",
        "https://example.com/path?x=1",
        "git@github.com:owner/project.git",
        "eyJabc.def",
        f'password = "{MARKER}"',
        f"https://user:{MARKER}@host/",
        "",
    ],
)
def test_harmless_text_is_untouched(text: str) -> None:
    assert find(text) == []


def test_value_is_not_joined_across_lines() -> None:
    assert find('password =\n"ordinary"') == []


def test_allowlist_comments_change_nothing() -> None:
    text = 'password = "' + ALNUM[:16] + '"'
    for comment in ("# pragma: allowlist secret", "// pragma: allowlist secret"):
        assert find(f"{text}  {comment}") == find(text) != []


def test_several_values_on_one_line_are_all_found() -> None:
    text = 'password = "firstvalue1", password = "secondvalue2", password = "thirdvalue3"'
    cleaned = redact(text, find(text))
    assert cleaned.count(MARKER) == 3
    assert "value" not in cleaned


def test_adjacent_tokens_sharing_a_separator_are_both_found() -> None:
    text = f"AKC{ALNUM[:20]} AKC{ALNUM[20:40]}"
    assert redact(text, find(text)) == f"{MARKER} {MARKER}"


def test_library_filters_settings_verification_and_network_are_never_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("must not be called")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr("detect_secrets.settings.get_settings", refuse)
    monkeypatch.setattr("detect_secrets.plugins.base.get_settings", refuse)
    monkeypatch.setattr(scan, "scan_line", refuse)
    for module_info in pkgutil.iter_modules(plugins.__path__):
        module = importlib.import_module(f"{plugins.__name__}.{module_info.name}")
        for item in vars(module).values():
            if isinstance(item, type) and issubclass(item, BasePlugin):
                for method in ("verify", "analyze_line"):
                    monkeypatch.setattr(item, method, refuse)
    assert all(find(item.text) for item in PLANTED)


HOSTILE = [
    "a",
    " ",
    "/",
    "//",
    "://",
    "://a:",
    "://a:b@",
    "@",
    "eyJ",
    "eyJa.",
    "eyJa.a",
    "sk-",
    "sk-a",
    "T3BlbkFJ",
    "xoxb-1-",
    "1",
    "-us",
    "password",
    "password ",
    "password=",
    "password[",
    'password"',
    'password="',
    'password="\\',
    "password`a",
    "secretsecret",
    '"a',
    "`a",
    "'a' ==",
    "'a`==",
    "aws",
    "awskey'",
    "cl_key",
    "key=",
    "secret_key ",
    "glagent-",
    "glpat-",
    "glpat-a.",
    "//a/:_authToken=",
    "AccountKey=",
    "AKC",
    "\n",
]


@pytest.mark.parametrize("detector", DETECTORS, ids=lambda item: item.name)
def test_hostile_text_cannot_hang_a_detector(detector: detectors.Detector) -> None:
    for seed in HOSTILE:
        text = (seed * (PIECE // len(seed) + 1))[:PIECE]
        started = time.perf_counter()
        for _ in detector.find(text):
            pass
        assert time.perf_counter() - started < SECONDS, seed
