from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Final

from git_repository_historian.store.models import Identity, PathKey


def _glob(pattern: str) -> str:
    return "".join(".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in pattern)


@lru_cache(maxsize=256)
def _names(patterns: tuple[str, ...], ignore_case: bool) -> re.Pattern[str] | None:
    if not patterns:
        return None
    flags = re.DOTALL | (re.IGNORECASE if ignore_case else 0)
    return re.compile("|".join(f"(?:{_glob(item)})" for item in patterns), flags)


@lru_cache(maxsize=256)
def _folders(patterns: tuple[str, ...]) -> re.Pattern[str] | None:
    if not patterns:
        return None
    body = "|".join(f"(?:{_glob(item)})" for item in patterns)
    return re.compile(f"(?:.*/)?(?:{body}).*", re.DOTALL)


@dataclass(frozen=True, slots=True)
class NoiseRules:
    lockfiles: tuple[str, ...]
    folders: tuple[str, ...]
    files: tuple[str, ...]
    authors: tuple[str, ...]

    def path_is_noise(self, path: PathKey) -> bool:
        text = path.text
        if text is None:
            return False
        base = text.rpartition("/")[2]
        for found in (_names(self.lockfiles, False), _names(self.files, False)):
            if found is not None and found.fullmatch(base) is not None:
                return True
        folders = _folders(self.folders)
        return folders is not None and folders.fullmatch(text) is not None

    def author_is_noise(self, person: Identity) -> bool:
        found = _names(self.authors, True)
        if found is None:
            return False
        candidates: list[str] = []
        if person.name is not None:
            candidates.append(person.name)
        if person.email is not None:
            candidates.append(person.email)
            if "@" in person.email:
                candidates.append(person.email.rpartition("@")[0])
        return any(found.fullmatch(item) is not None for item in candidates)


NONE: Final = NoiseRules((), (), (), ())
