from __future__ import annotations

import re
import signal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from git_repository_historian import cli
from tests.conftest import TestRepo

runner = CliRunner()


def invoke(*args: str) -> tuple[int, str]:
    result = runner.invoke(cli.app, list(args), terminal_width=200)
    return result.exit_code, result.output


def commit_count(output: str) -> int:
    match = re.search(r"Commits\s+(\d+)", output)
    assert match is not None
    return int(match.group(1))


def test_cli_empty_repository(repo: TestRepo) -> None:
    code, output = invoke("inspect", str(repo.path))
    assert code == 0, output
    assert re.search(r"Empty\s+yes", output)
    assert commit_count(output) == 0
    assert "head_fallback" in output


def test_cli_history_count_and_privacy(repo: TestRepo, tmp_path: Path) -> None:
    secret_env = dict(
        repo.env,
        GIT_AUTHOR_NAME="Hidden Person",
        GIT_AUTHOR_EMAIL="hidden@secret.example",
    )
    private = TestRepo(repo.path, secret_env)
    private.commit_file("code.py", "SECRET_CODE = 1\n", "SECRET-MESSAGE one")
    private.commit_file("code.py", "SECRET_CODE = 2\n", "SECRET-MESSAGE two")
    private.git("checkout", "-q", "-b", "side")
    private.commit_file("side.py", "SIDE_CODE = 3\n", "SECRET-MESSAGE side")
    private.git("checkout", "-q", "main")
    private.git_bytes("tag", "-a", "v1", "-m", "TAG-SECRET-MESSAGE")
    private.commit_file(
        ".mailmap", "Mapped Secret <mapped@secret.example> <hidden@secret.example>\n"
    )
    copy_path = tmp_path / "copy"
    private.git_bytes("clone", "-q", f"file://{repo.path}", str(copy_path))
    copy = TestRepo(copy_path, secret_env)
    copy.git("checkout", "-q", "-b", "local-work")
    copy.commit_file("local.py", "LOCAL = 1\n", "SECRET-MESSAGE local")
    code, output = invoke("inspect", str(copy.path))
    assert code == 0, output
    expected = int(copy.git("rev-list", "--count", "HEAD", "--branches", "--remotes", "--tags"))
    assert commit_count(output) == expected
    assert re.search(r"Branches\s+2", output)
    assert re.search(r"Tags\s+1", output)
    assert "remote_default" in output
    assert "Read time" in output
    for secret in ("SECRET", "Hidden", "hidden@", "Mapped", "mapped@", "SIDE_CODE", "LOCAL ="):
        assert secret not in output


def test_cli_not_a_repository(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    code, output = invoke("inspect", str(folder))
    assert code == 1
    assert "Error" in output
    assert "Traceback" not in output


def test_cli_access_refusal_lists_references(repo: TestRepo, tmp_path: Path) -> None:
    repo.commit_file("a.txt", "a\n")
    outside = tmp_path / "outside-objects"
    outside.mkdir()
    alternates = repo.path / ".git" / "objects" / "info" / "alternates"
    alternates.parent.mkdir(parents=True, exist_ok=True)
    alternates.write_text(str(outside) + "\n")
    code, output = invoke("inspect", str(repo.path))
    assert code == 1
    assert "alternates" in output
    assert "--allow-path" in output
    code, output = invoke("inspect", str(repo.path), "--allow-path", str(outside))
    assert code == 0, output


def test_cli_interrupt_is_normal_exit(repo: TestRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupted(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "LocalGitReader", interrupted)
    code, output = invoke("inspect", str(repo.path))
    assert code == cli.INTERRUPTED_EXIT
    assert "Traceback" not in output


def test_sigterm_handler_raises_interrupt() -> None:
    with pytest.raises(KeyboardInterrupt):
        cli._interrupt(signal.SIGTERM, None)


def test_main_restores_sigterm(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []
    monkeypatch.setattr(cli, "app", lambda: seen.append(signal.getsignal(signal.SIGTERM)))
    before = signal.getsignal(signal.SIGTERM)
    cli.main()
    assert seen == [cli._interrupt]
    assert signal.getsignal(signal.SIGTERM) == before
