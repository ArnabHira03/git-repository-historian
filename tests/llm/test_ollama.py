from __future__ import annotations

from typing import Any

import pytest

from git_repository_historian.llm.errors import Failure, ModelError
from git_repository_historian.llm.ollama import ADDRESS, SENT_HEADERS, OllamaModel
from tests.llm.conftest import CHAT, LOAD, NAME, RUNNING, SHOW, FakeOllama, completion
from tests.redaction.test_enforcement import PACKAGE

SCHEMA = {
    "type": "object",
    "properties": {"subject": {"type": "string"}},
    "required": ["subject"],
    "additionalProperties": False,
}


def failing(model: OllamaModel) -> ModelError:
    with pytest.raises(ModelError) as caught:
        model.ask("Name the subject.", "Who knows billing?", SCHEMA)
    return caught.value


def test_a_reply_carries_its_tokens_and_time(model: OllamaModel) -> None:
    reply = model.ask("Name the subject.", "Who knows billing?", SCHEMA)
    assert reply.data == {"subject": "billing"}
    assert (reply.model, reply.input_tokens, reply.output_tokens) == (NAME, 50, 20)
    assert reply.seconds > 0


def test_the_request_has_the_expected_form(ollama: FakeOllama, model: OllamaModel) -> None:
    model.ask("Name the subject.", "Who knows billing?", SCHEMA)
    assert ollama.received[-1][0] == CHAT
    assert ollama.received[-1][2] == {
        "model": NAME,
        "messages": [
            {"role": "system", "content": "Name the subject."},
            {"role": "user", "content": "Who knows billing?"},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "reply", "strict": True, "schema": SCHEMA},
        },
        "reasoning_effort": "none",
        "max_tokens": 1024,
        "temperature": 0,
        "presence_penalty": 0,
        "seed": 7,
    }


def test_the_model_is_checked_and_loaded_once(ollama: FakeOllama, model: OllamaModel) -> None:
    assert model.context() == 20480
    model.ask("a", "b", SCHEMA)
    model.ask("a", "b", SCHEMA)
    assert ollama.paths == [SHOW, LOAD, RUNNING, CHAT, CHAT]
    assert ollama.received[1][2] == {"model": NAME, "stream": False}


@pytest.mark.parametrize("field", ["remote_model", "remote_host"])
def test_a_remote_model_is_refused_before_anything_is_sent(
    ollama: FakeOllama, model: OllamaModel, field: str
) -> None:
    ollama.replies[SHOW] = {field: "elsewhere"}
    assert failing(model).failure is Failure.REMOTE_MODEL
    assert ollama.paths == [SHOW]


def test_a_name_without_a_tag_means_the_latest(ollama: FakeOllama) -> None:
    ollama.replies[RUNNING] = {
        "models": [
            {"name": NAME, "context_length": 1},
            {"name": "team/Small:latest", "context_length": 4096},
        ]
    }
    assert OllamaModel("team/small", address=ollama.address).context() == 4096


@pytest.mark.parametrize(
    "running",
    [
        {},
        {"models": None},
        {"models": []},
        {"models": ["x"]},
        {"models": [{"name": "other:1b", "context_length": 9}]},
        {"models": [{"name": NAME}]},
        {"models": [{"name": NAME, "context_length": 0}]},
        {"models": [{"name": NAME, "context_length": "20480"}]},
        [],
    ],
)
def test_an_unknown_context_is_never_guessed(
    ollama: FakeOllama, model: OllamaModel, running: Any
) -> None:
    ollama.replies[RUNNING] = running
    assert failing(model).failure is Failure.INVALID_REPLY
    assert CHAT not in ollama.paths


