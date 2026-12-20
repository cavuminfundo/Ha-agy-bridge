from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from typing import Any

import pytest

from custom_components.ha_agy_bridge.ai_task import (
    extract_chat_log_messages,
    extract_reply_text,
    format_structure_instruction,
    parse_structured_json,
)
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


def test_ai_task_extract_reply_text() -> None:
    assert extract_reply_text({"choices": [{"message": {"content": "  ciao  "}}]}) == "ciao"
    assert (
        extract_reply_text(
            {"choices": [{"message": {"content": [{"text": "a"}, {"text": "b"}]}}]}
        )
        == "ab"
    )
    assert extract_reply_text({}) == ""
    assert extract_reply_text({"choices": []}) == ""


def test_ai_task_extract_chat_log_messages() -> None:
    class _Item:
        def __init__(self, role: str, content: str) -> None:
            self.role = role
            self.content = content

    class _Log:
        def __init__(self, content: list[Any]) -> None:
            self.content = content

    messages = extract_chat_log_messages(
        _Log(
            [
                _Item("system", "Sei un assistente."),
                _Item("user", "Riassumi i sensori."),
                _Item("tool_result", "ignored"),
                _Item("assistant", "Tutto regolare."),
                _Item("user", "   "),
            ]
        )
    )
    assert messages == [
        {"role": "system", "content": "Sei un assistente."},
        {"role": "user", "content": "Riassumi i sensori."},
        {"role": "assistant", "content": "Tutto regolare."},
    ]

    assert extract_chat_log_messages(_Log([]), fallback_instructions="  Fai un titolo  ") == [
        {"role": "user", "content": "Fai un titolo"}
    ]
    assert extract_chat_log_messages(_Log([]), fallback_instructions=None) == []


def test_ai_task_format_structure_instruction() -> None:
    inst = format_structure_instruction({"title": {"type": "string"}})
    assert "ONLY a valid JSON object" in inst
    assert "title" in inst
    assert "Schema:" in inst


def test_ai_task_parse_structured_json() -> None:
    assert parse_structured_json('{"title": "Luce sera"}') == {"title": "Luce sera"}
    assert parse_structured_json('```json\n{"count": 3}\n```') == {"count": 3}
    assert parse_structured_json('```\n{"ok": true}\n```') == {"ok": True}

    with pytest.raises(ValueError):
        parse_structured_json("not json")

    with pytest.raises(ValueError):
        parse_structured_json("[1, 2, 3]")


def _install_ha_stubs(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, type[Exception]]:
    import enum
    import sys
    import types

    ha_mod = types.ModuleType("homeassistant")
    ha_const = types.ModuleType("homeassistant.const")

    class _Platform(enum.Enum):
        CONVERSATION = "conversation"
        AI_TASK = "ai_task"

    ha_const.Platform = _Platform

    ha_components = types.ModuleType("homeassistant.components")
    ha_ai_task = types.ModuleType("homeassistant.components.ai_task")

    class _AITaskEntityFeature(enum.IntFlag):
        GENERATE_DATA = 1

    class _AITaskEntity:
        entity_id = "ai_task.antigravity_bridge"

    class _GenDataTask:
        def __init__(
            self,
            name: str,
            instructions: str | None = "",
            structure: Any = None,
        ) -> None:
            self.name = name
            self.instructions = instructions
            self.structure = structure

    class _GenDataTaskResult:
        def __init__(self, conversation_id: str, data: Any) -> None:
            self.conversation_id = conversation_id
            self.data = data

    ha_ai_task.AITaskEntityFeature = _AITaskEntityFeature
    ha_ai_task.AITaskEntity = _AITaskEntity
    ha_ai_task.GenDataTask = _GenDataTask
    ha_ai_task.GenDataTaskResult = _GenDataTaskResult

    ha_conversation = types.ModuleType("homeassistant.components.conversation")

    class _AssistantContent:
        def __init__(self, agent_id: str, content: str) -> None:
            self.agent_id = agent_id
            self.content = content

    ha_conversation.AssistantContent = _AssistantContent
    ha_conversation.ChatLog = object

    ha_config_entries = types.ModuleType("homeassistant.config_entries")
    ha_config_entries.ConfigEntry = object

    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = object

    ha_exceptions = types.ModuleType("homeassistant.exceptions")

    class _HomeAssistantError(Exception):
        pass

    ha_exceptions.HomeAssistantError = _HomeAssistantError

    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_device_registry = types.ModuleType("homeassistant.helpers.device_registry")

    class _DeviceEntryType(enum.Enum):
        SERVICE = "service"

    class _DeviceInfo(dict):
        pass

    ha_device_registry.DeviceEntryType = _DeviceEntryType
    ha_device_registry.DeviceInfo = _DeviceInfo

    ha_entity_platform = types.ModuleType("homeassistant.helpers.entity_platform")
    ha_entity_platform.AddEntitiesCallback = object

    for name, mod in {
        "homeassistant": ha_mod,
        "homeassistant.const": ha_const,
        "homeassistant.components": ha_components,
        "homeassistant.components.ai_task": ha_ai_task,
        "homeassistant.components.conversation": ha_conversation,
        "homeassistant.config_entries": ha_config_entries,
        "homeassistant.core": ha_core,
        "homeassistant.exceptions": ha_exceptions,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.device_registry": ha_device_registry,
        "homeassistant.helpers.entity_platform": ha_entity_platform,
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)

    return _Platform, _HomeAssistantError


