from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
import contextlib
import json
import logging
from typing import Any, Literal

import voluptuous_openapi
from homeassistant.components import conversation
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import ulid

from .attachments import AttachmentError, async_prepare_chat_log_user_contents
from .client import (
    AgyAuthError,
    AgyBridgeClient,
    AgyBridgeError,
    AgyRateLimitError,
    AgyUnavailableError,
    sanitize_json_schema,
)
from .const import (
    CONF_LLM_HASS_API,
    CONF_MODEL,
    CONF_REQUEST_TIMEOUT,
    CONF_SYSTEM_PROMPT,
    DEFAULT_LLM_HASS_API,
    DEFAULT_MODEL,
    DEFAULT_SYSTEM_PROMPT,
    DOMAIN,
    MAX_TOOL_ITERATIONS,
    parse_request_timeout,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([AgyBridgeConversationEntity(entry)])


def _resolve_llm_hass_api(options: Mapping[str, Any]) -> list[str] | None:
    # Legacy entries without the option key default to Assist.
    if CONF_LLM_HASS_API not in options:
        return list(DEFAULT_LLM_HASS_API)
    raw = options[CONF_LLM_HASS_API]
    if raw is None:
        return None
    if isinstance(raw, str):
        cleaned = raw.strip()
        return [cleaned] if cleaned else None
    if isinstance(raw, (bytes, Mapping)):
        return None
    if isinstance(raw, Iterable):
        result: list[str] = []
        seen: set[str] = set()
        for item in raw:
            if isinstance(item, str):
                cleaned = item.strip()
                if cleaned and cleaned not in seen:
                    seen.add(cleaned)
                    result.append(cleaned)
        return result or None
    return None


_sanitize_json_schema = sanitize_json_schema


def _format_tool(
    tool: llm.Tool,
    custom_serializer: Callable[[Any], Any] | None,
) -> dict[str, Any]:
    if not tool.parameters:
        params: dict[str, Any] = {"type": "object", "properties": {}}
    else:
        raw_params = voluptuous_openapi.convert(
            tool.parameters,
            custom_serializer=custom_serializer,
        )
        sanitized = _sanitize_json_schema(raw_params)
        params = (
            sanitized
            if isinstance(sanitized, dict) and sanitized
            else {"type": "object", "properties": {}}
        )
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description or "",
            "parameters": params,
        },
    }


def _chat_log_to_openai_messages(content: Iterable[Any]) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for item in content:
        role = getattr(item, "role", None)
        if role in ("system", "user"):
            text = getattr(item, "content", None)
            if isinstance(text, str) and text.strip():
                messages.append({"role": role, "content": text})
        elif role == "assistant":
            text = getattr(item, "content", None)
            tool_calls = getattr(item, "tool_calls", None) or []
            formatted_calls = [
                {
                    "id": tc.id or ulid.ulid_now(),
                    "type": "function",
                    "function": {
                        "name": tc.tool_name,
                        "arguments": json.dumps(
                            tc.tool_args, ensure_ascii=False, default=str
                        ),
                    },
                }
                for tc in tool_calls
            ]
            has_text = isinstance(text, str) and bool(text.strip())
            if has_text or formatted_calls:
                msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": text if has_text else None,
                }
                if formatted_calls:
                    msg["tool_calls"] = formatted_calls
                messages.append(msg)
        elif role == "tool_result":
            # Prefer ToolResultContent.result without touching the deprecated tool_result property (HA 2027.11).
            tool_result = item.result if hasattr(item, "result") else getattr(item, "tool_result", None)
            serialized = (
                tool_result
                if isinstance(tool_result, str)
                else json.dumps(tool_result, ensure_ascii=False, default=str)
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": item.tool_call_id,
                    "name": item.tool_name,
                    "content": serialized,
                }
            )
    return messages


async def _async_chat_log_to_openai_messages(
    hass: Any | None,
    content: Iterable[Any],
    *,
    attachment_cache: dict[tuple[str, str], tuple[str, int]] | None = None,
) -> list[dict[str, Any]]:
    items = list(content)
    user_entries: list[tuple[int, str, Sequence[Any]]] = []
    for idx, item in enumerate(items):
        if getattr(item, "role", None) == "user":
            text = getattr(item, "content", None)
            cleaned_text = text if isinstance(text, str) else ""
            attachments = list(getattr(item, "attachments", None) or [])
            if cleaned_text.strip() or attachments:
                user_entries.append((idx, cleaned_text, attachments))

    prepared_users = await async_prepare_chat_log_user_contents(
        hass,
        user_entries,
        cache=attachment_cache,
    )

    messages: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        role = getattr(item, "role", None)
        if role == "user":
            if idx in prepared_users:
                user_content = prepared_users[idx]
                if (isinstance(user_content, str) and user_content.strip()) or (
                    isinstance(user_content, list) and user_content
                ):
                    messages.append({"role": "user", "content": user_content})
        elif role in ("system", "assistant", "tool_result"):
            # Reuse the sync formatter so ToolResultContent.result preference stays single-sourced.
            messages.extend(_chat_log_to_openai_messages([item]))
    return messages


