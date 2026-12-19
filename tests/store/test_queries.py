from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest

from git_repository_historian.redaction.models import IdentifierType
from git_repository_historian.store.errors import SearchRequestError
from git_repository_historian.store.models import CodeSide
from git_repository_historian.store.queries import HistoryIndex
from tests.conftest import BASE_EPOCH, TestRepo
from tests.redaction.test_wrapper import token
from tests.store.conftest import Store, all_commits
from tests.test_local_patches import varied


def found_code(index: HistoryIndex, text: str, **options: object) -> list[str]:
    return [match.commit for match in index.search_code(text, **options).items]  # type: ignore[arg-type]


def test_search_sides_and_words(repo: TestRepo, store: Store) -> None:
    first = repo.commit_file("a.py", "retry_count = 1\nretryLimit = 2\n")
    second = repo.commit_file("a.py", "retryLimit = 2\n")
    with store.open() as index:
        assert found_code(index, "retry") == [second, first]
        assert found_code(index, "retry", side=CodeSide.ADDED) == [first]
        assert found_code(index, "retry", side=CodeSide.DELETED) == [second]
        assert found_code(index, "retrylimit") == [first]
        assert found_code(index, "retryL") == []
        assert found_code(index, "retryL", prefix=True) == [first]
        assert found_code(index, "count retry") == [second, first]
        assert found_code(index, "count retry", phrase=True) == []
        assert found_code(index, "retry count", phrase=True) == [second, first]


@pytest.mark.parametrize(
    "text",
    ['a"b', "a OR b", "NOT a", "added : a", "a*", "(a", "a NEAR b", "{added}: a", "^a", "a' --"],
)
def test_search_syntax_is_plain_text(repo: TestRepo, store: Store, text: str) -> None:
    repo.commit_file("x", "a\n", "a")
    with store.open() as index:
        for search in (index.search_code, index.search_messages, index.search_paths):
            page = search(text)  # type: ignore[operator]
            words = set(re.findall(r"[a-z]+", text.lower()))
            assert bool(page.items) is (words == {"a"} and search != index.search_paths)
        assert not index.find_commits(person=text).items
        assert not index.find_commits(path=text).items


@pytest.mark.parametrize("text", ["", "  ", "->", '"', "\0", "x" * 10_001])
def test_unusable_text_is_refused(repo: TestRepo, store: Store, text: str) -> None:
    repo.commit_file("x", "a\n")
    with store.open() as index, pytest.raises(SearchRequestError):
        index.search_code(text)


def test_search_matches_a_direct_scan(repo: TestRepo, store: Store) -> None:
    varied(repo, 30)
    log = repo.git_bytes("log", "--format=%x01%H", "-p", "-M", "--root")
    expected: dict[str, set[str]] = {}
    for part in log.decode("utf-8", "replace").split("\x01")[1:]:
        sha, _, body = part.partition("\n")
        for line in body.split("\n"):
            if line.startswith("+") and not line.startswith("+++"):
                for word in re.findall(r"[a-z0-9]+", line.lower()):
                    expected.setdefault(word, set()).add(sha)
    with store.open() as index:
        for word in ("step", "tail", "no", "odd", "raw", "newline", "7", "12"):
            assert set(found_code(index, word, side=CodeSide.ADDED)) == expected.get(word, set())


def test_paging_covers_everything_once(repo: TestRepo, store: Store) -> None:
    for number in range(7):
        repo.write(f"same/{number}.txt", f"common {number}\n")
        repo.write(f"same/again{number}.txt", f"common {number}\n")
        repo.commit(f"common {number}")
    with store.open() as index:
        for search in (index.search_code, index.search_messages, index.search_paths):
            text = "same" if search == index.search_paths else "common"
            whole = search(text)  # type: ignore[operator]
            assert whole.following is None
            items: list[object] = []
            page = search(text, limit=3)  # type: ignore[operator]
            while True:
                items += page.items
                if page.following is None:
                    break
                page = search(text, limit=3, after=page.following)  # type: ignore[operator]
            assert items == list(whole.items)
        assert len(index.search_paths("same").items) == 14


def test_commits_by_date_person_and_path(repo: TestRepo, store: Store) -> None:
    first = repo.commit_file("src/a.txt", "a\n")
    repo.env |= {"GIT_AUTHOR_NAME": "Ünal Person", "GIT_AUTHOR_EMAIL": "u@example.com"}
    second = repo.commit_file("src2/a.txt", "a\n")
    repo.git("mv", "src/a.txt", "moved.txt")
    third = repo.commit("move")
    start = datetime.fromtimestamp(BASE_EPOCH, UTC)
    with store.open() as index:

        def found(**options: object) -> list[str]:
            page = index.find_commits(**options)  # type: ignore[arg-type]
            return [item.commit.sha for item in page.items]

        assert found() == [third, second, first]
        assert found(since=start + timedelta(seconds=120)) == [third, second]
        assert found(until=start + timedelta(seconds=120)) == [second, first]
        assert found(person="ünal") == found(person="U@EXAMPLE") == [third, second]
        assert found(person="%") == []
        assert found(path="src") == found(path="src/") == [third, first]
        assert found(path="moved.txt") == [third]
        assert found(path="src/a.txt", person="ünal") == [third]
        for bad in ({"since": datetime(2024, 1, 1)}, {"path": "/"}, {"person": ""}, {"limit": 0}):
            with pytest.raises(SearchRequestError):
                found(**bad)


def test_hidden_path_is_found_by_its_fingerprint(repo: TestRepo, store: Store) -> None:
    name = token("P")
    sha = repo.commit_file(f"{name}.txt", "a\n")
    repo.commit_file("plain.txt", "b\n")
    with store.open() as index:
        [change] = all_commits(index)[sha].commit.changes
        assert change.new_path is not None and change.new_path.hidden
        assert change.new_path.identifier is IdentifierType.PATH
        page = index.find_commits(path=change.new_path)
        assert [item.commit.sha for item in page.items] == [sha]
        assert not index.find_commits(path=f"{name}.txt").items
        assert not index.search_paths("redacted").items
        assert not index.search_paths(name).items


def test_relatives_lookups_and_refs(repo: TestRepo, store: Store) -> None:
    root = repo.commit_file("a", "a\n")
    repo.git("checkout", "-q", "-b", "side")
    side = repo.commit_file("b", "b\n")
    repo.git("checkout", "-q", "main")
    main = repo.commit_file("c", "c\n")
    merge = repo.merge("side")
    repo.git("tag", "-a", "v1", "-m", "release")
    absent = "1" * 40
    with store.open() as index:
        assert index.relatives(root).children == (main, side)
        assert index.relatives(merge).parents == (main, side)
        assert not index.relatives(absent).stored
        looked_up = index.commits([main, absent, root])
        assert [item.commit.sha for item in looked_up.commits] == [main, root]
        assert looked_up.missing == (absent,)
        refs = {ref.name.text: ref for ref in index.refs().refs}
        assert refs["refs/tags/v1"].peeled_commit == merge
        assert refs["refs/tags/v1"].tag_message is not None
        assert index.state().coverage.not_fully_searched == 1
        with pytest.raises(SearchRequestError):
            index.commits(["HEAD"])
