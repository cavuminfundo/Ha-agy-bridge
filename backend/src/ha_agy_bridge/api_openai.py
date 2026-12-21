from __future__ import annotations

import hmac
import json
import logging
import math
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ha_agy_bridge import __version__

from .agy_server import AgyServerManager, ServerState
from .auth import AuthManager
from .config import Settings, validate_model
from .tool_adapter import (
    InvalidAttachmentError,
    ParsedToolCall,
    ToolStreamParser,
    extract_messages_and_attachments,
)
from .updater import UpdaterManager
from .warm_pool import (
    AgyEvent,
    AgyProcessError,
    AgyRateLimitError,
    PoolDrainingError,
    PoolExhaustedError,
    PoolState,
    WarmPool,
)

logger = logging.getLogger(__name__)


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str | None = None
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]] | None = None
    stream: bool = False
    timeout: float | None = Field(default=None, gt=0, allow_inf_nan=False)

    @field_validator("timeout", mode="before")
    @classmethod
    def _check_timeout(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError("timeout must not be a boolean")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("timeout must be finite")
        return value


def _extract_declared_tool_names(tools: list[dict[str, Any]] | None) -> set[str]:
    names: set[str] = set()
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        func = tool.get("function")
        if isinstance(func, dict) and isinstance(func.get("name"), str) and func["name"]:
            names.add(func["name"])
        elif isinstance(tool.get("name"), str) and tool["name"]:
            names.add(tool["name"])
    return names


def _normalize_usage(raw: dict[str, int]) -> dict[str, int]:
    prompt_tokens = raw.get("prompt_tokens", raw.get("input_tokens", 0))
    completion_tokens = raw.get("completion_tokens", raw.get("output_tokens", 0))
    total_tokens = raw.get("total_tokens", prompt_tokens + completion_tokens)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }


def _sse_chunk(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _build_stream_chunk(
    completion_id: str,
    created: int,
    model: str,
    delta: dict[str, Any],
    finish_reason: str | None = None,
) -> str:
    return _sse_chunk(
        {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "delta": delta,
                    "finish_reason": finish_reason,
                }
            ],
        }
    )


def _format_tool_call_delta(call: ParsedToolCall) -> dict[str, Any]:
    return {
        "tool_calls": [
            {
                "index": call.index,
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": call.arguments_json,
                },
            }
        ]
    }


def _raise_pool_http_error(exc: Exception) -> None:
    if isinstance(exc, (PoolDrainingError, PoolExhaustedError)):
        raise HTTPException(status_code=503, detail=str(exc), headers={"Retry-After": "2"}) from exc
    if isinstance(exc, AgyRateLimitError):
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    raise HTTPException(status_code=502, detail=str(exc)) from exc


async def _prime_stream(
    stream_iter: AsyncIterator[AgyEvent],
) -> AgyEvent | None:
    try:
        return await anext(stream_iter)
    except StopAsyncIteration:
        return None
    except (PoolDrainingError, PoolExhaustedError, AgyRateLimitError, AgyProcessError, TimeoutError) as exc:
        await stream_iter.aclose()
        _raise_pool_http_error(exc)
    return None


_BODY_TOO_LARGE_JSON = b'{"detail":"Request body too large"}'
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})


