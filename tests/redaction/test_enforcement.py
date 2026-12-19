from __future__ import annotations

import ast
from pathlib import Path

import pytest
from mypy import api

import git_repository_historian

PACKAGE = Path(git_repository_historian.__file__).parent
READER_USERS = {"cli.py"}
SEAL_USERS = {"redaction/models.py", "redaction/convert.py", "redaction/restore.py"}


def names_used(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.alias):
            found.update(node.name.split("."))
    return found


def users_of(name: str) -> set[str]:
    return {
        path.relative_to(PACKAGE).as_posix()
        for path in PACKAGE.rglob("*.py")
        if name in names_used(path)
    }


def test_only_redaction_and_cli_use_the_raw_reader() -> None:
    outside = {
        user
        for user in users_of("LocalGitReader")
        if not user.startswith(("reader/", "redaction/"))
    }
    assert outside <= READER_USERS


def test_only_the_converter_and_restore_create_redacted_values() -> None:
    assert users_of("SEAL") <= SEAL_USERS


TYPED_USE = """
from git_repository_historian.models import Commit, Message
from git_repository_historian.redaction.models import (
    ExternalCommit,
    ExternalText,
    RedactedCommit,
    RedactedText,
)


def store(commit: RedactedCommit, text: RedactedText) -> None: ...


def send(commit: ExternalCommit, text: ExternalText) -> None: ...


def use(
    raw: Commit,
    message: Message,
    local: RedactedCommit,
    text: RedactedText,
    external: ExternalCommit,
    outgoing: ExternalText,
) -> None:
    {call}
"""


@pytest.mark.parametrize(
    ("call", "accepted"),
    [
        ("store(local, text)", True),
        ("send(external, outgoing)", True),
        ("store(raw, text)", False),
        ("store(local, message)", False),
        ("store(local, 'raw')", False),
        ("store(external, text)", False),
        ("send(local, outgoing)", False),
        ("send(external, text)", False),
        ("RedactedText(text='raw')", False),
    ],
)
def test_type_checker_separates_raw_local_and_external(
    call: str, accepted: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MYPYPATH", str(PACKAGE.parent))
    source = tmp_path / "use.py"
    source.write_text(TYPED_USE.replace("{call}", call), encoding="utf-8")
    report, problems, status = api.run(
        [
            "--strict",
            "--config-file=",
            f"--cache-dir={tmp_path.parent / 'mypy-cache'}",
            str(source),
        ]
    )
    assert problems == ""
    assert (status == 0) is accepted, report
    if not accepted:
        assert "[arg-type]" in report or "[call-arg]" in report, report
