"""<50 ms pre-compiled regex fast-path router and in-process asyncio timer manager."""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import psutil

from sushi.body.os_primitives import (
    _KEY_VKS,
    _MODIFIER_VKS,
    APP_ALLOWLIST,
    OSPrimitiveError,
    delete_workspace_item,
    focus_window_by_title,
    get_master_volume,
    launch_allowlisted_app,
    lock_workstation,
    run_shell_command,
    scroll_mouse_win32,
    send_win32_hotkey,
    set_action_speed,
    set_master_volume,
    set_mute,
)
from sushi.body.safety import ExecutionRequest, SafetyGate, SafetyTier
from sushi.body.spotify_fast import SpotifyFastController
from sushi.body.undo_journal import UndoJournal, UndoResult
from sushi.scheduler.nl_schedule import ParsedNLSchedule, parse_nl_schedule
from sushi.ui.themes import (
    DEFAULT_UI_THEME,
    apply_ui_theme_patch,
    parse_natural_theme_command,
)

logger = logging.getLogger(__name__)

# Pre-compiled normalization & fullmatch intent regexes (zero per-call compilation)
_PREFIX_TAG_RE = re.compile(r"^(?:\[(?:boss|remote)\]\s*)+", re.IGNORECASE)
_WAKE_PREFIX_RE = re.compile(r"^(?:(?:hey|hi|hello)\s+)?sushi\b[\s,.:!-]*", re.IGNORECASE)
_WAKE_SUFFIX_RE = re.compile(r"[\s,.:!-]+sushi$", re.IGNORECASE)
_TRAILING_PUNCT_RE = re.compile(r"[.!?]+$")

