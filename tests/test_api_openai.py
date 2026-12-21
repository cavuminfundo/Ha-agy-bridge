from __future__ import annotations

import json
import secrets
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from ha_agy_bridge.agy_server import ServerState
from ha_agy_bridge.api_openai import create_openai_app
from ha_agy_bridge.auth import AuthStatus, ModelInfo
from ha_agy_bridge.config import Settings
from ha_agy_bridge.warm_pool import (
    AgyEvent,
    AgyProcessError,
    AgyRateLimitError,
    PoolDrainingError,
    PoolExhaustedError,
    PoolState,
)


def _make_settings(tmp_path: Path, token: str) -> Settings:
    return Settings(
        data_dir=tmp_path,
        home_dir=tmp_path / "home",
        slots_dir=tmp_path / "slots",
        agy_bin=tmp_path / "agy",
        default_model="gemini-helium-low",
        api_key=SecretStr(token),
    )


class FakeServerMgr:
    def __init__(self, state: ServerState = ServerState.RUNNING) -> None:
        self.state = state


class FakeAuthMgr:
    def __init__(self, authenticated: bool = True) -> None:
        self.authenticated = authenticated

    async def get_status(self) -> AuthStatus:
        return AuthStatus(authenticated=self.authenticated, detail="ok" if self.authenticated else "login required")

    async def get_models(self, force_refresh: bool = False) -> list[ModelInfo]:
        return [
            ModelInfo(id="gemini-helium-low", display_name="Gemini Helium Low"),
            ModelInfo(id="gemini-helium-high", display_name="Gemini Helium High"),
        ]


class FakeWarmPool:
    def __init__(
        self,
        events: list[AgyEvent] | None = None,
        error: Exception | None = None,
        ready_slots: int = 2,
        pool_state: PoolState = PoolState.RUNNING,
    ) -> None:
        self._events = events or []
        self._error = error
        self._ready_slots = ready_slots
        self._pool_state = pool_state
        self.calls: list[tuple[str, str]] = []

    def status(self) -> dict[str, Any]:
        return {
            "state": self._pool_state.value,
            "ready_slots": self._ready_slots,
            "busy_slots": 0,
            "warm_hits": 0,
            "on_demand_spawns": 0,
        }

    async def acquire_and_run(self, model: str, prompt: str, timeout: float | None = None) -> AsyncIterator[AgyEvent]:
        self.calls.append((model, prompt))
        if self._error is not None:
            raise self._error
        for event in self._events:
            yield event


def _parse_sse(body: str) -> tuple[list[dict[str, Any]], bool]:
    chunks: list[dict[str, Any]] = []
    done = False
    for line in body.splitlines():
        if not line.startswith("data: "):
            continue
        data = line[6:].strip()
        if data == "[DONE]":
            done = True
            continue
        chunks.append(json.loads(data))
    return chunks, done


def _client_for(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


async def test_health_public_and_no_secrets(tmp_path: Path) -> None:
    token = secrets.token_urlsafe(24)
    app = create_openai_app(
        _make_settings(tmp_path, token),
        FakeServerMgr(ServerState.RUNNING),  # type: ignore[arg-type]
        FakeWarmPool(ready_slots=2),  # type: ignore[arg-type]
        FakeAuthMgr(authenticated=True),  # type: ignore[arg-type]
    )
    async with _client_for(app) as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "ok",
        "authenticated": True,
        "ready_slots": 2,
        "warm_hits": 0,
        "on_demand_spawns": 0,
        "requests_served": 0,
        "warm_hit_rate": None,
        "cli_version": None,
        "cli_latest_version": None,
        "cli_update_available": False,
    }
    assert token not in resp.text