class _BodySizeLimitMiddleware:
    """Pure ASGI limit guard that avoids BaseHTTPMiddleware interference with SSE."""

    def __init__(self, app: Any, max_body_bytes: int) -> None:
        self.app = app
        self._max_body_bytes = max_body_bytes

    async def _send_413(self, send: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(_BODY_TOO_LARGE_JSON)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": _BODY_TOO_LARGE_JSON})

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        for key, value in scope.get("headers") or ():
            if key.lower() == b"content-length":
                try:
                    if int(value) > self._max_body_bytes:
                        await self._send_413(send)
                        return
                except ValueError:
                    pass

        if scope.get("method") not in _BODY_METHODS:
            await self.app(scope, receive, send)
            return

        chunks: list[bytes] = []
        total = 0
        disconnected_msg: dict[str, Any] | None = None
        while True:
            message = await receive()
            if message.get("type") != "http.request":
                disconnected_msg = message
                break
            body = message.get("body", b"")
            total += len(body)
            if total > self._max_body_bytes:
                await self._send_413(send)
                return
            if body:
                chunks.append(body)
            if not message.get("more_body", False):
                break

        buffered = b"".join(chunks)
        sent_buffered = False

        async def replay_receive() -> dict[str, Any]:
            nonlocal sent_buffered, disconnected_msg
            if not sent_buffered:
                sent_buffered = True
                return {"type": "http.request", "body": buffered, "more_body": False}
            if disconnected_msg is not None:
                msg = disconnected_msg
                disconnected_msg = None
                return msg
            return await receive()

        await self.app(scope, replay_receive, send)


def create_openai_app(
    settings: Settings,
    server_mgr: AgyServerManager,
    warm_pool: WarmPool,
    auth_mgr: AuthManager,
    updater_mgr: UpdaterManager | None = None,
) -> FastAPI:
    app = FastAPI(title="HA-Agy-Bridge OpenAI API", version=__version__)
    max_body_bytes = max(
        2 * 1024 * 1024,
        (settings.max_total_attachment_bytes * 4 // 3) + 4 * 1024 * 1024,
    )
    app.add_middleware(_BodySizeLimitMiddleware, max_body_bytes=max_body_bytes)
    expected_key = settings.api_key.get_secret_value()

    async def require_bearer(authorization: str | None = Header(default=None)) -> None:
        if not authorization:
            raise HTTPException(status_code=401, detail="Missing Authorization header")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token or not hmac.compare_digest(token.strip(), expected_key):
            raise HTTPException(status_code=401, detail="Invalid bearer token")

    @app.get("/health")
    async def health() -> dict[str, Any]:
        auth_status = await auth_mgr.get_status()
        pool_status = warm_pool.status()
        healthy = (
            auth_status.authenticated
            and server_mgr.state == ServerState.RUNNING
            and pool_status.get("state") == PoolState.RUNNING.value
        )
        warm_hits = int(pool_status.get("warm_hits", 0))
        on_demand_spawns = int(pool_status.get("on_demand_spawns", 0))
        total = warm_hits + on_demand_spawns
        requests_served = int(pool_status["requests_served"]) if "requests_served" in pool_status else total
        warm_hit_rate = (
            pool_status["warm_hit_rate"]
            if "warm_hit_rate" in pool_status
            else (round((warm_hits / total) * 100.0, 1) if total > 0 else None)
        )
        cli_info = (
            updater_mgr.cached_status()
            if updater_mgr is not None
            else {
                "cli_version": None,
                "cli_latest_version": None,
                "cli_update_available": False,
            }
        )
        return {
            "status": "ok" if healthy else "degraded",
            "authenticated": auth_status.authenticated,
            "ready_slots": int(pool_status.get("ready_slots", 0)),
            "warm_hits": warm_hits,
            "on_demand_spawns": on_demand_spawns,
            "requests_served": requests_served,
            "warm_hit_rate": warm_hit_rate,
            **cli_info,
        }

    @app.get("/v1/models", dependencies=[Depends(require_bearer)])
    async def list_models() -> dict[str, Any]:
        models = await auth_mgr.get_models()
        return {
            "object": "list",
            "data": [
                {"id": m.id, "object": "model", "owned_by": "antigravity"}
                for m in models
            ],
        }

    @app.post("/v1/chat/completions", dependencies=[Depends(require_bearer)])
    async def chat_completions(req: ChatCompletionRequest) -> Any:
        raw_model = req.model if req.model is not None else settings.default_model
        try:
            model = validate_model(raw_model)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        declared_tools = _extract_declared_tool_names(req.tools)
        try:
            prompt, attachments = extract_messages_and_attachments(
                req.messages,
                req.tools,
                max_attachments=settings.max_attachments_per_request,
                max_attachment_bytes=settings.max_attachment_bytes,
                max_total_bytes=settings.max_total_attachment_bytes,
            )
        except InvalidAttachmentError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        parser = ToolStreamParser(declared_tools)
        completion_id = f"chatcmpl-{uuid4().hex[:16]}"
        created = int(time.time())

        run_kwargs: dict[str, Any] = {}
        if req.timeout is not None:
            run_kwargs["timeout"] = min(req.timeout, settings.max_request_timeout_s)
        if attachments:
            run_kwargs["attachments"] = attachments
        # Prime the generator before returning StreamingResponse so acquire errors map to real HTTP status codes.
        stream_iter = warm_pool.acquire_and_run(model, prompt, **run_kwargs)
        first_event = await _prime_stream(stream_iter)
        if first_event is not None and first_event.kind == "error":
            await stream_iter.aclose()
            raise HTTPException(status_code=502, detail=first_event.error or "agy error")

        if req.stream:
            async def event_stream() -> AsyncIterator[str]:
                saw_delta = False
                yield _build_stream_chunk(completion_id, created, model, {"role": "assistant"})
                try:
                    current = first_event
                    while current is not None:
                        if current.kind == "delta":
                            saw_delta = True
                            for safe_text in parser.feed(current.text):
                                if safe_text:
                                    yield _build_stream_chunk(completion_id, created, model, {"content": safe_text})
                        elif current.kind == "result":
                            if not saw_delta and current.text:
                                for safe_text in parser.feed(current.text):
                                    if safe_text:
                                        yield _build_stream_chunk(completion_id, created, model, {"content": safe_text})
                        elif current.kind == "error":
                            yield _sse_chunk({"error": {"message": current.error or "agy error", "type": "server_error"}})
                            yield "data: [DONE]\n\n"
                            return
                        try:
                            current = await anext(stream_iter)
                        except StopAsyncIteration:
                            current = None
                except AgyRateLimitError as exc:
                    yield _sse_chunk({"error": {"message": str(exc), "type": "rate_limit_error"}})
                    yield "data: [DONE]\n\n"
                    return
                except (AgyProcessError, TimeoutError) as exc:
                    yield _sse_chunk({"error": {"message": str(exc), "type": "server_error"}})
                    yield "data: [DONE]\n\n"
                    return
                finally:
                    await stream_iter.aclose()

                trailing, tool_calls = parser.finalize()
                for text in trailing:
                    if text:
                        yield _build_stream_chunk(completion_id, created, model, {"content": text})
                for call in tool_calls:
                    yield _build_stream_chunk(completion_id, created, model, _format_tool_call_delta(call))
                finish_reason = "tool_calls" if tool_calls else "stop"
                yield _build_stream_chunk(completion_id, created, model, {}, finish_reason=finish_reason)
                yield "data: [DONE]\n\n"

            return StreamingResponse(
                event_stream(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                },
            )

        content_parts: list[str] = []
        usage: dict[str, int] = {}
        saw_delta = False
        try:
            current = first_event
            while current is not None:
                if current.kind == "delta":
                    saw_delta = True
                    content_parts.extend(parser.feed(current.text))
                elif current.kind == "result":
                    if not saw_delta and current.text:
                        content_parts.extend(parser.feed(current.text))
                    usage = current.usage
                elif current.kind == "error":
                    raise HTTPException(status_code=502, detail=current.error or "agy error")
                try:
                    current = await anext(stream_iter)
                except StopAsyncIteration:
                    current = None
        except (PoolDrainingError, PoolExhaustedError, AgyRateLimitError, AgyProcessError, TimeoutError) as exc:
            _raise_pool_http_error(exc)
        finally:
            await stream_iter.aclose()

        trailing, tool_calls = parser.finalize()
        content_parts.extend(trailing)
        full_content = "".join(content_parts)

        message: dict[str, Any] = {
            "role": "assistant",
            "content": full_content if (full_content or not tool_calls) else None,
        }
        if tool_calls:
            message["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments_json},
                }
                for call in tool_calls
            ]
        finish_reason = "tool_calls" if tool_calls else "stop"
        return {
            "id": completion_id,
            "object": "chat.completion",
            "created": created,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": finish_reason,
                }
            ],
            "usage": _normalize_usage(usage),
        }

    return app
