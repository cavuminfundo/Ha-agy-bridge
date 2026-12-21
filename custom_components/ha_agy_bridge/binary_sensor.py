from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import AgyBridgeHealthCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: AgyBridgeHealthCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            AgyBridgeConnectedBinarySensor(entry, coordinator),
            AgyBridgeAuthenticatedBinarySensor(entry, coordinator),
            AgyBridgeCliUpdateAvailableBinarySensor(entry, coordinator),
        ]
    )


class _AgyBridgeHealthBinarySensor(
    CoordinatorEntity[AgyBridgeHealthCoordinator], BinarySensorEntity
):
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        entry: ConfigEntry,
        coordinator: AgyBridgeHealthCoordinator,
    ) -> None:
        super().__init__(coordinator)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Antigravity Bridge",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def available(self) -> bool:
        # Keep connectivity/auth sensors reported as off instead of unavailable on poll errors.
        return True


class AgyBridgeConnectedBinarySensor(_AgyBridgeHealthBinarySensor):
    _attr_translation_key = "connected"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(
        self,
        entry: ConfigEntry,
        coordinator: AgyBridgeHealthCoordinator,
    ) -> None:
        super().__init__(entry, coordinator)
        self._attr_unique_id = f"{entry.entry_id}_connected"

    @property
    def is_on(self) -> bool:
        data = self.coordinator.data
        return bool(
            self.coordinator.last_update_success
            and isinstance(data, dict)
            and data.get("status") == "ok"
        )


class AgyBridgeAuthenticatedBinarySensor(_AgyBridgeHealthBinarySensor):
    _attr_translation_key = "authenticated"

    def __init__(
        self,
        entry: ConfigEntry,
        coordinator: AgyBridgeHealthCoordinator,
    ) -> None:
        super().__init__(entry, coordinator)
        self._attr_unique_id = f"{entry.entry_id}_authenticated"

    @property
    def is_on(self) -> bool:
        data = self.coordinator.data
        return bool(
            self.coordinator.last_update_success
            and isinstance(data, dict)
            and data.get("authenticated") is True
        )


class AgyBridgeCliUpdateAvailableBinarySensor(_AgyBridgeHealthBinarySensor):
    _attr_translation_key = "cli_update_available"
    _attr_device_class = BinarySensorDeviceClass.UPDATE

    def __init__(
        self,
        entry: ConfigEntry,
        coordinator: AgyBridgeHealthCoordinator,
    ) -> None:
        super().__init__(entry, coordinator)
        self._attr_unique_id = f"{entry.entry_id}_cli_update_available"

    @property
    def is_on(self) -> bool:
        data = self.coordinator.data
        return bool(
            self.coordinator.last_update_success
            and isinstance(data, dict)
            and data.get("cli_update_available") is True
        )

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        data = self.coordinator.data
        if not self.coordinator.last_update_success or not isinstance(data, dict):
            return {"installed_version": None, "latest_version": None}
        installed = data.get("cli_version")
        latest = data.get("cli_latest_version")
        return {
            "installed_version": (
                installed.strip() if isinstance(installed, str) and installed.strip() else None
            ),
            "latest_version": (
                latest.strip() if isinstance(latest, str) and latest.strip() else None
            ),
        }
