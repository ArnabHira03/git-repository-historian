from __future__ import annotations

import random
from collections.abc import Iterable
from typing import Any

import pytest

from git_repository_historian.models import (
    Completeness,
    FullReadReason,
    RefChangeKind,
    WarningCode,
)
from git_repository_historian.reader.git import GitRunner
from git_repository_historian.reader.local import LocalGitReader
from git_repository_historian.redaction.models import (
    MARKER,
    IdentifierType,
    LookupFailure,
    RedactedRefChanges,
    SafeName,
)
from git_repository_historian.redaction.policy import RedactionLimits
from tests.conftest import TestRepo
from tests.redaction.test_wrapper import Open, assert_redacted, token


def moves(result: RedactedRefChanges) -> dict[str, RefChangeKind]:
    return {change.name.fingerprint or change.name.text: change.change for change in result.changes}


def names(reader: Any) -> dict[str, SafeName]:
    return {ref.target or "": ref.name for ref in reader.snapshot().refs if ref.name.hidden}


def set_ref(repo: TestRepo, name: bytes, commit: str) -> None:
    repo.git_bytes("update-ref", name.decode("utf-8", "surrogateescape"), commit)


def test_hidden_branches_are_tracked_separately(repo: TestRepo, opened: Open) -> None:
    secrets = {name: token(name) for name in "MRDUA"}
    base = repo.commit_file("a", "a\n")
    tips = {}
    for name in "MRDU":
        repo.git("checkout", "-q", "-b", secrets[name], base)
        tips[name] = repo.commit_file(name, "1\n")
    repo.git("checkout", "-q", "main")
    before = opened()
    since = before.snapshot()
    known = {name: names(before)[tip] for name, tip in tips.items()}
    repo.git("checkout", "-q", secrets["M"])
    moved = repo.commit_file("M", "2\n")
    repo.git("checkout", "-q", "-B", secrets["R"], base)
    rewritten = repo.commit_file("R", "2\n")
    repo.git("checkout", "-q", "main")
    repo.git("branch", "-D", secrets["D"])
    repo.git("branch", secrets["A"], base)
    after = opened(repository_id=before.repository_id)
    result = after.ref_changes(since, after.snapshot())
    found = {change.change: change for change in result.changes}
    assert len(result.changes) == 4
    assert found[RefChangeKind.MOVED].name == known["M"]
    assert found[RefChangeKind.REWRITTEN].name == known["R"]
    assert found[RefChangeKind.DELETED].name == known["D"]
    assert found[RefChangeKind.DELETED].old_target == tips["D"]
    assert found[RefChangeKind.ADDED].name.fingerprint not in {
        name.fingerprint for name in known.values()
    }
    assert set(result.newly_reachable) == {moved, rewritten}
    assert set(result.newly_unreachable) == {tips["R"], tips["D"]}
    assert result.certainty.completeness is Completeness.COMPLETE
    assert result.head_change is None
    assert_redacted(result, *secrets.values())


def test_head_moves_between_hidden_branches(repo: TestRepo, opened: Open) -> None:
    repo.commit_file("a", "a\n")
    repo.git("checkout", "-q", "-b", token("A"))
    repo.git("branch", token("B"))
    reader = opened()
    since = reader.snapshot()
    assert reader.ref_changes(since, reader.snapshot()).head_change is None
    repo.git("checkout", "-q", token("B"))
    result = reader.ref_changes(since, reader.snapshot())
    assert result.changes == ()
    assert result.head_change is not None
    old, new = result.head_change.old.symbolic_target, result.head_change.new.symbolic_target
    assert old is not None and new is not None
    assert old.hidden and new.hidden and old.fingerprint != new.fingerprint
    assert_redacted(result, token("A"), token("B"))


def test_undecodable_branches_stay_separate(repo: TestRepo, opened: Open) -> None:
    commit = repo.commit_file("a", "a\n")
    first, second = b"refs/heads/caf\xe9", b"refs/heads/caf\xea"
    set_ref(repo, first, commit)
    set_ref(repo, second, commit)
    reader = opened()
    since = reader.snapshot()
    assert reader.ref_changes(since, reader.snapshot()).changes == ()
    assert len(reader.refs(since).refs) == 4
    repo.git_bytes("update-ref", "-d", first.decode("utf-8", "surrogateescape"))
    changes = reader.ref_changes(since, reader.snapshot()).changes
    assert [(c.name.text, c.name.hidden, c.change) for c in changes] == [
        ("refs/heads/caf\ufffd", False, RefChangeKind.DELETED)
    ]


@pytest.mark.parametrize("hidden_first", [True, False])
def test_name_hidden_in_only_one_snapshot_is_the_same_branch(
    repo: TestRepo, opened: Open, hidden_first: bool
) -> None:
    repo.commit_file("a", "a\n")
    name = "long-" + "x" * 60
    repo.git("branch", name)
    visible = opened()
    strict = opened(
        repository_id=visible.repository_id,
        redaction_limits=RedactionLimits(field_characters=50),
    )
    first, second = (strict, visible) if hidden_first else (visible, strict)
    since = first.snapshot()
    assert second.ref_changes(since, second.snapshot()).changes == ()
    repo.git("branch", "-D", name)
    changes = second.ref_changes(since, second.snapshot()).changes
    assert [(c.name.text, c.change) for c in changes] == [(MARKER, RefChangeKind.DELETED)]


