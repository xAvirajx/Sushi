"""On-demand ephemeral webcam gesture supervisor (0 MB idle, 180s auto-shutoff, zero torch)."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import logging
import os
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from enum import StrEnum
from typing import Any, Protocol

from sushi.body.safety import ExecutionRequest, SafetyGate
from sushi.body.vision_grounding import _SENSITIVE_WINDOW_RE
from sushi.body.watchdog import kill_proc_tree
from sushi.core.config import SushiConfig
from sushi.core.redaction import redact_secrets, scrub_child_env
from sushi.voice.audio_bus import BargeInEvent

logger = logging.getLogger(__name__)

MAX_GESTURE_IDLE_S = 180.0
MIN_GESTURE_FPS = 8.0
MAX_GESTURE_FPS = 10.0
DEFAULT_SCROLL_DEBOUNCE_S = 0.4


class GestureType(StrEnum):
    """Canonical gesture actions emitted by the ephemeral worker."""

    STOP = "stop"
    SCROLL_UP = "scroll_up"
    SCROLL_DOWN = "scroll_down"


class GestureError(RuntimeError):
    """Base error for webcam gesture supervision."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"[{code}] {message}")


class GestureDependencyMissingError(GestureError):
    """Raised when optional `[gestures]` (`opencv-python-headless`) is not installed."""

    def __init__(self, message: str) -> None:
        super().__init__("GESTURE_DEPENDENCY_MISSING", message)


class GestureCameraUnavailableError(GestureError):
    """Raised when the requested webcam cannot be opened."""

    def __init__(self, message: str) -> None:
        super().__init__("GESTURE_CAMERA_UNAVAILABLE", message)


class GestureTimeoutShutoffError(GestureError):
    """Raised when a gesture session is forcibly closed past its 180s budget."""

    def __init__(self, message: str) -> None:
        super().__init__("GESTURE_TIMEOUT_SHUTOFF", message)


class GestureProtocol(Protocol):
    """Lifecycle contract for on-demand webcam gesture controllers."""

    @property
    def is_active(self) -> bool: ...

    async def start(self, timeout_s: float = MAX_GESTURE_IDLE_S) -> None: ...

    async def stop(self) -> None: ...


SpawnWorkerFn = Callable[
    [list[str], Mapping[str, str]],
    Awaitable[asyncio.subprocess.Process] | asyncio.subprocess.Process,
]


def _default_has_cv2() -> bool:
    return importlib.util.find_spec("cv2") is not None


def _default_foreground_title() -> str:
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        u32 = ctypes.windll.user32
        u32.GetForegroundWindow.argtypes = []
        u32.GetForegroundWindow.restype = wintypes.HWND
        u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetWindowTextW.restype = ctypes.c_int
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return ""
        buf = ctypes.create_unicode_buffer(512)
        u32.GetWindowTextW(hwnd, buf, 512)
        return str(buf.value or "")
    except Exception:
        return ""


