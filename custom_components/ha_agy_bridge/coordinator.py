from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import AgyBridgeClient, AgyBridgeError
from .const import DEFAULT_HEALTH_INTERVAL_SECONDS, DOMAIN

_LOGGER = logging.getLogger(__name__)


class AgyBridgeHealthCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Polls GET /health on the Antigravity Bridge backend."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: AgyBridgeClient,
        update_interval: timedelta = timedelta(seconds=DEFAULT_HEALTH_INTERVAL_SECONDS),
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=update_interval,
        )
        self.client = client

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            return await self.client.health()
        except AgyBridgeError as err:
            raise UpdateFailed(str(err)) from err
