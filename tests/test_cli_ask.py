from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from git_repository_historian import ask_command, cli
from git_repository_historian.answerer.models import (
    Answer,
    CitationResult,
    Citations,
    CitationStatus,
    CommitCheck,
    QuoteCheck,
)
from git_repository_historian.answerer.settings import AnswererSettings
from git_repository_historian.ask_command import NO_SUPPORT, citation_text
from git_repository_historian.citation_checker import check as checker
from git_repository_historian.citation_checker.remove import REBUILD
from git_repository_historian.llm import ollama as client
from git_repository_historian.llm.models import DEFAULT_MODEL
from tests.conftest import TestRepo
from tests.llm.conftest import CHAT, SHOW, FakeOllama, completion, ollama
from tests.redaction.test_wrapper import token

__all__ = ["ollama"]

runner = CliRunner(env={"COLUMNS": "60"})
WHY = "Why does engine.py exist?"
MATCH_TWO = "Citations checked against Git: 2 commits match."
BOTH = "Who owns a.py and what changes together with it?"
REPLY = {
    "facts": [{"text": "The engine was added.", "commits": ["C1"]}],
    "reasons": ["C1.2"],
    "inferences": [{"text": "Load was [probably] high.", "commits": ["C1", "C2"]}],
    "no_reason_found": False,
}


@pytest.fixture(autouse=True)
def data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return tmp_path / "config" / "git-repository-historian"


@pytest.fixture(autouse=True)
def server(ollama: FakeOllama, monkeypatch: pytest.MonkeyPatch) -> FakeOllama:
    def connect(name: str, *, maximum_output: int) -> client.OllamaModel:
        return real(name, address=ollama.address, maximum_output=maximum_output)

    real = client.OllamaModel
    monkeypatch.setattr(client, "OllamaModel", connect)
    ollama.replies[CHAT] = completion(json.dumps(REPLY))
    return ollama


@pytest.fixture
def built(repo: TestRepo) -> list[str]:
    message = "Add the :bug: engine\n\nIt exists because of\nheavy load [now]."
    first = repo.commit_file("engine.py", "x = 1\n", message)
    return [first, repo.commit_file("engine.py", "x = 2\n", "Tune the engine")]


def run(repo: TestRepo, *args: str) -> tuple[int, str]:
    result = runner.invoke(cli.app, ["ask", *args, "--repo", str(repo.path)])
    assert "Traceback" not in result.output
    return result.exit_code, result.output


def as_json(repo: TestRepo, *args: str) -> Any:
    code, output = run(repo, *args, "--json")
    assert code == 0, output
    return json.loads(output)


def test_an_answer_is_shown_in_the_planned_order(repo: TestRepo, built: list[str]) -> None:
    code, output = run(repo, WHY)
    assert code == 0, output
    lines = output.splitlines()
    assert lines[:2] == ["Read as: why it exists", "Searched: engine.py"]
    titles = ["Facts", "Inference", "Commits"]
    assert [line for line in lines if line in titles] == titles
    assert "- The engine was added. [C1]" in lines
    assert '- Stated reason: "It exists because of heavy load [now]." [C1]' in lines
    assert "- Load was [probably] high. [C1, C2]" in lines
    assert any(
        re.fullmatch(rf"C1  {built[0][:10]}  \d{{4}}-\d\d-\d\d  Add the :bug: engine", line)
        for line in lines
    )
    assert f"Model: {DEFAULT_MODEL}, 0 s, 50 tokens read and 20 written." in lines
    text = "Citations checked against Git: 2 commits and 1 quote match."
    assert lines[-1] == f"{text} {NO_SUPPORT}"
    assert "not checked" not in output
    assert "Reason" not in lines and "Notes" not in lines


def test_json_holds_the_whole_answer(repo: TestRepo, built: list[str]) -> None:
    found = as_json(repo, WHY)
    assert (found["question"], found["outcome"], found["writing"]) == (WHY, "retrieved", "written")
    assert found["facts"] == [{"text": "The engine was added.", "commits": [built[0]]}]
    assert found["reasons"][0]["text"] == "It exists because of\nheavy load [now]."
    assert [commit["sha"] for commit in found["commits"]] == built
    assert found["citations"] == {
        "status": "checked",
        "commits": [
            {"commit": sha, "result": "verified", "reachability": "reachable"} for sha in built
        ],
        "quotes": [{"commit": built[0], "number": 2, "result": "verified"}],
        "removed": 0,
        "rules_changed": False,
    }