def test_damaged_position_and_mailmap_warnings(repo: TestRepo, opened: Open) -> None:
    commit = repo.commit_file("a", "a\n")
    secret = token("A")
    repo.git("branch", secret)
    reader = opened()
    since = reader.snapshot()
    repo.write(".mailmap", f"{secret} <a@x.org>\n")
    repo.commit("names")
    (repo.path / ".git" / "refs" / "heads" / secret).write_text("f" * 40 + "\n")
    result = reader.ref_changes(since, reader.snapshot())
    assert result.mailmap_changed
    assert WarningCode.MAILMAP_CHANGED in {warning.code for warning in result.warnings}
    assert result.certainty.completeness is not Completeness.COMPLETE
    assert commit in {change.old_target for change in result.changes}
    assert_redacted(result, secret)
    back = reader.ref_changes(reader.snapshot(), since)
    assert back.full_read_required is FullReadReason.OLD_POSITION_MISSING
    assert_redacted(back, secret)


@pytest.mark.parametrize("seed", range(4))
def test_random_changes_match_the_reader(repo: TestRepo, opened: Open, seed: int) -> None:
    source = random.Random(seed)
    branches = ["main", "plain", token("A"), f"fix/{token('B')}"]
    commits = [repo.commit_file("a", "0\n")]
    raw, clean = LocalGitReader(repo.path), opened()
    raw_since, clean_since = raw.snapshot(), clean.snapshot()
    for number in range(8):
        for _ in range(3):
            name = source.choice(branches)
            action = source.choice(("grow", "grow", "reset", "delete"))
            if action == "grow":
                repo.git("checkout", "-q", "-B", name, source.choice(commits))
                commits.append(repo.commit_file("a", f"{number} {source.random()}\n"))
            elif action == "reset":
                repo.git("update-ref", f"refs/heads/{name}", source.choice(commits))
            else:
                repo.git("checkout", "-q", "--detach")
                repo.git("update-ref", "-d", f"refs/heads/{name}")
            repo.git("reset", "-q", "--hard")
        raw_now, clean_now = raw.snapshot(), clean.snapshot()
        expected = raw.ref_changes(raw_since, raw_now)
        result = clean.ref_changes(clean_since, clean_now)
        assert result.newly_reachable == expected.newly_reachable
        assert result.newly_unreachable == expected.newly_unreachable
        assert result.full_read_required == expected.full_read_required
        assert (result.head_change is None) == (expected.head_change is None)

        def key(change: Any) -> tuple[str, str, str]:
            return str(change.change), str(change.old_target), str(change.new_target)

        assert sorted(map(key, result.changes)) == sorted(map(key, expected.changes))
        assert_redacted(result, token("A"), token("B"))
        raw_since, clean_since = raw_now, clean_now


def test_nothing_hidden_is_passed_to_git(
    repo: TestRepo, opened: Open, monkeypatch: pytest.MonkeyPatch
) -> None:
    branch, folder = token("B"), token("P")
    repo.commit_file(f"{folder}/a", "a\n")
    repo.git("branch", branch)
    reader = opened()
    since = reader.snapshot()
    repo.git("checkout", "-q", branch)
    commit = repo.commit_file(f"{folder}/a", "b\n")
    snapshot = reader.snapshot()
    sent: list[bytes] = []
    run, stream = GitRunner.run, GitRunner.stream

    def note(runner: GitRunner, command: Any) -> None:
        sent.extend(
            part if isinstance(part, bytes) else part.encode() for part in runner.argv(command)
        )

    def noted_run(self: GitRunner, command: Any, **options: Any) -> Any:
        note(self, command)
        sent.append(options.get("stdin") or b"")
        return run(self, command, **options)

    def noted_stream(self: GitRunner, command: Any, **options: Any) -> Any:
        note(self, command)
        given: Iterable[bytes] | None = options.get("stdin")
        if given is not None:
            options["stdin"] = list(given)
            sent.extend(options["stdin"])
        return stream(self, command, **options)

    monkeypatch.setattr(GitRunner, "run", noted_run)
    monkeypatch.setattr(GitRunner, "stream", noted_stream)
    reader.refs(snapshot)
    changes = reader.ref_changes(since, snapshot)
    with reader.commits(snapshot, since) as commits:
        path = next(iter(commits)).changes[0].new_path
    assert path is not None and path.hidden and path.fingerprint is not None
    everything = b"\0".join(sent)
    assert commit.encode() in everything
    assert branch.encode() not in everything
    assert folder.encode() not in everything
    assert not isinstance(reader.patch(snapshot, commit, paths=[path]), LookupFailure)
    everything = b"\0".join(sent)
    assert folder.encode() in everything
    hidden = [ref.name.fingerprint for ref in snapshot.refs if ref.name.fingerprint]
    for value in (MARKER, "<hidden name", path.fingerprint, branch, *hidden):
        assert value.encode() not in everything
    assert len(changes.changes) == 1


def test_fingerprinted_names_are_marked(repo: TestRepo, opened: Open) -> None:
    repo.commit_file("a", "a\n")
    repo.git("tag", token("T"))
    reader = opened()
    since = reader.snapshot()
    repo.git("tag", "-d", token("T"))
    change = reader.ref_changes(since, reader.snapshot()).changes[0]
    assert change.name.identifier is IdentifierType.TAG
    assert change.change is RefChangeKind.DELETED
    assert moves(reader.ref_changes(reader.snapshot(), since)) == {
        change.name.fingerprint: RefChangeKind.ADDED
    }
