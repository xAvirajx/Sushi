"""Lightweight Focus, Call & Presentation Guard for Phase 6A (#9)."""

from __future__ import annotations

import ctypes
import logging
import re
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import psutil

from sushi.body.os_primitives import list_windows

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"

# Windows SDK shellapi.h QUERY_USER_NOTIFICATION_STATE values
QUNS_NOT_PRESENT = 1
QUNS_BUSY = 2
QUNS_RUNNING_D3D_FULL_SCREEN = 3
QUNS_PRESENTATION_MODE = 4
QUNS_ACCEPTS_NOTIFICATIONS = 5
QUNS_QUIET_TIME = 6
QUNS_APP = 7

_ACTIVE_CALL_WINDOW_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("zoom", re.compile(r"\bzoom\s+(?:meeting|webinar|call|workplace\s*-\s*meeting)\b", re.I)),
    (
        "teams",
        re.compile(
            r"(?:\bmicrosoft\s+teams\b.*\b(?:call|meeting|sharing|live)\b|"
            r"\b(?:call|meeting|huddle|sync|standup|sharing|live)\b.*\|\s*microsoft\s+teams\b|"
            r"^(?!\s*(?:chat|activity|calendar|teams|calls|files|apps)\s*\|).+\|\s*microsoft\s+teams\s*$)",
            re.I,
        ),
    ),
    (
        "google_meet",
        re.compile(r"(?:\bmeet\s*-\s*[a-z]{3}-[a-z]{4}-[a-z]{3}\b|\bgoogle\s+meet\b)", re.I),
    ),
    (
        "discord",
        re.compile(
            r"(?:\bdiscord\b.*\b(?:voice\s+connected|voice|call|stage|stream)\b|"
            r"\bvoice\s+connected\b.*\bdiscord\b)",
            re.I,
        ),
    ),
    ("obs", re.compile(r"^obs\s+\d+(?:\.\d+)*\b", re.I)),
    ("webex", re.compile(r"\bwebex\b.*\b(?:meeting|call)\b", re.I)),
    ("slack_huddle", re.compile(r"\bslack\b.*\bhuddle\b", re.I)),
    ("whatsapp_call", re.compile(r"\bwhatsapp\b.*\b(?:voice|video)\s+call\b", re.I)),
    ("skype_call", re.compile(r"\bskype\b.*\bcall\b", re.I)),
)

# Processes that specifically indicate an active meeting / recording / broadcast
_ACTIVE_CALL_PROCESS_NAMES: frozenset[str] = frozenset(
    {
        "cpthost.exe",  # Zoom active meeting host process
        "obs64.exe",
        "obs32.exe",
        "streamlabs obs.exe",
    }
)


class FocusReason(StrEnum):
    """Canonical reason why FocusGuard quiet mode is active."""

    FULLSCREEN = "fullscreen"
    PRESENTATION = "presentation"
    ACTIVE_CALL = "active_call"
    QUIET_TIME = "quiet_time"
    MANUAL = "manual"


@dataclass(frozen=True, slots=True)
class FocusState:
    """Point-in-time evaluation snapshot of FocusGuard state."""

    is_quiet: bool
    reason: FocusReason | None
    detail: str
    manual_override: bool | None
    quns_state: int
    active_call_match: str | None
    queued_count: int
    checked_at: float


@dataclass(frozen=True, slots=True)
class QueuedNotification:
    """Deferred non-urgent notification captured while FocusGuard is quiet."""

    title: str
    message: str
    category: str = "general"
    urgent: bool = False
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: float = 0.0


@runtime_checkable
class FocusGuardProtocol(Protocol):
    """Public protocol for Focus, Call & Presentation Guard."""

    @property
    def is_quiet(self) -> bool: ...

    @property
    def reason(self) -> FocusReason | None: ...

    @property
    def state(self) -> FocusState: ...

    @property
    def queued_count(self) -> int: ...

    def refresh(self) -> FocusState: ...

    def set_manual_override(
        self, enabled: bool = True, *, reason: FocusReason | str = FocusReason.MANUAL
    ) -> FocusState: ...

    def clear_manual_override(self) -> FocusState: ...

    def toggle_manual_override(self) -> FocusState: ...

    def should_suppress_popups(self, *, urgent: bool = False) -> bool: ...

    def should_suppress_tts(self, *, urgent: bool = False) -> bool: ...

    def should_suppress_overlays(self, *, urgent: bool = False) -> bool: ...

    def enqueue_notification(
        self,
        title: str,
        message: str = "",
        *,
        category: str = "general",
        urgent: bool = False,
        payload: dict[str, Any] | None = None,
    ) -> QueuedNotification: ...

    def drain_queued_notifications(
        self, *, force: bool = False, category: str | None = None
    ) -> list[QueuedNotification]: ...


