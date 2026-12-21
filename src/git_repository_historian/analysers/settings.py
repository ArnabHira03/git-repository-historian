from __future__ import annotations

import errno
import math
import os
import re
import stat
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

from git_repository_historian.analysers.errors import AnalyserSettingsError
from git_repository_historian.analysers.models import Analyser, NoiseKind
from git_repository_historian.analysers.noise import NoiseRules
from git_repository_historian.redaction.settings import default_settings_folder

SETTINGS_FILE: Final = "analysers.toml"
MAXIMUM_FILE_BYTES: Final = 1024 * 1024
TABLE: Final = "analysers"

DEFAULT_NOISE: Final[Mapping[NoiseKind, tuple[str, ...]]] = MappingProxyType(
    {
        NoiseKind.LOCKFILES: (
            "package-lock.json",
            "yarn.lock",
            "pnpm-lock.yaml",
            "poetry.lock",
            "uv.lock",
            "Pipfile.lock",
            "Cargo.lock",
            "go.sum",
            "Gemfile.lock",
            "composer.lock",
        ),
        NoiseKind.FOLDERS: ("vendor/", "node_modules/", "dist/", "build/"),
        NoiseKind.FILES: ("*.min.*",),
        NoiseKind.AUTHORS: ("*[bot]", "dependabot", "renovate"),
    }
)

_ALL_KINDS: Final = frozenset(NoiseKind)
_QUIET: Final = frozenset({Analyser.DEPENDENCY_CHANGE, Analyser.REVERT, Analyser.RELEASE})

DEFAULT_LEAVE_OUT: Final[Mapping[Analyser, frozenset[NoiseKind]]] = MappingProxyType(
    {item: frozenset() if item in _QUIET else _ALL_KINDS for item in Analyser}
)

_READ_FLAGS: Final = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
_OBJECT_ID: Final = re.compile(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}")
_LINE: Final = re.compile(r"line (\d+)")
_KEYS: Final = frozenset(
    {"half_life_days", "bulk_files", "ignore_commits_file", "release_tags", "noise", "leave_out"}
)


def _default_noise() -> Mapping[NoiseKind, tuple[str, ...]]:
    return DEFAULT_NOISE


def _default_leave_out() -> Mapping[Analyser, frozenset[NoiseKind]]:
    return DEFAULT_LEAVE_OUT


@dataclass(frozen=True, slots=True)
class AnalyserSettings:
    half_life_days: float = 365.0
    bulk_files: int = 50
    ignored_commits: frozenset[str] = frozenset()
    release_tags: re.Pattern[str] = re.compile(r"v?\d+(\.\d+)+")
    noise: Mapping[NoiseKind, tuple[str, ...]] = field(default_factory=_default_noise)
    leave_out: Mapping[Analyser, frozenset[NoiseKind]] = field(default_factory=_default_leave_out)

    def noise_for(self, analyser: Analyser) -> NoiseRules:
        kinds = self.leave_out.get(analyser, frozenset())

        def chosen(kind: NoiseKind) -> tuple[str, ...]:
            return self.noise.get(kind, ()) if kind in kinds else ()

        return NoiseRules(
            lockfiles=chosen(NoiseKind.LOCKFILES),
            folders=chosen(NoiseKind.FOLDERS),
            files=chosen(NoiseKind.FILES),
            authors=chosen(NoiseKind.AUTHORS),
        )


def load_settings(folder: Path | None = None) -> AnalyserSettings:
    chosen = default_settings_folder() if folder is None else folder
    content = _read(chosen / SETTINGS_FILE, required=False)
    if content is None:
        return AnalyserSettings()
    return parse_settings(content, chosen)


def parse_settings(content: str, folder: Path) -> AnalyserSettings:
    try:
        data = tomllib.loads(content)
    except tomllib.TOMLDecodeError as error:
        line = _LINE.search(str(error))
        where = f" (line {line.group(1)})" if line else ""
        raise AnalyserSettingsError(f"{SETTINGS_FILE} is not valid TOML{where}") from None
    for key in data:
        if key != TABLE:
            raise AnalyserSettingsError(f"{SETTINGS_FILE} has an unknown key: {key}")
    table = _table(data.get(TABLE, {}), TABLE)
    for key in table:
        if key not in _KEYS:
            raise AnalyserSettingsError(f"{SETTINGS_FILE} has an unknown key: {TABLE}.{key}")
    found: dict[str, Any] = {}
    if "half_life_days" in table:
        found["half_life_days"] = _half_life(table["half_life_days"])
    if "bulk_files" in table:
        found["bulk_files"] = _bulk(table["bulk_files"])
    if "ignore_commits_file" in table:
        found["ignored_commits"] = _ignored(table["ignore_commits_file"], folder)
    if "release_tags" in table:
        found["release_tags"] = _release(table["release_tags"])
    if "noise" in table:
        found["noise"] = _noise(table["noise"])
    if "leave_out" in table:
        found["leave_out"] = _leave_out(table["leave_out"])
    return AnalyserSettings(**found)


