from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from git_repository_historian.models import (
    ChangeKind,
    Completeness,
    LimitKind,
    LimitRecord,
    PatchResult,
)
from git_repository_historian.reader.errors import BusyError, FailureClass
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import LocalGitReader
from git_repository_historian.redaction.errors import RedactedReadError
from git_repository_historian.redaction.models import (
    MARKER,
    LookupFailure,
    LookupFailureReason,
    RedactedPatchResult,
    RedactedSnapshot,
    SafeName,
    WithholdReason,
)
from git_repository_historian.redaction.policy import RedactionLimits
from git_repository_historian.redaction.wrapper import RedactingReader
from tests.conftest import TestRepo
from tests.redaction.keys import pem
from tests.redaction.test_wrapper import Open, assert_redacted, assert_silent, read, token


def patched(reader: RedactingReader, revision: str = "HEAD", **options: Any) -> RedactedPatchResult:
    result = reader.patch(reader.snapshot(), revision, **options)
    assert isinstance(result, RedactedPatchResult)
    return result


def failed(reader: RedactingReader, revision: str = "HEAD", **options: Any) -> LookupFailure:
    result = reader.patch(reader.snapshot(), revision, **options)
    assert isinstance(result, LookupFailure)
    return result


def texts(result: RedactedPatchResult) -> list[str]:
    return [
        line.content.text for file in result.files for hunk in file.hunks for line in hunk.lines
    ]


def shape(result: PatchResult | RedactedPatchResult) -> list[object]:
    return [
        (
            file.change.kind,
            file.change.new_object,
            file.binary,
            [
                (
                    hunk.old_start,
                    hunk.old_count,
                    hunk.new_start,
                    hunk.new_count,
                    [(line.kind, line.old_number, line.new_number) for line in hunk.lines],
                )
                for hunk in file.hunks
            ],
        )
        for file in result.files
    ]


def hidden_path(reader: RedactingReader, revision: str) -> SafeName:
    with reader.commits(reader.snapshot()) as stream:
        commit = next(commit for commit in stream if commit.sha == revision)
    change = commit.changes[0]
    path = change.new_path or change.old_path
    assert path is not None and path.hidden
    return path


def test_secrets_in_every_patch_field(repo: TestRepo, opened: Open) -> None:
    old, new, section, line = (token(letter) for letter in "ONSL")
    body = "".join(f"  line {number}\n" for number in range(12))
    repo.commit_file(f"{old}.py", f"def f(x='{section}'):\n{body}")
    repo.git("mv", f"{old}.py", f"{new}.py")
    repo.write(f"{new}.py", f"def f(x='{section}'):\n{body}  key = '{line}'\n")
    repo.write("key.txt", f"intro\n{pem('RSA PRIVATE KEY')}\nend\n")
    repo.write(".env", "PORT=8080\n")
    repo.write("id_rsa", "anything\n")
    commit = repo.commit("change")
    result = patched(opened(), commit)
    assert_redacted(result, old, new, section, line, "PRIVATE KEY", "8080", "anything")
    source = LocalGitReader(repo.path)
    assert shape(result) == shape(source.patch(source.snapshot(), commit))
    renamed = next(file for file in result.files if file.change.kind is ChangeKind.RENAMED)
    assert MARKER in renamed.hunks[0].section.text
    assert renamed.hunks[0].lines[-1].content.text == f"  key = '{MARKER}'"
    assert renamed.hunks[0].lines[-1].content.removals[0].field == "line"
    shown = texts(result)
    assert f"PORT={MARKER}" in shown
    assert "intro" in shown and "end" in shown
    withheld = {hunk.lines[0].content.withheld for file in result.files for hunk in file.hunks}
    assert WithholdReason.KEY_FILE in withheld
    assert result.commit == commit
    assert result.certainty.completeness is Completeness.COMPLETE


def test_harmless_patch_is_unchanged(repo: TestRepo, opened: Open) -> None:
    repo.commit_file("a.py", "one\ntwo\n")
    repo.write("b.bin", b"\0\1\2")
    repo.commit_file("a.py", "one\nthree")
    source = LocalGitReader(repo.path)
    expected = source.patch(source.snapshot(), "HEAD")
    result = patched(opened())
    assert shape(result) == shape(expected)
    assert texts(result) == [
        line.content.decode()
        for file in expected.files
        for hunk in file.hunks
        for line in hunk.lines
    ]
    assert (result.commit, result.parent, result.parent_number) == (
        expected.commit,
        expected.parent,
        expected.parent_number,
    )


