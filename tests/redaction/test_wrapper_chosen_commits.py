from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import pytest

from git_repository_historian.models import (
    ChosenCommit,
    CommitReading,
    Gap,
    GapCause,
    LimitKind,
    LimitRecord,
    Reachability,
    Snapshot,
)
from git_repository_historian.reader.errors import (
    BusyError,
    FailureClass,
    GitFailureError,
    LimitReachedError,
    ReaderError,
    RepositoryChangedError,
    RepositoryError,
)
from git_repository_historian.reader.limits import Limits
from git_repository_historian.reader.local import LocalGitReader
from git_repository_historian.redaction.errors import (
    DirectConstructionError,
    RedactedReadError,
    UnexpectedFailureError,
)
from git_repository_historian.redaction.models import (
    MARKER,
    RedactedChosenCommit,
    RedactedCommitText,
    WithholdReason,
)
from git_repository_historian.redaction.policy import RedactionLimits
from git_repository_historian.redaction.wrapper import RedactingReader
from tests.conftest import TestRepo
from tests.redaction.keys import pem
from tests.redaction.test_wrapper import Open, assert_redacted, assert_silent, read, token
from tests.test_local_patches import damage

ABSENT = "1" * 40
SECONDS = 30.0


def choose(
    reader: RedactingReader, commits: Sequence[str], seconds: float = SECONDS
) -> tuple[RedactedChosenCommit, ...]:
    return reader.chosen_commits(reader.snapshot(), commits, seconds=seconds)


def text(commit: RedactedChosenCommit) -> RedactedCommitText:
    assert commit.text is not None
    return commit.text


def replace_reader(monkeypatch: pytest.MonkeyPatch, outcome: object) -> None:
    def chosen(
        self: LocalGitReader, snapshot: Snapshot, commits: Sequence[str], *, seconds: float
    ) -> Any:
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(LocalGitReader, "chosen_commits", chosen)


def test_one_commit(repo: TestRepo, opened: Open) -> None:
    sha = repo.commit_file("a", "a\n", "Add a\n\nBecause it was needed.")
    reader = opened()
    [found] = choose(reader, [sha])
    assert (found.sha, found.reading, found.gap) == (sha, CommitReading.FOUND, None)
    assert found.reachability is Reachability.REACHABLE
    assert found.policy_version == reader.policy_version
    assert text(found).message.text == "Add a\n\nBecause it was needed.\n"
    assert text(found).message.removals == ()
    assert text(found).author.raw.name.text == "Test Author"


def test_text_equals_the_commit_stream(repo: TestRepo, opened: Open) -> None:
    secret, name = token("S"), token("N")
    repo.write(".mailmap", "Mapped Name <mapped@x.org> <test@example.com>\n")
    repo.commit_file("a", "a\n", f"Add a\n\npassword = '{secret}'")
    repo.git("checkout", "-q", "-b", "side")
    repo.env["GIT_AUTHOR_NAME"] = name
    repo.commit_file("b", "b\n", "Привет\n\nこんにちは。")
    repo.git("checkout", "-q", "main")
    repo.commit_file("a", "b\n", f"{MARKER} written by hand")
    repo.merge("side")
    reader = opened()
    commits, _ = read(reader)
    chosen = choose(reader, [commit.sha for commit in commits])
    assert len(chosen) == 4
    for found, commit in zip(chosen, commits, strict=True):
        assert found.sha == commit.sha
        assert text(found).message == commit.message
        assert text(found).author == commit.author
        assert found.policy_version == commit.policy_version


def test_order_and_repeats(repo: TestRepo, opened: Open) -> None:
    shas = [repo.commit_file("a", f"{number}\n") for number in range(3)]
    asked = [shas[1], shas[2], shas[1], shas[0], shas[2]]
    assert [found.sha for found in choose(opened(), asked)] == [shas[1], shas[2], shas[0]]


def test_nothing_requested(repo: TestRepo, opened: Open) -> None:
    repo.commit_file("a", "a\n")
    assert choose(opened(), []) == ()


