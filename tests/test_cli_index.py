from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from rich.status import Status
from typer.testing import CliRunner

from git_repository_historian import cli
from git_repository_historian.reader.errors import FailureClass
from git_repository_historian.redaction.errors import RedactedReadError
from git_repository_historian.redaction.wrapper import RedactingReader
from git_repository_historian.store import sync
from git_repository_historian.store.location import IndexFolder
from git_repository_historian.store.models import CodeStatus, Note, Outdated
from tests.conftest import TestRepo
from tests.redaction.test_restore import settings
from tests.redaction.test_wrapper import token

runner = CliRunner()


@pytest.fixture(autouse=True)
def data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return tmp_path / "data" / "git-repository-historian"


def index(repo: TestRepo, *args: str, answer: str | None = None) -> tuple[int, str]:
    result = runner.invoke(cli.app, ["index", str(repo.path), *args], input=answer)
    assert "Traceback" not in result.output
    return result.exit_code, result.output


def number(output: str, label: str) -> int:
    match = re.search(rf"^{label}\s+(\d+) *$", output, re.MULTILINE)
    assert match is not None, output
    return int(match.group(1))


def files(folder: Path) -> list[Path]:
    return [path for path in folder.rglob("*") if path.is_file() and path.name != "user"]


def failing(*_: object, **__: object) -> None:
    raise RedactedReadError(FailureClass.GIT_FAILURE)


def test_every_state_has_a_text() -> None:
    assert cli.STATUS_LABELS.keys() == set(CodeStatus)
    assert cli.NOTE_TEXTS.keys() == set(Note)
    assert cli.OUTDATED_TEXTS.keys() == set(Outdated)


def test_build_update_status_and_delete(repo: TestRepo, data: Path) -> None:
    repo.commit_file("a", "a\n")
    code, output = index(repo, "--status")
    assert code == 0 and "There is no index" in output
    assert not data.exists()
    code, output = index(repo)
    assert code == 0, output
    assert number(output, "Commits") == number(output, "Code searched") == 1
    repo.commit_file("a", "b\n")
    code, output = index(repo, "--status")
    assert code == 0 and number(output, "Commits") == 1
    assert re.search(r"^Size\s+\d+\.\d MB *$", output, re.MULTILINE)
    [folder] = (data / "indexes").iterdir()
    assert f"Folder {folder}\n" in output
    assert number(index(repo)[1], "Commits") == 2
    code, output = index(repo, "--delete", answer="y\n")
    assert code == 0 and "were deleted" in output
    assert files(data) == []
    code, output = index(repo, "--delete", answer="y\n")
    assert code == 0 and "There is no index" in output


@pytest.mark.parametrize("answer", ["n\n", "\n", ""])
def test_delete_needs_confirmation(repo: TestRepo, data: Path, answer: str) -> None:
    repo.commit_file("a", "a\n")
    index(repo)
    before = files(data)
    code, output = index(repo, "--delete", answer=answer)
    assert code == 1 and "deleted" not in output
    assert files(data) == before


def test_status_and_delete_together_are_refused(repo: TestRepo, data: Path) -> None:
    repo.commit_file("a", "a\n")
    index(repo)
    before = files(data)
    code, output = index(repo, "--status", "--delete", answer="y\n")
    assert code == 1 and "either --status or --delete" in output
    assert files(data) == before


def test_output_holds_no_repository_content(repo: TestRepo) -> None:
    secret = token("P")
    repo.commit_file("private_name.txt", f"private_code {secret}\n", "private_message")
    for args in ((), ("--status",)):
        code, output = index(repo, *args)
        assert code == 0
        assert "private_" not in output and secret not in output
        assert "Test Author" not in output


def test_not_a_repository(tmp_path: Path, data: Path) -> None:
    for args in ([], ["--status"]):
        result = runner.invoke(cli.app, ["index", str(tmp_path), *args])
        assert result.exit_code == 1 and "Error" in result.output
    assert files(data) == []


