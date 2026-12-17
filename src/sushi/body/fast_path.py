"""<50 ms pre-compiled regex fast-path router and in-process asyncio timer manager."""

from __future__ import annotations

import asyncio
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
    APP_ALLOWLIST,
    OSPrimitiveError,
    delete_workspace_item,
    focus_window_by_title,
    get_master_volume,
    launch_allowlisted_app,
    lock_workstation,
    run_shell_command,
    scroll_mouse_win32,
    set_action_speed,
    set_master_volume,
    set_mute,
)
from sushi.body.safety import ExecutionRequest, SafetyGate, SafetyTier
from sushi.body.spotify_fast import SpotifyFastController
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
_STOP_RE = re.compile(
    r"^(?:stop(?:\s+now)?|abort|halt|cancel|ruko)$",
    re.IGNORECASE,
)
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


class FastPathRouter:
    """Deterministic <50 ms pre-LLM regex router wired through `SafetyGate`."""

    def __init__(
        self,
        *,
        safety_gate: SafetyGate,
        handlers: OSHandlers | None = None,
        timers: TimerManager | None = None,
        spotify_controller: SpotifyFastController | None = None,
    ) -> None:
        self._gate = safety_gate
        self._handlers = handlers or OSHandlers()
        self.timers = timers or TimerManager()
        self._default_spotify: SpotifyFastController | None = spotify_controller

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

    async def handle(self, raw_text: str, *, session_id: str = "default") -> FastPathResult:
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
            return self._result(
                matched=True,
                intent="scroll",
                tier=tier,
                reply=str(scroll_msg),
                data={"direction": direction, "amount": amount},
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
            app_name = open_match.group(1).strip().lower()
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
