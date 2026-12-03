"""Non-Admin physical USER_CONTROL takeover monitor (active-only 40 ms polling, 0% idle)."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import inspect
import logging
import math
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

from sushi.body.safety import SafetyError

if TYPE_CHECKING:
    from sushi.core.memory import MemoryStore

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"
VK_ESCAPE = 0x1B
DEFAULT_POLL_INTERVAL_S = 0.04
DEFAULT_CURSOR_DEADZONE_PX = 15.0

UserControlReason = Literal["escape_key", "cursor_divergence", "keyboard_input", "pwa_takeover"]


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def _default_get_cursor_pos() -> tuple[int, int]:
    if not _IS_WIN:
        return (0, 0)
    u32 = ctypes.windll.user32
    u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    u32.GetCursorPos.restype = wintypes.BOOL
    pt = wintypes.POINT()
    if not u32.GetCursorPos(ctypes.byref(pt)):
        return (0, 0)
    return (int(pt.x), int(pt.y))


def _default_get_last_input_ms() -> int:
    if not _IS_WIN:
        return 0
    u32 = ctypes.windll.user32
    u32.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
    u32.GetLastInputInfo.restype = wintypes.BOOL
    lii = _LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    if not u32.GetLastInputInfo(ctypes.byref(lii)):
        return 0
    return int(lii.dwTime)


def _default_get_async_key_state(vk: int) -> int:
    if not _IS_WIN:
        return 0
    u32 = ctypes.windll.user32
    u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    u32.GetAsyncKeyState.restype = ctypes.c_short
    return int(u32.GetAsyncKeyState(vk)) & 0xFFFF


@dataclass(frozen=True, slots=True)
class UserControlEvent:
    """Structured telemetry emitted when the human physically reclaims desktop control."""

    reason: UserControlReason
    delta_px: float
    timestamp: str


class UserControlInterruptError(SafetyError):
    """Raised immediately when physical user input interrupts active GUI actuation."""

    def __init__(
        self,
        message: str,
        *,
        event: UserControlEvent | None = None,
    ) -> None:
        self.event = event
        super().__init__("USER_CONTROL_TAKEN", message)


class UserControlMonitor:
    """Active-only 40 ms poll of GetLastInputInfo, GetCursorPos, and active VK_ESCAPE (0x8000)."""

    def __init__(
        self,
        *,
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
        cursor_deadzone_px: float = DEFAULT_CURSOR_DEADZONE_PX,
        get_cursor_pos_fn: Callable[[], tuple[int, int]] | None = None,
        get_last_input_ms_fn: Callable[[], int] | None = None,
        get_async_key_state_fn: Callable[[int], int] | None = None,
        memory: MemoryStore | None = None,
        on_takeover: Callable[[UserControlEvent], Awaitable[None] | None] | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._poll_interval_s = max(0.005, float(poll_interval_s))
        self._deadzone_px = max(1.0, float(cursor_deadzone_px))
        self._get_cursor_pos = get_cursor_pos_fn or _default_get_cursor_pos
        self._get_last_input_ms = get_last_input_ms_fn or _default_get_last_input_ms
        self._get_async_key_state = get_async_key_state_fn or _default_get_async_key_state
        self._memory = memory
        self._on_takeover = on_takeover
        self._now = now_fn or (lambda: datetime.now(UTC))

        self._poll_task: asyncio.Task[None] | None = None
        self._abort_event: asyncio.Event | None = None
        self._triggered_event: UserControlEvent | None = None
        self._expected_cursor: tuple[int, int] = (0, 0)
        self._last_cursor: tuple[int, int] = (0, 0)
        self._baseline_input_ms: int = 0
        self._synthetic_depth: int = 0
        self._task_id: str = ""

    @property
    def is_monitoring(self) -> bool:
        """Return True strictly while active polling task is running."""
        return self._poll_task is not None and not self._poll_task.done()

    @property
    def triggered_event(self) -> UserControlEvent | None:
        """Return the takeover event captured during the latest/active watch window."""
        return self._triggered_event

    def set_expected_cursor(self, x: int, y: int) -> None:
        """Update expected cursor coordinates after an intentional Sushi pointer move."""
        self._expected_cursor = (int(x), int(y))

    @contextmanager
    def suppress_synthetic_input(
        self, *, next_cursor: tuple[int, int] | None = None
    ) -> Iterator[None]:
        """Temporarily suppress input-timestamp/cursor checks during Sushi's own SendInput."""
        self._synthetic_depth += 1
        try:
            yield
        finally:
            self._synthetic_depth = max(0, self._synthetic_depth - 1)
            if next_cursor is not None:
                self._expected_cursor = (int(next_cursor[0]), int(next_cursor[1]))
            else:
                self._expected_cursor = self._get_cursor_pos()
            self._last_cursor = self._expected_cursor
            self._baseline_input_ms = self._get_last_input_ms()

    async def _trip(self, reason: UserControlReason, *, delta_px: float = 0.0) -> None:
        if self._triggered_event is not None:
            return
        event = UserControlEvent(
            reason=reason,
            delta_px=round(delta_px, 2),
            timestamp=self._now().isoformat(),
        )
        self._triggered_event = event
        if self._abort_event is not None:
            self._abort_event.set()
        logger.warning(
            "USER_CONTROL_TAKEOVER reason=%s delta_px=%.2f task_id=%s",
            event.reason,
            event.delta_px,
            self._task_id,
        )
        if self._memory is not None:
            self._memory.log_audit(
                "USER_CONTROL_TAKEOVER",
                "user_control",
                {
                    "reason": event.reason,
                    "delta_px": event.delta_px,
                    "task_id": self._task_id,
                    "timestamp": event.timestamp,
                },
            )
        if self._on_takeover is not None:
            try:
                res = self._on_takeover(event)
                if inspect.isawaitable(res):
                    await res
            except Exception as exc:
                logger.warning("user_control.on_takeover_failed err=%s", exc)

    async def poll_once(self) -> UserControlEvent | None:
        """Run one non-admin Win32 input check (`0x8000` active Esc, cursor delta, input time)."""
        if self._triggered_event is not None:
            return self._triggered_event

        # Only treat Esc as pressed when high bit 0x8000 is set; ignore sticky 0x0001 bit!
        key_state = int(self._get_async_key_state(VK_ESCAPE))
        if key_state & 0x8000:
            await self._trip("escape_key", delta_px=0.0)
            return self._triggered_event

        if self._synthetic_depth == 0:
            cur_pos = self._get_cursor_pos()
            cur_x, cur_y = cur_pos
            exp_x, exp_y = self._expected_cursor
            delta_px = math.hypot(cur_x - exp_x, cur_y - exp_y)
            if delta_px > self._deadzone_px:
                await self._trip("cursor_divergence", delta_px=delta_px)
                return self._triggered_event

            cur_input_ms = int(self._get_last_input_ms())
            if cur_input_ms != self._baseline_input_ms:
                if cur_pos != self._last_cursor:
                    self._last_cursor = cur_pos
                    self._baseline_input_ms = cur_input_ms
                else:
                    await self._trip("keyboard_input", delta_px=0.0)
                    return self._triggered_event

        return None

    async def _poll_loop(self) -> None:
        while self._triggered_event is None:
            await self.poll_once()
            if self._triggered_event is not None:
                break
            await asyncio.sleep(self._poll_interval_s)

    def start(
        self,
        *,
        abort_event: asyncio.Event | None = None,
        task_id: str = "",
    ) -> asyncio.Event:
        """Start active-only polling and return the abort `asyncio.Event`."""
        self._triggered_event = None
        self._task_id = task_id
        self._abort_event = abort_event or asyncio.Event()
        self._expected_cursor = self._get_cursor_pos()
        self._last_cursor = self._expected_cursor
        self._baseline_input_ms = self._get_last_input_ms()
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self._poll_loop())
        return self._abort_event

    async def stop(self) -> None:
        """Stop polling immediately and await cancellation so zero tasks leak."""
        task = self._poll_task
        self._poll_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    @asynccontextmanager
    async def watch(
        self,
        *,
        abort_event: asyncio.Event | None = None,
        task_id: str = "",
    ) -> AsyncIterator[asyncio.Event]:
        """Async context manager guaranteeing polling runs ONLY inside active GUI scope."""
        ev = self.start(abort_event=abort_event, task_id=task_id)
        try:
            yield ev
        finally:
            await self.stop()
