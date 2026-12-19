from __future__ import annotations

import errno
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tomllib
import warnings
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from git_repository_historian.redaction import pattern_check
from git_repository_historian.redaction.detectors import Needs, Span
from git_repository_historian.redaction.errors import SettingsError
from git_repository_historian.redaction.fingerprints import (
    APPLICATION_FOLDER,
    Fingerprinter,
    KeyStore,
)
from git_repository_historian.redaction.models import MARKER, Category

SETTINGS_FILE: Final = "redaction.toml"
ALLOWED_FILE: Final = "allowed-values"
SECRET_GROUP: Final = "secret"
MAXIMUM_FILE_BYTES: Final = 1024 * 1024
MAXIMUM_PATTERNS: Final = 100
MAXIMUM_PATTERN_LENGTH: Final = 1000
PATTERN_SECONDS: Final = 2.0
_WAIT_SECONDS: Final = 600.0

_NAME: Final = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
_FINGERPRINT: Final = re.compile(r"[0-9a-f]{64}")
_TOML_LINE: Final = re.compile(r"at line ([0-9]+)")
_MARKER: Final = re.compile(re.escape(MARKER))
_READ_FLAGS: Final = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
_APPEND_FLAGS: Final = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC


@dataclass(frozen=True, slots=True)
class UserPatternRule:
    name: str
    pattern: re.Pattern[str]
    category: Category = Category.USER_PATTERN
    needs: Needs = ()
    same_line: bool = False

    def find(self, text: str) -> Iterator[Span]:
        markers = [match.span() for match in _MARKER.finditer(text)]
        for match in self.pattern.finditer(text):
            start, end = self._chosen(match)
            if start < end and not any(first <= start and end <= last for first, last in markers):
                yield Span(start, end, self.category, self.name)

    def _chosen(self, match: re.Match[str]) -> tuple[int, int]:
        if SECRET_GROUP in self.pattern.groupindex and match[SECRET_GROUP]:
            return match.span(SECRET_GROUP)
        return match.span()


@dataclass(frozen=True, slots=True)
class Settings:
    patterns: tuple[UserPatternRule, ...] = field(default=(), repr=False)
    allowed: frozenset[str] = field(default=frozenset(), repr=False)
    fingerprinter: Fingerprinter | None = field(default=None, repr=False)

    def allows(self, value: str) -> bool:
        if not self.allowed or self.fingerprinter is None:
            return False
        return self.fingerprinter.allowed_value(value) in self.allowed

    def digest(self) -> str | None:
        if self.fingerprinter is None:
            return None
        content = {
            "patterns": sorted((rule.name, rule.pattern.pattern) for rule in self.patterns),
            "allowed": sorted(self.allowed),
        }
        return self.fingerprinter.settings(json.dumps(content))


def default_settings_folder() -> Path:
    configured = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    base = configured if configured.is_absolute() else Path.home() / ".config"
    return base / APPLICATION_FOLDER


def load_settings(
    folder: Path | None, keys: KeyStore, *, outside: Iterable[Path], piece_characters: int
) -> Settings:
    chosen = default_settings_folder() if folder is None else folder
    refused = tuple(outside)
    patterns = _patterns(_read(chosen / SETTINGS_FILE, refused))
    allowed = _allowed(_read(chosen / ALLOWED_FILE, refused))
    if not patterns and not allowed:
        return Settings()
    _check_speed(patterns, piece_characters)
    return Settings(patterns, allowed, keys.load_user(create=not allowed))


def allow_value(
    value: str, *, key_folder: Path | None = None, settings_folder: Path | None = None
) -> None:
    if not value or "\n" in value or "\r" in value:
        raise SettingsError("an allowed value must be one line of text")
    folder = default_settings_folder() if settings_folder is None else settings_folder
    path = folder / ALLOWED_FILE
    content = _read(path, ())
    allowed = _allowed(content)
    keys = KeyStore(key_folder, outside=())
    added = keys.load_user(create=not allowed).allowed_value(value)
    if added in allowed:
        return
    line = f"{'' if not content or content.endswith(chr(10)) else chr(10)}{added}\n".encode()
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        file = os.open(path, _APPEND_FLAGS, 0o600)
        try:
            written = os.write(file, line) == len(line)
            os.fsync(file)
        finally:
            os.close(file)
    except OSError:
        written = False
    if not written:
        raise SettingsError("the allowed value could not be saved")


