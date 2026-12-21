from __future__ import annotations

import asyncio
import logging
import os
import re
import stat
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

from .agy_server import AgyServerManager
from .auth import AuthManager
from .config import Settings, build_agy_env, clear_dir_contents, terminate_process_group
from .warm_pool import WarmPool

logger = logging.getLogger(__name__)

RELEASES_URL = "https://antigravity.google/api/releases.json"
_VERSION_RE = re.compile(r"\d+\.\d+(?:\.\d+)*")


class UpdateStatus(BaseModel):
    current_version: str | None
    latest_version: str | None
    update_available: bool
    state: str
    error: str | None = None


class UpdateResult(BaseModel):
    success: bool
    previous_version: str | None
    new_version: str | None
    rolled_back: bool
    error: str | None = None


def _extract_version(raw: str) -> str | None:
    stripped = raw.strip()
    if not stripped:
        return None
    match = _VERSION_RE.search(stripped)
    return match.group(0) if match else stripped


def _is_newer(current: str | None, latest: str | None) -> bool:
    if not latest:
        return False
    if not current:
        return True
    cur_match = _VERSION_RE.fullmatch(current)
    lat_match = _VERSION_RE.fullmatch(latest)
    if cur_match and lat_match:
        cur_parts = tuple(int(p) for p in current.split("."))
        lat_parts = tuple(int(p) for p in latest.split("."))
        return lat_parts > cur_parts
    return latest != current


