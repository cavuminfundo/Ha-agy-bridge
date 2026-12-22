from __future__ import annotations

import asyncio
from collections import deque
import logging
import os
from enum import Enum
from pathlib import Path

from .config import Settings, build_agy_env, clear_dir_contents, terminate_process_group

logger = logging.getLogger(__name__)

_STDERR_MAX_LINES = 10
_STDERR_MAX_LINE_CHARS = 300
_STDERR_SUMMARY_CHARS = 500


def _format_stderr(raw: bytes | str) -> str:
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    collapsed = " | ".join(line.strip() for line in text.splitlines() if line.strip())
    if len(collapsed) > _STDERR_SUMMARY_CHARS:
        return collapsed[: _STDERR_SUMMARY_CHARS - 3] + "..."
    return collapsed


class ServerState(str, Enum):
    STOPPED = "STOPPED"
    RUNNING = "RUNNING"
    DEGRADED = "DEGRADED"


class AgyServerManager:
    def __init__(
        self,
        settings: Settings,
        *,
        startup_timeout_s: float = 25.0,
        health_interval_s: float = 10.0,
        health_timeout_s: float = 8.0,
        backoff_base_s: float = 1.0,
        max_retries: int = 3,
        degraded_retry_interval_s: float = 60.0,
    ) -> None:
        self._settings = settings
        self._startup_timeout_s = startup_timeout_s
        self._health_interval_s = health_interval_s
        self._health_timeout_s = health_timeout_s
        self._backoff_base_s = backoff_base_s
        self._max_retries = max_retries
        self._degraded_retry_interval_s = degraded_retry_interval_s
        self._tmp_dir: Path = settings.data_dir / "server_tmp"
        self._proc: asyncio.subprocess.Process | None = None
        self._watchdog_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._recent_stderr: deque[str] = deque(maxlen=_STDERR_MAX_LINES)
        self._last_status_error: str = ""
        self._state: ServerState = ServerState.STOPPED
        self._stopping: bool = False

    @property
    def state(self) -> ServerState:
        return self._state

    async def _drain_stderr(self, stream: asyncio.StreamReader | None) -> None:
        if stream is None:
            return
        try:
            while True:
                line = await stream.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    if len(text) > _STDERR_MAX_LINE_CHARS:
                        text = text[: _STDERR_MAX_LINE_CHARS - 3] + "..."
                    self._recent_stderr.append(text)
        except asyncio.CancelledError:
            raise
        except Exception:
            return

    async def _stop_stderr_drainer(self) -> None:
        task = self._stderr_task
        self._stderr_task = None
        if task is not None and task is not asyncio.current_task():
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def _recent_stderr_summary(self) -> str:
        summary = " | ".join(self._recent_stderr)
        if len(summary) > _STDERR_SUMMARY_CHARS:
            return summary[: _STDERR_SUMMARY_CHARS - 3] + "..."
        return summary

    async def _run_server_stop(self, timeout_s: float = 5.0) -> None:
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
            await asyncio.wait_for(stop_proc.wait(), timeout=timeout_s)
        except (OSError, TimeoutError):
            await terminate_process_group(stop_proc)

    async def is_healthy(self, *, log_failure: bool = False) -> bool:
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
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
            _, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=self._health_timeout_s)
            if proc.returncode == 0:
                self._last_status_error = ""
                return True
            err_text = _format_stderr(stderr_bytes)
            self._last_status_error = f"rc={proc.returncode}, stderr={err_text}" if err_text else f"rc={proc.returncode}"
            if log_failure:
                logger.warning("agy server status failed (%s)", self._last_status_error)
            else:
                logger.debug("agy server status failed (%s)", self._last_status_error)
            return False
        except TimeoutError:
            await terminate_process_group(proc)
            self._last_status_error = f"timeout after {self._health_timeout_s:.1f}s"
            if log_failure:
                logger.warning("agy server status failed (%s)", self._last_status_error)
            else:
                logger.debug("agy server status failed (%s)", self._last_status_error)
            return False
        except OSError as exc:
            await terminate_process_group(proc)
            self._last_status_error = str(exc)
            if log_failure:
                logger.warning("agy server status failed (%s)", self._last_status_error)
            else:
                logger.debug("agy server status failed (%s)", self._last_status_error)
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
        await self._stop_stderr_drainer()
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

        await self._run_server_stop(timeout_s=5.0)
        await terminate_process_group(self._proc)
        self._proc = None
        await self._stop_stderr_drainer()
        clear_dir_contents(self._tmp_dir)
        self._state = ServerState.STOPPED

    def _ensure_dirs(self) -> None:
        self._settings.home_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._tmp_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self._tmp_dir, 0o700)

    def _ensure_watchdog(self) -> None:
        if self._watchdog_task is None or self._watchdog_task.done():
            self._watchdog_task = asyncio.create_task(self._watchdog_loop())

    async def _launch_and_wait(self, *, clean_stop: bool = False) -> bool:
        if clean_stop:
            await self._run_server_stop(timeout_s=3.0)
        if self._proc is not None:
            await terminate_process_group(self._proc)
            self._proc = None
        await self._stop_stderr_drainer()
        if clean_stop:
            clear_dir_contents(self._tmp_dir)
        self._recent_stderr.clear()
        try:
            self._proc = await asyncio.create_subprocess_exec(
                str(self._settings.agy_bin),
                "server",
                "run",
                cwd=self._tmp_dir,
                env=build_agy_env(self._settings, self._tmp_dir),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as exc:
            logger.warning("Failed to launch agy server: %s", exc)
            return False

        self._stderr_task = asyncio.create_task(self._drain_stderr(self._proc.stderr))

        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._startup_timeout_s
        while loop.time() < deadline:
            if self._stopping:
                return False
            if self._proc.returncode is not None:
                try:
                    await asyncio.wait_for(self._stderr_task, timeout=0.5)
                except asyncio.CancelledError:
                    current = asyncio.current_task()
                    if current is not None and current.cancelling() > 0:
                        raise
                except (TimeoutError, Exception):
                    pass
                logger.warning(
                    "agy server exited during startup (rc=%s, stderr=%s)",
                    self._proc.returncode,
                    self._recent_stderr_summary() or "<empty>",
                )
                return False
            if await self.is_healthy(log_failure=False):
                return True
            await asyncio.sleep(0.2)

        logger.warning(
            "agy server failed to become healthy within %.1fs (status=%s, stderr=%s)",
            self._startup_timeout_s,
            self._last_status_error or "unknown",
            self._recent_stderr_summary() or "<empty>",
        )
        await terminate_process_group(self._proc)
        self._proc = None
        await self._stop_stderr_drainer()
        return False

    async def _watchdog_loop(self) -> None:
        try:
            while not self._stopping:
                if self._state == ServerState.DEGRADED:
                    await asyncio.sleep(self._degraded_retry_interval_s)
                    if self._stopping:
                        break
                    if await self.is_healthy(log_failure=False) or await self._launch_and_wait(clean_stop=True):
                        self._state = ServerState.RUNNING
                        logger.info("agy server recovered from DEGRADED state")
                    else:
                        logger.warning(
                            "agy server still DEGRADED; next recovery attempt in %.0fs (status=%s, stderr=%s)",
                            self._degraded_retry_interval_s,
                            self._last_status_error or "unknown",
                            self._recent_stderr_summary() or "<empty>",
                        )
                    continue

                await asyncio.sleep(self._health_interval_s)
                if self._stopping:
                    break
                if await self.is_healthy(log_failure=True):
                    self._state = ServerState.RUNNING
                    continue

                # Guard against a single transient status hiccup while the managed process is still alive.
                if self._proc is not None and self._proc.returncode is None:
                    await asyncio.sleep(min(1.0, self._backoff_base_s))
                    if self._stopping:
                        break
                    if await self.is_healthy(log_failure=False):
                        logger.info("agy server health check recovered on immediate re-check")
                        continue

                details: list[str] = []
                if self._last_status_error:
                    details.append(f"status={self._last_status_error}")
                if self._proc is not None and self._proc.returncode is not None:
                    details.append(f"proc_rc={self._proc.returncode}")
                stderr_summary = self._recent_stderr_summary()
                if stderr_summary:
                    details.append(f"stderr={stderr_summary}")
                detail_str = ", ".join(details) if details else "unknown"

                recovered = False
                for attempt in range(1, self._max_retries + 1):
                    if self._stopping:
                        return
                    delay = self._backoff_base_s * (2 ** (attempt - 1))
                    logger.warning(
                        "agy server unhealthy (%s); restart attempt %d/%d in %.1fs",
                        detail_str,
                        attempt,
                        self._max_retries,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    if self._stopping:
                        return
                    if await self._launch_and_wait(clean_stop=True):
                        self._state = ServerState.RUNNING
                        recovered = True
                        break

                if not recovered and not self._stopping:
                    self._state = ServerState.DEGRADED
                    logger.error(
                        "agy server entered DEGRADED state after %d failed restarts; will retry every %.0fs",
                        self._max_retries,
                        self._degraded_retry_interval_s,
                    )
        except asyncio.CancelledError:
            raise
