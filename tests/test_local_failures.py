from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from git_repository_historian.models import LimitKind, ObjectFormat, ObjectType
from git_repository_historian.reader._failures import classify_failure, run_checked
from git_repository_historian.reader._objects import BatchParser, read_objects
from git_repository_historian.reader.errors import (
    DamagedObjectError,
    GitFailureError,
    LimitReachedError,
    MissingObjectError,
    ParseError,
    RepositoryError,
)
from git_repository_historian.reader.git import ObjectKind, cmd_cat_file_object
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import TestRepo

MISSING = "1" * 40


def classify(reader: LocalGitReader, stderr: bytes, needed: tuple[str, ...] = ()) -> Exception:
    return classify_failure(
        reader._context.runner,
        operation="test",
        returncode=128,
        stderr=stderr,
        fmt=ObjectFormat.SHA1,
        needed=needed,
    )


def test_classification_order(repo: TestRepo) -> None:
    commit = repo.commit_file("a.txt", "a\n")
    reader = LocalGitReader(repo.path)
    memory = classify(reader, b"fatal: Out of memory, malloc failed", (MISSING,))
    assert isinstance(memory, LimitReachedError)
    assert memory.kind is LimitKind.GIT_MEMORY
    damaged = classify(reader, b"error: inflate: data stream error", (MISSING,))
    assert isinstance(damaged, DamagedObjectError)
    missing = classify(reader, b"fatal: something", (commit, MISSING))
    assert isinstance(missing, MissingObjectError)
    assert missing.object_id == MISSING
    other = classify(reader, b"fatal: something", (commit,))
    assert isinstance(other, GitFailureError)
    assert "something" not in str(other)


def test_classification_repository_gone(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "a\n")
    reader = LocalGitReader(repo.path)
    shutil.rmtree(repo.path / ".git")
    error = classify(reader, b"error: inflate", (MISSING,))
    assert isinstance(error, RepositoryError)


def test_run_checked_classifies(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "a\n")
    reader = LocalGitReader(repo.path)
    runner = reader._context.runner
    with pytest.raises(MissingObjectError):
        run_checked(
            runner,
            cmd_cat_file_object(ObjectKind.COMMIT, MISSING),
            operation="test",
            fmt=ObjectFormat.SHA1,
            needed=(MISSING,),
        )


def test_read_objects_keeps_prefix(repo: TestRepo) -> None:
    commit = repo.commit_file("a.txt", "x" * 1000)
    blob = repo.rev("HEAD:a.txt")
    reader = LocalGitReader(repo.path)
    found = read_objects(
        reader._context.runner, [blob, commit, MISSING], ObjectFormat.SHA1, keep=10, operation="t"
    )
    assert found[blob].type is ObjectType.BLOB
    assert found[blob].size == 1000
    assert found[blob].data == b"x" * 10
    assert not found[blob].complete
    assert found[commit].type is ObjectType.COMMIT
    assert not found[MISSING].present


def test_batch_parser_handles_split_chunks() -> None:
    oid = "a" * 40
    stream = f"{oid} blob 3\0".encode() + b"abc\0" + f"{MISSING} missing\0".encode()
    parser = BatchParser(ObjectFormat.SHA1, 100, "t")
    for index in range(len(stream)):
        parser.feed(stream[index : index + 1])
    parser.finish()
    assert [o.object_id for o in parser.objects] == [oid, MISSING]
    assert parser.objects[0].data == b"abc"
    broken = BatchParser(ObjectFormat.SHA1, 100, "t")
    with pytest.raises(ParseError):
        broken.feed(f"{oid} blob 3\0abcX".encode())
    truncated = BatchParser(ObjectFormat.SHA1, 100, "t")
    truncated.feed(f"{oid} blob 3\0ab".encode())
    with pytest.raises(ParseError):
        truncated.finish()


def test_classification_reads_ids_from_stderr(repo: TestRepo) -> None:
    repo.commit_file("a.txt", "a\n")
    reader = LocalGitReader(repo.path)
    missing = classify(reader, f"fatal: unable to read tree ({MISSING})".encode())
    assert isinstance(missing, MissingObjectError)
    assert missing.object_id == MISSING


def test_classification_finds_missing_commit_tree(repo: TestRepo, tmp_path: Path) -> None:
    repo.commit_file("a.txt", "a\n")
    head = repo.commit_file("a.txt", "b\n")
    repo.git("config", "uploadpack.allowFilter", "true")
    destination = tmp_path / "treeless"
    repo.git_bytes(
        "clone", "-q", "--no-checkout", "--filter=tree:0", f"file://{repo.path}", str(destination)
    )
    tree = repo.git("rev-parse", f"{head}^{{tree}}")
    reader = LocalGitReader(destination)
    missing = classify(reader, b"fatal: not a tree object", (head,))
    assert isinstance(missing, MissingObjectError)
    assert missing.object_id == tree
