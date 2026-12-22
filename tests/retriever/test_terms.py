from __future__ import annotations

import pytest

from git_repository_historian.retriever.terms import Form, root, variants
from git_repository_historian.store.models import Search


def found(term: str) -> list[tuple[Form, str]]:
    return [(item.form, item.search.text) for item in variants(term)]


def test_exact_comes_first_and_prefix_last() -> None:
    result = variants("HTTPAdapter")
    assert result[0].search == Search("HTTPAdapter", phrase=True)
    assert result[-1].search == Search("HTTPAdapter", phrase=True, prefix=True)
    assert all(item.search.phrase for item in result)
    assert [item.form for item in result] == sorted(
        (item.form for item in result), key=list(Form).index
    )


@pytest.mark.parametrize(
    ("term", "expected"),
    [
        (
            "maxRetries",
            [
                (Form.EXACT, "maxRetries"),
                (Form.SNAKE, "max_retries"),
                (Form.PLURAL, "maxRetry"),
                (Form.PLURAL, "max_retry"),
                (Form.PREFIX, "maxRetries"),
            ],
        ),
        (
            "max_retries",
            [
                (Form.EXACT, "max_retries"),
                (Form.CAMEL, "MaxRetries"),
                (Form.PLURAL, "max_retry"),
                (Form.PLURAL, "MaxRetry"),
                (Form.PREFIX, "max_retries"),
            ],
        ),
        (
            "connection  pool",
            [
                (Form.EXACT, "connection pool"),
                (Form.CAMEL, "ConnectionPool"),
                (Form.PLURAL, "connection pools"),
                (Form.PLURAL, "ConnectionPools"),
                (Form.PREFIX, "connection pool"),
            ],
        ),
        ("ssl", [(Form.EXACT, "ssl"), (Form.PLURAL, "ssls")]),
        ("a+b", [(Form.EXACT, "a+b")]),
    ],
)
def test_variants(term: str, expected: list[tuple[Form, str]]) -> None:
    assert found(term) == expected


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("proxy", "proxies"),
        ("proxies", "proxy"),
        ("key", "keys"),
        ("adapters", "adapter"),
        ("class", "classes"),
        ("classes", "class"),
        ("patch", "patches"),
        ("patches", "patch"),
    ],
)
def test_simple_plurals_both_ways(one: str, other: str) -> None:
    assert (Form.PLURAL, other) in found(one)


@pytest.mark.parametrize("term", ["café_größe", "status", "v2", "naïve"])
def test_odd_words_keep_the_exact_term(term: str) -> None:
    assert found(term)[0] == (Form.EXACT, term)


@pytest.mark.parametrize("words", [("redirect", "redirects"), ("stream", "streaming")])
def test_forms_of_a_word_share_a_root(words: tuple[str, str]) -> None:
    assert root(words[0]) == root(words[1])


def test_short_words_keep_their_form() -> None:
    assert root("is") == "is"
