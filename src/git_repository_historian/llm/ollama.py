from __future__ import annotations

import json
import time
from collections.abc import Mapping
from ipaddress import ip_address
from typing import Any, Final
from urllib.parse import urlsplit

import openai
from openai.types.chat import ChatCompletion

from git_repository_historian.llm.errors import Failure, ModelError
from git_repository_historian.llm.models import Reply

ADDRESS: Final = "http://127.0.0.1:11434"
MODEL: Final = "qwen3.5:4b"
SECONDS: Final = 300.0
MAXIMUM_OUTPUT: Final = 1024
SEED: Final = 7
SENT_HEADERS: Final = frozenset(
    {
        "accept",
        "accept-encoding",
        "connection",
        "content-length",
        "content-type",
        "host",
        "user-agent",
    }
)


class OllamaModel:
    def __init__(
        self,
        model: str = MODEL,
        *,
        address: str = ADDRESS,
        seconds: float = SECONDS,
        maximum_output: int = MAXIMUM_OUTPUT,
    ) -> None:
        self._model = model
        self._maximum_output = maximum_output
        self._context: int | None = None
        self._server = openai.OpenAI(
            api_key="ollama",
            base_url=_loopback(address),
            timeout=seconds,
            max_retries=0,
            http_client=openai.DefaultHttpxClient(
                follow_redirects=False,
                trust_env=False,
                event_hooks={"request": [_only_expected]},
            ),
        )
        self._chat = self._server.with_options(base_url=f"{_loopback(address)}/v1")

    def context(self) -> int:
        if self._context is None:
            self._check_local()
            self._call("/api/generate", {"model": self._model, "stream": False})
            self._context = self._loaded_context()
        return self._context

    def ask(self, instruction: str, text: str, schema: Mapping[str, Any]) -> Reply:
        self.context()
        started = time.perf_counter()
        try:
            found = self._chat.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": instruction},
                    {"role": "user", "content": text},
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": "reply", "strict": True, "schema": dict(schema)},
                },
                reasoning_effort="none",
                max_tokens=self._maximum_output,
                temperature=0,
                presence_penalty=0,
                seed=SEED,
            )
        except (openai.OpenAIError, ValueError) as error:
            raise self._failure(error) from None
        return _reply(found, time.perf_counter() - started)

    def _check_local(self) -> None:
        shown = self._call("/api/show", {"model": self._model})
        if shown.get("remote_model") or shown.get("remote_host"):
            raise ModelError(
                Failure.REMOTE_MODEL,
                f"{self._model} runs on another computer, so no history was sent to it",
            )

    def _loaded_context(self) -> int:
        running = self._call("/api/ps").get("models")
        wanted = _tagged(self._model)
        for item in running if isinstance(running, list) else ():
            if isinstance(item, dict) and _tagged(str(item.get("name"))) == wanted:
                size = item.get("context_length")
                if type(size) is int and size > 0:
                    return size
        raise ModelError(
            Failure.INVALID_REPLY, f"Ollama did not say how much text {self._model} can read"
        )

    def _call(self, path: str, body: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
        try:
            if body is None:
                found = self._server.get(path, cast_to=object)
            else:
                found = self._server.post(path, body=body, cast_to=object)
        except (openai.OpenAIError, ValueError) as error:
            raise self._failure(error) from None
        if not isinstance(found, dict):
            raise ModelError(Failure.INVALID_REPLY, "Ollama sent a reply that could not be read")
        return found

    def _failure(self, error: Exception) -> ModelError:
        if isinstance(error, openai.APITimeoutError):
            return ModelError(Failure.TIMED_OUT, f"{self._model} did not answer in time")
        if isinstance(error, openai.APIConnectionError):
            return ModelError(Failure.UNREACHABLE, "Ollama is not running", command="ollama serve")
        if not isinstance(error, openai.APIStatusError):
            return ModelError(Failure.INVALID_REPLY, "Ollama sent a reply that could not be read")
        status = error.status_code
        if status == 404:
            return ModelError(
                Failure.MODEL_MISSING,
                f"{self._model} is not installed",
                command=f"ollama pull {self._model}",
            )
        if status >= 500:
            return ModelError(Failure.UNAVAILABLE, f"Ollama could not run the model ({status})")
        return ModelError(Failure.REQUEST_REFUSED, f"Ollama refused the request ({status})")


def _reply(found: ChatCompletion, seconds: float) -> Reply:
    choice = found.choices[0] if getattr(found, "choices", None) else None
    if choice is None or found.usage is None:
        raise ModelError(Failure.INVALID_REPLY, "Ollama sent an incomplete reply")
    if choice.finish_reason != "stop":
        raise ModelError(Failure.INVALID_REPLY, "the model's reply was cut short")
    try:
        data = json.loads(choice.message.content or "")
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise ModelError(Failure.INVALID_REPLY, "the model did not reply in the asked form")
    return Reply(
        data=data,
        model=found.model,
        input_tokens=found.usage.prompt_tokens,
        output_tokens=found.usage.completion_tokens,
        seconds=seconds,
    )


def _only_expected(request: Any) -> None:
    for name in set(request.headers) - SENT_HEADERS:
        del request.headers[name]


def _tagged(name: str) -> str:
    return (name if ":" in name.rpartition("/")[2] else f"{name}:latest").lower()


def _loopback(address: str) -> str:
    try:
        parts = urlsplit(address)
        host = "127.0.0.1" if parts.hostname == "localhost" else parts.hostname or ""
        port = parts.port or 11434
        local = ip_address(host).is_loopback
    except ValueError:
        local = False
    if (
        not local
        or parts.scheme != "http"
        or parts.path not in ("", "/")
        or parts.username is not None
        or parts.query
        or parts.fragment
    ):
        raise ModelError(
            Failure.ADDRESS_REFUSED,
            "only an Ollama address on this computer is accepted, such as http://127.0.0.1:11434",
        )
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"