_TIME_RE = re.compile(
    r"^(?:what(?:'s| is) (?:the )?(?:current )?time(?: now)?|time now|current time)$",
    re.IGNORECASE,
)
_DATE_RE = re.compile(
    r"^(?:what(?:'s| is) (?:today'?s |the (?:current )?)?date|today'?s date|current date)$",
    re.IGNORECASE,
)
_BATTERY_RE = re.compile(
    r"^(?:what(?:'s| is) (?:my )?battery(?: status| level)?|battery(?: status| level)?)$",
    re.IGNORECASE,
)
_STATUS_RE = re.compile(
    r"^(?:system status|status report|check system status|cpu and ram)$",
    re.IGNORECASE,
)
_MATH_RE = re.compile(
    r"^(?:what is )?(-?\d+(?:\.\d+)?)\s*([+\-*/x])\s*(-?\d+(?:\.\d+)?)(?:\s*equals)?$",
    re.IGNORECASE,
)
_TIMER_SET_RE = re.compile(
    r"^set (?:a )?timer for (\d+(?:\.\d+)?)\s*"
    r"(seconds?|secs?|s|minutes?|mins?|m)(?:\s+(?:called|named|for)\s+(.+))?$",
    re.IGNORECASE,
)
_TIMER_CANCEL_RE = re.compile(
    r"^(?:cancel|stop|clear) (?:all )?timers?(?:\s+(.+))?$",
    re.IGNORECASE,
)
_MUTE_RE = re.compile(r"^mute(?: (?:the )?(?:volume|audio|sound))?$", re.IGNORECASE)
_UNMUTE_RE = re.compile(r"^unmute(?: (?:the )?(?:volume|audio|sound))?$", re.IGNORECASE)
_VOL_UP_RE = re.compile(
    r"^(?:volume up|turn (?:the )?volume up|increase (?:the )?volume)$",
    re.IGNORECASE,
)
_VOL_DOWN_RE = re.compile(
    r"^(?:volume down|turn (?:the )?volume down|decrease (?:the )?volume)$",
    re.IGNORECASE,
)
_VOL_SET_RE = re.compile(
    r"^(?:set |change )?(?:the )?volume(?: to)? (\d{1,3})%?$",
    re.IGNORECASE,
)
_LOCK_RE = re.compile(
    r"^lock (?:(?:the|my) )?(?:screen|pc|computer|workstation)$",
    re.IGNORECASE,
)
_SPEED_SLOW_RE = re.compile(
    r"^(?:slow down (?:your )?(?:mouse|cursor|actions?)|slower (?:mouse|cursor)|"
    r"deliberate (?:mouse|action) speed)$",
    re.IGNORECASE,
)
_SPEED_FAST_RE = re.compile(
    r"^(?:(?:move )?(?:mouse|cursor) faster|speed up (?:your )?(?:mouse|cursor)|"
    r"faster (?:mouse|cursor)|instant (?:mouse|action) speed)$",
    re.IGNORECASE,
)
_SPEED_SET_RE = re.compile(
    r"^(?:set|change) (?:(?:the|your) )?(?:mouse|cursor|action) speed (?:to )?"
    r"(deliberate|normal|instant)$",
    re.IGNORECASE,
)
_OPEN_APP_RE = re.compile(r"^(?:open|launch|start)\s+([a-z0-9_. -]+)$", re.IGNORECASE)
_FOCUS_WINDOW_RE = re.compile(
    r"^(?:focus|switch to|bring up)\s+(?:window\s+)?([a-z0-9_. -]+)$",
    re.IGNORECASE,
)
_DELETE_FILE_EXPLICIT_RE = re.compile(
    r"^(?:(?:(?:can|could|would)\s+you(?:\s+please)?|please)\s+)?"
    r"(?:delete|remove|erase|rm)\s+"
    r"(?:(?:the|my|this|that|a)\s+)?(?:workspace\s+)?file(?::|\s+(?:named|called|at))?\s+"
    r"(.+?)(?:\s+(?:from|in)\s+(?:(?:the|my|this)\s+)?workspace)?(?:\s+please)?$",
    re.IGNORECASE,
)
_DELETE_PATH_RE = re.compile(
    r"^(?:(?:(?:can|could|would)\s+you(?:\s+please)?|please)\s+)?"
    r"(?:delete|remove|erase|rm)\s+"
    r"(?:(?:the|my|this|that)\s+)?(?:\"([^\"]+)\"|'([^']+)'|`([^`]+)`|(\S+))(?:\s+file)?"
    r"(\s+(?:from|in)\s+(?:(?:the|my|this)\s+)?workspace)?(?:\s+please)?$",
    re.IGNORECASE,
)
_RUN_SHELL_RE = re.compile(
    r"^(?:(?:please|can you|could you|would you)\s+)?"
    r"(?:run|execute)\s+(?:a\s+)?(shell|powershell|pwsh|cmd)(?:\s+command)?\s+(.+)$",
    re.IGNORECASE,
)
_VAGUE_DELETE_NOUNS = frozenset(
    {
        "file",
        "files",
        "item",
        "items",
        "all",
        "everything",
        "that",
        "this",
        "it",
        "please",
        "workspace",
        "folder",
        "directory",
        "dir",
        "something",
        "anything",
        "nothing",
        "from",
        "in",
    }
)
_WORKSPACE_SCOPE_FILLER_RE = re.compile(
    r"^(?:from|in)\s+(?:(?:the|my|this)\s+)?workspace$",
    re.IGNORECASE,
)
_COMPOUND_AND_RE = re.compile(r"\band\b", re.IGNORECASE)
_PLAY_ON_SPOTIFY_RE = re.compile(
    r"^play\s+(.+?)\s+(?:on|in|from|via|using)\s+spotify$", re.IGNORECASE
)
_PLAY_SONG_SUFFIX_RE = re.compile(
    r"^play\s+(.+?)\s+(?:song|track)$", re.IGNORECASE
)
_PLAY_GENERAL_RE = re.compile(r"^play\s+(.+)$", re.IGNORECASE)
_PLAY_LEADING_LABEL_RE = re.compile(r"^(?:the\s+)?(?:song|track)\s+(.+)$", re.IGNORECASE)
_NON_MEDIA_PLAY_RE = re.compile(
    r"^(?:a\s+)?(?:game|chess|checkers|poker|tetris|snake|minecraft|valorant|fortnite|"
    r"fifa|cricket|football|soccer|basketball|tennis|guitar|piano|drums|violin|role|"
    r"part|around|with|dead|dumb|fair|safe|hooky)\b"
    r"|\b(?:game|chess|tic\s+tac\s+toe|in\s+python|in\s+javascript|in\s+java|"
    r"in\s+c\+\+|with\s+me|with\s+friends|on\s+board)\b"
    r"|\band\s+(?:open|launch|close|delete|run|focus|lock|mute|set|write|explain)\b",
    re.IGNORECASE,
)
_MEDIA_PAUSE_RE = re.compile(
    r"^(?:pause(?:\s+(?:the\s+)?(?:music|song|track|playback|spotify|media))?|"
    r"stop\s+(?:the\s+)?(?:music|song|track|playback|spotify|media))$",
    re.IGNORECASE,
)
_MEDIA_RESUME_RE = re.compile(
    r"^(?:(?:resume|unpause)(?:\s+(?:the\s+)?(?:music|song|track|playback|spotify|media))?|"
    r"play\s+(?:the\s+)?(?:music|spotify))$",
    re.IGNORECASE,
)
_MEDIA_NEXT_RE = re.compile(
    r"^(?:next|skip)(?:\s+(?:the|this))?\s+(?:track|song|music)$",
    re.IGNORECASE,
)
_MEDIA_PREV_RE = re.compile(
    r"^(?:prev|previous|last)(?:\s+(?:the|this))?\s+(?:track|song|music)$",
    re.IGNORECASE,
)
_SCROLL_RE = re.compile(
    r"^scroll\s+(up|down|left|right)(?:\s+(\d{1,3}))?$",
    re.IGNORECASE,
)
_MORE_RE = re.compile(
    r"^(?:(?:a\s+)?(?:little|bit)\s+more|more|scroll\s+(?:a\s+)?(?:little|bit\s+)?more|keep\s+going)$",
    re.IGNORECASE,
)
_LABEL_RE = re.compile(
    r"^(?:label|show\s+labels?|number(?:ed)?\s+(?:controls?|elements?|screen)|show\s+numbers?)$",
    re.IGNORECASE,
)
_HIDE_LABELS_RE = re.compile(
    r"^(?:hide|clear|dismiss|remove)\s+(?:labels?|numbers?|numbered\s+(?:controls?|elements?))$",
    re.IGNORECASE,
)
_CLICK_NUMBER_RE = re.compile(
    r"^(?:click|tap|select|hit|choose)\s+(?:number\s+|#|item\s+|element\s+)?(\d{1,3})$",
    re.IGNORECASE,
)
_ALLOW_AMBER_RE = re.compile(
    r"^(?:(?:yes\s+)?(?:allow|confirm|proceed|go\s+ahead|approve)(?:\s+(?:it|that|this|action|amber))?)$",
    re.IGNORECASE,
)
_WATCH_ME_RE = re.compile(
    r"^(?:watch\s+me(?:\s+(?:do\s+this(?:\s+once)?|how\s+to\s+(.+)|(.+)))?|"
    r"teach\s+you\s+by\s+watching(?:\s+(.+))?)$",
    re.IGNORECASE,
)
_STOP_WATCHING_RE = re.compile(
    r"^(?:stop|done|finish|end)\s+watching(?:\s+(?:me|now))?$",
    re.IGNORECASE,
)
_DESTRUCTIVE_LABEL_RE = re.compile(
    r"\b(?:delete|remove|erase|trash|drop|destroy|format|wipe|uninstall|"
    r"pay|purchase|buy|checkout|transfer|send\s+money|confirm\s+order|place\s+order|"
    r"send|post|publish|submit\s+payment|sign\s+out|log\s+out)\b",
    re.IGNORECASE,
)
_SCREENSHOT_RE = re.compile(
    r"^(?:take\s+(?:a\s+)?)?screenshot(?:\s+now)?$|^capture\s+(?:the\s+)?screen$",
    re.IGNORECASE,
)
_RECORD_RE = re.compile(
    r"^record(?:\s+(?:for\s+)?(\d{1,3})\s*(?:s|secs?|seconds?)?)?$",
    re.IGNORECASE,
)
_PRESS_RE = re.compile(r"^press\s+(.+)$", re.IGNORECASE)
_STOP_RE = re.compile(
    r"^(?:stop(?:\s+now)?|abort|halt|cancel|ruko)$",
    re.IGNORECASE,
)
_UNDO_RE = re.compile(
    r"^(?:(?:(?:can|could|would)\s+you(?:\s+please)?|please)\s+)?"
    r"undo(?:\s+(?:that|it|this|(?:(?:the|my)\s+)?last(?:\s+action)?))?(?:\s+please)?$",
    re.IGNORECASE,
)
_SENSITIVE_CAPTURE_RE = re.compile(
    r"(?:1password|bitwarden|keepass|credential\s+manager|windows\s+security|"
    r"registry\s+editor|regedit|\.env\b|passwords?|passphrase|incognito|inprivate|"
    r"lastpass|dashlane|authenticator|ssh-keygen)",
    re.IGNORECASE,
)
_FRIENDLY_APP_ALIASES: dict[str, str] = {
    "notes": "notepad",
    "note": "notepad",
    "files": "explorer",
    "my files": "explorer",
    "folder": "explorer",
    "folders": "explorer",
    "vs code": "code",
    "visual studio code": "code",
    "music": "spotify",
    "browser": "edge",
    "edge browser": "edge",
    "microsoft edge": "edge",
    "chrome browser": "chrome",
    "google chrome": "chrome",
    "windows terminal": "terminal",
    "task manager": "taskmgr",
}
_MULTI_WORD_KEY_ALIASES: tuple[tuple[str, str], ...] = (
    ("page down", "pagedown"),
    ("page up", "pageup"),
    ("up arrow", "up"),
    ("down arrow", "down"),
    ("left arrow", "left"),
    ("right arrow", "right"),
    ("media next", "media_next"),
    ("media prev", "media_prev"),
    ("media previous", "media_previous"),
    ("play pause", "media_play_pause"),
)
_MAX_RECORD_SECONDS = 30
_FOLLOWUP_TTL_S = 120.0
_MEDIA_CONTROL_SPECS: tuple[tuple[re.Pattern[str], str, str, str], ...] = (
    (_MEDIA_PAUSE_RE, "pause", "media_pause", "Pause media playback"),
    (_MEDIA_RESUME_RE, "resume", "media_resume", "Resume media playback"),
    (_MEDIA_NEXT_RE, "next", "media_next", "Skip to next track"),
    (_MEDIA_PREV_RE, "previous", "media_previous", "Go to previous track"),
)


class FastPathError(RuntimeError):
    """Structured error raised when a matched fast-path action fails."""

    def __init__(self, message: str, *, error_code: str = "FASTPATH_EXECUTION_ERROR") -> None:
        self.error_code = error_code
        self.message = message
        super().__init__(f"[{error_code}] {message}")


@dataclass(frozen=True, slots=True)
class FastPathResult:
    """Structured result from fast-path evaluation."""

    matched: bool
    intent: str
    tier: SafetyTier
    reply: str
    data: dict[str, Any] = field(default_factory=dict)
    latency_ms: float = 0.0


def _default_battery() -> tuple[int, bool, int | None] | None:
    bat = psutil.sensors_battery()
    if bat is None:
        return None
    secs = bat.secsleft if isinstance(bat.secsleft, int) and bat.secsleft >= 0 else None
    return round(float(bat.percent)), bool(bat.power_plugged), secs


