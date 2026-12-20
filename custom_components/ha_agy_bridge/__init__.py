from __future__ import annotations

from typing import TYPE_CHECKING

from .client import AgyBridgeClient, build_base_url
from .const import CONF_API_KEY, CONF_HOST, CONF_PORT, CONF_USE_SSL, DEFAULT_USE_SSL, DOMAIN

try:
    from homeassistant.const import Platform

    PLATFORMS: list[Platform] = [Platform.CONVERSATION]
    if hasattr(Platform, "AI_TASK"):
        PLATFORMS.append(Platform.AI_TASK)
    if hasattr(Platform, "BINARY_SENSOR"):
        PLATFORMS.append(Platform.BINARY_SENSOR)
    if hasattr(Platform, "SENSOR"):
        PLATFORMS.append(Platform.SENSOR)
except ImportError:  # Allows importing client/const in environments without Home Assistant installed.
    PLATFORMS = []  # type: ignore[assignment]

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # Lazy import keeps package reload safe in environments without Home Assistant.
    from .coordinator import AgyBridgeHealthCoordinator

    base_url = build_base_url(
        host=str(entry.data[CONF_HOST]),
        port=int(entry.data[CONF_PORT]),
        use_ssl=bool(entry.data.get(CONF_USE_SSL, DEFAULT_USE_SSL)),
    )
    client = AgyBridgeClient(base_url=base_url, api_key=str(entry.data[CONF_API_KEY]))
    entry.runtime_data = client
    coordinator = AgyBridgeHealthCoordinator(hass, client)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    try:
        await coordinator.async_refresh()
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        await client.close()
        raise

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        client: AgyBridgeClient = entry.runtime_data
        await client.close()
    return unload_ok
