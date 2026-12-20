from __future__ import annotations

import hmac
import secrets
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .agy_server import AgyServerManager, ServerState
from .auth import AuthManager, AuthStatus, LoginSession
from .config import Settings, validate_model
from .tool_adapter import format_messages_to_prompt
from .updater import UpdateResult, UpdateStatus, UpdaterManager
from .warm_pool import (
    AgyProcessError,
    AgyRateLimitError,
    PoolDrainingError,
    PoolExhaustedError,
    PoolState,
    WarmPool,
)

SESSION_COOKIE = "ha_agy_session"
_MAX_SESSIONS = 64
_DEFAULT_SESSION_TTL_S = 24 * 3600.0
_PUBLIC_STANDALONE_PATHS = frozenset({"/api/session", "/api/session/logout"})


class SessionLoginRequest(BaseModel):
    api_key: str


class LoginCodeRequest(BaseModel):
    code: str


class TestChatRequest(BaseModel):
    model: str | None = None
    message: str


def _mask_api_key(value: str) -> str:
    if len(value) <= 8:
        return "****"
    return f"{value[:4]}…{value[-4:]}"


def _is_valid_session(
    cookie_token: str | None,
    active_sessions: OrderedDict[str, float],
    *,
    ttl_s: float = _DEFAULT_SESSION_TTL_S,
) -> bool:
    if not cookie_token:
        return False
    now = time.monotonic()
    for stored_token, created_at in list(active_sessions.items()):
        if (now - created_at) > ttl_s:
            active_sessions.pop(stored_token, None)
    matched = False
    for stored_token in list(active_sessions.keys()):
        if hmac.compare_digest(cookie_token, stored_token):
            matched = True
    return matched


