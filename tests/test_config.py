from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from ha_agy_bridge.config import Settings, load_settings


def _make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    params: dict[str, Any] = {
        "data_dir": tmp_path,
        "home_dir": tmp_path / "home",
        "slots_dir": tmp_path / "slots",
        "agy_bin": tmp_path / "agy",
        "api_key": SecretStr(secrets.token_urlsafe(16)),
    }
    params.update(overrides)
    return Settings(**params)


def _write_options(tmp_path: Path, payload: dict[str, Any]) -> Path:
    options_path = tmp_path / "options.json"
    options_path.write_text(json.dumps(payload), encoding="utf-8")
    return options_path


def test_timeout_defaults_and_equal_bounds(tmp_path: Path) -> None:
    defaults = load_settings(options_path=tmp_path / "missing.json", env={"DATA_DIR": str(tmp_path)})
    assert defaults.request_timeout_s == 60.0
    assert defaults.max_request_timeout_s == 300.0

    equal = _make_settings(tmp_path, request_timeout_s=120.0, max_request_timeout_s=120.0)
    assert equal.request_timeout_s == 120.0
    assert equal.max_request_timeout_s == 120.0


def test_load_settings_timeouts_from_json_and_env_override(tmp_path: Path) -> None:
    options_path = _write_options(
        tmp_path,
        {
            "data_dir": str(tmp_path),
            "request_timeout_s": 45,
            "max_request_timeout_s": 180,
        },
    )
    from_json = load_settings(options_path=options_path, env={})
    assert from_json.request_timeout_s == 45.0
    assert from_json.max_request_timeout_s == 180.0

    from_env = load_settings(
        options_path=options_path,
        env={"REQUEST_TIMEOUT_S": "90.5", "MAX_REQUEST_TIMEOUT_S": "240"},
    )
    assert from_env.request_timeout_s == 90.5
    assert from_env.max_request_timeout_s == 240.0


@pytest.mark.parametrize(
    "field",
    ["request_timeout_s", "max_request_timeout_s", "acquire_timeout_s", "drain_timeout_s"],
)
@pytest.mark.parametrize(
    "bad_value",
    [True, False, 0, -1, float("inf"), float("-inf"), float("nan"), "inf", "-inf", "NaN"],
)
def test_settings_rejects_invalid_timeout_values(tmp_path: Path, field: str, bad_value: Any) -> None:
    with pytest.raises(ValidationError):
        _make_settings(tmp_path, **{field: bad_value})


@pytest.mark.parametrize(
    "field",
    ["request_timeout_s", "max_request_timeout_s", "acquire_timeout_s", "drain_timeout_s"],
)
@pytest.mark.parametrize("bad_value", [True, False, 0, -1, "inf", "NaN"])
def test_load_settings_json_rejects_invalid_timeouts(tmp_path: Path, field: str, bad_value: Any) -> None:
    options_path = _write_options(tmp_path, {"data_dir": str(tmp_path), field: bad_value})
    with pytest.raises(ValidationError):
        load_settings(options_path=options_path, env={})


@pytest.mark.parametrize("env_key", ["REQUEST_TIMEOUT_S", "MAX_REQUEST_TIMEOUT_S"])
@pytest.mark.parametrize("bad_value", ["0", "-1", "inf", "-inf", "NaN", "true", "false"])
def test_load_settings_env_rejects_invalid_timeouts(tmp_path: Path, env_key: str, bad_value: str) -> None:
    with pytest.raises(ValueError):
        load_settings(
            options_path=tmp_path / "missing.json",
            env={"DATA_DIR": str(tmp_path), env_key: bad_value},
        )


def test_settings_rejects_request_timeout_above_max(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="request_timeout_s must be <= max_request_timeout_s"):
        _make_settings(tmp_path, request_timeout_s=301.0)

    options_path = _write_options(
        tmp_path,
        {"data_dir": str(tmp_path), "request_timeout_s": 120, "max_request_timeout_s": 60},
    )
    with pytest.raises(ValidationError, match="request_timeout_s must be <= max_request_timeout_s"):
        load_settings(options_path=options_path, env={})

    with pytest.raises(ValidationError, match="request_timeout_s must be <= max_request_timeout_s"):
        load_settings(
            options_path=tmp_path / "missing.json",
            env={
                "DATA_DIR": str(tmp_path),
                "REQUEST_TIMEOUT_S": "150",
                "MAX_REQUEST_TIMEOUT_S": "100",
            },
        )