def test_a_descriptive_sentence_is_not_shown_as_a_reason(
    repo: TestRepo, built: list[str], server: FakeOllama
) -> None:
    server.replies[CHAT] = completion(json.dumps({**REPLY, "reasons": ["C1.1", "C2.1"]}))
    code, output = run(repo, WHY)
    assert code == 0, output
    assert "Stated reason" not in output
    assert "Reason\n- No explicit reason was found in the evidence shown to the model.\n" in output
    assert "- Claims by the model that did not pass the checks: 2." in output
    assert "- The engine was added. [C1]" in output


def test_no_reason_found_is_stated(repo: TestRepo, built: list[str], server: FakeOllama) -> None:
    reply = {"facts": [], "reasons": [], "inferences": [], "no_reason_found": True}
    server.replies[CHAT] = completion(json.dumps(reply))
    code, output = run(repo, WHY)
    assert code == 0, output
    assert "Reason\n- No explicit reason was found in the evidence shown to the model.\n" in output
    assert "Commits\nC1" in output
    assert output.splitlines()[-1] == f"{MATCH_TWO} {NO_SUPPORT}"


def test_no_model_shows_the_key_commits(
    repo: TestRepo, built: list[str], server: FakeOllama
) -> None:
    code, output = run(repo, WHY, "--no-model")
    assert code == 0, output
    assert "No model was used" in output
    assert "Commits\nC1" in output
    assert "Facts" not in output and "Model:" not in output
    assert output.splitlines()[-1] == f"{MATCH_TWO} {NO_SUPPORT}"
    assert server.received == []


def test_a_model_problem_never_fails_the_question(
    repo: TestRepo, built: list[str], server: FakeOllama
) -> None:
    server.status[SHOW] = 404
    code, output = run(repo, WHY, "--model", "other:1b")
    assert code == 0, output
    assert "- other:1b is not installed, so only the key commits are shown.\n" in output
    assert "To fix this, run: ollama pull other:1b\n" in output
    assert "Commits\nC1" in output
    assert server.received[0][2] == {"model": "other:1b"}


def test_counted_parts_need_no_model(repo: TestRepo, server: FakeOllama) -> None:
    for number in range(4):
        repo.write("a.py", f"a{number}\n")
        repo.commit_file("b.py", f"b{number}\n", f"Both {number}")
    code, output = run(repo, BOTH)
    assert code == 0, output
    assert "\nWho has the most history\n- " in output
    assert "\nWhat changes together\n- " in output
    assert re.search(r"- b\.py changed in 4 of the 4 .*\[C\d, C\d\]", output)
    assert "Citations checked against Git: " in output
    assert server.received == []


def test_not_found_and_target_needed(repo: TestRepo, built: list[str], server: FakeOllama) -> None:
    code, output = run(repo, "Why does engin.py exist?")
    assert code == 0, output
    assert "Nothing in the history matches engin.py. 2 commits were searched." in output
    assert "Similar paths: engine.py" in output
    assert "Citations" not in output
    code, output = run(repo, "Who has the most history?")
    assert code == 0, output
    assert "Name a file, folder or topic to answer this." in output
    assert "Citations" not in output
    assert server.received == []


def test_path_and_dates_reach_the_question(repo: TestRepo, built: list[str]) -> None:
    repo.commit_file("other.py", "y\n", "Other")
    dates = ("--since", "2001-02-03", "--until", "2030-01-01")
    code, output = run(repo, "Why does it exist?", "--path", "other.py", *dates, "--no-model")
    assert code == 0, output
    assert "Read as: why it exists, from 2001-02-03, up to 2030-01-01\n" in output
    assert "Searched: other.py\n" in output


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ((WHY, "--since", "soon"), "--since is not an ISO 8601 date"),
        ((WHY, "--model", "a", "--no-model"), "use either --model or --no-model"),
        ((WHY, "--model", " "), "--model needs the name of a model"),
        (("?",), "the question needs at least one letter"),
    ],
)
def test_bad_requests_refused(repo: TestRepo, args: tuple[str, ...], message: str) -> None:
    code, output = run(repo, *args)
    assert code == 1
    assert message in " ".join(output.split())


def test_settings_are_used_and_bad_ones_refused(
    repo: TestRepo, built: list[str], data: Path, server: FakeOllama
) -> None:
    data.mkdir(parents=True)
    settings = data / "answerer.toml"
    settings.write_text("[answerer]\nreply_tokens = 321\n")
    settings.chmod(0o600)
    assert run(repo, WHY)[0] == 0
    assert server.received[-1][2]["max_tokens"] == 321
    settings.write_text("[answerer]\nreply_tokens = 0\n")
    code, output = run(repo, WHY)
    assert code == 1
    assert "answerer.reply_tokens" in output