def test_paths_and_parents(repo: TestRepo, opened: Open) -> None:
    repo.commit_file("a", "a\n")
    repo.git("checkout", "-q", "-b", "side")
    repo.commit_file("b", "b\n")
    repo.git("checkout", "-q", "main")
    repo.commit_file("dir/c", "c\n")
    merge = repo.merge("side")
    reader = opened()

    def changed(**options: Any) -> list[str]:
        files = patched(reader, merge, **options).files
        return [file.change.new_path.text for file in files if file.change.new_path]

    assert changed() == ["b"]
    assert changed(parent=2) == ["dir/c"]
    assert changed(parent=2, paths=["dir"]) == ["dir/c"]
    assert changed(paths=[]) == []
    assert changed(paths=["dir/c"]) == []
    assert patched(reader, "side").commit == repo.rev("side")


def test_hidden_path_is_found_in_the_commit_and_its_parent(repo: TestRepo, opened: Open) -> None:
    secret = token("A")
    repo.write("other", "x\n")
    added = repo.commit_file(f"dir/{secret}.txt", "one\n")
    repo.git("rm", "-q", f"dir/{secret}.txt")
    repo.write("other", "y\n")
    deleted = repo.commit("delete")
    before = opened()
    path = hidden_path(before, added)
    after = opened(repository_id=before.repository_id)
    for commit, kind in ((added, ChangeKind.ADDED), (deleted, ChangeKind.DELETED)):
        result = patched(after, commit, paths=[path])
        assert [file.change.kind for file in result.files] == [kind]
        assert texts(result) == ["one"]
        assert_redacted(result, secret)
    both = patched(after, deleted, paths=[path, "other"])
    assert len(both.files) == 2


def test_hidden_path_from_the_second_parent(repo: TestRepo, opened: Open) -> None:
    secret = token("A")
    repo.commit_file("a", "a\n")
    repo.git("checkout", "-q", "-b", "side")
    added = repo.commit_file(secret, "b\n")
    repo.git("checkout", "-q", "main")
    repo.commit_file("c", "c\n")
    repo.git("merge", "-q", "--no-commit", "--no-ff", "side")
    repo.git("rm", "-q", "-f", secret)
    merge = repo.commit("merge without the file")
    reader = opened()
    path = hidden_path(reader, added)
    assert patched(reader, merge, paths=[path]).files == ()
    result = patched(reader, merge, parent=2, paths=[path])
    assert [file.change.kind for file in result.files] == [ChangeKind.DELETED]


def test_undecodable_paths_are_found_by_fingerprint(repo: TestRepo, opened: Open) -> None:
    for number, name in enumerate((b"caf\xe9", b"caf\xea")):
        (repo.path / os.fsdecode(name)).write_bytes(f"{number}\n".encode())
    repo.commit("names")
    reader = opened()
    files = patched(reader).files
    paths = [file.change.new_path for file in files]
    assert [path and path.text for path in paths] == ["caf\ufffd", "caf\ufffd"]
    for path, file in zip(paths, files, strict=True):
        assert path is not None and not path.hidden
        found = patched(reader, paths=[path])
        assert [item.change.new_path for item in found.files] == [path]
        assert texts(found) == [line.content.text for line in file.hunks[0].lines]


def test_path_without_a_match(repo: TestRepo, opened: Open) -> None:
    added = repo.commit_file(token("A"), "a\n")
    reader = opened()
    path = hidden_path(reader, added)
    repo.git("rm", "-q", token("A"))
    repo.commit_file("b", "b\n")
    last = repo.commit_file("b", "c\n")
    result = failed(reader, last, paths=["b", path])
    assert result.reason is LookupFailureReason.NO_MATCH
    assert result.names == (path,)
    assert result.object_id == last
    assert_redacted(result, token("A"))
    other = opened()
    assert failed(other, added, paths=[path]).reason is LookupFailureReason.NO_MATCH