async def test_health_degraded_when_unauthenticated(tmp_path: Path) -> None:
    token = secrets.token_urlsafe(24)
    app = create_openai_app(
        _make_settings(tmp_path, token),
        FakeServerMgr(ServerState.STOPPED),  # type: ignore[arg-type]
        FakeWarmPool(ready_slots=0, pool_state=PoolState.STOPPED),  # type: ignore[arg-type]
        FakeAuthMgr(authenticated=False),  # type: ignore[arg-type]
    )
    async with _client_for(app) as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "degraded",
        "authenticated": False,
        "ready_slots": 0,
        "warm_hits": 0,
        "on_demand_spawns": 0,
        "requests_served": 0,
        "warm_hit_rate": None,
        "cli_version": None,
        "cli_latest_version": None,
        "cli_update_available": False,
    }


async def test_bearer_auth_and_models_list(tmp_path: Path) -> None:
    token = secrets.token_urlsafe(24)
    app = create_openai_app(
        _make_settings(tmp_path, token),
        FakeServerMgr(),  # type: ignore[arg-type]
        FakeWarmPool(),  # type: ignore[arg-type]
        FakeAuthMgr(),  # type: ignore[arg-type]
    )
    async with _client_for(app) as client:
        assert (await client.get("/v1/models")).status_code == 401
        assert (await client.get("/v1/models", headers={"Authorization": "Bearer wrong"})).status_code == 401
        assert (await client.get("/v1/models", headers={"Authorization": f"Basic {token}"})).status_code == 401
        ok = await client.get("/v1/models", headers={"Authorization": f"Bearer {token}"})
    assert ok.status_code == 200
    assert ok.json() == {
        "object": "list",
        "data": [
            {"id": "gemini-helium-low", "object": "model", "owned_by": "antigravity"},
            {"id": "gemini-helium-high", "object": "model", "owned_by": "antigravity"},
        ],
    }


async def test_chat_completions_invalid_model_returns_400(tmp_path: Path) -> None:
    token = secrets.token_urlsafe(24)
    app = create_openai_app(
        _make_settings(tmp_path, token),
        FakeServerMgr(),  # type: ignore[arg-type]
        FakeWarmPool(),  # type: ignore[arg-type]
        FakeAuthMgr(),  # type: ignore[arg-type]
    )
    async with _client_for(app) as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {token}"},
            json={"model": "--bad-model", "messages": [{"role": "user", "content": "hi"}]},
        )
    assert resp.status_code == 400


async def test_chat_completions_non_streaming_and_tool_calls(tmp_path: Path) -> None:
    token = secrets.token_urlsafe(24)
    events = [
        AgyEvent(kind="delta", text="Certo. <tool_"),
        AgyEvent(kind="delta", text='call>{"name":"turn_on","arguments":{"entity_id":"light.kitchen"}}</tool_call>'),
        AgyEvent(kind="result", text="", usage={"input_tokens": 11, "output_tokens": 7}),
    ]
    pool = FakeWarmPool(events=events)
    app = create_openai_app(
        _make_settings(tmp_path, token),
        FakeServerMgr(),  # type: ignore[arg-type]
        pool,  # type: ignore[arg-type]
        FakeAuthMgr(),  # type: ignore[arg-type]
    )
    async with _client_for(app) as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "model": "gemini-helium-low",
                "messages": [{"role": "user", "content": "Accendi cucina"}],
                "tools": [{"type": "function", "function": {"name": "turn_on", "parameters": {}}}],
                "stream": False,
            },
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["object"] == "chat.completion"
    choice = data["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["content"] == "Certo. "
    assert "<tool_call>" not in (choice["message"]["content"] or "")
    tool_calls = choice["message"]["tool_calls"]
    assert len(tool_calls) == 1
    assert tool_calls[0]["type"] == "function"
    assert tool_calls[0]["function"]["name"] == "turn_on"
    assert json.loads(tool_calls[0]["function"]["arguments"]) == {"entity_id": "light.kitchen"}
    assert data["usage"] == {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
    assert pool.calls and pool.calls[0][0] == "gemini-helium-low"


async def test_chat_completions_streaming_tool_calls_without_json_leakage(tmp_path: Path) -> None:
    token = secrets.token_urlsafe(24)
    events = [
        AgyEvent(kind="delta", text="Ok <tool"),
        AgyEvent(kind="delta", text='_call>{"name":"set_temp","arguments":{"value":21}}</tool_call> fatto.'),
        AgyEvent(kind="result", text="", usage={"prompt_tokens": 5, "completion_tokens": 9}),
    ]
    app = create_openai_app(
        _make_settings(tmp_path, token),
        FakeServerMgr(),  # type: ignore[arg-type]
        FakeWarmPool(events=events),  # type: ignore[arg-type]
        FakeAuthMgr(),  # type: ignore[arg-type]
    )
    async with _client_for(app) as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "model": "gemini-helium-low",
                "messages": [{"role": "user", "content": "Metti 21 gradi"}],
                "tools": [{"type": "function", "function": {"name": "set_temp", "parameters": {}}}],
                "stream": True,
            },
        )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    chunks, done = _parse_sse(resp.text)
    assert done is True
    assert all(c["object"] == "chat.completion.chunk" for c in chunks)

    text_deltas = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
    assert text_deltas == "Ok  fatto."
    assert "<tool_call>" not in text_deltas
    assert "set_temp" not in text_deltas
    assert '{"value":' not in text_deltas

    emitted_calls = [
        call
        for c in chunks
        for call in c["choices"][0]["delta"].get("tool_calls", [])
    ]
    assert len(emitted_calls) == 1
    assert emitted_calls[0]["index"] == 0
    assert emitted_calls[0]["id"].startswith("call_")
    assert emitted_calls[0]["type"] == "function"
    assert emitted_calls[0]["function"]["name"] == "set_temp"
    assert json.loads(emitted_calls[0]["function"]["arguments"]) == {"value": 21}
    assert chunks[-1]["choices"][0]["finish_reason"] == "tool_calls"


