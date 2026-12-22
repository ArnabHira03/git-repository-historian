from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from git_repository_historian.store.models import Search

MINIMUM_PREFIX: Final = 4

_PART: Final = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+\d*|[A-Z]+\d*|\d+")
_SEPARATORS: Final = re.compile(r"[\W_]+")
_ONE_WORD: Final = re.compile(r"\w+")
_SIBILANTS: Final = ("s", "x", "z", "ch", "sh")


class Form(StrEnum):
    EXACT = "exact"
    SNAKE = "snake"
    CAMEL = "camel"
    PLURAL = "plural"
    PREFIX = "prefix"


@dataclass(frozen=True, slots=True)
class Variant:
    form: Form
    search: Search


def variants(term: str) -> tuple[Variant, ...]:
    chosen = " ".join(term.split())
    found = [Variant(Form.EXACT, Search(chosen, phrase=True))]
    seen = {_searched(chosen)}
    for form, text in _spellings(chosen):
        searched = _searched(text)
        if searched not in seen:
            seen.add(searched)
            found.append(Variant(form, Search(text, phrase=True)))
    if len(_searched(chosen).rpartition(" ")[2]) >= MINIMUM_PREFIX:
        found.append(Variant(Form.PREFIX, Search(chosen, phrase=True, prefix=True)))
    return tuple(found)


def tiers(text: str, *, words: bool, any_word: bool) -> tuple[tuple[Search, ...], ...]:
    if words:
        every = ((Search(text),), (Search(text, prefix=True),))
        if not any_word:
            return every
        either = (Search(text, any_word=True),), (Search(text, prefix=True, any_word=True),)
        return every + either
    found = variants(text)
    spelled = tuple(item.search for item in found if item.form is not Form.PREFIX)
    begun = tuple(item.search for item in found if item.form is Form.PREFIX)
    return (spelled, begun) if begun else (spelled,)


def _spellings(term: str) -> Iterator[tuple[Form, str]]:
    pieces = parts(term)
    snake = "_".join(piece.lower() for piece in pieces)
    camel = "".join(piece[:1].upper() + piece[1:] for piece in pieces)
    if len(pieces) > 1:
        yield Form.SNAKE, snake
        yield Form.CAMEL, camel
    originals = (term, snake, camel) if len(pieces) > 1 else (term,)
    for text in originals:
        changed = _other_number(text)
        if changed is not None:
            yield Form.PLURAL, changed


def parts(term: str) -> tuple[str, ...]:
    if not all(_ONE_WORD.fullmatch(word) for word in term.split()):
        return ()
    pieces = tuple(_PART.findall(term))
    return pieces if "".join(pieces) == _SEPARATORS.sub("", term) else ()


def _searched(text: str) -> str:
    return _SEPARATORS.sub(" ", text).strip().casefold()


def _other_number(text: str) -> str | None:
    lowered = text.lower()
    last = _searched(text).rpartition(" ")[2]
    if len(last) < 3 or not text[-1].isalpha() or not lowered.isascii():
        return None
    if lowered.endswith("ies") and len(text) > 4:
        return text[:-3] + "y"
    if lowered.endswith(("sses", "xes", "zzes", "ches", "shes")):
        return text[:-2]
    if lowered.endswith("s") and not lowered.endswith(("ss", "us", "is")):
        return text[:-1]
    if lowered.endswith("y") and lowered[-2] not in "aeiou":
        return text[:-1] + "ies"
    return text + ("es" if lowered.endswith(_SIBILANTS) else "s")