@dataclass(frozen=True, slots=True)
class OSHandlers:
    """Injectable OS/system callbacks keeping fast-path execution testable and fast."""

    now_fn: Callable[[], datetime] = datetime.now
    battery_fn: Callable[[], tuple[int, bool, int | None] | None] = _default_battery
    cpu_percent_fn: Callable[[], float] = lambda: float(psutil.cpu_percent(interval=None))
    ram_percent_fn: Callable[[], float] = lambda: float(psutil.virtual_memory().percent)
    get_volume_fn: Callable[[], int] = get_master_volume
    set_volume_fn: Callable[[int], int] = set_master_volume
    set_mute_fn: Callable[[bool], bool] = set_mute
    lock_screen_fn: Callable[[], bool] = lock_workstation
    launch_app_fn: Callable[[str], str] = launch_allowlisted_app
    focus_window_fn: Callable[[str], str] = focus_window_by_title
    workspace_dir: Path = Path("data/workspace")
    delete_file_fn: Callable[[str], str] | None = None
    run_shell_fn: Callable[[str, str], str] | None = None
    spotify_play_fn: Callable[[str], Awaitable[str] | str] | None = None
    media_control_fn: Callable[[str], Awaitable[str] | str] | None = None
    scroll_fn: Callable[[str, int], str] = scroll_mouse_win32
    stop_fn: Callable[[], str] | None = None
    label_fn: Callable[[], Awaitable[str] | str] | None = None
    hide_label_fn: Callable[[], Awaitable[str] | str] | None = None
    click_number_fn: Callable[[int], Awaitable[str] | str] | None = None
    resolve_number_label_fn: Callable[[int], str] | None = None
    allow_amber_fn: (
        Callable[..., Awaitable[dict[str, Any]] | dict[str, Any]] | None
    ) = None
    screenshot_fn: Callable[[], Awaitable[Any] | Any] | None = None
    record_fn: Callable[[int], Awaitable[Any] | Any] | None = None
    press_key_fn: Callable[[str], str] = send_win32_hotkey
    active_window_title_fn: Callable[[], str] | None = None
    undo_fn: Callable[[], Awaitable[Any] | Any] | None = None
    ui_theme_fn: (
        Callable[[str | None, str | None, bool | None], Awaitable[dict[str, Any]] | dict[str, Any]]
        | None
    ) = None


class TimerManager:
    """In-process asyncio timer tracker with zero polling overhead."""

    MAX_TIMER_SECONDS = 86_400.0
    MAX_ACTIVE_TIMERS = 64

    def __init__(self) -> None:
        self._timers: dict[str, tuple[str, asyncio.Task[None]]] = {}
        self._seq = 0

    @property
    def active_count(self) -> int:
        """Number of currently pending timers."""
        return len(self._timers)

    def set_timer(
        self,
        seconds: float,
        *,
        label: str = "timer",
        on_fire: Callable[[str], Awaitable[None] | None] | None = None,
    ) -> str:
        """Schedule an asyncio timer task and return its timer ID."""
        if not math.isfinite(seconds) or seconds <= 0 or seconds > self.MAX_TIMER_SECONDS:
            raise FastPathError(
                f"Timer duration must be between 0 and {int(self.MAX_TIMER_SECONDS)} seconds."
            )
        if len(self._timers) >= self.MAX_ACTIVE_TIMERS:
            raise FastPathError(
                f"Maximum active timer limit ({self.MAX_ACTIVE_TIMERS}) reached."
            )
        self._seq += 1
        timer_id = f"timer-{self._seq}"

        async def _runner() -> None:
            try:
                await asyncio.sleep(seconds)
                if on_fire is not None:
                    try:
                        res = on_fire(label)
                        if res is not None:
                            await res
                    except Exception:
                        logger.exception("fast_path.timer_callback_failed timer_id=%s", timer_id)
            finally:
                self._timers.pop(timer_id, None)

        task = asyncio.create_task(_runner())
        self._timers[timer_id] = (label, task)
        return timer_id

    def cancel_timer(self, query: str = "") -> int:
        """Cancel matching timers (or all timers when query is empty)."""
        needle = query.strip().casefold()
        cancelled = 0
        for timer_id, (label, task) in list(self._timers.items()):
            if not needle or needle in label.casefold() or needle == timer_id:
                task.cancel()
                self._timers.pop(timer_id, None)
                cancelled += 1
        return cancelled

    def cancel_all(self) -> int:
        """Cancel all active timers synchronously."""
        return self.cancel_timer("")

    async def aclose(self) -> int:
        """Cancel all active timers and await task cancellation cleanly."""
        pending = [task for _label, task in list(self._timers.values())]
        cancelled = self.cancel_timer("")
        for task in pending:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.debug("fast_path.timer_aclose_note err=%s", exc)
        return cancelled


def normalize_fast_path_text(raw_text: str) -> str:
    """Strip wake phrases, bracket tags, curly apostrophes, and trailing punctuation."""
    text = raw_text.strip().replace("’", "'")
    text = _PREFIX_TAG_RE.sub("", text, count=1)
    text = _WAKE_PREFIX_RE.sub("", text, count=1)
    text = _TRAILING_PUNCT_RE.sub("", text).strip()
    text = _WAKE_SUFFIX_RE.sub("", text).strip()
    text = _TRAILING_PUNCT_RE.sub("", text).strip()
    return text


def _extract_spotify_query(normalized: str) -> str | None:
    """Extract a clean song query from Tier-0 play commands while rejecting non-media text."""
    candidate: str | None = None
    explicit_spotify = False
    if m := _PLAY_ON_SPOTIFY_RE.fullmatch(normalized):
        candidate = re.sub(
            r"\s+(?:song|track)$", "", m.group(1).strip(), flags=re.IGNORECASE
        ).strip()
        explicit_spotify = True
    elif (m := _PLAY_SONG_SUFFIX_RE.fullmatch(normalized)) or (
        m := _PLAY_GENERAL_RE.fullmatch(normalized)
    ):
        candidate = m.group(1).strip()

    if not candidate:
        return None
    if not explicit_spotify and candidate.lower() in {"music", "spotify", "song", "track"}:
        return None
    if _NON_MEDIA_PLAY_RE.search(candidate):
        return None
    if label_m := _PLAY_LEADING_LABEL_RE.fullmatch(candidate):
        stripped = label_m.group(1).strip()
        if stripped:
            candidate = stripped
    cleaned_candidate = " ".join(candidate.replace("+", " ").split())
    return cleaned_candidate or None


def _format_number(val: float) -> str:
    return str(int(val)) if val.is_integer() else f"{val:.6g}"


def _normalize_press_combo(raw_keys: str) -> str | None:
    """Normalize a key/combo phrase like 'ctrl c' or 'enter' into a SendInput hotkey string."""
    text = raw_keys.strip().lower()
    if not text:
        return None
    for phrase, replacement in _MULTI_WORD_KEY_ALIASES:
        text = text.replace(phrase, replacement)
    text = re.sub(r"\s*\+\s*", "+", text)
    raw_tokens = [tok for part in text.split("+") for tok in part.split() if tok]
    if not raw_tokens or len(raw_tokens) > 4:
        return None
    norm_tokens: list[str] = []
    has_non_mod = False
    for tok in raw_tokens:
        if tok == "control":
            tok = "ctrl"
        elif tok == "return":
            tok = "enter"
        elif tok == "escape":
            tok = "esc"
        if tok in _KEY_VKS or (len(tok) == 1 and tok.isalnum()):
            norm_tokens.append(tok)
            if tok not in _MODIFIER_VKS:
                has_non_mod = True
        else:
            return None
    if not has_non_mod and len(norm_tokens) > 1:
        return None
    return "+".join(norm_tokens)


