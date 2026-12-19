from __future__ import annotations

import os
from collections.abc import Callable

import pytest

from git_repository_historian.models import Completeness, LimitKind
from git_repository_historian.reader.errors import (
    LimitReachedError,
    MissingObjectError,
    RequestError,
)
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import TestRepo


def drop_object(repo: TestRepo, oid: str) -> None:
    (repo.path / ".git" / "objects" / oid[:2] / oid[2:]).unlink()


@pytest.fixture
def history(repo: TestRepo) -> TestRepo:
    repo.write("text.txt", "first\n")
    repo.write("bin.dat", bytes(range(256)) + b"\0\0\xff")
    repo.write("dir/sub/nested.txt", "deep\n")
    repo.commit("one")
    repo.git("tag", "v1")
    repo.commit_file("text.txt", "second\n")
    return repo


def test_text_and_binary_exact_bytes(history: TestRepo) -> None:
    reader = LocalGitReader(history.path)
    snapshot = reader.snapshot()
    text = reader.file_at(snapshot, "text.txt", "main")
    assert text.data == b"second\n"
    assert text.size == 7
    assert text.commit == history.rev()
    assert text.object_id == history.rev("HEAD:text.txt")
    assert text.path.raw == b"text.txt"
    assert text.certainty.completeness is Completeness.COMPLETE
    binary = reader.file_at(snapshot, b"bin.dat", "HEAD")
    assert binary.data == bytes(range(256)) + b"\0\0\xff"
    assert binary.size == 259


def test_nested_path(history: TestRepo) -> None:
    reader = LocalGitReader(history.path)
    result = reader.file_at(reader.snapshot(), "dir/sub/nested.txt", "main")
    assert result.data == b"deep\n"
    assert result.path.text == "dir/sub/nested.txt"


@pytest.mark.parametrize("kind", ["tag", "parent", "full", "short"])
def test_revision_forms(history: TestRepo, kind: str) -> None:
    first = history.rev("v1")
    revision = {"tag": "v1", "parent": "main~1", "full": first, "short": first[:10]}[kind]
    reader = LocalGitReader(history.path)
    result = reader.file_at(reader.snapshot(), "text.txt", revision)
    assert result.data == b"first\n"
    assert result.commit == first


def test_branch_moved_after_snapshot(history: TestRepo) -> None:
    reader = LocalGitReader(history.path)
    snapshot = reader.snapshot()
    history.commit_file("text.txt", "third\n")
    result = reader.file_at(snapshot, "text.txt", "main")
    assert result.data == b"second\n"


@pytest.mark.parametrize("path", ["missing.txt", "text.txt/inner", "dir/sub/other"])
def test_path_absent(history: TestRepo, path: str) -> None:
    reader = LocalGitReader(history.path)
    with pytest.raises(RequestError, match="not in this commit"):
        reader.file_at(reader.snapshot(), path, "main")


@pytest.mark.parametrize("path", ["dir", "dir/sub"])
def test_folder_refused(history: TestRepo, path: str) -> None:
    reader = LocalGitReader(history.path)
    with pytest.raises(RequestError, match="folder"):
        reader.file_at(reader.snapshot(), path, "main")


def test_submodule_refused(history: TestRepo) -> None:
    target = history.rev()
    history.git("update-index", "--add", "--cacheinfo", f"160000,{target},sub")
    history.commit("gitlink", all_files=False)
    reader = LocalGitReader(history.path)
    with pytest.raises(RequestError, match="submodule"):
        reader.file_at(reader.snapshot(), "sub", "main")


def test_symlink_returns_link_text(history: TestRepo) -> None:
    os.symlink("dir/sub/nested.txt", history.path / "link")
    history.commit("link")
    reader = LocalGitReader(history.path)
    result = reader.file_at(reader.snapshot(), "link", "main")
    assert result.data == b"dir/sub/nested.txt"


def test_file_over_content_limit(history: TestRepo) -> None:
    history.commit_file("big.txt", "x" * 100)
    reader = LocalGitReader(history.path, limits=Limits(content_file_bytes=50))
    blob = history.rev("HEAD:big.txt")
    with pytest.raises(LimitReachedError) as caught:
        reader.file_at(reader.snapshot(), "big.txt", "main")
    assert caught.value.kind is LimitKind.CONTENT_FILE_SIZE
    assert caught.value.limit is not None
    assert caught.value.limit.value == 50
    assert caught.value.limit.affected == f"blob {blob}"
    assert reader.file_at(reader.snapshot(), "text.txt", "main").data == b"second\n"


def test_missing_blob(history: TestRepo) -> None:
    blob = history.rev("HEAD:text.txt")
    drop_object(history, blob)
    reader = LocalGitReader(history.path)
    with pytest.raises(MissingObjectError) as caught:
        reader.file_at(reader.snapshot(), "text.txt", "main")
    assert caught.value.object_id == blob


def test_missing_nested_tree(history: TestRepo) -> None:
    tree = history.rev("HEAD:dir/sub")
    drop_object(history, tree)
    reader = LocalGitReader(history.path)
    with pytest.raises(MissingObjectError) as caught:
        reader.file_at(reader.snapshot(), "dir/sub/nested.txt", "main")
    assert caught.value.object_id == tree


def test_non_utf8_name(repo: TestRepo) -> None:
    name = b"caf\xe9.txt"
    (repo.path / os.fsdecode(name)).write_bytes(b"bytes name\n")
    repo.commit("latin1")
    reader = LocalGitReader(repo.path)
    result = reader.file_at(reader.snapshot(), name, "main")
    assert result.data == b"bytes name\n"
    assert result.path.raw == name
    assert result.path.altered


@pytest.mark.parametrize("path", ["/abs", "../x", "", "a/../b", "./a", b"/abs"])
def test_bad_paths(history: TestRepo, path: str | bytes) -> None:
    reader = LocalGitReader(history.path)
    with pytest.raises(RequestError):
        reader.file_at(reader.snapshot(), path, "main")


def test_sha256_repo(make_repo: Callable[..., TestRepo]) -> None:
    repo = make_repo("sha256", object_format="sha256")
    repo.commit_file("dir/a.txt", "one\n")
    repo.commit_file("dir/a.txt", "two\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    result = reader.file_at(snapshot, "dir/a.txt", "main~1")
    assert result.data == b"one\n"
    assert len(result.object_id) == 64
    assert len(result.commit) == 64
    blob = repo.rev("HEAD:dir/a.txt")
    drop_object(repo, blob)
    with pytest.raises(MissingObjectError):
        reader.file_at(snapshot, "dir/a.txt", "main")