def test_openai_and_proxy_settings_are_ignored(
    ollama: FakeOllama, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("OPENAI_API_KEY", "OPENAI_ORG_ID", "OPENAI_PROJECT_ID"):
        monkeypatch.setenv(name, "leak")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "X-Other: leak")
    for name in ("OPENAI_BASE_URL", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    OllamaModel(address=ollama.address).ask("a", "b", SCHEMA)
    assert len(ollama.received) == 4
    for _, headers, _ in ollama.received:
        assert set(headers) <= SENT_HEADERS
        assert "leak" not in str(headers)


@pytest.mark.parametrize(
    ("path", "status", "failure"),
    [
        (SHOW, 404, Failure.MODEL_MISSING),
        (LOAD, 500, Failure.UNAVAILABLE),
        (CHAT, 307, Failure.REQUEST_REFUSED),
        (CHAT, 400, Failure.REQUEST_REFUSED),
        (CHAT, 404, Failure.MODEL_MISSING),
        (CHAT, 503, Failure.UNAVAILABLE),
    ],
)
def test_refusals_are_named_and_tried_once(
    ollama: FakeOllama, model: OllamaModel, path: str, status: int, failure: Failure
) -> None:
    ollama.status[path] = status
    ollama.headers = {"location": f"{ollama.address}{SHOW}"} if status == 307 else {}
    ollama.replies[path] = {"error": {"message": "private text"}}
    error = failing(model)
    assert error.failure is failure
    assert "private" not in str(error)
    assert ollama.paths[-1] == path
    assert ollama.paths.count(path) == 1


def test_a_missing_model_names_the_command(ollama: FakeOllama, model: OllamaModel) -> None:
    ollama.status[SHOW] = 404
    assert failing(model).command == f"ollama pull {NAME}"


def test_ollama_not_running_names_the_command() -> None:
    error = failing(OllamaModel(address="http://127.0.0.1:1", seconds=2))
    assert (error.failure, error.command) == (Failure.UNREACHABLE, "ollama serve")


@pytest.mark.parametrize("path", [LOAD, CHAT])
def test_a_slow_reply_is_stopped(ollama: FakeOllama, path: str) -> None:
    ollama.wait[path] = 1
    model = OllamaModel(address=ollama.address, seconds=0.3)
    assert failing(model).failure is Failure.TIMED_OUT


CUT = completion()
CUT["choices"][0]["finish_reason"] = "length"


@pytest.mark.parametrize(
    "body",
    [
        completion("not json"),
        completion("[1]"),
        completion(None),
        completion(choices=[]),
        completion(usage=None),
        CUT,
        [],
        "text",
        None,
        b"<html>",
    ],
)
def test_unusable_replies_are_invalid(ollama: FakeOllama, model: OllamaModel, body: Any) -> None:
    ollama.replies[CHAT] = body
    assert failing(model).failure is Failure.INVALID_REPLY


@pytest.mark.parametrize(
    "address",
    [
        ADDRESS,
        "http://localhost",
        "http://localhost:11434/",
        "http://127.0.0.2:80",
        "http://[::1]:11434",
    ],
)
def test_addresses_on_this_computer_are_accepted(address: str) -> None:
    OllamaModel(address=address)


@pytest.mark.parametrize(
    "address",
    [
        "",
        "127.0.0.1:11434",
        "http://192.168.1.4:11434",
        "http://0.0.0.0:11434",
        "http://ollama.com",
        "http://localhost.example.com",
        "http://127.0.0.1@example.com",
        "http://user@127.0.0.1",
        "https://127.0.0.1",
        "http://127.0.0.1/v1",
        "http://127.0.0.1?x=1",
        "http://127.0.0.1:99999",
        "http://[::1",
    ],
)
def test_other_addresses_are_refused(address: str) -> None:
    with pytest.raises(ModelError) as caught:
        OllamaModel(address=address)
    assert caught.value.failure is Failure.ADDRESS_REFUSED


def test_only_the_ollama_module_uses_the_client_package() -> None:
    users = {
        path.relative_to(PACKAGE).as_posix()
        for path in PACKAGE.rglob("*.py")
        if any(
            line.startswith(("import openai", "from openai"))
            for line in map(str.strip, path.read_text(encoding="utf-8").splitlines())
        )
    }
    assert users == {"llm/ollama.py"}