@pytest.mark.parametrize(
    ("exc", "expected_status", "expect_retry_after"),
    [
        (PoolDrainingError("draining"), 503, True),
        (PoolExhaustedError("exhausted"), 503, True),
        (AgyRateLimitError("429 quota exceeded"), 429, False),
        (AgyProcessError("boom"), 502, False),
    ],
)
@pytest.mark.parametrize("stream", [False, True])
async def test_chat_completions_error_mapping(
    tmp_path: Path,
    exc: Exception,
    expected_status: int,
    expect_retry_after: bool,
    stream: bool,
) -> None:
    token = secrets.token_urlsafe(24)
    app = create_openai_app(
        _make_settings(tmp_path, token),
        FakeServerMgr(),  # type: ignore[arg-type]
        FakeWarmPool(error=exc),  # type: ignore[arg-type]
        FakeAuthMgr(),  # type: ignore[arg-type]
    )
    async with _client_for(app) as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "model": "gemini-helium-low",
                "messages": [{"role": "user", "content": "ciao"}],
                "stream": stream,
            },
        )
    assert resp.status_code == expected_status
    if expect_retry_after:
        assert resp.headers.get("retry-after") == "2"


class _MultimodalFakeWarmPool:
    def __init__(self, events: list[AgyEvent] | None = None) -> None:
        self._events = events or [
            AgyEvent(kind="delta", text="Vedo una lampada."),
            AgyEvent(kind="result", text="", usage={"input_tokens": 9, "output_tokens": 4}),
        ]
        self.calls: list[tuple[str, str, list[Any]]] = []

    def status(self) -> dict[str, Any]:
        return {
            "state": PoolState.RUNNING.value,
            "ready_slots": 1,
            "busy_slots": 0,
            "warm_hits": 0,
            "on_demand_spawns": 0,
        }

    async def acquire_and_run(
        self,
        model: str,
        prompt: str,
        timeout: float | None = None,
        *,
        attachments: Any = None,
    ) -> AsyncIterator[AgyEvent]:
        self.calls.append((model, prompt, list(attachments or [])))
        for event in self._events:
            yield event


