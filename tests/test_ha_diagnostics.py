from __future__ import annotations

import enum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib
import json
from pathlib import Path
import sys
import threading
import types
from typing import Any

import pytest

from custom_components.ha_agy_bridge.client import AgyBridgeClient
from custom_components.ha_agy_bridge.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_MODEL,
    CONF_PORT,
    CONF_USE_SSL,
    DEFAULT_MODEL,
    DOMAIN,
)

INTEGRATION_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "ha_agy_bridge"
_EXPECTED_TOKEN = "bridge-diag-test-token-98765"
_REDACTED = "**REDACTED**"


class _HealthServerState:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.status: int = 200
        self.body: dict[str, Any] = {
            "status": "ok",
            "authenticated": True,
            "ready_slots": 2,
            "warm_hit_rate": 75.5,
            "requests_served": 12,
            "cli_version": "1.2.3",
            "cli_latest_version": "1.3.0",
            "cli_update_available": True,
        }


def _start_health_server(state: _HealthServerState) -> tuple[ThreadingHTTPServer, str, int]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            state.requests.append(
                {
                    "method": "GET",
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                }
            )
            if self.path != "/health":
                raw = json.dumps({"error": "not found"}).encode("utf-8")
                self.send_response(404)
            else:
                raw = json.dumps(state.body).encode("utf-8")
                self.send_response(state.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    return server, f"http://{host}:{port}", port


@pytest.fixture
def health_server():
    state = _HealthServerState()
    server, base_url, port = _start_health_server(state)
    try:
        yield base_url, port, state
    finally:
        server.shutdown()
        server.server_close()


def _install_ha_diagnostic_stubs(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    stubs: dict[str, types.ModuleType] = {}

    ha_mod = types.ModuleType("homeassistant")

    ha_const = types.ModuleType("homeassistant.const")

    class _Platform(enum.Enum):
        CONVERSATION = "conversation"
        AI_TASK = "ai_task"
        BINARY_SENSOR = "binary_sensor"
        SENSOR = "sensor"

    class _EntityCategory(enum.Enum):
        CONFIG = "config"
        DIAGNOSTIC = "diagnostic"

    ha_const.Platform = _Platform
    ha_const.EntityCategory = _EntityCategory

    ha_config_entries = types.ModuleType("homeassistant.config_entries")
    ha_config_entries.ConfigEntry = object

    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = object
    ha_core.callback = lambda fn: fn

    ha_exceptions = types.ModuleType("homeassistant.exceptions")

    class _HomeAssistantError(Exception):
        pass

    ha_exceptions.HomeAssistantError = _HomeAssistantError

    ha_helpers = types.ModuleType("homeassistant.helpers")

    ha_device_registry = types.ModuleType("homeassistant.helpers.device_registry")

    class _DeviceEntryType(enum.Enum):
        SERVICE = "service"

    class _DeviceInfo(dict):
        pass

    ha_device_registry.DeviceEntryType = _DeviceEntryType
    ha_device_registry.DeviceInfo = _DeviceInfo

    ha_entity_platform = types.ModuleType("homeassistant.helpers.entity_platform")
    ha_entity_platform.AddEntitiesCallback = object

    ha_update_coordinator = types.ModuleType("homeassistant.helpers.update_coordinator")

    class _UpdateFailed(Exception):
        pass

    class _DataUpdateCoordinator:
        def __init__(
            self,
            hass: Any,
            logger: Any,
            *,
            name: str,
            update_interval: Any = None,
        ) -> None:
            self.hass = hass
            self.logger = logger
            self.name = name
            self.update_interval = update_interval
            self.data: Any = None
            self.last_update_success = False
            self.refresh_calls = 0

        def __class_getitem__(cls, _item: Any) -> type[_DataUpdateCoordinator]:
            return cls

        async def _async_update_data(self) -> Any:
            raise NotImplementedError

        async def async_refresh(self) -> None:
            self.refresh_calls += 1
            try:
                self.data = await self._async_update_data()
            except _UpdateFailed:
                self.last_update_success = False
            else:
                self.last_update_success = True

    class _CoordinatorEntity:
        def __init__(self, coordinator: Any) -> None:
            self.coordinator = coordinator

        def __class_getitem__(cls, _item: Any) -> type[_CoordinatorEntity]:
            return cls

        @property
        def available(self) -> bool:
            return bool(self.coordinator.last_update_success)

    ha_update_coordinator.UpdateFailed = _UpdateFailed
    ha_update_coordinator.DataUpdateCoordinator = _DataUpdateCoordinator
    ha_update_coordinator.CoordinatorEntity = _CoordinatorEntity

    ha_components = types.ModuleType("homeassistant.components")

    ha_binary_sensor = types.ModuleType("homeassistant.components.binary_sensor")

    class _BinarySensorDeviceClass(enum.Enum):
        CONNECTIVITY = "connectivity"
        UPDATE = "update"

    class _BinarySensorEntity:
        pass

    ha_binary_sensor.BinarySensorDeviceClass = _BinarySensorDeviceClass
    ha_binary_sensor.BinarySensorEntity = _BinarySensorEntity

    ha_sensor = types.ModuleType("homeassistant.components.sensor")

    class _SensorStateClass(enum.Enum):
        MEASUREMENT = "measurement"
        TOTAL_INCREASING = "total_increasing"

    class _SensorEntity:
        pass

    ha_sensor.SensorStateClass = _SensorStateClass
    ha_sensor.SensorEntity = _SensorEntity

    ha_diagnostics = types.ModuleType("homeassistant.components.diagnostics")

    def _async_redact_data(data: Any, to_redact: set[str]) -> Any:
        if isinstance(data, dict):
            return {
                k: (_REDACTED if k in to_redact else _async_redact_data(v, to_redact))
                for k, v in data.items()
            }
        if isinstance(data, list):
            return [_async_redact_data(item, to_redact) for item in data]
        return data

    ha_diagnostics.async_redact_data = _async_redact_data

    stubs.update(
        {
            "homeassistant": ha_mod,
            "homeassistant.const": ha_const,
            "homeassistant.config_entries": ha_config_entries,
            "homeassistant.core": ha_core,
            "homeassistant.exceptions": ha_exceptions,
            "homeassistant.helpers": ha_helpers,
            "homeassistant.helpers.device_registry": ha_device_registry,
            "homeassistant.helpers.entity_platform": ha_entity_platform,
            "homeassistant.helpers.update_coordinator": ha_update_coordinator,
            "homeassistant.components": ha_components,
            "homeassistant.components.binary_sensor": ha_binary_sensor,
            "homeassistant.components.sensor": ha_sensor,
            "homeassistant.components.diagnostics": ha_diagnostics,
        }
    )

    for name, mod in stubs.items():
        monkeypatch.setitem(sys.modules, name, mod)

    return {
        "Platform": _Platform,
        "EntityCategory": _EntityCategory,
        "UpdateFailed": _UpdateFailed,
        "BinarySensorDeviceClass": _BinarySensorDeviceClass,
        "SensorStateClass": _SensorStateClass,
        "DeviceEntryType": _DeviceEntryType,
    }


def _import_fresh(monkeypatch: pytest.MonkeyPatch, module_names: list[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    stub_refs = _install_ha_diagnostic_stubs(monkeypatch)
    loaded: dict[str, Any] = {}
    for name in module_names:
        if name in sys.modules:
            loaded[name] = importlib.reload(sys.modules[name])
        else:
            loaded[name] = importlib.import_module(name)
    return loaded, stub_refs


def _teardown_modules(monkeypatch: pytest.MonkeyPatch, module_names: list[str]) -> None:
    for name in module_names:
        if name == "custom_components.ha_agy_bridge":
            continue
        sys.modules.pop(name, None)
    monkeypatch.undo()
    if "custom_components.ha_agy_bridge" in sys.modules:
        importlib.reload(sys.modules["custom_components.ha_agy_bridge"])


def _make_entry_data(port: int) -> dict[str, Any]:
    return {
        CONF_HOST: "127.0.0.1",
        CONF_PORT: port,
        CONF_USE_SSL: False,
        "api_key": _EXPECTED_TOKEN,
    }


class _FakeEntry:
    def __init__(
        self,
        *,
        entry_id: str = "entry-diag-1",
        title: str = "Antigravity Bridge",
        data: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
        runtime_data: Any = None,
    ) -> None:
        self.entry_id = entry_id
        self.title = title
        self.data = data or {}
        self.options = options or {}
        self.runtime_data = runtime_data
        self.on_unload_callbacks: list[Any] = []
        self.update_listeners: list[Any] = []

    def async_on_unload(self, callback: Any) -> None:
        self.on_unload_callbacks.append(callback)

    def add_update_listener(self, listener: Any) -> Any:
        self.update_listeners.append(listener)
        return listener


class _FakeConfigEntries:
    def __init__(self, *, forward_error: Exception | None = None, unload_ok: bool = True) -> None:
        self.forward_error = forward_error
        self.unload_ok = unload_ok
        self.forwarded: list[tuple[Any, list[Any]]] = []
        self.unloaded: list[tuple[Any, list[Any]]] = []
        self.reloaded: list[str] = []

    async def async_forward_entry_setups(self, entry: Any, platforms: list[Any]) -> None:
        self.forwarded.append((entry, list(platforms)))
        if self.forward_error is not None:
            raise self.forward_error

    async def async_unload_platforms(self, entry: Any, platforms: list[Any]) -> bool:
        self.unloaded.append((entry, list(platforms)))
        return self.unload_ok

    async def async_reload(self, entry_id: str) -> None:
        self.reloaded.append(entry_id)


class _FakeHass:
    def __init__(self, config_entries: _FakeConfigEntries | None = None) -> None:
        self.data: dict[str, dict[str, Any]] = {}
        self.config_entries = config_entries or _FakeConfigEntries()


async def test_coordinator_health_ok_and_failure(
    health_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_url, _port, state = health_server
    modules = ["custom_components.ha_agy_bridge.coordinator"]
    loaded, refs = _import_fresh(monkeypatch, modules)
    coord_mod = loaded[modules[0]]
    client = AgyBridgeClient(base_url, _EXPECTED_TOKEN, timeout=2.0)
    try:
        coordinator = coord_mod.AgyBridgeHealthCoordinator(_FakeHass(), client)
        assert coordinator.update_interval.total_seconds() == 30

        await coordinator.async_refresh()
        assert coordinator.last_update_success is True
        assert coordinator.data == {
            "status": "ok",
            "authenticated": True,
            "ready_slots": 2,
            "warm_hit_rate": 75.5,
            "requests_served": 12,
            "cli_version": "1.2.3",
            "cli_latest_version": "1.3.0",
            "cli_update_available": True,
        }
        assert state.requests[-1]["path"] == "/health"

        state.status = 503
        state.body = {"error": "unavailable"}
        with pytest.raises(refs["UpdateFailed"]):
            await coordinator._async_update_data()

        await coordinator.async_refresh()
        assert coordinator.last_update_success is False
    finally:
        await client.close()
        _teardown_modules(monkeypatch, modules)

    # Connection refused must also map to UpdateFailed.
    dead_state = _HealthServerState()
    dead_server, dead_url, _ = _start_health_server(dead_state)
    dead_server.shutdown()
    dead_server.server_close()
    loaded, refs = _import_fresh(monkeypatch, modules)
    coord_mod = loaded[modules[0]]
    dead_client = AgyBridgeClient(dead_url, _EXPECTED_TOKEN, timeout=2.0)
    try:
        coordinator = coord_mod.AgyBridgeHealthCoordinator(_FakeHass(), dead_client)
        with pytest.raises(refs["UpdateFailed"]):
            await coordinator._async_update_data()
        await coordinator.async_refresh()
        assert coordinator.last_update_success is False
    finally:
        await dead_client.close()
        _teardown_modules(monkeypatch, modules)


async def test_binary_sensors_reflect_health_state(
    health_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_url, _port, state = health_server
    modules = [
        "custom_components.ha_agy_bridge.coordinator",
        "custom_components.ha_agy_bridge.binary_sensor",
    ]
    loaded, refs = _import_fresh(monkeypatch, modules)
    coord_mod = loaded[modules[0]]
    bs_mod = loaded[modules[1]]
    client = AgyBridgeClient(base_url, _EXPECTED_TOKEN, timeout=2.0)
    try:
        hass = _FakeHass()
        entry = _FakeEntry()
        coordinator = coord_mod.AgyBridgeHealthCoordinator(hass, client)
        hass.data[DOMAIN] = {entry.entry_id: coordinator}

        added: list[Any] = []
        await bs_mod.async_setup_entry(hass, entry, added.extend)
        assert len(added) == 3

        by_key = {ent._attr_translation_key: ent for ent in added}
        connected = by_key["connected"]
        authenticated = by_key["authenticated"]
        cli_update = by_key["cli_update_available"]

        assert connected._attr_unique_id == f"{entry.entry_id}_connected"
        assert connected._attr_device_class == refs["BinarySensorDeviceClass"].CONNECTIVITY
        assert connected._attr_entity_category == refs["EntityCategory"].DIAGNOSTIC
        assert connected._attr_device_info["identifiers"] == {(DOMAIN, entry.entry_id)}
        assert connected._attr_device_info["entry_type"] == refs["DeviceEntryType"].SERVICE

        assert authenticated._attr_unique_id == f"{entry.entry_id}_authenticated"
        assert authenticated._attr_entity_category == refs["EntityCategory"].DIAGNOSTIC
        assert authenticated._attr_device_info["identifiers"] == {(DOMAIN, entry.entry_id)}

        assert cli_update._attr_unique_id == f"{entry.entry_id}_cli_update_available"
        assert cli_update._attr_device_class == refs["BinarySensorDeviceClass"].UPDATE
        assert cli_update._attr_entity_category == refs["EntityCategory"].DIAGNOSTIC
        assert cli_update._attr_device_info["identifiers"] == {(DOMAIN, entry.entry_id)}

        await coordinator.async_refresh()
        assert connected.is_on is True
        assert authenticated.is_on is True
        assert cli_update.is_on is True
        assert connected.available is True
        assert authenticated.available is True
        assert cli_update.available is True

        state.body = {"status": "degraded", "authenticated": True, "ready_slots": 0}
        await coordinator.async_refresh()
        assert connected.is_on is False
        assert authenticated.is_on is True

        state.body = {"status": "degraded", "authenticated": False, "ready_slots": 0}
        await coordinator.async_refresh()
        assert connected.is_on is False
        assert authenticated.is_on is False

        # Failure after prior success must report off instead of stale ok.
        state.body = {"status": "ok", "authenticated": True, "ready_slots": 3}
        await coordinator.async_refresh()
        assert connected.is_on is True
        assert authenticated.is_on is True

        state.status = 503
        await coordinator.async_refresh()
        assert connected.is_on is False
        assert authenticated.is_on is False
        assert connected.available is True
        assert authenticated.available is True
    finally:
        await client.close()
        _teardown_modules(monkeypatch, modules)


async def test_sensors_ready_slots_and_active_model(
    health_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_url, _port, state = health_server
    modules = [
        "custom_components.ha_agy_bridge.coordinator",
        "custom_components.ha_agy_bridge.sensor",
    ]
    loaded, refs = _import_fresh(monkeypatch, modules)
    coord_mod = loaded[modules[0]]
    sensor_mod = loaded[modules[1]]
    client = AgyBridgeClient(base_url, _EXPECTED_TOKEN, timeout=2.0)
    try:
        hass = _FakeHass()
        entry = _FakeEntry(options={CONF_MODEL: "gemini-2.5-pro"})
        coordinator = coord_mod.AgyBridgeHealthCoordinator(hass, client)
        hass.data[DOMAIN] = {entry.entry_id: coordinator}

        added: list[Any] = []
        await sensor_mod.async_setup_entry(hass, entry, added.extend)
        assert len(added) == 5

        by_key = {ent._attr_translation_key: ent for ent in added}
        ready_slots = by_key["ready_slots"]
        active_model = by_key["active_model"]

        assert ready_slots._attr_unique_id == f"{entry.entry_id}_ready_slots"
        assert ready_slots._attr_state_class == refs["SensorStateClass"].MEASUREMENT
        assert ready_slots._attr_entity_category == refs["EntityCategory"].DIAGNOSTIC
        assert ready_slots._attr_device_info["identifiers"] == {(DOMAIN, entry.entry_id)}

        assert active_model._attr_unique_id == f"{entry.entry_id}_active_model"
        assert active_model._attr_entity_category == refs["EntityCategory"].DIAGNOSTIC
        assert active_model._attr_device_info["identifiers"] == {(DOMAIN, entry.entry_id)}
        assert active_model.native_value == "gemini-2.5-pro"

        assert ready_slots.native_value is None

        state.body = {"status": "ok", "authenticated": True, "ready_slots": 3}
        await coordinator.async_refresh()
        assert ready_slots.native_value == 3

        state.status = 503
        await coordinator.async_refresh()
        assert ready_slots.native_value is None

        fallback_sensor = sensor_mod.AgyBridgeActiveModelSensor(_FakeEntry(options={}))
        assert fallback_sensor.native_value == DEFAULT_MODEL
    finally:
        await client.close()
        _teardown_modules(monkeypatch, modules)


async def test_diagnostics_redacts_api_key(
    health_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_url, port, _state = health_server
    modules = [
        "custom_components.ha_agy_bridge.coordinator",
        "custom_components.ha_agy_bridge.diagnostics",
    ]
    loaded, _ = _import_fresh(monkeypatch, modules)
    coord_mod = loaded[modules[0]]
    diag_mod = loaded[modules[1]]
    client = AgyBridgeClient(base_url, _EXPECTED_TOKEN, timeout=2.0)
    try:
        hass = _FakeHass()
        entry = _FakeEntry(
            data=_make_entry_data(port),
            options={CONF_MODEL: "gemini-2.5-pro"},
        )
        coordinator = coord_mod.AgyBridgeHealthCoordinator(hass, client)
        await coordinator.async_refresh()
        hass.data[DOMAIN] = {entry.entry_id: coordinator}

        result = await diag_mod.async_get_config_entry_diagnostics(hass, entry)
        assert result["entry_data"][CONF_API_KEY] == _REDACTED
        assert result["entry_data"][CONF_HOST] == "127.0.0.1"
        assert result["entry_options"] == {CONF_MODEL: "gemini-2.5-pro"}
        assert result["health"] == {
            "status": "ok",
            "authenticated": True,
            "ready_slots": 2,
            "warm_hit_rate": 75.5,
            "requests_served": 12,
            "cli_version": "1.2.3",
            "cli_latest_version": "1.3.0",
            "cli_update_available": True,
        }
        assert result["health_last_update_success"] is True
        assert _EXPECTED_TOKEN not in json.dumps(result)

        empty_hass = _FakeHass()
        fallback = await diag_mod.async_get_config_entry_diagnostics(empty_hass, entry)
        assert fallback["health"] is None
        assert fallback["health_last_update_success"] is False
        assert fallback["entry_data"][CONF_API_KEY] == _REDACTED
    finally:
        await client.close()
        _teardown_modules(monkeypatch, modules)


async def test_init_setup_and_unload_registers_platforms_and_coordinator(
    health_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    _base_url, port, state = health_server
    modules = [
        "custom_components.ha_agy_bridge.coordinator",
        "custom_components.ha_agy_bridge",
    ]
    loaded, refs = _import_fresh(monkeypatch, modules)
    pkg = loaded["custom_components.ha_agy_bridge"]
    platform_enum = refs["Platform"]

    try:
        assert platform_enum.CONVERSATION in pkg.PLATFORMS
        assert platform_enum.AI_TASK in pkg.PLATFORMS
        assert platform_enum.BINARY_SENSOR in pkg.PLATFORMS
        assert platform_enum.SENSOR in pkg.PLATFORMS

        # Setup must not block when the bridge /health endpoint returns 503.
        state.status = 503
        hass = _FakeHass(_FakeConfigEntries())
        entry = _FakeEntry(data=_make_entry_data(port))
        ok = await pkg.async_setup_entry(hass, entry)
        assert ok is True
        assert isinstance(entry.runtime_data, AgyBridgeClient)
        coordinator = hass.data[DOMAIN][entry.entry_id]
        assert coordinator.refresh_calls == 1
        assert coordinator.last_update_success is False
        assert len(hass.config_entries.forwarded) == 1
        assert hass.config_entries.forwarded[0][1] == pkg.PLATFORMS

        hass.config_entries.unload_ok = False
        unloaded_fail = await pkg.async_unload_entry(hass, entry)
        assert unloaded_fail is False
        assert entry.entry_id in hass.data[DOMAIN]
        assert entry.runtime_data._client.is_closed is False

        hass.config_entries.unload_ok = True
        unloaded_ok = await pkg.async_unload_entry(hass, entry)
        assert unloaded_ok is True
        assert entry.entry_id not in hass.data[DOMAIN]
        assert entry.runtime_data._client.is_closed is True

        failing_hass = _FakeHass(_FakeConfigEntries(forward_error=RuntimeError("platform boom")))
        failing_entry = _FakeEntry(entry_id="entry-fail", data=_make_entry_data(port))
        with pytest.raises(RuntimeError, match="platform boom"):
            await pkg.async_setup_entry(failing_hass, failing_entry)
        assert failing_entry.entry_id not in failing_hass.data.get(DOMAIN, {})
        assert failing_entry.runtime_data._client.is_closed is True
    finally:
        _teardown_modules(monkeypatch, modules)

    # AB-SKL-010: reload without HA installed must succeed with empty PLATFORMS.
    reloaded = importlib.reload(sys.modules["custom_components.ha_agy_bridge"])
    assert reloaded.PLATFORMS == []


def test_translations_include_diagnostic_entities() -> None:
    expected = {
        "strings.json": {
            "binary_sensor": ("connected", "authenticated", "cli_update_available"),
            "sensor": (
                "ready_slots",
                "active_model",
                "warm_hit_rate",
                "requests_served",
                "cli_version",
            ),
        },
        "translations/en.json": {
            "binary_sensor": ("connected", "authenticated", "cli_update_available"),
            "sensor": (
                "ready_slots",
                "active_model",
                "warm_hit_rate",
                "requests_served",
                "cli_version",
            ),
        },
        "translations/it.json": {
            "binary_sensor": ("connected", "authenticated", "cli_update_available"),
            "sensor": (
                "ready_slots",
                "active_model",
                "warm_hit_rate",
                "requests_served",
                "cli_version",
            ),
        },
    }
    for rel_path, sections in expected.items():
        data = json.loads((INTEGRATION_DIR / rel_path).read_text(encoding="utf-8"))
        assert "entity" in data, f"Missing entity section in {rel_path}"
        for domain_key, entity_keys in sections.items():
            assert domain_key in data["entity"], f"Missing entity.{domain_key} in {rel_path}"
            for entity_key in entity_keys:
                name = data["entity"][domain_key][entity_key]["name"]
                assert isinstance(name, str) and name.strip()


async def test_diagnostic_sensors_v050_validation_and_unavailable(
    health_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_url, _port, state = health_server
    modules = [
        "custom_components.ha_agy_bridge.coordinator",
        "custom_components.ha_agy_bridge.sensor",
    ]
    loaded, refs = _import_fresh(monkeypatch, modules)
    coord_mod = loaded[modules[0]]
    sensor_mod = loaded[modules[1]]
    client = AgyBridgeClient(base_url, _EXPECTED_TOKEN, timeout=2.0)
    try:
        hass = _FakeHass()
        entry = _FakeEntry()
        coordinator = coord_mod.AgyBridgeHealthCoordinator(hass, client)
        hass.data[DOMAIN] = {entry.entry_id: coordinator}

        added: list[Any] = []
        await sensor_mod.async_setup_entry(hass, entry, added.extend)
        by_key = {ent._attr_translation_key: ent for ent in added}
        warm_hit_rate = by_key["warm_hit_rate"]
        requests_served = by_key["requests_served"]
        cli_version = by_key["cli_version"]

        assert warm_hit_rate._attr_unique_id == f"{entry.entry_id}_warm_hit_rate"
        assert warm_hit_rate._attr_has_entity_name is True
        assert warm_hit_rate._attr_native_unit_of_measurement == "%"
        assert warm_hit_rate._attr_state_class == refs["SensorStateClass"].MEASUREMENT
        assert warm_hit_rate._attr_entity_category == refs["EntityCategory"].DIAGNOSTIC
        assert warm_hit_rate._attr_device_info["identifiers"] == {(DOMAIN, entry.entry_id)}

        assert requests_served._attr_unique_id == f"{entry.entry_id}_requests_served"
        assert requests_served._attr_has_entity_name is True
        assert requests_served._attr_state_class == refs["SensorStateClass"].TOTAL_INCREASING
        assert requests_served._attr_entity_category == refs["EntityCategory"].DIAGNOSTIC
        assert requests_served._attr_device_info["identifiers"] == {(DOMAIN, entry.entry_id)}

        assert cli_version._attr_unique_id == f"{entry.entry_id}_cli_version"
        assert cli_version._attr_has_entity_name is True
        assert getattr(cli_version, "_attr_state_class", None) is None
        assert cli_version._attr_entity_category == refs["EntityCategory"].DIAGNOSTIC
        assert cli_version._attr_device_info["identifiers"] == {(DOMAIN, entry.entry_id)}

        state.body = {
            "status": "ok",
            "authenticated": True,
            "ready_slots": 2,
            "warm_hit_rate": 50,
            "requests_served": 0,
            "cli_version": " 1.2.3 ",
        }
        await coordinator.async_refresh()
        assert warm_hit_rate.native_value == 50.0
        assert type(warm_hit_rate.native_value) is float
        assert requests_served.native_value == 0
        assert type(requests_served.native_value) is int
        assert cli_version.native_value == "1.2.3"

        state.body = {
            "status": "ok",
            "authenticated": True,
            "ready_slots": 2,
            "warm_hit_rate": 62.5,
            "requests_served": 7,
            "cli_version": "   ",
        }
        await coordinator.async_refresh()
        assert warm_hit_rate.native_value == 62.5
        assert requests_served.native_value == 7
        assert cli_version.native_value is None

        # Reject bools, non-matching numeric types, empty strings, and non-strings.
        for bad_bool in (True, False):
            state.body = {
                "status": "ok",
                "warm_hit_rate": bad_bool,
                "requests_served": bad_bool,
                "cli_version": "",
            }
            await coordinator.async_refresh()
            assert warm_hit_rate.native_value is None
            assert requests_served.native_value is None
            assert cli_version.native_value is None

        state.body = {
            "status": "ok",
            "warm_hit_rate": "50.0",
            "requests_served": 7.0,
            "cli_version": 123,
        }
        await coordinator.async_refresh()
        assert warm_hit_rate.native_value is None
        assert requests_served.native_value is None
        assert cli_version.native_value is None

        # Reject non-finite floats directly on coordinator data.
        for non_finite in (float("inf"), float("-inf"), float("nan")):
            coordinator.data = {"status": "ok", "warm_hit_rate": non_finite}
            coordinator.last_update_success = True
            assert warm_hit_rate.native_value is None

        # Poll failure marks coordinator sensors unavailable and clears native_value.
        state.body = {
            "status": "ok",
            "warm_hit_rate": 80.0,
            "requests_served": 15,
            "cli_version": "2.0.0",
        }
        await coordinator.async_refresh()
        assert warm_hit_rate.available is True
        assert requests_served.available is True
        assert cli_version.available is True

        state.status = 503
        await coordinator.async_refresh()
        for sensor in (warm_hit_rate, requests_served, cli_version):
            assert sensor.available is False
            assert sensor.native_value is None
    finally:
        await client.close()
        _teardown_modules(monkeypatch, modules)


async def test_cli_update_available_binary_sensor(
    health_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_url, _port, state = health_server
    modules = [
        "custom_components.ha_agy_bridge.coordinator",
        "custom_components.ha_agy_bridge.binary_sensor",
    ]
    loaded, refs = _import_fresh(monkeypatch, modules)
    coord_mod = loaded[modules[0]]
    bs_mod = loaded[modules[1]]
    client = AgyBridgeClient(base_url, _EXPECTED_TOKEN, timeout=2.0)
    try:
        hass = _FakeHass()
        entry = _FakeEntry()
        coordinator = coord_mod.AgyBridgeHealthCoordinator(hass, client)
        hass.data[DOMAIN] = {entry.entry_id: coordinator}

        added: list[Any] = []
        await bs_mod.async_setup_entry(hass, entry, added.extend)
        cli_update = next(
            ent for ent in added if ent._attr_translation_key == "cli_update_available"
        )

        assert cli_update._attr_has_entity_name is True
        assert cli_update._attr_device_class == refs["BinarySensorDeviceClass"].UPDATE
        assert cli_update._attr_entity_category == refs["EntityCategory"].DIAGNOSTIC
        assert cli_update.is_on is False
        assert cli_update.extra_state_attributes == {
            "installed_version": None,
            "latest_version": None,
        }

        state.body = {
            "status": "ok",
            "authenticated": True,
            "ready_slots": 1,
            "cli_update_available": True,
            "cli_version": " 1.2.3 ",
            "cli_latest_version": " 1.3.0 ",
        }
        await coordinator.async_refresh()
        assert cli_update.available is True
        assert cli_update.is_on is True
        assert cli_update.extra_state_attributes == {
            "installed_version": "1.2.3",
            "latest_version": "1.3.0",
        }

        # Non-boolean truthy values must not trigger update available; blank versions normalize to None.
        state.body = {
            "status": "ok",
            "cli_update_available": "true",
            "cli_version": "   ",
            "cli_latest_version": 123,
        }
        await coordinator.async_refresh()
        assert cli_update.is_on is False
        assert cli_update.extra_state_attributes == {
            "installed_version": None,
            "latest_version": None,
        }

        state.body = {
            "status": "ok",
            "cli_update_available": True,
            "cli_version": "1.2.3",
            "cli_latest_version": "1.3.0",
        }
        await coordinator.async_refresh()
        assert cli_update.is_on is True

        state.status = 503
        await coordinator.async_refresh()
        assert cli_update.available is True
        assert cli_update.is_on is False
        assert cli_update.extra_state_attributes == {
            "installed_version": None,
            "latest_version": None,
        }
    finally:
        await client.close()
        _teardown_modules(monkeypatch, modules)
