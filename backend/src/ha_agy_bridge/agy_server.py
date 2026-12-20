from __future__ import annotations

import asyncio
import logging
import os
from enum import Enum
from pathlib import Path

from .config import Settings, build_agy_env, clear_dir_contents, terminate_process_group

logger = logging.getLogger(__name__)


class ServerState(str, Enum):
    STOPPED = "STOPPED"
    RUNNING = "RUNNING"
    DEGRADED = "DEGRADED"


class AgyServerManager:
    def __init__(
        self,
        settings: Settings,
        *,
        startup_timeout_s: float = 10.0,
        health_interval_s: float = 10.0,
        backoff_base_s: float = 1.0,
        max_retries: int = 3,
    ) -> None:
        self._settings = settings
        self._startup_timeout_s = startup_timeout_s
        self._health_interval_s = health_interval_s
        self._backoff_base_s = backoff_base_s
        self._max_retries = max_retries
        self._tmp_dir: Path = settings.data_dir / "server_tmp"
        self._proc: asyncio.subprocess.Process | None = None
        self._watchdog_task: asyncio.Task[None] | None = None
        self._state: ServerState = ServerState.STOPPED
        self._stopping: bool = False

    @property
    def state(self) -> ServerState:
        return self._state

    async def is_healthy(self) -> bool:
        self._ensure_dirs()
        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                str(self._settings.agy_bin),
                "server",
                "status",
                cwd=self._tmp_dir,
                env=build_agy_env(self._settings, self._tmp_dir),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
            rc = await asyncio.wait_for(proc.wait(), timeout=5.0)
            return rc == 0
        except (OSError, TimeoutError):
            await terminate_process_group(proc)
            return False

    async def start(self) -> bool:
        self._stopping = False
        self._ensure_dirs()
        if await self.is_healthy():
            self._state = ServerState.RUNNING
            self._ensure_watchdog()
            return True

        started = await self._launch_and_wait()
        if started:
            self._state = ServerState.RUNNING
            self._ensure_watchdog()
            return True

        await terminate_process_group(self._proc)
        self._proc = None
        self._state = ServerState.DEGRADED
        return False

    async def stop(self) -> None:
        self._stopping = True
        watchdog = self._watchdog_task
        self._watchdog_task = None
        # Wait for the watchdog to exit before stopping the daemon to avoid concurrent restarts.
        if watchdog is not None and watchdog is not asyncio.current_task():
            watchdog.cancel()
            await asyncio.gather(watchdog, return_exceptions=True)

        stop_proc: asyncio.subprocess.Process | None = None
        try:
            self._ensure_dirs()
            stop_proc = await asyncio.create_subprocess_exec(
                str(self._settings.agy_bin),
                "server",
                "stop",
                cwd=self._tmp_dir,
                env=build_agy_env(self._settings, self._tmp_dir),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
            await asyncio.wait_for(stop_proc.wait(), timeout=5.0)
        except (OSError, TimeoutError):
            await terminate_process_group(stop_proc)

        await terminate_process_group(self._proc)
        self._proc = None
        clear_dir_contents(self._tmp_dir)
        self._state = ServerState.STOPPED

    def _ensure_dirs(self) -> None:
        self._settings.home_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._tmp_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self._tmp_dir, 0o700)

    def _ensure_watchdog(self) -> None:
        if self._watchdog_task is None or self._watchdog_task.done():
            self._watchdog_task = asyncio.create_task(self._watchdog_loop())

    async def _launch_and_wait(self) -> bool:
        if self._proc is not None:
            await terminate_process_group(self._proc)
            self._proc = None
        try:
            self._proc = await asyncio.create_subprocess_exec(
                str(self._settings.agy_bin),
                "server",
                "run",
                cwd=self._tmp_dir,
                env=build_agy_env(self._settings, self._tmp_dir),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            logger.warning("Failed to launch agy server: %s", exc)
            return False

        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._startup_timeout_s
        while loop.time() < deadline:
            if self._stopping:
                return False
            if self._proc.returncode is not None:
                return False
            if await self.is_healthy():
                return True
            await asyncio.sleep(0.1)
        return False

    async def _watchdog_loop(self) -> None:
        try:
            while not self._stopping:
                await asyncio.sleep(self._health_interval_s)
                if self._stopping:
                    break
                if await self.is_healthy():
                    self._state = ServerState.RUNNING
                    continue

                recovered = False
                for attempt in range(1, self._max_retries + 1):
                    if self._stopping:
                        return
                    delay = self._backoff_base_s * (2 ** (attempt - 1))
                    logger.warning(
                        "agy server unhealthy; restart attempt %d/%d in %.1fs",
                        attempt,
                        self._max_retries,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    if self._stopping:
                        return
                    if await self._launch_and_wait():
                        self._state = ServerState.RUNNING
                        recovered = True
                        break

                if not recovered and not self._stopping:
                    self._state = ServerState.DEGRADED
                    logger.error("agy server entered DEGRADED state after %d failed restarts", self._max_retries)
                    return
        except asyncio.CancelledError:
            raise
