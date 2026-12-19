from __future__ import annotations

import re
from collections.abc import Iterable
from enum import IntEnum
from fnmatch import fnmatchcase
from typing import Final

from git_repository_historian.redaction.detectors import Span
from git_repository_historian.redaction.models import Category


class FileClass(IntEnum):
    ORDINARY = 0
    POSSIBLE_KEY = 1
    ENVIRONMENT = 2
    CREDENTIAL_CONTAINER = 3
    KEY = 4


_NAMES: Final[tuple[tuple[FileClass, tuple[str, ...]], ...]] = (
    (
        FileClass.KEY,
        (
            "id_rsa",
            "id_dsa",
            "id_ecdsa",
            "id_ed25519",
            "id_ecdsa_sk",
            "id_ed25519_sk",
            "*.ppk",
            "secring.gpg",
            "master.key",
        ),
    ),
    (
        FileClass.CREDENTIAL_CONTAINER,
        (
            "*.p12",
            "*.pfx",
            "*.jks",
            "*.jceks",
            "*.bks",
            "*.keystore",
            "*.kdb",
            "*.kdbx",
            ".netrc",
            "_netrc",
            ".pgpass",
            ".git-credentials",
            ".htpasswd",
            ".pypirc",
        ),
    ),
    (FileClass.ENVIRONMENT, (".env", ".env.*", "*.env", ".envrc")),
    (FileClass.POSSIBLE_KEY, ("*.key", "*.pem", "*.pk8", "*.p8", "*.der", "*.asc", "*.gpg")),
)
_CONTAINER_PATHS: Final = (".aws/credentials", ".docker/config.json", ".kube/config")


def classify_path(path: str) -> FileClass:
    lowered = path.lower()
    if any(lowered == known or lowered.endswith(f"/{known}") for known in _CONTAINER_PATHS):
        return FileClass.CREDENTIAL_CONTAINER
    name = lowered.rsplit("/", 1)[-1]
    for found, patterns in _NAMES:
        if any(fnmatchcase(name, pattern) for pattern in patterns):
            return found
    return FileClass.ORDINARY


def classify_paths(paths: Iterable[str]) -> FileClass:
    return max((classify_path(path) for path in paths), default=FileClass.ORDINARY)


_NAME: Final = re.compile(r"[ \t]*(?:export[ \t]+)?[A-Za-z_][\w.\-]*[ \t]*[=:][ \t]*")
_COMMENT_ASSIGNMENT: Final = re.compile(
    r"[ \t]*#[# \t]*(?:export[ \t]+)?[A-Za-z_][\w.\-]*[ \t]*=[ \t]*"
)
_BLANK_OR_COMMENT: Final = re.compile(r"[ \t]*(?:#[^\r\n]*)?")
_BARE_NAME: Final = re.compile(r"[ \t]*export[ \t]+[A-Za-z_]\w*[ \t]*")
_QUOTED: Final = {
    '"': re.compile(r'"((?:[^"\\]|\\[\s\S])*)"'),
    "'": re.compile(r"'([^']*)'"),
    "`": re.compile(r"`([^`]*)`"),
}
_LINE_REST: Final = re.compile(r"[^\r\n]*")
_NEWLINE: Final = re.compile(r"\r?\n|\r|\Z")


def find_environment_values(text: str) -> list[Span] | None:
    spans: list[Span] = []

    def add(start: int, end: int) -> None:
        if start < end:
            spans.append(Span(start, end, Category.ENVIRONMENT_VALUE, "environment_file"))

    def line_end(start: int) -> int:
        rest = _LINE_REST.match(text, start)
        return start if rest is None else rest.end()

    position = 0
    while position < len(text):
        stop = line_end(position)
        name = _NAME.match(text, position, stop)
        comment = _COMMENT_ASSIGNMENT.match(text, position, stop)
        if name is not None:
            value = name.end()
            quote = _QUOTED.get(text[value]) if value < stop else None
            if quote is not None:
                quoted = quote.match(text, value)
                if quoted is None:
                    return None
                add(*quoted.span(1))
                stop = line_end(quoted.end())
                if _BLANK_OR_COMMENT.fullmatch(text, quoted.end(), stop) is None:
                    return None
            else:
                add(value, stop)
        elif comment is not None:
            add(comment.end(), stop)
        elif (
            _BLANK_OR_COMMENT.fullmatch(text, position, stop) is None
            and _BARE_NAME.fullmatch(text, position, stop) is None
        ):
            return None
        newline = _NEWLINE.match(text, stop)
        if newline is None:
            return None
        position = max(newline.end(), position + 1)
    return spans
