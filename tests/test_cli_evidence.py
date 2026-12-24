from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from git_repository_historian import cli, evidence_command
from git_repository_historian.evidence_command import INTERNAL, STOP_TEXTS
from git_repository_historian.retriever.models import (
    Intent,
    Note,
    NoteKind,
    RequirementKind,
    Retrieval,
    StopReason,
    Target,
    TargetKind,
)
from git_repository_historian.store.models import PathKey
from git_repository_historian.wording import (
    INTENT_TEXTS,
    REQUIREMENT_TEXTS,
    RETRIEVER_NOTE_TEXTS,
    note_text,
    target_text,
)
from tests.conftest import TestRepo
from tests.redaction.test_wrapper import token

runner = CliRunner(env={"COLUMNS": "200"})
WHY = "Why does engine.py exist?"


@pytest.fixture(autouse=True)
def data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return tmp_path / "config" / "git-repository-historian"


def evidence(repo: TestRepo, *args: str) -> tuple[int, str]:
    result = runner.invoke(cli.app, ["evidence", *args, "--repo", str(repo.path)])
    assert "Traceback" not in result.output
    return result.exit_code, result.output


def as_json(repo: TestRepo, *args: str) -> Any:
    code, output = evidence(repo, *args, "--json")
    assert code == 0, output
    return json.loads(output)


@pytest.fixture
def built(repo: TestRepo) -> list[str]:
    commits = [repo.commit_file("engine.py", "x = 1\n", "Add the engine")]
    commits.extend(
        repo.commit_file("engine.py", f"x = {number}\n", f"Tune {number}") for number in range(2, 5)
    )
    commits.append(repo.commit_file("engine.py", "x = 9\n", "Double it [now] because of load"))
    return commits


def test_a_question_shows_ranked_commits(repo: TestRepo, built: list[str]) -> None:
    code, output = evidence(repo, WHY)
    assert code == 0, output
    assert "Read as why it exists\n" in output
    assert "Searched engine.py" in output
    assert "Double it [now] because of load" in output
    assert built[0][:10] in output and built[0][:11] not in output
    assert "possible reason (because)" in output
    assert "Read 5 commits and stopped because every requirement was met." in output
    assert "not that an answer is correct" in output


def test_limit_only_changes_the_rows_shown(repo: TestRepo, built: list[str]) -> None:
    code, output = evidence(repo, WHY, "--limit", "2")
    assert code == 0, output
    assert "Showing 2 of 5 commits" in output
    assert "Tune 2" not in output
    assert len(as_json(repo, WHY, "--limit", "2")["items"]) == 5


@pytest.mark.parametrize("question", [WHY, "Why does engin.py exist?", "Who has the most history?"])
def test_output_leaves_out_internal_values(repo: TestRepo, built: list[str], question: str) -> None:
    names = {item.name for item in dataclasses.fields(Retrieval)}
    assert names > INTERNAL
    assert as_json(repo, question).keys() == names - INTERNAL
    for extra in ((), ("--json",)):
        _, output = evidence(repo, question, *extra)
        assert "repository_id" not in output


def test_json_holds_the_whole_result(repo: TestRepo, built: list[str]) -> None:
    found = as_json(repo, WHY)
    assert (found["outcome"], found["stop"], found["commits_read"]) == (
        "retrieved",
        "requirements_met",
        5,
    )
    assert found["question"] == WHY
    assert found["plan"]["intents"] == ["why_exists"]
    first = found["items"][0]
    assert first["verification"] == "verified"
    assert first["positions"].keys() <= {"message", "content"}
    assert first["patch"]["files"][0]["hunks"][0]["lines"]
    assert {item["status"] for item in found["requirements"]} == {"met"}


def test_not_found_and_target_needed(repo: TestRepo, built: list[str]) -> None:
    code, output = evidence(repo, "Why does engin.py exist?")
    assert code == 0, output
    assert "Nothing found for engin.py in 5 commits." in output
    assert "Similar paths: engine.py" in output
    code, output = evidence(repo, "Who has the most history?")
    assert code == 0, output
    assert "Name a file, folder or topic" in output
    assert as_json(repo, "Who has the most history?")["outcome"] == "target_needed"


