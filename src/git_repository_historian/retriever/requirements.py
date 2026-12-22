from __future__ import annotations

import re
from functools import lru_cache


@lru_cache(maxsize=16)
def _pattern(words: tuple[str, ...]) -> re.Pattern[str]:
    wording = "|".join(r"\s+".join(map(re.escape, word.split())) for word in words)
    return re.compile(rf"(?<!\w)(?:{wording})(?!\w)", re.IGNORECASE)


def reasons_in(text: str, words: tuple[str, ...]) -> tuple[str, ...]:
    found = (" ".join(match[0].lower().split()) for match in _pattern(words).finditer(text))
    return tuple(dict.fromkeys(found))
