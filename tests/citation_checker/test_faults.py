from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from git_repository_historian import ask_command, cli
from git_repository_historian.answerer.models import Answer
from git_repository_historian.citation_checker.remove import REBUILD
from git_repository_historian.llm import ollama as client
from tests.citation_checker.conftest import REASON_CHECK, OneReply, reply, with_id
from tests.conftest import TestRepo
from tests.test_local_patches import damage

WHY = "Why does engine.py exist?"
CANARY = "canary"
MESSAGES = (
    "Add the engine\n\nIt exists because of heavy load.",
    "Tune the engine\n\nThe first version was slow. The second one is fast.",
    "Close the engine\n\nIt leaked files when it stopped.",
)
REPLY = reply(
    {"It was added.": ["C1"], "It was tuned.": ["C2"], "It was closed.": ["C3"]},
    ["C1.2", "C2.2", "C2.3", "C3.2"],
    {"Load was high.": ["C1", "C2"]},
)
ABSENT = "1 commit removed: not found as a commit in Git."
DIFFERS = "1 commit removed: the date or subject differs in Git."
LAST_CHECKED = "Citations checked against Git: "


@dataclass
class Whole:
    repo: TestRepo
    data: Path
    config: Path
    commits: list[str]
    monkeypatch: pytest.MonkeyPatch

    def run(self, *extra: str) -> str:
        result = CliRunner().invoke(cli.app, ["ask", WHY, "--repo", str(self.repo.path), *extra])
        assert result.exit_code == 0, result.output
        return result.output

    def json(self) -> Any:
        return json.loads(self.run("--json"))

    def change_index(self, statement: str, *values: Any) -> None:
        [database] = self.data.rglob("*.db")
        connection = sqlite3.connect(database)
        with connection:
            assert connection.execute(statement, values).rowcount == 1
        connection.close()

    def after(self, stage: str, change: Callable[[Any], Any]) -> None:
        real = getattr(ask_command, stage)

        def wrapped(*given: Any, **named: Any) -> Any:
            found = real(*given, **named)
            changed = change(found)
            return found if changed is None else changed

        self.monkeypatch.setattr(ask_command, stage, wrapped)


@pytest.fixture
def whole(repo: TestRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Whole]:
    data, config = tmp_path / "data", tmp_path / "config"
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setattr(client, "OllamaModel", lambda *_, **__: OneReply(REPLY))
    monkeypatch.setattr(REASON_CHECK, lambda _: True)
    commits = [
        repo.commit_file("engine.py", f"x = {number}\n", message)
        for number, message in enumerate(MESSAGES)
    ]
    found = Whole(repo, data, config, commits, monkeypatch)
    before = found.json()
    assert before["citations"]["status"] == "checked"
    assert [commit["sha"] for commit in before["commits"]] == commits
    assert len(before["reasons"]) == 4 and before["notes"] == []
    yield found


def results(found: Any) -> list[str]:
    return [item["result"] for item in found["citations"]["commits"]]


def quotes(found: Any) -> list[str]:
    return [item["result"] for item in found["citations"]["quotes"]]


def labels(found: Any) -> list[str]:
    return [commit["label"] for commit in found["commits"]]


def assert_commit_removed(whole: Whole, label: str, note: str) -> None:
    lost = {"C2": ("It was tuned.", "Load was high."), "C3": ("It was closed.",)}[label]
    removed, kept = {"C2": (4, 2), "C3": (2, 3)}[label]
    found, screen = whole.json(), whole.run()
    assert labels(found) == [name for name in ("C1", "C2", "C3") if name != label]
    assert found["citations"]["removed"] == removed
    assert note in found["notes"] and REBUILD in found["notes"]
    assert label not in screen
    for output in (json.dumps(found), screen):
        assert CANARY not in output and "It was added." in output
        assert not any(text in output for text in lost)
    last = screen.splitlines()[-1]
    expected = f"2 commits and {kept} quotes match. {removed} statements were removed"
    assert last.startswith(f"{LAST_CHECKED}{expected}")


def test_an_altered_quote_in_the_index(whole: Whole) -> None:
    altered = MESSAGES[1].replace("was slow", f"was {CANARY}")
    whole.change_index(
        "UPDATE commits SET message = ? WHERE sha = ?", altered, bytes.fromhex(whole.commits[1])
    )
    found, screen = whole.json(), whole.run()
    assert results(found) == ["verified"] * 3
    assert quotes(found) == ["verified", "different", "verified", "verified"]
    assert labels(found) == ["C1", "C2", "C3"]
    assert "1 quote removed: the text differs in Git." in found["notes"]
    assert CANARY not in screen and CANARY not in json.dumps(found)
    assert "3 commits and 3 quotes match. 1 statement was removed" in screen.splitlines()[-1]


def test_an_altered_subject_in_the_index(whole: Whole) -> None:
    altered = MESSAGES[1].replace("Tune", CANARY)
    whole.change_index(
        "UPDATE commits SET message = ? WHERE sha = ?", altered, bytes.fromhex(whole.commits[1])
    )
    assert_commit_removed(whole, "C2", DIFFERS)


