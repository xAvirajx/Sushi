"""Non-Admin USER_CONTROL monitor (WH_KEYBOARD_LL/WH_MOUSE_LL + polling fallback)."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import inspect
import logging
import math
import os
import sys
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from sushi.body.safety import SafetyError
from sushi.native_core import (
    classify_ll_keyboard_event as _py_classify_ll_keyboard_event,
)
from sushi.native_core import (
    classify_ll_mouse_event as _py_classify_ll_mouse_event,
)
from sushi.presence.red_modal import (
    KBDLLHOOKSTRUCT,
    LLKHF_INJECTED,
    LLKHF_LOWER_IL_INJECTED,
    LLMHF_INJECTED,
    LLMHF_LOWER_IL_INJECTED,
    MSLLHOOKSTRUCT,
    WH_KEYBOARD_LL,
    WH_MOUSE_LL,
    is_injected_keyboard_event,
    is_injected_mouse_event,
)

if TYPE_CHECKING:
    from sushi.core.memory import MemoryStore

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"
VK_ESCAPE = 0x1B
DEFAULT_POLL_INTERVAL_S = 0.04
DEFAULT_CURSOR_DEADZONE_PX = 15.0
DEFAULT_POST_SYNTHETIC_GRACE_S = 0.08
DOUBLE_ESC_WINDOW_MS = 800.0

WM_QUIT = 0x0012
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MBUTTONDOWN = 0x0207
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN = 0x020B

_PHYSICAL_MOUSE_BUTTON_MSGS = frozenset(
    {WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN, WM_MOUSEWHEEL, WM_XBUTTONDOWN}
)

_HOOKPROC_FACTORY: Any = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
_HOOKPROC_TYPE = _HOOKPROC_FACTORY(
    ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
)

UserControlReason = Literal["escape_key", "cursor_divergence", "keyboard_input", "pwa_takeover"]

__all__ = [
    "DEFAULT_CURSOR_DEADZONE_PX",
    "DEFAULT_POLL_INTERVAL_S",
    "DEFAULT_POST_SYNTHETIC_GRACE_S",
    "DOUBLE_ESC_WINDOW_MS",
    "DoubleEscTracker",
    "GlobalDoubleEscMonitor",
    "KBDLLHOOKSTRUCT",
    "LLKHF_INJECTED",
    "LLKHF_LOWER_IL_INJECTED",
    "LLMHF_INJECTED",
    "LLMHF_LOWER_IL_INJECTED",
    "MSLLHOOKSTRUCT",
    "UserControlEvent",
    "UserControlInterruptError",
    "UserControlMonitor",
    "UserControlReason",
    "WH_KEYBOARD_LL",
    "WH_MOUSE_LL",
    "WM_KEYDOWN",
    "WM_KEYUP",
]


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def _load_native_input_guard() -> Any | None:
    """Return `sushi_native.input_guard` when compiled and not disabled."""
    if os.environ.get("SUSHI_DISABLE_RUST_NATIVE") == "1":
        return None
    try:
        import sushi_native

        return getattr(sushi_native, "input_guard", None)
    except ImportError:
        return None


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


def _configure_hook_apis(u32: Any, k32: Any) -> None:
    """Bind 64-bit argtypes/restypes on real ctypes Win32 DLLs once."""
    if not isinstance(u32, ctypes.CDLL):
        return
    if hasattr(u32, "SetWindowsHookExW"):
        u32.SetWindowsHookExW.argtypes = [
            ctypes.c_int,
            _HOOKPROC_TYPE,
            wintypes.HINSTANCE,
            wintypes.DWORD,
        ]
        u32.SetWindowsHookExW.restype = wintypes.HANDLE
    if hasattr(u32, "UnhookWindowsHookEx"):
        u32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
        u32.UnhookWindowsHookEx.restype = wintypes.BOOL
    if hasattr(u32, "CallNextHookEx"):
        u32.CallNextHookEx.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        u32.CallNextHookEx.restype = ctypes.c_ssize_t
    if hasattr(u32, "GetMessageW"):
        u32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        u32.GetMessageW.restype = ctypes.c_int
    if hasattr(u32, "PeekMessageW"):
        u32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.UINT,
        ]
        u32.PeekMessageW.restype = wintypes.BOOL
    if hasattr(u32, "PostThreadMessageW"):
        u32.PostThreadMessageW.argtypes = [
            wintypes.DWORD,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        u32.PostThreadMessageW.restype = wintypes.BOOL
    if isinstance(k32, ctypes.CDLL):
        if hasattr(k32, "GetCurrentThreadId"):
            k32.GetCurrentThreadId.argtypes = []
            k32.GetCurrentThreadId.restype = wintypes.DWORD
        if hasattr(k32, "GetModuleHandleW"):
            k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            k32.GetModuleHandleW.restype = wintypes.HMODULE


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
    """Active-only physical USER_CONTROL monitor using LL Win32 hooks with polling fallback."""

    def __init__(
        self,
        *,
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
        cursor_deadzone_px: float = DEFAULT_CURSOR_DEADZONE_PX,
        post_synthetic_grace_s: float = DEFAULT_POST_SYNTHETIC_GRACE_S,
        get_cursor_pos_fn: Callable[[], tuple[int, int]] | None = None,
        get_last_input_ms_fn: Callable[[], int] | None = None,
        get_async_key_state_fn: Callable[[int], int] | None = None,
        memory: MemoryStore | None = None,
        on_takeover: Callable[[UserControlEvent], Awaitable[None] | None] | None = None,
        now_fn: Callable[[], datetime] | None = None,
        mono_clock_fn: Callable[[], float] | None = None,
        enable_ll_hooks: bool | None = None,
        win32_user32: Any | None = None,
        win32_kernel32: Any | None = None,
    ) -> None:
        self._poll_interval_s = max(0.005, float(poll_interval_s))
        self._deadzone_px = max(1.0, float(cursor_deadzone_px))
        self._post_synthetic_grace_s = max(0.0, float(post_synthetic_grace_s))
        self._has_injected_poll_fns = any(
            fn is not None
            for fn in (get_cursor_pos_fn, get_last_input_ms_fn, get_async_key_state_fn)
        )
        self._get_cursor_pos = get_cursor_pos_fn or _default_get_cursor_pos
        self._get_last_input_ms = get_last_input_ms_fn or _default_get_last_input_ms
        self._get_async_key_state = get_async_key_state_fn or _default_get_async_key_state
        self._memory = memory
        self._on_takeover = on_takeover
        self._now = now_fn or (lambda: datetime.now(UTC))
        self._mono_clock = mono_clock_fn or time.monotonic

        if enable_ll_hooks is None:
            self._use_ll_hooks = _IS_WIN and not self._has_injected_poll_fns
        else:
            self._use_ll_hooks = bool(enable_ll_hooks)

        self._user32_override = win32_user32
        self._kernel32_override = win32_kernel32

        self._state_lock = threading.Lock()
        self._poll_task: asyncio.Task[None] | None = None
        self._trip_tasks: set[asyncio.Task[None]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._abort_event: asyncio.Event | None = None
        self._triggered_event: UserControlEvent | None = None
        self._expected_cursor: tuple[int, int] = (0, 0)
        self._last_cursor: tuple[int, int] = (0, 0)
        self._baseline_input_ms: int = 0
        self._synthetic_depth: int = 0
        self._post_synthetic_grace_until: float = 0.0
        self._monitoring_active: bool = False
        self._task_id: str = ""

        self._hook_thread: threading.Thread | None = None
        self._hook_thread_id: int = 0
        self._hooks_active: bool = False
        self._kbd_hook_ref: Any = None
        self._mouse_hook_ref: Any = None
        self._native_guard: Any | None = None

    @property
    def is_monitoring(self) -> bool:
        """Return True strictly while active monitoring is running."""
        poll_running = self._poll_task is not None and not self._poll_task.done()
        with self._state_lock:
            return poll_running or self._monitoring_active

    @property
    def triggered_event(self) -> UserControlEvent | None:
        """Return the takeover event captured during the latest/active watch window."""
        with self._state_lock:
            return self._triggered_event

    def set_expected_cursor(self, x: int, y: int) -> None:
        """Update expected cursor coordinates after an intentional Sushi pointer move."""
        ix, iy = int(x), int(y)
        with self._state_lock:
            self._expected_cursor = (ix, iy)
            native_guard = self._native_guard
        if native_guard is not None:
            native_guard.set_expected_cursor(ix, iy)

    @contextmanager
    def suppress_synthetic_input(
        self, *, next_cursor: tuple[int, int] | None = None
    ) -> Iterator[None]:
        """Temporarily suppress polling timestamp/cursor checks during Sushi's own SendInput."""
        with self._state_lock:
            self._synthetic_depth += 1
        try:
            yield
        finally:
            cur_pos = (
                (int(next_cursor[0]), int(next_cursor[1]))
                if next_cursor is not None
                else self._get_cursor_pos()
            )
            baseline_ms = self._get_last_input_ms()
            grace_until = self._mono_clock() + self._post_synthetic_grace_s
            with self._state_lock:
                self._synthetic_depth = max(0, self._synthetic_depth - 1)
                self._expected_cursor = cur_pos
                self._last_cursor = cur_pos
                self._baseline_input_ms = baseline_ms
                self._post_synthetic_grace_until = grace_until
                native_guard = self._native_guard
            if native_guard is not None:
                native_guard.set_expected_cursor(cur_pos[0], cur_pos[1])

    def _record_trip_sync(
        self, reason: UserControlReason, *, delta_px: float = 0.0
    ) -> UserControlEvent | None:
        with self._state_lock:
            if self._triggered_event is not None:
                return None
            event = UserControlEvent(
                reason=reason,
                delta_px=round(delta_px, 2),
                timestamp=self._now().isoformat(),
            )
            self._triggered_event = event
            abort_ev = self._abort_event
            task_id = self._task_id
        if abort_ev is not None:
            abort_ev.set()
        logger.warning(
            "USER_CONTROL_TAKEOVER reason=%s delta_px=%.2f task_id=%s",
            event.reason,
            event.delta_px,
            task_id,
        )
        return event

    async def _finalize_trip(self, event: UserControlEvent) -> None:
        with self._state_lock:
            task_id = self._task_id
        if self._memory is not None:
            self._memory.log_audit(
                "USER_CONTROL_TAKEOVER",
                "user_control",
                {
                    "reason": event.reason,
                    "delta_px": event.delta_px,
                    "task_id": task_id,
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

    async def _trip(self, reason: UserControlReason, *, delta_px: float = 0.0) -> None:
        event = self._record_trip_sync(reason, delta_px=delta_px)
        if event is None:
            return
        await self._finalize_trip(event)

    def _on_loop_hook_trip(self, reason: UserControlReason, delta_px: float) -> None:
        event = self._record_trip_sync(reason, delta_px=delta_px)
        if event is None:
            return
        task = asyncio.create_task(self._finalize_trip(event))
        self._trip_tasks.add(task)
        task.add_done_callback(self._trip_tasks.discard)

    def _schedule_hook_trip(self, reason: UserControlReason, delta_px: float) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(self._on_loop_hook_trip, reason, delta_px)

    def process_ll_keyboard_event(self, *, vk_code: int, flags: int, wparam: int) -> bool:
        """Inspect a WH_KEYBOARD_LL event; strictly ignore injected (`LLKHF_INJECTED`) events."""
        if is_injected_keyboard_event(flags):
            return False
        if wparam not in (WM_KEYDOWN, WM_SYSKEYDOWN):
            return False
        with self._state_lock:
            monitoring_active = self._monitoring_active
            already_triggered = self._triggered_event is not None
        reason_str = _py_classify_ll_keyboard_event(
            int(vk_code),
            int(flags),
            int(wparam),
            monitoring_active,
            already_triggered,
        )
        if reason_str is None:
            return False
        reason: UserControlReason = (
            "escape_key" if reason_str == "escape_key" else "keyboard_input"
        )
        self._schedule_hook_trip(reason, 0.0)
        return True

    def process_ll_mouse_event(self, *, x: int, y: int, flags: int, wparam: int) -> bool:
        """Inspect a WH_MOUSE_LL event; strictly ignore injected (`LLMHF_INJECTED`) events."""
        ix, iy = int(x), int(y)
        if is_injected_mouse_event(flags):
            with self._state_lock:
                self._expected_cursor = (ix, iy)
                self._last_cursor = (ix, iy)
            return False
        with self._state_lock:
            monitoring_active = self._monitoring_active
            already_triggered = self._triggered_event is not None
            exp_x, exp_y = self._expected_cursor
        _upd, tripped, delta_px = _py_classify_ll_mouse_event(
            ix,
            iy,
            int(flags),
            int(wparam),
            exp_x,
            exp_y,
            self._deadzone_px,
            monitoring_active,
            already_triggered,
        )
        if tripped > 0.0:
            self._schedule_hook_trip("cursor_divergence", delta_px)
            return True
        return False

    def _start_ll_hooks(self) -> bool:
        if not self._use_ll_hooks:
            return False
        if self._user32_override is None and self._kernel32_override is None:
            native_mod = _load_native_input_guard()
            if native_mod is not None:
                try:
                    guard = native_mod.NativeInputGuard(
                        deadzone_px=self._deadzone_px,
                        require_extra_info=False,
                    )
                    with self._state_lock:
                        exp_x, exp_y = self._expected_cursor

                    def _on_native_takeover(reason: str, delta_px: float) -> None:
                        typed_reason: UserControlReason = (
                            "escape_key"
                            if reason == "escape_key"
                            else (
                                "cursor_divergence"
                                if reason == "cursor_divergence"
                                else "keyboard_input"
                            )
                        )
                        self._schedule_hook_trip(typed_reason, float(delta_px))

                    if guard.start(_on_native_takeover, expected_x=exp_x, expected_y=exp_y):
                        with self._state_lock:
                            self._native_guard = guard
                            self._hooks_active = True
                            self._hook_thread_id = int(guard.hook_thread_id)
                        return True
                except Exception as exc:
                    logger.debug("user_control.native_guard_fallback err=%s", exc)

        u32 = self._user32_override or (ctypes.windll.user32 if _IS_WIN else None)
        k32 = self._kernel32_override or (ctypes.windll.kernel32 if _IS_WIN else None)
        if u32 is None or k32 is None:
            return False
        _configure_hook_apis(u32, k32)
        if not hasattr(u32, "SetWindowsHookExW") or not hasattr(u32, "GetMessageW"):
            return False

        ready = threading.Event()
        installed_ok = [False]

        def _pump_thread() -> None:
            tid = int(k32.GetCurrentThreadId()) if hasattr(k32, "GetCurrentThreadId") else 0
            with self._state_lock:
                self._hook_thread_id = tid

            hhk_kbd: Any = None
            hhk_mouse: Any = None
            try:
                if hasattr(u32, "PeekMessageW"):
                    init_msg = wintypes.MSG()
                    u32.PeekMessageW(ctypes.byref(init_msg), None, 0, 0, 0)

                hmod = k32.GetModuleHandleW(None) if hasattr(k32, "GetModuleHandleW") else None

                def _kbd_cb(ncode: int, wparam: int, lparam: int) -> int:
                    if ncode >= 0 and lparam:
                        kbd = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                        self.process_ll_keyboard_event(
                            vk_code=int(kbd.vkCode),
                            flags=int(kbd.flags),
                            wparam=int(wparam),
                        )
                    return int(u32.CallNextHookEx(hhk_kbd, ncode, wparam, lparam))

                def _mouse_cb(ncode: int, wparam: int, lparam: int) -> int:
                    if ncode >= 0 and lparam:
                        ms = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                        self.process_ll_mouse_event(
                            x=int(ms.pt.x),
                            y=int(ms.pt.y),
                            flags=int(ms.flags),
                            wparam=int(wparam),
                        )
                    return int(u32.CallNextHookEx(hhk_mouse, ncode, wparam, lparam))

                self._kbd_hook_ref = _HOOKPROC_TYPE(_kbd_cb)
                self._mouse_hook_ref = _HOOKPROC_TYPE(_mouse_cb)
                hhk_kbd = u32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kbd_hook_ref, hmod, 0)
                hhk_mouse = u32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_hook_ref, hmod, 0)
                installed_ok[0] = bool(hhk_kbd and hhk_mouse)
                with self._state_lock:
                    self._hooks_active = installed_ok[0]
                ready.set()

                if not installed_ok[0]:
                    return

                msg = wintypes.MSG()
                while True:
                    with self._state_lock:
                        if not self._monitoring_active:
                            break
                    res = int(u32.GetMessageW(ctypes.byref(msg), None, 0, 0))
                    if res <= 0:
                        break
            except Exception as exc:
                logger.warning("user_control.ll_hook_pump_failed err=%s", exc)
                ready.set()
            finally:
                if hhk_kbd and hasattr(u32, "UnhookWindowsHookEx"):
                    with contextlib.suppress(Exception):
                        u32.UnhookWindowsHookEx(hhk_kbd)
                if hhk_mouse and hasattr(u32, "UnhookWindowsHookEx"):
                    with contextlib.suppress(Exception):
                        u32.UnhookWindowsHookEx(hhk_mouse)
                with self._state_lock:
                    self._hooks_active = False
                    self._hook_thread_id = 0
                self._kbd_hook_ref = None
                self._mouse_hook_ref = None

        thread = threading.Thread(
            target=_pump_thread,
            name="sushi-user-control-hooks",
            daemon=True,
        )
        self._hook_thread = thread
        thread.start()
        ready.wait(timeout=0.5)
        return installed_ok[0]

    def _post_hook_quit(self) -> threading.Thread | None:
        with self._state_lock:
            tid = self._hook_thread_id
            thread = self._hook_thread
            self._hook_thread = None
        if tid:
            u32 = self._user32_override or (ctypes.windll.user32 if _IS_WIN else None)
            if u32 is not None and hasattr(u32, "PostThreadMessageW"):
                with contextlib.suppress(Exception):
                    u32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
        return thread

    async def poll_once(self) -> UserControlEvent | None:
        """Run one polling check (`0x8000` active Esc, cursor, input time) when hooks absent."""
        with self._state_lock:
            if self._triggered_event is not None:
                return self._triggered_event
            hooks_active = self._hooks_active

        if hooks_active:
            return None

        # Only treat Esc as pressed when high bit 0x8000 is set; ignore sticky 0x0001 bit!
        key_state = int(self._get_async_key_state(VK_ESCAPE))
        if key_state & 0x8000:
            await self._trip("escape_key", delta_px=0.0)
            return self.triggered_event

        cur_pos = self._get_cursor_pos()
        cur_input_ms = int(self._get_last_input_ms())
        now_mono = self._mono_clock()

        with self._state_lock:
            if self._synthetic_depth > 0 or now_mono < self._post_synthetic_grace_until:
                self._last_cursor = cur_pos
                self._baseline_input_ms = cur_input_ms
                return None

            cur_x, cur_y = cur_pos
            exp_x, exp_y = self._expected_cursor
            delta_px = math.hypot(cur_x - exp_x, cur_y - exp_y)
            if delta_px > self._deadzone_px:
                trip_reason: UserControlReason | None = "cursor_divergence"
                trip_delta = delta_px
            elif cur_input_ms != self._baseline_input_ms:
                if cur_pos != self._last_cursor:
                    self._last_cursor = cur_pos
                    self._baseline_input_ms = cur_input_ms
                    trip_reason = None
                    trip_delta = 0.0
                else:
                    trip_reason = "keyboard_input"
                    trip_delta = 0.0
            else:
                trip_reason = None
                trip_delta = 0.0

        if trip_reason is not None:
            await self._trip(trip_reason, delta_px=trip_delta)
            return self.triggered_event

        return None

    async def _poll_loop(self) -> None:
        while self.triggered_event is None:
            await self.poll_once()
            if self.triggered_event is not None:
                break
            await asyncio.sleep(self._poll_interval_s)

    def start(
        self,
        *,
        abort_event: asyncio.Event | None = None,
        task_id: str = "",
    ) -> asyncio.Event:
        """Start active-only hook/polling monitoring and return the abort `asyncio.Event`."""
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

        cur_pos = self._get_cursor_pos()
        baseline_ms = self._get_last_input_ms()
        ev = abort_event or asyncio.Event()
        with self._state_lock:
            self._triggered_event = None
            self._task_id = task_id
            self._abort_event = ev
            self._expected_cursor = cur_pos
            self._last_cursor = cur_pos
            self._baseline_input_ms = baseline_ms
            self._post_synthetic_grace_until = 0.0
            self._monitoring_active = True

        hooks_ok = self._start_ll_hooks()
        if not hooks_ok and (self._poll_task is None or self._poll_task.done()):
            self._poll_task = asyncio.create_task(self._poll_loop())
        return ev

    async def stop(self) -> None:
        """Stop hooks and polling immediately and await cleanup so zero tasks/threads leak."""
        with self._state_lock:
            self._monitoring_active = False
            native_guard = self._native_guard
            self._native_guard = None
        if native_guard is not None:
            await asyncio.to_thread(native_guard.stop)
            with self._state_lock:
                self._hooks_active = False
                self._hook_thread_id = 0
        thread = self._post_hook_quit()
        task = self._poll_task
        self._poll_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if thread is not None and thread.is_alive():
            await asyncio.to_thread(thread.join, 0.5)
        if self._trip_tasks:
            pending = list(self._trip_tasks)
            await asyncio.gather(*pending, return_exceptions=True)

    @asynccontextmanager
    async def watch(
        self,
        *,
        abort_event: asyncio.Event | None = None,
        task_id: str = "",
    ) -> AsyncIterator[asyncio.Event]:
        """Async context manager guaranteeing monitoring runs ONLY inside active GUI scope."""
        ev = self.start(abort_event=abort_event, task_id=task_id)
        try:
            yield ev
        finally:
            await self.stop()