def test_secrets_never_appear(repo: TestRepo, opened: Open) -> None:
    name, email, mapped, message, branch = (token(letter) for letter in "NEAMB")
    repo.write(".mailmap", f"{mapped} <{mapped}@x.org> {name} <{email}@x.org>\n")
    repo.env |= {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": f"{email}@x.org"}
    repo.git("checkout", "-q", "-b", branch)
    body = f"rename\n\npassword = '{message}'\n\n{pem('RSA PRIVATE KEY')}\n\nend"
    sha = repo.commit_file("a", "a\n", body)
    found = choose(opened(), [sha])
    assert_redacted(found, name, email, mapped, message, branch, "PRIVATE KEY")
    clean = text(found[0])
    assert clean.message.text == f"rename\n\npassword = '{MARKER}'\n\n{MARKER}\n\nend\n"
    assert clean.message.original_size is None
    assert sum(removal.count for removal in clean.message.removals) == 2
    assert clean.author.raw.name.text == MARKER
    assert clean.author.mapped.name.text == MARKER


def test_hidden_branch_name_does_not_affect_reachability(repo: TestRepo, opened: Open) -> None:
    repo.commit_file("a", "a\n")
    repo.git("checkout", "-q", "-b", token("B"))
    kept = repo.commit_file("a", "b\n")
    lost = repo.commit_file("a", "c\n", f"lost {token('L')}")
    repo.git("reset", "-q", "--hard", kept)
    found = choose(opened(), [kept, lost])
    assert [commit.reachability for commit in found] == [
        Reachability.REACHABLE,
        Reachability.UNREACHABLE,
    ]
    assert text(found[1]).message.text == f"lost {MARKER}\n"
    assert_redacted(found, token("B"), token("L"))


def test_failed_redaction_withholds_only_one_message(repo: TestRepo, opened: Open) -> None:
    large = repo.commit_file("a", "a\n", "x " * 200)
    small = repo.commit_file("a", "b\n", "small")
    reader = opened(redaction_limits=RedactionLimits(field_characters=300))
    first, second = choose(reader, [large, small])
    assert first.reading is CommitReading.FOUND
    assert text(first).message.text == MARKER
    assert text(first).message.withheld is WithholdReason.SIZE_LIMIT
    assert text(first).message.original_size is None
    assert text(first).author.raw.name.text == "Test Author"
    assert text(second).message.text == "small\n"
    assert text(second).message.withheld is None


def test_message_cut_by_the_reader(repo: TestRepo, opened: Open) -> None:
    sha = repo.commit_file("a", "a\n", f"words then {token('A')}")
    [found] = choose(opened(limits=Limits(message_bytes=20)), [sha])
    message = text(found).message
    assert message.text == f"words then {MARKER}"
    assert message.truncation is not None
    assert message.truncation.kind is LimitKind.MESSAGE_SIZE


def test_empty_message(repo: TestRepo, opened: Open) -> None:
    repo.write("a", "a\n")
    repo.git("add", "a")
    repo.git("commit", "-q", "--allow-empty-message", "-m", "")
    sha = repo.git("rev-parse", "HEAD").strip()
    [found] = choose(opened(), [sha])
    assert found.reading is CommitReading.FOUND
    assert text(found).message.text == ""


def test_commits_without_text_pass_through(repo: TestRepo, opened: Open) -> None:
    good = repo.commit_file("a", "a\n")
    bad = repo.commit_file("a", "b\n")
    last = repo.commit_file("a", "c\n")
    tree = repo.git("rev-parse", "HEAD^{tree}").strip()
    damage(repo, bad, b"not a git object")
    found = choose(opened(), [good, ABSENT, tree, bad, last])
    assert [commit.reading for commit in found] == [
        CommitReading.FOUND,
        CommitReading.MISSING,
        CommitReading.WRONG_TYPE,
        CommitReading.UNREADABLE,
        CommitReading.FOUND,
    ]
    for commit in found[1:4]:
        assert commit.text is None and commit.reachability is None
    gap = found[3].gap
    assert gap is not None
    assert (gap.cause, gap.object_ids) == (GapCause.DAMAGED_OBJECT, (bad,))
    assert gap.affected.text == f"commit {bad}"


def test_no_time_left(repo: TestRepo, opened: Open) -> None:
    sha = repo.commit_file("a", "a\n")
    [found] = choose(opened(), [sha], seconds=0)
    assert found.reading is CommitReading.UNREADABLE
    assert found.gap is not None and found.gap.limit is not None
    assert found.gap.limit.kind is LimitKind.BULK_TIME


def test_secret_in_a_gap_is_removed(
    repo: TestRepo, opened: Open, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = repo.commit_file("a", "a\n")
    secret = token("G")
    limit = LimitRecord(LimitKind.BULK_TIME, 1, secret)
    gap = Gap(GapCause.LIMIT_REACHED, secret, limit=limit)
    replace_reader(monkeypatch, (ChosenCommit(sha, CommitReading.UNREADABLE, gap=gap),))
    found = choose(opened(), [sha])
    assert_redacted(found, secret)
    assert found[0].gap is not None
    assert found[0].gap.affected.text == MARKER


def test_raw_snapshot_is_refused(repo: TestRepo, opened: Open) -> None:
    sha = repo.commit_file("a", "a\n")
    raw: Any = LocalGitReader(repo.path).snapshot()
    with pytest.raises(RedactedReadError) as caught:
        opened().chosen_commits(raw, [sha], seconds=SECONDS)
    assert caught.value.failure_class is FailureClass.REQUEST
    assert caught.value.operation == "chosen commits"


@pytest.mark.parametrize("commits", ["harmless-content", ["harmless-content"], [MARKER], ["HEAD"]])
def test_bad_ids_stay_silent(repo: TestRepo, opened: Open, commits: Any) -> None:
    repo.commit_file("a", "a\n")
    with pytest.raises(RedactedReadError) as caught:
        choose(opened(), commits)
    assert caught.value.failure_class is FailureClass.REQUEST
    assert_silent(caught.value, "harmless-content")


@pytest.mark.parametrize("seconds", [-1.0, math.nan])
def test_bad_time_is_refused(repo: TestRepo, opened: Open, seconds: float) -> None:
    sha = repo.commit_file("a", "a\n")
    with pytest.raises(RedactedReadError) as caught:
        choose(opened(), [sha], seconds)
    assert caught.value.failure_class is FailureClass.REQUEST


@pytest.mark.parametrize(
    "failure",
    [
        BusyError(token("A"), None, operation="chosen commits"),
        GitFailureError(token("A"), operation="chosen commits"),
        LimitReachedError(token("A"), None, operation="chosen commits"),
        RepositoryChangedError(token("A"), operation="chosen commits"),
        RepositoryError(token("A"), operation="chosen commits"),
    ],
    ids=lambda failure: type(failure).__name__,
)
def test_reader_failures_lose_raw_text(
    repo: TestRepo, opened: Open, monkeypatch: pytest.MonkeyPatch, failure: ReaderError
) -> None:
    sha = repo.commit_file("a", "a\n")
    replace_reader(monkeypatch, failure)
    with pytest.raises(RedactedReadError) as caught:
        choose(opened(), [sha])
    assert caught.value.failure_class is failure.failure_class
    assert_silent(caught.value, token("A"))


def test_unexpected_failures_lose_raw_text(
    repo: TestRepo, opened: Open, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = repo.commit_file("a", "a\n")
    replace_reader(monkeypatch, ValueError(token("A")))
    with pytest.raises(UnexpectedFailureError) as caught:
        choose(opened(), [sha])
    assert caught.value.kind == "ValueError"
    assert_silent(caught.value, token("A"))


def test_interruption_is_not_swallowed(
    repo: TestRepo, opened: Open, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = repo.commit_file("a", "a\n")
    replace_reader(monkeypatch, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        choose(opened(), [sha])


def test_changed_repository_is_reported(repo: TestRepo, opened: Open) -> None:
    sha = repo.commit_file("a", "a\n")
    reader = opened()
    snapshot = reader.snapshot()
    (repo.path / ".git" / "shallow").write_text(f"{sha}\n")
    with pytest.raises(RedactedReadError) as caught:
        reader.chosen_commits(snapshot, [sha], seconds=SECONDS)
    assert caught.value.failure_class is FailureClass.REPOSITORY_CHANGED


def test_results_cannot_be_made_elsewhere() -> None:
    with pytest.raises(DirectConstructionError):
        RedactedChosenCommit(
            seal=None, policy_version="v", sha=ABSENT, reading=CommitReading.MISSING
        )