def query_user_notification_state(
    *,
    shell32: Any | None = None,
    is_windows: bool | None = None,
) -> int:
    """Query Windows `SHQueryUserNotificationState`, failing open to accept notifications."""
    win = _IS_WIN if is_windows is None else is_windows
    if not win:
        return QUNS_ACCEPTS_NOTIFICATIONS
    try:
        s32 = shell32 if shell32 is not None else ctypes.windll.shell32
        fn = s32.SHQueryUserNotificationState
        fn.argtypes = [ctypes.POINTER(ctypes.c_int)]
        fn.restype = ctypes.c_long
        state = ctypes.c_int(QUNS_ACCEPTS_NOTIFICATIONS)
        hr = int(fn(ctypes.byref(state)))
        if hr != 0:
            logger.debug("focus_guard.shquery_nonzero_hr hr=0x%08x", hr & 0xFFFFFFFF)
            return QUNS_ACCEPTS_NOTIFICATIONS
        return int(state.value)
    except Exception as exc:
        logger.debug("focus_guard.shquery_unavailable err=%s", exc)
        return QUNS_ACCEPTS_NOTIFICATIONS


def _default_window_list() -> list[tuple[int, str]]:
    if not _IS_WIN:
        return []
    try:
        return list_windows()
    except Exception as exc:
        logger.debug("focus_guard.list_windows_unavailable err=%s", exc)
        return []


def _default_process_names() -> list[str]:
    names: list[str] = []
    try:
        for proc in psutil.process_iter(["name"]):
            name = proc.info.get("name")
            if isinstance(name, str) and name:
                names.append(name)
    except Exception as exc:
        logger.debug("focus_guard.process_iter_unavailable err=%s", exc)
    return names


def _default_media_active() -> tuple[bool, str | None]:
    """Check Windows ConsentStore for active non-Sushi webcam/microphone usage."""
    if not _IS_WIN:
        return False, None
    try:
        import winreg
    except ImportError as exc:
        logger.debug("focus_guard.winreg_unavailable err=%s", exc)
        return False, None

    self_exe = Path(sys.executable).name.casefold()
    base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore"

    for capability in ("webcam", "microphone"):
        for sub_root in (f"{base}\\{capability}\\NonPackaged", f"{base}\\{capability}"):
            try:
                root_key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub_root)
            except OSError:
                continue
            try:
                idx = 0
                while True:
                    try:
                        sub_name = winreg.EnumKey(root_key, idx)
                    except OSError:
                        break
                    idx += 1
                    if sub_name.casefold() == "nonpackaged":
                        continue
                    # NonPackaged encodes paths with '#'; exclude Sushi's own Python/executable
                    leaf = sub_name.replace("#", "/").rsplit("/", 1)[-1].casefold()
                    if leaf == self_exe or "sushi" in leaf:
                        continue
                    # For microphone, require conferencing/recorder leaf or webcam-like exclusivity
                    # so ambient OS audio utilities don't false-positive when Sushi wakes.
                    if capability == "microphone" and not any(
                        tok in sub_name.casefold()
                        for tok in (
                            "zoom",
                            "teams",
                            "discord",
                            "obs",
                            "meet",
                            "webex",
                            "skype",
                            "slack",
                        )
                    ):
                        continue
                    try:
                        app_key = winreg.OpenKey(root_key, sub_name)
                    except OSError:
                        continue
                    try:
                        start_val, _ = winreg.QueryValueEx(app_key, "LastUsedTimeStart")
                        stop_val, _ = winreg.QueryValueEx(app_key, "LastUsedTimeStop")
                        if int(start_val or 0) > 0 and int(stop_val or 0) == 0:
                            return True, f"{capability}:{leaf}"
                    except OSError:
                        continue
                    finally:
                        winreg.CloseKey(app_key)
            finally:
                winreg.CloseKey(root_key)
    return False, None


def _quns_to_reason(quns_state: int) -> tuple[FocusReason | None, str]:
    if quns_state == QUNS_RUNNING_D3D_FULL_SCREEN:
        return FocusReason.FULLSCREEN, "D3D fullscreen app active"
    if quns_state == QUNS_BUSY:
        return FocusReason.FULLSCREEN, "Fullscreen/busy app active"
    if quns_state == QUNS_PRESENTATION_MODE:
        return FocusReason.PRESENTATION, "Windows presentation mode active"
    if quns_state == QUNS_QUIET_TIME:
        return FocusReason.QUIET_TIME, "Windows quiet time active"
    return None, ""


