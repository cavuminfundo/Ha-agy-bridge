from __future__ import annotations

from typing import Any

import httpx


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
    ) -> dict[str, Any]:
        try:
            response = await self._client.request(method, path, json=json_body)
        except (httpx.TimeoutException, httpx.RequestError) as exc:
            raise AgyUnavailableError(f"Bridge connection failed: {exc}") from exc

        if response.status_code in (401, 403):
            raise AgyAuthError("Invalid API key or unauthorized request")
        if response.status_code == 429:
            raise AgyRateLimitError("Bridge rate limit exceeded")
        if response.status_code >= 500:
            raise AgyUnavailableError(f"Bridge returned HTTP {response.status_code}")
        if response.status_code >= 400:
            raise AgyBridgeError(f"HTTP {response.status_code}: {response.text}")

        try:
            payload = response.json()
        except ValueError as exc:
            raise AgyUnavailableError("Invalid JSON payload from bridge") from exc

        if not isinstance(payload, dict):
            raise AgyUnavailableError("Expected JSON object response from bridge")
        return payload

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
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
        }
        if tools is not None:
            body["tools"] = tools
        return await self._request("POST", "/v1/chat/completions", json_body=body)

    async def close(self) -> None:
        await self._client.aclose()