@pytest.mark.parametrize("stream", [False, True])
async def test_chat_completions_multimodal_forwards_attachments(tmp_path: Path, stream: bool) -> None:
    import base64

    token = secrets.token_urlsafe(24)
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"vision-payload"
    data_uri = f"data:image/png;base64,{base64.b64encode(png_bytes).decode('ascii')}"
    pool = _MultimodalFakeWarmPool()
    app = create_openai_app(
        _make_settings(tmp_path, token),
        FakeServerMgr(),  # type: ignore[arg-type]
        pool,  # type: ignore[arg-type]
        FakeAuthMgr(),  # type: ignore[arg-type]
    )
    async with _client_for(app) as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "model": "gemini-helium-low",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Cosa vedi?"},
                            {"type": "image_url", "image_url": {"url": data_uri}},
                        ],
                    }
                ],
                "stream": stream,
            },
        )
    assert resp.status_code == 200
    assert len(pool.calls) == 1
    model, prompt, attachments = pool.calls[0]
    assert model == "gemini-helium-low"
    assert "<attachments>" in prompt
    assert "[Attached image: attachments/img_01.png (image/png)]" in prompt
    assert len(attachments) == 1
    assert attachments[0].filename == "img_01.png"
    assert attachments[0].mime_type == "image/png"
    assert attachments[0].data == png_bytes


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://example.com/camera.jpg",
        "data:image/png;base64,bm90LWEtcG5n",
    ],
)
async def test_chat_completions_multimodal_rejects_invalid_attachment_400(
    tmp_path: Path,
    bad_url: str,
) -> None:
    token = secrets.token_urlsafe(24)
    pool = _MultimodalFakeWarmPool()
    app = create_openai_app(
        _make_settings(tmp_path, token),
        FakeServerMgr(),  # type: ignore[arg-type]
        pool,  # type: ignore[arg-type]
        FakeAuthMgr(),  # type: ignore[arg-type]
    )
    async with _client_for(app) as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "model": "gemini-helium-low",
                "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": bad_url}}]}],
            },
        )
    assert resp.status_code == 400
    assert pool.calls == []


async def test_chat_completions_rejects_oversized_content_length_413(tmp_path: Path) -> None:
    token = secrets.token_urlsafe(24)
    settings = Settings(
        data_dir=tmp_path,
        home_dir=tmp_path / "home",
        slots_dir=tmp_path / "slots",
        agy_bin=tmp_path / "agy",
        default_model="gemini-helium-low",
        api_key=SecretStr(token),
        max_total_attachment_bytes=1024,
    )
    pool = _MultimodalFakeWarmPool()
    app = create_openai_app(
        settings,
        FakeServerMgr(),  # type: ignore[arg-type]
        pool,  # type: ignore[arg-type]
        FakeAuthMgr(),  # type: ignore[arg-type]
    )
    oversized = b"x" * (4 * 1024 * 1024 + 2048)
    async with _client_for(app) as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Content-Length": str(len(oversized)),
            },
            content=oversized,
        )
    assert resp.status_code == 413
    assert resp.json() == {"detail": "Request body too large"}
    assert pool.calls == []


async def test_chat_completions_rejects_oversized_chunked_body_413(tmp_path: Path) -> None:
    token = secrets.token_urlsafe(24)
    settings = Settings(
        data_dir=tmp_path,
        home_dir=tmp_path / "home",
        slots_dir=tmp_path / "slots",
        agy_bin=tmp_path / "agy",
        default_model="gemini-helium-low",
        api_key=SecretStr(token),
        max_total_attachment_bytes=1024,
    )
    pool = _MultimodalFakeWarmPool()
    app = create_openai_app(
        settings,
        FakeServerMgr(),  # type: ignore[arg-type]
        pool,  # type: ignore[arg-type]
        FakeAuthMgr(),  # type: ignore[arg-type]
    )

    async def chunk_stream() -> AsyncIterator[bytes]:
        chunk = b"y" * (512 * 1024)
        for _ in range(10):
            yield chunk

    async with _client_for(app) as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            content=chunk_stream(),
        )
    assert resp.status_code == 413
    assert resp.json() == {"detail": "Request body too large"}
    assert pool.calls == []


