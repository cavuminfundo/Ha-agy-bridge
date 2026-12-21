from __future__ import annotations

from collections.abc import Sequence
import json
import logging
import re
from typing import Any

from .attachments import AttachmentError, async_prepare_chat_log_user_contents
from .client import (
    AgyAuthError,
    AgyBridgeClient,
    AgyBridgeError,
    AgyRateLimitError,
    AgyUnavailableError,
    sanitize_json_schema,
)
from .const import CONF_MODEL, DEFAULT_MODEL, DOMAIN

_LOGGER = logging.getLogger(__name__)
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL | re.IGNORECASE)


def extract_reply_text(payload: dict[str, Any]) -> str:
    """Extract assistant reply text from an OpenAI-compatible chat completion payload."""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    message = first.get("message")
    if not isinstance(message, dict):
        return ""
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


def extract_chat_log_messages(
    chat_log: Any,
    fallback_instructions: str | None = "",
) -> list[dict[str, str]]:
    """Convert a Home Assistant ChatLog into OpenAI-style messages."""
    messages: list[dict[str, str]] = []
    for item in getattr(chat_log, "content", []) or []:
        role = getattr(item, "role", None)
        content = getattr(item, "content", None)
        if role in ("system", "user", "assistant") and isinstance(content, str) and content.strip():
            messages.append({"role": role, "content": content})
    cleaned_fallback = (fallback_instructions or "").strip()
    if not messages and cleaned_fallback:
        messages.append({"role": "user", "content": cleaned_fallback})
    return messages


async def async_extract_chat_log_messages(
    hass: Any | None,
    chat_log: Any,
    fallback_instructions: str | None = "",
    fallback_attachments: Sequence[Any] | None = None,
) -> list[dict[str, Any]]:
    """Convert a Home Assistant ChatLog into OpenAI-style messages with image attachments."""
    items = list(getattr(chat_log, "content", []) or [])
    user_entries: list[tuple[int, str, Sequence[Any]]] = []
    for idx, item in enumerate(items):
        if getattr(item, "role", None) == "user":
            content = getattr(item, "content", None)
            text = content if isinstance(content, str) else ""
            attachments = list(getattr(item, "attachments", None) or [])
            if text.strip() or attachments:
                user_entries.append((idx, text, attachments))

    cleaned_fallback_atts = list(fallback_attachments or [])
    synthetic_user_idx: int | None = None
    if cleaned_fallback_atts and not any(atts for _, _, atts in user_entries):
        if user_entries:
            last_idx, last_text, _ = user_entries[-1]
            user_entries[-1] = (last_idx, last_text, cleaned_fallback_atts)
        else:
            synthetic_user_idx = len(items)
            user_entries.append(
                (synthetic_user_idx, fallback_instructions or "", cleaned_fallback_atts)
            )

    prepared_users = await async_prepare_chat_log_user_contents(hass, user_entries)

    messages: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        role = getattr(item, "role", None)
        content = getattr(item, "content", None)
        if role in ("system", "assistant") and isinstance(content, str) and content.strip():
            messages.append({"role": role, "content": content})
        elif role == "user" and idx in prepared_users:
            user_content = prepared_users[idx]
            if (isinstance(user_content, str) and user_content.strip()) or (
                isinstance(user_content, list) and user_content
            ):
                messages.append({"role": "user", "content": user_content})

    if synthetic_user_idx is not None and synthetic_user_idx in prepared_users:
        messages.append({"role": "user", "content": prepared_users[synthetic_user_idx]})

    cleaned_fallback = (fallback_instructions or "").strip()
    if not messages and cleaned_fallback:
        messages.append({"role": "user", "content": cleaned_fallback})
    return messages


def format_structure_instruction(structure: Any) -> str:
    """Build a system instruction requesting JSON strictly matching a task structure."""
    schema_repr: str | None = None
    try:
        import voluptuous_openapi

        converted = voluptuous_openapi.convert(structure)
        schema_repr = json.dumps(sanitize_json_schema(converted), ensure_ascii=False)
    except Exception:
        pass
    if schema_repr is None:
        try:
            import voluptuous_serialize  # type: ignore[import-untyped]

            converted = voluptuous_serialize.convert(structure)
            schema_repr = json.dumps(converted, ensure_ascii=False)
        except Exception:
            try:
                schema_repr = json.dumps(structure, ensure_ascii=False)
            except Exception:
                schema_repr = repr(structure)
    return (
        "Return ONLY a valid JSON object matching the following schema. "
        "Do not include markdown code fences, explanations, or extra text.\n"
        f"Schema: {schema_repr}"
    )


