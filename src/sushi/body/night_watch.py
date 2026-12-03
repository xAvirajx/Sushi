"""Overnight Night Watch controller: Session 1 awake state, summary push, and safe lock."""

from __future__ import annotations

import asyncio
import ctypes
import inspect
import logging
import os
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

import httpx

from sushi.body.os_primitives import resolve_safe_executable
from sushi.channels.urgent_alerts import AlertDeliveryError, send_urgent_alert
from sushi.core.config import SushiConfig
from sushi.core.redaction import redact_secrets

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"

ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002
ES_CONTINUOUS = 0x80000000

_HWND_BROADCAST = 0xFFFF
_WM_SYSCOMMAND = 0x0112
_SC_MONITORPOWER = 0xF170
_MONITOR_OFF = 2


class NightWatchError(RuntimeError):
    """Raised when Win32 Night Watch power/lock primitives fail unexpectedly."""


@dataclass(slots=True)
class NightWatchState:
    """Observable lifecycle telemetry for a Night Watch session."""

    job_name: str
    active: bool = False
    started_at: float | None = None
    ended_at: float | None = None
    display_dimmed: bool = False
    sleep_restored: bool = False
    summary_pushed: bool = False
    locked_on_exit: bool = False
    status: str = "pending"
    summary: str = ""
    last_error: str = ""


def _win32_set_thread_execution_state(flags: int) -> int:
    """Invoke kernel32 `SetThreadExecutionState` on Windows (safe no-op on other OSes)."""
    if not _IS_WIN:
        logger.debug("night_watch.exec_state_noop platform=%s flags=%#x", sys.platform, flags)
        return flags
    k32 = ctypes.windll.kernel32
    k32.SetThreadExecutionState.argtypes = [wintypes.DWORD]
    k32.SetThreadExecutionState.restype = wintypes.DWORD
    result = int(k32.SetThreadExecutionState(flags))
    if result == 0:
        raise NightWatchError(f"SetThreadExecutionState({flags:#x}) returned 0.")
    return result


def _win32_turn_display_off() -> bool:
    """Broadcast non-blocking monitor power-off message in interactive Session 1."""
    if not _IS_WIN:
        logger.debug("night_watch.display_off_noop platform=%s", sys.platform)
        return False
    u32 = ctypes.windll.user32
    u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u32.PostMessageW.restype = wintypes.BOOL
    ok = int(
        u32.PostMessageW(
            _HWND_BROADCAST,
            _WM_SYSCOMMAND,
            _SC_MONITORPOWER,
            _MONITOR_OFF,
        )
    )
    if ok == 0:
        logger.warning("night_watch.display_off_failed")
        return False
    return True


def _resolve_rundll32(override: str | None = None) -> str:
    if override:
        return override
    windir = os.environ.get("WINDIR") or os.environ.get("SYSTEMROOT") or r"C:\Windows"
    candidate = os.path.join(windir, "System32", "rundll32.exe")
    if os.path.exists(candidate):
        return candidate
    safe_hit = resolve_safe_executable("rundll32.exe")
    if safe_hit:
        return safe_hit
    return "rundll32.exe"


def _default_lock_workstation_cmd(
    *,
    rundll_exe: str | None = None,
    runner_fn: Callable[..., Any] | None = None,
) -> bool:
    """Lock the Session 1 workstation via `rundll32.exe user32.dll,LockWorkStation`."""
    exe = _resolve_rundll32(rundll_exe)
    cmd = [exe, "user32.dll,LockWorkStation"]
    runner = runner_fn or subprocess.run
    try:
        proc = runner(cmd, shell=False, check=False)
    except OSError as exc:
        logger.warning("night_watch.lock_exec_failed err=%s", exc)
        return False
    rc = getattr(proc, "returncode", 0)
    if rc != 0:
        logger.warning("night_watch.lock_nonzero_exit code=%s", rc)
        return False
    return True