def _read(path: Path, outside: Sequence[Path]) -> str:
    if not os.path.lexists(path):
        return ""
    real = Path(os.path.realpath(path))
    name = path.name
    if any(real.is_relative_to(os.path.realpath(entry)) for entry in outside):
        raise SettingsError(f"{name} is inside the analysed repository")
    failure = f"{name} could not be read"
    try:
        file = os.open(real, _READ_FLAGS)
        try:
            info = os.fstat(file)
            if not stat.S_ISREG(info.st_mode):
                raise OSError(errno.EINVAL, "not a regular file")
            if info.st_uid not in (0, os.getuid()) or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                failure = f"{name} can be changed by other users"
                raise OSError(errno.EPERM, "refused")
            if info.st_size > MAXIMUM_FILE_BYTES:
                failure = f"{name} is too large"
                raise OSError(errno.EFBIG, "refused")
            with os.fdopen(os.dup(file), "rb") as stream:
                return stream.read(MAXIMUM_FILE_BYTES + 1).decode("utf-8")
        finally:
            os.close(file)
    except (OSError, UnicodeDecodeError):
        pass
    raise SettingsError(failure)


def _allowed(content: str) -> frozenset[str]:
    found: set[str] = set()
    for number, line in enumerate(content.splitlines(), start=1):
        entry = line.strip()
        if not entry:
            continue
        if _FINGERPRINT.fullmatch(entry) is None:
            raise SettingsError(f"{ALLOWED_FILE} line {number} is not a saved value")
        found.add(entry)
    return frozenset(found)


def _patterns(content: str) -> tuple[UserPatternRule, ...]:
    entries = _pattern_entries(content)
    if len(entries) > MAXIMUM_PATTERNS:
        raise SettingsError(f"{SETTINGS_FILE} has more than {MAXIMUM_PATTERNS} patterns")
    rules: dict[str, UserPatternRule] = {}
    for number, entry in enumerate(entries, start=1):
        rule = _rule(entry, number)
        if rule.name in rules:
            raise SettingsError(f"pattern {number} repeats an earlier name")
        rules[rule.name] = rule
    return tuple(rules.values())


def _pattern_entries(content: str) -> list[Any]:
    try:
        table = tomllib.loads(content)
    except tomllib.TOMLDecodeError as error:
        line = _TOML_LINE.search(str(error))
        failure = f"{SETTINGS_FILE} is not valid TOML"
        failure += f" at line {line[1]}" if line else ""
    except RecursionError:
        failure = f"{SETTINGS_FILE} is not valid TOML"
    else:
        entries = table.pop("patterns", [])
        if not table and isinstance(entries, list):
            return entries
        failure = f"{SETTINGS_FILE} can only contain [[patterns]] entries"
    raise SettingsError(failure)


def _rule(entry: Any, number: int) -> UserPatternRule:
    if not isinstance(entry, dict) or set(entry) != {"name", "pattern"}:
        raise SettingsError(f"pattern {number} needs a name and a pattern, and nothing else")
    name, source = entry["name"], entry["pattern"]
    if not isinstance(name, str) or _NAME.fullmatch(name) is None:
        raise SettingsError(
            f"pattern {number} needs a name of up to 40 lowercase letters, digits, - or _"
        )
    if not isinstance(source, str) or not 0 < len(source) <= MAXIMUM_PATTERN_LENGTH:
        raise SettingsError(
            f"pattern {name} must be text of 1 to {MAXIMUM_PATTERN_LENGTH} characters"
        )
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            compiled = re.compile(source)
    except (re.error, OverflowError, RecursionError):
        compiled = None
    if compiled is None:
        raise SettingsError(f"pattern {name} is not a valid regular expression")
    if compiled.search("") is not None:
        raise SettingsError(f"pattern {name} can match empty text")
    return UserPatternRule(f"user:{name}", compiled)


def _check_speed(patterns: Sequence[UserPatternRule], piece_characters: int) -> None:
    if not patterns:
        return
    request = {
        "patterns": [rule.pattern.pattern for rule in patterns],
        "size": piece_characters,
        "seconds": PATTERN_SECONDS,
    }
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-S", pattern_check.__file__],
            input=json.dumps(request).encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_WAIT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        result = None
    if result is None:
        raise SettingsError("the patterns could not be checked for speed")
    if result.returncode == 0:
        return
    reached = result.stdout.split()
    name = patterns[int(reached[-1])].name.removeprefix("user:") if reached else "1"
    if result.returncode == -signal.SIGPROF:
        raise SettingsError(
            f"pattern {name} is too slow on long text; limit its repeats, such as {{1,64}}"
        )
    raise SettingsError(f"pattern {name} could not be checked for speed")