async def test_health_with_metrics_and_cached_cli_zero_io(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ha_agy_bridge.updater as updater_mod
    from ha_agy_bridge.updater import UpdaterManager

    class _MetricsPool(FakeWarmPool):
        def status(self) -> dict[str, Any]:
            return {
                "state": PoolState.RUNNING.value,
                "ready_slots": 1,
                "busy_slots": 0,
                "warm_hits": 3,
                "on_demand_spawns": 1,
            }

    token = secrets.token_urlsafe(24)
    settings = _make_settings(tmp_path, token)
    server_mgr = FakeServerMgr(ServerState.RUNNING)
    pool = _MetricsPool()
    auth_mgr = FakeAuthMgr(authenticated=True)
    updater_mgr = UpdaterManager(
        settings,
        server_mgr,  # type: ignore[arg-type]
        pool,  # type: ignore[arg-type]
        auth_mgr,  # type: ignore[arg-type]
    )

    async def _fake_run_cli(*_args: str, **_kwargs: Any) -> tuple[int, str, str]:
        return 0, "1.6.1\n", ""

    monkeypatch.setattr(updater_mgr, "_run_cli", _fake_run_cli)

    def _handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"latest": {"cli": {"version": "1.7.0"}}})

    real_async_client = httpx.AsyncClient

    class _MockClient(real_async_client):
        def __init__(self, *args: object, **kwargs: object) -> None:
            kwargs["transport"] = httpx.MockTransport(_handler)
            super().__init__(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(updater_mod.httpx, "AsyncClient", _MockClient)
    await updater_mgr.check_update()

    app = create_openai_app(
        settings,
        server_mgr,  # type: ignore[arg-type]
        pool,  # type: ignore[arg-type]
        auth_mgr,  # type: ignore[arg-type]
        updater_mgr=updater_mgr,
    )
    # Build the ASGI client before forbidding new httpx.AsyncClient calls from the endpoint.
    async with real_async_client(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        def _forbid(*_args: object, **_kwargs: object) -> Any:
            raise AssertionError("GET /health must not invoke subprocess or external HTTP")

        monkeypatch.setattr(updater_mod.asyncio, "create_subprocess_exec", _forbid)
        monkeypatch.setattr(updater_mod.httpx, "AsyncClient", _forbid)
        monkeypatch.setattr(updater_mgr, "get_current_version", _forbid)
        monkeypatch.setattr(updater_mgr, "check_update", _forbid)
        resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "ok",
        "authenticated": True,
        "ready_slots": 1,
        "warm_hits": 3,
        "on_demand_spawns": 1,
        "requests_served": 4,
        "warm_hit_rate": 75.0,
        "cli_version": "1.6.1",
        "cli_latest_version": "1.7.0",
        "cli_update_available": True,
    }


async def test_health_uses_explicit_pool_metrics_when_present(tmp_path: Path) -> None:
    class _ExplicitMetricsPool(FakeWarmPool):
        def status(self) -> dict[str, Any]:
            return {
                "state": PoolState.RUNNING.value,
                "ready_slots": 2,
                "busy_slots": 0,
                "warm_hits": 2,
                "on_demand_spawns": 1,
                "requests_served": 3,
                "warm_hit_rate": 66.7,
            }

    token = secrets.token_urlsafe(24)
    app = create_openai_app(
        _make_settings(tmp_path, token),
        FakeServerMgr(ServerState.RUNNING),  # type: ignore[arg-type]
        _ExplicitMetricsPool(),  # type: ignore[arg-type]
        FakeAuthMgr(authenticated=True),  # type: ignore[arg-type]
    )
    async with _client_for(app) as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["requests_served"] == 3
    assert resp.json()["warm_hit_rate"] == 66.7


class _RecordingTimeoutPool:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def status(self) -> dict[str, Any]:
        return {
            "state": PoolState.RUNNING.value,
            "ready_slots": 1,
            "busy_slots": 0,
            "warm_hits": 0,
            "on_demand_spawns": 0,
        }

    async def acquire_and_run(self, model: str, prompt: str, **kwargs: Any) -> AsyncIterator[AgyEvent]:
        self.calls.append((model, prompt, kwargs))
        yield AgyEvent(kind="delta", text="ok")
        yield AgyEvent(kind="result", text="ok", usage={"prompt_tokens": 1, "completion_tokens": 1})


class _NoTimeoutArgFakePool:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def status(self) -> dict[str, Any]:
        return {
            "state": PoolState.RUNNING.value,
            "ready_slots": 1,
            "busy_slots": 0,
            "warm_hits": 0,
            "on_demand_spawns": 0,
        }

    async def acquire_and_run(self, model: str, prompt: str) -> AsyncIterator[AgyEvent]:
        self.calls.append((model, prompt))
        yield AgyEvent(kind="delta", text="legacy")
        yield AgyEvent(kind="result", text="legacy", usage={"prompt_tokens": 1, "completion_tokens": 1})


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("requested_timeout", "max_timeout", "expected_timeout"),
    [
        (120, 300.0, 120.0),
        (999, 180.0, 180.0),
    ],
)
async def test_chat_completions_propagates_and_clamps_timeout(
    tmp_path: Path,
    stream: bool,
    requested_timeout: float,
    max_timeout: float,
    expected_timeout: float,
) -> None:
    token = secrets.token_urlsafe(24)
    settings = Settings(
        data_dir=tmp_path,
        home_dir=tmp_path / "home",
        slots_dir=tmp_path / "slots",
        agy_bin=tmp_path / "agy",
        default_model="gemini-helium-low",
        max_request_timeout_s=max_timeout,
        api_key=SecretStr(token),
    )
    pool = _RecordingTimeoutPool()
    app = create_openai_app(
        settings,
        FakeServerMgr(),  # type: ignore[arg-type]
        pool,  # type: ignore[arg-type]
        FakeAuthMgr(),  # type: ignore[arg-type]
    )
    async with _client_for(app) as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "model": "gemini-helium-low",
                "messages": [{"role": "user", "content": "ciao"}],
                "stream": stream,
                "timeout": requested_timeout,
            },
        )
    assert resp.status_code == 200
    assert len(pool.calls) == 1
    assert pool.calls[0][2] == {"timeout": expected_timeout}


