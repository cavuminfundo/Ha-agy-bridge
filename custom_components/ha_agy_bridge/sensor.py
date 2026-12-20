from __future__ import annotations

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_MODEL, DEFAULT_MODEL, DOMAIN
from .coordinator import AgyBridgeHealthCoordinator


def _build_device_info(entry: ConfigEntry) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.title,
        manufacturer="Antigravity Bridge",
        entry_type=DeviceEntryType.SERVICE,
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: AgyBridgeHealthCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            AgyBridgeReadySlotsSensor(entry, coordinator),
            AgyBridgeActiveModelSensor(entry),
        ]
    )


class AgyBridgeReadySlotsSensor(
    CoordinatorEntity[AgyBridgeHealthCoordinator], SensorEntity
):
    _attr_has_entity_name = True
    _attr_translation_key = "ready_slots"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        entry: ConfigEntry,
        coordinator: AgyBridgeHealthCoordinator,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_ready_slots"
        self._attr_device_info = _build_device_info(entry)

    @property
    def native_value(self) -> int | None:
        data = self.coordinator.data
        if not self.coordinator.last_update_success or not isinstance(data, dict):
            return None
        ready_slots = data.get("ready_slots")
        # Reject bool because isinstance(True, int) is True in Python.
        if isinstance(ready_slots, bool) or not isinstance(ready_slots, int):
            return None
        return ready_slots


class AgyBridgeActiveModelSensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "active_model"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_active_model"
        self._attr_device_info = _build_device_info(entry)

    @property
    def native_value(self) -> str:
        return str(self._entry.options.get(CONF_MODEL, DEFAULT_MODEL))
