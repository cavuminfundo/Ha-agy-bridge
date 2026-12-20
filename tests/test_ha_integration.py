from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from typing import Any

import pytest

from custom_components.ha_agy_bridge.client import (
    AgyAuthError,
    AgyBridgeClient,
    AgyRateLimitError,
    AgyUnavailableError,
    build_base_url,
)
from custom_components.ha_agy_bridge.const import (
    DEFAULT_MODEL,
    DEFAULT_PORT,
    DOMAIN,
)

INTEGRATION_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "ha_agy_bridge"
_EXPECTED_TOKEN = "bridge-test-token-123"


class _BridgeState:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.next_status: int | None = None
        self.next_body: dict[str, Any] | None = None


def _start_test_server(state: _BridgeState) -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _handle(self, method: str) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length) if length > 0 else b""
            parsed_body = json.loads(raw_body.decode("utf-8")) if raw_body else None
            auth_header = self.headers.get("Authorization")

            state.requests.append(
                {
                    "method": method,
                    "path": self.path,
                    "authorization": auth_header,
                    "body": parsed_body,
                }
            )

            if state.next_status is not None:
                status = state.next_status
                body = state.next_body or {"error": {"message": f"HTTP {status}"}}
                state.next_status = None
                state.next_body = None
                self._send_json(status, body)
                return

            if auth_header != f"Bearer {_EXPECTED_TOKEN}":
                self._send_json(401, {"error": {"message": "Unauthorized"}})
                return

            if method == "GET" and self.path == "/v1/models":
                self._send_json(
                    200,
                    {
                        "object": "list",
                        "data": [
                            {"id": "gemini-helium-low", "object": "model"},
                            {"id": "gemini-2.5-pro", "object": "model"},
                        ],
                    },
                )
                return

            if method == "POST" and self.path == "/v1/chat/completions":
                model = (parsed_body or {}).get("model", DEFAULT_MODEL)
                self._send_json(
                    200,
                    {
                        "id": "chatcmpl-test-1",
                        "object": "chat.completion",
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": "Luce soggiorno accesa.",
                                },
                                "finish_reason": "stop",
                            }
                        ],
                    },
                )
                return

            self._send_json(404, {"error": {"message": "Not found"}})

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    return server, f"http://{host}:{port}"


@pytest.fixture
def bridge_server():
    state = _BridgeState()
    server, base_url = _start_test_server(state)
    try:
        yield base_url, state
    finally:
        server.shutdown()
        server.server_close()


async def test_list_models_success_and_auth_header(bridge_server) -> None:
    base_url, state = bridge_server
    client = AgyBridgeClient(base_url, _EXPECTED_TOKEN)
    try:
        models = await client.list_models()
    finally:
        await client.close()

    assert models == ["gemini-helium-low", "gemini-2.5-pro"]
    assert len(state.requests) == 1
    assert state.requests[0]["method"] == "GET"
    assert state.requests[0]["path"] == "/v1/models"
    assert state.requests[0]["authorization"] == f"Bearer {_EXPECTED_TOKEN}"


async def test_list_models_401_raises_auth_error(bridge_server) -> None:
    base_url, state = bridge_server
    client = AgyBridgeClient(base_url, "wrong-token")
    try:
        with pytest.raises(AgyAuthError):
            await client.list_models()
    finally:
        await client.close()

    assert state.requests[0]["authorization"] == "Bearer wrong-token"


async def test_chat_completions_with_messages_and_tools(bridge_server) -> None:
    base_url, state = bridge_server
    messages = [
        {"role": "system", "content": "Rispondi in italiano in modo conciso."},
        {"role": "user", "content": "Accendi la luce del soggiorno."},
    ]
    tools = [
        {
            "type": "function",
            "function": {
                "name": "HassTurnOn",
                "description": "Turn on a device",
                "parameters": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}},
                    "required": ["name"],
                },
            },
        }
    ]

    client = AgyBridgeClient(base_url, _EXPECTED_TOKEN)
    try:
        response = await client.chat_completions(
            model=DEFAULT_MODEL,
            messages=messages,
            tools=tools,
        )
    finally:
        await client.close()

    assert response["choices"][0]["message"]["content"] == "Luce soggiorno accesa."
    assert len(state.requests) == 1
    req = state.requests[0]
    assert req["method"] == "POST"
    assert req["path"] == "/v1/chat/completions"
    assert req["authorization"] == f"Bearer {_EXPECTED_TOKEN}"
    assert req["body"] == {
        "model": DEFAULT_MODEL,
        "messages": messages,
        "tools": tools,
        "stream": False,
    }


async def test_chat_completions_429_raises_rate_limit(bridge_server) -> None:
    base_url, state = bridge_server
    state.next_status = 429
    client = AgyBridgeClient(base_url, _EXPECTED_TOKEN)
    try:
        with pytest.raises(AgyRateLimitError):
            await client.chat_completions(
                model=DEFAULT_MODEL,
                messages=[{"role": "user", "content": "ciao"}],
            )
    finally:
        await client.close()


async def test_chat_completions_503_raises_unavailable(bridge_server) -> None:
    base_url, state = bridge_server
    state.next_status = 503
    client = AgyBridgeClient(base_url, _EXPECTED_TOKEN)
    try:
        with pytest.raises(AgyUnavailableError):
            await client.chat_completions(
                model=DEFAULT_MODEL,
                messages=[{"role": "user", "content": "ciao"}],
            )
    finally:
        await client.close()


async def test_connection_refused_raises_unavailable() -> None:
    state = _BridgeState()
    server, base_url = _start_test_server(state)
    server.shutdown()
    server.server_close()

    client = AgyBridgeClient(base_url, _EXPECTED_TOKEN, timeout=2.0)
    try:
        with pytest.raises(AgyUnavailableError):
            await client.list_models()
    finally:
        await client.close()


def test_integration_metadata_and_translations() -> None:
    assert DOMAIN == "ha_agy_bridge"
    assert DEFAULT_PORT == 8000
    assert build_base_url("127.0.0.1", 8000, use_ssl=False) == "http://127.0.0.1:8000"
    assert build_base_url("::1", 8443, use_ssl=True) == "https://[::1]:8443"

    manifest = json.loads((INTEGRATION_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["domain"] == "ha_agy_bridge"
    assert manifest["config_flow"] is True
    assert manifest["zeroconf"] == [{"type": "_ha-agy-bridge._tcp.local."}]

    for rel_path in ("strings.json", "translations/en.json", "translations/it.json"):
        data = json.loads((INTEGRATION_DIR / rel_path).read_text(encoding="utf-8"))
        assert "user" in data["config"]["step"]
        assert "zeroconf_confirm" in data["config"]["step"]
        assert "invalid_auth" in data["config"]["error"]
        assert "cannot_connect" in data["config"]["error"]
        assert "init" in data["options"]["step"]
