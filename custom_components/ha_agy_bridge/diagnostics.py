from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_API_KEY, DOMAIN

if TYPE_CHECKING:
    from .coordinator import AgyBridgeHealthCoordinator

TO_REDACT = {CONF_API_KEY}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> dict[str, Any]:
    coordinator: AgyBridgeHealthCoordinator | None = hass.data.get(DOMAIN, {}).get(
        entry.entry_id
    )
    return {
        "entry_data": async_redact_data(dict(entry.data), TO_REDACT),
        "entry_options": dict(entry.options),
        "health": coordinator.data if coordinator else None,
        "health_last_update_success": (
            bool(coordinator.last_update_success) if coordinator else False
        ),
    }
