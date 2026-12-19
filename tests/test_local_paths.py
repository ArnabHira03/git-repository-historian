from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from git_repository_historian.models import LimitKind
from git_repository_historian.reader._paths import parse_paths
from git_repository_historian.reader.errors import (
    LimitReachedError,
    MissingObjectError,
    ParseError,
    RepositoryChangedError,
    RequestError,
)
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import TestRepo

SHA = "a" * 40


def test_lists_files_links_and_submodules_but_not_folders(repo: TestRepo) -> None:
    first = repo.commit_file("dir/sub/file.txt", "one\n")
    os.symlink("dir/sub/file.txt", repo.path / "link")
    repo.git("add", "-A")
    repo.git("update-index", "--add", "--cacheinfo", f"160000,{first},module")
    second = repo.commit("two", all_files=False)
    reader = LocalGitReader(repo.path)
    result = reader.paths_at(reader.snapshot(), second)
    assert result.commit == second
    assert result.parents == (first,)
    assert result.paths == (b"dir/sub/file.txt", b"link", b"module")


def test_deleted_path_is_found_in_the_parent(repo: TestRepo) -> None:
    repo.commit_file("gone.txt", "x\n")
    repo.git("rm", "-q", "gone.txt")
    deletion = repo.commit("delete")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    result = reader.paths_at(snapshot, deletion)
    assert result.paths == ()
    assert reader.paths_at(snapshot, result.parents[0]).paths == (b"gone.txt",)


def test_merge_and_root_parents(repo: TestRepo) -> None:
    root = repo.commit_file("a", "a\n")
    repo.git("checkout", "-q", "-b", "side")
    side = repo.commit_file("b", "b\n")
    repo.git("checkout", "-q", "main")
    main = repo.commit_file("c", "c\n")
    merge = repo.merge("side")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    assert reader.paths_at(snapshot, merge).parents == (main, side)
    assert reader.paths_at(snapshot, root).parents == ()


def test_unusual_names_are_exact_bytes(repo: TestRepo) -> None:
    names = [b"caf\xe9", b"caf\xea", b"new\nline", b'tab\tquote"', b"--all", b":(top)a"]
    for name in names:
        (repo.path / os.fsdecode(name)).write_bytes(b"x\n")
    commit = repo.commit("names")
    reader = LocalGitReader(repo.path)
    assert sorted(reader.paths_at(reader.snapshot(), commit).paths) == sorted(names)


def test_sha256_and_bare(make_repo: Callable[..., TestRepo], tmp_path: Path) -> None:
    source = make_repo("source", object_format="sha256")
    commit = source.commit_file("a/b", "x\n")
    source.git("clone", "-q", "--bare", str(source.path), str(tmp_path / "bare"))
    reader = LocalGitReader(tmp_path / "bare")
    assert reader.paths_at(reader.snapshot(), commit).paths == (b"a/b",)


def test_limits(repo: TestRepo) -> None:
    for name in ("a", "b", "c"):
        repo.write(name, "x\n")
    commit = repo.commit("three")
    exact = LocalGitReader(repo.path, limits=Limits(paths_per_commit=3))
    assert len(exact.paths_at(exact.snapshot(), commit).paths) == 3
    small = LocalGitReader(repo.path, limits=Limits(paths_per_commit=2))
    with pytest.raises(LimitReachedError) as caught:
        small.paths_at(small.snapshot(), commit)
    assert caught.value.kind is LimitKind.COMMIT_PATHS
    assert caught.value.object_id == commit


def test_missing_folder_and_commit(repo: TestRepo) -> None:
    repo.commit_file("dir/a", "x\n")
    tree = repo.rev("HEAD:dir")
    (repo.path / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    with pytest.raises(MissingObjectError) as caught:
        reader.paths_at(snapshot, "HEAD")
    assert caught.value.object_id == tree
    with pytest.raises(RequestError):
        reader.paths_at(snapshot, "f" * 40)


@pytest.mark.parametrize("revision", ["--all", "", "HEAD:dir", "nothing"])
def test_bad_revisions(repo: TestRepo, revision: str) -> None:
    repo.commit_file("a", "x\n")
    reader = LocalGitReader(repo.path)
    with pytest.raises(RequestError):
        reader.paths_at(reader.snapshot(), revision)


def test_changed_shallow_boundary_is_refused(repo: TestRepo) -> None:
    commit = repo.commit_file("a", "x\n")
    reader = LocalGitReader(repo.path)
    snapshot = reader.snapshot()
    (repo.path / ".git" / "shallow").write_text(f"{commit}\n")
    with pytest.raises(RepositoryChangedError):
        reader.paths_at(snapshot, commit)


@pytest.mark.parametrize("output", [b"a", b"a\0b", b"\0", b"a\0\0b\0"])
def test_unexpected_listing_is_refused(output: bytes) -> None:
    with pytest.raises(ParseError):
        parse_paths(output, SHA, 10)
