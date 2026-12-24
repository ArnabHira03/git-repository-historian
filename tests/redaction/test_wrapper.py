from __future__ import annotations

import dataclasses
import socket
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from git_repository_historian import models as raw_models
from git_repository_historian.models import (
    CommitDetail,
    CommitReference,
    Completeness,
    GapCause,
    LimitKind,
    LimitRecord,
    RefKind,
    Snapshot,
    WarningCode,
)
from git_repository_historian.reader.errors import FailureClass, LimitReachedError
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import CommitStream, LocalGitReader
from git_repository_historian.redaction.errors import (
    KeyMissingError,
    KeyRefusedError,
    RedactedReadError,
    UnexpectedFailureError,
)
from git_repository_historian.redaction.models import (
    MARKER,
    IdentifierType,
    RedactedCommit,
    RedactedStreamSummary,
    WithholdReason,
)
from git_repository_historian.redaction.policy import RedactionLimits
from git_repository_historian.redaction.wrapper import RedactingReader
from tests.conftest import TestRepo
from tests.redaction.keys import pem
from tests.redaction.secrets import ALNUM

RAW_TYPES = tuple(
    item
    for item in vars(raw_models).values()
    if isinstance(item, type) and dataclasses.is_dataclass(item) and item is not CommitReference
)
Open = Callable[..., RedactingReader]


def token(letter: str) -> str:
    return "ghp_" + letter * 6 + ALNUM[:30]


def read(
    reader: RedactingReader, **options: Any
) -> tuple[list[RedactedCommit], RedactedStreamSummary]:
    with reader.commits(reader.snapshot(), **options) as stream:
        commits = list(stream)
    assert stream.summary is not None
    return commits, stream.summary


def values_in(value: object) -> Iterator[object]:
    yield value
    if dataclasses.is_dataclass(value):
        for field in dataclasses.fields(value):
            yield from values_in(getattr(value, field.name))
    elif isinstance(value, tuple | list):
        for item in value:
            yield from values_in(item)


def assert_redacted(value: object, *secrets: str) -> None:
    for item in values_in(value):
        assert not isinstance(item, (*RAW_TYPES, bytes))
        if isinstance(item, str):
            assert "<hidden name" not in item
    shown = repr(value)
    for secret in secrets:
        assert secret[:12] not in shown
        assert secret[-12:] not in shown


def fingerprints(reader: RedactingReader) -> set[str]:
    return {ref.name.fingerprint for ref in reader.snapshot().refs if ref.name.fingerprint}


def test_secret_in_every_reference_field(repo: TestRepo, opened: Open) -> None:
    branch, remote, tag, message = (token(letter) for letter in "BRTM")
    commit = repo.commit_file("a", "a\n")
    repo.git("checkout", "-q", "-b", f"fix/{branch}")
    repo.git("update-ref", f"refs/remotes/origin/{remote}", commit)
    repo.git("symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{remote}")
    repo.git("tag", "-a", f"v-{tag}", "-m", f"release\n\n{message}")
    reader = opened()
    snapshot = reader.snapshot()
    refs = reader.refs(snapshot)
    assert_redacted(snapshot, branch, remote, tag, message)
    assert_redacted(refs, branch, remote, tag, message)
    assert snapshot.head.symbolic_target is not None
    assert snapshot.head.symbolic_target.identifier is IdentifierType.BRANCH
    hidden = {ref.name.identifier for ref in refs.refs if ref.name.hidden}
    assert hidden == {IdentifierType.BRANCH, IdentifierType.REMOTE_BRANCH, IdentifierType.TAG}
    assert [ref.name for ref in refs.refs] == [ref.name for ref in snapshot.refs]
    assert refs.head == snapshot.head
    tagged = next(ref for ref in refs.refs if ref.kind is RefKind.TAG)
    assert tagged.tag_message is not None
    assert tagged.tag_message.text == f"release\n\n{MARKER}\n"
    assert tagged.peeled_commit == commit
    assert refs.certainty.completeness is Completeness.COMPLETE


