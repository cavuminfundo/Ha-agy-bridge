from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
from pydantic import SecretStr

from ha_agy_bridge.agy_server import ServerState
from ha_agy_bridge.api_ingress import create_ingress_app
from ha_agy_bridge.auth import AuthStatus, LoginSession, ModelInfo
from ha_agy_bridge.config import Settings
from ha_agy_bridge.updater import UpdateResult, UpdateStatus
from ha_agy_bridge.warm_pool import AgyEvent, PoolState


def _make_settings(tmp_path: Path, token: str, *, standalone_mode: bool = False) -> Settings:
    return Settings(
        data_dir=tmp_path,
        home_dir=tmp_path / "home",
        slots_dir=tmp_path / "slots",
        agy_bin=tmp_path / "agy",
        default_model="gemini-helium-low",
        standalone_mode=standalone_mode,
        api_key=SecretStr(token),
    )


class FakeServerMgr:
    def __init__(self, state: ServerState = ServerState.STOPPED) -> None:
        self.state = state
        self.started = 0
        self.stopped = 0

    async def start(self) -> bool:
        self.started += 1
        self.state = ServerState.RUNNING
        return True

    async def stop(self) -> None:
        self.stopped += 1
        self.state = ServerState.STOPPED


class FakeWarmPool:
    def __init__(self, state: PoolState = PoolState.STOPPED) -> None:
        self._state = state
        self.started = 0
        self.stopped = 0
        self._warm_hits = 0

    async def start(self) -> None:
        self.started += 1
        self._state = PoolState.RUNNING

    async def pause_and_stop(self, timeout: float | None = None) -> None:
        self.stopped += 1
        self._state = PoolState.STOPPED

    def status(self) -> dict[str, Any]:
        return {
            "state": self._state.value,
            "default_model": "gemini-helium-low",
            "ready_slots": 1 if self._state == PoolState.RUNNING else 0,
            "busy_slots": 0,
            "warm_hits": self._warm_hits,
            "on_demand_spawns": 0,
        }

    async def acquire_and_run(self, model: str, prompt: str, timeout: float | None = None) -> AsyncIterator[AgyEvent]:
        self._warm_hits += 1
        yield AgyEvent(kind="delta", text="Ciao ")
        yield AgyEvent(kind="delta", text="dal bridge")
        yield AgyEvent(kind="result", text="", usage={"prompt_tokens": 4, "completion_tokens": 3})


class FakeAuthMgr:
    def __init__(self, authenticated: bool = False) -> None:
        self.authenticated = authenticated
        self.cancelled = 0

    async def get_status(self) -> AuthStatus:
        return AuthStatus(authenticated=self.authenticated, detail="Authenticated" if self.authenticated else "Not authenticated")

    async def get_models(self, force_refresh: bool = False) -> list[ModelInfo]:
        return [ModelInfo(id="gemini-helium-low", display_name="Gemini Helium Low")]

    async def get_usage(self) -> dict[str, Any]:
        return {"raw": "Quota 80% remaining", "ok": True}

    async def start_login(self, timeout_s: float = 300.0) -> LoginSession:
        return LoginSession(
            active=True,
            auth_url="https://accounts.google.com/o/oauth2/auth?client=demo",
            state="awaiting_code",
        )

    async def submit_login_code(self, code: str) -> AuthStatus:
        self.authenticated = bool(code.strip())
        return await self.get_status()

    async def cancel_login(self) -> None:
        self.cancelled += 1

    async def logout(self) -> AuthStatus:
        self.authenticated = False
        return await self.get_status()


class FakeUpdaterMgr:
    def __init__(self) -> None:
        self.checks = 0
        self.applies = 0

    async def check_update(self) -> UpdateStatus:
        self.checks += 1
        return UpdateStatus(
            current_version="1.5.0",
            latest_version="1.6.0",
            update_available=True,
            state="update_available",
        )

    async def perform_update(self) -> UpdateResult:
        self.applies += 1
        return UpdateResult(
            success=True,
            previous_version="1.5.0",
            new_version="1.6.0",
            rolled_back=False,
        )


def _client_for(app: Any, client_ip: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(client_ip, 50000)),
        base_url="http://testserver",
    )


async def test_ingress_allowlist_and_xff_spoof_rejected(tmp_path: Path) -> None:
    token = secrets.token_urlsafe(24)
    app = create_ingress_app(
        _make_settings(tmp_path, token, standalone_mode=False),
        FakeServerMgr(),  # type: ignore[arg-type]
        FakeWarmPool(),  # type: ignore[arg-type]
        FakeAuthMgr(),  # type: ignore[arg-type]
        FakeUpdaterMgr(),  # type: ignore[arg-type]
    )

    async with _client_for(app, "203.0.113.10") as untrusted:
        assert (await untrusted.get("/api/status")).status_code == 403
        spoofed = await untrusted.get("/api/status", headers={"X-Forwarded-For": "172.30.32.2"})
        assert spoofed.status_code == 403

    async with _client_for(app, "172.30.32.2") as supervisor:
        ok = await supervisor.get("/api/status")
        assert ok.status_code == 200
        assert ok.json()["standalone_mode"] is False
        assert token not in ok.text
        assert (await supervisor.post("/api/session", json={"api_key": token})).status_code == 404