def test_an_altered_date_in_the_index(whole: Whole) -> None:
    whole.change_index(
        "UPDATE commits SET author_seconds = author_seconds + 86400 WHERE sha = ?",
        bytes.fromhex(whole.commits[2]),
    )
    assert_commit_removed(whole, "C3", DIFFERS)


def test_an_absent_commit_in_the_index_is_never_listed(whole: Whole) -> None:
    whole.change_index(
        "UPDATE commits SET sha = ? WHERE sha = ?",
        bytes.fromhex("1" * 40),
        bytes.fromhex(whole.commits[1]),
    )
    found = whole.json()
    assert [commit["sha"] for commit in found["commits"]] == [whole.commits[0], whole.commits[2]]
    assert results(found) == ["verified", "verified"]
    assert "1111111111" not in whole.run()


@pytest.mark.parametrize("target", ["HEAD^{tree}", "HEAD:engine.py"])
def test_an_index_that_names_something_else_gives_no_answer(whole: Whole, target: str) -> None:
    whole.change_index(
        "UPDATE commits SET sha = ? WHERE sha = ?",
        bytes.fromhex(whole.repo.rev(target)),
        bytes.fromhex(whole.commits[2]),
    )
    result = CliRunner().invoke(cli.app, ["ask", WHY, "--repo", str(whole.repo.path)])
    assert result.exit_code == 1
    assert "Commits" not in result.output and "It was added." not in result.output


@pytest.mark.parametrize("target", ["HEAD^{tree}", "HEAD:engine.py", "note", "1" * 40])
def test_an_answer_that_names_something_else(whole: Whole, target: str) -> None:
    whole.repo.git("tag", "-a", "note", "-m", "note")
    other = whole.repo.rev(target)
    whole.after("answer", lambda found: with_id(found, "C2", other))
    assert_commit_removed(whole, "C2", ABSENT)


def test_a_commit_that_disappears_after_the_evidence_was_read(whole: Whole) -> None:
    path = whole.repo.path / ".git" / "objects" / whole.commits[1][:2] / whole.commits[1][2:]
    content = path.read_bytes()

    def lose(_: Any) -> None:
        if path.exists():
            damage(whole.repo, whole.commits[1], None)

    whole.after("retrieve", lose)
    found = whole.json()
    assert results(found) == ["verified", "missing", "verified"]
    assert labels(found) == ["C1", "C3"]
    path.write_bytes(content)
    assert "4 statements were removed" in whole.run().splitlines()[-1]


def test_a_commit_damaged_after_the_evidence_was_read(whole: Whole) -> None:
    path = whole.repo.path / ".git" / "objects" / whole.commits[1][:2] / whole.commits[1][2:]
    content = path.read_bytes()

    def spoil(_: Any) -> None:
        damage(whole.repo, whole.commits[1], b"not a git object")

    whole.after("retrieve", spoil)
    found = whole.json()
    assert results(found) == ["verified", "unchecked", "verified"]
    assert labels(found) == ["C1", "C2", "C3"]
    path.write_bytes(content)
    screen = whole.run()
    assert "- It was tuned. [C2, not checked]" in screen
    assert "- Load was high. [C1] [C2, not checked]" in screen
    assert "partly checked against Git: 1 of 3 commits could not" in screen.splitlines()[-1]


@pytest.mark.parametrize("number", [1, 3, 9])
def test_a_wrong_sentence_number(whole: Whole, number: int) -> None:
    def shift(found: Answer) -> Answer:
        first, second, _, last = found.reasons
        return replace(found, reasons=(first, replace(second, number=number), last))

    whole.after("answer", shift)
    found = whole.json()
    assert quotes(found) == ["verified", "different", "verified"]
    assert "The first version was slow." not in json.dumps(found)
    assert "The first version was slow." not in whole.run()


def test_a_quote_given_to_another_commit(whole: Whole) -> None:
    def move(found: Answer) -> Answer:
        first, *others = found.reasons
        return replace(found, reasons=(replace(first, commit=whole.commits[2]), *others))

    whole.after("answer", move)
    found = whole.json()
    assert quotes(found) == ["different", "verified", "verified", "verified"]
    assert "heavy load" not in whole.run()


def test_two_commits_with_exchanged_messages(whole: Whole) -> None:
    for number, message in ((1, MESSAGES[2]), (2, MESSAGES[1])):
        whole.change_index(
            "UPDATE commits SET message = ? WHERE sha = ?",
            message,
            bytes.fromhex(whole.commits[number]),
        )
    found = whole.json()
    assert results(found) == ["verified", "different", "different"]
    assert labels(found) == ["C1"]


def test_rules_changed_after_the_evidence_was_read(whole: Whole) -> None:
    def change(_: Any) -> None:
        folder = whole.config / "git-repository-historian"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        saved = folder / "redaction.toml"
        saved.write_text('[[patterns]]\nname = "own"\npattern = "heavy load"\n')
        saved.chmod(0o600)

    whole.after("retrieve", change)
    found = whole.json()
    assert found["citations"]["rules_changed"]
    assert quotes(found) == ["different", "verified", "verified", "verified"]
    assert "heavy load" not in json.dumps(found)
    assert REBUILD not in found["notes"]
    again = whole.json()
    assert not again["citations"]["rules_changed"]
    assert "heavy load" not in json.dumps(again)