def create_ingress_app(
    settings: Settings,
    server_mgr: AgyServerManager,
    warm_pool: WarmPool,
    auth_mgr: AuthManager,
    updater_mgr: UpdaterManager,
    *,
    session_ttl_s: float = _DEFAULT_SESSION_TTL_S,
) -> FastAPI:
    app = FastAPI(title="HA-Agy-Bridge Ingress UI", version="0.1.0")
    expected_key = settings.api_key.get_secret_value()
    allowed_ips = frozenset(settings.ingress_allowed_ips)
    active_sessions: OrderedDict[str, float] = OrderedDict()
    last_update_state: dict[str, Any] = {"state": "unknown"}

    @app.middleware("http")
    async def security_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        # Never trust X-Forwarded-For or X-Real-IP: rely solely on the peer socket address.
        if not settings.standalone_mode:
            client_host = request.client.host if request.client else ""
            if client_host not in allowed_ips:
                return JSONResponse(status_code=403, content={"detail": "Forbidden"})
        else:
            path = request.url.path
            if path.startswith("/api/") and path not in _PUBLIC_STANDALONE_PATHS:
                cookie_token = request.cookies.get(SESSION_COOKIE)
                if not _is_valid_session(cookie_token, active_sessions, ttl_s=session_ttl_s):
                    return JSONResponse(status_code=401, content={"detail": "Authentication required"})
        return await call_next(request)

    @app.post("/api/session")
    async def create_session(payload: SessionLoginRequest, request: Request) -> Response:
        if not settings.standalone_mode:
            raise HTTPException(status_code=404, detail="Session login is only enabled in standalone mode")
        if not payload.api_key or not hmac.compare_digest(payload.api_key, expected_key):
            raise HTTPException(status_code=401, detail="Invalid API key")

        token = secrets.token_urlsafe(32)
        active_sessions[token] = time.monotonic()
        while len(active_sessions) > _MAX_SESSIONS:
            active_sessions.popitem(last=False)

        response = JSONResponse(content={"ok": True})
        response.set_cookie(
            key=SESSION_COOKIE,
            value=token,
            httponly=True,
            samesite="strict",
            path="/",
            secure=(request.url.scheme == "https"),
        )
        return response

    @app.post("/api/session/logout")
    async def delete_session(request: Request) -> Response:
        cookie_token = request.cookies.get(SESSION_COOKIE)
        if cookie_token:
            for stored_token in list(active_sessions.keys()):
                if hmac.compare_digest(cookie_token, stored_token):
                    active_sessions.pop(stored_token, None)
        response = JSONResponse(content={"ok": True})
        response.delete_cookie(key=SESSION_COOKIE, path="/", httponly=True, samesite="strict")
        return response

    @app.get("/api/status")
    async def status() -> dict[str, Any]:
        auth_status = await auth_mgr.get_status()
        return {
            "server_state": server_mgr.state.value,
            "pool": warm_pool.status(),
            "auth": auth_status.model_dump(),
            "update_state": dict(last_update_state),
            "api_port": settings.api_port,
            "standalone_mode": settings.standalone_mode,
            "api_key_preview": _mask_api_key(expected_key),
        }

    @app.get("/api/api-key")
    async def get_api_key() -> JSONResponse:
        return JSONResponse(
            content={"api_key": expected_key},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/models")
    async def get_models() -> dict[str, Any]:
        models = await auth_mgr.get_models(force_refresh=False)
        return {
            "models": [m.model_dump() for m in models],
            "default_model": settings.default_model,
        }

    @app.post("/api/models/refresh")
    async def refresh_models() -> dict[str, Any]:
        models = await auth_mgr.get_models(force_refresh=True)
        return {
            "models": [m.model_dump() for m in models],
            "default_model": settings.default_model,
        }

    @app.get("/api/usage")
    async def get_usage() -> dict[str, Any]:
        return await auth_mgr.get_usage()

    @app.post("/api/auth/login/start", response_model=LoginSession)
    async def auth_login_start() -> LoginSession:
        return await auth_mgr.start_login()

    @app.post("/api/auth/login/submit", response_model=AuthStatus)
    async def auth_login_submit(payload: LoginCodeRequest) -> AuthStatus:
        auth_status = await auth_mgr.submit_login_code(payload.code)
        if auth_status.authenticated:
            if server_mgr.state != ServerState.RUNNING:
                await server_mgr.start()
            if warm_pool.status().get("state") != PoolState.RUNNING.value:
                await warm_pool.start()
        return auth_status

    @app.post("/api/auth/login/cancel")
    async def auth_login_cancel() -> dict[str, bool]:
        await auth_mgr.cancel_login()
        return {"ok": True}

    @app.post("/api/auth/logout", response_model=AuthStatus)
    async def auth_logout() -> AuthStatus:
        await warm_pool.pause_and_stop(settings.drain_timeout_s)
        await server_mgr.stop()
        return await auth_mgr.logout()

    @app.get("/api/update/check", response_model=UpdateStatus)
    async def update_check() -> UpdateStatus:
        result = await updater_mgr.check_update()
        last_update_state.clear()
        last_update_state.update(result.model_dump())
        return result

    @app.post("/api/update/apply", response_model=UpdateResult)
    async def update_apply() -> UpdateResult:
        result = await updater_mgr.perform_update()
        state_label = "updated" if result.success else ("rolled_back" if result.rolled_back else "error")
        last_update_state.clear()
        last_update_state.update(
            {
                "state": state_label,
                "current_version": result.new_version if result.success else result.previous_version,
                "error": result.error,
                "last_result": result.model_dump(),
            }
        )
        return result

    @app.post("/api/test-chat")
    async def test_chat(payload: TestChatRequest) -> dict[str, Any]:
        raw_model = payload.model if payload.model is not None else settings.default_model
        try:
            model = validate_model(raw_model)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        prompt = format_messages_to_prompt([{"role": "user", "content": payload.message}])
        warm_hits_before = int(warm_pool.status().get("warm_hits", 0))
        started_at = time.monotonic()

        chunks: list[str] = []
        usage: dict[str, int] = {}
        saw_delta = False
        try:
            async for event in warm_pool.acquire_and_run(model, prompt):
                if event.kind == "delta":
                    saw_delta = True
                    chunks.append(event.text)
                elif event.kind == "result":
                    if not saw_delta and event.text:
                        chunks.append(event.text)
                    usage = event.usage
                elif event.kind == "error":
                    raise HTTPException(status_code=502, detail=event.error or "agy error")
        except (PoolDrainingError, PoolExhaustedError) as exc:
            raise HTTPException(status_code=503, detail=str(exc), headers={"Retry-After": "2"}) from exc
        except AgyRateLimitError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        except (AgyProcessError, TimeoutError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        latency_ms = int((time.monotonic() - started_at) * 1000)
        warm_hit = int(warm_pool.status().get("warm_hits", 0)) > warm_hits_before
        return {
            "response": "".join(chunks),
            "latency_ms": latency_ms,
            "usage": usage,
            "warm_hit": warm_hit,
        }

    static_dir = Path(__file__).resolve().parent / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")
    return app