def parse_ignore_list(content: str) -> frozenset[str]:
    found: set[str] = set()
    for number, line in enumerate(content.splitlines(), start=1):
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        entry = entry.partition("#")[0].strip()
        if _OBJECT_ID.fullmatch(entry) is None:
            raise AnalyserSettingsError(f"ignore list line {number} is not a full commit ID")
        found.add(entry.lower())
    return frozenset(found)


def _name(key: str) -> str:
    return f"{TABLE}.{key}"


def _table(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise AnalyserSettingsError(f"{name} must be a table")
    return value


def _half_life(value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(value)
        or value <= 0
    ):
        raise AnalyserSettingsError(f"{_name('half_life_days')} must be a number above 0")
    return float(value)


def _bulk(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise AnalyserSettingsError(f"{_name('bulk_files')} must be a whole number of 1 or more")
    return value


def _ignored(value: object, folder: Path) -> frozenset[str]:
    if not isinstance(value, str) or not value or "\0" in value:
        raise AnalyserSettingsError(f"{_name('ignore_commits_file')} must be a path")
    path = Path(value)
    content = _read(path if path.is_absolute() else folder / path, required=True)
    return parse_ignore_list(content or "")


def _release(value: object) -> re.Pattern[str]:
    name = _name("release_tags")
    if not isinstance(value, str):
        raise AnalyserSettingsError(f"{name} must be text")
    try:
        pattern = re.compile(value)
    except re.error:
        raise AnalyserSettingsError(f"{name} is not a valid pattern") from None
    if pattern.fullmatch("") is not None:
        raise AnalyserSettingsError(f"{name} must not match an empty name")
    return pattern


def _texts(value: object, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise AnalyserSettingsError(f"{name} must be a list of non-empty text values")
    return tuple(value)


def _noise(value: object) -> Mapping[NoiseKind, tuple[str, ...]]:
    table = _table(value, _name("noise"))
    found = dict(DEFAULT_NOISE)
    for key, entries in table.items():
        name = f"{_name('noise')}.{key}"
        if key not in NoiseKind.__members__.values():
            raise AnalyserSettingsError(f"{SETTINGS_FILE} has an unknown key: {name}")
        kind = NoiseKind(key)
        patterns = _texts(entries, name)
        if kind is NoiseKind.FOLDERS and not all(
            len(item) > 1 and item.endswith("/") for item in patterns
        ):
            raise AnalyserSettingsError(f"{name} entries must end with /")
        found[kind] = patterns
    return MappingProxyType(found)


def _leave_out(value: object) -> Mapping[Analyser, frozenset[NoiseKind]]:
    table = _table(value, _name("leave_out"))
    found = dict(DEFAULT_LEAVE_OUT)
    for key, entries in table.items():
        name = f"{_name('leave_out')}.{key}"
        if key not in Analyser.__members__.values():
            raise AnalyserSettingsError(f"{SETTINGS_FILE} has an unknown key: {name}")
        kinds = _texts(entries, name)
        if not all(item in NoiseKind.__members__.values() for item in kinds):
            raise AnalyserSettingsError(f"{name} has an unknown noise kind")
        found[Analyser(key)] = frozenset(NoiseKind(item) for item in kinds)
    return MappingProxyType(found)


def _read(path: Path, *, required: bool) -> str | None:
    name = path.name
    if not os.path.lexists(path):
        if required:
            raise AnalyserSettingsError(f"{name} was not found")
        return None
    failure = f"{name} could not be read"
    try:
        file = os.open(os.path.realpath(path), _READ_FLAGS)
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
                data = stream.read(MAXIMUM_FILE_BYTES + 1)
            if len(data) > MAXIMUM_FILE_BYTES:
                failure = f"{name} is too large"
                raise OSError(errno.EFBIG, "refused")
            return data.decode("utf-8")
        finally:
            os.close(file)
    except (OSError, UnicodeDecodeError):
        pass
    raise AnalyserSettingsError(failure)
