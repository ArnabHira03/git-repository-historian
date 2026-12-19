from __future__ import annotations

from collections.abc import Iterator

from detect_secrets.plugins.high_entropy_strings import (
    Base64HighEntropyString,
    HexHighEntropyString,
)

from git_repository_historian.redaction.detectors import Span
from git_repository_historian.redaction.models import Category

_PLUGINS = (
    ("entropy_base64", Base64HighEntropyString(4.5)),
    ("entropy_hex", HexHighEntropyString(3.0)),
)


def entropy_spans(text: str) -> Iterator[Span]:
    if '"' not in text and "'" not in text:
        return
    for name, plugin in _PLUGINS:
        for match in plugin.regex.finditer(text):
            if plugin.calculate_shannon_entropy(match.group(2)) > plugin.entropy_limit:
                yield Span(*match.span(2), Category.TOKEN, name)