def test_missing_commit(repo: TestRepo, opened: Open) -> None:
    added = repo.commit_file(token("A"), "a\n")
    reader = opened()
    path = hidden_path(reader, added)
    result = failed(reader, "f" * 40, paths=[path])
    assert (result.reason, result.object_id) == (LookupFailureReason.COMMIT_MISSING, "f" * 40)
    for revision in ("f" * 40, "nothing"):
        with pytest.raises(RedactedReadError) as caught:
            reader.patch(reader.snapshot(), revision)
        assert caught.value.failure_class is FailureClass.REQUEST
    with pytest.raises(RedactedReadError):
        reader.patch(reader.snapshot(), "nothing", paths=[path])
    snapshot = reader.snapshot()
    repo.git("branch", "-q", "lost")
    (repo.path / ".git" / "refs" / "heads" / "lost").write_text("e" * 40 + "\n")
    lost = reader.patch(reader.snapshot(), "lost", paths=[path])
    assert isinstance(lost, LookupFailure)
    assert (lost.reason, lost.object_id) == (LookupFailureReason.COMMIT_MISSING, "e" * 40)
    assert isinstance(reader.patch(snapshot, added, paths=[path]), RedactedPatchResult)


def test_missing_parent_in_a_shallow_clone(repo: TestRepo, tmp_path: Path, opened: Open) -> None:
    added = repo.commit_file(token("A"), "a\n")
    path = hidden_path(opened(), added)
    repo.git("rm", "-q", token("A"))
    repo.commit("delete")
    shallow = tmp_path / "shallow"
    repo.git("clone", "-q", "--depth", "1", f"file://{repo.path}", str(shallow))
    reader = RedactingReader(shallow, key_folder=tmp_path / "keys")
    result = failed(reader, paths=[path])
    assert result.reason in {LookupFailureReason.COMMIT_MISSING, LookupFailureReason.NO_MATCH}
    assert result.names == (path,)


