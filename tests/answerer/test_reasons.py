from __future__ import annotations

import pytest

from git_repository_historian.answerer.reasons import REASON_WORDS, states_reason


@pytest.mark.parametrize("words", REASON_WORDS)
def test_cause_and_purpose_wording_is_a_reason(words: str) -> None:
    assert states_reason(f"It changed {words.upper()} something.")


@pytest.mark.parametrize(
    "text",
    [
        "so shutdown never waits on it",
        "Run the job in a thread so shutdown never waits on it",
        "Close the socket first, so clients reconnect.",
        "Cache the page so it loads once",
        "It exists\n  because of load.",
        "fix: drop the lock to avoid a deadlock",
        "Add an option to skip checks because they are slow",
    ],
)
def test_reasons_are_kept(text: str) -> None:
    assert states_reason(text)


@pytest.mark.parametrize(
    "text",
    [
        "feat: rem daemon server with lock, stale-socket cleanup, graceful shutdown",
        "Merge pull request #2 from ArnabHira03/m2-daemon",
        "Merge branch 'main' because of conflicts",
        'Revert "Cache pages to avoid load"',
        "Add an option to allow retries",
        "Document how to fix the index",
        "Load libengine.so the first time",
        "Update the parser, the store and so on",
        "So far only Linux is supported",
        "The first version was so slow",
        "Add the because_of field",
        "Use a list instead of a set",
        "Supported since 2.0",
        "The window says so and the other tab still works.",
        "Otherwise it stays unverified.",
        "",
    ],
)
def test_descriptions_are_not_reasons(text: str) -> None:
    assert not states_reason(text)