def test_secret_in_every_commit_field(repo: TestRepo, opened: Open) -> None:
    name, email, mapped, old, new, message = (token(letter) for letter in "NEAOWM")
    repo.write(".mailmap", f"{mapped} <{mapped}@x.org> {name} <{email}@x.org>\n")
    repo.commit_file(f"dir/{old}.txt", "a\nb\nc\n")
    repo.env |= {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": f"{email}@x.org"}
    repo.env |= {"GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": f"{email}@x.org"}
    repo.git("mv", f"dir/{old}.txt", f"dir/{new}.txt")
    sha = repo.commit(f"rename\n\npassword = '{message}'\n\n{pem('RSA PRIVATE KEY')}\n\nend")
    commits, summary = read(opened())
    assert_redacted(commits, name, email, mapped, old, new, message, "PRIVATE KEY")
    assert_redacted(summary)
    commit = commits[0]
    assert commit.sha == sha
    assert commit.author == commit.committer
    assert commit.author.raw.name.text == MARKER
    assert commit.author.mapped.name.text == MARKER
    assert commit.message.text == f"rename\n\npassword = '{MARKER}'\n\n{MARKER}\n\nend\n"
    assert commit.message.original_size is None
    change = commit.changes[0]
    assert change.old_path is not None and change.new_path is not None
    assert change.old_path.hidden and change.new_path.hidden
    assert change.old_path.fingerprint != change.new_path.fingerprint
    earlier = next(c for c in commits[1].changes if c.new_path and c.new_path.hidden)
    assert earlier.new_path == change.old_path
    assert summary.certainty.completeness is Completeness.COMPLETE


def test_harmless_history_is_unchanged(repo: TestRepo, opened: Open) -> None:
    first = repo.commit_file("src/a.py", "a\n", "add the password reset page")
    repo.git("checkout", "-q", "-b", "feature/token-refresh")
    repo.commit_file("src/b.py", "b\n", f"This reverts commit {first}.")
    repo.git("checkout", "-q", "main")
    repo.commit_file("src/a.py", "b\n")
    repo.merge("feature/token-refresh")
    source = LocalGitReader(repo.path)
    with source.commits(source.snapshot()) as stream:
        expected = list(stream)
    commits, summary = read(opened())
    assert [c.sha for c in commits] == [c.sha for c in expected]
    for clean, raw in zip(commits, expected, strict=True):
        assert clean.message.text == raw.message.text
        assert clean.message.original_size == raw.message.original_size
        assert clean.parents == raw.parents
        assert clean.references == raw.references
        assert clean.author.raw.email.text == raw.author.raw.email
        assert [(c.kind, c.new_path and c.new_path.text, c.added_lines) for c in clean.changes] == [
            (c.kind, c.new_path and c.new_path.text, c.added_lines) for c in raw.changes
        ]
    assert summary.delivered == len(expected)
    assert_redacted(commits)


def test_stored_snapshot_works_after_reopening(repo: TestRepo, opened: Open) -> None:
    first, second = token("A"), token("B")
    commit = repo.commit_file("a", "a\n")
    for name in (first, second):
        repo.git("branch", name)
    before = opened()
    snapshot = before.snapshot()
    after = opened(repository_id=before.repository_id)
    refs = after.refs(snapshot)
    hidden = [ref.name for ref in refs.refs if ref.name.hidden]
    assert len({name.fingerprint for name in hidden}) == 2
    assert [ref.name for ref in refs.refs] == [ref.name for ref in snapshot.refs]
    assert after.snapshot() == snapshot
    other = opened()
    assert other.repository_id != before.repository_id
    assert fingerprints(other).isdisjoint(fingerprints(before))
    assert len(fingerprints(other)) == 2
    with after.commits(snapshot) as stream:
        assert [c.sha for c in stream] == [commit]


def test_markers_and_fingerprints_never_reach_the_reader(
    repo: TestRepo, opened: Open, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.commit_file("a", "a\n")
    repo.git("branch", token("A"))
    seen: list[Snapshot] = []
    original = LocalGitReader.refs

    def record(self: LocalGitReader, snapshot: Snapshot) -> Any:
        seen.append(snapshot)
        return original(self, snapshot)

    monkeypatch.setattr(LocalGitReader, "refs", record)
    reader = opened()
    snapshot = reader.snapshot()
    reader.refs(snapshot)
    sent = repr(seen)
    assert MARKER not in sent
    assert all(ref.name.fingerprint not in sent for ref in snapshot.refs if ref.name.fingerprint)


def test_name_containing_the_marker_is_hidden(repo: TestRepo, opened: Open) -> None:
    repo.commit_file(f"dir/{MARKER}.txt", "a\n")
    commits, _ = read(opened())
    path = commits[0].changes[0].new_path
    assert path is not None
    assert path.text == MARKER
    assert path.hidden
    assert path.removals == ()


def test_undecodable_branch_stays_marked(repo: TestRepo, opened: Open) -> None:
    commit = repo.commit_file("a", "a\n")
    name = b"refs/heads/caf\xe9".decode("utf-8", "surrogateescape")
    repo.git_bytes("update-ref", name, commit)
    reader = opened()
    snapshot = reader.snapshot()
    refs = reader.refs(snapshot)
    found = [ref.name for ref in refs.refs if ref.name.altered]
    assert [name.text for name in found] == ["refs/heads/caf\ufffd"]
    assert refs.refs[1].name == snapshot.refs[1].name
    assert_redacted(refs)


def test_hidden_name_in_warnings_and_gaps(repo: TestRepo, opened: Open) -> None:
    secret = token("A")
    repo.commit_file("a", "a\n")
    (repo.path / ".git" / "refs" / "heads" / secret).write_text("f" * 40 + "\n")
    reader = opened()
    snapshot = reader.snapshot()
    with reader.commits(snapshot) as stream:
        list(stream)
    for result in (snapshot, reader.refs(snapshot), stream.summary):
        assert result is not None
        assert_redacted(result, secret)
        warning = next(w for w in result.warnings if w.code is WarningCode.UNREADABLE_REF_TARGET)
        assert warning.message.text.startswith(MARKER)
        assert warning.message.removals
        assert warning.object_id == "f" * 40
        gap = result.certainty.reasons[0]
        assert gap.cause is GapCause.MISSING_OBJECT
        assert MARKER in gap.affected.text


def test_repository_comments_do_not_allow_secrets(repo: TestRepo, opened: Open) -> None:
    secret = token("A")
    repo.write(".secrets.baseline", "{}")
    repo.commit_file("a", "a\n", f"key {secret}  # pragma: allowlist secret")
    commits, _ = read(opened())
    assert_redacted(commits, secret)


def test_oversized_message_withholds_only_itself(repo: TestRepo, opened: Open) -> None:
    repo.commit_file("a", "a\n", "x " * 200)
    repo.commit_file("a", "b\n", "small")
    commits, summary = read(opened(redaction_limits=RedactionLimits(field_characters=300)))
    assert [c.message.text for c in commits] == ["small\n", MARKER]
    assert commits[1].message.withheld is WithholdReason.SIZE_LIMIT
    assert commits[1].message.original_size is None
    assert commits[1].changes[0].new_path is not None
    assert commits[1].changes[0].new_path.text == "a"
    assert summary.delivered == 2
    assert summary.certainty.completeness is Completeness.PARTIAL
    assert [(g.reason, g.field, g.count) for g in summary.certainty.redaction_gaps] == [
        (WithholdReason.SIZE_LIMIT, "message", 1)
    ]


def test_withheld_name_is_reported_again_by_refs(repo: TestRepo, opened: Open) -> None:
    repo.commit_file("a", "a\n")
    repo.git("branch", "long-" + "x" * 60)
    reader = opened(redaction_limits=RedactionLimits(field_characters=50))
    snapshot = reader.snapshot()
    refs = reader.refs(snapshot)
    for result in (snapshot, refs):
        assert result.certainty.completeness is Completeness.PARTIAL
        assert result.certainty.redaction_gaps[0].field == "name"
        assert_redacted(result, "x" * 60)


def test_message_cut_by_the_reader(repo: TestRepo, opened: Open) -> None:
    secret = token("A")
    repo.commit_file("a", "a\n", f"words then {secret}")
    commits, _ = read(opened(limits=Limits(message_bytes=20)))
    assert commits[0].message.text == f"words then {MARKER}"
    assert commits[0].message.truncation is not None
    assert commits[0].message.truncation.kind is LimitKind.MESSAGE_SIZE


def test_since_and_detail(repo: TestRepo, opened: Open) -> None:
    repo.commit_file("a", "a\n")
    repo.git("branch", token("A"))
    reader = opened()
    since = reader.snapshot()
    new = repo.commit_file("a", "b\n")
    commits, _ = read(reader, since=since, detail="files")
    assert [c.sha for c in commits] == [new]
    assert commits[0].changes[0].added_lines is None
    assert read(reader, since=since, detail=CommitDetail.FULL)[0][0].changes[0].added_lines == 1


def test_empty_repository(opened: Open) -> None:
    reader = opened()
    snapshot = reader.snapshot()
    assert snapshot.refs == ()
    assert reader.refs(snapshot).refs == ()
    assert read(reader)[0] == []


def test_stream_rules(repo: TestRepo, opened: Open) -> None:
    for number in range(3):
        repo.commit_file("a", f"{number}\n")
    reader = opened()
    snapshot = reader.snapshot()
    stream = reader.commits(snapshot)
    with pytest.raises(RuntimeError, match="with block"):
        iter(stream)
    with stream:
        commits = iter(stream)
        next(commits)
        with pytest.raises(RuntimeError, match="only be iterated once"):
            iter(stream)
    assert stream.summary is None
    with pytest.raises(RuntimeError, match="closed"):
        iter(stream)
    with pytest.raises(RuntimeError, match="already started"):
        stream.__enter__()
    stream.close()
    for _ in range(4):
        with reader.commits(snapshot) as again:
            next(iter(again))


def test_public_surface() -> None:
    public = {name for name in dir(RedactingReader) if not name.startswith("_")}
    operations = {
        "chosen_commits",
        "commits",
        "patch",
        "patches",
        "ref_changes",
        "refs",
        "renew",
        "snapshot",
    }
    assert public == operations | {"policy_version", "repository_id"}


def test_raw_snapshot_is_refused(repo: TestRepo, opened: Open) -> None:
    repo.commit_file("a", "a\n")
    raw: Any = LocalGitReader(repo.path).snapshot()
    reader = opened()
    snapshot = reader.snapshot()
    for call in (
        lambda: reader.refs(raw),
        lambda: reader.commits(raw),
        lambda: reader.commits(snapshot, raw),
        lambda: reader.commits(snapshot, detail="everything"),
        lambda: reader.ref_changes(raw, snapshot),
        lambda: reader.ref_changes(snapshot, raw),
        lambda: reader.patch(raw, "HEAD"),
    ):
        with pytest.raises(RedactedReadError) as caught:
            call()
        assert caught.value.failure_class is FailureClass.REQUEST


def assert_silent(error: BaseException, secret: str) -> None:
    assert error.__cause__ is None
    assert error.__context__ is None
    assert secret not in f"{error} {error!r} {error.args} {vars(error)}"


def test_reader_failures_lose_raw_text(
    repo: TestRepo, opened: Open, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = repo.commit_file("a", "a\n")
    secret = token("A")
    limit = LimitRecord(LimitKind.BULK_TIME, 1, secret)

    def fail(self: CommitStream) -> Iterator[Any]:
        raise LimitReachedError(secret, limit, operation="commits", last_delivered=sha)
        yield

    monkeypatch.setattr(CommitStream, "_generate", fail)
    reader = opened()
    with reader.commits(reader.snapshot()) as stream, pytest.raises(RedactedReadError) as caught:
        list(stream)
    assert caught.value.failure_class is FailureClass.LIMIT
    assert caught.value.last_delivered == sha
    assert_silent(caught.value, secret)
    assert stream.summary is None


def test_unexpected_failures_lose_raw_text(
    repo: TestRepo, opened: Open, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.commit_file("a", "a\n")
    secret = token("A")
    reader = opened()

    def fail(self: LocalGitReader) -> Snapshot:
        secret.encode().decode("utf-16-le") and (secret + "é").encode("ascii")
        raise AssertionError

    monkeypatch.setattr(LocalGitReader, "snapshot", fail)
    with pytest.raises(UnexpectedFailureError) as caught:
        reader.snapshot()
    assert caught.value.kind == "UnicodeEncodeError"
    assert_silent(caught.value, secret)


def test_changed_repository_is_reported(repo: TestRepo, opened: Open) -> None:
    commit = repo.commit_file("a", "a\n")
    reader = opened()
    snapshot = reader.snapshot()
    (repo.path / ".git" / "shallow").write_text(f"{commit}\n")
    with pytest.raises(RedactedReadError) as caught:
        reader.refs(snapshot)
    assert caught.value.failure_class is FailureClass.REPOSITORY_CHANGED


def test_keys(repo: TestRepo, opened: Open, tmp_path: Path) -> None:
    with pytest.raises(KeyMissingError):
        opened(repository_id="0" * 32)
    for folder in (repo.path / "keys", repo.path / ".git" / "keys"):
        with pytest.raises(KeyRefusedError):
            RedactingReader(repo.path, key_folder=folder)
        assert not folder.exists()
    with pytest.raises(RedactedReadError) as caught:
        RedactingReader(tmp_path / "nothing", key_folder=tmp_path / "unused")
    assert caught.value.failure_class is FailureClass.REPOSITORY
    assert not (tmp_path / "unused").exists()


def test_key_folder_in_the_common_git_folder_is_refused(repo: TestRepo, tmp_path: Path) -> None:
    repo.commit_file("a", "a\n")
    tree = tmp_path / "tree"
    repo.git("worktree", "add", "-q", str(tree))
    with pytest.raises(KeyRefusedError):
        RedactingReader(tree, key_folder=repo.path / ".git" / "keys", allow_paths=[repo.path])


def test_no_network_use(repo: TestRepo, opened: Open, monkeypatch: pytest.MonkeyPatch) -> None:
    attempts: list[object] = []

    def refuse(*args: object, **options: object) -> None:
        attempts.append(args)
        raise OSError("blocked")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    repo.commit_file("a", "a\n", f"{token('A')} postgres://admin:{ALNUM[:20]}@db.example.com/x")
    reader = opened()
    snapshot = reader.snapshot()
    reader.refs(snapshot)
    reader.ref_changes(snapshot, snapshot)
    reader.patch(snapshot, "HEAD")
    read(reader)
    assert attempts == []
