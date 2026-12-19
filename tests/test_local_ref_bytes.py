from __future__ import annotations

from git_repository_historian.models import RefChangeKind, RefKind, RefPosition
from git_repository_historian.reader.local import LocalGitReader
from tests.conftest import TestRepo

FIRST = b"refs/heads/caf\xe9"
SECOND = b"refs/heads/caf\xea"


def set_ref(repo: TestRepo, name: bytes, commit: str) -> None:
    repo.git_bytes("update-ref", name.decode("utf-8", "surrogateescape"), commit)


def positions(reader: LocalGitReader) -> dict[bytes, RefPosition]:
    return {ref.name_bytes: ref for ref in reader.snapshot().refs if ref.kind is RefKind.BRANCH}


def test_undecodable_names_keep_their_bytes(repo: TestRepo) -> None:
    commit = repo.commit_file("a", "a\n")
    set_ref(repo, FIRST, commit)
    set_ref(repo, SECOND, commit)
    reader = LocalGitReader(repo.path)
    found = positions(reader)
    assert set(found) == {FIRST, SECOND, b"refs/heads/main"}
    assert found[FIRST].name == found[SECOND].name
    assert found[FIRST].name_raw == FIRST
    assert found[b"refs/heads/main"].name_raw is None
    refs = reader.refs(reader.snapshot()).refs
    assert {ref.name_bytes for ref in refs} == {*found, b"HEAD"}


def test_valid_unicode_name_needs_no_extra_bytes(repo: TestRepo) -> None:
    name = "refs/heads/café"
    set_ref(repo, name.encode(), repo.commit_file("a", "a\n"))
    position = positions(LocalGitReader(repo.path))[name.encode()]
    assert position.name == name
    assert position.name_raw is None


def test_changes_to_lookalike_names_stay_separate(repo: TestRepo) -> None:
    old = repo.commit_file("a", "a\n")
    set_ref(repo, FIRST, old)
    set_ref(repo, SECOND, old)
    reader = LocalGitReader(repo.path)
    since = reader.snapshot()
    new = repo.commit_file("a", "b\n")
    set_ref(repo, FIRST, new)
    repo.git_bytes("update-ref", "-d", SECOND.decode("utf-8", "surrogateescape"))
    changes = {
        change.name_bytes: change.change
        for change in reader.ref_changes(since, reader.snapshot()).changes
    }
    assert changes == {
        FIRST: RefChangeKind.MOVED,
        SECOND: RefChangeKind.DELETED,
        b"refs/heads/main": RefChangeKind.MOVED,
    }


def test_head_on_an_undecodable_branch(repo: TestRepo) -> None:
    (repo.path / ".git" / "HEAD").write_bytes(b"ref: " + FIRST + b"\n")
    reader = LocalGitReader(repo.path)
    empty = reader.snapshot()
    assert empty.head.sha is None
    assert empty.head.symbolic_target_raw == FIRST
    repo.commit_file("a", "a\n")
    snapshot = reader.snapshot()
    assert snapshot.head.symbolic_target_raw == FIRST
    assert snapshot.refs[0].symbolic_target_raw == FIRST
    assert reader.refs(snapshot).refs[0].symbolic_target_raw == FIRST
    set_ref(repo, SECOND, repo.rev())
    (repo.path / ".git" / "HEAD").write_bytes(b"ref: " + SECOND + b"\n")
    assert reader.ref_changes(snapshot, reader.snapshot()).head_change is not None
