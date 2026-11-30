"""A local stand-in for Anthropic's API: real HTTP, canned answers, no key and no cost.

    with FakeAnthropic(key=KEY, turns=[[("apply_patch", {...})], [("submit", {...})]]) as api:
        ... ANTHROPIC_BASE_URL=api.url ...

- GET /v1/models lists the three current models, or answers 401 for any other key.
- POST /v1/messages answers each request with the next turn, as the Messages API does: the
  turn's tool calls as tool_use blocks, with the usage given (so cost and the cap are real).
- `messages_error` makes every POST /v1/messages answer with one of Anthropic's errors:
  "credit" (400, credit balance too low), "rate" (429), "overloaded" (529) or "auth" (401).

Every request is recorded (method, path, headers, raw body) so a test can check what was sent
where, and that the key travelled only in its header (`x-api-key`, or `Authorization: Bearer`,
which the Python SDK 2.x sends).
"""

from __future__ import annotations

import itertools
import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Self

MODELS = ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]
ERRORS = {
    "auth": (401, "authentication_error", "invalid x-api-key"),
    "credit": (400, "invalid_request_error", ("Your credit balance is too low to access the Anthropic API. "
                                              "Please go to Plans & Billing to upgrade or purchase credits.")),
    "rate": (429, "rate_limit_error", "Number of request tokens has exceeded your per-minute rate limit"),
    "overloaded": (529, "overloaded_error", "Overloaded"),
    "not_found": (404, "not_found_error", "model: claude-nonexistent"),
}


def error_body(kind: str) -> tuple[int, dict[str, Any]]:
    status, kind_name, message = ERRORS[kind]
    return status, {"type": "error", "error": {"type": kind_name, "message": message}, "request_id": "req_fake"}


@dataclass
class Recorded:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes


@dataclass
class FakeAnthropic:
    key: str
    turns: list[list[tuple[str, dict[str, Any]]]] = field(default_factory=list)
    usage: list[dict[str, int]] = field(default_factory=list)  # per turn; default 2,000 in and 200 out
    messages_error: str = ""
    models: list[str] = field(default_factory=lambda: list(MODELS))
    requests: list[Recorded] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._ids = itertools.count(1)
        self._turn = 0
        self._server: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        assert self._server is not None, "start the fake first"
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def messages(self) -> list[Recorded]:
        return [r for r in self.requests if r.method == "POST" and r.path.startswith("/v1/messages")]

    def answer(self, method: str, path: str, headers: dict[str, str], body: bytes) -> tuple[int, dict[str, Any]]:
        self.requests.append(Recorded(method, path, headers, body))
        route = path.split("?", 1)[0]
        if self.key not in (headers.get("x-api-key"), headers.get("authorization", "").removeprefix("Bearer ")):
            return error_body("auth")
        if method == "GET" and route == "/v1/models":
            data = [{"type": "model", "id": m, "display_name": m, "created_at": "2026-10-01T00:00:00Z"} for m in self.models]
            return 200, {"data": data, "has_more": False, "first_id": self.models[0], "last_id": self.models[-1]}
        if method == "POST" and route == "/v1/messages":
            if self.messages_error:
                return error_body(self.messages_error)
            request = json.loads(body or b"{}")
            if self._turn >= len(self.turns):
                content = [{"type": "text", "text": "I have nothing more to do."}]
                stop = "end_turn"
                usage = {"input_tokens": 100, "output_tokens": 10}
            else:
                calls = self.turns[self._turn]
                content = [{"type": "tool_use", "id": f"toolu_{next(self._ids):04d}", "name": name, "input": args}
                           for name, args in calls]
                stop = "tool_use"
                usage = self.usage[self._turn] if self._turn < len(self.usage) else {"input_tokens": 2000, "output_tokens": 200}
            self._turn += 1
            return 200, {
                "id": f"msg_{next(self._ids):04d}", "type": "message", "role": "assistant", "model": request.get("model"),
                "content": content, "stop_reason": stop, "stop_sequence": None,
                "usage": {"input_tokens": usage.get("input_tokens", 0), "output_tokens": usage.get("output_tokens", 0),
                          "cache_creation_input_tokens": usage.get("cache_write", 0),
                          "cache_read_input_tokens": usage.get("cache_read", 0)},
            }
        return 404, {"type": "error", "error": {"type": "not_found_error", "message": f"no route {method} {route}"}}

    def __enter__(self) -> Self:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def _serve(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                headers = {k.lower(): v for k, v in self.headers.items()}
                status, payload = fake.answer(self.command, self.path, headers, body)
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("request-id", "req_fake")
                if status in (429, 529):
                    self.send_header("retry-after", "0")
                    self.send_header("x-should-retry", "false")
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _serve

            def log_message(self, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
