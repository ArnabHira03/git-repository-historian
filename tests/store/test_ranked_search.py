from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.errors import SearchRequestError, ViewClosedError
from git_repository_historian.store.models import CodeSide, PathKey, Search, SearchOrder, Visibility
from tests.conftest import BASE_EPOCH, TestRepo
from tests.store.conftest import Store

EVERY = frozenset(Visibility)


@pytest.fixture
def made(repo: TestRepo) -> dict[str, str]:
    return {
        "first": repo.commit_file("src/retry.py", "def retry_policy():\n    pass\n", "Add retry"),
        "long": repo.commit_file(
            "src/other.py",
            "value = 1\n",
            "Change other values\n\n" + "words about many things " * 30 + "retry",
        ),
        "short": repo.commit_file(
            "src/retry.py", "def retry_policy():\n    return 2\n", "retry retry"
        ),
        "gone": repo.commit_file("src/retry.py", "x = 1\n", "Drop it"),
    }


@pytest.mark.parametrize("text", ["retry", "retry policy", "other", "nothing", "retry OR x"])
@pytest.mark.parametrize("phrase", [False, True])
@pytest.mark.parametrize("prefix", [False, True])
def test_ranked_searches_find_what_the_paged_searches_find(
    store: Store, made: dict[str, str], text: str, phrase: bool, prefix: bool
) -> None:
    search = Search(text, phrase=phrase, prefix=prefix)
    with store.open() as index:
        messages = {
            item.commit for item in index.search_messages(text, phrase=phrase, prefix=prefix).items
        }
        code = {
            side: {
                item.commit
                for item in index.search_code(text, side=side, phrase=phrase, prefix=prefix).items
            }
            for side in CodeSide
        }
        paths = {
            item.commit for item in index.search_paths(text, phrase=phrase, prefix=prefix).items
        }
        with index.read_view() as view:
            assert {item.commit for item in view.matching_messages(search).items} == messages
            for side, expected in code.items():
                found = view.matching_code(search, side).items
                assert {item.commit for item in found} == expected
            keys = frozenset(view.matching_paths(search).items)
        touching = {
            commit
            for key in keys
            for commit in (item.commit for item in index.search_paths(str(key.text)).items)
        }
        assert touching == paths


def test_the_most_relevant_message_is_first(store: Store, made: dict[str, str]) -> None:
    with store.open() as index, index.read_view() as view:
        found = view.matching_messages(Search("retry"))
        assert found.items[0].commit == made["short"]
        assert found.items[-1].commit == made["long"]
        cut = view.matching_messages(Search("retry"), limit=1)
    assert not found.cut
    assert cut.cut
    assert cut.items == found.items[:1]


def test_any_word_finds_either(store: Store, made: dict[str, str]) -> None:
    with store.open() as index, index.read_view() as view:
        both = view.matching_messages(Search("drop values"))
        either = view.matching_messages(Search("drop values", any_word=True))
    assert both.items == ()
    assert {item.commit for item in either.items} == {made["gone"], made["long"]}


def test_code_can_be_read_in_time_order(store: Store, made: dict[str, str]) -> None:
    search = Search("retry_policy", phrase=True)
    with store.open() as index, index.read_view() as view:
        oldest = view.matching_code(search, CodeSide.ADDED, order=SearchOrder.OLDEST).items
        newest = view.matching_code(search, CodeSide.DELETED, order=SearchOrder.NEWEST).items
    assert oldest[0].commit == made["first"]
    assert oldest[0].new_path == PathKey("src/retry.py")
    assert newest[0].commit == made["gone"]


@pytest.mark.parametrize("text", ['retry"', "added : retry", "retry NOT policy", "(retry", "re*"])
def test_search_syntax_has_no_effect(store: Store, made: dict[str, str], text: str) -> None:
    with store.open() as index, index.read_view() as view:
        for any_word in (False, True):
            search = Search(text, any_word=any_word)
            view.matching_messages(search)
            view.matching_code(search, CodeSide.ADDED)
            view.matching_paths(search)
        assert view.matching_messages(Search("retry NOT drop")).items == ()


def test_dates_and_visibility_limit_the_result(
    repo: TestRepo, store: Store, made: dict[str, str]
) -> None:
    repo.git("checkout", "-q", "-b", "side")
    side = repo.commit_file("side.py", "retry_side = 1\n", "retry on the side")
    with store.open():
        pass
    repo.git("checkout", "-q", "main")
    repo.git("branch", "-D", "side")
    first = datetime.fromtimestamp(BASE_EPOCH + 60, UTC)
    search = Search("retry")
    with store.open() as index, index.read_view() as view:
        assert side not in {item.commit for item in view.matching_messages(search).items}
        lost = EVERY - {Visibility.REACHABLE}
        assert [item.commit for item in view.matching_messages(search, visibility=lost).items] == [
            side
        ]
        assert [item.commit for item in view.matching_code(search, visibility=lost).items] == [side]
        early = view.matching_messages(search, until=first).items
        late = view.matching_code(search, since=datetime.fromtimestamp(BASE_EPOCH + 61, UTC)).items
    assert [item.commit for item in early] == [made["first"]]
    assert made["first"] not in {item.commit for item in late}


def test_loading_and_shortened_ids(store: Store, made: dict[str, str]) -> None:
    with store.open() as index:
        expected = index.commits([made["short"], made["first"]]).commits
        with index.read_view() as view:
            missing = "f" * 40
            assert view.load_commits([made["short"], missing, made["first"]]) == expected
            for size in (7, 8, 13, 40):
                found = view.commits_starting(made["first"][:size]).items
                assert [item.commit for item in found] == [made["first"]]
            assert view.commits_starting("0" * 40).items == ()
            for wrong in ("abc123", "ABCDEF1", "zzzzzzz", "a" * 65, ""):
                with pytest.raises(SearchRequestError):
                    view.commits_starting(wrong)


CALLS: tuple[Callable[[ReadView], object], ...] = (
    lambda view: view.matching_messages(Search("retry")),
    lambda view: view.matching_code(Search("retry")),
    lambda view: view.matching_paths(Search("retry")),
    lambda view: view.load_commits(["a" * 40]),
    lambda view: view.commits_starting("a" * 7),
)


@pytest.mark.parametrize("call", CALLS)
def test_a_closed_view_refuses(
    store: Store, made: dict[str, str], call: Callable[[ReadView], object]
) -> None:
    with store.open() as index:
        with index.read_view() as view:
            call(view)
        with pytest.raises(ViewClosedError):
            call(view)


def test_empty_searches_and_limits_are_refused(store: Store, made: dict[str, str]) -> None:
    with store.open() as index, index.read_view() as view:
        for search in (Search(""), Search("..."), Search("...", any_word=True)):
            with pytest.raises(SearchRequestError):
                view.matching_messages(search)
        with pytest.raises(SearchRequestError):
            view.matching_messages(Search("retry"), limit=0)