@pytest.mark.parametrize("payload_extra", [{}, {"timeout": None}])
async def test_chat_completions_omits_timeout_kwarg_when_none(
    tmp_path: Path,
    payload_extra: dict[str, Any],
) -> None:
    token = secrets.token_urlsafe(24)
    pool = _NoTimeoutArgFakePool()
    app = create_openai_app(
        _make_settings(tmp_path, token),
        FakeServerMgr(),  # type: ignore[arg-type]
        pool,  # type: ignore[arg-type]
        FakeAuthMgr(),  # type: ignore[arg-type]
    )
    async with _client_for(app) as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "model": "gemini-helium-low",
                "messages": [{"role": "user", "content": "ciao"}],
                **payload_extra,
            },
        )
    assert resp.status_code == 200
    assert len(pool.calls) == 1


@pytest.mark.parametrize("bad_timeout", [0, -5, True, False, "NaN", "inf", "-inf"])
async def test_chat_completions_rejects_invalid_timeout_422(tmp_path: Path, bad_timeout: Any) -> None:
    token = secrets.token_urlsafe(24)
    pool = _RecordingTimeoutPool()
    app = create_openai_app(
        _make_settings(tmp_path, token),
        FakeServerMgr(),  # type: ignore[arg-type]
        pool,  # type: ignore[arg-type]
        FakeAuthMgr(),  # type: ignore[arg-type]
    )
    async with _client_for(app) as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "model": "gemini-helium-low",
                "messages": [{"role": "user", "content": "ciao"}],
                "timeout": bad_timeout,
            },
        )
    assert resp.status_code == 422
    assert pool.calls == []


