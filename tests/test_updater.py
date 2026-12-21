from __future__ import annotations

import asyncio
import json
import os
import sys
import textwrap
from pathlib import Path

from ha_agy_bridge.agy_server import AgyServerManager
from ha_agy_bridge.auth import AuthManager, AuthStatus, ModelInfo
from ha_agy_bridge.config import Settings
from ha_agy_bridge.updater import UpdaterManager, _extract_latest_from_json
from ha_agy_bridge.warm_pool import WarmPool


def _write_fake_agy_binary(path: Path, version: str, update_mode_file: Path, log_file: Path) -> None:
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json
        import os
        import stat
        import sys
        import time
        from pathlib import Path

        VERSION = {version!r}
        MODE_FILE = Path({str(update_mode_file)!r})
        LOG_FILE = Path({str(log_file)!r})
        SELF_PATH = Path(__file__).resolve()

        def log(evt):
            with open(LOG_FILE, "a", encoding="utf-8") as fh:
                fh.write(evt + "\\n")

        args = sys.argv[1:]
        if args == ["--version"]:
            print(VERSION)
            sys.exit(0)
        if args == ["models"]:
            print("gemini-helium-low  Gemini Helium Low")
            sys.exit(0)
        if args[:2] == ["server", "status"]:
            sys.exit(0)
        if args[:2] == ["server", "run"]:
            time.sleep(60)
            sys.exit(0)
        if args[:2] == ["server", "stop"]:
            log("cli.server.stop")
            sys.exit(0)
        if args == ["update"]:
            log("update")
            mode = MODE_FILE.read_text(encoding="utf-8").strip() if MODE_FILE.exists() else "ok"
            if mode == "fail_exit":
                print("update failed", file=sys.stderr)
                sys.exit(1)
            if mode == "break_binary":
                SELF_PATH.write_text("#!{sys.executable}\\nimport sys\\nsys.exit(2)\\n", encoding="utf-8")
                SELF_PATH.chmod(0o755)
                sys.exit(0)
            content = SELF_PATH.read_text(encoding="utf-8").replace(f"VERSION = {{VERSION!r}}", "VERSION = '1.6.2'")
            SELF_PATH.write_text(content, encoding="utf-8")
            SELF_PATH.chmod(0o755)
            sys.exit(0)

        if "--input-format" in args:
            sys.stdout.write(json.dumps({{"event": "init", "conversation_id": "u"}}) + "\\n")
            sys.stdout.flush()
            for raw in sys.stdin:
                raw = raw.strip()
                if not raw:
                    continue
                msg = json.loads(raw)
                text = msg.get("message", {{}}).get("content", "")
                if "DELAY:" in text:
                    time.sleep(float(text.split("DELAY:", 1)[1].split()[0]))
                sys.stdout.write(json.dumps({{
                    "event": "step_update",
                    "step_update": {{"step_type": "agent_response", "text_delta": f"v={{VERSION}}"}},
                }}) + "\\n")
                sys.stdout.write(json.dumps({{
                    "event": "result",
                    "status": "completed",
                    "response": f"v={{VERSION}}",
                    "usage": {{}},
                }}) + "\\n")
                sys.stdout.flush()
            sys.exit(0)
        sys.exit(0)
        """
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)


def _make_settings(tmp_path: Path, agy_bin: Path) -> Settings:
    data_dir = tmp_path / "data"
    return Settings(
        data_dir=data_dir,
        home_dir=data_dir / "home",
        slots_dir=data_dir / "slots",
        agy_bin=agy_bin,
        default_model="gemini-helium-low",
        warm_pool_size=1,
        max_concurrent_requests=2,
        acquire_timeout_s=2.0,
        request_timeout_s=10.0,
        drain_timeout_s=5.0,
        api_key=" ".join(["dummy", "value"]).replace(" ", "-"),
    )


class _RecordingAuth(AuthManager):
    def __init__(self, settings: Settings, events: list[str]) -> None:
        super().__init__(settings)
        self._events = events

    async def cancel_login(self) -> None:
        self._events.append("cancel_login")
        await super().cancel_login()

    async def get_models(self, force_refresh: bool = False) -> list[ModelInfo]:
        self._events.append(f"get_models:{force_refresh}")
        return await super().get_models(force_refresh=force_refresh)


class _RecordingPool(WarmPool):
    def __init__(self, settings: Settings, events: list[str]) -> None:
        super().__init__(settings)
        self._events = events

    async def pause_and_stop(self, timeout: float | None = None) -> None:
        self._events.append("DRAINING")
        await super().pause_and_stop(timeout=timeout)
        self._events.append("STOPPED")

    async def resume(self) -> None:
        self._events.append("pool.resume")
        await super().resume()


class _RecordingServer(AgyServerManager):
    def __init__(self, settings: Settings, events: list[str]) -> None:
        super().__init__(settings)
        self._events = events

    async def start(self) -> bool:
        self._events.append("server.start")
        return await super().start()

    async def stop(self) -> None:
        self._events.append("server.stop")
        await super().stop()


async def test_perform_update_exact_order_and_rollback_on_broken_binary(
    tmp_path: Path,
    monkeypatch,
) -> None:
    mode_file = tmp_path / "mode"
    mode_file.write_text("break_binary", encoding="utf-8")
    log_file = tmp_path / "agy.log"
    agy_bin = tmp_path / "agy"
    _write_fake_agy_binary(agy_bin, "1.6.1", mode_file, log_file)
    original_bytes = agy_bin.read_bytes()

    events: list[str] = []
    settings = _make_settings(tmp_path, agy_bin)
    server = _RecordingServer(settings, events)
    pool = _RecordingPool(settings, events)
    auth = _RecordingAuth(settings, events)

    import ha_agy_bridge.updater as updater_mod

    real_backup = updater_mod._atomic_backup
    real_replace = os.replace

    def tracked_backup(src: Path, bak: Path) -> None:
        events.append("backup")
        with open(log_file, "a", encoding="utf-8") as fh:
            fh.write("backup\n")
        real_backup(src, bak)

    def tracked_replace(src, dst) -> None:
        if Path(src).name.endswith(".bak") and Path(dst) == agy_bin:
            events.append("rollback")
            with open(log_file, "a", encoding="utf-8") as fh:
                fh.write("rollback\n")
        real_replace(src, dst)

    monkeypatch.setattr(updater_mod, "_atomic_backup", tracked_backup)
    monkeypatch.setattr(updater_mod.os, "replace", tracked_replace)

    updater = UpdaterManager(settings, server, pool, auth)
    await server.start()
    await pool.start()
    events.clear()
    log_file.unlink(missing_ok=True)

    result = await updater.perform_update()

    cli_events = log_file.read_text(encoding="utf-8").splitlines()
    assert [e for e in cli_events if e in {"backup", "update", "rollback"}] == [
        "backup",
        "update",
        "rollback",
    ]
    assert result.success is False
    assert result.rolled_back is True
    assert agy_bin.read_bytes() == original_bytes
    assert await updater.get_current_version() == "1.6.1"
    assert events == [
        "cancel_login",
        "DRAINING",
        "STOPPED",
        "server.stop",
        "backup",
        "rollback",
        "server.start",
        "pool.resume",
    ]

    await pool.pause_and_stop(timeout=2.0)
    await server.stop()


async def test_perform_update_drains_in_flight_and_succeeds(tmp_path: Path) -> None:
    mode_file = tmp_path / "mode"
    mode_file.write_text("ok", encoding="utf-8")
    log_file = tmp_path / "agy.log"
    agy_bin = tmp_path / "agy"
    _write_fake_agy_binary(agy_bin, "1.6.1", mode_file, log_file)

    events: list[str] = []
    settings = _make_settings(tmp_path, agy_bin)
    server = _RecordingServer(settings, events)
    pool = _RecordingPool(settings, events)
    auth = _RecordingAuth(settings, events)
    updater = UpdaterManager(settings, server, pool, auth)

    await server.start()
    await pool.start()

    in_flight_output: list[str] = []

    async def slow_request() -> None:
        async for ev in pool.acquire_and_run("gemini-helium-low", "DELAY:0.4"):
            if ev.kind == "delta":
                in_flight_output.append(ev.text)

    req_task = asyncio.create_task(slow_request())
    await asyncio.sleep(0.1)
    assert pool.status()["in_flight"] == 1

    result = await updater.perform_update()
    await req_task

    assert in_flight_output == ["v=1.6.1"]
    assert result.success is True
    assert result.previous_version == "1.6.1"
    assert result.new_version == "1.6.2"
    assert result.rolled_back is False
    assert not (tmp_path / "agy.bak").exists()
    assert "get_models:True" in events

    await pool.pause_and_stop(timeout=2.0)
    await server.stop()


async def test_concurrent_perform_update_serialized_by_lock(tmp_path: Path) -> None:
    mode_file = tmp_path / "mode"
    mode_file.write_text("ok", encoding="utf-8")
    log_file = tmp_path / "agy.log"
    agy_bin = tmp_path / "agy"
    _write_fake_agy_binary(agy_bin, "1.6.1", mode_file, log_file)

    timeline: list[str] = []
    settings = _make_settings(tmp_path, agy_bin)

    class _SlowServer(_RecordingServer):
        async def stop(self) -> None:
            timeline.append("enter")
            await asyncio.sleep(0.15)
            await super().stop()
            timeline.append("exit")

    events: list[str] = []
    server = _SlowServer(settings, events)
    pool = _RecordingPool(settings, events)
    auth = _RecordingAuth(settings, events)
    updater = UpdaterManager(settings, server, pool, auth)

    res1, res2 = await asyncio.gather(updater.perform_update(), updater.perform_update())
    assert res1.success and res2.success
    assert timeline == ["enter", "exit", "enter", "exit"]

    await pool.pause_and_stop(timeout=2.0)
    await server.stop()


async def test_recover_from_backup_if_needed(tmp_path: Path) -> None:
    mode_file = tmp_path / "mode"
    log_file = tmp_path / "agy.log"
    agy_bin = tmp_path / "agy"
    bak_bin = tmp_path / "agy.bak"
    _write_fake_agy_binary(bak_bin, "1.6.1", mode_file, log_file)
    agy_bin.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(1)\n", encoding="utf-8")
    agy_bin.chmod(0o755)

    settings = _make_settings(tmp_path, agy_bin)
    updater = UpdaterManager(
        settings,
        AgyServerManager(settings),
        WarmPool(settings),
        AuthManager(settings),
    )

    assert await updater.get_current_version() is None
    assert await updater.recover_from_backup_if_needed() is True
    assert not bak_bin.exists()
    assert await updater.get_current_version() == "1.6.1"


async def test_check_update_resilient_to_network_error(tmp_path: Path) -> None:
    mode_file = tmp_path / "mode"
    log_file = tmp_path / "agy.log"
    agy_bin = tmp_path / "agy"
    _write_fake_agy_binary(agy_bin, "1.6.1", mode_file, log_file)

    settings = _make_settings(tmp_path, agy_bin)
    updater = UpdaterManager(
        settings,
        AgyServerManager(settings),
        WarmPool(settings),
        AuthManager(settings),
        releases_url="http://127.0.0.1:1/nonexistent.json",
    )
    status = await updater.check_update()
    assert status.current_version == "1.6.1"
    assert status.update_available is False
    assert status.state == "error"
    assert status.error


async def test_extract_latest_from_real_releases_json_schema(tmp_path: Path) -> None:
    import httpx

    payload = {
        "latest": {
            "models": {"version": "gemini-helium"},
            "cli": {"version": "1.5.30"},
        },
        "releases": [{"version": "gemini-helium"}],
    }
    assert _extract_latest_from_json(payload) == "1.5.30"

    mode_file = tmp_path / "mode"
    log_file = tmp_path / "agy.log"
    agy_bin = tmp_path / "agy"
    _write_fake_agy_binary(agy_bin, "1.6.1", mode_file, log_file)
    settings = _make_settings(tmp_path, agy_bin)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    real_async_client = httpx.AsyncClient

    class _MockClient(real_async_client):
        def __init__(self, *args: object, **kwargs: object) -> None:
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)  # type: ignore[arg-type]

    updater = UpdaterManager(
        settings,
        AgyServerManager(settings),
        WarmPool(settings),
        AuthManager(settings),
    )
    import ha_agy_bridge.updater as updater_mod

    orig_client = updater_mod.httpx.AsyncClient
    updater_mod.httpx.AsyncClient = _MockClient  # type: ignore[misc]
    try:
        status = await updater.check_update()
    finally:
        updater_mod.httpx.AsyncClient = orig_client  # type: ignore[misc]

    assert status.current_version == "1.6.1"
    assert status.latest_version == "1.5.30"
    assert status.update_available is False
    assert status.state == "up_to_date"


async def test_auth_get_models_parses_tab_separated_output(tmp_path: Path) -> None:
    agy_bin = tmp_path / "agy_models"
    agy_bin.write_text(
        f"#!{sys.executable}\n"
        "print('Fetching available models...')\n"
        "print('gemini-helium-low\\tGemini Helium (Low)')\n"
        "print('gemini-4-neon-high\\tGemini Neon (High)')\n",
        encoding="utf-8",
    )
    agy_bin.chmod(0o755)
    settings = _make_settings(tmp_path, agy_bin)
    auth = AuthManager(settings)
    models = await auth.get_models(force_refresh=True)
    assert models == [
        ModelInfo(id="gemini-helium-low", display_name="Gemini Helium (Low)"),
        ModelInfo(id="gemini-4-neon-high", display_name="Gemini Neon (High)"),
    ]


async def test_perform_update_skips_restart_when_unauthenticated(tmp_path: Path) -> None:
    mode_file = tmp_path / "mode"
    mode_file.write_text("ok", encoding="utf-8")
    log_file = tmp_path / "agy.log"
    agy_bin = tmp_path / "agy"
    _write_fake_agy_binary(agy_bin, "1.6.1", mode_file, log_file)

    settings = _make_settings(tmp_path, agy_bin)
    events: list[str] = []

    class _UnauthRecordingAuth(_RecordingAuth):
        async def get_status(self) -> AuthStatus:
            return AuthStatus(authenticated=False, detail="Not signed in")

    server = _RecordingServer(settings, events)
    pool = _RecordingPool(settings, events)
    auth = _UnauthRecordingAuth(settings, events)
    updater = UpdaterManager(settings, server, pool, auth)

    result = await updater.perform_update()
    assert result.success is True
    assert result.new_version == "1.6.2"
    assert result.rolled_back is False
    assert not (tmp_path / "agy.bak").exists()
    assert "server.start" not in events
    assert "pool.resume" not in events
    assert "get_models:True" not in events


def _patch_releases_client(monkeypatch, handler, real_async_client=None) -> None:
    import httpx
    import ha_agy_bridge.updater as updater_mod

    base_client = real_async_client or httpx.AsyncClient

    class _MockClient(base_client):
        def __init__(self, *args: object, **kwargs: object) -> None:
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(updater_mod.httpx, "AsyncClient", _MockClient)


async def test_cached_status_zero_io_and_preserves_latest_on_transient_error(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import httpx
    import ha_agy_bridge.updater as updater_mod

    mode_file = tmp_path / "mode"
    log_file = tmp_path / "agy.log"
    agy_bin = tmp_path / "agy"
    _write_fake_agy_binary(agy_bin, "1.6.1", mode_file, log_file)

    settings = _make_settings(tmp_path, agy_bin)
    updater = UpdaterManager(
        settings,
        AgyServerManager(settings),
        WarmPool(settings),
        AuthManager(settings),
    )

    def _forbid_io(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("cached_status must not perform I/O")

    real_run_cli = updater._run_cli
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(updater, "_run_cli", _forbid_io)
    monkeypatch.setattr(updater_mod.httpx, "AsyncClient", _forbid_io)
    assert updater.cached_status() == {
        "cli_version": None,
        "cli_latest_version": None,
        "cli_update_available": False,
    }

    monkeypatch.setattr(updater, "_run_cli", real_run_cli)
    monkeypatch.setattr(updater_mod.httpx, "AsyncClient", real_async_client)
    assert await updater.get_current_version() == "1.6.1"
    assert updater.cached_status() == {
        "cli_version": "1.6.1",
        "cli_latest_version": None,
        "cli_update_available": False,
    }

    _patch_releases_client(
        monkeypatch,
        lambda _req: httpx.Response(200, json={"latest": {"cli": {"version": "1.7.0"}}}),
        real_async_client=real_async_client,
    )
    ok_status = await updater.check_update()
    assert ok_status.state == "update_available"
    assert updater.cached_status() == {
        "cli_version": "1.6.1",
        "cli_latest_version": "1.7.0",
        "cli_update_available": True,
    }

    def _fail_handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("transient failure", request=req)

    _patch_releases_client(monkeypatch, _fail_handler, real_async_client=real_async_client)
    err_status = await updater.check_update()
    assert err_status.state == "error"
    assert updater.cached_status() == {
        "cli_version": "1.6.1",
        "cli_latest_version": "1.7.0",
        "cli_update_available": True,
    }

    monkeypatch.setattr(updater, "_run_cli", _forbid_io)
    monkeypatch.setattr(updater_mod.httpx, "AsyncClient", _forbid_io)
    assert updater.cached_status() == {
        "cli_version": "1.6.1",
        "cli_latest_version": "1.7.0",
        "cli_update_available": True,
    }


async def test_cached_status_updated_on_perform_update_success(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import httpx

    mode_file = tmp_path / "mode"
    mode_file.write_text("ok", encoding="utf-8")
    log_file = tmp_path / "agy.log"
    agy_bin = tmp_path / "agy"
    _write_fake_agy_binary(agy_bin, "1.6.1", mode_file, log_file)

    settings = _make_settings(tmp_path, agy_bin)
    events: list[str] = []
    server = _RecordingServer(settings, events)
    pool = _RecordingPool(settings, events)
    auth = _RecordingAuth(settings, events)
    updater = UpdaterManager(settings, server, pool, auth)

    _patch_releases_client(
        monkeypatch,
        lambda _req: httpx.Response(200, json={"latest": {"cli": {"version": "1.6.2"}}}),
    )
    await updater.check_update()
    assert updater.cached_status()["cli_update_available"] is True

    await server.start()
    await pool.start()
    try:
        result = await updater.perform_update()
        assert result.success is True
        assert result.new_version == "1.6.2"
        assert updater.cached_status() == {
            "cli_version": "1.6.2",
            "cli_latest_version": "1.6.2",
            "cli_update_available": False,
        }
    finally:
        await pool.pause_and_stop(timeout=2.0)
        await server.stop()


async def test_cached_status_preserves_newer_latest_on_perform_update(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import httpx

    mode_file = tmp_path / "mode"
    mode_file.write_text("ok", encoding="utf-8")
    log_file = tmp_path / "agy.log"
    agy_bin = tmp_path / "agy"
    _write_fake_agy_binary(agy_bin, "1.6.1", mode_file, log_file)

    settings = _make_settings(tmp_path, agy_bin)
    events: list[str] = []
    server = _RecordingServer(settings, events)
    pool = _RecordingPool(settings, events)
    auth = _RecordingAuth(settings, events)
    updater = UpdaterManager(settings, server, pool, auth)

    _patch_releases_client(
        monkeypatch,
        lambda _req: httpx.Response(200, json={"latest": {"cli": {"version": "1.7.0"}}}),
    )
    await updater.check_update()

    await server.start()
    await pool.start()
    try:
        result = await updater.perform_update()
        assert result.success is True
        assert result.new_version == "1.6.2"
        assert updater.cached_status() == {
            "cli_version": "1.6.2",
            "cli_latest_version": "1.7.0",
            "cli_update_available": True,
        }
    finally:
        await pool.pause_and_stop(timeout=2.0)
        await server.stop()


async def test_cached_status_restored_on_rollback_after_check_update(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import httpx

    mode_file = tmp_path / "mode"
    mode_file.write_text("ok", encoding="utf-8")
    log_file = tmp_path / "agy.log"
    agy_bin = tmp_path / "agy"
    _write_fake_agy_binary(agy_bin, "1.6.1", mode_file, log_file)

    settings = _make_settings(tmp_path, agy_bin)
    events: list[str] = []

    class _FailOnceAfterStopServer(_RecordingServer):
        def __init__(self, settings: Settings, events: list[str]) -> None:
            super().__init__(settings, events)
            self._should_fail = False

        async def stop(self) -> None:
            self._should_fail = True
            await super().stop()

        async def start(self) -> bool:
            if self._should_fail:
                self._should_fail = False
                return False
            return await super().start()

    server = _FailOnceAfterStopServer(settings, events)
    pool = _RecordingPool(settings, events)
    auth = _RecordingAuth(settings, events)
    updater = UpdaterManager(settings, server, pool, auth)

    _patch_releases_client(
        monkeypatch,
        lambda _req: httpx.Response(200, json={"latest": {"cli": {"version": "1.6.2"}}}),
    )
    await updater.check_update()
    assert updater.cached_status() == {
        "cli_version": "1.6.1",
        "cli_latest_version": "1.6.2",
        "cli_update_available": True,
    }

    await server.start()
    await pool.start()
    try:
        result = await updater.perform_update()
        assert result.success is False
        assert result.rolled_back is True
        assert result.new_version == "1.6.2"
        assert updater.cached_status() == {
            "cli_version": "1.6.1",
            "cli_latest_version": "1.6.2",
            "cli_update_available": True,
        }
    finally:
        await pool.pause_and_stop(timeout=2.0)
        await server.stop()


async def test_cached_status_invalidated_on_recover_from_backup(tmp_path: Path) -> None:
    mode_file = tmp_path / "mode"
    log_file = tmp_path / "agy.log"
    agy_bin = tmp_path / "agy"
    bak_bin = tmp_path / "agy.bak"
    _write_fake_agy_binary(agy_bin, "1.6.1", mode_file, log_file)
    _write_fake_agy_binary(bak_bin, "1.6.0", mode_file, log_file)

    settings = _make_settings(tmp_path, agy_bin)
    updater = UpdaterManager(
        settings,
        AgyServerManager(settings),
        WarmPool(settings),
        AuthManager(settings),
    )
    assert await updater.get_current_version() == "1.6.1"
    assert updater.cached_status()["cli_version"] == "1.6.1"

    agy_bin.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(1)\n", encoding="utf-8")
    agy_bin.chmod(0o755)
    assert await updater.recover_from_backup_if_needed() is True
    assert updater.cached_status()["cli_version"] is None
    assert await updater.get_current_version() == "1.6.0"
    assert updater.cached_status()["cli_version"] == "1.6.0"
