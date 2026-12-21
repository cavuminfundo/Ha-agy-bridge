from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
from collections import deque
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from .config import (
    Settings,
    build_agy_env,
    clear_dir_contents,
    terminate_process_group,
    validate_model,
)
from .tool_adapter import ImageAttachment

# ponytail: 2 warm slots on default_model + semaphore-bounded on-demand for other models; upgrade-trigger: multi-model concurrent voice traffic

logger = logging.getLogger(__name__)

_RATE_LIMIT_RE = re.compile(r"429|resource_exhausted|rate[_\s-]?limit|quota", re.IGNORECASE)
_STDERR_CAP = 4096
_STDOUT_LINE_LIMIT = 4 * 1024 * 1024


class PoolState(str, Enum):
    RUNNING = "RUNNING"
    DRAINING = "DRAINING"
    STOPPED = "STOPPED"


class PoolDrainingError(RuntimeError):
    pass


class PoolExhaustedError(TimeoutError):
    pass


class AgyProcessError(RuntimeError):
    pass


class AgyRateLimitError(RuntimeError):
    pass


class AgyEvent(BaseModel):
    kind: Literal["delta", "result", "error"]
    text: str = ""
    usage: dict[str, int] = Field(default_factory=dict)
    finish_reason: str | None = None
    error: str | None = None


@dataclass(eq=False)
class _Slot:
    slot_dir: Path
    proc: asyncio.subprocess.Process
    model: str
    is_warm: bool
    stderr_buf: bytearray = field(default_factory=bytearray)
    stderr_task: asyncio.Task[None] | None = None


def _coerce_usage(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    return {
        str(k): v
        for k, v in raw.items()
        if isinstance(v, int) and not isinstance(v, bool)
    }


def _is_rate_limit(text: str) -> bool:
    return bool(text and _RATE_LIMIT_RE.search(text))


def _write_slot_attachments(slot_dir: Path, attachments: Sequence[ImageAttachment]) -> None:
    attach_dir = slot_dir / "attachments"
    if attach_dir.is_symlink():
        raise ValueError("attachments directory must not be a symlink")
    attach_dir.mkdir(mode=0o700, exist_ok=True)
    # Apply chmod explicitly because mkdir mode is masked by the process umask.
    os.chmod(attach_dir, 0o700)
    resolved_dir = attach_dir.resolve()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)

    for att in attachments:
        name = att.filename
        if not name or "/" in name or "\\" in name or ".." in name:
            raise ValueError(f"Invalid attachment filename: {name!r}")
        target = attach_dir / name
        if not target.resolve().is_relative_to(resolved_dir):
            raise ValueError(f"Attachment path escapes slot dir: {name!r}")
        fd = os.open(target, flags, 0o600)
        with os.fdopen(fd, "wb") as fh:
            if hasattr(os, "fchmod"):
                os.fchmod(fh.fileno(), 0o600)
            else:
                os.chmod(target, 0o600)
            fh.write(att.data)


async def _drain_stderr(stream: asyncio.StreamReader | None, buf: bytearray) -> None:
    if stream is None:
        return
    try:
        while True:
            chunk = await stream.read(1024)
            if not chunk:
                break
            remaining = _STDERR_CAP - len(buf)
            if remaining > 0:
                buf.extend(chunk[:remaining])
    except asyncio.CancelledError:
        raise
    except Exception:
        return