def _write_slow_fake_agy(path: Path, pid_path: Path) -> Path:
    import sys
    import textwrap

    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json
        import os
        import sys
        import time

        with open({str(pid_path)!r}, "a", encoding="utf-8") as fh:
            fh.write(f"{{os.getpid()}}\\n")

        sys.stdout.write(json.dumps({{"event": "init", "conversation_id": "fake"}}) + "\\n")
        sys.stdout.flush()

        for raw in sys.stdin:
            raw = raw.strip()
            if not raw:
                continue
            msg = json.loads(raw)
            content = msg.get("message", {{}}).get("content", "")
            if "STREAM_DELAY" in content:
                sys.stdout.write(json.dumps({{
                    "event": "step_update",
                    "step_update": {{"step_type": "agent_response", "text_delta": "parziale "}},
                }}) + "\\n")
                sys.stdout.flush()
                time.sleep(5)
                break
            if "SLOW_TURN" in content:
                time.sleep(5)
                break
            sys.stdout.write(json.dumps({{
                "event": "step_update",
                "step_update": {{"step_type": "agent_response", "text_delta": "veloce"}},
            }}) + "\\n")
            sys.stdout.write(json.dumps({{
                "event": "result",
                "status": "completed",
                "response": "veloce",
                "usage": {{"prompt_tokens": 1, "completion_tokens": 1}},
            }}) + "\\n")
            sys.stdout.flush()
        """
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.mark.parametrize("stream", [False, True])
async def test_chat_completions_real_pool_timeout_cleans_slot_and_semaphore(
    tmp_path: Path,
    stream: bool,
) -> None:
    import asyncio
    import os
    from ha_agy_bridge.warm_pool import WarmPool

    token = secrets.token_urlsafe(24)
    pid_path = tmp_path / "agy.pids"
    agy_bin = _write_slow_fake_agy(tmp_path / "agy", pid_path)
    settings = Settings(
        data_dir=tmp_path / "data",
        home_dir=tmp_path / "data" / "home",
        slots_dir=tmp_path / "data" / "slots",
        agy_bin=agy_bin,
        default_model="gemini-helium-low",
        warm_pool_size=0,
        max_concurrent_requests=1,
        acquire_timeout_s=1.0,
        request_timeout_s=10.0,
        max_request_timeout_s=30.0,
        drain_timeout_s=2.0,
        api_key=SecretStr(token),
    )
    pool = WarmPool(settings)
    await pool.start()
    try:
        app = create_openai_app(
            settings,
            FakeServerMgr(),  # type: ignore[arg-type]
            pool,
            FakeAuthMgr(),  # type: ignore[arg-type]
        )
        prompt = "STREAM_DELAY" if stream else "SLOW_TURN"
        async with _client_for(app) as client:
            resp = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "model": "gemini-helium-low",
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": stream,
                    "timeout": 0.1,
                },
            )
            if stream:
                assert resp.status_code == 200
                chunks, done = _parse_sse(resp.text)
                assert done is True
                error_chunks = [c for c in chunks if "error" in c]
                assert len(error_chunks) == 1
                assert error_chunks[0]["error"]["type"] == "server_error"
            else:
                assert resp.status_code == 502

            status = pool.status()
            assert status["in_flight"] == 0
            assert status["busy_slots"] == 0
            assert list(settings.slots_dir.iterdir()) == []

            for line in pid_path.read_text(encoding="utf-8").splitlines():
                pid = int(line)
                for _ in range(40):
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        break
                    await asyncio.sleep(0.05)
                else:
                    raise AssertionError(f"Timed out fake agy pid {pid} still alive")

            # Verify semaphore release by serving a follow-up request with max_concurrent_requests=1.
            followup = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "model": "gemini-helium-low",
                    "messages": [{"role": "user", "content": "ok"}],
                    "stream": False,
                    "timeout": 5.0,
                },
            )
            assert followup.status_code == 200
            assert followup.json()["choices"][0]["message"]["content"] == "veloce"
    finally:
        await pool.pause_and_stop(timeout=2.0)
