from __future__ import annotations

import math
from typing import Any

DOMAIN = "ha_agy_bridge"

DEFAULT_PORT = 8000
DEFAULT_MODEL = "gemini-helium-low"
DEFAULT_USE_SSL = False
DEFAULT_HEALTH_INTERVAL_SECONDS = 30
DEFAULT_SYSTEM_PROMPT = ""
DEFAULT_LLM_HASS_API: list[str] = ["assist"]
MAX_TOOL_ITERATIONS = 10

CONF_HOST = "host"
CONF_PORT = "port"
CONF_API_KEY = "api_key"
CONF_MODEL = "model"
CONF_SYSTEM_PROMPT = "system_prompt"
CONF_USE_SSL = "use_ssl"
CONF_LLM_HASS_API = "llm_hass_api"
CONF_REQUEST_TIMEOUT = "request_timeout"

DEFAULT_REQUEST_TIMEOUT = 60
MIN_REQUEST_TIMEOUT = 10
MAX_REQUEST_TIMEOUT = 300
REQUEST_TIMEOUT_TRANSPORT_MARGIN_S = 5.0


def parse_request_timeout(raw: Any) -> int:
    """Validate and clamp a per-request timeout value in seconds."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        return DEFAULT_REQUEST_TIMEOUT
    return max(MIN_REQUEST_TIMEOUT, min(MAX_REQUEST_TIMEOUT, int(raw)))