def _extract_reply_text(message: Mapping[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
        return "".join(parts).strip()
    return ""


def _parse_tool_calls(raw_tool_calls: list[Any]) -> list[llm.ToolInput]:
    valid_tool_inputs: list[llm.ToolInput] = []
    for entry in raw_tool_calls:
        if not isinstance(entry, dict):
            _LOGGER.warning("Skipping non-dict tool call entry: %r", entry)
            continue
        func = entry.get("function")
        if func is not None and not isinstance(func, dict):
            _LOGGER.warning("Skipping tool call with invalid function field: %r", entry)
            continue
        if isinstance(func, dict):
            raw_name = func.get("name")
            raw_args = func.get("arguments")
        else:
            raw_name = entry.get("name")
            raw_args = entry.get("arguments")

        if not isinstance(raw_name, str) or not raw_name.strip():
            _LOGGER.warning("Skipping tool call missing name: %r", entry)
            continue

        raw_id = entry.get("id")
        call_id = raw_id if isinstance(raw_id, str) and raw_id.strip() else ulid.ulid_now()

        if raw_args is None:
            tool_args: dict[str, Any] = {}
        elif isinstance(raw_args, str):
            if not raw_args.strip():
                tool_args = {}
            else:
                try:
                    parsed_args = json.loads(raw_args)
                except json.JSONDecodeError:
                    _LOGGER.warning("Skipping tool call %s with malformed JSON arguments", raw_name)
                    continue
                if not isinstance(parsed_args, dict):
                    _LOGGER.warning("Skipping tool call %s with non-object arguments", raw_name)
                    continue
                tool_args = parsed_args
        elif isinstance(raw_args, dict):
            tool_args = raw_args
        else:
            _LOGGER.warning("Skipping tool call %s with unsupported arguments type", raw_name)
            continue

        valid_tool_inputs.append(
            llm.ToolInput(id=call_id, tool_name=raw_name.strip(), tool_args=tool_args)
        )

    return valid_tool_inputs


def _parse_completion_message(
    payload: dict[str, Any],
) -> tuple[str, list[llm.ToolInput], bool]:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return "", [], False
    first = choices[0]
    if not isinstance(first, dict):
        return "", [], False
    message = first.get("message")
    if not isinstance(message, dict):
        return "", [], False

    reply_text = _extract_reply_text(message)
    raw_tool_calls = message.get("tool_calls")
    had_raw_tool_calls = isinstance(raw_tool_calls, list) and len(raw_tool_calls) > 0
    if not had_raw_tool_calls:
        return reply_text, [], False

    return reply_text, _parse_tool_calls(raw_tool_calls), True


def _accumulate_tool_call_deltas(
    raw_calls: list[Any],
    accum: dict[int, dict[str, Any]],
    invalid_entries: list[Any],
) -> None:
    for tc in raw_calls:
        if not isinstance(tc, dict):
            invalid_entries.append(tc)
            continue
        idx = tc.get("index")
        if not isinstance(idx, int) or isinstance(idx, bool):
            idx = 0
        entry = accum.setdefault(idx, {"id": "", "name": "", "arguments": ""})
        raw_id = tc.get("id")
        if isinstance(raw_id, str) and raw_id:
            entry["id"] = raw_id
        func = tc.get("function")
        if func is not None and not isinstance(func, dict):
            entry["_invalid_func"] = True
            continue
        source = func if isinstance(func, dict) else tc
        name_part = source.get("name")
        if isinstance(name_part, str):
            entry["name"] += name_part
        if "arguments" in source:
            args_part = source["arguments"]
            if isinstance(args_part, str):
                entry["arguments"] = (
                    entry["arguments"] + args_part
                    if isinstance(entry["arguments"], str)
                    else args_part
                )
            elif args_part is not None:
                entry["arguments"] = args_part


async def _iter_stream_deltas(
    stream: AsyncIterator[dict[str, Any]],
) -> AsyncIterator[conversation.AssistantContentDeltaDict]:
    emitted_role = False
    text_parts: list[str] = []
    tool_call_accum: dict[int, dict[str, Any]] = {}
    invalid_entries: list[Any] = []
    had_raw_tool_calls = False

    async for chunk in stream:
        choices = chunk.get("choices")
        if not isinstance(choices, list) or not choices:
            continue
        first = choices[0]
        if not isinstance(first, dict):
            continue
        delta = first.get("delta")
        if not isinstance(delta, dict):
            continue

        # Delay the assistant role delta until a chunk arrives so early errors leave ChatLog untouched.
        if not emitted_role:
            emitted_role = True
            yield {"role": "assistant"}

        content = delta.get("content")
        if isinstance(content, str) and content:
            text_parts.append(content)
            yield {"content": content}
        elif isinstance(content, list):
            piece = "".join(
                part.get("text", "")
                for part in content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
            if piece:
                text_parts.append(piece)
                yield {"content": piece}

        raw_calls = delta.get("tool_calls")
        if isinstance(raw_calls, list) and raw_calls:
            had_raw_tool_calls = True
            _accumulate_tool_call_deltas(raw_calls, tool_call_accum, invalid_entries)

    tool_inputs: list[llm.ToolInput] = []
    if had_raw_tool_calls:
        assembled: list[Any] = list(invalid_entries)
        for idx in sorted(tool_call_accum):
            acc = tool_call_accum[idx]
            if acc.get("_invalid_func"):
                assembled.append({"function": "invalid"})
                continue
            assembled.append(
                {
                    "id": acc["id"] or None,
                    "type": "function",
                    "function": {"name": acc["name"], "arguments": acc["arguments"]},
                }
            )
        tool_inputs = _parse_tool_calls(assembled)
        if not tool_inputs:
            raise HomeAssistantError(
                "Antigravity Bridge ha restituito una chiamata tool non valida."
            )
        yield {"tool_calls": tool_inputs}

    if not "".join(text_parts).strip() and not tool_inputs:
        raise HomeAssistantError(
            "Antigravity Bridge ha restituito una risposta vuota."
        )


# ponytail: streaming ChatLog tool loop bounded by MAX_TOOL_ITERATIONS; upgrade-trigger: token-level tool arg execution
class AgyBridgeConversationEntity(conversation.ConversationEntity):
    """Home Assistant conversation entity backed by Antigravity Bridge."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supports_streaming = True

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry
        self._attr_unique_id = entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Antigravity Bridge",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def supported_languages(self) -> list[str] | Literal["*"]:
        return MATCH_ALL

    @property
    def supported_features(self) -> conversation.ConversationEntityFeature:
        features = conversation.ConversationEntityFeature(0)
        if _resolve_llm_hass_api(self._entry.options):
            features |= conversation.ConversationEntityFeature.CONTROL
        return features | getattr(
            conversation.ConversationEntityFeature, "SUPPORT_ATTACHMENTS", 0
        )

    async def _async_handle_message(
        self,
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> conversation.ConversationResult:
        llm_hass_api = _resolve_llm_hass_api(self._entry.options)
        user_prompt = (
            str(self._entry.options.get(CONF_SYSTEM_PROMPT, DEFAULT_SYSTEM_PROMPT)).strip()
            or None
        )
        try:
            await chat_log.async_provide_llm_data(
                user_input.as_llm_context(DOMAIN),
                llm_hass_api,
                user_prompt,
                user_input.extra_system_prompt,
            )
        except conversation.ConverseError as err:
            return err.as_conversation_result()

        model = str(self._entry.options.get(CONF_MODEL, DEFAULT_MODEL))
        request_timeout = parse_request_timeout(self._entry.options.get(CONF_REQUEST_TIMEOUT))
        client: AgyBridgeClient = self._entry.runtime_data
        tools: list[dict[str, Any]] | None = None
        if chat_log.llm_api and chat_log.llm_api.tools:
            custom_serializer = getattr(chat_log.llm_api, "custom_serializer", None)
            tools = [
                _format_tool(tool, custom_serializer)
                for tool in chat_log.llm_api.tools
            ]

        hass = getattr(self, "hass", None)
        attachment_cache: dict[tuple[str, str], tuple[str, int]] = {}
        for _ in range(MAX_TOOL_ITERATIONS):
            try:
                messages = await _async_chat_log_to_openai_messages(
                    hass,
                    chat_log.content,
                    attachment_cache=attachment_cache,
                )
            except AttachmentError as exc:
                raise HomeAssistantError(f"Invalid attachment: {exc}") from exc
            try:
                async with contextlib.aclosing(
                    client.chat_completions_stream(
                        model=model,
                        messages=messages,
                        tools=tools,
                        timeout=request_timeout,
                    )
                ) as stream:
                    async for _ in chat_log.async_add_delta_content_stream(
                        self.entity_id,
                        _iter_stream_deltas(stream),
                    ):
                        pass
            except AgyAuthError as err:
                _LOGGER.warning("Antigravity Bridge authentication failed")
                raise HomeAssistantError(
                    "Autenticazione con Antigravity Bridge non valida. Controlla la API key nella configurazione."
                ) from err
            except AgyRateLimitError as err:
                _LOGGER.warning("Antigravity Bridge rate limit reached")
                raise HomeAssistantError(
                    "Antigravity Bridge ha raggiunto il limite di richieste. Riprova tra qualche secondo."
                ) from err
            except AgyUnavailableError as err:
                _LOGGER.warning("Antigravity Bridge unavailable: %s", err)
                raise HomeAssistantError(
                    "Antigravity Bridge non è al momento raggiungibile. Verifica che il servizio sia attivo."
                ) from err
            except AgyBridgeError as err:
                _LOGGER.error("Antigravity Bridge error: %s", err)
                raise HomeAssistantError(
                    "Si è verificato un errore durante la comunicazione con Antigravity Bridge."
                ) from err

            if not chat_log.unresponded_tool_results:
                break
        else:
            raise HomeAssistantError(
                "Antigravity Bridge ha superato il limite massimo di chiamate ai tool."
            )

        return conversation.async_get_result_from_chat_log(user_input, chat_log)
