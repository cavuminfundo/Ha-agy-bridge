from __future__ import annotations

from collections.abc import Iterable, Mapping
import logging
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import llm
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
)

from .client import AgyAuthError, AgyBridgeClient, AgyBridgeError, build_base_url
from .const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_LLM_HASS_API,
    CONF_MODEL,
    CONF_PORT,
    CONF_REQUEST_TIMEOUT,
    CONF_SYSTEM_PROMPT,
    CONF_USE_SSL,
    DEFAULT_LLM_HASS_API,
    DEFAULT_MODEL,
    DEFAULT_PORT,
    DEFAULT_REQUEST_TIMEOUT,
    DEFAULT_SYSTEM_PROMPT,
    DEFAULT_USE_SSL,
    DOMAIN,
    MAX_REQUEST_TIMEOUT,
    MIN_REQUEST_TIMEOUT,
    parse_request_timeout,
)

if TYPE_CHECKING:
    from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

_LOGGER = logging.getLogger(__name__)


def _normalize_llm_hass_api(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        cleaned = raw.strip()
        return [cleaned] if cleaned else []
    if isinstance(raw, (bytes, Mapping)):
        return []
    if isinstance(raw, Iterable):
        result: list[str] = []
        seen: set[str] = set()
        for item in raw:
            if isinstance(item, str):
                cleaned = item.strip()
                if cleaned and cleaned not in seen:
                    seen.add(cleaned)
                    result.append(cleaned)
        return result
    return []


def _parse_port(raw_port: Any, fallback_port: int | None) -> int:
    for candidate in (raw_port, fallback_port, DEFAULT_PORT):
        if candidate is None:
            continue
        try:
            port = int(candidate)
        except (TypeError, ValueError):
            continue
        if 1 <= port <= 65535:
            return port
    return DEFAULT_PORT


async def _fetch_models(host: str, port: int, use_ssl: bool, api_key: str) -> list[str]:
    client = AgyBridgeClient(build_base_url(host, port, use_ssl), api_key, timeout=15.0)
    try:
        return await client.list_models()
    finally:
        await client.close()


class AgyBridgeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config flow for Antigravity Bridge."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered_host: str = ""
        self._discovered_port: int = DEFAULT_PORT
        self._discovered_use_ssl: bool = DEFAULT_USE_SSL

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo) -> ConfigFlowResult:
        host = discovery_info.host
        properties = discovery_info.properties or {}
        port = _parse_port(properties.get("api_port"), discovery_info.port)

        await self.async_set_unique_id(f"{host}:{port}")
        self._abort_if_unique_id_configured()

        self._discovered_host = host
        self._discovered_port = port
        self._discovered_use_ssl = DEFAULT_USE_SSL
        self.context["title_placeholders"] = {"host": host, "port": str(port)}
        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._async_handle_credentials_step(
            step_id="zeroconf_confirm",
            user_input=user_input,
            default_host=self._discovered_host,
            default_port=self._discovered_port,
            default_use_ssl=self._discovered_use_ssl,
            description_placeholders={"host": self._discovered_host, "port": str(self._discovered_port)},
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._async_handle_credentials_step(
            step_id="user",
            user_input=user_input,
            default_host="",
            default_port=DEFAULT_PORT,
            default_use_ssl=DEFAULT_USE_SSL,
        )

    async def _async_handle_credentials_step(
        self,
        step_id: str,
        user_input: dict[str, Any] | None,
        default_host: str,
        default_port: int,
        default_use_ssl: bool,
        description_placeholders: dict[str, str] | None = None,
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            host = str(user_input[CONF_HOST]).strip()
            port = int(user_input[CONF_PORT])
            use_ssl = bool(user_input.get(CONF_USE_SSL, False))
            token = str(user_input[CONF_API_KEY]).strip()

            try:
                models = await _fetch_models(host, port, use_ssl, token)
            except AgyAuthError:
                errors["base"] = "invalid_auth"
            except AgyBridgeError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error validating Antigravity Bridge connection")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(f"{host}:{port}")
                self._abort_if_unique_id_configured()
                initial_model = DEFAULT_MODEL if DEFAULT_MODEL in models else (models[0] if models else DEFAULT_MODEL)
                entry_data: dict[str, Any] = {
                    CONF_HOST: host,
                    CONF_PORT: port,
                    CONF_USE_SSL: use_ssl,
                }
                entry_data[CONF_API_KEY] = token
                return self.async_create_entry(
                    title=f"Antigravity Bridge ({host}:{port})",
                    data=entry_data,
                    options={
                        CONF_MODEL: initial_model,
                        CONF_SYSTEM_PROMPT: DEFAULT_SYSTEM_PROMPT,
                        CONF_LLM_HASS_API: list(DEFAULT_LLM_HASS_API),
                        CONF_REQUEST_TIMEOUT: DEFAULT_REQUEST_TIMEOUT,
                    },
                )

            default_host = host
            default_port = port
            default_use_ssl = use_ssl

        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=default_host): str,
                vol.Required(CONF_PORT, default=default_port): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=65535)
                ),
                vol.Optional(CONF_USE_SSL, default=default_use_ssl): bool,
                vol.Required(CONF_API_KEY): str,
            }
        )
        return self.async_show_form(
            step_id=step_id,
            data_schema=schema,
            errors=errors,
            description_placeholders=description_placeholders,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return AgyBridgeOptionsFlow(config_entry)


class AgyBridgeOptionsFlow(OptionsFlow):
    """Options flow for selecting model and system prompt."""

    def __init__(self, config_entry: ConfigEntry) -> None:
        self._entry = config_entry

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            model = str(user_input.get(CONF_MODEL, DEFAULT_MODEL)).strip() or DEFAULT_MODEL
            system_prompt = str(user_input.get(CONF_SYSTEM_PROMPT, DEFAULT_SYSTEM_PROMPT))
            llm_hass_api = _normalize_llm_hass_api(user_input.get(CONF_LLM_HASS_API, []))
            request_timeout = parse_request_timeout(user_input.get(CONF_REQUEST_TIMEOUT))
            return self.async_create_entry(
                title="",
                data={
                    CONF_MODEL: model,
                    CONF_SYSTEM_PROMPT: system_prompt,
                    CONF_LLM_HASS_API: list(llm_hass_api),
                    CONF_REQUEST_TIMEOUT: request_timeout,
                },
            )

        current_model = str(self._entry.options.get(CONF_MODEL, DEFAULT_MODEL))
        current_prompt = str(self._entry.options.get(CONF_SYSTEM_PROMPT, DEFAULT_SYSTEM_PROMPT))
        current_timeout = parse_request_timeout(self._entry.options.get(CONF_REQUEST_TIMEOUT))
        if CONF_LLM_HASS_API in self._entry.options:
            current_llm_apis = _normalize_llm_hass_api(self._entry.options[CONF_LLM_HASS_API])
        else:
            current_llm_apis = list(DEFAULT_LLM_HASS_API)

        api_options = [
            SelectOptionDict(value=api.id, label=api.name)
            for api in llm.async_get_apis(self.hass)
        ]
        # Keep previously saved API IDs selectable to avoid vol.Invalid if an API is missing.
        existing_api_ids = {opt["value"] for opt in api_options}
        for api_id in current_llm_apis:
            if api_id not in existing_api_ids:
                api_options.append(SelectOptionDict(value=api_id, label=api_id))
                existing_api_ids.add(api_id)

        models: list[str] = []
        try:
            models = await _fetch_models(
                host=str(self._entry.data[CONF_HOST]),
                port=int(self._entry.data[CONF_PORT]),
                use_ssl=bool(self._entry.data.get(CONF_USE_SSL, DEFAULT_USE_SSL)),
                api_key=str(self._entry.data[CONF_API_KEY]),
            )
        except AgyBridgeError:
            _LOGGER.debug("Bridge offline while loading options; falling back to text input for model")

        if models:
            choices = list(dict.fromkeys([*models, current_model]))
            model_selector: Any = SelectSelector(
                SelectSelectorConfig(
                    options=choices,
                    mode=SelectSelectorMode.DROPDOWN,
                    custom_value=True,
                )
            )
        else:
            model_selector = str

        schema = vol.Schema(
            {
                vol.Required(CONF_MODEL, default=current_model): model_selector,
                vol.Optional(CONF_SYSTEM_PROMPT, default=current_prompt): TextSelector(
                    TextSelectorConfig(multiline=True)
                ),
                vol.Optional(CONF_LLM_HASS_API, default=current_llm_apis): SelectSelector(
                    SelectSelectorConfig(
                        options=api_options,
                        multiple=True,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional(CONF_REQUEST_TIMEOUT, default=current_timeout): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_REQUEST_TIMEOUT,
                        max=MAX_REQUEST_TIMEOUT,
                        step=1,
                        mode=NumberSelectorMode.BOX,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
