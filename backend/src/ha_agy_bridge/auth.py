from __future__ import annotations

import asyncio
import os
import re
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from .config import MODEL_PATTERN, Settings, build_agy_env, clear_dir_contents, terminate_process_group

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_URL_RE = re.compile(r"https://[^\s\"'<>]+")
_MULTI_SPACE_RE = re.compile(r"(?:\t|\s{2,})")


class AuthStatus(BaseModel):
    authenticated: bool
    detail: str = ""
    raw: str = ""


class ModelInfo(BaseModel):
    id: str
    display_name: str


class LoginSession(BaseModel):
    active: bool
    auth_url: str | None = None
    state: str
    error: str | None = None


class AuthManager:
    def __init__(self, settings: Settings, *, models_ttl_s: float = 300.0) -> None:
        self._settings = settings
        self._models_ttl_s = models_ttl_s
        self._tmp_dir: Path = settings.data_dir / "auth_tmp"
        self._models_cache: list[ModelInfo] | None = None
        self._models_cached_at: float = 0.0
        self._login_proc: asyncio.subprocess.Process | None = None
        self._login_timeout_task: asyncio.Task[None] | None = None
        self._session = LoginSession(active=False, auth_url=None, state="idle")

    def _ensure_dirs(self) -> None:
        self._settings.home_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._tmp_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self._tmp_dir, 0o700)

    async def _run_cli(self, *args: str, timeout_s: float = 15.0) -> tuple[int, str, str]:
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

    async def get_status(self) -> AuthStatus:
        rc, out, err = await self._run_cli("login", "--status", timeout_s=10.0)
        raw = (out or err).strip()
        if rc == 0:
            return AuthStatus(authenticated=True, detail="Authenticated", raw=raw)
        return AuthStatus(authenticated=False, detail=raw or "Not authenticated", raw=raw)

    async def get_models(self, force_refresh: bool = False) -> list[ModelInfo]:
        now = time.monotonic()
        if not force_refresh and self._models_cache is not None and (now - self._models_cached_at) < self._models_ttl_s:
            return list(self._models_cache)

        rc, out, _ = await self._run_cli("models", timeout_s=15.0)
        if rc != 0:
            return list(self._models_cache) if self._models_cache is not None else []

        parsed: list[ModelInfo] = []
        for raw_line in out.splitlines():
            line = _ANSI_RE.sub("", raw_line).strip()
            if not line or line.startswith("-"):
                continue
            parts = _MULTI_SPACE_RE.split(line, maxsplit=1)
            model_id = parts[0].strip()
            if not MODEL_PATTERN.fullmatch(model_id):
                continue
            display_name = parts[1].strip() if len(parts) > 1 and parts[1].strip() else model_id
            parsed.append(ModelInfo(id=model_id, display_name=display_name))

        self._models_cache = parsed
        self._models_cached_at = now
        return list(parsed)

    async def get_usage(self) -> dict[str, Any]:
        rc, out, err = await self._run_cli("usage", timeout_s=15.0)
        combined = "\n".join(part for part in (out.strip(), err.strip()) if part)
        return {"raw": combined, "ok": rc == 0}

    async def start_login(self, timeout_s: float = 300.0) -> LoginSession:
        await self.cancel_login()
        self._ensure_dirs()
        try:
            proc = await asyncio.create_subprocess_exec(
                str(self._settings.agy_bin),
                "login",
                "--no-browser",
                cwd=self._tmp_dir,
                env=build_agy_env(self._settings, self._tmp_dir),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            self._session = LoginSession(active=False, auth_url=None, state="error", error=str(exc))
            return self._session

        self._login_proc = proc
        auth_url = await self._read_auth_url(proc, min(timeout_s, 15.0))
        if auth_url is None:
            await self.cancel_login()
            self._session = LoginSession(
                active=False,
                auth_url=None,
                state="error",
                error="Failed to obtain OAuth URL from agy login --no-browser",
            )
            return self._session

        self._session = LoginSession(active=True, auth_url=auth_url, state="awaiting_code")
        self._login_timeout_task = asyncio.create_task(self._expire_login(timeout_s))
        return self._session

    async def submit_login_code(self, code: str) -> AuthStatus:
        cleaned = code.strip()
        proc = self._login_proc
        if proc is None or proc.stdin is None or not cleaned:
            return AuthStatus(authenticated=False, detail="No active login session or empty code")
        try:
            proc.stdin.write((cleaned + "\n").encode("utf-8"))
            await proc.stdin.drain()
            await asyncio.wait_for(proc.wait(), timeout=30.0)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        finally:
            await self.cancel_login()
        return await self.get_status()

    async def cancel_login(self) -> None:
        timeout_task = self._login_timeout_task
        self._login_timeout_task = None
        if timeout_task is not None and timeout_task is not asyncio.current_task():
            timeout_task.cancel()
            await asyncio.gather(timeout_task, return_exceptions=True)

        proc = self._login_proc
        self._login_proc = None
        await terminate_process_group(proc)
        clear_dir_contents(self._tmp_dir)
        self._session = LoginSession(active=False, auth_url=None, state="idle")

    async def logout(self) -> AuthStatus:
        await self.cancel_login()
        await self._run_cli("logout", timeout_s=15.0)
        return await self.get_status()

    async def _read_auth_url(self, proc: asyncio.subprocess.Process, wait_s: float) -> str | None:
        if proc.stdout is None:
            return None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_s
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            try:
                raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=remaining)
            except TimeoutError:
                return None
            if not raw_line:
                return None
            clean_line = _ANSI_RE.sub("", raw_line.decode("utf-8", errors="replace"))
            match = _URL_RE.search(clean_line)
            if match:
                return match.group(0).rstrip(".,;:")

    async def _expire_login(self, timeout_s: float) -> None:
        try:
            await asyncio.sleep(timeout_s)
            await self.cancel_login()
        except asyncio.CancelledError:
            raise