def test_outside_location_needs_permission(repo: TestRepo, tmp_path: Path) -> None:
    repo.commit_file("a", "a\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    alternates = repo.path / ".git" / "objects" / "info" / "alternates"
    alternates.parent.mkdir(parents=True, exist_ok=True)
    alternates.write_text(f"{outside}\n")
    code, output = index(repo)
    assert code == 1 and "Error" in output
    code, output = index(repo, "--allow-path", str(outside))
    assert code == 0, output


def test_rule_change_is_shown(repo: TestRepo, tmp_path: Path) -> None:
    repo.commit_file("a", "a\n")
    index(repo)
    (tmp_path / "config").mkdir()
    settings(tmp_path / "config" / "git-repository-historian", "Zebra")
    assert "built again on its next use" in index(repo, "--status")[1]
    code, output = index(repo)
    assert code == 0 and cli.NOTE_TEXTS[Note.RULES_CHANGED] in output
    assert "built again" not in index(repo, "--status")[1]


def test_failed_update_is_shown(repo: TestRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    repo.commit_file("a", "a\n")
    index(repo)
    repo.commit_file("a", "b\n")
    with monkeypatch.context() as patch:
        patch.setattr(RedactingReader, "commits", failing)
        code, output = index(repo)
    assert code == 1 and cli.OUTDATED_TEXTS[Outdated.UPDATE_FAILED] in output
    assert number(output, "Commits") == 1
    assert "The last update failed" in index(repo, "--status")[1]
    assert index(repo)[0] == 0
    assert "The last update failed" not in index(repo, "--status")[1]


def test_failed_first_build_is_an_error(
    repo: TestRepo, data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.commit_file("a", "a\n")
    monkeypatch.setattr(RedactingReader, "commits", failing)
    code, output = index(repo)
    assert code == 1 and "Error" in output
    assert not list(data.rglob("*.db"))


def test_stopped_code_step_is_shown(repo: TestRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    repo.commit_file("a", "a\n")
    with monkeypatch.context() as patch:
        patch.setattr(RedactingReader, "patches", failing)
        code, output = index(repo)
    assert code == 1 and cli.NOTE_TEXTS[Note.CODE_STOPPED] in output
    assert number(output, "Code not read yet") == 1
    assert index(repo)[0] == 0


def test_busy_index_is_shown(repo: TestRepo, data: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo.commit_file("a", "a\n")
    index(repo)
    original = cli.IndexOptions

    def impatient(**options: Any) -> sync.IndexOptions:
        return original(**options, busy_seconds=0.1)

    monkeypatch.setattr(cli, "IndexOptions", impatient)
    with IndexFolder(data / "indexes", repo.path / ".git", []).writer(0):
        code, output = index(repo)
        assert code == 1 and cli.OUTDATED_TEXTS[Outdated.BUSY] in output
        code, output = index(repo, "--delete", answer="y\n")
        assert code == 1 and "another process is updating the index" in output
    assert number(index(repo, "--status")[1], "Commits") == 1


def test_damaged_index_can_be_rebuilt_or_deleted(repo: TestRepo, data: Path) -> None:
    repo.commit_file("a", "a\n")
    for args, answer in (((), None), (("--delete",), "y\n")):
        index(repo)
        [database] = data.rglob("*.db")
        database.write_bytes(b"nonsense" * 1_000)
        code, output = index(repo, "--status")
        assert code == 1 and "damaged" in output
        code, output = index(repo, *args, answer=answer)
        assert code == 0, output
    assert files(data) == []


SIGNALLED = """
import os, signal, sys
from git_repository_historian import cli
from git_repository_historian.redaction.wrapper import RedactingReader

step, name = sys.argv.pop(), sys.argv.pop()

def stop(*args, **kwargs):
    os.kill(os.getpid(), getattr(signal, name))
    signal.pause()

setattr(RedactingReader, step, stop)
cli.main()
"""


@pytest.mark.parametrize("name", ["SIGINT", "SIGTERM"])
@pytest.mark.parametrize("step", ["commits", "patches"])
def test_signals_leave_a_usable_index_or_none(
    repo: TestRepo, data: Path, step: str, name: str
) -> None:
    repo.commit_file("a", "a\n")
    command = [sys.executable, "-c", SIGNALLED, "index", str(repo.path), name, step]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == cli.INTERRUPTED_EXIT, result.stderr
    assert "Traceback" not in result.stderr
    if step == "commits":
        assert "Interrupted" in result.stderr
        assert "There is no index" in index(repo, "--status")[1]
        assert not list(data.rglob("*.db"))
    else:
        assert cli.NOTE_TEXTS[Note.CODE_INTERRUPTED] in result.stdout
        assert number(index(repo, "--status")[1], "Code not read yet") == 1
    code, output = index(repo)
    assert code == 0 and number(output, "Code searched") == 1


def test_progress_is_shown(repo: TestRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    repo.commit_file("a", "a\n")
    seen: list[str] = []
    original: Callable[..., None] = Status.update

    def record(self: Any, text: str, **options: Any) -> None:
        seen.append(text)
        original(self, text, **options)

    monkeypatch.setattr(Status, "update", record)
    assert index(repo)[0] == 0
    assert seen == [
        "Reading commits: 1",
        "Reading code: 0 of 1 commits",
        "Reading code: 1 of 1 commits",
    ]
