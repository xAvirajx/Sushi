"""Explicit 4-mode Desktop ActionExecutor, ActionQueue, and fail-closed Rust takeover guard."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import inspect
import logging
import sys
import threading
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from ctypes import wintypes
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sushi.body.modes import (
    ActionExecutionResult,
    BackgroundUnsupportedResult,
    CursorProfile,
    DemoScriptProvider,
    DesktopAction,
    DryRunActionEvent,
    ExecutionMode,
    GuideSession,
    GuideStep,
    OfflineDemoSink,
    ResolvedTarget,
)
from sushi.body.os_primitives import (
    click_mouse_win32,
    double_click_mouse_win32,
    move_mouse_win32,
    paste_text_win32,
    scroll_mouse_win32,
    send_win32_hotkey,
    send_win32_text,
)
from sushi.body.undo_journal import IRREVERSIBLE_ACTION_TYPES, UndoJournal
from sushi.body.user_control import UserControlEvent, UserControlInterruptError
from sushi.safety.app_trust import AppTrustManager, AppTrustPolicy
from sushi.safety.gate import (
    AppTrustBlockedError,
    GuiControlContext,
    SafetyError,
    SafetyGate,
    SafetyTier,
)

if TYPE_CHECKING:
    from sushi.presence.annotation_overlay import AnnotationOverlay
    from sushi.ui.guide_hud import GuideHud
    from sushi.vision.observer import DesktopObservation, DesktopObserver, UiaControlRecord

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"
DEFAULT_TAKEOVER_TOLERANCE_PX = 6.0
DEFAULT_DOUBLE_ESC_WINDOW_MS = 500


class InputGuardUnavailableError(SafetyError):
    """Raised fail-closed when `DRIVE` mode cannot bind the global Rust abort hook."""

    def __init__(self, message: str) -> None:
        super().__init__("INPUT_GUARD_UNAVAILABLE", message)


def compute_interior_centroid(
    bbox: tuple[int, int, int, int],
    *,
    dpi_scale: float = 1.0,
    coords_are_logical: bool = False,
) -> tuple[int, int]:
    """Compute exact interior centroid of `bbox` with optional DPI scaling."""
    left, top, right, bottom = (int(v) for v in bbox)
    if coords_are_logical and dpi_scale > 0.0:
        left = round(left * dpi_scale)
        top = round(top * dpi_scale)
        right = round(right * dpi_scale)
        bottom = round(bottom * dpi_scale)
    if right < left:
        left, right = right, left
    if bottom < top:
        top, bottom = bottom, top
    cx = (left + right) // 2
    cy = (top + bottom) // 2
    if right - left >= 2:
        cx = max(left + 1, min(right - 1, cx))
    if bottom - top >= 2:
        cy = max(top + 1, min(bottom - 1, cy))
    return (cx, cy)


def _default_uia_actions_backend() -> Any:
    import sushi_native

    return sushi_native.uia_actions


def _default_input_guard_factory(
    *,
    deadzone_px: float,
    double_esc_only: bool,
    double_esc_window_ms: int,
    require_extra_info: bool,
) -> Any:
    import sushi_native

    return sushi_native.input_guard.NativeInputGuard(
        deadzone_px=deadzone_px,
        double_esc_only=double_esc_only,
        double_esc_window_ms=double_esc_window_ms,
        require_extra_info=require_extra_info,
    )


def _default_refresh_bbox(
    runtime_id: tuple[int, ...],
    hwnd: int | None,
) -> tuple[int, int, int, int] | None:
    if not runtime_id:
        return None
    try:
        import sushi_native

        res = sushi_native.uia_tree.refresh_element_bbox(list(runtime_id), hwnd, 150)
        if isinstance(res, tuple) and len(res) == 4:
            return (int(res[0]), int(res[1]), int(res[2]), int(res[3]))
    except Exception:
        return None
    return None


def _default_post_window_message(hwnd: int, msg: int, wparam: int, lparam: int) -> bool:
    if not _IS_WIN or hwnd <= 0:
        return False
    u32 = ctypes.windll.user32
    u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u32.PostMessageW.restype = wintypes.BOOL
    return bool(u32.PostMessageW(hwnd, int(msg), int(wparam), int(lparam)))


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


class ActionQueue:
    """Thread-safe + async-friendly pending desktop action queue with atomic flush."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: deque[DesktopAction] = deque()
        self._aborted = False
        self._flushed_count = 0

    def qsize(self) -> int:
        """Return number of pending queued actions."""
        with self._lock:
            return len(self._items)

    @property
    def is_aborted(self) -> bool:
        """Return True when queue has been aborted/flushed."""
        with self._lock:
            return self._aborted

    @property
    def flushed_count(self) -> int:
        """Return total number of actions discarded during flushes."""
        with self._lock:
            return self._flushed_count

    def reset_abort(self) -> None:
        """Clear aborted marker before starting a fresh execution batch."""
        with self._lock:
            self._aborted = False

    def enqueue(self, action: DesktopAction) -> bool:
        """Append a single action unless queue is currently aborted."""
        with self._lock:
            if self._aborted:
                return False
            self._items.append(action)
            return True

    def enqueue_batch(self, actions: Sequence[DesktopAction]) -> int:
        """Append a batch of actions atomically unless queue is aborted."""
        with self._lock:
            if self._aborted:
                return 0
            self._items.extend(actions)
            return len(actions)

    def pop_next(self) -> DesktopAction | None:
        """Pop the next action unless queue is aborted or empty."""
        with self._lock:
            if self._aborted or not self._items:
                return None
            return self._items.popleft()

    def flush(self, *, mark_aborted: bool = True) -> int:
        """Immediately discard all pending actions and optionally mark aborted."""
        with self._lock:
            dropped = len(self._items)
            self._items.clear()
            self._flushed_count += dropped
            if mark_aborted:
                self._aborted = True
            return dropped