@pytest.mark.parametrize("stage", ["retrieve", "answer", "check_citations"])
def test_an_interrupted_question(
    repo: TestRepo, built: list[str], stage: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stopped(*_: Any, **__: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(ask_command, stage, stopped)
    code, output = run(repo, WHY)
    assert code == 130
    assert "Interrupted." in output


def test_secrets_and_control_characters_stay_out(repo: TestRepo, server: FakeOllama) -> None:
    code_secret, message = token("C"), token("M")
    text = f"Add \x1b[31mengine {message}\n\nIt \x9b31m exists\x07 because of {message}."
    repo.commit_file("engine.py", f"key = '{code_secret}'\n", text)
    reply = {**REPLY, "facts": [{"text": "Added \x1b[31m\x07.", "commits": ["C1"]}]}
    server.replies[CHAT] = completion(json.dumps({**reply, "inferences": []}))
    for extra in ((), ("--json",)):
        code, output = run(repo, WHY, *extra)
        assert code == 0, output
        assert "because of" in output
        assert not any(char in output for char in "\x1b\x07\x9b")
        assert not any(secret in output for secret in (code_secret, message))
    sent = json.dumps([body for _, _, body in server.received])
    assert not any(secret in sent for secret in (code_secret, message))


def test_the_default_model_is_local(monkeypatch: pytest.MonkeyPatch) -> None:
    used: list[tuple[str, int]] = []
    monkeypatch.setattr(
        client, "OllamaModel", lambda name, *, maximum_output: used.append((name, maximum_output))
    )
    ask_command.local_model(DEFAULT_MODEL, AnswererSettings())
    assert used == [("qwen3:4b", 1024)]


def test_help_names_the_default_model() -> None:
    result = runner.invoke(cli.app, ["ask", "--help"])
    assert DEFAULT_MODEL in result.output


Change = Callable[[Answer], Answer]


def after_answering(monkeypatch: pytest.MonkeyPatch, change: Change) -> None:
    real = ask_command.answer
    monkeypatch.setattr(ask_command, "answer", lambda *given: change(real(*given)))


def altered_quote(found: Answer) -> Answer:
    [quote] = found.reasons
    return replace(found, reasons=(replace(quote, text="canary quote"),))


def altered_subject(found: Answer) -> Answer:
    first, *others = found.commits
    return replace(found, commits=(replace(first, subject="canary subject"), *others))


@pytest.mark.parametrize("extra", [(), ("--json",)])
@pytest.mark.parametrize("change", [altered_quote, altered_subject])
def test_removed_text_is_shown_nowhere(
    repo: TestRepo,
    built: list[str],
    change: Change,
    extra: tuple[str, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    after_answering(monkeypatch, change)
    code, output = run(repo, WHY, *extra)
    assert code == 0, output
    assert "canary" not in output


def test_a_removed_quote_is_reported(
    repo: TestRepo, built: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    after_answering(monkeypatch, altered_quote)
    code, output = run(repo, WHY)
    assert code == 0, output
    assert "- The engine was added. [C1]\n" in output
    assert "Stated reason" not in output
    assert "- 1 quote removed: the text differs in Git.\n" in output
    assert f"- {REBUILD}\n" in output
    assert output.splitlines()[-1] == (
        "Citations checked against Git: 2 commits and 0 quotes match. "
        f"1 statement was removed, see Notes. {NO_SUPPORT}"
    )


def test_a_removed_commit_takes_its_statements_along(
    repo: TestRepo, built: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    after_answering(monkeypatch, altered_subject)
    code, output = run(repo, WHY)
    assert code == 0, output
    assert "C1" not in output and "Facts" not in output and "Inference" not in output
    assert f"Commits\nC2  {built[1][:10]}" in output
    assert "3 statements were removed, see Notes." in output.splitlines()[-1]


def test_the_line_stays_when_every_commit_is_removed(
    repo: TestRepo, built: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def change(found: Answer) -> Answer:
        return replace(found, commits=tuple(replace(x, subject="canary") for x in found.commits))

    after_answering(monkeypatch, change)
    code, output = run(repo, WHY, "--no-model")
    assert code == 0, output
    assert "Commits\n" not in output and "canary" not in output
    assert output.splitlines()[-1] == (
        "Citations checked against Git: 0 commits match. "
        f"2 commits were removed, see Notes. {NO_SUPPORT}"
    )


def test_only_unchecked_commits_are_marked(
    repo: TestRepo, built: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = checker.open_commits

    def opened(*given: Any) -> Any:
        source = real(*given)

        class Partial:
            policy_version = source.policy_version

            def read(self, commits: Any, seconds: float, /) -> Any:
                return tuple(x for x in source.read(commits, seconds) if x.sha != built[1])

        return Partial()

    monkeypatch.setattr(checker, "open_commits", opened)
    code, output = run(repo, WHY)
    assert code == 0, output
    assert "- The engine was added. [C1]\n" in output
    assert "- Load was [probably] high. [C1] [C2, not checked]\n" in output
    assert output.splitlines()[-1] == (
        "Citations partly checked against Git: 1 of 2 commits could not be checked. " + NO_SUPPORT
    )


def test_a_repository_lost_after_answering_never_fails_the_question(
    repo: TestRepo, built: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def change(found: Answer) -> Answer:
        (repo.path / ".git").rename(repo.path / "moved")
        return found

    after_answering(monkeypatch, change)
    code, output = run(repo, WHY)
    assert code == 0, output
    assert "- The engine was added. [C1, not checked]\n" in output
    assert "- Load was [probably] high. [C1, C2, not checked]\n" in output
    assert 'heavy load [now]." [C1, not checked]\n' in output
    assert "- 2 commits not checked against Git: " in output
    assert output.splitlines()[-1] == "Citations could not be checked against Git."


def test_an_unexpected_failure_never_fails_the_question(
    repo: TestRepo, built: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> None:
        raise RuntimeError("canary")

    monkeypatch.setattr(checker, "open_commits", broken)
    code, output = run(repo, WHY)
    assert code == 0, output
    assert output.splitlines()[-1] == "Citations could not be checked against Git."
    assert "canary" not in output
    assert as_json(repo, WHY)["citations"]["status"] == "not_checked"


def test_an_interruption_while_git_is_read(
    repo: TestRepo, built: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def stopped(*_: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(checker, "open_commits", stopped)
    code, output = run(repo, WHY)
    assert code == 130
    assert "Interrupted." in output and "The engine was added" not in output


def test_the_checker_gets_the_repository_and_the_allowed_paths(
    repo: TestRepo, built: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[tuple[Any, ...]] = []
    real = checker.open_commits
    monkeypatch.setattr(checker, "open_commits", lambda *x: given.append(x) or real(*x))
    code, output = run(repo, WHY, "--no-model", "--allow-path", str(tmp_path))
    assert code == 0, output
    [(path, _, options)] = given
    assert (path, options.allow_paths) == (repo.path, (tmp_path,))


OK, HIDDEN = CitationResult.VERIFIED, CitationResult.VERIFIED_WITH_REDACTIONS
GONE, OTHER = CitationResult.MISSING, CitationResult.DIFFERENT
OPEN = CitationResult.UNCHECKED
DONE, PARTLY = CitationStatus.CHECKED, CitationStatus.PARTLY_CHECKED


@pytest.mark.parametrize(
    ("status", "commits", "quotes", "removed", "text"),
    [
        (DONE, [OK], [], 0, "checked against Git: 1 commit matches."),
        (DONE, [OK], [OK], 0, "checked against Git: 1 commit and 1 quote match."),
        (DONE, [OK] * 5, [OK, HIDDEN], 0, "checked against Git: 5 commits and 2 quotes match."),
        (DONE, [HIDDEN, OK], [], 0, "checked against Git: 2 commits match."),
        (
            DONE,
            [OK] * 4 + [GONE],
            [OK, GONE],
            2,
            "checked against Git: 4 commits and 1 quote match. "
            "2 statements were removed, see Notes.",
        ),
        (
            DONE,
            [OK, OTHER],
            [],
            0,
            "checked against Git: 1 commit matches. 1 commit was removed, see Notes.",
        ),
        (
            PARTLY,
            [OPEN] * 3 + [OK] * 2,
            [OPEN],
            0,
            "partly checked against Git: 3 of 5 commits could not be checked.",
        ),
        (
            PARTLY,
            [OPEN, GONE],
            [],
            1,
            "partly checked against Git: 1 of 2 commits could not be checked. "
            "1 statement was removed, see Notes.",
        ),
    ],
)
def test_the_last_line(
    status: CitationStatus,
    commits: list[CitationResult],
    quotes: list[CitationResult],
    removed: int,
    text: str,
) -> None:
    found = Citations(
        status,
        tuple(CommitCheck(str(number), result) for number, result in enumerate(commits)),
        tuple(QuoteCheck("0", number, result) for number, result in enumerate(quotes)),
        removed,
    )
    assert citation_text(found) == f"Citations {text} {NO_SUPPORT}"


def test_every_status_has_its_own_text() -> None:
    texts = {citation_text(Citations(status)) for status in CitationStatus}
    assert len(texts) == len(CitationStatus)
    assert citation_text(Citations()) == "Citations could not be checked against Git."