class DoubleEscTracker:
    """Tracks physical `VK_ESCAPE` presses within `< 800 ms`, ignoring injected & auto-repeat."""

    def __init__(self, *, window_ms: float = DOUBLE_ESC_WINDOW_MS) -> None:
        self._window_ms = max(50.0, float(window_ms))
        self._lock = threading.Lock()
        self._last_press_ms: float | None = None
        self._is_down: bool = False

    def reset(self) -> None:
        with self._lock:
            self._last_press_ms = None
            self._is_down = False

    def record_key_event(
        self,
        vk_code: int,
        *,
        flags: int,
        wparam: int,
        now_ms: float | None = None,
    ) -> bool:
        """Return True only when two distinct physical `Esc` presses occur within `window_ms`."""
        if flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED):
            return False
        if vk_code != VK_ESCAPE:
            return False
        if wparam in (WM_KEYUP, WM_SYSKEYUP):
            with self._lock:
                self._is_down = False
            return False
        if wparam not in (WM_KEYDOWN, WM_SYSKEYDOWN):
            return False

        ts = float(now_ms) if now_ms is not None else time.monotonic() * 1000.0
        with self._lock:
            if self._is_down:
                return False
            self._is_down = True
            prev = self._last_press_ms
            if prev is not None and (ts - prev) < self._window_ms:
                self._last_press_ms = None
                return True
            self._last_press_ms = ts
            return False