def _extract_latest_from_json(payload: Any) -> str | None:
    if isinstance(payload, dict):
        latest = payload.get("latest")
        if isinstance(latest, dict) and isinstance(latest.get("cli"), dict):
            return _extract_latest_from_json(latest["cli"])
        for key in ("latest", "version", "tag_name"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return _extract_version(val)
        releases = payload.get("releases")
        if isinstance(releases, list) and releases:
            return _extract_latest_from_json(releases[0])
    elif isinstance(payload, list) and payload:
        return _extract_latest_from_json(payload[0])
    return None


def _atomic_backup(src: Path, bak: Path) -> None:
    tmp = bak.parent / f"{bak.name}.tmp"
    mode = stat.S_IMODE(src.stat().st_mode)
    try:
        with src.open("rb") as src_fh:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
            with os.fdopen(fd, "wb") as dst_fh:
                while chunk := src_fh.read(65536):
                    dst_fh.write(chunk)
                dst_fh.flush()
                os.fsync(dst_fh.fileno())
        os.replace(tmp, bak)
        dir_fd = os.open(bak.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        except OSError:
            pass
        finally:
            os.close(dir_fd)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


class UpdaterManager:
    def __init__(
        self,
        settings: Settings,
        server_mgr: AgyServerManager,
        warm_pool: WarmPool,
        auth_mgr: AuthManager,
        *,
        releases_url: str = RELEASES_URL,
    ) -> None:
        self._settings = settings
        self._server_mgr = server_mgr
        self._warm_pool = warm_pool
        self._auth_mgr = auth_mgr
        self._releases_url = releases_url
        self._tmp_dir: Path = settings.data_dir / "updater_tmp"
        self._lock = asyncio.Lock()
        self._cached_current_version: str | None = None
        self._last_update_status: UpdateStatus | None = None

    def _backup_path(self) -> Path:
        return self._settings.agy_bin.parent / f"{self._settings.agy_bin.name}.bak"

    def _ensure_dirs(self) -> None:
        self._settings.home_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._tmp_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self._tmp_dir, 0o700)

    async def _run_cli(self, *args: str, timeout_s: float) -> tuple[int, str, str]:
        self._ensure_dirs()
        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                str(self._settings.agy_bin),
                *args,
                cwd=self._tmp_dir,
                env=build_agy_env(self._settings, self._tmp_dir),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
            return (
                proc.returncode if proc.returncode is not None else -1,
                stdout.decode("utf-8", errors="replace"),
                stderr.decode("utf-8", errors="replace"),
            )
        except TimeoutError:
            await terminate_process_group(proc)
            return -1, "", f"Command timed out after {timeout_s}s"
        except OSError as exc:
            await terminate_process_group(proc)
            return -1, "", str(exc)
        finally:
            clear_dir_contents(self._tmp_dir)

    def cached_status(self) -> dict[str, Any]:
        current = self._cached_current_version
        latest = self._last_update_status.latest_version if self._last_update_status else None
        return {
            "cli_version": current,
            "cli_latest_version": latest,
            "cli_update_available": _is_newer(current, latest) if (current and latest) else False,
        }

    async def get_current_version(self) -> str | None:
        rc, out, _ = await self._run_cli("--version", timeout_s=10.0)
        if rc != 0:
            return None
        version = _extract_version(out)
        if version is not None:
            self._cached_current_version = version
        return version

    async def check_update(self) -> UpdateStatus:
        current = await self.get_current_version()
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.get(self._releases_url)
                response.raise_for_status()
                latest = _extract_latest_from_json(response.json())
        except Exception as exc:
            return UpdateStatus(
                current_version=current,
                latest_version=None,
                update_available=False,
                state="error",
                error=str(exc),
            )
        available = _is_newer(current, latest)
        status = UpdateStatus(
            current_version=current,
            latest_version=latest,
            update_available=available,
            state="update_available" if available else "up_to_date",
        )
        self._last_update_status = status
        return status

    async def recover_from_backup_if_needed(self) -> bool:
        bak = self._backup_path()
        if not bak.exists():
            return False
        if await self.get_current_version() is not None:
            return False
        os.replace(bak, self._settings.agy_bin)
        self._cached_current_version = None
        return True

    async def perform_update(self) -> UpdateResult:
        async with self._lock:
            previous_version = await self.get_current_version()
            was_authenticated = (await self._auth_mgr.get_status()).authenticated
            bak = self._backup_path()
            backed_up = False
            server_started = False
            new_version: str | None = None

            try:
                await self._auth_mgr.cancel_login()
                await self._warm_pool.pause_and_stop(self._settings.drain_timeout_s)
                await self._server_mgr.stop()
                await asyncio.to_thread(_atomic_backup, self._settings.agy_bin, bak)
                backed_up = True

                rc, _, err = await self._run_cli("update", timeout_s=120.0)
                if rc != 0:
                    raise RuntimeError(err.strip() or f"agy update exited with code {rc}")

                new_version = await self.get_current_version()
                if new_version is None:
                    raise RuntimeError("Updated agy binary failed --version check")

                if was_authenticated:
                    server_started = await self._server_mgr.start()
                    if not server_started:
                        raise RuntimeError("agy server failed to start after update")
                    await self._warm_pool.resume()

                bak.unlink(missing_ok=True)
                self._cached_current_version = new_version
                prev_latest = self._last_update_status.latest_version if self._last_update_status else None
                latest = prev_latest if prev_latest else new_version
                available = _is_newer(new_version, latest) if (new_version and latest) else False
                self._last_update_status = UpdateStatus(
                    current_version=new_version,
                    latest_version=latest,
                    update_available=available,
                    state="update_available" if available else "up_to_date",
                )
                if was_authenticated:
                    try:
                        await self._auth_mgr.get_models(force_refresh=True)
                    except Exception as exc:
                        logger.warning("Post-update model refresh failed: %s", exc)
                return UpdateResult(
                    success=True,
                    previous_version=previous_version,
                    new_version=new_version,
                    rolled_back=False,
                )
            except Exception as exc:
                rolled_back = False
                if server_started:
                    try:
                        await self._server_mgr.stop()
                    except Exception:
                        pass
                if backed_up and bak.exists():
                    os.replace(bak, self._settings.agy_bin)
                    rolled_back = True
                    self._cached_current_version = previous_version
                if was_authenticated:
                    try:
                        await self._server_mgr.start()
                    except Exception:
                        pass
                    try:
                        await self._warm_pool.resume()
                    except Exception:
                        pass
                return UpdateResult(
                    success=False,
                    previous_version=previous_version,
                    new_version=new_version,
                    rolled_back=rolled_back,
                    error=str(exc),
                )