class WarmPool:
    def __init__(
        self,
        settings: Settings,
        *,
        init_timeout_s: float = 15.0,
    ) -> None:
        self._settings = settings
        self._init_timeout_s = init_timeout_s
        self._state: PoolState = PoolState.STOPPED
        self._semaphore = asyncio.Semaphore(settings.max_concurrent_requests)
        self._ready_slots: deque[_Slot] = deque()
        self._active_slots: set[_Slot] = set()
        self._replenish_tasks: set[asyncio.Task[None]] = set()
        self._warming_count: int = 0
        self._in_flight: int = 0
        self._drain_event = asyncio.Event()
        self._drain_event.set()
        self._warm_hits: int = 0
        self._on_demand_spawns: int = 0

    async def start(self) -> None:
        self._settings.home_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._settings.slots_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self._settings.slots_dir, 0o700)
        self._state = PoolState.RUNNING
        self._prune_dead_ready()

        needed = max(0, self._settings.warm_pool_size - len(self._ready_slots))
        if needed == 0:
            return
        results = await asyncio.gather(
            *(self._spawn_slot(self._settings.default_model, is_warm=True) for _ in range(needed)),
            return_exceptions=True,
        )
        for item in results:
            if isinstance(item, _Slot):
                if self._state == PoolState.RUNNING:
                    self._ready_slots.append(item)
                else:
                    await self._destroy_slot(item)
            elif isinstance(item, Exception):
                logger.warning("Warm slot pre-warm failed: %s", item)

    async def acquire_and_run(
        self,
        model: str,
        prompt: str,
        timeout: float | None = None,
        *,
        attachments: Sequence[ImageAttachment] | None = None,
    ) -> AsyncIterator[AgyEvent]:
        validated_model = validate_model(model)
        if self._state != PoolState.RUNNING:
            raise PoolDrainingError(f"Pool is {self._state.value}")

        try:
            await asyncio.wait_for(
                self._semaphore.acquire(),
                timeout=self._settings.acquire_timeout_s,
            )
        except TimeoutError as exc:
            raise PoolExhaustedError("Max concurrent requests reached") from exc

        if self._state != PoolState.RUNNING:
            self._semaphore.release()
            raise PoolDrainingError(f"Pool is {self._state.value}")

        self._in_flight += 1
        self._drain_event.clear()
        slot: _Slot | None = None
        effective_timeout = self._settings.request_timeout_s if timeout is None else timeout

        try:
            if validated_model == self._settings.default_model:
                slot = await self._pop_live_warm_slot()
                if slot is not None:
                    self._warm_hits += 1

            if slot is None:
                self._on_demand_spawns += 1
                slot = await self._spawn_slot(validated_model, is_warm=False)

            self._active_slots.add(slot)
            if attachments:
                try:
                    await asyncio.to_thread(_write_slot_attachments, slot.slot_dir, attachments)
                except (OSError, ValueError) as exc:
                    raise AgyProcessError(f"Failed to prepare attachments: {exc}") from exc
            async for event in self._run_turn(slot, prompt, effective_timeout):
                yield event
        finally:
            if slot is not None:
                self._active_slots.discard(slot)
                await self._destroy_slot(slot)
            self._in_flight -= 1
            if self._in_flight == 0:
                self._drain_event.set()
            self._semaphore.release()
            if self._state == PoolState.RUNNING:
                self._schedule_replenish()

    async def pause_and_stop(self, timeout: float | None = None) -> None:
        self._state = PoolState.DRAINING
        pending = list(self._replenish_tasks)
        self._replenish_tasks.clear()
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

        effective_timeout = self._settings.drain_timeout_s if timeout is None else timeout
        if self._in_flight > 0:
            try:
                await asyncio.wait_for(self._drain_event.wait(), timeout=effective_timeout)
            except TimeoutError:
                logger.warning("Drain timeout exceeded with %d in-flight requests", self._in_flight)
                for slot in list(self._active_slots):
                    await self._destroy_slot(slot)
                self._active_slots.clear()

        while self._ready_slots:
            await self._destroy_slot(self._ready_slots.popleft())

        self._state = PoolState.STOPPED

    async def resume(self) -> None:
        await self.start()

    def status(self) -> dict[str, Any]:
        self._prune_dead_ready_sync()
        total = self._warm_hits + self._on_demand_spawns
        return {
            "state": self._state.value,
            "default_model": self._settings.default_model,
            "ready_slots": len(self._ready_slots),
            "busy_slots": len(self._active_slots),
            "in_flight": self._in_flight,
            "warm_hits": self._warm_hits,
            "on_demand_spawns": self._on_demand_spawns,
            "requests_served": total,
            "warm_hit_rate": round((self._warm_hits / total) * 100.0, 1) if total > 0 else None,
            "max_concurrent_requests": self._settings.max_concurrent_requests,
        }

    def _prune_dead_ready_sync(self) -> None:
        alive: deque[_Slot] = deque()
        for slot in self._ready_slots:
            if slot.proc.returncode is None:
                alive.append(slot)
            else:
                clear_dir_contents(slot.slot_dir)
                shutil.rmtree(slot.slot_dir, ignore_errors=True)
        self._ready_slots = alive

    def _prune_dead_ready(self) -> None:
        self._prune_dead_ready_sync()

    async def _pop_live_warm_slot(self) -> _Slot | None:
        while self._ready_slots:
            candidate = self._ready_slots.popleft()
            if candidate.proc.returncode is None:
                return candidate
            await self._destroy_slot(candidate)
        return None

    def _schedule_replenish(self) -> None:
        if self._state != PoolState.RUNNING:
            return
        total = len(self._ready_slots) + self._warming_count
        for _ in range(max(0, self._settings.warm_pool_size - total)):
            task = asyncio.create_task(self._replenish_slot())
            self._replenish_tasks.add(task)
            task.add_done_callback(self._replenish_tasks.discard)

    async def _replenish_slot(self) -> None:
        if self._state != PoolState.RUNNING:
            return
        if len(self._ready_slots) + self._warming_count >= self._settings.warm_pool_size:
            return
        self._warming_count += 1
        slot: _Slot | None = None
        try:
            slot = await self._spawn_slot(self._settings.default_model, is_warm=True)
            if self._state != PoolState.RUNNING or len(self._ready_slots) >= self._settings.warm_pool_size:
                await self._destroy_slot(slot)
                slot = None
                return
            self._ready_slots.append(slot)
            slot = None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Async warm slot replenish failed: %s", exc)
        finally:
            self._warming_count -= 1
            if slot is not None:
                await self._destroy_slot(slot)

    async def _spawn_slot(self, model: str, *, is_warm: bool) -> _Slot:
        validate_model(model)
        self._settings.home_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._settings.slots_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        slot_dir = self._settings.slots_dir / f"slot_{uuid4().hex[:12]}"
        slot_dir.mkdir(parents=True, exist_ok=False, mode=0o700)
        os.chmod(slot_dir, 0o700)

        slot: _Slot | None = None
        try:
            # Never pass --effort because suffixed models (e.g. gemini-helium-low) reject it.
            # Never pass --server because agy 1.6.1 rejects it in non-interactive --print= mode.
            proc = await asyncio.create_subprocess_exec(
                str(self._settings.agy_bin),
                "--print=",
                "--input-format",
                "stream-json",
                "--output-format",
                "stream-json",
                "--model",
                model,
                "--disable-slash-commands",
                "--mode",
                "plan",
                cwd=slot_dir,
                env=build_agy_env(self._settings, slot_dir),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
                limit=_STDOUT_LINE_LIMIT,
            )
            slot = _Slot(slot_dir=slot_dir, proc=proc, model=model, is_warm=is_warm)
            slot.stderr_task = asyncio.create_task(_drain_stderr(proc.stderr, slot.stderr_buf))
            await self._wait_init(slot)
            return slot
        except BaseException:
            if slot is not None:
                await self._destroy_slot(slot)
            else:
                clear_dir_contents(slot_dir)
                shutil.rmtree(slot_dir, ignore_errors=True)
            raise

    async def _wait_init(self, slot: _Slot) -> None:
        if slot.proc.stdout is None:
            raise AgyProcessError("agy stdout pipe unavailable")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._init_timeout_s
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise AgyProcessError("Timed out waiting for agy init handshake")
            raw_line = await asyncio.wait_for(slot.proc.stdout.readline(), timeout=remaining)
            if not raw_line:
                stderr_text = slot.stderr_buf.decode("utf-8", errors="replace").strip()
                if _is_rate_limit(stderr_text):
                    raise AgyRateLimitError(stderr_text)
                raise AgyProcessError(f"agy exited before init handshake: {stderr_text or 'EOF'}")
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                raise AgyProcessError(f"Invalid NDJSON during init: {line[:200]}") from exc
            if isinstance(payload, dict) and payload.get("event") == "init":
                return
            if isinstance(payload, dict) and payload.get("event") == "error":
                msg = str(payload.get("error") or payload.get("message") or "init error")
                if _is_rate_limit(msg):
                    raise AgyRateLimitError(msg)
                raise AgyProcessError(msg)

    async def _run_turn(
        self,
        slot: _Slot,
        prompt: str,
        timeout_s: float,
    ) -> AsyncIterator[AgyEvent]:
        if slot.proc.stdin is None or slot.proc.stdout is None:
            raise AgyProcessError("agy stdio pipes unavailable")

        turn_payload = json.dumps({"event": "user", "message": {"role": "user", "content": prompt}}) + "\n"
        try:
            slot.proc.stdin.write(turn_payload.encode("utf-8"))
            await slot.proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise AgyProcessError("agy stdin closed before turn started") from exc

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError(f"agy turn exceeded {timeout_s}s")
            raw_line = await asyncio.wait_for(slot.proc.stdout.readline(), timeout=remaining)
            if not raw_line:
                stderr_text = slot.stderr_buf.decode("utf-8", errors="replace").strip()
                if _is_rate_limit(stderr_text):
                    raise AgyRateLimitError(stderr_text)
                raise AgyProcessError(f"agy exited before result event: {stderr_text or 'EOF'}")
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                raise AgyProcessError(f"Invalid NDJSON from agy: {line[:200]}") from exc
            if not isinstance(payload, dict):
                continue

            event_type = payload.get("event")
            if event_type == "step_update":
                step = payload.get("step_update")
                if isinstance(step, dict) and step.get("step_type") == "agent_response" and "text_delta" in step:
                    delta = step["text_delta"]
                    if delta:
                        yield AgyEvent(kind="delta", text=str(delta))
            elif event_type == "result":
                result_obj = payload.get("result")
                result_data = result_obj if isinstance(result_obj, dict) else payload
                status = str(result_data.get("status") or "")
                error_msg = result_data.get("error")
                response_text = str(result_data.get("response") or "")
                usage = _coerce_usage(result_data.get("usage"))
                if error_msg or status.lower() in {"error", "failed"}:
                    message = str(error_msg or status or "agy result error")
                    if _is_rate_limit(message):
                        raise AgyRateLimitError(message)
                    yield AgyEvent(
                        kind="error",
                        text=response_text,
                        usage=usage,
                        finish_reason=status or "error",
                        error=message,
                    )
                    return
                yield AgyEvent(
                    kind="result",
                    text=response_text,
                    usage=usage,
                    finish_reason=status or "stop",
                )
                return
            elif event_type == "error":
                message = str(payload.get("error") or payload.get("message") or "agy error")
                if _is_rate_limit(message):
                    raise AgyRateLimitError(message)
                yield AgyEvent(kind="error", error=message, finish_reason="error")
                return

    async def _destroy_slot(self, slot: _Slot) -> None:
        await terminate_process_group(slot.proc)
        if slot.stderr_task is not None:
            slot.stderr_task.cancel()
            await asyncio.gather(slot.stderr_task, return_exceptions=True)
            slot.stderr_task = None
        clear_dir_contents(slot.slot_dir)
        shutil.rmtree(slot.slot_dir, ignore_errors=True)