def test_missing_folder_data(repo: TestRepo, opened: Open) -> None:
    added = repo.commit_file(f"dir/{token('A')}", "a\n")
    reader = opened()
    path = hidden_path(reader, added)
    tree = repo.rev("HEAD:dir")
    (repo.path / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
    result = failed(reader, added, paths=[path])
    assert (result.reason, result.object_id) == (LookupFailureReason.FOLDER_DATA_MISSING, tree)


def test_missing_folder_data_in_the_parent_is_not_called_no_match(
    repo: TestRepo, opened: Open
) -> None:
    added = repo.commit_file(f"dir/{token('A')}", "a\n")
    tree = repo.rev("HEAD:dir")
    reader = opened()
    path = hidden_path(reader, added)
    repo.git("rm", "-q", f"dir/{token('A')}")
    repo.commit_file("b", "b\n")
    (repo.path / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
    result = failed(reader, paths=[path])
    assert (result.reason, result.object_id) == (LookupFailureReason.FOLDER_DATA_MISSING, tree)


def test_path_limit(repo: TestRepo, opened: Open) -> None:
    repo.write("b", "b\n")
    added = repo.commit_file(token("A"), "a\n")
    reader = opened(limits=Limits(paths_per_commit=1))
    path = next(
        change.new_path
        for change in read(reader)[0][0].changes
        if change.new_path is not None and change.new_path.hidden
    )
    result = failed(reader, added, paths=[path])
    assert (result.reason, result.object_id) == (LookupFailureReason.LIMIT_REACHED, added)


def test_busy_reader_is_an_error(
    repo: TestRepo, opened: Open, monkeypatch: pytest.MonkeyPatch
) -> None:
    added = repo.commit_file(token("A"), "a\n")
    reader = opened()
    path = hidden_path(reader, added)

    def busy(*_: object) -> None:
        raise BusyError(token("A"), LimitRecord(LimitKind.PROCESS_SLOTS, 1, token("A")))

    monkeypatch.setattr(LocalGitReader, "paths_at", busy)
    with pytest.raises(RedactedReadError) as caught:
        reader.patch(reader.snapshot(), added, paths=[path])
    assert caught.value.failure_class is FailureClass.LIMIT
    assert_silent(caught.value, token("A"))


def test_markers_and_other_name_types_are_refused(
    repo: TestRepo, opened: Open, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.commit_file(f"dir/{MARKER}", "a\n")
    repo.git("branch", token("A"))
    reader = opened()
    snapshot = reader.snapshot()
    branch = next(ref.name for ref in snapshot.refs if ref.name.hidden)
    path = hidden_path(reader, repo.rev())
    assert patched(reader, paths=[path]).files[0].change.new_path == path

    def refuse(*_: object) -> None:
        raise AssertionError

    monkeypatch.setattr(LocalGitReader, "patch", refuse)
    monkeypatch.setattr(LocalGitReader, "paths_at", refuse)
    bad: list[tuple[Any, Any]] = [
        (MARKER, None),
        (f"refs/heads/{MARKER}", None),
        (branch, None),
        ("HEAD", [MARKER]),
        ("HEAD", [f"dir/{MARKER}"]),
        ("HEAD", [branch]),
        ("HEAD", "dir"),
        ("HEAD", path),
        ("HEAD", [b"dir"]),
    ]
    for revision, paths in bad:
        with pytest.raises(RedactedReadError) as caught:
            reader.patch(snapshot, revision, paths=paths)
        assert caught.value.failure_class is FailureClass.REQUEST


def test_stand_ins_cannot_be_used_as_revisions(repo: TestRepo, opened: Open) -> None:
    repo.commit_file("a", "a\n")
    repo.git("branch", token("A"))
    reader = opened()
    for revision in ("<hidden name 1>", "<hidden name 1>~0", token("A")):
        with pytest.raises(RedactedReadError) as caught:
            reader.patch(reader.snapshot(), revision)
        assert caught.value.failure_class is FailureClass.REQUEST
        assert_silent(caught.value, token("A"))


def test_bad_parent_is_refused(repo: TestRepo, opened: Open) -> None:
    repo.commit_file("a", "a\n")
    with pytest.raises(RedactedReadError) as caught:
        opened().patch(opened().snapshot(), "HEAD", parent=3)
    assert caught.value.failure_class is FailureClass.REQUEST


def test_oversized_hunk_is_withheld_alone(repo: TestRepo, opened: Open) -> None:
    repo.write("large", "x y\n" * 200)
    repo.commit_file("small", "fine\n")
    result = patched(opened(redaction_limits=RedactionLimits(field_characters=300)))
    assert texts(result) == [MARKER] * 200 + ["fine"]
    assert result.certainty.completeness is Completeness.PARTIAL
    assert [(g.reason, g.field, g.count) for g in result.certainty.redaction_gaps] == [
        (WithholdReason.SIZE_LIMIT, "hunk", 1)
    ]


def test_patch_time_limit_is_reported(repo: TestRepo, opened: Open) -> None:
    repo.write("a", "a\n")
    repo.commit_file("b", "b\n")
    result = patched(opened(redaction_limits=RedactionLimits(patch_seconds=-1)))
    assert texts(result) == [MARKER, MARKER]
    assert [(g.reason, g.count) for g in result.certainty.redaction_gaps] == [
        (WithholdReason.TIME_LIMIT, 2)
    ]


def test_cut_patch_hides_the_unfinished_secret(repo: TestRepo, opened: Open) -> None:
    secret = token("A")
    repo.commit_file("a", f"words\nkey {secret}\n")
    source = LocalGitReader(repo.path)
    whole = source.patch(source.snapshot(), "HEAD").files[0].raw
    for size in range(whole.index(secret.encode()) + 4, len(whole)):
        result = patched(opened(limits=Limits(patch_file_bytes=size)))
        assert result.certainty.completeness is Completeness.PARTIAL
        assert "ghp_" not in repr(result)


def test_sha256_lookup(make_repo: Callable[..., TestRepo], tmp_path: Path) -> None:
    repo = make_repo("wide", object_format="sha256")
    added = repo.commit_file(token("A"), "a\n")
    reader = RedactingReader(repo.path, key_folder=tmp_path / "keys")
    path = hidden_path(reader, added)
    snapshot: RedactedSnapshot = reader.snapshot()
    assert isinstance(reader.patch(snapshot, added, paths=[path]), RedactedPatchResult)
    lost = reader.patch(snapshot, "f" * 64, paths=[path])
    assert isinstance(lost, LookupFailure)
    assert lost.reason is LookupFailureReason.COMMIT_MISSING
