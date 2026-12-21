from __future__ import annotations

import asyncio
import json
import math
import os
import re
import secrets
import shutil
import signal
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator

ENV_ALLOWLIST = frozenset({"PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR"})
MODEL_PATTERN = re.compile(r"^[a-zA-Z0-9_\-\.:]+$")
DEFAULT_OPTIONS_PATH = Path("/data/options.json")


def validate_model(model: str) -> str:
    if not isinstance(model, str) or not model or model.startswith("-") or not MODEL_PATTERN.fullmatch(model):
        raise ValueError(f"Invalid model name: {model!r}")
    return model


class Settings(BaseModel):
    data_dir: Path
    home_dir: Path
    slots_dir: Path
    agy_bin: Path
    default_model: str = "gemini-helium-low"
    warm_pool_size: int = Field(default=2, ge=0)
    max_concurrent_requests: int = Field(default=4, ge=1)
    max_attachments_per_request: int = Field(default=4, ge=1)
    max_attachment_bytes: int = Field(default=5 * 1024 * 1024, ge=1)
    max_total_attachment_bytes: int = Field(default=12 * 1024 * 1024, ge=1)
    acquire_timeout_s: float = Field(default=10.0, gt=0, allow_inf_nan=False)
    request_timeout_s: float = Field(default=60.0, gt=0, allow_inf_nan=False)
    max_request_timeout_s: float = Field(default=300.0, gt=0, allow_inf_nan=False)
    drain_timeout_s: float = Field(default=15.0, gt=0, allow_inf_nan=False)
    api_port: int = Field(default=8000, ge=1, le=65535)
    ingress_port: int = Field(default=8099, ge=1, le=65535)
    ingress_allowed_ips: tuple[str, ...] = ("172.30.32.2",)
    standalone_mode: bool = False
    update_policy: Literal["manual", "nightly", "on_start"] = "manual"
    api_key: SecretStr
    log_level: str = "INFO"

    @field_validator("default_model")
    @classmethod
    def _check_default_model(cls, value: str) -> str:
        return validate_model(value)

    @field_validator("request_timeout_s", "max_request_timeout_s", "acquire_timeout_s", "drain_timeout_s", mode="before")
    @classmethod
    def _check_timeout(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Timeout value must not be a boolean")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Timeout value must be finite")
        return value

    @model_validator(mode="after")
    def _check_timeout_bounds(self) -> Settings:
        if self.request_timeout_s > self.max_request_timeout_s:
            raise ValueError("request_timeout_s must be <= max_request_timeout_s")
        return self


def _parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    return bool(value)


def _load_or_create_api_key(data_dir: Path) -> str:
    config_dir = data_dir / "config"
    key_path = config_dir / "api_key"
    if key_path.exists():
        existing = key_path.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    config_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    generated = secrets.token_urlsafe(32)
    tmp_path = config_dir / ".api_key.tmp"
    # Create temp file with 0600 before writing so the key is never world-readable.
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(generated)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, key_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return generated