class NightWatchController:
    """Async context manager keeping Session 1 awake and guaranteeing cleanup & lock."""

    def __init__(
        self,
        config: SushiConfig,
        *,
        job_name: str = "Night Watch",
        dim_display: bool = False,
        lock_on_exit: bool | None = None,
        execution_state_fn: Callable[[int], int] | None = None,
        display_off_fn: Callable[[], bool] | None = None,
        lock_fn: Callable[[], bool] | None = None,
        rundll_exe: str | None = None,
        runner_fn: Callable[..., Any] | None = None,
        pwa_emit_fn: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._config = config
        self._dim_display = dim_display
        self.lock_on_exit = (
            bool(config.night_watch_lock_on_exit) if lock_on_exit is None else bool(lock_on_exit)
        )
        self._exec_fn = execution_state_fn or _win32_set_thread_execution_state
        self._display_off_fn = display_off_fn or _win32_turn_display_off
        self._lock_fn = lock_fn
        self._rundll_exe = rundll_exe
        self._runner_fn = runner_fn
        self._pwa_emit_fn = pwa_emit_fn
        self._http_client = http_client
        self._clock = clock or time.time
        self.state = NightWatchState(job_name=job_name)

    def set_summary(self, summary: str) -> None:
        """Record completion summary text (redacted on emit)."""
        self.state.summary = summary.strip()

    async def __aenter__(self) -> NightWatchState:
        self.state.started_at = self._clock()
        self.state.status = "running"
        try:
            self._exec_fn(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            self.state.active = True
            if self._dim_display:
                self.state.display_dimmed = bool(self._display_off_fn())
        except Exception as exc:
            self.state.last_error = redact_secrets(str(exc), config=self._config)
            self._restore_sleep_state()
            raise
        logger.info(
            "night_watch.started job=%s dim_display=%s lock_on_exit=%s",
            self.state.job_name,
            self._dim_display,
            self.lock_on_exit,
        )
        return self.state

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        _tb: Any,
    ) -> bool:
        try:
            if exc_type is None:
                self.state.status = "completed"
            elif issubclass(exc_type, asyncio.CancelledError):
                self.state.status = "cancelled"
                self.state.last_error = "Task cancelled."
            else:
                self.state.status = "failed"
                self.state.last_error = redact_secrets(
                    f"{exc_type.__name__}: {exc}",
                    config=self._config,
                )
        finally:
            self.state.active = False
            self.state.ended_at = self._clock()
            self._restore_sleep_state()
            if self.lock_on_exit:
                self.state.locked_on_exit = self._invoke_lock()
            await self._push_completion_summary()
        return False

    def _restore_sleep_state(self) -> None:
        try:
            self._exec_fn(ES_CONTINUOUS)
            self.state.sleep_restored = True
        except Exception as exc:
            logger.exception("night_watch.restore_sleep_failed err=%s", exc)
            self.state.sleep_restored = False

    def _invoke_lock(self) -> bool:
        try:
            if self._lock_fn is not None:
                return bool(self._lock_fn())
            return _default_lock_workstation_cmd(
                rundll_exe=self._rundll_exe,
                runner_fn=self._runner_fn,
            )
        except Exception as exc:
            logger.exception("night_watch.lock_failed err=%s", exc)
            return False

    async def _push_completion_summary(self) -> None:
        summary_text = self.state.summary or (
            f"Job '{self.state.job_name}' ended with status={self.state.status}."
        )
        if self.state.last_error and self.state.last_error not in summary_text:
            summary_text = f"{summary_text} ({self.state.last_error})"
        safe_summary = redact_secrets(summary_text, config=self._config)
        payload: dict[str, Any] = {
            "type": "night_watch_summary",
            "job_name": self.state.job_name,
            "status": self.state.status,
            "summary": safe_summary,
            "timestamp": self.state.ended_at or self._clock(),
        }
        pushed_any = False
        if self._pwa_emit_fn is not None:
            try:
                res = self._pwa_emit_fn(payload)
                if inspect.isawaitable(res):
                    await res
                pushed_any = True
            except Exception as exc:
                logger.warning("night_watch.pwa_emit_failed err=%s", exc)

        if self._config.ntfy_topic.strip():
            try:
                await send_urgent_alert(
                    self._config,
                    title=f"Night Watch ({self.state.status}): {self.state.job_name}",
                    message=safe_summary,
                    tags="crescent_moon,sushi",
                    client=self._http_client,
                )
                pushed_any = True
            except AlertDeliveryError as exc:
                logger.warning("night_watch.ntfy_failed err=%s", exc)
        self.state.summary_pushed = pushed_any


async def run_night_watch_cli(
    config: SushiConfig,
    *,
    duration_s: float = 0.0,
    job_name: str = "Night Watch",
    dim_display: bool = False,
    lock_on_exit: bool | None = None,
    summary: str = "",
) -> int:
    """Execute a Night Watch guarded sleep/job window from CLI."""
    ctrl = NightWatchController(
        config,
        job_name=job_name,
        dim_display=dim_display,
        lock_on_exit=lock_on_exit,
    )
    async with ctrl:
        if summary:
            ctrl.set_summary(summary)
        if duration_s > 0.0:
            await asyncio.sleep(duration_s)
    return 0
