from __future__ import annotations

from pathlib import Path

import pytest

from git_repository_historian.models import PatchSkip
from git_repository_historian.reader.errors import FailureClass
from git_repository_historian.redaction.errors import RedactedReadError
from git_repository_historian.redaction.models import WithholdReason
from git_repository_historian.redaction.policy import RedactionLimits
from git_repository_historian.redaction.wrapper import OpenedRepository, RedactingReader
from tests.conftest import TestRepo
from tests.redaction.keys import pem
from tests.redaction.test_wrapper import Open, assert_redacted, assert_silent, token


def history(repo: TestRepo) -> list[str]:
    secret = token("S")
    repo.write("id_rsa", pem("RSA PRIVATE KEY"))
    found = [repo.commit_file(f"{token('P')}.py", f"key = '{secret}'\n")]
    repo.git("checkout", "-q", "-b", token("B"))
    found.append(repo.commit_file("side.txt", f"token = '{secret}'\nplain\n"))
    repo.git("checkout", "-q", "main")
    found.append(repo.commit_file("plain.txt", "plain\n"))
    found.append(repo.merge(token("B")))
    return found


def test_bulk_equals_single_after_redaction(repo: TestRepo, opened: Open) -> None:
    commits = history(repo)
    reader = opened()
    snapshot = reader.snapshot()
    entries = list(reader.patches(snapshot, commits))
    assert [entry.commit for entry in entries] == commits
    assert_redacted(entries, token("S"), token("P"), token("B"))
    for entry in entries[:-1]:
        assert entry.result == reader.patch(snapshot, entry.commit)
        assert entry.policy_version == reader.policy_version
    assert entries[-1].skipped is PatchSkip.MERGE and entries[-1].result is None


def test_failures_belong_to_one_commit(repo: TestRepo, opened: Open) -> None:
    small = repo.commit_file("a", "a\n")
    large = repo.commit_file("b", "word " * 4_000)
    last = repo.commit_file("a", "b\n")
    reader = opened(redaction_limits=RedactionLimits(field_characters=8_000))
    entries = {e.commit: e.result for e in reader.patches(reader.snapshot(), [small, large, last])}
    gaps = {sha: result.certainty.redaction_gaps for sha, result in entries.items() if result}
    assert gaps[small] == gaps[last] == ()
    assert [gap.reason for gap in gaps[large]] == [WithholdReason.SIZE_LIMIT]


def test_bad_requests_stay_silent(repo: TestRepo, opened: Open) -> None:
    repo.commit_file("a", "a\n")
    reader = opened()
    with pytest.raises(RedactedReadError) as caught:
        reader.patches(reader.snapshot(), ["harmless-content"])
    assert caught.value.failure_class is FailureClass.REQUEST
    assert_silent(caught.value, "harmless-content")


def test_opened_repository_is_reused(repo: TestRepo, opened: Open, tmp_path: Path) -> None:
    sha = repo.commit_file("a", "a\n")
    source = OpenedRepository(repo.path)
    assert source.shared_folder == (repo.path / ".git").resolve()
    reader = RedactingReader(source, key_folder=tmp_path / "keys")
    [entry] = reader.patches(reader.snapshot(), [sha])
    assert entry.result is not None