async def test_standalone_session_cookie_and_no_store_api_key(tmp_path: Path) -> None:
    token = secrets.token_urlsafe(24)
    app = create_ingress_app(
        _make_settings(tmp_path, token, standalone_mode=True),
        FakeServerMgr(ServerState.RUNNING),  # type: ignore[arg-type]
        FakeWarmPool(PoolState.RUNNING),  # type: ignore[arg-type]
        FakeAuthMgr(authenticated=True),  # type: ignore[arg-type]
        FakeUpdaterMgr(),  # type: ignore[arg-type]
    )

    async with _client_for(app, "127.0.0.1") as client:
        index_resp = await client.get("/")
        assert index_resp.status_code == 200
        assert "./api/" not in index_resp.text  # HTML references relative static assets
        assert "./app.js" in index_resp.text
        assert "./style.css" in index_resp.text

        assert (await client.get("/api/status")).status_code == 401
        assert (await client.post("/api/session", json={"api_key": "wrong"})).status_code == 401

        login = await client.post("/api/session", json={"api_key": token})
        assert login.status_code == 200
        set_cookie = login.headers.get("set-cookie", "").lower()
        assert "ha_agy_session=" in set_cookie
        assert "httponly" in set_cookie
        assert "samesite=strict" in set_cookie

        key_resp = await client.get("/api/api-key")
        assert key_resp.status_code == 200
        assert key_resp.headers.get("cache-control") == "no-store"
        assert key_resp.json() == {"api_key": token}

        assert (await client.get("/api/status")).status_code == 200

        logout = await client.post("/api/session/logout")
        assert logout.status_code == 200
        assert (await client.get("/api/status")).status_code == 401


async def test_login_flow_starts_server_and_pool_and_updates_work(tmp_path: Path) -> None:
    token = secrets.token_urlsafe(24)
    server_mgr = FakeServerMgr(ServerState.STOPPED)
    warm_pool = FakeWarmPool(PoolState.STOPPED)
    auth_mgr = FakeAuthMgr(authenticated=False)
    updater_mgr = FakeUpdaterMgr()

    app = create_ingress_app(
        _make_settings(tmp_path, token, standalone_mode=False),
        server_mgr,  # type: ignore[arg-type]
        warm_pool,  # type: ignore[arg-type]
        auth_mgr,  # type: ignore[arg-type]
        updater_mgr,  # type: ignore[arg-type]
    )

    async with _client_for(app, "172.30.32.2") as client:
        start = await client.post("/api/auth/login/start")
        assert start.status_code == 200
        assert start.json()["active"] is True
        assert start.json()["auth_url"].startswith("https://")

        submit = await client.post("/api/auth/login/submit", json={"code": "oauth-code-123"})
        assert submit.status_code == 200
        assert submit.json()["authenticated"] is True
        assert server_mgr.started == 1
        assert warm_pool.started == 1

        models = await client.get("/api/models")
        assert models.status_code == 200
        assert models.json()["models"][0]["id"] == "gemini-helium-low"

        chat = await client.post("/api/test-chat", json={"model": "gemini-helium-low", "message": "Ciao"})
        assert chat.status_code == 200
        assert chat.json()["response"] == "Ciao dal bridge"
        assert chat.json()["warm_hit"] is True
        assert isinstance(chat.json()["latency_ms"], int)

        check = await client.get("/api/update/check")
        assert check.status_code == 200
        assert check.json()["update_available"] is True
        assert updater_mgr.checks == 1

        apply_resp = await client.post("/api/update/apply")
        assert apply_resp.status_code == 200
        assert apply_resp.json()["success"] is True
        assert apply_resp.json()["new_version"] == "1.6.0"
        assert updater_mgr.applies == 1

        status_resp = await client.get("/api/status")
        assert status_resp.status_code == 200
        assert status_resp.json()["update_state"]["state"] == "updated"

        logout_resp = await client.post("/api/auth/logout")
        assert logout_resp.status_code == 200
        assert logout_resp.json()["authenticated"] is False
        assert server_mgr.stopped == 1
        assert warm_pool.stopped == 1


async def test_standalone_session_expires_after_ttl(tmp_path: Path) -> None:
    import asyncio

    token = secrets.token_urlsafe(24)
    app = create_ingress_app(
        _make_settings(tmp_path, token, standalone_mode=True),
        FakeServerMgr(ServerState.RUNNING),  # type: ignore[arg-type]
        FakeWarmPool(PoolState.RUNNING),  # type: ignore[arg-type]
        FakeAuthMgr(authenticated=True),  # type: ignore[arg-type]
        FakeUpdaterMgr(),  # type: ignore[arg-type]
        session_ttl_s=0.05,
    )

    async with _client_for(app, "127.0.0.1") as client:
        login = await client.post("/api/session", json={"api_key": token})
        assert login.status_code == 200
        assert (await client.get("/api/status")).status_code == 200
        await asyncio.sleep(0.08)
        assert (await client.get("/api/status")).status_code == 401