class ActionExecutor:
    """Explicit 4-mode + offline DEMO desktop execution engine guarded by SafetyGate v2."""

    def __init__(
        self,
        *,
        safety_gate: SafetyGate,
        observer: DesktopObserver | None = None,
        observe_fn: Callable[[], Awaitable[DesktopObservation] | DesktopObservation] | None = None,
        uia_actions_backend: Any | None = None,
        input_guard_factory: Callable[..., Any] | None = None,
        refresh_bbox_fn: Callable[[tuple[int, ...], int | None], tuple[int, int, int, int] | None]
        | None = None,
        vision_fallback_fn: Callable[
            [DesktopAction, DesktopObservation | None],
            Awaitable[tuple[int, int] | None] | tuple[int, int] | None,
        ]
        | None = None,
        window_msg_fn: Callable[[int, int, int, int], bool] | None = None,
        mouse_move_fn: Callable[..., Any] | None = None,
        mouse_click_fn: Callable[..., Any] | None = None,
        mouse_double_click_fn: Callable[..., Any] | None = None,
        mouse_scroll_fn: Callable[..., Any] | None = None,
        type_text_fn: Callable[..., Any] | None = None,
        hotkey_fn: Callable[..., Any] | None = None,
        overlay: AnnotationOverlay | None = None,
        guide_hud: GuideHud | None = None,
        on_dry_run_event: Callable[[DryRunActionEvent], Awaitable[None] | None] | None = None,
        on_guide_step: Callable[[GuideStep], Awaitable[None] | None] | None = None,
        on_confirmation_prompt: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
        on_takeover: Callable[[UserControlEvent], Awaitable[None] | None] | None = None,
        default_mode: ExecutionMode = ExecutionMode.BACKGROUND,
        cursor_profile: CursorProfile | str = CursorProfile.BALANCED,
        assistive_tolerance_px: float = DEFAULT_TAKEOVER_TOLERANCE_PX,
        double_esc_window_ms: int = DEFAULT_DOUBLE_ESC_WINDOW_MS,
        demo_provider: DemoScriptProvider | None = None,
        undo_journal: UndoJournal | None = None,
        app_trust: AppTrustManager | None = None,
        virtual_pointer_enabled: bool = False,
        cursor_overlay: Any | None = None,
    ) -> None:
        self._gate = safety_gate
        self._observer = observer
        self._observe_fn = observe_fn
        self._uia_backend = uia_actions_backend
        self._guard_factory = input_guard_factory or _default_input_guard_factory
        self._refresh_bbox_fn = refresh_bbox_fn or _default_refresh_bbox
        self._vision_fallback_fn = vision_fallback_fn
        self._window_msg_fn = window_msg_fn or _default_post_window_message
        self._mouse_move_fn = mouse_move_fn or move_mouse_win32
        self._mouse_click_fn = mouse_click_fn or click_mouse_win32
        self._mouse_double_click_fn = mouse_double_click_fn or double_click_mouse_win32
        self._mouse_scroll_fn = mouse_scroll_fn or scroll_mouse_win32
        self._type_text_fn = type_text_fn or send_win32_text
        self._hotkey_fn = hotkey_fn or send_win32_hotkey
        self._overlay = overlay
        self._guide_hud = guide_hud
        self._cursor_overlay = cursor_overlay
        self._on_dry_run_event = on_dry_run_event
        self._on_guide_step = on_guide_step
        self._on_confirmation_prompt = on_confirmation_prompt
        self._on_takeover = on_takeover

        self._mode = ExecutionMode(default_mode)
        self._cursor_profile = CursorProfile.normalize(cursor_profile)
        self._assistive_tolerance_px = max(1.0, float(assistive_tolerance_px))
        self._double_esc_window_ms = max(50, int(double_esc_window_ms))
        self._demo_provider = demo_provider
        self._demo_sink = OfflineDemoSink()
        self._undo_journal: UndoJournal | None = undo_journal
        if app_trust is not None and hasattr(self._gate, "set_app_trust"):
            self._gate.set_app_trust(app_trust)
        self._app_trust: AppTrustManager | None = (
            app_trust if app_trust is not None else getattr(self._gate, "app_trust", None)
        )
        self._virtual_pointer_enabled = bool(virtual_pointer_enabled)
        if self._overlay is not None and hasattr(self._overlay, "set_virtual_pointer_enabled"):
            self._overlay.set_virtual_pointer_enabled(self._virtual_pointer_enabled)

        self._queue = ActionQueue()
        self._guide_session = GuideSession()
        self._guard: Any | None = None
        self._armed = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    @property
    def mode(self) -> ExecutionMode:
        """Current active `ExecutionMode`."""
        return self._mode

    @property
    def armed(self) -> bool:
        """Return True when the executor is armed for its current mode."""
        return self._armed

    @property
    def action_queue(self) -> ActionQueue:
        """Return the active `ActionQueue`."""
        return self._queue

    @property
    def guide_session(self) -> GuideSession:
        """Return the rolling 8-turn `GuideSession`."""
        return self._guide_session

    @property
    def virtual_pointer_enabled(self) -> bool:
        """True when background UIA actions display the secondary virtual pointer overlay."""
        return self._virtual_pointer_enabled

    def set_virtual_pointer_enabled(self, enabled: bool) -> bool:
        """Toggle the optional secondary virtual pointer overlay for background actions."""
        flag = bool(enabled)
        self._virtual_pointer_enabled = flag
        if self._overlay is not None and hasattr(self._overlay, "set_virtual_pointer_enabled"):
            self._overlay.set_virtual_pointer_enabled(flag)
        return flag

    def _show_virtual_pointer_for_target(self, target: ResolvedTarget, action_type: str) -> None:
        if not self._virtual_pointer_enabled or self._overlay is None:
            return
        pt = target.click_point
        if pt is None:
            return
        show_fn = getattr(self._overlay, "show_virtual_pointer", None)
        if not callable(show_fn):
            return
        lbl = target.control_name or action_type
        with contextlib.suppress(Exception):
            show_fn(pt[0], pt[1], label=lbl[:24], normalized=False, ttl_ms=1200)

    @property
    def cursor_profile(self) -> CursorProfile:
        """Return current cursor interpolation speed profile for `DRIVE` mode."""
        return self._cursor_profile

    @property
    def demo_sink(self) -> OfflineDemoSink:
        """Return offline scripted execution recorder."""
        return self._demo_sink

    @property
    def undo_journal(self) -> UndoJournal | None:
        """Return attached `UndoJournal`, if configured."""
        return self._undo_journal

    @undo_journal.setter
    def undo_journal(self, journal: UndoJournal | None) -> None:
        self._undo_journal = journal

    @property
    def app_trust(self) -> AppTrustManager | None:
        """Return attached `AppTrustManager`."""
        if hasattr(self._gate, "app_trust"):
            return self._gate.app_trust
        return self._app_trust

    @app_trust.setter
    def app_trust(self, manager: AppTrustManager | None) -> None:
        self._app_trust = manager
        if hasattr(self._gate, "set_app_trust"):
            self._gate.set_app_trust(manager)

    def set_cursor_profile(self, profile: CursorProfile | str) -> CursorProfile:
        """Update `DRIVE` cursor speed profile (`Deliberate`, `Balanced`, `Fast`)."""
        self._cursor_profile = CursorProfile.normalize(profile)
        return self._cursor_profile

    def set_assistive_tolerance_px(self, tolerance_px: float) -> float:
        """Configure physical mouse takeover deadzone (default `6.0px`)."""
        val = max(1.0, float(tolerance_px))
        self._assistive_tolerance_px = val
        if self._guard is not None and hasattr(self._guard, "set_deadzone_px"):
            self._guard.set_deadzone_px(val)
        return val

    def _reset_abort_flags(self) -> None:
        """Reset Python queue and Rust native abort flags cleanly."""
        self._queue.reset_abort()
        if self._guard is not None and hasattr(self._guard, "reset_trigger"):
            with contextlib.suppress(Exception):
                self._guard.reset_trigger()
        with contextlib.suppress(Exception):
            import sushi_native

            if hasattr(sushi_native, "input_guard") and hasattr(
                sushi_native.input_guard, "reset_global_abort_flag"
            ):
                sushi_native.input_guard.reset_global_abort_flag()

    def attach_guard_for_test(self, guard: Any, *, mode: ExecutionMode | None = None) -> None:
        """Attach an already-initialized or test-mode `NativeInputGuard`."""
        with self._lock:
            self._guard = guard
            if mode is not None:
                self._mode = ExecutionMode(mode)
            self._armed = True
            self._reset_abort_flags()

    def _capture_loop(self) -> None:
        with contextlib.suppress(RuntimeError):
            self._loop = asyncio.get_running_loop()

    def _on_native_takeover_threadsafe(self, reason: str, delta_px: float) -> None:
        if self._guide_hud is not None:
            self._guide_hud.clear()
        if self._cursor_overlay is not None:
            with contextlib.suppress(Exception):
                self._cursor_overlay.hide()
        self._queue.flush(mark_aborted=True)
        mapped_reason = (
            "escape_key"
            if reason == "escape_key"
            else ("cursor_divergence" if reason == "cursor_divergence" else "keyboard_input")
        )
        ev = UserControlEvent(
            reason=mapped_reason,  # type: ignore[arg-type]
            delta_px=round(float(delta_px), 2),
            timestamp=datetime.now(UTC).isoformat(),
        )
        self._gate.record_user_control(ev)
        if self._on_takeover is not None and self._loop is not None and not self._loop.is_closed():
            with contextlib.suppress(RuntimeError):
                self._loop.call_soon_threadsafe(
                    self._schedule_async_callback, self._on_takeover, ev
                )

    def _schedule_async_callback(self, cb: Callable[..., Any], arg: Any) -> None:
        res = cb(arg)
        if inspect.isawaitable(res):
            async def _drain(aw: Awaitable[Any]) -> None:
                await aw

            asyncio.create_task(_drain(res))

    async def _emit(self, cb: Callable[..., Any] | None, arg: Any) -> None:
        if cb is None:
            return
        res = cb(arg)
        if inspect.isawaitable(res):
            await res

    def _is_aborted(self) -> bool:
        if self._queue.is_aborted or self._gate.user_control_active:
            return True
        return bool(self._guard is not None and bool(getattr(self._guard, "abort_flag", False)))

    def _sync_takeover_if_guard_tripped(self) -> None:
        if self._guard is None:
            return
        if not bool(getattr(self._guard, "abort_flag", False)):
            return
        self._queue.flush(mark_aborted=True)
        if not self._gate.user_control_active:
            raw_reason = str(getattr(self._guard, "triggered_reason", None) or "cursor_divergence")
            delta_px = float(getattr(self._guard, "triggered_delta_px", 0.0) or 0.0)
            mapped_reason = (
                "escape_key"
                if raw_reason == "escape_key"
                else (
                    "cursor_divergence"
                    if raw_reason == "cursor_divergence"
                    else "keyboard_input"
                )
            )
            ev = UserControlEvent(
                reason=mapped_reason,  # type: ignore[arg-type]
                delta_px=round(delta_px, 2),
                timestamp=datetime.now(UTC).isoformat(),
            )
            self._gate.record_user_control(ev)

    def trigger_takeover(self, *, reason: str = "manual_abort", delta_px: float = 0.0) -> int:
        """Atomically trip abort, flush Python/Rust queues, and release all 11 modifiers."""
        if self._guide_hud is not None:
            self._guide_hud.clear()
        if self._cursor_overlay is not None:
            with contextlib.suppress(Exception):
                self._cursor_overlay.hide()
        dropped = self._queue.flush(mark_aborted=True)
        if self._guard is not None:
            if hasattr(self._guard, "trigger_abort"):
                dropped += int(self._guard.trigger_abort() or 0)
            elif hasattr(self._guard, "release_all_modifiers"):
                self._guard.release_all_modifiers()
        ev = UserControlEvent(
            reason="escape_key" if reason == "escape_key" else "cursor_divergence",
            delta_px=round(float(delta_px), 2),
            timestamp=datetime.now(UTC).isoformat(),
        )
        self._gate.record_user_control(ev)
        return dropped

    def resume(
        self,
        *,
        mode: ExecutionMode | None = None,
        reason: str = "explicit_resume",
    ) -> bool:
        """Explicitly clear stop / USER_CONTROL latches after an aborted run."""
        was_aborted = self._is_aborted()
        with self._lock:
            if mode is not None:
                self._mode = ExecutionMode(mode)
            self._reset_abort_flags()
        if self._gate.clear_stop_latch(reason=reason):
            was_aborted = True
        return was_aborted

    def arm(
        self,
        mode: ExecutionMode,
        *,
        expected_cursor: tuple[int, int] | None = None,
    ) -> bool:
        """Arm the executor for `mode`. Refuses `DRIVE` fail-closed if hooks fail to bind."""
        self._capture_loop()
        target_mode = ExecutionMode(mode)
        self._reset_abort_flags()
        self._gate.clear_stop_latch(reason=f"arm:{target_mode.value}")

        if target_mode == ExecutionMode.DEMO:
            self._mode = ExecutionMode.DEMO
            self._armed = True
            return True

        cur_x, cur_y = expected_cursor if expected_cursor is not None else _default_get_cursor_pos()
        is_drive = target_mode == ExecutionMode.DRIVE

        if self._guard is None:
            try:
                guard = self._guard_factory(
                    deadzone_px=self._assistive_tolerance_px,
                    double_esc_only=False,
                    double_esc_window_ms=self._double_esc_window_ms,
                    require_extra_info=True,
                )
            except Exception as exc:
                if is_drive:
                    raise InputGuardUnavailableError(
                        f"Refusing to arm DRIVE mode: failed to create NativeInputGuard ({exc})."
                    ) from exc
                self._mode = target_mode
                self._armed = True
                return True
            self._guard = guard

        if not bool(getattr(self._guard, "hooks_alive", lambda: False)()):
            try:
                started = bool(
                    self._guard.start(
                        self._on_native_takeover_threadsafe,
                        expected_x=cur_x,
                        expected_y=cur_y,
                        execution_active=False,
                    )
                )
            except TypeError:
                started = bool(
                    self._guard.start(
                        self._on_native_takeover_threadsafe,
                        expected_x=cur_x,
                        expected_y=cur_y,
                    )
                )
            except Exception as exc:
                self._armed = False
                if is_drive:
                    raise InputGuardUnavailableError(
                        f"Refusing to arm DRIVE mode: Rust hook binding failed ({exc})."
                    ) from exc
                self._mode = target_mode
                self._armed = True
                return True

            alive = bool(getattr(self._guard, "hooks_alive", lambda: started)())
            if is_drive and (not started or not alive):
                self._armed = False
                with contextlib.suppress(Exception):
                    self._guard.stop()
                raise InputGuardUnavailableError(
                    "Refusing to arm DRIVE mode: global Rust WH_KEYBOARD_LL/WH_MOUSE_LL "
                    "hook thread failed to bind."
                )
        else:
            if hasattr(self._guard, "reset_trigger"):
                self._guard.reset_trigger()
            if hasattr(self._guard, "set_expected_cursor"):
                self._guard.set_expected_cursor(cur_x, cur_y)
            if hasattr(self._guard, "set_execution_active"):
                self._guard.set_execution_active(False)

        self._mode = target_mode
        self._armed = True
        return True

    def disarm(self) -> None:
        """Disarm active hooks and flush any remaining queued steps."""
        self._queue.flush(mark_aborted=False)
        guard = self._guard
        self._guard = None
        self._armed = False
        if guard is not None:
            with contextlib.suppress(Exception):
                guard.stop()

    async def _get_observation(self, mode: ExecutionMode) -> DesktopObservation | None:
        if mode == ExecutionMode.DEMO and self._demo_provider is not None:
            return self._demo_provider.observation
        if self._observe_fn is not None:
            res = self._observe_fn()
            if inspect.isawaitable(res):
                return await res
            return res
        if self._observer is not None:
            return await asyncio.to_thread(self._observer.observe)
        return None

    async def _resolve_target(
        self,
        action: DesktopAction,
        obs: DesktopObservation | None,
        *,
        mode: ExecutionMode,
    ) -> ResolvedTarget:
        ctrl: UiaControlRecord | None = None
        if obs is not None and action.target_id is not None:
            ctrl = obs.resolve_element_by_id(action.target_id)
        if obs is not None and ctrl is None and action.automation_id:
            ctrl = next(
                (c for c in obs.controls if c.automation_id == action.automation_id),
                None,
            )

        if obs is not None and ctrl is None and action.label and action.vision_coords is None:
            import re as _re

            low_lbl = action.label.strip().lower()
            norm_lbl = _re.sub(r"[^a-z0-9]+", "", low_lbl)
            ctrl = next(
                (c for c in obs.controls if c.name.strip().lower() == low_lbl),
                None,
            )
            if ctrl is None and norm_lbl:
                ctrl = next(
                    (
                        c
                        for c in obs.controls
                        if _re.sub(r"[^a-z0-9]+", "", c.name.lower()) == norm_lbl
                        or _re.sub(r"[^a-z0-9]+", "", c.automation_id.lower()) == norm_lbl
                    ),
                    None,
                )
            if ctrl is None and norm_lbl:
                ctrl = next(
                    (
                        c
                        for c in obs.controls
                        if norm_lbl in _re.sub(r"[^a-z0-9]+", "", c.name.lower())
                        or (
                            c.automation_id
                            and norm_lbl in _re.sub(r"[^a-z0-9]+", "", c.automation_id.lower())
                        )
                    ),
                    None,
                )

        if ctrl is not None:
            bbox = ctrl.bbox_screen
            if mode != ExecutionMode.DEMO and ctrl.runtime_id:
                fresh = await asyncio.to_thread(
                    self._refresh_bbox_fn, ctrl.runtime_id, ctrl.hwnd
                )
                if fresh is not None and fresh[2] > fresh[0] and fresh[3] > fresh[1]:
                    bbox = fresh
            dpi_scale = obs.window.dpi_scale if obs is not None else 1.0
            centroid = compute_interior_centroid(bbox, dpi_scale=dpi_scale)
            return ResolvedTarget(
                source="uia_id",
                control=ctrl,
                bbox_screen=bbox,
                click_point=centroid,
                dpi_scale=dpi_scale,
                window_title=action.window_title or (obs.window.title if obs is not None else ""),
                process_name=action.process_name
                or (obs.window.process_name if obs is not None else ""),
                control_name=action.control_name or ctrl.name,
                control_type=action.control_type or ctrl.control_type,
                automation_id=action.automation_id or ctrl.automation_id,
                is_password=bool(action.is_password or ctrl.is_password),
                supported_patterns=ctrl.supported_patterns,
            )

        if action.runtime_id or (action.hwnd and action.automation_id):
            dpi_scale = obs.window.dpi_scale if obs is not None else 1.0
            fresh = (
                await asyncio.to_thread(self._refresh_bbox_fn, action.runtime_id, action.hwnd)
                if (mode != ExecutionMode.DEMO and action.runtime_id)
                else None
            )
            pt = compute_interior_centroid(fresh, dpi_scale=dpi_scale) if fresh else None
            return ResolvedTarget(
                source="uia_selector",
                control=None,
                bbox_screen=fresh,
                click_point=pt,
                dpi_scale=dpi_scale,
                window_title=action.window_title or (obs.window.title if obs is not None else ""),
                process_name=action.process_name
                or (obs.window.process_name if obs is not None else ""),
                control_name=action.control_name or action.automation_id,
                control_type=action.control_type,
                automation_id=action.automation_id,
                is_password=action.is_password,
            )

        # Vision coordinate fallback ONLY when UIA resolution is unavailable
        coords = action.vision_coords
        if coords is None and self._vision_fallback_fn is not None:
            fb_res = self._vision_fallback_fn(action, obs)
            coords = await fb_res if inspect.isawaitable(fb_res) else fb_res
        if coords is not None:
            vx, vy = int(coords[0]), int(coords[1])
            pt_hit: dict[str, Any] | None = None
            if self._observer is not None and hasattr(self._observer, "resolve_element_at_point"):
                pt_hit = await asyncio.to_thread(
                    self._observer.resolve_element_at_point,
                    vx,
                    vy,
                    observation=obs,
                )
            if isinstance(pt_hit, dict):
                from sushi.vision.observer import UiaControlRecord

                pt_hwnd = int(pt_hit.get("hwnd") or action.hwnd or 0)
                pt_title = action.window_title or str(pt_hit.get("window_title") or "") or (
                    obs.window.title if obs is not None else ""
                )
                pt_proc = action.process_name or str(pt_hit.get("process_name") or "") or (
                    obs.window.process_name if obs is not None else ""
                )
                pt_cname = (
                    action.control_name
                    or str(pt_hit.get("control_name") or "")
                    or action.label
                )
                pt_ctype = action.control_type or str(pt_hit.get("control_type") or "")
                pt_aid = action.automation_id or str(pt_hit.get("automation_id") or "")
                pt_is_pw = bool(action.is_password or pt_hit.get("is_password", False))
                pt_patterns = tuple(str(p) for p in (pt_hit.get("supported_patterns") or ()))
                pt_rid = tuple(int(v) for v in (pt_hit.get("runtime_id") or ()))
                raw_bbox = pt_hit.get("bbox_screen")
                pt_bbox = (
                    (int(raw_bbox[0]), int(raw_bbox[1]), int(raw_bbox[2]), int(raw_bbox[3]))
                    if isinstance(raw_bbox, (list, tuple))
                    and len(raw_bbox) == 4
                    and int(raw_bbox[2]) > int(raw_bbox[0])
                    and int(raw_bbox[3]) > int(raw_bbox[1])
                    else (vx - 12, vy - 12, vx + 12, vy + 12)
                )
                dpi_scale = obs.window.dpi_scale if obs is not None else 1.0
                hit_ctrl: UiaControlRecord | None = None
                if pt_rid or pt_patterns:
                    hit_ctrl = UiaControlRecord(
                        id=int(action.target_id or 0),
                        hwnd=pt_hwnd,
                        runtime_id=pt_rid,
                        name=pt_cname,
                        control_type=pt_ctype or "Custom",
                        automation_id=pt_aid,
                        class_name=str(pt_hit.get("class_name") or ""),
                        value=None,
                        bbox_screen=pt_bbox,
                        bbox_normalized=(0.0, 0.0, 0.0, 0.0),
                        is_enabled=bool(pt_hit.get("is_enabled", True)),
                        is_offscreen=False,
                        is_password=pt_is_pw,
                        supported_patterns=pt_patterns,
                        has_keyboard_focus=False,
                    )
                return ResolvedTarget(
                    source="uia_selector" if hit_ctrl is not None else "vision_fallback",
                    control=hit_ctrl,
                    bbox_screen=pt_bbox,
                    click_point=(vx, vy),
                    dpi_scale=dpi_scale,
                    window_title=pt_title,
                    process_name=pt_proc,
                    control_name=pt_cname,
                    control_type=pt_ctype,
                    automation_id=pt_aid,
                    is_password=pt_is_pw,
                    supported_patterns=pt_patterns,
                )
            return ResolvedTarget(
                source="vision_fallback",
                control=None,
                bbox_screen=(vx - 12, vy - 12, vx + 12, vy + 12),
                click_point=(vx, vy),
                dpi_scale=obs.window.dpi_scale if obs is not None else 1.0,
                window_title=action.window_title or (obs.window.title if obs is not None else ""),
                process_name=action.process_name
                or (obs.window.process_name if obs is not None else ""),
                control_name=action.control_name or action.label,
                control_type=action.control_type,
                automation_id=action.automation_id,
                is_password=action.is_password,
            )

        return ResolvedTarget(
            source="none",
            control=None,
            bbox_screen=None,
            click_point=None,
            dpi_scale=obs.window.dpi_scale if obs is not None else 1.0,
            window_title=action.window_title or (obs.window.title if obs is not None else ""),
            process_name=action.process_name
            or (obs.window.process_name if obs is not None else ""),
            control_name=action.control_name or action.label,
            control_type=action.control_type,
            automation_id=action.automation_id,
            is_password=action.is_password,
        )

    def _build_gui_context(
        self, action: DesktopAction, target: ResolvedTarget
    ) -> GuiControlContext:
        return GuiControlContext(
            action_name=action.action_type,
            control_name=target.control_name or action.label,
            control_type=target.control_type,
            automation_id=target.automation_id,
            is_password=target.is_password,
            window_title=target.window_title,
            process_name=target.process_name,
            payload_text=action.value,
            keys=action.keys,
            session_id=action.session_id,
            element_id=action.target_id,
            coordinates=target.click_point,
        )

    def _evaluate_app_trust(
        self,
        *,
        process_name: str = "",
        window_title: str = "",
        check_active: bool = True,
    ) -> AppTrustPolicy:
        if hasattr(self._gate, "evaluate_app_trust"):
            return self._gate.evaluate_app_trust(
                process_name=process_name,
                window_title=window_title,
                check_active=check_active,
            )
        if self._app_trust is None:
            raise SafetyError(
                "APP_TRUST_CHECK_FAILED",
                "AppTrustManager is unavailable (fail-closed).",
            )
        return self._app_trust.evaluate(process_name=process_name, window_title=window_title)

    def _enforce_app_trust_act_allowed(
        self,
        *,
        action_name: str,
        process_name: str = "",
        window_title: str = "",
        check_active: bool = True,
    ) -> AppTrustPolicy:
        policy = self._evaluate_app_trust(
            process_name=process_name,
            window_title=window_title,
            check_active=check_active,
        )
        if not policy.act_allowed:
            raise AppTrustBlockedError(
                f"GUI action '{action_name}' blocked by app trust policy: {policy.reason}",
                policy=policy,
            )
        return policy

    def _record_undo_for_execution(
        self,
        action: DesktopAction,
        target: ResolvedTarget,
        obs: DesktopObservation | None,
        res: ActionExecutionResult,
    ) -> None:
        if self._undo_journal is None or not res.ok or res.aborted:
            return
        act = action.action_type.strip().lower()
        resolved_hwnd = (
            action.hwnd
            or (target.control.hwnd if target.control is not None else None)
            or (obs.window.hwnd if obs is not None else None)
        )
        resolved_title = (
            target.window_title
            or action.window_title
            or (obs.window.title if obs is not None else "")
        )
        enriched = replace(
            action,
            hwnd=resolved_hwnd,
            window_title=resolved_title,
            is_password=bool(action.is_password or target.is_password),
        )
        assessment = self._gate.classify_gui_action(self._build_gui_context(action, target))
        is_irrev = bool(
            target.is_password
            or action.is_password
            or assessment.is_irreversible
            or act in IRREVERSIBLE_ACTION_TYPES
        )
        payload: dict[str, Any] = {}
        if not is_irrev:
            if act in {"type", "type_text", "set_value", "send_win32_text"}:
                payload["char_count"] = len(action.value or "")
            elif act in {"file_move", "file_rename", "move_file", "rename_file"}:
                if (
                    isinstance(res.output, Mapping)
                    and "src" in res.output
                    and "dst" in res.output
                ):
                    payload["src"] = res.output["src"]
                    payload["dst"] = res.output["dst"]
                elif action.label and action.value:
                    payload["src"] = action.label
                    payload["dst"] = action.value
            elif act in {"browser_navigate", "goto_url", "browser_tab_close", "close_tab"}:
                if isinstance(res.output, Mapping) and res.output.get("previous_url"):
                    payload["previous_url"] = res.output["previous_url"]
                elif action.label:
                    payload["previous_url"] = action.label
            elif act in {
                "toggle",
                "set_volume",
                "volume_up",
                "volume_down",
                "mute",
                "unmute",
                "set_mute",
                "set_ui_theme",
                "set_execution_mode",
                "setting_change",
            }:
                if isinstance(res.output, Mapping) and "previous_value" in res.output:
                    payload["previous_value"] = res.output["previous_value"]
                elif target.control is not None and target.control.value is not None:
                    payload["previous_value"] = target.control.value
                if action.target_id is not None:
                    payload["target_id"] = action.target_id
                if target.automation_id:
                    payload["automation_id"] = target.automation_id
            elif act == "scroll":
                payload["direction"] = action.direction
                payload["amount"] = action.amount
            elif act in {"hotkey", "press_key"}:
                payload["keys"] = action.keys

        self._undo_journal.record_desktop_action(
            enriched,
            reversible=not is_irrev,
            inverse_payload=payload,
            summary=action.label or target.control_name,
        )

    async def _execute_dry_run(
        self, action: DesktopAction, target: ResolvedTarget
    ) -> ActionExecutionResult:
        ctx = self._build_gui_context(action, target)
        assessment = self._gate.classify_gui_action(ctx)
        trust_policy = self._evaluate_app_trust(
            process_name=target.process_name,
            window_title=target.window_title,
            check_active=True,
        )
        tier = SafetyTier.RED if assessment.is_irreversible else SafetyTier.YELLOW
        confirmation_required = assessment.is_irreversible
        would_execute = True
        reason = assessment.reason
        if not trust_policy.act_allowed:
            tier = SafetyTier.RED
            confirmation_required = True
            would_execute = False
            reason = trust_policy.reason
        elif trust_policy.always_ask and not assessment.is_irreversible:
            tier = SafetyTier.RED
            confirmation_required = True
            reason = f"App trust policy 'always_ask': {trust_policy.reason}"
        ev = DryRunActionEvent(
            action_type=action.action_type,
            target_id=action.target_id,
            target_coords=target.click_point,
            bbox_screen=target.bbox_screen,
            resolution_source=target.source,
            safety_tier=tier,
            irreversible_category=assessment.category.value if assessment.category else None,
            confirmation_required=confirmation_required,
            would_execute=would_execute,
            reason=reason,
        )
        if self._guide_hud is not None:
            caption = (
                f"[DRY-RUN] {action.action_type}"
                + (f" #{action.target_id}" if action.target_id is not None else "")
                + (f' "{target.control_name[:24]}"' if target.control_name else "")
            )
            self._guide_hud.show_dry_run_marker(ev, caption=caption)
        await self._emit(self._on_dry_run_event, ev)
        return ActionExecutionResult(
            ok=True,
            mode=ExecutionMode.DRY_RUN,
            action_type=action.action_type,
            output=ev.to_dict(),
            message=f"DRY_RUN planned {action.action_type} ({target.source}).",
            dry_run_event=ev,
            resolution=target,
        )

    async def _execute_guide(
        self,
        action: DesktopAction,
        target: ResolvedTarget,
        *,
        frame_size: tuple[int, int] = (1920, 1080),
    ) -> ActionExecutionResult:
        bbox = target.bbox_screen or (0, 0, 0, 0)
        to_pt = target.click_point or compute_interior_centroid(bbox, dpi_scale=target.dpi_scale)
        from_pt = (max(0, to_pt[0] - 90), max(0, to_pt[1] - 60))
        step_idx = self._guide_session.next_step_index()
        label = (
            action.label
            or target.control_name
            or action.keys
            or (action.value[:32] if action.value else "")
            or action.window_title
            or f"#{action.target_id or '?'}"
        )
        step = GuideStep(
            target_id=action.target_id,
            bbox_screen=bbox,
            arrow_from=from_pt,
            arrow_to=to_pt,
            label=label,
            step_index=step_idx,
            resolution_source=target.source,
            prompt_note=f"Guide step {step_idx + 1}: {label}",
        )
        self._guide_session.record_turn(role="assistant", text=label, step=step)
        if self._overlay is not None and target.bbox_screen is not None:
            fw = max(1.0, float(frame_size[0]))
            fh = max(1.0, float(frame_size[1]))
            with contextlib.suppress(Exception):
                self._overlay.draw_box(
                    (bbox[0] / fw) * 1000.0,
                    (bbox[1] / fh) * 1000.0,
                    (bbox[2] / fw) * 1000.0,
                    (bbox[3] / fh) * 1000.0,
                    label=label,
                )
                self._overlay.draw_arrow(
                    (from_pt[0] / fw) * 1000.0,
                    (from_pt[1] / fh) * 1000.0,
                    (to_pt[0] / fw) * 1000.0,
                    (to_pt[1] / fh) * 1000.0,
                )
                self._overlay.show_overlay_text(f"Step {step_idx + 1}: {label}")
        if self._guide_hud is not None:
            self._guide_hud.show_guide_steps([step])
        await self._emit(self._on_guide_step, step)
        return ActionExecutionResult(
            ok=True,
            mode=ExecutionMode.GUIDE,
            action_type=action.action_type,
            output=step.to_dict(),
            message=f"GUIDE step {step_idx}: {label}",
            guide_step=step,
            resolution=target,
        )

    def _required_pattern_for_action(self, action_type: str) -> str | None:
        return {
            "invoke": "Invoke",
            "click": "Invoke",
            "set_value": "Value",
            "type": "Value",
            "type_text": "Value",
            "toggle": "Toggle",
            "select": "SelectionItem",
            "scroll": "Scroll",
            "expand_collapse": "ExpandCollapse",
        }.get(action_type.strip().lower())

    async def _execute_background(
        self,
        action: DesktopAction,
        target: ResolvedTarget,
        *,
        is_demo: bool = False,
        reported_mode: ExecutionMode | None = None,
    ) -> ActionExecutionResult:
        out_mode = reported_mode or (ExecutionMode.DEMO if is_demo else ExecutionMode.BACKGROUND)
        act = action.action_type.strip().lower()
        gui_ctx = self._build_gui_context(action, target)

        if act == "window_message":
            if action.hwnd is None or action.hwnd <= 0 or action.message_id is None:
                return ActionExecutionResult(
                    ok=False,
                    mode=out_mode,
                    action_type=act,
                    error_code="ElementNotFound",
                    message="Targeted window_message requires valid hwnd and message_id.",
                    resolution=target,
                )

            async def _run_wmsg() -> bool:
                return await asyncio.to_thread(
                    self._window_msg_fn,
                    int(action.hwnd or 0),
                    int(action.message_id or 0),
                    int(action.wparam),
                    int(action.lparam),
                )

            gate_res = await self._gate.gate_gui_action(
                gui_ctx,
                _run_wmsg,
                mode="demo" if is_demo else "background",
                on_confirmation_prompt=self._on_confirmation_prompt,
            )
            return ActionExecutionResult(
                ok=bool(gate_res.output),
                mode=out_mode,
                action_type=act,
                output=gate_res.output,
                resolution=target,
            )

        async def _confirm_red_before_unsupported() -> None:
            if self._gate.classify_gui_action(gui_ctx).is_irreversible:
                await self._gate.gate_gui_action(
                    gui_ctx,
                    lambda: None,
                    mode="demo" if is_demo else "background",
                    on_confirmation_prompt=self._on_confirmation_prompt,
                )

        def _unsupported_result(
            reason: str, *, error_code: str = "PatternUnsupported"
        ) -> ActionExecutionResult:
            unsup = BackgroundUnsupportedResult(
                reason=reason,
                error_code=error_code,
                suggested_mode=ExecutionMode.DRIVE,
                elevation_offered=True,
                target_id=action.target_id,
                control_name=target.control_name,
                control_type=target.control_type,
                supported_patterns=target.supported_patterns,
            )
            return ActionExecutionResult(
                ok=False,
                mode=out_mode,
                action_type=act,
                error_code=error_code,
                message=unsup.reason,
                unsupported=unsup,
                resolution=target,
            )

        is_right = act == "right_click" or (
            act == "click" and action.button.strip().lower() != "left"
        )
        if is_right and not is_demo:
            await _confirm_red_before_unsupported()
            return _unsupported_result(
                f"Mouse button '{'right' if act == 'right_click' else action.button}' "
                "is not supported via background UIA InvokePattern; offer elevation to DRIVE."
            )

        required_pat = self._required_pattern_for_action(act)
        if (
            target.control is not None
            and required_pat is not None
            and target.supported_patterns
            and required_pat not in target.supported_patterns
        ):
            await _confirm_red_before_unsupported()
            return _unsupported_result(
                f"Control '{target.control_name}' ({target.control_type}) supports "
                f"{list(target.supported_patterns)}, missing {required_pat}Pattern."
            )

        backend = (
            self._demo_sink
            if is_demo
            else (self._uia_backend or _default_uia_actions_backend())
        )
        rid = list(action.runtime_id or (target.control.runtime_id if target.control else ()))
        hwnd = action.hwnd or (target.control.hwnd if target.control else None)
        aid = action.automation_id or (target.control.automation_id if target.control else "")

        is_raw_vision_only = bool(
            action.vision_coords is not None
            and action.target_id is None
            and not action.runtime_id
            and not action.automation_id
            and (
                target.source == "vision_fallback"
                or not target.supported_patterns
                or (required_pat is not None and required_pat not in target.supported_patterns)
            )
        )
        if not is_demo and act in {
            "invoke",
            "click",
            "set_value",
            "type",
            "type_text",
            "toggle",
            "select",
            "scroll",
            "expand_collapse",
            "focus",
        }:
            if is_raw_vision_only:
                await _confirm_red_before_unsupported()
                lbl = target.control_name or action.window_title or act
                return _unsupported_result(
                    f"Target '{lbl}' has only raw vision_coords and lacks UIA patterns "
                    "for cursor-free background execution; switch to Drive mode.",
                    error_code="BackgroundUnsupported",
                )
            has_uia_target = bool(
                rid
                or aid
                or (hwnd and (target.control is not None or target.supported_patterns))
            )
            if not has_uia_target:
                await _confirm_red_before_unsupported()
                lbl = target.control_name or action.window_title or act
                return _unsupported_result(
                    f"Target '{lbl}' lacks usable UIA patterns for cursor-free "
                    "background execution; offer elevation to DRIVE."
                )

        def _invoke_uia() -> Any:
            self._show_virtual_pointer_for_target(target, act)
            if act in {"invoke", "click"}:
                return backend.uia_invoke(
                    runtime_id=rid or None,
                    hwnd=hwnd,
                    automation_id=aid or None,
                    timeout_ms=action.timeout_ms,
                )
            if act in {"set_value", "type", "type_text"}:
                return backend.uia_set_value(
                    runtime_id=rid or None,
                    value=action.value,
                    hwnd=hwnd,
                    automation_id=aid or None,
                    timeout_ms=action.timeout_ms,
                )
            if act == "toggle":
                return backend.uia_toggle(
                    runtime_id=rid or None,
                    hwnd=hwnd,
                    automation_id=aid or None,
                    timeout_ms=action.timeout_ms,
                )
            if act == "select":
                return backend.uia_select(
                    runtime_id=rid or None,
                    hwnd=hwnd,
                    automation_id=aid or None,
                    timeout_ms=action.timeout_ms,
                )
            if act == "scroll":
                return backend.uia_scroll(
                    runtime_id=rid or None,
                    direction=action.direction,
                    amount=action.amount,
                    hwnd=hwnd,
                    automation_id=aid or None,
                    timeout_ms=action.timeout_ms,
                )
            if act == "expand_collapse":
                return backend.uia_expand_collapse(
                    runtime_id=rid or None,
                    action=action.expand_action,
                    hwnd=hwnd,
                    automation_id=aid or None,
                    timeout_ms=action.timeout_ms,
                )
            if act == "focus":
                return backend.uia_focus(
                    runtime_id=rid or None,
                    hwnd=hwnd,
                    automation_id=aid or None,
                    timeout_ms=action.timeout_ms,
                )
            return None

        if act not in {
            "invoke",
            "click",
            "set_value",
            "type",
            "type_text",
            "toggle",
            "select",
            "scroll",
            "expand_collapse",
            "focus",
        }:
            await _confirm_red_before_unsupported()
            return _unsupported_result(
                f"Action '{act}' is not supported via background UIA patterns; "
                "offer elevation to DRIVE."
            )

        async def _gated_uia() -> Any:
            if is_demo:
                return _invoke_uia()
            return await asyncio.to_thread(_invoke_uia)

        gate_res = await self._gate.gate_gui_action(
            gui_ctx,
            _gated_uia,
            mode="demo" if is_demo else "background",
            on_confirmation_prompt=self._on_confirmation_prompt,
        )
        raw_out = gate_res.output
        ok_val = (
            bool(raw_out.get("ok"))
            if isinstance(raw_out, dict)
            else bool(getattr(raw_out, "ok", False))
        )
        err_code = (
            raw_out.get("error_code")
            if isinstance(raw_out, dict)
            else getattr(raw_out, "error_code", None)
        )
        msg_val = (
            str(raw_out.get("message") or "")
            if isinstance(raw_out, dict)
            else str(getattr(raw_out, "message", "") or "")
        )
        if not ok_val and (
            err_code == "PatternUnsupported"
            or (is_raw_vision_only and err_code == "ElementNotFound")
        ):
            mapped_code = "BackgroundUnsupported" if is_raw_vision_only else "PatternUnsupported"
            unsup = BackgroundUnsupportedResult(
                reason=msg_val or f"Control '{target.control_name}' lacks usable UIA patterns.",
                error_code=mapped_code,
                suggested_mode=ExecutionMode.DRIVE,
                elevation_offered=True,
                target_id=action.target_id,
                control_name=target.control_name,
                control_type=target.control_type,
                supported_patterns=target.supported_patterns,
            )
            return ActionExecutionResult(
                ok=False,
                mode=out_mode,
                action_type=act,
                output=raw_out,
                error_code=mapped_code,
                message=unsup.reason,
                unsupported=unsup,
                resolution=target,
            )
        return ActionExecutionResult(
            ok=ok_val,
            mode=out_mode,
            action_type=act,
            output=raw_out,
            error_code=err_code,
            message=msg_val,
            resolution=target,
        )

    async def _execute_drive(
        self,
        action: DesktopAction,
        target: ResolvedTarget,
        *,
        is_demo: bool = False,
        reported_mode: ExecutionMode | None = None,
    ) -> ActionExecutionResult:
        if not is_demo and (not self._armed or self._mode != ExecutionMode.DRIVE):
            self.arm(ExecutionMode.DRIVE)

        self._sync_takeover_if_guard_tripped()
        if self._is_aborted():
            self._queue.flush(mark_aborted=True)
            raise UserControlInterruptError(
                "USER_CONTROL_TAKEN aborted DRIVE execution.",
                event=self._gate.last_user_control_event,
            )

        act = action.action_type.strip().lower()
        profile = (
            CursorProfile.normalize(action.speed) if action.speed else self._cursor_profile
        )
        os_speed = profile.to_os_speed()
        on_expected = (
            self._guard.set_expected_cursor
            if (self._guard is not None and hasattr(self._guard, "set_expected_cursor"))
            else None
        )
        gui_ctx = self._build_gui_context(action, target)

        def _drive_sync() -> Any:
            if self._is_aborted():
                raise UserControlInterruptError("Takeover detected before DRIVE SendInput.")
            if is_demo:
                if act == "scroll":
                    return self._demo_sink.mouse_scroll(action.direction, action.amount)
                pt = target.click_point or (0, 0)
                return self._demo_sink.mouse_click(pt[0], pt[1], speed=os_speed)

            if self._guard is not None and hasattr(self._guard, "set_expected_cursor"):
                cx0, cy0 = _default_get_cursor_pos()
                self._guard.set_expected_cursor(cx0, cy0)
            guard_activated = False
            if self._guard is not None and hasattr(self._guard, "set_execution_active"):
                self._guard.set_execution_active(True)
                guard_activated = True
            try:
                if act in {"click", "right_click", "invoke", "toggle", "select"}:
                    if target.click_point is None:
                        raise ValueError(
                            f"Cannot execute DRIVE '{act}': target coordinates unavailable."
                        )
                    cx, cy = target.click_point
                    if self._cursor_overlay is not None:
                        with contextlib.suppress(Exception):
                            if target.bbox_screen is not None:
                                bx1, by1, bx2, by2 = target.bbox_screen
                                self._cursor_overlay.highlight_rect(
                                    bx1, by1, max(1, bx2 - bx1), max(1, by2 - by1),
                                    label=target.control_name[:28],
                                )
                            self._cursor_overlay.move_to(cx, cy)
                            self._cursor_overlay.pulse_click(cx, cy)
                    if on_expected is not None:
                        on_expected(cx, cy)
                    click_btn = "right" if act == "right_click" else action.button
                    return self._mouse_click_fn(
                        cx,
                        cy,
                        button=click_btn,
                        speed=os_speed,
                        on_expected_cursor=on_expected,
                    )
                if act == "double_click":
                    if target.click_point is None:
                        raise ValueError("Cannot execute DRIVE double_click without coordinates.")
                    cx, cy = target.click_point
                    if self._cursor_overlay is not None:
                        with contextlib.suppress(Exception):
                            self._cursor_overlay.move_to(cx, cy)
                            self._cursor_overlay.pulse_click(cx, cy)
                    if on_expected is not None:
                        on_expected(cx, cy)
                    return self._mouse_double_click_fn(
                        cx,
                        cy,
                        button=action.button,
                        speed=os_speed,
                        on_expected_cursor=on_expected,
                    )
                if act == "move_mouse":
                    if target.click_point is None:
                        raise ValueError("Cannot execute DRIVE move_mouse without coordinates.")
                    cx, cy = target.click_point
                    if self._cursor_overlay is not None:
                        with contextlib.suppress(Exception):
                            self._cursor_overlay.move_to(cx, cy)
                    if on_expected is not None:
                        on_expected(cx, cy)
                    return self._mouse_move_fn(
                        cx,
                        cy,
                        speed=os_speed,
                        on_expected_cursor=on_expected,
                    )
                if act in {"type", "type_text", "set_value"}:
                    if target.click_point is not None:
                        cx, cy = target.click_point
                        if self._cursor_overlay is not None:
                            with contextlib.suppress(Exception):
                                if target.bbox_screen is not None:
                                    bx1, by1, bx2, by2 = target.bbox_screen
                                    self._cursor_overlay.highlight_rect(
                                        bx1, by1, max(1, bx2 - bx1), max(1, by2 - by1),
                                        label=target.control_name[:28],
                                    )
                                self._cursor_overlay.move_to(cx, cy)
                                self._cursor_overlay.pulse_click(cx, cy)
                        if on_expected is not None:
                            on_expected(cx, cy)
                        self._mouse_click_fn(
                            cx,
                            cy,
                            button="left",
                            speed=os_speed,
                            on_expected_cursor=on_expected,
                        )
                    if self._is_aborted():
                        raise UserControlInterruptError("Takeover detected prior to typing.")
                    return self._type_text_fn(action.value, speed=os_speed)
                if act == "paste_text":
                    px, py = target.click_point if target.click_point is not None else (None, None)
                    if px is not None and py is not None:
                        if self._cursor_overlay is not None:
                            with contextlib.suppress(Exception):
                                self._cursor_overlay.move_to(px, py)
                                self._cursor_overlay.pulse_click(px, py)
                        if on_expected is not None:
                            on_expected(px, py)
                    return paste_text_win32(
                        action.value,
                        x=px,
                        y=py,
                        window_title=target.window_title or action.window_title,
                        press_enter=bool(action.press_enter),
                        speed=os_speed,
                        click_fn=self._mouse_click_fn,
                        hotkey_fn=self._hotkey_fn,
                    )
                if act in {"hotkey", "press_key"}:
                    return self._hotkey_fn(action.keys)
                if act == "scroll":
                    return self._mouse_scroll_fn(action.direction, action.amount)
                raise ValueError(f"Unsupported DRIVE action_type '{act}'.")
            finally:
                if guard_activated and self._guard is not None:
                    with contextlib.suppress(Exception):
                        self._guard.set_execution_active(False)

        async def _gated_drive() -> Any:
            return await asyncio.to_thread(_drive_sync)

        if not is_demo and self._guide_hud is not None:
            self._guide_hud.show_drive_indicator(True)
        gate_res = await self._gate.gate_gui_action(
            gui_ctx,
            _gated_drive,
            mode="demo" if is_demo else "drive",
            on_confirmation_prompt=self._on_confirmation_prompt,
        )
        self._sync_takeover_if_guard_tripped()
        if self._is_aborted() and self._guide_hud is not None:
            self._guide_hud.clear()
        return ActionExecutionResult(
            ok=True,
            mode=reported_mode or (ExecutionMode.DEMO if is_demo else ExecutionMode.DRIVE),
            action_type=act,
            output=gate_res.output,
            resolution=target,
        )

    async def execute(
        self,
        action: DesktopAction,
        *,
        mode: ExecutionMode | None = None,
        observation: DesktopObservation | None = None,
    ) -> ActionExecutionResult:
        """Execute a single `DesktopAction` strictly under the selected `ExecutionMode`."""
        self._capture_loop()
        eff_mode = ExecutionMode(mode) if mode is not None else self._mode
        self._sync_takeover_if_guard_tripped()
        if self._is_aborted():
            self._queue.flush(mark_aborted=True)
            raise UserControlInterruptError(
                f"USER_CONTROL active; {eff_mode.value} execution halted until explicit resume.",
                event=self._gate.last_user_control_event,
            )

        if eff_mode in {ExecutionMode.BACKGROUND, ExecutionMode.DRIVE, ExecutionMode.DEMO} and (
            action.process_name or action.window_title
        ):
            self._enforce_app_trust_act_allowed(
                action_name=action.action_type,
                process_name=action.process_name,
                window_title=action.window_title,
                check_active=False,
            )

        need_obs = observation is None and (
            eff_mode == ExecutionMode.DEMO
            or self._observe_fn is not None
            or action.target_id is not None
            or bool(action.automation_id)
            or (
                eff_mode in {ExecutionMode.BACKGROUND, ExecutionMode.DRIVE}
                and action.vision_coords is None
                and bool(action.label)
                and action.action_type.strip().lower()
                not in {"hotkey", "press_key", "launch_app", "focus_window", "move_mouse"}
            )
        )
        obs = observation if observation is not None else (
            await self._get_observation(eff_mode) if need_obs else None
        )
        target = await self._resolve_target(action, obs, mode=eff_mode)

        if eff_mode in {ExecutionMode.BACKGROUND, ExecutionMode.DRIVE, ExecutionMode.DEMO}:
            eff_proc = target.process_name or (obs.window.process_name if obs is not None else "")
            eff_title = target.window_title or (obs.window.title if obs is not None else "")
            self._enforce_app_trust_act_allowed(
                action_name=action.action_type,
                process_name=eff_proc,
                window_title=eff_title,
                check_active=True,
            )

        if eff_mode == ExecutionMode.DRY_RUN:
            return await self._execute_dry_run(action, target)
        if eff_mode == ExecutionMode.GUIDE:
            fsize = (obs.source_width, obs.source_height) if obs is not None else (1920, 1080)
            return await self._execute_guide(action, target, frame_size=fsize)
        if eff_mode == ExecutionMode.BACKGROUND:
            res = await self._execute_background(action, target, is_demo=False)
            self._record_undo_for_execution(action, target, obs, res)
            return res
        if eff_mode == ExecutionMode.DRIVE:
            res = await self._execute_drive(action, target, is_demo=False)
            self._record_undo_for_execution(action, target, obs, res)
            return res
        if eff_mode == ExecutionMode.DEMO:
            return await self._execute_background(action, target, is_demo=True)
        raise ValueError(f"Unsupported ExecutionMode '{eff_mode}'.")

    async def execute_batch(
        self,
        actions: Sequence[DesktopAction],
        *,
        mode: ExecutionMode | None = None,
    ) -> list[ActionExecutionResult]:
        """Execute queued batch; immediately flushes all remaining steps on takeover/abort."""
        eff_mode = ExecutionMode(mode) if mode is not None else self._mode
        self._sync_takeover_if_guard_tripped()
        if self._is_aborted():
            self._queue.flush(mark_aborted=True)
            raise UserControlInterruptError(
                f"USER_CONTROL active; {eff_mode.value} batch halted until explicit resume.",
                event=self._gate.last_user_control_event,
            )
        self._queue.enqueue_batch(actions)

        if self._guard is not None and hasattr(self._guard, "enqueue_action"):
            for idx, act in enumerate(actions):
                x, y = act.vision_coords if act.vision_coords else (0, 0)
                self._guard.enqueue_action(f"{act.action_type}_{idx}", x=x, y=y)

        results: list[ActionExecutionResult] = []
        while True:
            self._sync_takeover_if_guard_tripped()
            if self._is_aborted():
                self._queue.flush(mark_aborted=True)
                if self._guard is not None and hasattr(self._guard, "flush_queue"):
                    self._guard.flush_queue()
                break

            next_action = self._queue.pop_next()
            if next_action is None:
                break

            if self._guard is not None and hasattr(self._guard, "dispatch_next_queued_for_test"):
                self._guard.dispatch_next_queued_for_test()

            res = await self.execute(next_action, mode=eff_mode)
            results.append(res)

            self._sync_takeover_if_guard_tripped()
            if self._is_aborted():
                self._queue.flush(mark_aborted=True)
                if self._guard is not None and hasattr(self._guard, "flush_queue"):
                    self._guard.flush_queue()
                break

        return results

    async def run_demo_sequence(self, sequence_name: str) -> list[ActionExecutionResult]:
        """Run a named offline scripted sequence from `DemoScriptProvider`."""
        provider = self._demo_provider or DemoScriptProvider.default_offline_suite()
        self._demo_provider = provider
        steps = provider.get_sequence(sequence_name)
        results: list[ActionExecutionResult] = []
        for step in steps:
            obs = provider.observation
            target = await self._resolve_target(step.action, obs, mode=ExecutionMode.DEMO)
            if step.mode == ExecutionMode.DRY_RUN:
                res = await self._execute_dry_run(step.action, target)
            elif step.mode == ExecutionMode.GUIDE:
                fsize = (obs.source_width, obs.source_height)
                res = await self._execute_guide(step.action, target, frame_size=fsize)
            elif step.mode == ExecutionMode.DRIVE:
                res = await self._execute_drive(
                    step.action, target, is_demo=True, reported_mode=ExecutionMode.DRIVE
                )
            else:
                res = await self._execute_background(
                    step.action, target, is_demo=True, reported_mode=ExecutionMode.BACKGROUND
                )
            results.append(res)
        return results


__all__ = [
    "DEFAULT_DOUBLE_ESC_WINDOW_MS",
    "DEFAULT_TAKEOVER_TOLERANCE_PX",
    "ActionExecutor",
    "ActionQueue",
    "InputGuardUnavailableError",
    "compute_interior_centroid",
]