def _make_fake_chat_log(conversation_id: str = "conv-1", content: list[Any] | None = None) -> Any:
    class _Msg:
        def __init__(self, role: str, text: str) -> None:
            self.role = role
            self.content = text

    class _ChatLog:
        def __init__(self) -> None:
            self.conversation_id = conversation_id
            self.content = content if content is not None else [_Msg("user", "Suggerisci un nome.")]
            self.added: list[Any] = []

        def async_add_assistant_content_without_tools(self, item: Any) -> None:
            self.added.append(item)

    return _ChatLog()


async def test_init_platforms_includes_ai_task(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib
    import custom_components.ha_agy_bridge as pkg

    platform_enum, _ = _install_ha_stubs(monkeypatch)
    try:
        reloaded = importlib.reload(pkg)
        assert platform_enum.CONVERSATION in reloaded.PLATFORMS
        assert platform_enum.AI_TASK in reloaded.PLATFORMS
    finally:
        monkeypatch.undo()
        importlib.reload(pkg)


async def test_ai_task_entity_generate_data_and_errors(
    bridge_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib
    import sys
    import custom_components.ha_agy_bridge.ai_task as ai_task_mod

    _, ha_error_cls = _install_ha_stubs(monkeypatch)
    base_url, state = bridge_server
    client = AgyBridgeClient(base_url, _EXPECTED_TOKEN)

    class _Entry:
        entry_id = "entry-42"
        title = "Antigravity Bridge"
        options = {"model": DEFAULT_MODEL}
        runtime_data = client

    try:
        reloaded = importlib.reload(ai_task_mod)
        entity = reloaded.AgyBridgeAITaskEntity(_Entry())
        ha_ai_task = sys.modules["homeassistant.components.ai_task"]

        # Unstructured text success
        chat_log = _make_fake_chat_log()
        result = await entity._async_generate_data(
            ha_ai_task.GenDataTask(name="test", instructions=None, structure=None),
            chat_log,
        )
        assert result.conversation_id == "conv-1"
        assert result.data == "Luce soggiorno accesa."
        assert len(chat_log.added) == 1
        assert chat_log.added[0].content == "Luce soggiorno accesa."

        # Structured JSON success (fenced JSON)
        state.next_status = 200
        state.next_body = {
            "choices": [{"message": {"content": '```json\n{"title": "Notte"}\n```'}}]
        }
        chat_log_json = _make_fake_chat_log()
        res_json = await entity._async_generate_data(
            ha_ai_task.GenDataTask(name="json", instructions="x", structure={"title": {}}),
            chat_log_json,
        )
        assert res_json.data == {"title": "Notte"}
        assert len(chat_log_json.added) == 1

        # Structured JSON invalid -> raises HomeAssistantError and does NOT mutate chat_log
        state.next_status = 200
        state.next_body = {"choices": [{"message": {"content": "not-json"}}]}
        chat_log_bad = _make_fake_chat_log()
        with pytest.raises(ha_error_cls, match="invalid JSON"):
            await entity._async_generate_data(
                ha_ai_task.GenDataTask(name="bad_json", instructions="x", structure={}),
                chat_log_bad,
            )
        assert chat_log_bad.added == []

        # Empty messages & instructions -> raises HomeAssistantError
        with pytest.raises(ha_error_cls, match="No instructions"):
            await entity._async_generate_data(
                ha_ai_task.GenDataTask(name="empty_in", instructions=None, structure=None),
                _make_fake_chat_log(content=[]),
            )

        # HTTP error mappings: 401, 429, 503, empty response
        for status, body, pattern in (
            (401, {"error": "bad key"}, "Authentication"),
            (429, {"error": "slow down"}, "rate limit"),
            (503, {"error": "down"}, "unavailable"),
            (200, {"choices": [{"message": {"content": ""}}]}, "empty response"),
        ):
            state.next_status = status
            state.next_body = body
            with pytest.raises(ha_error_cls, match=pattern):
                await entity._async_generate_data(
                    ha_ai_task.GenDataTask(name=f"err-{status}", instructions="x", structure=None),
                    _make_fake_chat_log(),
                )
    finally:
        await client.close()
        monkeypatch.undo()
        importlib.reload(ai_task_mod)
