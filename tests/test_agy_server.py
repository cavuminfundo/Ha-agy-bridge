from __future__ import annotations

import asyncio
import json
import logging
import sys
import textwrap
from pathlib import Path

import pytest

from ha_agy_bridge.agy_server import AgyServerManager, ServerState
from ha_agy_bridge.config import Settings


def _write_fake_agy_binary(
    path: Path,
    state_file: Path,
    log_file: Path,
    tmp_dir: Path,
) -> None:
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json
        import sys
        import time
        from pathlib import Path

        STATE_FILE = Path({str(state_file)!r})
        LOG_FILE = Path({str(log_file)!r})
        TMP_DIR = Path({str(tmp_dir)!r})

        def load_state():
            if STATE_FILE.exists():
                return json.loads(STATE_FILE.read_text(encoding="utf-8"))
            return {{}}

        def save_state(state):
            STATE_FILE.write_text(json.dumps(state), encoding="utf-8")

        def log(event):
            with open(LOG_FILE, "a", encoding="utf-8") as fh:
                fh.write(event + "\\n")

        args = sys.argv[1:]
        state = load_state()

        if args[:2] == ["server", "status"]:
            hiccups = int(state.get("status_fail_once", 0))
            if hiccups > 0:
                state["status_fail_once"] = hiccups - 1
                save_state(state)
                log("server.status.fail_once")
                print("transient timeout", file=sys.stderr)
                sys.exit(1)
            if state.get("status_fail"):
                err = state.get("status_stderr", "daemon socket refused")
                log("server.status.fail")
                print(err, file=sys.stderr)
                sys.exit(int(state.get("status_rc", 1)))
            log("server.status.ok")
            sys.exit(0)

        if args[:2] == ["server", "run"]:
            stale_exists = (TMP_DIR / "stale.sock").exists()
            log(f"server.run:stale={{stale_exists}}")
            if state.get("run_large_stderr"):
                chunk = "X" * 1024 + "\\n"
                for _ in range(140):
                    sys.stderr.write(chunk)
                sys.stderr.flush()
            if state.get("run_fail"):
                err = state.get("run_stderr", "port already bound")
                print(err, file=sys.stderr)
                sys.stderr.flush()
                sys.exit(int(state.get("run_rc", 1)))
            time.sleep(60)
            sys.exit(0)

        if args[:2] == ["server", "stop"]:
            log("server.stop")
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
        warm_pool_size=0,
        max_concurrent_requests=1,
        acquire_timeout_s=1.0,
        request_timeout_s=10.0,
        drain_timeout_s=2.0,
        api_key=" ".join(["dummy", "value"]).replace(" ", "-"),
    )


def _write_state(state_file: Path, **kwargs: object) -> None:
    state_file.write_text(json.dumps(kwargs), encoding="utf-8")


