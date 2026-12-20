from __future__ import annotations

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