class GlobalDoubleEscMonitor:
    """Global `WH_KEYBOARD_LL` Double-`Esc` (`< 800 ms`) kill-switch monitor."""

    def __init__(
        self,
        *,
        on_double_esc: Callable[[], Any],
        window_ms: float = DOUBLE_ESC_WINDOW_MS,
        use_ll_hooks: bool | None = None,
    ) -> None:
        self._on_double_esc = on_double_esc
        self._tracker = DoubleEscTracker(window_ms=window_ms)
        self._window_ms = max(50.0, float(window_ms))
        self._use_ll_hooks = _IS_WIN if use_ll_hooks is None else bool(use_ll_hooks)
        self._lock = threading.Lock()
        self._active = False
        self._hook_thread: threading.Thread | None = None
        self._hook_thread_id: int = 0
        self._kbd_hook_ref: Any = None
        self._native_guard: Any | None = None

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._active

    def process_ll_keyboard_event(
        self,
        *,
        vk_code: int,
        flags: int,
        wparam: int,
        now_ms: float | None = None,
    ) -> bool:
        """Evaluate a keyboard event; invokes `on_double_esc` immediately on double-Esc."""
        if self._tracker.record_key_event(
            vk_code, flags=flags, wparam=wparam, now_ms=now_ms
        ):
            try:
                self._on_double_esc()
            except Exception as exc:
                logger.warning("user_control.double_esc_callback_failed err=%s", exc)
            return True
        return False

    def start(self) -> bool:
        """Start global `WH_KEYBOARD_LL` listener for Double-`Esc` kill switch."""
        with self._lock:
            if self._active:
                return True
            self._active = True
            self._tracker.reset()

        if not self._use_ll_hooks:
            return True

        native_mod = _load_native_input_guard()
        if native_mod is not None and hasattr(native_mod, "NativeInputGuard"):
            try:
                guard = native_mod.NativeInputGuard(
                    DEFAULT_CURSOR_DEADZONE_PX,
                    True,
                    int(self._window_ms),
                    False,
                )

                def _on_native_trip(reason: str, _delta: float) -> None:
                    if reason == "escape_key":
                        try:
                            self._on_double_esc()
                        except Exception as exc:
                            logger.warning("user_control.double_esc_callback_failed err=%s", exc)
                        with self._lock:
                            still_active = self._active
                        if still_active:
                            with contextlib.suppress(Exception):
                                guard.start(_on_native_trip, 0, 0)

                if guard.start(_on_native_trip, 0, 0):
                    with self._lock:
                        self._native_guard = guard
                    return True
            except Exception as exc:
                logger.debug("user_control.native_double_esc_unavailable err=%s", exc)

        if not _IS_WIN:
            return False

        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        _configure_hook_apis(u32, k32)
        ready = threading.Event()
        ok_box: list[bool] = [False]

        def _pump() -> None:
            tid = int(k32.GetCurrentThreadId()) if hasattr(k32, "GetCurrentThreadId") else 0
            with self._lock:
                self._hook_thread_id = tid
            hhk: Any = None
            try:
                init_msg = wintypes.MSG()
                u32.PeekMessageW(ctypes.byref(init_msg), None, 0, 0, 0)
                hmod = k32.GetModuleHandleW(None)

                def _cb(ncode: int, wparam: int, lparam: int) -> int:
                    if ncode >= 0 and lparam:
                        kbd = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                        self.process_ll_keyboard_event(
                            vk_code=int(kbd.vkCode),
                            flags=int(kbd.flags),
                            wparam=int(wparam),
                        )
                    return int(u32.CallNextHookEx(hhk, ncode, wparam, lparam))

                self._kbd_hook_ref = _HOOKPROC_TYPE(_cb)
                hhk = u32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kbd_hook_ref, hmod, 0)
                ok_box[0] = bool(hhk)
                ready.set()
                if not hhk:
                    return
                msg = wintypes.MSG()
                while self.is_active and int(u32.GetMessageW(ctypes.byref(msg), None, 0, 0)) > 0:
                    pass
            finally:
                if hhk:
                    with contextlib.suppress(Exception):
                        u32.UnhookWindowsHookEx(hhk)
                with self._lock:
                    self._hook_thread_id = 0
                self._kbd_hook_ref = None

        t = threading.Thread(target=_pump, name="sushi-double-esc-hook", daemon=True)
        self._hook_thread = t
        t.start()
        ready.wait(timeout=0.5)
        return ok_box[0]

    def stop(self) -> None:
        """Stop the global Double-`Esc` hook cleanly."""
        with self._lock:
            self._active = False
            guard = self._native_guard
            self._native_guard = None
            tid = self._hook_thread_id
            thread = self._hook_thread
            self._hook_thread = None
        if guard is not None:
            with contextlib.suppress(Exception):
                guard.stop()
        if tid and _IS_WIN:
            with contextlib.suppress(Exception):
                ctypes.windll.user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
        if thread is not None and thread.is_alive():
            thread.join(timeout=0.5)