def load_settings(
    options_path: Path = DEFAULT_OPTIONS_PATH,
    env: Mapping[str, str] | None = None,
) -> Settings:
    source_env = os.environ if env is None else env
    raw_options: dict[str, Any] = {}
    options_exists = options_path.exists()
    if options_exists:
        loaded = json.loads(options_path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError(f"Expected JSON object in {options_path}")
        raw_options = loaded

    env_map: dict[str, tuple[str, Any]] = {
        "DATA_DIR": ("data_dir", Path),
        "AGY_BIN": ("agy_bin", Path),
        "DEFAULT_MODEL": ("default_model", str),
        "WARM_POOL_SIZE": ("warm_pool_size", int),
        "MAX_CONCURRENT_REQUESTS": ("max_concurrent_requests", int),
        "AGY_MAX_ATTACHMENTS_PER_REQUEST": ("max_attachments_per_request", int),
        "AGY_MAX_ATTACHMENT_BYTES": ("max_attachment_bytes", int),
        "AGY_MAX_TOTAL_ATTACHMENT_BYTES": ("max_total_attachment_bytes", int),
        "REQUEST_TIMEOUT_S": ("request_timeout_s", float),
        "MAX_REQUEST_TIMEOUT_S": ("max_request_timeout_s", float),
        "API_PORT": ("api_port", int),
        "INGRESS_PORT": ("ingress_port", int),
        "STANDALONE_MODE": ("standalone_mode", _parse_bool),
        "UPDATE_POLICY": ("update_policy", str),
        "API_KEY": ("api_key", str),
        "LOG_LEVEL": ("log_level", str),
    }

    merged: dict[str, Any] = dict(raw_options)
    for env_key, (field_name, caster) in env_map.items():
        if env_key in source_env and source_env[env_key] != "":
            merged[field_name] = caster(source_env[env_key])

    default_data_dir = Path("/data") if options_exists else Path("./data")
    data_dir = Path(merged.get("data_dir", default_data_dir))
    home_dir = Path(merged.get("home_dir", data_dir / "home"))
    slots_dir = Path(merged.get("slots_dir", data_dir / "slots"))

    detected_agy = shutil.which("agy")
    agy_bin = Path(merged.get("agy_bin", detected_agy or "/usr/local/bin/agy"))

    raw_api_key = merged.get("api_key")
    api_key = raw_api_key if isinstance(raw_api_key, str) and raw_api_key else _load_or_create_api_key(data_dir)

    allowed_ips_raw = merged.get("ingress_allowed_ips", ("172.30.32.2",))
    if isinstance(allowed_ips_raw, str):
        allowed_ips = tuple(ip.strip() for ip in allowed_ips_raw.split(",") if ip.strip())
    else:
        allowed_ips = tuple(str(ip) for ip in allowed_ips_raw)

    return Settings(
        data_dir=data_dir,
        home_dir=home_dir,
        slots_dir=slots_dir,
        agy_bin=agy_bin,
        default_model=str(merged.get("default_model", "gemini-helium-low")),
        warm_pool_size=int(merged.get("warm_pool_size", 2)),
        max_concurrent_requests=int(merged.get("max_concurrent_requests", 4)),
        max_attachments_per_request=int(merged.get("max_attachments_per_request", 4)),
        max_attachment_bytes=int(merged.get("max_attachment_bytes", 5 * 1024 * 1024)),
        max_total_attachment_bytes=int(merged.get("max_total_attachment_bytes", 12 * 1024 * 1024)),
        acquire_timeout_s=merged.get("acquire_timeout_s", 10.0),
        request_timeout_s=merged.get("request_timeout_s", 60.0),
        max_request_timeout_s=merged.get("max_request_timeout_s", 300.0),
        drain_timeout_s=merged.get("drain_timeout_s", 15.0),
        api_port=int(merged.get("api_port", 8000)),
        ingress_port=int(merged.get("ingress_port", 8099)),
        ingress_allowed_ips=allowed_ips,
        standalone_mode=_parse_bool(merged.get("standalone_mode", False)),
        update_policy=merged.get("update_policy", "manual"),
        api_key=SecretStr(api_key),
        log_level=str(merged.get("log_level", "INFO")),
    )


def build_agy_env(settings: Settings, tmp_dir: Path) -> dict[str, str]:
    lang = os.environ.get("LANG") or "C.UTF-8"
    env: dict[str, str] = {
        "PATH": os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(settings.home_dir),
        "LANG": lang,
        "LC_ALL": os.environ.get("LC_ALL") or lang,
        "TZ": os.environ.get("TZ") or "UTC",
        "TMPDIR": str(tmp_dir),
    }
    return {k: v for k, v in env.items() if k in ENV_ALLOWLIST}


def clear_dir_contents(path: Path) -> None:
    if not path.exists():
        return
    for entry in path.iterdir():
        if entry.is_symlink() or not entry.is_dir():
            entry.unlink(missing_ok=True)
        else:
            shutil.rmtree(entry, ignore_errors=True)


async def _wait_group_gone(pgid: int, timeout_s: float) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while True:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return True
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(0.05)


async def terminate_process_group(
    proc: asyncio.subprocess.Process | None,
    grace_s: float = 2.0,
) -> None:
    if proc is None or proc.pid is None:
        return
    pgid = proc.pid
    if proc.returncode is None:
        try:
            pgid = os.getpgid(proc.pid)
        except ProcessLookupError:
            pgid = proc.pid
    if pgid <= 0 or pgid == os.getpgrp():
        return

    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return

    # Even if the leader exits immediately, grandchildren in the same pgid may still be alive.
    if proc.returncode is None:
        try:
            await asyncio.wait_for(proc.wait(), timeout=grace_s)
        except TimeoutError:
            pass
    if not await _wait_group_gone(pgid, grace_s if proc.returncode is not None else 0.2):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            return
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except (TimeoutError, ProcessLookupError):
                pass
        await _wait_group_gone(pgid, 1.0)