def _detect_active_call(
    windows: Sequence[tuple[int, str]],
    process_names: Sequence[str],
    media_active: tuple[bool, str | None],
) -> str | None:
    for _hwnd, title in windows:
        if not title:
            continue
        for label, pattern in _ACTIVE_CALL_WINDOW_PATTERNS:
            if pattern.search(title):
                return f"window:{label}:{title[:80]}"
    for proc in process_names:
        norm = proc.strip().casefold()
        if norm in _ACTIVE_CALL_PROCESS_NAMES:
            return f"process:{norm}"
    is_media, media_detail = media_active
    if is_media:
        return media_detail or "media:active"
    return None


class FocusGuard:
    """Thread-safe Focus, Call & Presentation Guard with notification deferral queue."""

    def __init__(
        self,
        *,
        notification_state_fn: Callable[[], int] | None = None,
        window_list_fn: Callable[[], Sequence[tuple[int, str]]] | None = None,
        process_names_fn: Callable[[], Sequence[str]] | None = None,
        media_active_fn: Callable[[], tuple[bool, str | None]] | None = None,
        clock: Callable[[], float] | None = None,
        max_queue_size: int = 50,
    ) -> None:
        self._notification_state_fn = notification_state_fn or query_user_notification_state
        self._window_list_fn = window_list_fn or _default_window_list
        self._process_names_fn = process_names_fn or _default_process_names
        self._media_active_fn = media_active_fn or _default_media_active
        self._clock = clock or time.monotonic
        self._max_queue_size = max(1, int(max_queue_size))

        self._lock = threading.RLock()
        self._manual_override: bool | None = None
        self._manual_reason: FocusReason = FocusReason.MANUAL
        self._queue: deque[QueuedNotification] = deque(maxlen=self._max_queue_size)
        self._last_state: FocusState | None = None

    def _safe_quns(self) -> int:
        try:
            return int(self._notification_state_fn())
        except Exception as exc:
            logger.warning("focus_guard.quns_probe_failed err=%s", exc)
            return QUNS_ACCEPTS_NOTIFICATIONS

    def _safe_windows(self) -> Sequence[tuple[int, str]]:
        try:
            return self._window_list_fn()
        except Exception as exc:
            logger.warning("focus_guard.window_probe_failed err=%s", exc)
            return ()

    def _safe_processes(self) -> Sequence[str]:
        try:
            return self._process_names_fn()
        except Exception as exc:
            logger.warning("focus_guard.process_probe_failed err=%s", exc)
            return ()

    def _safe_media(self) -> tuple[bool, str | None]:
        try:
            return self._media_active_fn()
        except Exception as exc:
            logger.warning("focus_guard.media_probe_failed err=%s", exc)
            return False, None

    def refresh(self) -> FocusState:
        """Probe system focus/call state and return the updated `FocusState` snapshot."""
        with self._lock:
            manual = self._manual_override
            manual_reason = self._manual_reason
            queued_count = len(self._queue)

        quns_state = self._safe_quns()
        quns_reason, quns_detail = _quns_to_reason(quns_state)
        call_match: str | None = None
        if quns_reason is None:
            call_match = _detect_active_call(
                self._safe_windows(),
                self._safe_processes(),
                self._safe_media(),
            )

        if manual is True:
            is_quiet = True
            reason: FocusReason | None = manual_reason
            detail = "Manual quiet mode enabled"
        elif manual is False:
            is_quiet = False
            reason = None
            detail = "Manual override allowing notifications"
        elif quns_reason is not None:
            is_quiet = True
            reason = quns_reason
            detail = quns_detail
        elif call_match is not None:
            is_quiet = True
            reason = FocusReason.ACTIVE_CALL
            detail = f"Active call/media detected ({call_match})"
        else:
            is_quiet = False
            reason = None
            detail = "Clear"

        snap = FocusState(
            is_quiet=is_quiet,
            reason=reason,
            detail=detail,
            manual_override=manual,
            quns_state=quns_state,
            active_call_match=call_match,
            queued_count=queued_count,
            checked_at=self._clock(),
        )
        with self._lock:
            self._last_state = snap
        return snap

    @property
    def state(self) -> FocusState:
        """Current live `FocusState` snapshot."""
        return self.refresh()

    @property
    def is_quiet(self) -> bool:
        """True when FocusGuard is actively suppressing non-urgent interruptions."""
        return self.refresh().is_quiet

    @property
    def reason(self) -> FocusReason | None:
        """Current active quiet reason, or None when clear."""
        return self.refresh().reason

    @property
    def queued_count(self) -> int:
        """Number of notifications currently waiting in the deferral queue."""
        with self._lock:
            return len(self._queue)

    def set_manual_override(
        self, enabled: bool = True, *, reason: FocusReason | str = FocusReason.MANUAL
    ) -> FocusState:
        """Force FocusGuard quiet (`True`) or un-quiet/allow (`False`)."""
        try:
            resolved_reason = FocusReason(str(reason))
        except ValueError:
            resolved_reason = FocusReason.MANUAL
        with self._lock:
            self._manual_override = bool(enabled)
            self._manual_reason = resolved_reason
        return self.refresh()

    def clear_manual_override(self) -> FocusState:
        """Clear any manual override and return to automatic focus/call detection."""
        with self._lock:
            self._manual_override = None
            self._manual_reason = FocusReason.MANUAL
        return self.refresh()

    def toggle_manual_override(self) -> FocusState:
        """Toggle quiet state manually (idle -> quiet; auto-quiet -> allow; manual -> auto)."""
        current = self.refresh()
        with self._lock:
            if current.manual_override is not None:
                self._manual_override = None
                self._manual_reason = FocusReason.MANUAL
            elif current.is_quiet:
                self._manual_override = False
            else:
                self._manual_override = True
                self._manual_reason = FocusReason.MANUAL
        return self.refresh()

    def should_suppress_popups(self, *, urgent: bool = False) -> bool:
        """Return True if non-urgent popups/toasts/proactive nudges should be suppressed."""
        if urgent:
            return False
        return self.is_quiet

    def should_suppress_tts(self, *, urgent: bool = False) -> bool:
        """Return True if non-urgent spoken TTS replies should be suppressed."""
        if urgent:
            return False
        return self.is_quiet

    def should_suppress_overlays(self, *, urgent: bool = False) -> bool:
        """Return True if non-urgent visual overlays/HUD cards should be suppressed."""
        if urgent:
            return False
        return self.is_quiet

    def enqueue_notification(
        self,
        title: str,
        message: str = "",
        *,
        category: str = "general",
        urgent: bool = False,
        payload: dict[str, Any] | None = None,
    ) -> QueuedNotification:
        """Queue a deferred notification while FocusGuard quiet mode is active."""
        item = QueuedNotification(
            title=title,
            message=message,
            category=category,
            urgent=urgent,
            payload=dict(payload) if payload is not None else {},
            created_at=self._clock(),
        )
        with self._lock:
            self._queue.append(item)
        return item

    def drain_queued_notifications(
        self, *, force: bool = False, category: str | None = None
    ) -> list[QueuedNotification]:
        """Drain queued notifications once quiet state ends (or immediately if `force=True`)."""
        if not force and self.is_quiet:
            return []
        with self._lock:
            if category is None:
                items = list(self._queue)
                self._queue.clear()
                return items
            matched: list[QueuedNotification] = []
            remaining: deque[QueuedNotification] = deque(maxlen=self._max_queue_size)
            for item in self._queue:
                if item.category == category:
                    matched.append(item)
                else:
                    remaining.append(item)
            self._queue = remaining
            return matched


_SINGLETON_LOCK = threading.Lock()
_DEFAULT_FOCUS_GUARD: FocusGuardProtocol | None = None


def get_focus_guard() -> FocusGuardProtocol:
    """Return the process-wide default `FocusGuard` singleton."""
    global _DEFAULT_FOCUS_GUARD
    with _SINGLETON_LOCK:
        if _DEFAULT_FOCUS_GUARD is None:
            _DEFAULT_FOCUS_GUARD = FocusGuard()
        return _DEFAULT_FOCUS_GUARD


def set_focus_guard(guard: FocusGuardProtocol) -> None:
    """Replace the process-wide default `FocusGuard` singleton (for app wiring/tests)."""
    global _DEFAULT_FOCUS_GUARD
    with _SINGLETON_LOCK:
        _DEFAULT_FOCUS_GUARD = guard


def reset_focus_guard() -> None:
    """Reset the process-wide `FocusGuard` singleton (primarily for test isolation)."""
    global _DEFAULT_FOCUS_GUARD
    with _SINGLETON_LOCK:
        _DEFAULT_FOCUS_GUARD = None
