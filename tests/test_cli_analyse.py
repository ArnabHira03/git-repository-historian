from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from git_repository_historian import cli
from git_repository_historian.analyse_command import describe
from git_repository_historian.analysers.models import (
    Exclusion,
    ModuleSplitDetail,
    NoteKind,
    RestructureDetail,
)
from git_repository_historian.command_common import plain
from git_repository_historian.store.models import PathKey
from git_repository_historian.wording import NOTE_TEXTS
from tests.conftest import TestRepo
from tests.redaction.test_wrapper import token

runner = CliRunner()


@pytest.fixture(autouse=True)
def data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return tmp_path / "config" / "git-repository-historian"


def analyse(repo: TestRepo, *args: str) -> tuple[int, str]:
    result = runner.invoke(cli.app, ["analyse", *args, "--repo", str(repo.path)])
    assert "Traceback" not in result.output
    return result.exit_code, result.output


def as_json(repo: TestRepo, *args: str) -> Any:
    code, output = analyse(repo, *args, "--json")
    assert code == 0, output
    return json.loads(output)


def author(repo: TestRepo, name: str) -> None:
    repo.env["GIT_AUTHOR_NAME"] = name
    repo.env["GIT_AUTHOR_EMAIL"] = f"{name.lower()}@example.com"


def together(repo: TestRepo, message: str, *paths: str) -> str:
    for path in paths:
        repo.write(path, f"{message} {path}\n")
    return repo.commit(message)


@pytest.fixture
def built(repo: TestRepo) -> dict[str, str]:
    made: dict[str, str] = {}
    author(repo, "Alice")
    for number in range(3):
        made[f"a{number}"] = together(repo, f"a{number}", "src/a.py", "src/b.py")
    author(repo, "Bob")
    made["b0"] = together(repo, "b0", "src/a.py")
    made["two"] = together(repo, "two", "src/b.py")
    repo.write("src/b.py", "a2 src/b.py\n")
    made["back"] = repo.commit(f"Revert two\n\nThis reverts commit {made['two']}.")
    repo.git("tag", "v1.0")
    return made


def test_ownership_table_and_json(repo: TestRepo, built: dict[str, str]) -> None:
    code, output = analyse(repo, "ownership", "src/a.py")
    assert code == 0, output
    assert "Ownership of src/a.py: 4" in output
    assert output.index("Alice") < output.index("Bob")
    assert "the majority is held by 1 person" in output
    assert "Evidence thin, 4 commits behind it" in output
    result = as_json(repo, "ownership", "./src/")
    assert result["folder"] == "src"
    assert {
        owner["person"]["name"]: owner["commits"]["unweighted"] for owner in result["owners"]
    } == {"Alice": 3, "Bob": 3}
    assert result["evidence"]["level"] == "fair"
    assert result["evidence"]["left_out"]["bulk"] == 0
    assert result["evidence"]["stamp"]["revision"] >= 1


def test_ownership_limit_shows_how_many_are_hidden(repo: TestRepo, built: dict[str, str]) -> None:
    code, output = analyse(repo, "ownership", "src/a.py", "--limit", "1")
    assert code == 0, output
    assert "Showing 1 of 2 people" in output
    assert "Bob" not in output


def test_cochange_partners_and_pairs(repo: TestRepo, built: dict[str, str]) -> None:
    code, output = analyse(repo, "cochange", "src/a.py")
    assert code == 0, output
    assert "Files that change with src/a.py: 4" in output
    assert "src/b.py" in output
    found = as_json(repo, "cochange", "src", "--pairs")
    assert [(pair["first"]["text"], pair["second"]["text"]) for pair in found["pairs"]] == [
        ("src/a.py", "src/b.py")
    ]
    assert found["pairs"][0]["shared"]["unweighted"] == 3
    assert as_json(repo, "cochange", "src/a.py", "--minimum-shared", "4")["found"] == 0


def test_events_timeline(repo: TestRepo, built: dict[str, str]) -> None:
    code, output = analyse(repo, "events")
    assert code == 0, output
    assert "Events in the whole repository" in output
    assert f"reverts {built['two'][:10]}" in output
    assert "Large change: did not run;" in output
    assert "Too few eligible commits to run: 6." in output
    found = as_json(repo, "events", "src", "--detector", "revert", "--detector", "release")
    assert [item["detector"] for item in found["detections"]] == ["revert", "release"]
    assert [moment["event"]["detector"] for moment in found["timeline"]] == ["revert", "release"]
    assert found["timeline"][0]["links"] == [
        {"kind": "reverts", "commit": built["back"], "target": built["two"]}
    ]


def test_dates_filter_commits(repo: TestRepo, built: dict[str, str]) -> None:
    result = as_json(repo, "ownership", "src/a.py", "--until", "2000-01-01")
    assert result["commits"]["unweighted"] == 0
    later = as_json(repo, "ownership", "src/a.py", "--since", "2000-01-01T00:00:00+05:30")
    assert later["commits"]["unweighted"] == 4


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("ownership", "missing"), "no file or folder named missing"),
        (("ownership", "."), "name a file or folder"),
        (("cochange", "src/a.py", "--pairs"), "--pairs needs a folder"),
        (("events", "--detector", "ownership"), "ownership is not a detector"),
        (("ownership", "src", "--since", "soon"), "--since is not an ISO 8601 date"),
    ],
)
def test_bad_requests_refused(
    repo: TestRepo, built: dict[str, str], args: tuple[str, ...], message: str
) -> None:
    code, output = analyse(repo, *args)
    assert code == 1
    assert message in output


def test_bad_settings_refused(repo: TestRepo, built: dict[str, str], data: Path) -> None:
    data.mkdir(parents=True)
    settings = data / "analysers.toml"
    settings.write_text("[analysers]\nbulk_files = 0\n")
    settings.chmod(0o600)
    code, output = analyse(repo, "ownership", "src")
    assert code == 1
    assert "analysers.bulk_files" in output


def test_hidden_paths_shown_by_fingerprint(repo: TestRepo) -> None:
    secret = token("P")
    for number in range(3):
        together(repo, f"c{number}", "src/a.py", f"src/{secret}.txt")
    code, output = analyse(repo, "cochange", "src/a.py")
    assert code == 0, output
    assert secret not in output
    assert "hidden path " in output


def test_every_note_has_a_text() -> None:
    assert NOTE_TEXTS.keys() == set(NoteKind)


def test_describe_and_plain() -> None:
    assert describe(RestructureDetail(5, 8, 0.625)) == "5 of 8 changes are renames"
    assert (
        describe(ModuleSplitDetail("core", ("db", "net"), 5))
        == "core/ split into db/, net/ (5 files)"
    )
    assert plain({Exclusion.BULK: (PathKey("a"),), "x": frozenset({2, 1})}) == {
        "bulk": [{"text": "a", "fingerprint": None}],
        "x": [1, 2],
    }