def _default_capture_screenshot(workspace_dir: Path) -> dict[str, Any]:
    """Capture a local desktop PNG screenshot into `workspace_dir/screenshots`."""
    try:
        from PIL import ImageGrab
    except Exception as exc:
        raise FastPathError(
            f"Screenshot unavailable: {exc}", error_code="SCREENSHOT_ERROR"
        ) from exc
    shots_dir = workspace_dir / "screenshots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    out_path = shots_dir / f"screenshot_{ts}.png"
    img = ImageGrab.grab()
    img.save(out_path, format="PNG")
    rel = f"screenshots/{out_path.name}"
    return {"path": rel, "message": f"Saved screenshot to {rel}."}


class FastPathRouter:
    """Deterministic <50 ms pre-LLM regex router wired through `SafetyGate`."""

    def __init__(
        self,
        *,
        safety_gate: SafetyGate,
        handlers: OSHandlers | None = None,
        timers: TimerManager | None = None,
        spotify_controller: SpotifyFastController | None = None,
        undo_journal: UndoJournal | None = None,
        on_watch_start: Callable[[str], Awaitable[str] | str] | None = None,
        on_watch_stop: Callable[[], Awaitable[str] | str] | None = None,
        on_schedule_cron: Callable[[ParsedNLSchedule], Awaitable[Any] | Any] | None = None,
        on_schedule_trigger: Callable[[ParsedNLSchedule], Awaitable[Any] | Any] | None = None,
    ) -> None:
        self._gate = safety_gate
        self._handlers = handlers or OSHandlers()
        self.timers = timers or TimerManager()
        self._default_spotify: SpotifyFastController | None = spotify_controller
        self._undo_journal = undo_journal
        self._on_watch_start = on_watch_start
        self._on_watch_stop = on_watch_stop
        self._on_schedule_cron = on_schedule_cron
        self._on_schedule_trigger = on_schedule_trigger
        self._session_context: dict[str, tuple[str, dict[str, Any], float]] = {}

    @property
    def undo_journal(self) -> UndoJournal | None:
        """Attached `UndoJournal` instance, if configured."""
        return self._undo_journal

    def _get_spotify_controller(self) -> SpotifyFastController:
        if self._default_spotify is None:
            self._default_spotify = SpotifyFastController()
        return self._default_spotify

    def _result(
        self,
        *,
        matched: bool,
        intent: str,
        tier: SafetyTier,
        reply: str,
        start_ns: int,
        data: dict[str, Any] | None = None,
    ) -> FastPathResult:
        latency_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
        return FastPathResult(
            matched=matched,
            intent=intent,
            tier=tier,
            reply=reply,
            data=data or {},
            latency_ms=latency_ms,
        )

    async def _run_gated(
        self,
        *,
        tool_name: str,
        args: dict[str, Any],
        session_id: str,
        summary: str,
        fn: Callable[[], Any],
    ) -> tuple[SafetyTier, Any]:
        req = ExecutionRequest(
            tool_name=tool_name,
            tier_level=0,
            args=args,
            session_id=session_id,
            source="fast_path",
            summary=summary,
        )
        try:
            res = await self._gate.gate_and_execute(req, fn)
        except OSPrimitiveError as exc:
            logger.warning("fast_path.os_error tool=%s err=%s", tool_name, exc)
            raise FastPathError(str(exc)) from exc
        return res.safety_tier, res.output

    async def handle(
        self,
        raw_text: str,
        *,
        session_id: str = "default",
        source: str = "",
    ) -> FastPathResult:
        """Evaluate `raw_text` against pre-compiled patterns before invoking any LLM."""
        start_ns = time.perf_counter_ns()
        normalized = normalize_fast_path_text(raw_text)
        if not normalized:
            return self._result(
                matched=False,
                intent="",
                tier=SafetyTier.GREEN,
                reply="",
                start_ns=start_ns,
            )

        # --- Phase 6B: Consent-gated watch-me skill recording ---
        if _STOP_WATCHING_RE.fullmatch(normalized):
            if self._on_watch_stop is not None:
                res_stop = self._on_watch_stop()
                reply_stop = str(await res_stop if inspect.isawaitable(res_stop) else res_stop)
            else:
                reply_stop = "Watch recording stopped. Open the bar to review any skill draft."
            return self._result(
                matched=True,
                intent="watch_stop",
                tier=SafetyTier.GREEN,
                reply=reply_stop,
                data={"action": "watch_stop"},
                start_ns=start_ns,
            )

        watch_match = _WATCH_ME_RE.fullmatch(normalized)
        if watch_match:
            raw_goal = next((g for g in watch_match.groups() if g and g.strip()), "")
            goal = raw_goal.strip() or "demonstrated workflow"
            if self._on_watch_start is not None:
                res_start = self._on_watch_start(goal)
                reply_start = str(
                    await res_start if inspect.isawaitable(res_start) else res_start
                )
            else:
                reply_start = (
                    f"Confirm to start watching '{goal}'. "
                    "Password fields and blocked apps stay hidden."
                )
            return self._result(
                matched=True,
                intent="watch_start",
                tier=SafetyTier.GREEN,
                reply=reply_start,
                data={"action": "watch_start", "goal": goal},
                start_ns=start_ns,
            )

        # --- Green Read-Only & In-Process Timer Intents ---
        if _TIME_RE.fullmatch(normalized):
            def _time_reply() -> str:
                formatted = self._handlers.now_fn().strftime("%I:%M %p").lstrip("0")
                return f"The current time is {formatted}."

            tier, reply = await self._run_gated(
                tool_name="time",
                args={},
                session_id=session_id,
                summary="Read local time",
                fn=_time_reply,
            )
            return self._result(
                matched=True, intent="time", tier=tier, reply=str(reply), start_ns=start_ns
            )

        if _DATE_RE.fullmatch(normalized):
            tier, reply = await self._run_gated(
                tool_name="date",
                args={},
                session_id=session_id,
                summary="Read local date",
                fn=lambda: f"Today is {self._handlers.now_fn().strftime('%A, %B %d, %Y')}.",
            )
            return self._result(
                matched=True, intent="date", tier=tier, reply=str(reply), start_ns=start_ns
            )

        if _BATTERY_RE.fullmatch(normalized):
            def _battery_reply() -> str:
                info = self._handlers.battery_fn()
                if info is None:
                    return "No battery detected on this system."
                pct, plugged, secs = info
                state = "charging" if plugged else "on battery"
                if not plugged and secs is not None and secs > 0:
                    hours, mins = secs // 3600, (secs % 3600) // 60
                    return f"Battery is at {pct}% ({state}, {hours}h {mins}m left)."
                return f"Battery is at {pct}% ({state})."

            tier, reply = await self._run_gated(
                tool_name="battery",
                args={},
                session_id=session_id,
                summary="Read battery status",
                fn=_battery_reply,
            )
            return self._result(
                matched=True, intent="battery", tier=tier, reply=str(reply), start_ns=start_ns
            )

        if _STATUS_RE.fullmatch(normalized):
            tier, reply = await self._run_gated(
                tool_name="system_status",
                args={},
                session_id=session_id,
                summary="Read system CPU/RAM status",
                fn=lambda: (
                    f"CPU load is {self._handlers.cpu_percent_fn():.0f}% and "
                    f"memory usage is {self._handlers.ram_percent_fn():.0f}%."
                ),
            )
            return self._result(
                matched=True,
                intent="system_status",
                tier=tier,
                reply=str(reply),
                start_ns=start_ns,
            )

        target_speed: str | None = None
        if _SPEED_SLOW_RE.fullmatch(normalized):
            target_speed = "deliberate"
        elif _SPEED_FAST_RE.fullmatch(normalized):
            target_speed = "instant"
        else:
            speed_match = _SPEED_SET_RE.fullmatch(normalized)
            if speed_match:
                target_speed = speed_match.group(1).lower()

        if target_speed is not None:
            chosen_speed = target_speed

            def _apply_speed() -> str:
                return f"Mouse and action speed set to {set_action_speed(chosen_speed)}."

            tier, reply = await self._run_gated(
                tool_name="set_action_speed",
                args={"speed": chosen_speed},
                session_id=session_id,
                summary=f"Set action speed to {chosen_speed}",
                fn=_apply_speed,
            )
            return self._result(
                matched=True,
                intent="set_action_speed",
                tier=tier,
                reply=str(reply),
                start_ns=start_ns,
            )

        theme_cmd = parse_natural_theme_command(normalized)
        if theme_cmd is not None:
            theme_accent, theme_appearance, theme_rt = theme_cmd
            theme_fn = self._handlers.ui_theme_fn

            def _apply_theme() -> dict[str, Any] | Awaitable[dict[str, Any]]:
                if theme_fn is not None:
                    return theme_fn(theme_accent, theme_appearance, theme_rt)
                next_state = apply_ui_theme_patch(
                    DEFAULT_UI_THEME,
                    accent=theme_accent,
                    appearance=theme_appearance,
                    reduce_transparency=theme_rt,
                )
                return next_state.to_dict()

            tier, theme_data = await self._run_gated(
                tool_name="set_ui_theme",
                args={
                    "accent": theme_accent,
                    "appearance": theme_appearance,
                    "reduce_transparency": theme_rt,
                },
                session_id=session_id,
                summary="Update Liquid Glass UI theme",
                fn=_apply_theme,
            )
            parts: list[str] = []
            if theme_accent is not None:
                parts.append(f"theme to {theme_accent.title()}")
            if theme_appearance is not None:
                mode_label = "Light Frost" if theme_appearance == "light" else "Dark Glass"
                parts.append(f"appearance to {mode_label}")
            if theme_rt is not None:
                parts.append(
                    "reduced transparency" if theme_rt else "full Liquid Glass translucency"
                )
            summary_msg = f"Switched {' and '.join(parts) or 'UI theme'}."
            return self._result(
                matched=True,
                intent="set_ui_theme",
                tier=tier,
                reply=summary_msg,
                data=theme_data if isinstance(theme_data, dict) else {},
                start_ns=start_ns,
            )

        math_match = _MATH_RE.fullmatch(normalized)
        if math_match:
            left_s, op, right_s = math_match.groups()
            a = float(left_s)
            b = float(right_s)

            def _compute() -> str:
                if op == "+":
                    return _format_number(a + b)
                if op == "-":
                    return _format_number(a - b)
                if op in {"*", "x", "X"}:
                    return _format_number(a * b)
                if b == 0.0:
                    return "Division by zero is undefined."
                return _format_number(a / b)

            tier, reply = await self._run_gated(
                tool_name="math",
                args={"expr": normalized},
                session_id=session_id,
                summary=f"Compute {normalized}",
                fn=_compute,
            )
            return self._result(
                matched=True, intent="math", tier=tier, reply=str(reply), start_ns=start_ns
            )

        timer_match = _TIMER_SET_RE.fullmatch(normalized)
        if timer_match:
            amount = float(timer_match.group(1))
            unit = timer_match.group(2).lower()
            label = (timer_match.group(3) or "timer").strip()
            seconds = amount * 60.0 if unit.startswith("m") else amount
            if not math.isfinite(seconds) or seconds <= 0:
                return self._result(
                    matched=True,
                    intent="timer_set",
                    tier=SafetyTier.GREEN,
                    reply="Timer duration must be greater than zero.",
                    start_ns=start_ns,
                )
            if seconds > TimerManager.MAX_TIMER_SECONDS:
                raise FastPathError(
                    f"Timer duration exceeds {int(TimerManager.MAX_TIMER_SECONDS)}s limit."
                )

            def _set_timer() -> dict[str, Any]:
                tid = self.timers.set_timer(seconds, label=label)
                return {"timer_id": tid, "seconds": seconds, "label": label}

            tier, data = await self._run_gated(
                tool_name="timer_set",
                args={"seconds": seconds, "label": label},
                session_id=session_id,
                summary=f"Set timer for {amount:g} {unit}",
                fn=_set_timer,
            )
            return self._result(
                matched=True,
                intent="timer_set",
                tier=tier,
                reply=f"Timer set for {amount:g} {unit} ({label}).",
                data=data,
                start_ns=start_ns,
            )

        cancel_match = _TIMER_CANCEL_RE.fullmatch(normalized)
        if cancel_match:
            query = cancel_match.group(1) or ""
            tier, count = await self._run_gated(
                tool_name="timer_cancel",
                args={"query": query},
                session_id=session_id,
                summary="Cancel active timers",
                fn=lambda: self.timers.cancel_timer(query),
            )
            return self._result(
                matched=True,
                intent="timer_cancel",
                tier=tier,
                reply=f"Cancelled {count} timer(s).",
                data={"cancelled": count},
                start_ns=start_ns,
            )

        if _STOP_RE.fullmatch(normalized):
            stop_fn = self._handlers.stop_fn or (lambda: "Stopped active execution.")
            tier, stop_msg = await self._run_gated(
                tool_name="stop",
                args={},
                session_id=session_id,
                summary="Stop active actions",
                fn=stop_fn,
            )
            return self._result(
                matched=True,
                intent="stop",
                tier=tier,
                reply=str(stop_msg),
                start_ns=start_ns,
            )

        if _UNDO_RE.fullmatch(normalized):
            undo_fn = self._handlers.undo_fn
            journal = self._undo_journal

            async def _exec_undo() -> dict[str, Any]:
                if undo_fn is not None:
                    raw = undo_fn()
                    if inspect.isawaitable(raw):
                        raw = await raw
                    if isinstance(raw, UndoResult):
                        return raw.to_dict()
                    if isinstance(raw, dict):
                        return dict(raw)
                    return {"ok": True, "message": str(raw)}
                if journal is not None:
                    return (await journal.undo_last()).to_dict()
                return {
                    "ok": False,
                    "error_code": "UNDO_UNAVAILABLE",
                    "message": "No undo journal or handler configured.",
                }

            tier, undo_out = await self._run_gated(
                tool_name="fast_path",
                args={"intent": "undo"},
                session_id=session_id,
                summary="Undo last reversible action",
                fn=_exec_undo,
            )
            undo_data = dict(undo_out) if isinstance(undo_out, dict) else {"ok": True}
            undo_reply = str(undo_data.get("message") or "Undo completed.")
            return self._result(
                matched=True,
                intent="undo",
                tier=tier,
                reply=undo_reply,
                data=undo_data,
                start_ns=start_ns,
            )

        if _LABEL_RE.fullmatch(normalized):
            label_fn = self._handlers.label_fn or (lambda: "Showing numbered screen labels.")
            tier, label_msg = await self._run_gated(
                tool_name="show_labels",
                args={},
                session_id=session_id,
                summary="Show numbered screen labels",
                fn=label_fn,
            )
            return self._result(
                matched=True,
                intent="show_labels",
                tier=tier,
                reply=str(label_msg),
                data={"action": "show_labels"},
                start_ns=start_ns,
            )

        if _HIDE_LABELS_RE.fullmatch(normalized):
            hide_fn = self._handlers.hide_label_fn or (lambda: "Numbered labels hidden.")
            tier, hide_msg = await self._run_gated(
                tool_name="hide_labels",
                args={},
                session_id=session_id,
                summary="Hide numbered screen labels",
                fn=hide_fn,
            )
            return self._result(
                matched=True,
                intent="hide_labels",
                tier=tier,
                reply=str(hide_msg),
                data={"action": "hide_labels"},
                start_ns=start_ns,
            )

        click_num_match = _CLICK_NUMBER_RE.fullmatch(normalized)
        if click_num_match and self._handlers.click_number_fn is not None:
            num = int(click_num_match.group(1))
            if 1 <= num <= 250:
                resolved_label = ""
                if self._handlers.resolve_number_label_fn is not None:
                    resolved_label = str(self._handlers.resolve_number_label_fn(num) or "").strip()
                click_summary = (
                    f"Click #{num} ({resolved_label})"
                    if resolved_label
                    else f"Click control #{num}"
                )
                is_red_target = bool(
                    resolved_label and _DESTRUCTIVE_LABEL_RE.search(resolved_label)
                )
                click_fn = self._handlers.click_number_fn

                def _exec_click_num(
                    fn: Callable[[int], Awaitable[str] | str] = click_fn,
                    target_num: int = num,
                ) -> Awaitable[str] | str:
                    return fn(target_num)

                req = ExecutionRequest(
                    tool_name="click_number",
                    tier_level=1,
                    args={"number": num, "label": resolved_label},
                    session_id=session_id,
                    source="fast_path",
                    summary=click_summary,
                )
                exec_res = await self._gate.gate_and_execute(
                    req,
                    _exec_click_num,
                    min_tier=SafetyTier.RED if is_red_target else None,
                )
                return self._result(
                    matched=True,
                    intent="click_number",
                    tier=exec_res.safety_tier,
                    reply=str(exec_res.output),
                    data={"number": num, "label": resolved_label},
                    start_ns=start_ns,
                )

        if _ALLOW_AMBER_RE.fullmatch(normalized) and self._handlers.allow_amber_fn is not None:
            amber_fn = self._handlers.allow_amber_fn
            try:
                sig_params = inspect.signature(amber_fn).parameters
                accepts_source = "source" in sig_params or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values()
                )
            except (TypeError, ValueError):
                accepts_source = False
            allow_out = amber_fn(source=source) if accepts_source else amber_fn()
            allow_data = (
                await allow_out if inspect.isawaitable(allow_out) else allow_out
            )
            payload_dict = (
                dict(allow_data)
                if isinstance(allow_data, dict)
                else {"confirmed": bool(allow_data)}
            )
            if payload_dict.get("passthrough"):
                return self._result(
                    matched=False,
                    intent="",
                    tier=SafetyTier.GREEN,
                    reply="",
                    start_ns=start_ns,
                )
            reply_msg = str(
                payload_dict.get("message")
                or (
                    "Confirmed Amber countdown action."
                    if payload_dict.get("confirmed")
                    else "No Amber countdown action is waiting."
                )
            )
            return self._result(
                matched=True,
                intent="allow_amber",
                tier=SafetyTier.GREEN,
                reply=reply_msg,
                data=payload_dict,
                start_ns=start_ns,
            )

        if _SCREENSHOT_RE.fullmatch(normalized):
            active_title = ""
            if self._handlers.active_window_title_fn is not None:
                active_title = str(self._handlers.active_window_title_fn() or "")
            if active_title and _SENSITIVE_CAPTURE_RE.search(active_title):
                raise FastPathError(
                    f"Screen capture blocked while sensitive window '{active_title}' is active.",
                    error_code="PRIVACY_BLOCKED",
                )
            shot_fn = self._handlers.screenshot_fn or (
                lambda: _default_capture_screenshot(self._handlers.workspace_dir)
            )
            tier, shot_out = await self._run_gated(
                tool_name="screenshot",
                args={},
                session_id=session_id,
                summary="Capture screenshot",
                fn=shot_fn,
            )
            if isinstance(shot_out, dict):
                shot_data = dict(shot_out)
                shot_reply = str(shot_out.get("message") or "Saved screenshot.")
            else:
                shot_reply = str(shot_out)
                shot_data = {"message": shot_reply}
            return self._result(
                matched=True,
                intent="screenshot",
                tier=tier,
                reply=shot_reply,
                data=shot_data,
                start_ns=start_ns,
            )

        rec_match = _RECORD_RE.fullmatch(normalized)
        if rec_match:
            seconds = int(rec_match.group(1) or "5")
            if seconds < 1 or seconds > _MAX_RECORD_SECONDS:
                raise FastPathError(
                    f"Recording duration must be between 1 and {_MAX_RECORD_SECONDS} seconds.",
                    error_code="INVALID_RECORD_DURATION",
                )
            rec_fn = self._handlers.record_fn
            exec_rec: Callable[[], Any] = (
                (lambda: rec_fn(seconds))
                if rec_fn is not None
                else (lambda: {"seconds": seconds, "message": f"Recorded {seconds}s snippet."})
            )
            tier, rec_out = await self._run_gated(
                tool_name="record_snippet",
                args={"seconds": seconds},
                session_id=session_id,
                summary=f"Record {seconds}s snippet",
                fn=exec_rec,
            )
            if isinstance(rec_out, dict):
                rec_data = {"seconds": seconds, **rec_out}
                rec_reply = str(rec_out.get("message") or f"Recorded {seconds}s snippet.")
            else:
                rec_reply = str(rec_out)
                rec_data = {"seconds": seconds}
            return self._result(
                matched=True,
                intent="record_snippet",
                tier=tier,
                reply=rec_reply,
                data=rec_data,
                start_ns=start_ns,
            )

        # --- Yellow Reversible Media & Local System Intents (Audit-Logged + Non-Blocking Toast) ---
        for pattern, action, intent_name, summary in _MEDIA_CONTROL_SPECS:
            if pattern.fullmatch(normalized):
                ctrl_fn = (
                    self._handlers.media_control_fn
                    or self._get_spotify_controller().control
                )

                def _exec_media_ctrl(
                    fn: Callable[[str], Awaitable[str] | str] = ctrl_fn,
                    act: str = action,
                ) -> Awaitable[str] | str:
                    return fn(act)

                tier, msg = await self._run_gated(
                    tool_name=intent_name,
                    args={"action": action},
                    session_id=session_id,
                    summary=summary,
                    fn=_exec_media_ctrl,
                )
                return self._result(
                    matched=True,
                    intent=intent_name,
                    tier=tier,
                    reply=str(msg),
                    start_ns=start_ns,
                )

        spotify_query = _extract_spotify_query(normalized)
        if spotify_query is not None:
            play_fn = (
                self._handlers.spotify_play_fn
                or self._get_spotify_controller().play_text
            )

            def _exec_spotify_play(
                fn: Callable[[str], Awaitable[str] | str] = play_fn,
                q: str = spotify_query,
            ) -> Awaitable[str] | str:
                return fn(q)

            tier, msg = await self._run_gated(
                tool_name="spotify_play",
                args={"query": spotify_query},
                session_id=session_id,
                summary=f"Play '{spotify_query}' on Spotify",
                fn=_exec_spotify_play,
            )
            return self._result(
                matched=True,
                intent="spotify_play",
                tier=tier,
                reply=str(msg),
                data={"query": spotify_query},
                start_ns=start_ns,
            )

        scroll_match = _SCROLL_RE.fullmatch(normalized)
        if scroll_match:
            direction = scroll_match.group(1).strip().lower()
            amount = max(1, min(100, int(scroll_match.group(2) or "3")))
            scroll_fn = self._handlers.scroll_fn
            exec_scroll: Callable[[], Any] = (
                (lambda: asyncio.to_thread(scroll_fn, direction, amount))
                if scroll_fn is scroll_mouse_win32
                else (lambda: scroll_fn(direction, amount))
            )
            tier, scroll_msg = await self._run_gated(
                tool_name="scroll",
                args={"direction": direction, "amount": amount},
                session_id=session_id,
                summary=f"Scroll {direction} ({amount})",
                fn=exec_scroll,
            )
            self._session_context[session_id] = (
                "scroll",
                {"direction": direction, "amount": amount},
                time.monotonic(),
            )
            return self._result(
                matched=True,
                intent="scroll",
                tier=tier,
                reply=str(scroll_msg),
                data={"direction": direction, "amount": amount},
                start_ns=start_ns,
            )

        if _MORE_RE.fullmatch(normalized):
            ctx = self._session_context.get(session_id)
            if ctx is not None and (time.monotonic() - ctx[2]) <= _FOLLOWUP_TTL_S:
                ctx_intent, ctx_args, _ = ctx
                if ctx_intent == "scroll":
                    direction = str(ctx_args["direction"])
                    prev_amount = int(ctx_args["amount"])
                    is_little = "little" in normalized.lower() or "bit" in normalized.lower()
                    next_amount = max(1, prev_amount // 2) if is_little else prev_amount
                    scroll_fn = self._handlers.scroll_fn
                    exec_more_scroll: Callable[[], Any] = (
                        (lambda: asyncio.to_thread(scroll_fn, direction, next_amount))
                        if scroll_fn is scroll_mouse_win32
                        else (lambda: scroll_fn(direction, next_amount))
                    )
                    tier, scroll_msg = await self._run_gated(
                        tool_name="scroll",
                        args={"direction": direction, "amount": next_amount},
                        session_id=session_id,
                        summary=f"Scroll {direction} ({next_amount})",
                        fn=exec_more_scroll,
                    )
                    self._session_context[session_id] = (
                        "scroll",
                        {"direction": direction, "amount": next_amount},
                        time.monotonic(),
                    )
                    return self._result(
                        matched=True,
                        intent="scroll",
                        tier=tier,
                        reply=str(scroll_msg),
                        data={"direction": direction, "amount": next_amount, "follow_up": True},
                        start_ns=start_ns,
                    )
                if ctx_intent == "volume":
                    delta = 5 if ctx_args.get("direction") == "up" else -5

                    def _vol_step() -> int:
                        curr = self._handlers.get_volume_fn()
                        return self._handlers.set_volume_fn(max(0, min(100, curr + delta)))

                    tool_n = "volume_up" if delta > 0 else "volume_down"
                    tier, level = await self._run_gated(
                        tool_name=tool_n,
                        args={"delta": delta},
                        session_id=session_id,
                        summary=f"Adjust volume by {delta}%",
                        fn=_vol_step,
                    )
                    self._session_context[session_id] = (
                        "volume",
                        {"direction": ctx_args.get("direction")},
                        time.monotonic(),
                    )
                    return self._result(
                        matched=True,
                        intent=tool_n,
                        tier=tier,
                        reply=f"Master volume set to {level}%.",
                        data={"level": level, "follow_up": True},
                        start_ns=start_ns,
                    )

        press_match = _PRESS_RE.fullmatch(normalized)
        if press_match:
            combo = _normalize_press_combo(press_match.group(1))
            if combo is not None:
                press_fn = self._handlers.press_key_fn
                exec_press: Callable[[], Any] = (
                    (lambda: asyncio.to_thread(press_fn, combo))
                    if press_fn is send_win32_hotkey
                    else (lambda: press_fn(combo))
                )
                tier, press_msg = await self._run_gated(
                    tool_name="press_key",
                    args={"keys": combo},
                    session_id=session_id,
                    summary=f"Press key '{combo}'",
                    fn=exec_press,
                )
                return self._result(
                    matched=True,
                    intent="press_key",
                    tier=tier,
                    reply=str(press_msg),
                    data={"keys": combo},
                    start_ns=start_ns,
                )

        # --- Yellow Reversible Local System Intents (Audit-Logged + Non-Blocking Toast) ---
        if _MUTE_RE.fullmatch(normalized):
            tier, _ = await self._run_gated(
                tool_name="mute",
                args={"muted": True},
                session_id=session_id,
                summary="Mute system volume",
                fn=lambda: self._handlers.set_mute_fn(True),
            )
            return self._result(
                matched=True, intent="mute", tier=tier, reply="Volume muted.", start_ns=start_ns
            )

        if _UNMUTE_RE.fullmatch(normalized):
            tier, _ = await self._run_gated(
                tool_name="unmute",
                args={"muted": False},
                session_id=session_id,
                summary="Unmute system volume",
                fn=lambda: self._handlers.set_mute_fn(False),
            )
            return self._result(
                matched=True,
                intent="unmute",
                tier=tier,
                reply="Volume unmuted.",
                start_ns=start_ns,
            )

        if _VOL_UP_RE.fullmatch(normalized):
            def _vol_up() -> int:
                curr = self._handlers.get_volume_fn()
                return self._handlers.set_volume_fn(min(100, curr + 10))

            tier, level = await self._run_gated(
                tool_name="volume_up",
                args={"delta": 10},
                session_id=session_id,
                summary="Increase volume by 10%",
                fn=_vol_up,
            )
            self._session_context[session_id] = ("volume", {"direction": "up"}, time.monotonic())
            return self._result(
                matched=True,
                intent="volume_up",
                tier=tier,
                reply=f"Master volume set to {level}%.",
                data={"level": level},
                start_ns=start_ns,
            )

        if _VOL_DOWN_RE.fullmatch(normalized):
            def _vol_down() -> int:
                curr = self._handlers.get_volume_fn()
                return self._handlers.set_volume_fn(max(0, curr - 10))

            tier, level = await self._run_gated(
                tool_name="volume_down",
                args={"delta": -10},
                session_id=session_id,
                summary="Decrease volume by 10%",
                fn=_vol_down,
            )
            self._session_context[session_id] = ("volume", {"direction": "down"}, time.monotonic())
            return self._result(
                matched=True,
                intent="volume_down",
                tier=tier,
                reply=f"Master volume set to {level}%.",
                data={"level": level},
                start_ns=start_ns,
            )

        vol_set_match = _VOL_SET_RE.fullmatch(normalized)
        if vol_set_match:
            target = max(0, min(100, int(vol_set_match.group(1))))
            tier, level = await self._run_gated(
                tool_name="set_volume",
                args={"level": target},
                session_id=session_id,
                summary=f"Set volume to {target}%",
                fn=lambda: self._handlers.set_volume_fn(target),
            )
            return self._result(
                matched=True,
                intent="set_volume",
                tier=tier,
                reply=f"Master volume set to {level}%.",
                data={"level": level},
                start_ns=start_ns,
            )

        if _LOCK_RE.fullmatch(normalized):
            tier, _ = await self._run_gated(
                tool_name="lock_screen",
                args={},
                session_id=session_id,
                summary="Lock workstation screen",
                fn=self._handlers.lock_screen_fn,
            )
            return self._result(
                matched=True,
                intent="lock_screen",
                tier=tier,
                reply="Workstation locked.",
                start_ns=start_ns,
            )

        open_match = _OPEN_APP_RE.fullmatch(normalized)
        if open_match:
            raw_app_name = open_match.group(1).strip().lower()
            app_name = _FRIENDLY_APP_ALIASES.get(raw_app_name, raw_app_name)
            if app_name not in APP_ALLOWLIST:
                return self._result(
                    matched=False,
                    intent="",
                    tier=SafetyTier.GREEN,
                    reply="",
                    start_ns=start_ns,
                )
            launch_fn = self._handlers.launch_app_fn
            exec_launch: Callable[[], Any] = (
                (lambda: asyncio.to_thread(launch_fn, app_name))
                if launch_fn is launch_allowlisted_app
                else (lambda: launch_fn(app_name))
            )
            tier, msg = await self._run_gated(
                tool_name="launch_app",
                args={"app": app_name},
                session_id=session_id,
                summary=f"Launch allowlisted app '{app_name}'",
                fn=exec_launch,
            )
            return self._result(
                matched=True,
                intent="launch_app",
                tier=tier,
                reply=str(msg),
                data={"app": app_name},
                start_ns=start_ns,
            )

        focus_match = _FOCUS_WINDOW_RE.fullmatch(normalized)
        if focus_match:
            title_query = focus_match.group(1).strip()
            if _COMPOUND_AND_RE.search(title_query):
                return self._result(
                    matched=False,
                    intent="",
                    tier=SafetyTier.GREEN,
                    reply="",
                    start_ns=start_ns,
                )
            focus_fn = self._handlers.focus_window_fn
            exec_focus: Callable[[], Any] = (
                (lambda: asyncio.to_thread(focus_fn, title_query))
                if focus_fn is focus_window_by_title
                else (lambda: focus_fn(title_query))
            )
            tier, focused_title = await self._run_gated(
                tool_name="focus_window",
                args={"title": title_query},
                session_id=session_id,
                summary=f"Focus window '{title_query}'",
                fn=exec_focus,
            )
            return self._result(
                matched=True,
                intent="focus_window",
                tier=tier,
                reply=f"Focused window: {focused_title}.",
                data={"title": focused_title},
                start_ns=start_ns,
            )

        # --- Phase 8 (#16): Natural-language scheduling (Red-gated for mutating actions) ---
        if self._on_schedule_cron is not None or self._on_schedule_trigger is not None:
            nl_spec = parse_nl_schedule(normalized, now=self._handlers.now_fn())
            if nl_spec is not None:
                if nl_spec.kind == "cron" and self._on_schedule_cron is not None:
                    cron_cb = self._on_schedule_cron

                    def _exec_cron_sched(
                        cb: Callable[[ParsedNLSchedule], Awaitable[Any] | Any] = cron_cb,
                        spec: ParsedNLSchedule = nl_spec,
                    ) -> Awaitable[Any] | Any:
                        return cb(spec)

                    sched_req = ExecutionRequest(
                        tool_name="schedule_cron",
                        tier_level=1,
                        args={
                            "schedule": nl_spec.schedule_expr,
                            "task": nl_spec.task_text,
                            "one_shot": nl_spec.one_shot,
                            "mutating": nl_spec.mutating,
                        },
                        session_id=session_id,
                        source="fast_path",
                        summary=nl_spec.summary,
                    )
                    exec_res = await self._gate.gate_and_execute(
                        sched_req,
                        _exec_cron_sched,
                        min_tier=SafetyTier.RED if nl_spec.mutating else None,
                    )
                    return self._result(
                        matched=True,
                        intent="schedule_cron",
                        tier=exec_res.safety_tier,
                        reply=f"Scheduled: {nl_spec.summary}.",
                        data={
                            "job_id": nl_spec.suggested_id,
                            "schedule_expr": nl_spec.schedule_expr,
                            "next_run_iso": nl_spec.next_run_iso,
                            "one_shot": nl_spec.one_shot,
                            "mutating": nl_spec.mutating,
                        },
                        start_ns=start_ns,
                    )
                if nl_spec.kind == "trigger" and self._on_schedule_trigger is not None:
                    trig_cb = self._on_schedule_trigger

                    def _exec_trig_sched(
                        cb: Callable[[ParsedNLSchedule], Awaitable[Any] | Any] = trig_cb,
                        spec: ParsedNLSchedule = nl_spec,
                    ) -> Awaitable[Any] | Any:
                        return cb(spec)

                    trig_req = ExecutionRequest(
                        tool_name="schedule_trigger",
                        tier_level=1,
                        args={
                            "event_type": nl_spec.trigger_event,
                            "task": nl_spec.task_text,
                            "mutating": nl_spec.mutating,
                        },
                        session_id=session_id,
                        source="fast_path",
                        summary=nl_spec.summary,
                    )
                    exec_res = await self._gate.gate_and_execute(
                        trig_req,
                        _exec_trig_sched,
                        min_tier=SafetyTier.RED if nl_spec.mutating else None,
                    )
                    return self._result(
                        matched=True,
                        intent="schedule_trigger",
                        tier=exec_res.safety_tier,
                        reply=f"Trigger ready: {nl_spec.summary}.",
                        data={
                            "rule_id": nl_spec.suggested_id,
                            "event_type": nl_spec.trigger_event,
                            "mutating": nl_spec.mutating,
                        },
                        start_ns=start_ns,
                    )

        # --- Red-Tier OS Intents (Pause on SafetyGate asyncio.Event until PWA Approve) ---
        delete_target: str | None = None
        del_explicit = _DELETE_FILE_EXPLICIT_RE.fullmatch(normalized)
        if del_explicit:
            raw_target = del_explicit.group(1).strip()
            is_quoted = (
                len(raw_target) >= 2
                and raw_target[0] == raw_target[-1]
                and raw_target[0] in {"'", '"', "`"}
            )
            candidate_target = raw_target[1:-1].strip() if is_quoted else raw_target
            if (
                candidate_target
                and not _COMPOUND_AND_RE.search(candidate_target)
                and (
                    is_quoted
                    or (
                        candidate_target.lower() not in _VAGUE_DELETE_NOUNS
                        and not _WORKSPACE_SCOPE_FILLER_RE.fullmatch(candidate_target)
                    )
                )
            ):
                delete_target = candidate_target
        else:
            del_path = _DELETE_PATH_RE.fullmatch(normalized)
            if del_path:
                quoted = del_path.group(1) or del_path.group(2) or del_path.group(3)
                bare = del_path.group(4)
                workspace_scoped = bool(del_path.group(5))
                if quoted:
                    delete_target = quoted.strip()
                elif bare:
                    bare_clean = bare.strip()
                    if (
                        "." in bare_clean
                        or "/" in bare_clean
                        or "\\" in bare_clean
                        or (workspace_scoped and bare_clean.lower() not in _VAGUE_DELETE_NOUNS)
                    ):
                        delete_target = bare_clean

        if delete_target:
            delete_fn = self._handlers.delete_file_fn or (
                lambda p: delete_workspace_item(p, workspace_dir=self._handlers.workspace_dir)
            )
            tier, del_msg = await self._run_gated(
                tool_name="delete_file",
                args={"path": delete_target},
                session_id=session_id,
                summary=f"Delete workspace file '{delete_target}'",
                fn=lambda: delete_fn(delete_target),
            )
            return self._result(
                matched=True,
                intent="delete_file",
                tier=tier,
                reply=str(del_msg),
                data={"path": delete_target},
                start_ns=start_ns,
            )

        shell_match = _RUN_SHELL_RE.fullmatch(normalized)
        if shell_match:
            engine_raw = shell_match.group(1).strip().lower()
            cmd_text = shell_match.group(2).strip()
            tool_name = (
                "powershell"
                if engine_raw in {"powershell", "pwsh"}
                else "cmd"
                if engine_raw == "cmd"
                else "run_shell"
            )
            shell_fn = self._handlers.run_shell_fn or (
                lambda eng, cmd: run_shell_command(
                    eng, cmd, workspace_dir=self._handlers.workspace_dir
                )
            )
            tier, shell_out = await self._run_gated(
                tool_name=tool_name,
                args={"engine": engine_raw, "command": cmd_text},
                session_id=session_id,
                summary=f"Run {engine_raw}: {cmd_text[:80]}",
                fn=lambda: shell_fn(engine_raw, cmd_text),
            )
            return self._result(
                matched=True,
                intent=tool_name,
                tier=tier,
                reply=str(shell_out),
                data={"engine": engine_raw, "command": cmd_text},
                start_ns=start_ns,
            )

        return self._result(
            matched=False,
            intent="",
            tier=SafetyTier.GREEN,
            reply="",
            start_ns=start_ns,
        )


async def try_fast_path(
    raw_text: str,
    *,
    router: FastPathRouter,
    session_id: str = "default",
) -> FastPathResult:
    """Convenience entrypoint delegating to `FastPathRouter.handle()`."""
    return await router.handle(raw_text, session_id=session_id)