def parse_structured_json(text: str, structure: Any = None) -> dict[str, Any]:
    """Parse and optionally validate a JSON object from model output."""
    cleaned = text.strip()
    match = _FENCE_RE.fullmatch(cleaned)
    if match:
        cleaned = match.group(1).strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as err:
        start = cleaned.find("{")
        if start == -1:
            raise ValueError(f"Invalid JSON returned by model: {err}") from err
        try:
            parsed, _ = json.JSONDecoder().raw_decode(cleaned, start)
        except json.JSONDecodeError as raw_err:
            raise ValueError(f"Invalid JSON returned by model: {raw_err}") from raw_err
    if not isinstance(parsed, dict):
        raise ValueError("Expected a JSON object from model")
    if callable(structure):
        try:
            parsed = structure(parsed)
        except Exception as err:
            raise ValueError(f"JSON does not match task schema: {err}") from err
        if not isinstance(parsed, dict):
            raise ValueError("Expected a JSON object after schema validation")
    return parsed


try:
    from homeassistant.components import ai_task, conversation
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
    from homeassistant.helpers.entity_platform import AddEntitiesCallback
except ImportError:  # Allows importing pure helpers in environments without Home Assistant installed.
    _HAS_HA = False
else:
    _HAS_HA = True


if _HAS_HA:

    async def async_setup_entry(
        hass: HomeAssistant,
        entry: ConfigEntry,
        async_add_entities: AddEntitiesCallback,
    ) -> None:
        """Set up the Antigravity Bridge AI Task entity."""
        async_add_entities([AgyBridgeAITaskEntity(entry)])

    class AgyBridgeAITaskEntity(ai_task.AITaskEntity):
        """Home Assistant AI Task entity backed by Antigravity Bridge."""

        _attr_has_entity_name = True
        _attr_name = None
        _attr_supported_features = ai_task.AITaskEntityFeature.GENERATE_DATA | getattr(
            ai_task.AITaskEntityFeature, "SUPPORT_ATTACHMENTS", 0
        )

        def __init__(self, entry: ConfigEntry) -> None:
            self._entry = entry
            self._attr_unique_id = f"{entry.entry_id}_ai_task"
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, entry.entry_id)},
                name=entry.title,
                manufacturer="Antigravity Bridge",
                entry_type=DeviceEntryType.SERVICE,
            )

        async def _async_generate_data(
            self,
            task: ai_task.GenDataTask,
            chat_log: conversation.ChatLog,
        ) -> ai_task.GenDataTaskResult:
            """Send the task chat log to the bridge and return text or structured JSON."""
            model = str(self._entry.options.get(CONF_MODEL, DEFAULT_MODEL))
            client: AgyBridgeClient = self._entry.runtime_data
            hass = getattr(self, "hass", None)
            try:
                messages = await async_extract_chat_log_messages(
                    hass,
                    chat_log,
                    getattr(task, "instructions", None) or "",
                    getattr(task, "attachments", None),
                )
            except AttachmentError as exc:
                raise HomeAssistantError(f"Invalid attachment: {exc}") from exc
            if not messages:
                raise HomeAssistantError(
                    "No instructions or messages provided for AI task"
                )
            if task.structure is not None:
                messages.append(
                    {
                        "role": "system",
                        "content": format_structure_instruction(task.structure),
                    }
                )

            try:
                payload = await client.chat_completions(model=model, messages=messages)
            except AgyAuthError as err:
                _LOGGER.warning("Antigravity Bridge authentication failed during AI task")
                raise HomeAssistantError(
                    "Authentication with Antigravity Bridge failed. Check the API key."
                ) from err
            except AgyRateLimitError as err:
                _LOGGER.warning("Antigravity Bridge rate limit reached during AI task")
                raise HomeAssistantError(
                    "Antigravity Bridge rate limit reached. Try again shortly."
                ) from err
            except AgyUnavailableError as err:
                _LOGGER.warning("Antigravity Bridge unavailable during AI task: %s", err)
                raise HomeAssistantError(
                    "Antigravity Bridge is currently unavailable."
                ) from err
            except AgyBridgeError as err:
                _LOGGER.error("Antigravity Bridge error during AI task: %s", err)
                raise HomeAssistantError(
                    "Error communicating with Antigravity Bridge."
                ) from err

            text = extract_reply_text(payload)
            if not text:
                raise HomeAssistantError("Antigravity Bridge returned an empty response")

            if task.structure is None:
                data: str | dict[str, Any] = text
            else:
                try:
                    data = parse_structured_json(text, task.structure)
                except ValueError as err:
                    raise HomeAssistantError(
                        "Antigravity Bridge returned invalid JSON or schema mismatch"
                    ) from err

            chat_log.async_add_assistant_content_without_tools(
                conversation.AssistantContent(agent_id=self.entity_id, content=text)
            )

            return ai_task.GenDataTaskResult(
                conversation_id=chat_log.conversation_id,
                data=data,
            )
