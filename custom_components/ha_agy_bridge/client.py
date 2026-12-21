from __future__ import annotations

from collections.abc import AsyncIterator
import json
from typing import Any

import httpx

from .const import REQUEST_TIMEOUT_TRANSPORT_MARGIN_S


class AgyBridgeError(Exception):
    """Base error raised by AgyBridgeClient."""


class AgyAuthError(AgyBridgeError):
    """Raised when the bridge rejects the API key (401/403)."""


class AgyRateLimitError(AgyBridgeError):
    """Raised when the bridge or upstream hits rate limits (429)."""


class AgyUnavailableError(AgyBridgeError):
    """Raised when the bridge is unreachable, times out, or returns 5xx."""


def build_base_url(host: str, port: int, use_ssl: bool = False) -> str:
    scheme = "https" if use_ssl else "http"
    formatted_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"{scheme}://{formatted_host}:{port}"


def _raise_for_status(status_code: int, text: str) -> None:
    if status_code in (401, 403):
        raise AgyAuthError("Invalid API key or unauthorized request")
    if status_code == 429:
        raise AgyRateLimitError("Bridge rate limit exceeded")
    if status_code >= 500:
        raise AgyUnavailableError(f"Bridge returned HTTP {status_code}")
    if status_code >= 400:
        raise AgyBridgeError(f"HTTP {status_code}: {text}")


def sanitize_json_schema(value: Any) -> Any:
    """Convert voluptuous-openapi output into JSON-serializable values."""
    # Import at runtime so this module stays importable without HA dependencies.
    try:
        import voluptuous_openapi
    except ImportError:
        unsupported = None
    else:
        unsupported = getattr(voluptuous_openapi, "UNSUPPORTED", None)

    def _sanitize(item: Any) -> Any:
        if (unsupported is not None and item is unsupported) or type(item).__name__ == "_Unsupported":
            return {}
        if isinstance(item, dict):
            return {str(k): _sanitize(v) for k, v in item.items()}
        if isinstance(item, (list, tuple)):
            return [_sanitize(entry) for entry in item]
        if item is None or isinstance(item, (bool, int, float, str)):
            return item
        return str(item)

    return _sanitize(value)


class AgyBridgeClient:
    """Async HTTP client for the OpenAI-compatible Antigravity Bridge API."""

    def __init__(self, base_url: str, api_key: str, timeout: float = 60.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
        )

    async def _request(
        self,
        method: str,
        path: str,
        json_body: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        request_kwargs: dict[str, Any] = {"json": json_body}
        # Omit timeout when None so httpx keeps the client default instead of disabling timeouts.
        if timeout is not None:
            request_kwargs["timeout"] = timeout
        try:
            response = await self._client.request(method, path, **request_kwargs)
        except (httpx.TimeoutException, httpx.RequestError) as exc:
            raise AgyUnavailableError(f"Bridge connection failed: {exc}") from exc

        _raise_for_status(response.status_code, response.text)

        try:
            payload = response.json()
        except ValueError as exc:
            raise AgyUnavailableError("Invalid JSON payload from bridge") from exc

        if not isinstance(payload, dict):
            raise AgyUnavailableError("Expected JSON object response from bridge")
        return payload

    async def health(self) -> dict[str, Any]:
        return await self._request("GET", "/health")

    async def list_models(self) -> list[str]:
        payload = await self._request("GET", "/v1/models")
        items = payload.get("data")
        if not isinstance(items, list):
            raise AgyUnavailableError("Invalid /v1/models payload structure")
        return [
            item["id"]
            for item in items
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        ]

    async def chat_completions(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
        }
        if tools is not None:
            body["tools"] = tools
        request_timeout: float | None = None
        if timeout is not None:
            timeout_s = float(timeout)
            body["timeout"] = timeout_s
            request_timeout = timeout_s + REQUEST_TIMEOUT_TRANSPORT_MARGIN_S
        return await self._request(
            "POST",
            "/v1/chat/completions",
            json_body=body,
            timeout=request_timeout,
        )

    async def chat_completions_stream(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        timeout: float | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
        }
        if tools is not None:
            body["tools"] = tools
        stream_kwargs: dict[str, Any] = {"json": body}
        if timeout is not None:
            timeout_s = float(timeout)
            body["timeout"] = timeout_s
            stream_kwargs["timeout"] = timeout_s + REQUEST_TIMEOUT_TRANSPORT_MARGIN_S

        try:
            async with self._client.stream("POST", "/v1/chat/completions", **stream_kwargs) as response:
                if response.status_code >= 400:
                    # Streaming responses are unread by default; load body before raising.
                    await response.aread()
                    _raise_for_status(response.status_code, response.text)
                async for line in response.aiter_lines():
                    if not line or line.startswith(":") or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data:
                        continue
                    if data == "[DONE]":
                        return
                    try:
                        chunk = json.loads(data)
                    except ValueError as exc:
                        raise AgyUnavailableError("Invalid SSE JSON payload from bridge") from exc
                    if not isinstance(chunk, dict):
                        raise AgyUnavailableError("Expected JSON object SSE chunk from bridge")
                    error = chunk.get("error")
                    if isinstance(error, dict):
                        message = str(error.get("message") or "Bridge stream error")
                        if error.get("type") == "rate_limit_error":
                            raise AgyRateLimitError(message)
                        raise AgyBridgeError(message)
                    if error:
                        raise AgyBridgeError(str(error))
                    yield chunk
        except (httpx.TimeoutException, httpx.RequestError) as exc:
            raise AgyUnavailableError(f"Bridge connection failed: {exc}") from exc

    async def close(self) -> None:
        await self._client.aclose()
