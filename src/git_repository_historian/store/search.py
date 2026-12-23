from __future__ import annotations

import unicodedata
from datetime import datetime
from typing import Final

from git_repository_historian.store.errors import SearchRequestError
from git_repository_historian.store.models import Search

MAXIMUM_LIMIT: Final = 10_000
MAXIMUM_SEARCH: Final = 10_000


def _is_searchable(character: str) -> bool:
    category = unicodedata.category(character)
    return category[0] in "LN" or category == "Co"


def search_expression(text: str, *, phrase: bool, prefix: bool) -> str:
    if not isinstance(text, str) or len(text) > MAXIMUM_SEARCH:
        raise SearchRequestError(f"search text must be at most {MAXIMUM_SEARCH} characters")
    usable = text.replace("\0", " ").encode("utf-8", "replace").decode("utf-8")
    words = [usable] if phrase else usable.split()
    words = [word for word in words if any(map(_is_searchable, word))]
    if not words:
        raise SearchRequestError("search text needs at least one letter or digit")
    quoted = ['"' + word.replace('"', '""') + '"' for word in words]
    if prefix:
        quoted = [word + " *" for word in quoted]
    return " ".join(quoted)


def to_seconds(when: datetime) -> int:
    if when.utcoffset() is None:
        raise SearchRequestError("dates need a time zone")
    return int(when.timestamp())


def check_limit(limit: int) -> int:
    if type(limit) is not int or not 0 < limit <= MAXIMUM_LIMIT:
        raise SearchRequestError(f"the limit must be between 1 and {MAXIMUM_LIMIT}")
    return limit


def ranked_expression(search: Search) -> str:
    if not isinstance(search, Search):
        raise SearchRequestError("a search is needed")
    if not search.any_word:
        return search_expression(search.text, phrase=search.phrase, prefix=search.prefix)
    words = [word for word in search.text.split() if any(map(_is_searchable, word))]
    if not words:
        raise SearchRequestError("search text needs at least one letter or digit")
    return " OR ".join(search_expression(word, phrase=True, prefix=search.prefix) for word in words)