async def _default_spawn_worker(
    cmd: list[str],
    env: Mapping[str, str],
) -> asyncio.subprocess.Process:
    kwargs: dict[str, Any] = {
        "stdin": asyncio.subprocess.DEVNULL,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "env": dict(env),
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x08000000
    return await asyncio.create_subprocess_exec(*cmd, **kwargs)


class WebcamGestureController:
    """Config-gated ephemeral webcam gesture supervisor with hard 180s auto-shutoff."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        safety_gate: SafetyGate,
        on_barge_in: Callable[[BargeInEvent], Awaitable[None] | None] | None = None,
        on_scroll: Callable[[GestureType], Awaitable[None] | None] | None = None,
        foreground_title_fn: Callable[[], str] | None = None,
        has_cv2_fn: Callable[[], bool] | None = None,
        spawn_worker_fn: SpawnWorkerFn | None = None,
        kill_tree_fn: Callable[[int], Any] | None = None,
        scroll_debounce_s: float = DEFAULT_SCROLL_DEBOUNCE_S,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._config = config
        self._safety_gate = safety_gate
        self._on_barge_in = on_barge_in
        self._on_scroll = on_scroll
        self._foreground_title_fn = foreground_title_fn or _default_foreground_title
        self._has_cv2_fn = has_cv2_fn or _default_has_cv2
        self._spawn_worker_fn = spawn_worker_fn or _default_spawn_worker
        self._kill_tree_fn = kill_tree_fn or kill_proc_tree
        self._scroll_debounce_s = max(0.05, float(scroll_debounce_s))
        self._clock = clock or time.monotonic

        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._timer_task: asyncio.Task[None] | None = None
        self._stop_bg_task: asyncio.Task[None] | None = None
        self._active = False
        self._last_scroll_ts = -1e9
        self._last_activity_ts = 0.0
        self._lifecycle_lock = asyncio.Lock()
        self._stop_lock = asyncio.Lock()

    @property
    def is_active(self) -> bool:
        return self._active

    def _clamped_fps(self) -> float:
        raw = float(self._config.gestures_fps)
        return min(MAX_GESTURE_FPS, max(MIN_GESTURE_FPS, raw))

    def _map_gesture(self, raw_event: Mapping[str, Any]) -> GestureType | None:
        gesture_raw = str(raw_event.get("gesture") or "").strip().upper()
        direction_raw = str(raw_event.get("direction") or "").strip().lower()
        if gesture_raw in {"OPEN_PALM", "STOP", "HALT"} or direction_raw == "stop":
            return GestureType.STOP
        if gesture_raw in {"PINCH", "SCROLL"}:
            if direction_raw == "scroll_up":
                return GestureType.SCROLL_UP
            return GestureType.SCROLL_DOWN
        if gesture_raw == "SCROLL_UP":
            return GestureType.SCROLL_UP
        if gesture_raw == "SCROLL_DOWN":
            return GestureType.SCROLL_DOWN
        return None

    async def _invoke_cb(self, cb: Callable[[Any], Any] | None, arg: Any) -> None:
        if cb is None:
            return
        res = cb(arg)
        if hasattr(res, "__await__"):
            await res

    def _is_scroll_paused(self) -> bool:
        if self._safety_gate.user_control_active:
            return True
        fg_title = self._foreground_title_fn().strip()
        return bool(fg_title and _SENSITIVE_WINDOW_RE.search(fg_title))

    async def handle_worker_event(self, raw_event: Mapping[str, Any]) -> GestureType | None:
        """Process a single JSON event emitted by `gesture_worker.py`."""
        gesture = self._map_gesture(raw_event)
        if gesture is None:
            return None
        now = self._clock()
        self._last_activity_ts = now

        if gesture == GestureType.STOP:
            ev = BargeInEvent(reason="gesture_stop", timestamp=time.time(), flushed_ms=0.0)
            await self._invoke_cb(self._on_barge_in, ev)
            return gesture

        # YELLOW scroll: 400ms debounce + auto-pause on USER_CONTROL or sensitive windows
        if (now - self._last_scroll_ts) < self._scroll_debounce_s:
            return None
        if self._is_scroll_paused():
            logger.info("gestures.scroll_paused_privacy_or_user_control")
            return None

        self._last_scroll_ts = now
        await self._safety_gate.gate_and_execute(
            ExecutionRequest(
                tool_name="scroll",
                tier_level=2,
                args={"direction": gesture.value},
                source="webcam_gestures",
                summary=f"Webcam gesture {gesture.value}",
            ),
            lambda: self._invoke_cb(self._on_scroll, gesture),
            countdown_s=0.0,
        )
        return gesture

    async def _read_stdout_loop(self, proc: asyncio.subprocess.Process) -> None:
        stdout = proc.stdout
        if stdout is None:
            return
        try:
            while self._active:
                raw_line = await stdout.readline()
                if not raw_line:
                    break
                text = raw_line.decode("utf-8", errors="ignore").strip()
                if not text:
                    continue
                try:
                    parsed = json.loads(text)
                except ValueError:
                    continue
                if isinstance(parsed, dict):
                    await self.handle_worker_event(parsed)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("gestures.reader_error err=%s", redact_secrets(str(exc)))
        finally:
            if self._active and (self._stop_bg_task is None or self._stop_bg_task.done()):
                self._stop_bg_task = asyncio.create_task(self.stop())

    async def _drain_stderr_loop(self, proc: asyncio.subprocess.Process) -> None:
        stderr = getattr(proc, "stderr", None)
        if stderr is None:
            return
        total = 0
        tail = ""
        try:
            while self._active and total < 65_536:
                raw_line = await stderr.readline()
                if not raw_line:
                    break
                total += len(raw_line)
                line = raw_line.decode("utf-8", errors="ignore").strip()
                if line:
                    tail = line[:300]
        except asyncio.CancelledError:
            raise
        except Exception:
            return
        if tail:
            logger.debug(
                "gestures.worker_stderr tail=%s", redact_secrets(tail, config=self._config)
            )

    async def _auto_shutoff_loop(self, timeout_s: float) -> None:
        try:
            await asyncio.sleep(timeout_s)
            if self._active:
                logger.info("gestures.auto_shutoff_180s timeout_s=%.2f", timeout_s)
                await self.stop()
        except asyncio.CancelledError:
            return

    async def start(
        self,
        timeout_s: float = MAX_GESTURE_IDLE_S,
        *,
        trigger_source: str = "command",
    ) -> bool:
        """Spawn ephemeral `gesture_worker.py` strictly on explicit voice/command trigger."""
        if not self._config.gestures_enabled:
            raise GestureError(
                "GESTURES_DISABLED",
                "SUSHI_GESTURES_ENABLED is false; webcam gestures are strictly opt-in.",
            )
        if trigger_source not in {"voice", "command"}:
            raise ValueError(
                f"Invalid trigger_source={trigger_source!r}; webcam gestures require explicit "
                "'voice' or 'command' activation."
            )
        if not self._has_cv2_fn():
            raise GestureDependencyMissingError(
                "Optional [gestures] dependency (opencv-python-headless) is not installed."
            )
        async with self._lifecycle_lock:
            if self._active:
                return False

            effective_timeout = min(
                MAX_GESTURE_IDLE_S,
                float(self._config.gestures_max_duration_s),
                max(0.05, float(timeout_s)),
            )
            fps = self._clamped_fps()
            cmd = [
                sys.executable,
                "-m",
                "sushi.addons.gesture_worker",
                "--camera-index",
                str(self._config.gestures_camera_index),
                "--fps",
                f"{fps:.1f}",
                "--max-duration-s",
                f"{effective_timeout:.2f}",
            ]
            env = scrub_child_env(os.environ)
            spawned = self._spawn_worker_fn(cmd, env)
            proc = await spawned if hasattr(spawned, "__await__") else spawned

            self._proc = proc
            self._active = True
            self._last_activity_ts = self._clock()
            self._reader_task = asyncio.create_task(self._read_stdout_loop(proc))
            self._stderr_task = asyncio.create_task(self._drain_stderr_loop(proc))
            self._timer_task = asyncio.create_task(self._auto_shutoff_loop(effective_timeout))
            return True

    async def stop(self) -> None:
        """Deterministically terminate worker subprocess and clear state (0 MB idle)."""
        curr = asyncio.current_task()

        async def _cancel_and_await(attr: str) -> None:
            task = getattr(self, attr)
            setattr(self, attr, None)
            if task is not None and task is not curr:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    if curr is not None and curr.cancelling() > 0:
                        raise
                except Exception as exc:
                    logger.debug(
                        "gestures.task_cleanup_ignored attr=%s err=%s",
                        attr,
                        redact_secrets(str(exc), config=self._config),
                    )

        async with self._stop_lock:
            self._active = False
            try:
                await _cancel_and_await("_timer_task")
                await _cancel_and_await("_reader_task")
                await _cancel_and_await("_stderr_task")
                if self._stop_bg_task is not None and self._stop_bg_task is not curr:
                    if self._stop_bg_task.done():
                        with contextlib.suppress(Exception):
                            self._stop_bg_task.result()
                    self._stop_bg_task = None
            finally:
                proc = self._proc
                self._proc = None
                if proc is not None:
                    pid = getattr(proc, "pid", None)
                    if isinstance(pid, int) and pid > 0:
                        with contextlib.suppress(Exception):
                            await asyncio.to_thread(self._kill_tree_fn, pid)
                    if getattr(proc, "returncode", None) is None:
                        with contextlib.suppress(ProcessLookupError, OSError):
                            proc.terminate()
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(proc.wait(), timeout=2.0)
                        if getattr(proc, "returncode", None) is None:
                            with contextlib.suppress(ProcessLookupError, OSError):
                                proc.kill()
