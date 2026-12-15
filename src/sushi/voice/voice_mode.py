"""Mutually exclusive voice mode state machine (ONE_SHOT vs LIVE_DUPLEX)."""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Any, Literal

from sushi.voice.audio_bus import AudioBus, AudioBusMode

logger = logging.getLogger(__name__)

_ENTER_LIVE_RE = re.compile(
    r"\b(?:enter|start|open|enable|switch\s+to)\s+(?:live|jarvis)\s+mode\b",
    re.IGNORECASE,
)
_EXIT_LIVE_RE = re.compile(
    r"\b(?:exit|stop|leave|close|end|quit)\s+(?:live|jarvis)\s+mode\b",
    re.IGNORECASE,
)
_SHORT_BARGE_IN_WORDS = frozenset(
    {"stop", "pause", "cancel", "quiet", "shut up", "ruko", "band karo"}
)


class VoiceMode(StrEnum):
    """Mutually exclusive voice session modes."""

    IDLE = "idle"
    ONE_SHOT = "one_shot"
    LIVE_DUPLEX = "live_duplex"


def parse_voice_mode_command(
    text: str,
) -> Literal["enter_live", "exit_live", "barge_in"] | None:
    """Detect explicit mode-switch or short barge-in voice commands."""
    cleaned = re.sub(r"[^\w\s]", " ", text or "").strip().lower()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return None
    if _EXIT_LIVE_RE.search(cleaned):
        return "exit_live"
    if _ENTER_LIVE_RE.search(cleaned):
        return "enter_live"
    if cleaned in _SHORT_BARGE_IN_WORDS:
        return "barge_in"
    return None


async def _maybe_await(res: Any) -> Any:
    if inspect.isawaitable(res):
        return await res
    return res


class VoiceModeController:
    """Coordinator enforcing strict mutual exclusion between ONE_SHOT and LIVE_DUPLEX."""

    def __init__(
        self,
        *,
        audio_bus: AudioBus,
        wake_armed_fn: Callable[[], bool] | None = None,
        start_live_fn: Callable[[], Awaitable[Any] | Any] | None = None,
        stop_live_fn: Callable[[], Awaitable[Any] | Any] | None = None,
        barge_in_fn: Callable[[str], Awaitable[Any] | Any] | None = None,
        on_mode_changed: Callable[[VoiceMode, str], Awaitable[Any] | Any] | None = None,
    ) -> None:
        self._audio_bus = audio_bus
        self._wake_armed_fn = wake_armed_fn or (lambda: True)
        self._start_live_fn = start_live_fn
        self._stop_live_fn = stop_live_fn
        self._barge_in_fn = barge_in_fn
        self._on_mode_changed = on_mode_changed
        self._mode = VoiceMode.IDLE
        self._source = ""
        self._lock = asyncio.Lock()

    @property
    def mode(self) -> VoiceMode:
        """Current active voice mode."""
        return self._mode

    @property
    def source(self) -> str:
        """Trigger source that initiated the current mode."""
        return self._source

    @property
    def mode_badge(self) -> str:
        """Compact uppercase UI/Pill mode badge."""
        if self._mode == VoiceMode.ONE_SHOT:
            return "[ONE-SHOT]"
        if self._mode == VoiceMode.LIVE_DUPLEX:
            return "[LIVE JARVIS]"
        return "[IDLE]"

    def _idle_bus_mode(self) -> AudioBusMode:
        return AudioBusMode.PASSIVE_WAKE if self._wake_armed_fn() else AudioBusMode.MUTED

    async def _notify_changed(self) -> None:
        if self._on_mode_changed is not None:
            await _maybe_await(self._on_mode_changed(self._mode, self.mode_badge))

    async def start_one_shot(self, *, source: str = "mic_btn") -> VoiceMode:
        """Enter ONE_SHOT capture mode, tearing down LIVE_DUPLEX first if active."""
        async with self._lock:
            if self._mode == VoiceMode.LIVE_DUPLEX and self._stop_live_fn is not None:
                await _maybe_await(self._stop_live_fn())
            self._mode = VoiceMode.ONE_SHOT
            self._source = source
            self._audio_bus.set_mode(AudioBusMode.ACTIVE_STT)
            await self._notify_changed()
            return self._mode

    async def finish_one_shot(self) -> VoiceMode:
        """Auto-close the mic after a ONE_SHOT turn finishes (IDLE)."""
        async with self._lock:
            if self._mode == VoiceMode.ONE_SHOT:
                self._mode = VoiceMode.IDLE
                self._source = ""
                self._audio_bus.set_mode(self._idle_bus_mode())
                await self._notify_changed()
            return self._mode

    async def cancel_one_shot(self, *, reason: str = "pill_stop") -> VoiceMode:
        """Abort ONE_SHOT capture/playback immediately and close mic."""
        async with self._lock:
            if self._barge_in_fn is not None:
                await _maybe_await(self._barge_in_fn(reason))
            if self._mode == VoiceMode.ONE_SHOT:
                self._mode = VoiceMode.IDLE
                self._source = ""
                self._audio_bus.set_mode(self._idle_bus_mode())
                await self._notify_changed()
            return self._mode

    async def start_live_duplex(self, *, source: str = "live_btn") -> VoiceMode:
        """Enter persistent LIVE_DUPLEX mode, cancelling any active ONE_SHOT turn."""
        async with self._lock:
            if self._mode == VoiceMode.ONE_SHOT and self._barge_in_fn is not None:
                await _maybe_await(self._barge_in_fn("mode_switch"))
            self._mode = VoiceMode.LIVE_DUPLEX
            self._source = source
            if self._start_live_fn is not None:
                await _maybe_await(self._start_live_fn())
            await self._notify_changed()
            return self._mode

    async def stop_live_duplex(self) -> VoiceMode:
        """Exit LIVE_DUPLEX mode, flush playback, and restore passive/idle mic state."""
        async with self._lock:
            if self._stop_live_fn is not None:
                await _maybe_await(self._stop_live_fn())
            if self._mode == VoiceMode.LIVE_DUPLEX:
                self._mode = VoiceMode.IDLE
                self._source = ""
                self._audio_bus.set_mode(self._idle_bus_mode())
                await self._notify_changed()
            return self._mode

    async def sync_idle(self) -> VoiceMode:
        """Reset controller to IDLE when an underlying live session stops externally."""
        async with self._lock:
            self._mode = VoiceMode.IDLE
            self._source = ""
            self._audio_bus.set_mode(self._idle_bus_mode())
            await self._notify_changed()
            return self._mode