async def _wait_until(predicate, timeout_s: float = 3.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while loop.time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return predicate()


@pytest.mark.asyncio
async def test_watchdog_logs_stderr_on_status_and_run_failure(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    agy_bin = tmp_path / "agy"
    state_file = tmp_path / "state.json"
    log_file = tmp_path / "events.log"
    settings = _make_settings(tmp_path, agy_bin)
    _write_fake_agy_binary(agy_bin, state_file, log_file, settings.data_dir / "server_tmp")
    _write_state(state_file, status_fail=False, run_fail=False)

    manager = AgyServerManager(
        settings,
        startup_timeout_s=0.5,
        health_interval_s=0.05,
        health_timeout_s=0.5,
        backoff_base_s=0.01,
        max_retries=2,
        degraded_retry_interval_s=0.2,
    )
    caplog.set_level(logging.WARNING)
    try:
        assert await manager.start() is True
        assert manager.state == ServerState.RUNNING

        _write_state(
            state_file,
            status_fail=True,
            status_stderr="daemon socket refused",
            run_fail=True,
            run_stderr="port already bound",
        )
        assert await _wait_until(lambda: manager.state == ServerState.DEGRADED, timeout_s=3.0)

        messages = "\n".join(r.getMessage() for r in caplog.records)
        assert "daemon socket refused" in messages
        assert "port already bound" in messages
    finally:
        await manager.stop()


@pytest.mark.asyncio
async def test_watchdog_recovers_from_degraded_state(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    agy_bin = tmp_path / "agy"
    state_file = tmp_path / "state.json"
    log_file = tmp_path / "events.log"
    settings = _make_settings(tmp_path, agy_bin)
    _write_fake_agy_binary(agy_bin, state_file, log_file, settings.data_dir / "server_tmp")
    _write_state(state_file, status_fail=False, run_fail=False)

    manager = AgyServerManager(
        settings,
        startup_timeout_s=0.5,
        health_interval_s=0.05,
        health_timeout_s=0.5,
        backoff_base_s=0.01,
        max_retries=2,
        degraded_retry_interval_s=0.05,
    )
    caplog.set_level(logging.INFO)
    try:
        assert await manager.start() is True
        _write_state(state_file, status_fail=True, run_fail=True)
        assert await _wait_until(lambda: manager.state == ServerState.DEGRADED, timeout_s=3.0)

        _write_state(state_file, status_fail=False, run_fail=False)
        assert await _wait_until(lambda: manager.state == ServerState.RUNNING, timeout_s=3.0)
        assert any("recovered from DEGRADED" in r.getMessage() for r in caplog.records)
    finally:
        await manager.stop()
    assert manager.state == ServerState.STOPPED


@pytest.mark.asyncio
async def test_watchdog_clean_restart_stops_and_clears_tmp(tmp_path: Path) -> None:
    agy_bin = tmp_path / "agy"
    state_file = tmp_path / "state.json"
    log_file = tmp_path / "events.log"
    settings = _make_settings(tmp_path, agy_bin)
    server_tmp = settings.data_dir / "server_tmp"
    _write_fake_agy_binary(agy_bin, state_file, log_file, server_tmp)
    _write_state(state_file, status_fail=False, run_fail=False)

    manager = AgyServerManager(
        settings,
        startup_timeout_s=0.5,
        health_interval_s=0.05,
        health_timeout_s=0.5,
        backoff_base_s=0.01,
        max_retries=2,
        degraded_retry_interval_s=0.2,
    )
    try:
        assert await manager.start() is True
        stale = server_tmp / "stale.sock"
        stale.write_text("stale", encoding="utf-8")

        # Trigger unhealthy checks so watchdog restarts cleanly; then recover on restart.
        _write_state(state_file, status_fail_once=2, run_fail=False)
        assert await _wait_until(
            lambda: log_file.exists() and "server.stop" in log_file.read_text(encoding="utf-8"),
            timeout_s=3.0,
        )
        assert await _wait_until(
            lambda: "server.run:stale=False" in log_file.read_text(encoding="utf-8"),
            timeout_s=3.0,
        )
        assert not stale.exists()
        events = log_file.read_text(encoding="utf-8").splitlines()
        stop_idx = events.index("server.stop")
        run_idx = events.index("server.run:stale=False")
        assert stop_idx < run_idx
    finally:
        await manager.stop()


@pytest.mark.asyncio
async def test_transient_status_hiccup_does_not_restart_live_process(tmp_path: Path) -> None:
    agy_bin = tmp_path / "agy"
    state_file = tmp_path / "state.json"
    log_file = tmp_path / "events.log"
    settings = _make_settings(tmp_path, agy_bin)
    _write_fake_agy_binary(agy_bin, state_file, log_file, settings.data_dir / "server_tmp")
    # Force start() to launch a managed subprocess instead of returning early on is_healthy().
    _write_state(state_file, status_fail_once=1, run_fail=False)

    manager = AgyServerManager(
        settings,
        startup_timeout_s=0.8,
        health_interval_s=0.05,
        health_timeout_s=0.5,
        backoff_base_s=0.02,
        max_retries=2,
        degraded_retry_interval_s=0.2,
    )
    try:
        assert await manager.start() is True
        assert manager.state == ServerState.RUNNING
        assert manager._proc is not None

        # Inject a single transient status failure while the managed process is alive.
        _write_state(state_file, status_fail_once=1, run_fail=False)
        assert await _wait_until(
            lambda: log_file.exists() and log_file.read_text(encoding="utf-8").count("server.status.fail_once") >= 2,
            timeout_s=3.0,
        )
        await asyncio.sleep(0.15)

        assert manager.state == ServerState.RUNNING
        events = log_file.read_text(encoding="utf-8").splitlines()
        run_events = [e for e in events if e.startswith("server.run:")]
        assert len(run_events) == 1
        assert "server.stop" not in events
    finally:
        await manager.stop()


@pytest.mark.asyncio
async def test_stop_cancels_degraded_recovery_cleanly(tmp_path: Path) -> None:
    agy_bin = tmp_path / "agy"
    state_file = tmp_path / "state.json"
    log_file = tmp_path / "events.log"
    settings = _make_settings(tmp_path, agy_bin)
    _write_fake_agy_binary(agy_bin, state_file, log_file, settings.data_dir / "server_tmp")
    _write_state(state_file, status_fail=False, run_fail=False)

    manager = AgyServerManager(
        settings,
        startup_timeout_s=0.5,
        health_interval_s=0.05,
        health_timeout_s=0.5,
        backoff_base_s=0.01,
        max_retries=1,
        degraded_retry_interval_s=30.0,
    )
    assert await manager.start() is True
    _write_state(state_file, status_fail=True, run_fail=True)
    assert await _wait_until(lambda: manager.state == ServerState.DEGRADED, timeout_s=3.0)

    loop = asyncio.get_running_loop()
    t0 = loop.time()
    await manager.stop()
    elapsed = loop.time() - t0

    assert elapsed < 1.0
    assert manager.state == ServerState.STOPPED


@pytest.mark.asyncio
async def test_stderr_drain_no_deadlock_on_large_output(tmp_path: Path) -> None:
    agy_bin = tmp_path / "agy"
    state_file = tmp_path / "state.json"
    log_file = tmp_path / "events.log"
    settings = _make_settings(tmp_path, agy_bin)
    _write_fake_agy_binary(agy_bin, state_file, log_file, settings.data_dir / "server_tmp")
    _write_state(state_file, status_fail_once=1, run_fail=False, run_large_stderr=True)

    manager = AgyServerManager(
        settings,
        startup_timeout_s=1.5,
        health_interval_s=0.2,
        health_timeout_s=0.5,
        backoff_base_s=0.05,
        max_retries=2,
        degraded_retry_interval_s=0.5,
    )
    try:
        assert await asyncio.wait_for(manager.start(), timeout=3.0) is True
        assert await manager.is_healthy() is True
    finally:
        await asyncio.wait_for(manager.stop(), timeout=3.0)
    assert manager.state == ServerState.STOPPED
