from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

GIT = "/usr/bin/git"
BASE_EPOCH = 1_700_000_000


class TestRepo:
    __test__ = False

    def __init__(self, path: Path, env: dict[str, str]) -> None:
        self.path = path
        self.env = env
        self.clock = 0

    def git_bytes(self, *args: str, input: bytes | None = None, cwd: Path | None = None) -> bytes:
        result = subprocess.run(
            [GIT, *args],
            cwd=cwd or self.path,
            env=self.env,
            input=input,
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            raise AssertionError(
                f"git {' '.join(args)} failed: {result.stderr.decode(errors='replace')}"
            )
        return result.stdout

    def git(self, *args: str, input: str | None = None) -> str:
        data = self.git_bytes(*args, input=None if input is None else input.encode())
        return data.decode().strip()

    def write(self, path: str, content: str | bytes) -> Path:
        target = self.path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            target.write_text(content)
        else:
            target.write_bytes(content)
        return target

    def tick(self) -> str:
        self.clock += 60
        return f"{BASE_EPOCH + self.clock} +0000"

    def commit(
        self, message: str = "commit", *, all_files: bool = True, allow_empty: bool = False
    ) -> str:
        if all_files:
            self.git("add", "-A")
        stamp = self.tick()
        env = dict(self.env, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
        args = [GIT, "commit", "-q", "-m", message]
        if allow_empty:
            args.append("--allow-empty")
        subprocess.run(args, cwd=self.path, env=env, check=True, capture_output=True)
        return self.git("rev-parse", "HEAD")

    def commit_file(self, path: str, content: str | bytes, message: str | None = None) -> str:
        self.write(path, content)
        return self.commit(message or f"change {path}")

    def merge(self, *branches: str, message: str = "merge", strategy: str | None = None) -> str:
        stamp = self.tick()
        env = dict(self.env, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
        args = [GIT, "merge", "--no-ff", "-q", "-m", message]
        if strategy:
            args += ["-s", strategy]
        subprocess.run([*args, *branches], cwd=self.path, env=env, check=True, capture_output=True)
        return self.git("rev-parse", "HEAD")

    def rev(self, name: str = "HEAD") -> str:
        return self.git("rev-parse", name)


def isolated_git_env(home: Path) -> dict[str, str]:
    home.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": str(home / ".gitconfig"),
        "GIT_AUTHOR_NAME": "Test Author",
        "GIT_AUTHOR_EMAIL": "author@example.com",
        "GIT_COMMITTER_NAME": "Test Committer",
        "GIT_COMMITTER_EMAIL": "committer@example.com",
        "GIT_AUTHOR_DATE": f"{BASE_EPOCH} +0000",
        "GIT_COMMITTER_DATE": f"{BASE_EPOCH} +0000",
        "LC_ALL": "C",
        "TZ": "UTC",
    }
    (home / ".gitconfig").write_text(
        '[init]\n\tdefaultBranch = main\n[protocol "file"]\n\tallow = always\n'
    )
    return env


@pytest.fixture
def git_env(tmp_path: Path) -> dict[str, str]:
    return isolated_git_env(tmp_path / "home")


@pytest.fixture
def make_repo(tmp_path: Path, git_env: dict[str, str]) -> Iterator[Callable[..., TestRepo]]:
    def factory(name: str = "repo", *, bare: bool = False, object_format: str = "sha1") -> TestRepo:
        path = tmp_path / name
        args = [GIT, "init", "-q", f"--object-format={object_format}"]
        if bare:
            args.append("--bare")
        subprocess.run([*args, str(path)], env=git_env, check=True, capture_output=True)
        return TestRepo(path, git_env)

    yield factory


@pytest.fixture
def repo(make_repo: Callable[..., TestRepo]) -> TestRepo:
    return make_repo()
