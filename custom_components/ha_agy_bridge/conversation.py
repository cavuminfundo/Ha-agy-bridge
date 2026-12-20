from __future__ import annotations

from collections import OrderedDict
import logging
from typing import Any, Literal

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import intent
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import ulid

from .client import (
    AgyAuthError,
    AgyBridgeClient,
    AgyBridgeError,
    AgyRateLimitError,
    AgyUnavailableError,
)
from .const import (
    CONF_MODEL,
    CONF_SYSTEM_PROMPT,
    DEFAULT_MODEL,
    DEFAULT_SYSTEM_PROMPT,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)
_MAX_HISTORY_MESSAGES = 20
_MAX_CONVERSATIONS = 50


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([AgyBridgeConversationEntity(entry)])


def _extract_reply_text(payload: dict[str, Any]) -> str:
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


# ponytail: non-streaming request-response conversation entity delegating to OpenAI-compatible bridge; upgrade-trigger: HA ChatLog streaming requirement
class AgyBridgeConversationEntity(conversation.ConversationEntity):
    """Home Assistant conversation entity backed by Antigravity Bridge."""

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry
        self._attr_unique_id = entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Antigravity Bridge",
            entry_type=DeviceEntryType.SERVICE,
        )
        self._histories: OrderedDict[str, list[dict[str, str]]] = OrderedDict()

    @property
    def supported_languages(self) -> list[str] | Literal["*"]:
        return MATCH_ALL

    def _build_messages(self, conversation_id: str, user_text: str) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        system_prompt = str(
            self._entry.options.get(CONF_SYSTEM_PROMPT, DEFAULT_SYSTEM_PROMPT)
        ).strip()
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})

        history = self._histories.get(conversation_id, [])
        messages.extend(history)
        messages.append({"role": "user", "content": user_text})
        return messages

    def _record_turn(self, conversation_id: str, user_text: str, assistant_text: str) -> None:
        history = self._histories.pop(conversation_id, [])
        history.append({"role": "user", "content": user_text})
        history.append({"role": "assistant", "content": assistant_text})
        if len(history) > _MAX_HISTORY_MESSAGES:
            history = history[-_MAX_HISTORY_MESSAGES:]
        self._histories[conversation_id] = history
        while len(self._histories) > _MAX_CONVERSATIONS:
            self._histories.popitem(last=False)

    async def async_process(
        self, user_input: conversation.ConversationInput
    ) -> conversation.ConversationResult:
        conversation_id = user_input.conversation_id or ulid.ulid_now()
        model = str(self._entry.options.get(CONF_MODEL, DEFAULT_MODEL))
        client: AgyBridgeClient = self._entry.runtime_data
        messages = self._build_messages(conversation_id, user_input.text)

        intent_response = intent.IntentResponse(language=user_input.language)

        try:
            payload = await client.chat_completions(model=model, messages=messages)
        except AgyAuthError:
            _LOGGER.warning("Antigravity Bridge authentication failed")
            intent_response.async_set_speech(
                "Autenticazione con Antigravity Bridge non valida. Controlla la API key nella configurazione."
            )
        except AgyRateLimitError:
            _LOGGER.warning("Antigravity Bridge rate limit reached")
            intent_response.async_set_speech(
                "Antigravity Bridge ha raggiunto il limite di richieste. Riprova tra qualche secondo."
            )
        except AgyUnavailableError as exc:
            _LOGGER.warning("Antigravity Bridge unavailable: %s", exc)
            intent_response.async_set_speech(
                "Antigravity Bridge non è al momento raggiungibile. Verifica che il servizio sia attivo."
            )
        except AgyBridgeError as exc:
            _LOGGER.error("Antigravity Bridge error: %s", exc)
            intent_response.async_set_speech(
                "Si è verificato un errore durante la comunicazione con Antigravity Bridge."
            )
        else:
            reply_text = _extract_reply_text(payload)
            if reply_text:
                self._record_turn(conversation_id, user_input.text, reply_text)
                intent_response.async_set_speech(reply_text)
            else:
                intent_response.async_set_speech(
                    "Antigravity Bridge ha restituito una risposta vuota."
                )

        return conversation.ConversationResult(
            response=intent_response,
            conversation_id=conversation_id,
        )
