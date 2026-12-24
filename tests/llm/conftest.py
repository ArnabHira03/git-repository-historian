from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from git_repository_historian.llm.ollama import OllamaModel

NAME = "qwen3.5:4b"
SHOW = "/api/show"
LOAD = "/api/generate"
RUNNING = "/api/ps"
CHAT = "/v1/chat/completions"


def completion(content: str | None = '{"subject": "billing"}', **changes: Any) -> dict[str, Any]:
    return {
        "id": "x",
        "object": "chat.completion",
        "created": 1,
        "model": NAME,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
        **changes,
    }


class FakeOllama:
    def __init__(self) -> None:
        self.status: dict[str, int] = {}
        self.wait: dict[str, float] = {}
        self.headers: dict[str, str] = {}
        self.replies: dict[str, Any] = {
            SHOW: {"capabilities": ["completion"]},
            LOAD: {"model": NAME, "done": True, "done_reason": "load"},
            RUNNING: {"models": [{"name": NAME, "context_length": 20480}]},
            CHAT: completion(),
        }
        self.received: list[tuple[str, dict[str, str], Any]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.respond(None)

            def do_POST(self) -> None:
                self.respond(json.loads(self.rfile.read(int(self.headers["content-length"]))))

            def respond(self, data: Any) -> None:
                headers = {name.lower(): value for name, value in self.headers.items()}
                fake.received.append((self.path, headers, data))
                time.sleep(fake.wait.get(self.path, 0))
                found = fake.replies[self.path]
                body = found if isinstance(found, bytes) else json.dumps(found).encode()
                try:
                    self.send_response(fake.status.get(self.path, 200))
                    self.send_header("content-type", "application/json")
                    self.send_header("content-length", str(len(body)))
                    for name, value in fake.headers.items():
                        self.send_header(name, value)
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, format: str, *args: object) -> None:
                return None

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = f"http://127.0.0.1:{self.server.server_port}"

    @property
    def paths(self) -> list[str]:
        return [path for path, _, _ in self.received]


@pytest.fixture
def ollama() -> Iterator[FakeOllama]:
    fake = FakeOllama()
    thread = threading.Thread(target=fake.server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()
    thread.join()


@pytest.fixture
def model(ollama: FakeOllama) -> OllamaModel:
    return OllamaModel(address=ollama.address, seconds=5)
