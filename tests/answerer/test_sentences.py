from __future__ import annotations

import pytest

from git_repository_historian.answerer.sentences import (
    complete_sentences,
    says_something,
    sentences_in,
)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("", ()),
        ("---\n***\n", ()),
        ("Fix retry. Because it looped", ("Fix retry.", "Because it looped")),
        ("Subject\nBody without a gap", ("Subject", "Body without a gap")),
        ("A long subject that\ncontinues here", ("A long subject that\ncontinues here",)),
        ("Subject\n\nOne line\nwraps. Two", ("Subject", "One line\nwraps.", "Two")),
        ("Subject\n\n- first\n- second\n  wraps", ("Subject", "- first", "- second\n  wraps")),
        ("Subject\r\n\r\nBody one.\r\nBody two.", ("Subject", "Body one.", "Body two.")),
        ("Use it, e.g. For tests, in v1.2 of it", ("Use it, e.g. For tests, in v1.2 of it",)),
        ("Wait... what? Yes!", ("Wait... what?", "Yes!")),
        ('He said "no." Then left', ('He said "no."', "Then left")),
        ("Subject\n\nSigned-off-by: A <a@b.c>\nCo-authored-by: B", ("Subject",)),
        ("修复问题。因为没有释放。", ("修复问题。", "因为没有释放。")),
    ],
)
def test_split(message: str, expected: tuple[str, ...]) -> None:
    found = sentences_in(message)
    assert found == expected
    assert all(text in message for text in found)


@pytest.mark.parametrize(
    "message",
    ["", "fix", "Update", "Fix #123", "WIP: more fixes", "Merge branch 'retry' into main"],
)
def test_messages_that_say_nothing(message: str) -> None:
    assert not says_something(message)


@pytest.mark.parametrize(
    "message",
    ["Fix retry", "Merge pull request #1 from a/b\n\nAdd the engine", "Исправить", "fix\n\nLoops"],
)
def test_messages_that_say_something(message: str) -> None:
    assert says_something(message)


def test_a_cut_message_loses_only_its_last_sentence() -> None:
    texts = ("One.", "Two.", "Thr")
    assert complete_sentences(texts, cut=False) == texts
    assert complete_sentences(texts, cut=True) == ("One.", "Two.")
    assert complete_sentences(("Onl",), cut=True) == ()
    assert complete_sentences((), cut=True) == ()
