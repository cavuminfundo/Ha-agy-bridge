from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import textwrap
from pathlib import Path

import pytest

from ha_agy_bridge.config import (
    ENV_ALLOWLIST,
    Settings,
    load_settings,
    validate_model,
)
from ha_agy_bridge.warm_pool import (
    AgyRateLimitError,
    PoolDrainingError,
    PoolExhaustedError,
    WarmPool,
)


def _write_fake_agy(path: Path, log_path: Path, child_pid_path: Path) -> Path:
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json
        import os
        import subprocess
        import sys
        import time

        LOG_PATH = {str(log_path)!r}
        CHILD_PID_PATH = {str(child_pid_path)!r}

        def record(entry):
            with open(LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\\n")

        args = sys.argv[1:]
        model = args[args.index("--model") + 1] if "--model" in args else ""
        record({{
            "event": "spawn",
            "pid": os.getpid(),
            "model": model,
            "argv": args,
            "cwd": os.getcwd(),
            "cwd_mode": oct(os.stat(os.getcwd()).st_mode & 0o777),
            "env": dict(os.environ),
        }})

        sys.stdout.write(json.dumps({{"event": "init", "conversation_id": "fake"}}) + "\\n")
        sys.stdout.flush()

        for raw in sys.stdin:
            raw = raw.strip()
            if not raw:
                continue
            msg = json.loads(raw)
            content = msg.get("message", {{}}).get("content", "")

            if "RATE_LIMIT" in content:
                sys.stdout.write(json.dumps({{"event": "result", "status": "error", "error": "429 RESOURCE_EXHAUSTED"}}) + "\\n")
                sys.stdout.flush()
                break

            if "WRITE_FILE" in content:
                with open(os.path.join(os.getcwd(), "ephemeral.txt"), "w", encoding="utf-8") as fh:
                    fh.write("temp-data")

            if "SLOW_CHILD" in content:
                child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
                with open(CHILD_PID_PATH, "w", encoding="utf-8") as fh:
                    fh.write(f"{{child.pid}}\\n{{os.getcwd()}}\\n")
                time.sleep(60)
                break

            if "DELAY:" in content:
                delay = float(content.split("DELAY:", 1)[1].split()[0])
                time.sleep(delay)

            if "ENV_CHECK" in content:
                text = json.dumps(dict(os.environ))
            else:
                text = f"ok:{{model}}:{{os.getpid()}}"

            sys.stdout.write(json.dumps({{
                "event": "step_update",
                "step_update": {{"step_type": "agent_response", "text_delta": text}},
            }}) + "\\n")
            sys.stdout.write(json.dumps({{
                "event": "result",
                "status": "completed",
                "response": text,
                "usage": {{"prompt_tokens": 3, "completion_tokens": 5}},
            }}) + "\\n")
            sys.stdout.flush()
        """
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def _make_settings(tmp_path: Path, agy_bin: Path, **overrides: object) -> Settings:
    data_dir = tmp_path / "data"
    defaults: dict[str, object] = {
        "data_dir": data_dir,
        "home_dir": data_dir / "home",
        "slots_dir": data_dir / "slots",
        "agy_bin": agy_bin,
        "default_model": "gemini-helium-low",
        "warm_pool_size": 2,
        "max_concurrent_requests": 4,
        "acquire_timeout_s": 2.0,
        "request_timeout_s": 10.0,
        "drain_timeout_s": 5.0,
        "api_key": " ".join(["dummy", "value"]).replace(" ", "-"),
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def _read_log(log_path: Path) -> list[dict[str, object]]:
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


async def _wait_for(predicate, timeout_s: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("Condition not met within timeout")


async def test_warm_hit_and_async_replenish(tmp_path: Path) -> None:
    log_path = tmp_path / "spawns.jsonl"
    agy_bin = _write_fake_agy(tmp_path / "agy", log_path, tmp_path / "child.pid")
    settings = _make_settings(tmp_path, agy_bin, warm_pool_size=2)
    pool = WarmPool(settings)
    await pool.start()
    try:
        assert pool.status()["ready_slots"] == 2
        assert len(_read_log(log_path)) == 2

        events = []
        async for event in pool.acquire_and_run("gemini-helium-low", "hello"):
            # No synchronous spawn happens while consuming a warm slot.
            assert len(_read_log(log_path)) == 2
            events.append(event)

        assert any(e.kind == "delta" and "gemini-helium-low" in e.text for e in events)
        result = [e for e in events if e.kind == "result"][0]
        assert result.usage == {"prompt_tokens": 3, "completion_tokens": 5}

        await _wait_for(lambda: pool.status()["ready_slots"] == 2)
        status = pool.status()
        assert status["warm_hits"] == 1
        assert status["on_demand_spawns"] == 0
        assert len(_read_log(log_path)) == 3
    finally:
        await pool.pause_and_stop(timeout=2.0)


async def test_on_demand_spawn_for_different_model_and_no_effort(tmp_path: Path) -> None:
    log_path = tmp_path / "spawns.jsonl"
    agy_bin = _write_fake_agy(tmp_path / "agy", log_path, tmp_path / "child.pid")
    settings = _make_settings(tmp_path, agy_bin, warm_pool_size=2)
    pool = WarmPool(settings)
    await pool.start()
    try:
        events = [e async for e in pool.acquire_and_run("claude-sonnet:4.5", "hello")]
        assert any(e.kind == "delta" and "claude-sonnet:4.5" in e.text for e in events)
        status = pool.status()
        assert status["warm_hits"] == 0
        assert status["on_demand_spawns"] == 1
        assert status["ready_slots"] == 2
        for entry in _read_log(log_path):
            argv = entry["argv"]
            assert "--effort" not in argv  # type: ignore[operator]
            assert "--server" not in argv  # type: ignore[operator]
            assert "--print=" in argv  # type: ignore[operator]
            assert "--input-format" in argv  # type: ignore[operator]
            assert "--output-format" in argv  # type: ignore[operator]
            assert "--model" in argv  # type: ignore[operator]
    finally:
        await pool.pause_and_stop(timeout=2.0)


async def test_timeout_kills_child_process_group_and_cleans_slot_dir(tmp_path: Path) -> None:
    log_path = tmp_path / "spawns.jsonl"
    child_pid_path = tmp_path / "child.pid"
    agy_bin = _write_fake_agy(tmp_path / "agy", log_path, child_pid_path)
    settings = _make_settings(tmp_path, agy_bin, warm_pool_size=0)
    pool = WarmPool(settings)
    await pool.start()
    try:
        with pytest.raises(TimeoutError):
            async for _ in pool.acquire_and_run("gemini-helium-low", "WRITE_FILE SLOW_CHILD", timeout=0.5):
                pass

        lines = child_pid_path.read_text(encoding="utf-8").splitlines()
        child_pid = int(lines[0])
        slot_dir = Path(lines[1])

        def child_dead() -> bool:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                return True
            return False

        await _wait_for(child_dead, timeout_s=3.0)
        assert not slot_dir.exists()
        assert list(settings.slots_dir.iterdir()) == []
    finally:
        await pool.pause_and_stop(timeout=2.0)


async def test_pause_and_stop_rejects_new_requests(tmp_path: Path) -> None:
    log_path = tmp_path / "spawns.jsonl"
    agy_bin = _write_fake_agy(tmp_path / "agy", log_path, tmp_path / "child.pid")
    settings = _make_settings(tmp_path, agy_bin, warm_pool_size=1)
    pool = WarmPool(settings)
    await pool.start()

    async def slow_turn() -> None:
        async for _ in pool.acquire_and_run("gemini-helium-low", "DELAY:0.4"):
            pass

    task = asyncio.create_task(slow_turn())
    await _wait_for(lambda: pool.status()["in_flight"] == 1)

    stop_task = asyncio.create_task(pool.pause_and_stop(timeout=3.0))
    await _wait_for(lambda: pool.status()["state"] == "DRAINING")

    with pytest.raises(PoolDrainingError):
        async for _ in pool.acquire_and_run("gemini-helium-low", "hi"):
            pass

    await task
    await stop_task
    assert pool.status()["state"] == "STOPPED"

    with pytest.raises(PoolDrainingError):
        async for _ in pool.acquire_and_run("gemini-helium-low", "hi"):
            pass


async def test_semaphore_cap_raises_pool_exhausted(tmp_path: Path) -> None:
    log_path = tmp_path / "spawns.jsonl"
    agy_bin = _write_fake_agy(tmp_path / "agy", log_path, tmp_path / "child.pid")
    settings = _make_settings(
        tmp_path,
        agy_bin,
        warm_pool_size=1,
        max_concurrent_requests=1,
        acquire_timeout_s=0.2,
    )
    pool = WarmPool(settings)
    await pool.start()
    try:
        async def slow_turn() -> None:
            async for _ in pool.acquire_and_run("gemini-helium-low", "DELAY:0.6"):
                pass

        task = asyncio.create_task(slow_turn())
        await _wait_for(lambda: pool.status()["in_flight"] == 1)

        with pytest.raises(PoolExhaustedError):
            async for _ in pool.acquire_and_run("gemini-helium-low", "second"):
                pass

        await task
    finally:
        await pool.pause_and_stop(timeout=2.0)


@pytest.mark.parametrize("bad_model", ["", "-foo", "--model", ";id", "a b", "../x", "foo/bar"])
def test_validate_model_rejects_unsafe_names(bad_model: str) -> None:
    with pytest.raises(ValueError):
        validate_model(bad_model)


@pytest.mark.parametrize("good_model", ["gemini-helium-low", "claude-sonnet:4.5", "model_1.0"])
def test_validate_model_accepts_valid_names(good_model: str) -> None:
    assert validate_model(good_model) == good_model


async def test_env_allowlist_excludes_secrets_and_slot_mode_0700(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("API_KEY", "secret-api-value")
    monkeypatch.setenv("SUPERVISOR_TOKEN", "secret-supervisor-value")
    log_path = tmp_path / "spawns.jsonl"
    agy_bin = _write_fake_agy(tmp_path / "agy", log_path, tmp_path / "child.pid")
    settings = _make_settings(tmp_path, agy_bin, warm_pool_size=1)
    pool = WarmPool(settings)
    await pool.start()
    try:
        events = [e async for e in pool.acquire_and_run("gemini-helium-low", "ENV_CHECK")]
        delta_text = "".join(e.text for e in events if e.kind == "delta")
        child_env = json.loads(delta_text)
        assert "API_KEY" not in child_env
        assert "SUPERVISOR_TOKEN" not in child_env
        assert set(child_env).issubset(ENV_ALLOWLIST)
        assert child_env["HOME"] == str(settings.home_dir)
        assert _read_log(log_path)[0]["cwd_mode"] == "0o700"
    finally:
        await pool.pause_and_stop(timeout=2.0)


async def test_rate_limit_raises_error(tmp_path: Path) -> None:
    log_path = tmp_path / "spawns.jsonl"
    agy_bin = _write_fake_agy(tmp_path / "agy", log_path, tmp_path / "child.pid")
    settings = _make_settings(tmp_path, agy_bin, warm_pool_size=1)
    pool = WarmPool(settings)
    await pool.start()
    try:
        with pytest.raises(AgyRateLimitError):
            async for _ in pool.acquire_and_run("gemini-helium-low", "RATE_LIMIT"):
                pass
    finally:
        await pool.pause_and_stop(timeout=2.0)


def test_load_settings_generates_api_key_with_0600_and_env_override(tmp_path: Path) -> None:
    options = tmp_path / "options.json"
    options.write_text(json.dumps({"default_model": "model-a", "warm_pool_size": 3}), encoding="utf-8")
    data_dir = tmp_path / "runtime"
    settings = load_settings(
        options_path=options,
        env={"DATA_DIR": str(data_dir), "DEFAULT_MODEL": "model-b"},
    )
    assert settings.default_model == "model-b"
    assert settings.warm_pool_size == 3
    key_path = data_dir / "config" / "api_key"
    assert key_path.exists()
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
    assert key_path.read_text(encoding="utf-8").strip() == settings.api_key.get_secret_value()


def _write_nested_result_fake_agy(path: Path, payload_obj: dict[str, object]) -> Path:
    serialized = json.dumps(payload_obj)
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json
        import sys

        sys.stdout.write(json.dumps({{"event": "init", "conversation_id": "nested"}}) + "\\n")
        sys.stdout.flush()
        for raw in sys.stdin:
            if not raw.strip():
                continue
            sys.stdout.write({serialized!r} + "\\n")
            sys.stdout.flush()
            break
        """
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


async def test_nested_result_event_extracts_usage_and_response(tmp_path: Path) -> None:
    agy_bin = _write_nested_result_fake_agy(
        tmp_path / "agy_nested_ok",
        {
            "event": "result",
            "result": {
                "status": "COMPLETED",
                "response": "nested-ok",
                "usage": {"input_tokens": 11, "output_tokens": 7},
            },
        },
    )
    settings = _make_settings(tmp_path, agy_bin, warm_pool_size=0)
    pool = WarmPool(settings)
    await pool.start()
    try:
        events = [e async for e in pool.acquire_and_run("gemini-helium-low", "hi")]
        results = [e for e in events if e.kind == "result"]
        assert len(results) == 1
        assert results[0].text == "nested-ok"
        assert results[0].usage == {"input_tokens": 11, "output_tokens": 7}
    finally:
        await pool.pause_and_stop(timeout=2.0)


async def test_nested_result_rate_limit_raises_error(tmp_path: Path) -> None:
    agy_bin = _write_nested_result_fake_agy(
        tmp_path / "agy_nested_429",
        {
            "event": "result",
            "result": {
                "status": "ERROR",
                "response": "",
                "error": "429 RESOURCE_EXHAUSTED",
            },
        },
    )
    settings = _make_settings(tmp_path, agy_bin, warm_pool_size=0)
    pool = WarmPool(settings)
    await pool.start()
    try:
        with pytest.raises(AgyRateLimitError):
            async for _ in pool.acquire_and_run("gemini-helium-low", "hi"):
                pass
    finally:
        await pool.pause_and_stop(timeout=2.0)


def _write_attachment_fake_agy(path: Path, cwd_log_path: Path, *, rate_limit: bool = False) -> Path:
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json
        import os
        import stat
        import sys

        CWD_LOG = {str(cwd_log_path)!r}
        RATE_LIMIT = {rate_limit!r}

        sys.stdout.write(json.dumps({{"event": "init", "conversation_id": "att"}}) + "\\n")
        sys.stdout.flush()

        for raw in sys.stdin:
            if not raw.strip():
                continue
            with open(CWD_LOG, "w", encoding="utf-8") as fh:
                fh.write(os.getcwd())
            att_dir = os.path.join(os.getcwd(), "attachments")
            att_file = os.path.join(att_dir, "img_01.png")
            info = {{"exists": os.path.exists(att_file)}}
            if info["exists"]:
                info["dir_mode"] = oct(stat.S_IMODE(os.stat(att_dir).st_mode))
                info["file_mode"] = oct(stat.S_IMODE(os.stat(att_file).st_mode))
                with open(att_file, "rb") as fh:
                    info["hex"] = fh.read().hex()
            if RATE_LIMIT:
                sys.stdout.write(json.dumps({{"event": "result", "status": "error", "error": "429 RESOURCE_EXHAUSTED"}}) + "\\n")
                sys.stdout.flush()
                break
            text = json.dumps(info)
            sys.stdout.write(json.dumps({{
                "event": "step_update",
                "step_update": {{"step_type": "agent_response", "text_delta": text}},
            }}) + "\\n")
            sys.stdout.write(json.dumps({{"event": "result", "status": "completed", "response": text}}) + "\\n")
            sys.stdout.flush()
            break
        """
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


async def test_warm_pool_writes_attachments_with_strict_modes_and_cleans_slot(tmp_path: Path) -> None:
    from ha_agy_bridge.tool_adapter import ImageAttachment

    cwd_log = tmp_path / "slot_cwd.txt"
    agy_bin = _write_attachment_fake_agy(tmp_path / "agy_att", cwd_log)
    settings = _make_settings(tmp_path, agy_bin, warm_pool_size=1)
    pool = WarmPool(settings)
    await pool.start()
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"real-image-bytes"
    try:
        events = [
            e
            async for e in pool.acquire_and_run(
                "gemini-helium-low",
                "inspect image",
                attachments=[ImageAttachment(filename="img_01.png", mime_type="image/png", data=png_bytes)],
            )
        ]
        result = [e for e in events if e.kind == "result"][0]
        info = json.loads(result.text)
        assert info["exists"] is True
        assert info["dir_mode"] == "0o700"
        assert info["file_mode"] == "0o600"
        assert bytes.fromhex(info["hex"]) == png_bytes

        slot_dir = Path(cwd_log.read_text(encoding="utf-8"))
        assert not slot_dir.exists()
    finally:
        await pool.pause_and_stop(timeout=2.0)


async def test_warm_pool_cleans_attachments_slot_on_rate_limit(tmp_path: Path) -> None:
    from ha_agy_bridge.tool_adapter import ImageAttachment

    cwd_log = tmp_path / "slot_cwd_rl.txt"
    agy_bin = _write_attachment_fake_agy(tmp_path / "agy_att_rl", cwd_log, rate_limit=True)
    settings = _make_settings(tmp_path, agy_bin, warm_pool_size=0)
    pool = WarmPool(settings)
    await pool.start()
    try:
        with pytest.raises(AgyRateLimitError):
            async for _ in pool.acquire_and_run(
                "gemini-helium-low",
                "inspect image",
                attachments=[ImageAttachment(filename="img_01.png", mime_type="image/png", data=b"\x89PNG\r\n\x1a\nx")],
            ):
                pass
        slot_dir = Path(cwd_log.read_text(encoding="utf-8"))
        assert not slot_dir.exists()
        assert list(settings.slots_dir.iterdir()) == []
    finally:
        await pool.pause_and_stop(timeout=2.0)


@pytest.mark.parametrize("bad_name", ["../escape.png", "..\\escape.png", "sub/img.png", ""])
async def test_warm_pool_blocks_path_traversal_attachment_and_cleans_slot(
    tmp_path: Path,
    bad_name: str,
) -> None:
    from ha_agy_bridge.tool_adapter import ImageAttachment
    from ha_agy_bridge.warm_pool import AgyProcessError

    cwd_log = tmp_path / "slot_cwd_bad.txt"
    agy_bin = _write_attachment_fake_agy(tmp_path / "agy_att_bad", cwd_log)
    settings = _make_settings(tmp_path, agy_bin, warm_pool_size=0)
    pool = WarmPool(settings)
    await pool.start()
    try:
        with pytest.raises(AgyProcessError):
            async for _ in pool.acquire_and_run(
                "gemini-helium-low",
                "bad attachment",
                attachments=[ImageAttachment(filename=bad_name, mime_type="image/png", data=b"\x89PNG\r\n\x1a\nx")],
            ):
                pass
        assert not (settings.slots_dir / "escape.png").exists()
        assert list(settings.slots_dir.iterdir()) == []
        assert not cwd_log.exists()
    finally:
        await pool.pause_and_stop(timeout=2.0)


def test_load_settings_attachment_limits_defaults_and_env_override(tmp_path: Path) -> None:
    options = tmp_path / "options.json"
    options.write_text("{}", encoding="utf-8")
    data_dir = tmp_path / "runtime_defaults"
    defaults = load_settings(options_path=options, env={"DATA_DIR": str(data_dir)})
    assert defaults.max_attachments_per_request == 4
    assert defaults.max_attachment_bytes == 5 * 1024 * 1024
    assert defaults.max_total_attachment_bytes == 12 * 1024 * 1024

    overridden = load_settings(
        options_path=options,
        env={
            "DATA_DIR": str(tmp_path / "runtime_env"),
            "AGY_MAX_ATTACHMENTS_PER_REQUEST": "2",
            "AGY_MAX_ATTACHMENT_BYTES": "1048576",
            "AGY_MAX_TOTAL_ATTACHMENT_BYTES": "2097152",
        },
    )
    assert overridden.max_attachments_per_request == 2
    assert overridden.max_attachment_bytes == 1048576
    assert overridden.max_total_attachment_bytes == 2097152


async def test_status_metrics_zero_and_mixed_hits(tmp_path: Path) -> None:
    log_path = tmp_path / "spawns.jsonl"
    agy_bin = _write_fake_agy(tmp_path / "agy", log_path, tmp_path / "child.pid")
    settings = _make_settings(tmp_path, agy_bin, warm_pool_size=1)
    pool = WarmPool(settings)
    await pool.start()
    try:
        initial = pool.status()
        assert initial["warm_hits"] == 0
        assert initial["on_demand_spawns"] == 0
        assert initial["requests_served"] == 0
        assert initial["warm_hit_rate"] is None

        async for _ in pool.acquire_and_run("gemini-helium-low", "warm-1"):
            pass
        async for _ in pool.acquire_and_run("claude-sonnet:4.5", "cold-1"):
            pass

        mixed = pool.status()
        assert mixed["warm_hits"] == 1
        assert mixed["on_demand_spawns"] == 1
        assert mixed["requests_served"] == 2
        assert mixed["warm_hit_rate"] == 50.0

        await _wait_for(lambda: pool.status()["ready_slots"] == 1)
        async for _ in pool.acquire_and_run("gemini-helium-low", "warm-2"):
            pass

        after_third = pool.status()
        assert after_third["warm_hits"] == 2
        assert after_third["on_demand_spawns"] == 1
        assert after_third["requests_served"] == 3
        assert after_third["warm_hit_rate"] == 66.7
    finally:
        await pool.pause_and_stop(timeout=2.0)
