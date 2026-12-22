"""Proactive background monitors: bounded disk-space checks & opt-in clipboard tracebacks."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import hashlib
import inspect
import logging
import re
import shutil
import sys
import time
from collections.abc import Awaitable, Callable
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sushi.body.focus_guard import FocusGuardProtocol, QueuedNotification, get_focus_guard
from sushi.channels.urgent_alerts import AlertDeliveryError, send_urgent_alert
from sushi.core.config import SushiConfig
from sushi.core.redaction import REDACTED, redact_secrets
from sushi.safety.app_trust import AppTrustManager

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"

DEFAULT_DISK_LOW_PCT = 5.0
DEFAULT_DISK_COOLDOWN_S = 3600.0
DEFAULT_CLIPBOARD_POLL_S = 2.0
DEFAULT_MAX_CLIPBOARD_CHARS = 8192
DEFAULT_EXCERPT_CHARS = 512
DEFAULT_CHIP_AUTO_DISMISS_MS = 12_000

_TRACEBACK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("python", re.compile(r"Traceback \(most recent call last\):")),
    (
        "javascript",
        re.compile(r"(?m)^(?:[A-Za-z]*Error:\s+.+\n(?:\s+at\s+.+\n?)+)"),
    ),
    (
        "powershell",
        re.compile(r"(?m)At line:\d+\s+char:\d+\s*\n"),
    ),
    (
        "jvm_or_dotnet",
        re.compile(
            r"(?m)(?:Exception in thread [\"'].+[\"']|"
            r"^\s+at\s+[A-Za-z0-9_.$]+\([^)\n]+:\d+\))"
        ),
    ),
)

_PRIVACY_CLIPBOARD_FORMATS: tuple[str, ...] = (
    "ExcludeClipboardContentFromMonitorProcessing",
    "CanIncludeInClipboardHistory",
    "Clipboard Viewer Ignore",
    "CanUploadDataToCloud",
)


@dataclass(frozen=True, slots=True)
class DiskUsageStatus:
    """Snapshot from a bounded disk free-space check."""

    path: str
    total_bytes: int
    free_bytes: int
    free_mb: float
    free_pct: float
    low_space: bool
    alerted: bool


@dataclass(frozen=True, slots=True)
class ClipboardTracebackEvent:
    """Redacted, bounded debug-offer event triggered by an opt-in clipboard traceback."""

    event_id: str
    language: str
    excerpt: str
    content_hash: str
    timestamp: float


@dataclass(frozen=True, slots=True)
class ClipboardChipEvent:
    """Quiet auto-dismissing smart-chip suggestions for non-sensitive clipboard text."""

    event_id: str
    chips: tuple[dict[str, str], ...]
    preview: str
    content_hash: str
    source_app: str
    auto_dismiss_ms: int
    timestamp: float


def _looks_pure_secret(raw_text: str, redacted_text: str) -> bool:
    """Return True if clipboard text is predominantly redacted secret/token material."""
    stripped = raw_text.strip()
    if not stripped:
        return True
    if REDACTED in redacted_text:
        without_marker = redacted_text.replace(REDACTED, "").strip()
        if len(without_marker) < 12:
            return True
    if " " not in stripped and "\n" not in stripped and len(stripped) >= 24:
        has_upper = any(c.isupper() for c in stripped)
        has_lower = any(c.islower() for c in stripped)
        has_digit = any(c.isdigit() for c in stripped)
        if has_upper and has_lower and has_digit:
            return True
    return False


def _classify_clipboard_chips(redacted_text: str) -> tuple[dict[str, str], ...]:
    """Select relevant smart clipboard actions based on non-sensitive text shape."""
    cleaned = redacted_text.strip()
    if len(cleaned) < 8 or REDACTED in cleaned:
        return ()
    excerpt = cleaned[:DEFAULT_EXCERPT_CHARS]
    lines = [ln for ln in cleaned.splitlines() if ln.strip()]
    has_table_shape = len(lines) >= 2 and sum(
        1
        for ln in lines
        if ("\t" in ln or "|" in ln or ln.count(",") >= 2 or re.match(r"^\s*[-*•]\s+", ln))
    ) >= 2
    chips: list[dict[str, str]] = []
    if has_table_shape:
        chips.append(
            {
                "id": "make_table",
                "label": "Make table",
                "prompt": f"Turn this into a clean table:\n{excerpt}",
            }
        )
    if any(ch.isalpha() for ch in cleaned) and (" " in cleaned or len(cleaned) >= 12):
        chips.append(
            {
                "id": "fix_grammar",
                "label": "Fix grammar",
                "prompt": f"Fix grammar and spelling without changing meaning:\n{excerpt}",
            }
        )
    if len(cleaned) >= 80 or len(lines) >= 3:
        chips.append(
            {
                "id": "summarize",
                "label": "Summarize",
                "prompt": f"Summarize this briefly in plain points:\n{excerpt}",
            }
        )
    if len(cleaned) <= 280:
        chips.append(
            {
                "id": "search_this",
                "label": "Search this",
                "prompt": f"Search for: {excerpt[:180]}",
            }
        )
    return tuple(chips)


def _default_foreground_app() -> tuple[str, str]:
    """Best-effort active window `(process_name, window_title)` on Windows."""
    if not _IS_WIN:
        return ("", "")
    try:
        user32 = ctypes.windll.user32
        hwnd = int(user32.GetForegroundWindow() or 0)
        if not hwnd:
            return ("", "")
        length = int(user32.GetWindowTextLengthW(hwnd) or 0)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(min(length + 1, 512))
            user32.GetWindowTextW(hwnd, buf, len(buf))
            title = buf.value
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name = ""
        if pid.value:
            import psutil

            proc_name = psutil.Process(int(pid.value)).name()
        return (proc_name, title)
    except Exception:
        return ("", "")


def _match_traceback(text: str) -> str | None:
    for lang, pattern in _TRACEBACK_PATTERNS:
        if pattern.search(text):
            return lang
    return None


def _default_clipboard_sequence_number() -> int:
    if not _IS_WIN:
        return 0
    user32 = ctypes.windll.user32
    fn = user32.GetClipboardSequenceNumber
    fn.argtypes = []
    fn.restype = wintypes.DWORD
    return int(fn() or 0)


def _has_privacy_clipboard_format() -> bool:
    """Return True if the Windows clipboard carries privacy/exclusion metadata."""
    if not _IS_WIN:
        return False
    user32 = ctypes.windll.user32
    reg_fn = user32.RegisterClipboardFormatW
    avail_fn = user32.IsClipboardFormatAvailable
    reg_fn.argtypes = [wintypes.LPCWSTR]
    reg_fn.restype = wintypes.UINT
    avail_fn.argtypes = [wintypes.UINT]
    avail_fn.restype = wintypes.BOOL
    for fmt_name in _PRIVACY_CLIPBOARD_FORMATS:
        fmt_id = int(reg_fn(fmt_name) or 0)
        if fmt_id and int(avail_fn(fmt_id)):
            return True
    return False


def read_clipboard_if_allowed(*, max_chars: int = DEFAULT_MAX_CLIPBOARD_CHARS) -> str | None:
    """Read bounded clipboard text on Windows unless privacy exclusion flags are set."""
    if _has_privacy_clipboard_format():
        logger.debug("proactive_monitor.clipboard_skipped reason=privacy_format")
        return None
    from sushi.body.os_primitives import OSPrimitiveError, read_clipboard

    try:
        raw = read_clipboard(max_chars=max_chars, blocked_formats=_PRIVACY_CLIPBOARD_FORMATS)
    except OSPrimitiveError as exc:
        logger.debug("proactive_monitor.clipboard_read_skipped err=%s", exc)
        return None
    return raw[:max_chars] if raw else None


class ProactiveMonitor:
    """Low-overhead disk monitor + strictly opt-in redacted clipboard traceback detector."""

    def __init__(
        self,
        config: SushiConfig,
        *,
        watch_path: str | Path | None = None,
        disk_low_mb: float | None = None,
        disk_low_pct: float = DEFAULT_DISK_LOW_PCT,
        disk_cooldown_s: float = DEFAULT_DISK_COOLDOWN_S,
        clipboard_poll_s: float = DEFAULT_CLIPBOARD_POLL_S,
        max_clipboard_chars: int = DEFAULT_MAX_CLIPBOARD_CHARS,
        disk_usage_fn: Callable[[str | Path], Any] | None = None,
        clipboard_reader_fn: Callable[[], str | None] | None = None,
        clipboard_seq_fn: Callable[[], int] | None = None,
        alert_fn: Callable[[str, str], Awaitable[None] | None] | None = None,
        pwa_emit_fn: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
        clock: Callable[[], float] | None = None,
        focus_guard: FocusGuardProtocol | None = None,
        app_trust: AppTrustManager | None = None,
        foreground_app_fn: Callable[[], tuple[str, str]] | None = None,
        clipboard_chips_enabled: bool = False,
        chip_auto_dismiss_ms: int = DEFAULT_CHIP_AUTO_DISMISS_MS,
    ) -> None:
        self._config = config
        self._watch_path = str(watch_path or config.data_dir)
        self._disk_low_mb = float(config.disk_low_mb if disk_low_mb is None else disk_low_mb)
        self._disk_low_pct = float(disk_low_pct)
        self._disk_cooldown_s = float(disk_cooldown_s)
        self._clipboard_poll_s = float(clipboard_poll_s)
        self._max_clipboard_chars = max(64, int(max_clipboard_chars))
        self._disk_usage_fn = disk_usage_fn or shutil.disk_usage
        self._clipboard_reader_fn = clipboard_reader_fn
        default_seq_fn = (
            _default_clipboard_sequence_number
            if clipboard_reader_fn is None and _IS_WIN
            else None
        )
        self._clipboard_seq_fn = (
            clipboard_seq_fn if clipboard_seq_fn is not None else default_seq_fn
        )
        self._alert_fn = alert_fn
        self._pwa_emit_fn = pwa_emit_fn
        self._clock = clock or time.monotonic
        self._focus_guard = focus_guard
        self._app_trust = app_trust
        self._foreground_app_fn = foreground_app_fn or _default_foreground_app
        self._clipboard_chips_enabled = bool(clipboard_chips_enabled)
        self._chip_auto_dismiss_ms = max(2000, int(chip_auto_dismiss_ms))

        self._last_disk_alert_at: float | None = None
        self._disk_was_low: bool = False
        self._last_traceback_hash: str | None = None
        self._last_seen_hash: str | None = None
        self._last_chip_hash: str | None = None
        self._last_clipboard_seq: int | None = None
        self._clip_task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None

    @property
    def clipboard_chips_enabled(self) -> bool:
        """Whether quiet smart clipboard chips are enabled."""
        return self._clipboard_chips_enabled

    def set_clipboard_chips_enabled(self, enabled: bool) -> bool:
        """Enable or disable quiet smart clipboard chips at runtime."""
        self._clipboard_chips_enabled = bool(enabled)
        return self._clipboard_chips_enabled

    def _get_focus_guard(self) -> FocusGuardProtocol:
        return self._focus_guard if self._focus_guard is not None else get_focus_guard()

    @property
    def clipboard_watch_enabled(self) -> bool:
        """Whether clipboard traceback watching is explicitly opted in."""
        return bool(self._config.clipboard_watch_enabled)

    @property
    def is_running(self) -> bool:
        """Whether the background opt-in clipboard polling task is currently active."""
        return self._clip_task is not None and not self._clip_task.done()

    async def start(self) -> None:
        """Start background clipboard watcher ONLY when explicitly opted in via config."""
        if not self.clipboard_watch_enabled:
            logger.debug("proactive_monitor.clipboard_disabled")
            return
        if self.is_running:
            return
        self._stop_event = asyncio.Event()
        self._clip_task = asyncio.create_task(
            self._clipboard_loop(),
            name="sushi-proactive-clipboard-watch",
        )
        logger.info("proactive_monitor.clipboard_started poll_s=%.1f", self._clipboard_poll_s)

    async def stop(self) -> None:
        """Cancel and await any running background watcher task cleanly."""
        if self._stop_event is not None:
            self._stop_event.set()
        task = self._clip_task
        self._clip_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._stop_event = None

    async def _clipboard_loop(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                guard = self._get_focus_guard()
                if guard.queued_count > 0 and not guard.is_quiet:
                    await self.flush_queued_notifications()
                await self.check_clipboard_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("proactive_monitor.clipboard_poll_error err=%s", exc)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self._clipboard_poll_s,
                )

    async def check_disk_space(self) -> DiskUsageStatus:
        """Sample disk usage and emit a deduplicated warning if below free MB/% thresholds."""
        target_path = Path(self._watch_path)
        probe_path = target_path if target_path.exists() else Path.cwd()
        usage = self._disk_usage_fn(probe_path)
        total = int(usage.total)
        free = int(usage.free)
        free_mb = free / (1024.0 * 1024.0)
        free_pct = (free / total) * 100.0 if total > 0 else 0.0
        low_space = free_mb < self._disk_low_mb or free_pct < self._disk_low_pct

        now = self._clock()
        should_alert = False
        if low_space:
            cooldown_elapsed = (
                self._last_disk_alert_at is None
                or (now - self._last_disk_alert_at) >= self._disk_cooldown_s
                or not self._disk_was_low
            )
            if cooldown_elapsed:
                should_alert = True
                self._last_disk_alert_at = now
        else:
            self._last_disk_alert_at = None

        self._disk_was_low = low_space

        if should_alert:
            title = "Sushi Low Disk Space Warning"
            msg = (
                f"Low free disk space at {probe_path}: "
                f"{free_mb:.1f} MiB ({free_pct:.1f}%) remaining."
            )
            pwa_payload: dict[str, Any] = {
                "type": "proactive_disk_warning",
                "path": str(probe_path),
                "free_mb": round(free_mb, 1),
                "free_pct": round(free_pct, 2),
                "message": msg,
            }
            guard = self._get_focus_guard()
            if guard.should_suppress_popups():
                guard.enqueue_notification(
                    title=title,
                    message=msg,
                    category="proactive_disk_warning",
                    payload=pwa_payload,
                )
                should_alert = False
                logger.info("proactive_monitor.disk_alert_deferred reason=%s", guard.reason)
            else:
                await self._dispatch_alert(title, msg)
                await self._emit_pwa(pwa_payload)

        return DiskUsageStatus(
            path=str(probe_path),
            total_bytes=total,
            free_bytes=free,
            free_mb=free_mb,
            free_pct=free_pct,
            low_space=low_space,
            alerted=should_alert,
        )

    def _foreground_allowed_for_clipboard(self) -> tuple[bool, str]:
        try:
            proc_name, window_title = self._foreground_app_fn()
        except Exception:
            proc_name, window_title = ("", "")
        if (
            self._app_trust is not None
            and (proc_name or window_title)
            and not self._app_trust.is_capture_allowed(
                process_name=proc_name, window_title=window_title
            )
        ):
            return False, proc_name
        return True, proc_name

    async def check_clipboard_once(self) -> ClipboardTracebackEvent | None:
        """Inspect bounded clipboard once if opted in; redact secrets before traceback check."""
        if not self.clipboard_watch_enabled:
            return None
        guard = self._get_focus_guard()
        if guard.should_suppress_popups():
            logger.debug("proactive_monitor.clipboard_suppressed reason=%s", guard.reason)
            return None

        allowed, source_app = self._foreground_allowed_for_clipboard()
        if not allowed:
            logger.debug("proactive_monitor.clipboard_blocked_trust app=%s", source_app)
            return None

        if self._clipboard_seq_fn is not None:
            cur_seq = int(self._clipboard_seq_fn())
            if cur_seq > 0 and self._last_clipboard_seq == cur_seq:
                return None
            self._last_clipboard_seq = cur_seq

        if self._clipboard_reader_fn is not None:
            raw = self._clipboard_reader_fn()
        else:
            raw = read_clipboard_if_allowed(max_chars=self._max_clipboard_chars)
        if not raw or not isinstance(raw, str):
            return None

        bounded = raw[: self._max_clipboard_chars]
        content_hash = hashlib.sha256(bounded.encode("utf-8", errors="ignore")).hexdigest()[:16]
        if content_hash in {self._last_seen_hash, self._last_traceback_hash}:
            return None
        self._last_seen_hash = content_hash

        redacted = redact_secrets(bounded, config=self._config)
        lang = _match_traceback(redacted)
        if lang is None:
            if self._clipboard_chips_enabled:
                await self._emit_clipboard_chips(
                    bounded=bounded,
                    redacted=redacted,
                    content_hash=content_hash,
                    source_app=source_app,
                )
            return None

        self._last_traceback_hash = content_hash
        excerpt = redacted[: min(self._max_clipboard_chars, DEFAULT_EXCERPT_CHARS)]
        event = ClipboardTracebackEvent(
            event_id=f"clip-{content_hash}",
            language=lang,
            excerpt=excerpt,
            content_hash=content_hash,
            timestamp=self._clock(),
        )
        await self._emit_pwa(
            {
                "type": "proactive_debug_offer",
                "event_id": event.event_id,
                "language": event.language,
                "excerpt": event.excerpt,
                "timestamp": event.timestamp,
            }
        )
        return event

    async def _emit_clipboard_chips(
        self,
        *,
        bounded: str,
        redacted: str,
        content_hash: str,
        source_app: str,
    ) -> ClipboardChipEvent | None:
        if content_hash == self._last_chip_hash:
            return None
        if _looks_pure_secret(bounded, redacted):
            return None
        chips = _classify_clipboard_chips(redacted)
        if not chips:
            return None
        self._last_chip_hash = content_hash
        preview = " ".join(redacted.split())[:140]
        event = ClipboardChipEvent(
            event_id=f"chip-{content_hash}",
            chips=chips,
            preview=preview,
            content_hash=content_hash,
            source_app=source_app,
            auto_dismiss_ms=self._chip_auto_dismiss_ms,
            timestamp=self._clock(),
        )
        await self._emit_pwa(
            {
                "type": "proactive_clipboard_chips",
                "event_id": event.event_id,
                "chips": list(event.chips),
                "preview": event.preview,
                "source_app": event.source_app,
                "auto_dismiss_ms": event.auto_dismiss_ms,
                "timestamp": event.timestamp,
            }
        )
        return event

    async def check_clipboard_chips_once(self) -> ClipboardChipEvent | None:
        """Inspect clipboard once for quiet smart chips (respecting privacy, trust, focus)."""
        if not (self.clipboard_watch_enabled and self._clipboard_chips_enabled):
            return None
        guard = self._get_focus_guard()
        if guard.should_suppress_popups():
            logger.debug("proactive_monitor.chips_suppressed reason=%s", guard.reason)
            return None
        allowed, source_app = self._foreground_allowed_for_clipboard()
        if not allowed:
            logger.debug("proactive_monitor.chips_blocked_trust app=%s", source_app)
            return None
        if self._clipboard_seq_fn is not None:
            cur_seq = int(self._clipboard_seq_fn())
            if cur_seq > 0 and self._last_clipboard_seq == cur_seq:
                return None
            self._last_clipboard_seq = cur_seq
        if self._clipboard_reader_fn is not None:
            raw = self._clipboard_reader_fn()
        else:
            raw = read_clipboard_if_allowed(max_chars=self._max_clipboard_chars)
        if not raw or not isinstance(raw, str):
            return None
        bounded = raw[: self._max_clipboard_chars]
        content_hash = hashlib.sha256(bounded.encode("utf-8", errors="ignore")).hexdigest()[:16]
        if content_hash == self._last_chip_hash:
            return None
        redacted = redact_secrets(bounded, config=self._config)
        if _match_traceback(redacted) is not None:
            return None
        return await self._emit_clipboard_chips(
            bounded=bounded,
            redacted=redacted,
            content_hash=content_hash,
            source_app=source_app,
        )

    async def emit_proactive_nudge(
        self,
        title: str,
        message: str,
        *,
        category: str = "proactive_nudge",
        urgent: bool = False,
        payload: dict[str, Any] | None = None,
    ) -> bool:
        """Emit a proactive nudge/balloon or defer it to FocusGuard when quiet."""
        pwa_payload = dict(payload) if payload is not None else {
            "type": category,
            "title": title,
            "message": message,
        }
        guard = self._get_focus_guard()
        if guard.should_suppress_popups(urgent=urgent):
            guard.enqueue_notification(
                title=title,
                message=message,
                category=category,
                urgent=urgent,
                payload=pwa_payload,
            )
            logger.info("proactive_monitor.nudge_deferred reason=%s title=%s", guard.reason, title)
            return False
        await self._dispatch_alert(title, message)
        await self._emit_pwa(pwa_payload)
        return True

    async def flush_queued_notifications(self) -> int:
        """Deliver deferred proactive notifications once FocusGuard quiet mode ends."""
        guard = self._get_focus_guard()
        if guard.is_quiet:
            return 0
        drained: list[QueuedNotification] = []
        for cat in ("proactive_disk_warning", "proactive_nudge", "proactive_debug"):
            drained.extend(guard.drain_queued_notifications(category=cat))
        for item in drained:
            await self._dispatch_alert(item.title, item.message)
            if item.payload:
                await self._emit_pwa(item.payload)
        return len(drained)

    async def _dispatch_alert(self, title: str, message: str) -> None:
        if self._alert_fn is not None:
            try:
                res = self._alert_fn(title, message)
                if inspect.isawaitable(res):
                    await res
            except Exception as exc:
                logger.warning("proactive_monitor.alert_fn_failed err=%s", exc)
            return
        if not self._config.ntfy_topic.strip():
            return
        try:
            await send_urgent_alert(
                self._config,
                title=title,
                message=message,
                tags="warning,sushi",
            )
        except AlertDeliveryError as exc:
            logger.warning("proactive_monitor.ntfy_failed err=%s", exc)

    async def _emit_pwa(self, event: dict[str, Any]) -> None:
        if self._pwa_emit_fn is None:
            return
        try:
            res = self._pwa_emit_fn(event)
            if inspect.isawaitable(res):
                await res
        except Exception as exc:
            logger.warning("proactive_monitor.pwa_emit_failed err=%s", exc)