def test_ownership_and_partners_are_shown(repo: TestRepo) -> None:
    for number in range(4):
        repo.write("a.py", f"a{number}\n")
        repo.commit_file("b.py", f"b{number}\n", f"Both {number}")
    code, output = evidence(repo, "Who owns a.py and what changes together with it?")
    assert code == 0, output
    assert re.search(r"Most history in a\.py \(recent work counts more\): \S.* 4 \(", output)
    _, every = evidence(repo, "Who has the most commits of all time in a.py?")
    assert "Most history in a.py (all of history counts equally): " in every
    assert "Changes together with a.py: b.py 4" in output
    assert "are in brackets" in output


def test_path_and_dates_reach_the_question(repo: TestRepo, built: list[str]) -> None:
    repo.commit_file("other.py", "y\n", "Other")
    args = ("Why does it exist?", "--path", "other.py", "--since", "2001-02-03", "--until")
    code, output = evidence(repo, *args, "2030-01-01")
    assert code == 0, output
    assert "Searched other.py" in output
    assert "from 2001-02-03, up to 2030-01-01" in output


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ((WHY, "--since", "soon"), "--since is not an ISO 8601 date"),
        (("?",), "the question needs at least one letter"),
    ],
)
def test_bad_requests_refused(repo: TestRepo, args: tuple[str, ...], message: str) -> None:
    code, output = evidence(repo, *args)
    assert code == 1
    assert message in output


def test_bad_settings_refused(repo: TestRepo, built: list[str], data: Path) -> None:
    data.mkdir(parents=True)
    settings = data / "retriever.toml"
    settings.write_text("[retriever]\nbatch_commits = 0\n")
    settings.chmod(0o600)
    code, output = evidence(repo, WHY)
    assert code == 1
    assert "retriever.batch_commits" in output


def test_an_interrupted_question(repo: TestRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    def stopped(*_: Any, **__: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(evidence_command, "retrieve", stopped)
    code, output = evidence(repo, WHY)
    assert code == 130
    assert "Interrupted." in output


def test_secrets_and_control_characters_stay_out(repo: TestRepo) -> None:
    code_secret, message, name = token("C"), token("M"), token("N")
    repo.commit_file("engine.py", f"key = '{code_secret}'\n", f"Add \x1b[31mengine {message}")
    repo.write(f"{name}.py", "import engine\n")
    repo.commit_file("engine.py", "x\n", "Use \x9b31m engine\x07 because of tests")
    for extra in ((), ("--json",)):
        code, output = evidence(repo, WHY, *extra)
        assert code == 0, output
        assert not any(secret in output for secret in (code_secret, message, name))
        assert not any(char in output for char in "\x1b\x07\x9b")


def test_every_value_has_a_text() -> None:
    assert INTENT_TEXTS.keys() == set(Intent)
    assert REQUIREMENT_TEXTS.keys() == set(RequirementKind)
    assert STOP_TEXTS.keys() == set(StopReason)
    assert RETRIEVER_NOTE_TEXTS.keys() == set(NoteKind)


def test_targets_and_notes_in_words() -> None:
    topic = Target(TargetKind.TOPIC, "retry")
    file = Target(TargetKind.FILE, path=PathKey("new.py"))
    assert target_text(topic) == 'topic "retry"'
    assert target_text(Target(TargetKind.FOLDER, "src")) == "src/"
    assert target_text(Target(TargetKind.FILE, path=PathKey(None, "abc"))) == "hidden path abc"
    assert note_text(Note(NoteKind.RENAMED, target=file, asked="old.py")) == (
        "old.py is now called new.py."
    )
    assert note_text(Note(NoteKind.NO_TOPIC_FILES, target=topic)) == (
        'No file represents topic "retry" well enough to analyse.'
    )
    assert note_text(Note(NoteKind.WHOLE_FILE, 2, topic)) == (
        'Findings for topic "retry" cover 2 whole files, not only the topic.'
    )
    assert note_text(Note(NoteKind.SEARCH_CUT, 200)) == (
        "A search matched more than 200 commits, so some are left out."
    )
