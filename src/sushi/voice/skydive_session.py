"""Sushi Skydive Mode: <=1 FPS smart-diff vision, 16 kHz audio & NON_BLOCKING steering."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import io
import logging
import os
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

from sushi.body.desktop_tools import DesktopToolDispatcher, ToolCallOutcome
from sushi.body.safety import ExecutionRequest, SafetyGate, SafetyTier
from sushi.body.vision_grounding import _SENSITIVE_WINDOW_RE
from sushi.core.config import SushiConfig, validate_model_allowed
from sushi.core.privacy_guard import PrivacyBlockedError, PrivacyRouterGuard
from sushi.core.redaction import redact_secrets
from sushi.presence.pill import PresencePillProtocol
from sushi.presence.red_modal import NativeRedModal
from sushi.presence.tray import PresenceState, TrayControllerProtocol
from sushi.voice.audio_bus import AudioBus, BargeInEvent
from sushi.voice.clap_vad import SileroVadGate
from sushi.voice.live_session import (
    DEFAULT_SLIDING_WINDOW_TOKENS,
    ConnectFactory,
    LiveSessionConfig,
    LiveVoiceError,
    LiveVoiceSession,
    _default_genai_connect,
    _select_screen_privacy_title,
)
from sushi.voice.reaper import IdleModelReaper

if TYPE_CHECKING:
    from sushi.body.fast_path import FastPathRouter
    from sushi.voice.live_session import _FallbackTtsProtocol
    from sushi.voice.stt_engine import OfflineSttEngineProtocol

logger = logging.getLogger(__name__)

SKYDIVE_MAX_WIDTH = 960
SKYDIVE_MAX_HEIGHT = 540
SKYDIVE_MAX_JPEG_BYTES = 60 * 1024
SKYDIVE_MAX_SESSION_DURATION_S = 7200.0  # 2-hour resumption-backed continuous session
SKYDIVE_DEFAULT_MAX_RECONNECTS = 12
SKYDIVE_OVERLAY_TOOLS: frozenset[str] = frozenset(
    {
        "annotate_screen",
        "show_overlay_text",
        "clear_overlay",
        "coach_highlight",
        "coach_text",
        "coach_clear",
    }
)


class SkydiveState(StrEnum):
    """Live operational states streamed to Stage 8 Thinking pill and Ambient Pill."""

    IDLE = "IDLE"
    SKYDIVE_WATCHING = "SKYDIVE_WATCHING"
    SKYDIVE_ACTING = "SKYDIVE_ACTING"
    SKYDIVE_COACHING = "SKYDIVE_COACHING"
    SKYDIVE_RESUMING = "SKYDIVE_RESUMING"


class SkydiveInputMode(StrEnum):
    """Input channels supported inside a single active `SkydiveSession`."""

    VOICE = "voice"
    TEXT = "text"


@dataclass(frozen=True, slots=True)
class SkydiveSessionConfig(LiveSessionConfig):
    """Validated configuration for `SkydiveSession`."""

    proactive_video: bool = True
    input_mode: SkydiveInputMode = SkydiveInputMode.VOICE
    silent_overlay_reply: bool = False
    system_instruction: str = (
        "You are Sushi in Skydive Mode: a fast, real-time Windows desktop copilot. "
        "You continuously see the user's screen and hear or read their steering instructions. "
        "Use NON_BLOCKING desktop and overlay tools cleanly, obey mid-task corrections "
        "immediately, and report only verified tool results."
    )

    @classmethod
    def from_sushi_config(
        cls,
        cfg: SushiConfig,
        *,
        session_id: str = "skydive",
        max_reconnects: int = SKYDIVE_DEFAULT_MAX_RECONNECTS,
        max_duration_s: float = SKYDIVE_MAX_SESSION_DURATION_S,
        input_mode: SkydiveInputMode = SkydiveInputMode.VOICE,
        silent_overlay_reply: bool = False,
    ) -> SkydiveSessionConfig:
        """Build a `SkydiveSessionConfig` from `SushiConfig` with banned-model checks."""
        validate_model_allowed(cfg.live_model, provider="gemini")
        return cls(
            model=cfg.live_model,
            api_key=cfg.gemini_api_key,
            duplex=True,
            screen_fps=min(1.0, max(0.1, float(cfg.live_screen_fps))),
            max_duration_s=max(1.0, float(max_duration_s)),
            max_reconnects=max(0, int(max_reconnects)),
            sliding_window_trigger_tokens=DEFAULT_SLIDING_WINDOW_TOKENS,
            approval_ttl_s=float(cfg.approval_ttl_s),
            session_id=session_id,
            proactive_video=True,
            input_mode=input_mode,
            silent_overlay_reply=silent_overlay_reply,
        )


def _skydive_tool_schemas() -> list[dict[str, Any]]:
    """Return all Tier-0, desktop action, Red-gated, and Stage 10 overlay tools as NON_BLOCKING."""
    schemas: list[dict[str, Any]] = [
        {
            "name": "fast_path",
            "description": (
                "Execute a Tier-0 local fast-path command "
                "(time, battery, timer, system status, media)."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {"command": {"type": "STRING"}},
                "required": ["command"],
            },
        },
        {
            "name": "launch_app",
            "description": "Launch an allowlisted local Windows application.",
            "parameters": {
                "type": "OBJECT",
                "properties": {"app": {"type": "STRING"}},
                "required": ["app"],
            },
        },
        {
            "name": "focus_window",
            "description": "Focus an open desktop window by title.",
            "parameters": {
                "type": "OBJECT",
                "properties": {"title": {"type": "STRING"}},
                "required": ["title"],
            },
        },
        {"name": "list_windows", "description": "List visible desktop windows."},
        {"name": "get_desktop_state", "description": "Inspect visible Windows desktop UIA state."},
        {
            "name": "click",
            "description": "Click a UI element by label or screen coordinates.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "label": {"type": "STRING"},
                    "x": {"type": "INTEGER"},
                    "y": {"type": "INTEGER"},
                    "window_title": {"type": "STRING"},
                },
            },
        },
        {
            "name": "double_click",
            "description": "Double-click a UI element or screen coordinates.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "label": {"type": "STRING"},
                    "x": {"type": "INTEGER"},
                    "y": {"type": "INTEGER"},
                    "window_title": {"type": "STRING"},
                },
            },
        },
        {
            "name": "move_mouse",
            "description": "Smoothly move cursor to screen coordinates (x, y).",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "x": {"type": "INTEGER"},
                    "y": {"type": "INTEGER"},
                    "speed": {"type": "STRING"},
                    "window_title": {"type": "STRING"},
                },
                "required": ["x", "y"],
            },
        },
        {
            "name": "type",
            "description": "Type text into a target control or focused window.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "text": {"type": "STRING"},
                    "target": {"type": "STRING"},
                    "window_title": {"type": "STRING"},
                },
                "required": ["text"],
            },
        },
        {
            "name": "hotkey",
            "description": "Press a keyboard shortcut such as ctrl+c or alt+tab.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "keys": {"type": "STRING"},
                    "window_title": {"type": "STRING"},
                },
                "required": ["keys"],
            },
        },
        {
            "name": "scroll",
            "description": "Scroll up or down in the active or named window.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "direction": {"type": "STRING"},
                    "amount": {"type": "INTEGER"},
                    "window_title": {"type": "STRING"},
                },
            },
        },
        {"name": "get_volume", "description": "Read system audio output volume."},
        {
            "name": "set_volume",
            "description": "Set system audio output volume (0-100).",
            "parameters": {
                "type": "OBJECT",
                "properties": {"level": {"type": "INTEGER"}},
                "required": ["level"],
            },
        },
        {"name": "mute", "description": "Mute system audio."},
        {"name": "unmute", "description": "Unmute system audio."},
        {"name": "read_clipboard", "description": "Read current clipboard text."},
        {
            "name": "write_clipboard",
            "description": "Write text to system clipboard.",
            "parameters": {
                "type": "OBJECT",
                "properties": {"text": {"type": "STRING"}},
                "required": ["text"],
            },
        },
        {
            "name": "wait",
            "description": "Wait briefly for UI transition (<= 5 seconds).",
            "parameters": {
                "type": "OBJECT",
                "properties": {"seconds": {"type": "NUMBER"}},
            },
        },
        {
            "name": "annotate_screen",
            "description": "Draw a non-intrusive click-through circle, box, or arrow on screen.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "kind": {"type": "STRING"},
                    "x": {"type": "INTEGER"},
                    "y": {"type": "INTEGER"},
                    "x1": {"type": "INTEGER"},
                    "y1": {"type": "INTEGER"},
                    "x2": {"type": "INTEGER"},
                    "y2": {"type": "INTEGER"},
                    "radius": {"type": "INTEGER"},
                    "label": {"type": "STRING"},
                    "color": {"type": "STRING"},
                },
            },
        },
        {
            "name": "show_overlay_text",
            "description": "Display a concise floating on-screen text card without stealing focus.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "text": {"type": "STRING"},
                    "position": {"type": "STRING"},
                    "bg_color": {"type": "STRING"},
                    "text_color": {"type": "STRING"},
                    "ttl_ms": {"type": "INTEGER"},
                },
                "required": ["text"],
            },
        },
        {"name": "clear_overlay", "description": "Clear all on-screen annotations and text cards."},
        {
            "name": "coach_highlight",
            "description": (
                "Coach Mode: draw a click-through circle, box, or arrow over the target app "
                "without moving or clicking the mouse."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "kind": {"type": "STRING"},
                    "x": {"type": "INTEGER"},
                    "y": {"type": "INTEGER"},
                    "x1": {"type": "INTEGER"},
                    "y1": {"type": "INTEGER"},
                    "x2": {"type": "INTEGER"},
                    "y2": {"type": "INTEGER"},
                    "radius": {"type": "INTEGER"},
                    "label": {"type": "STRING"},
                    "color": {"type": "STRING"},
                },
            },
        },
        {
            "name": "coach_text",
            "description": "Coach Mode: show a concise floating step callout on screen.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "text": {"type": "STRING"},
                    "position": {"type": "STRING"},
                    "bg_color": {"type": "STRING"},
                    "text_color": {"type": "STRING"},
                    "ttl_ms": {"type": "INTEGER"},
                },
                "required": ["text"],
            },
        },
        {
            "name": "coach_clear",
            "description": "Coach Mode: clear all on-screen highlights and callouts.",
        },
        {
            "name": "delete_file",
            "description": "Delete a workspace file (Red-tier SafetyGate approval required).",
            "parameters": {
                "type": "OBJECT",
                "properties": {"path": {"type": "STRING"}},
                "required": ["path"],
            },
        },
        {
            "name": "run_shell",
            "description": "Run a shell command (Red-tier SafetyGate approval required).",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "engine": {"type": "STRING"},
                    "command": {"type": "STRING"},
                },
                "required": ["command"],
            },
        },
    ]
    for decl in schemas:
        decl["behavior"] = "NON_BLOCKING"
    return schemas


def _compute_perceptual_block_hash(img: Any) -> str:
    """Compute fast 32x18 6-bit quantized grayscale block digest in memory."""
    grid = img.convert("L").resize((32, 18))
    try:
        quantized = bytes((px >> 2) for px in grid.tobytes())
        return hashlib.blake2b(quantized, digest_size=16).hexdigest()
    finally:
        grid.close()


def _encode_skydive_jpeg(img: Any) -> bytes:
    """Resize PIL image to fit within 960x540 and encode bounded JPEG in memory."""
    from sushi.native_core import encode_rgb_jpeg_bounded

    return encode_rgb_jpeg_bounded(
        img,
        max_width=SKYDIVE_MAX_WIDTH,
        max_height=SKYDIVE_MAX_HEIGHT,
        quality=78,
        max_jpeg_bytes=SKYDIVE_MAX_JPEG_BYTES,
    )


def _prepare_skydive_frame(raw_frame: bytes | Any) -> tuple[bytes, str]:
    """Decode (if bytes), compute perceptual block hash, and encode <=960x540 JPEG."""
    from PIL import Image

    if isinstance(raw_frame, (bytes, bytearray)):
        with Image.open(io.BytesIO(raw_frame)) as img:
            block_hash = _compute_perceptual_block_hash(img)
            jpeg_bytes = _encode_skydive_jpeg(img)
            return jpeg_bytes, block_hash
    block_hash = _compute_perceptual_block_hash(raw_frame)
    jpeg_bytes = _encode_skydive_jpeg(raw_frame)
    return jpeg_bytes, block_hash


def _load_native_screen_streamer() -> Any | None:
    """Return `sushi_native.screen_streamer` when compiled and not disabled."""
    if os.environ.get("SUSHI_DISABLE_RUST_NATIVE") == "1":
        return None
    try:
        import sushi_native

        return getattr(sushi_native, "screen_streamer", None)
    except ImportError:
        return None


class SkydiveScreenStreamer:
    """Smart-diff 1 FPS screen streamer backed by Rust GDI BitBlt with Python fallback."""

    def __init__(
        self,
        *,
        max_width: int = SKYDIVE_MAX_WIDTH,
        max_height: int = SKYDIVE_MAX_HEIGHT,
        quality: int = 72,
        max_jpeg_bytes: int = SKYDIVE_MAX_JPEG_BYTES,
        use_native: bool | None = None,
    ) -> None:
        from sushi.native_core import _PureScreenStreamerFallback

        self._native: Any | None = None
        if use_native is not False:
            mod = _load_native_screen_streamer()
            cls = getattr(mod, "NativeScreenStreamer", None) if mod is not None else None
            if cls is not None:
                self._native = cls(
                    max_width=max_width,
                    max_height=max_height,
                    quality=quality,
                    max_jpeg_bytes=max_jpeg_bytes,
                )
        self._fallback = (
            _PureScreenStreamerFallback(
                max_width=max_width,
                max_height=max_height,
                quality=quality,
                max_jpeg_bytes=max_jpeg_bytes,
            )
            if self._native is None
            else None
        )

    @property
    def uses_native(self) -> bool:
        """True when backed by compiled Rust `NativeScreenStreamer`."""
        return self._native is not None

    def capture_if_changed(self) -> bytes | None:
        """Capture primary screen and return bounded JPEG bytes only when pixels changed."""
        if self._native is not None:
            raw = self._native.capture_if_changed()
            return bytes(raw) if raw is not None else None
        assert self._fallback is not None
        return self._fallback.capture_if_changed()

    def process_bgra_if_changed(self, bgra: bytes, width: int, height: int) -> bytes | None:
        """Diff + downscale + JPEG-encode a BGRA frame; returns None when unchanged."""
        if self._native is not None:
            raw = self._native.process_bgra_if_changed(bgra, width, height)
            return bytes(raw) if raw is not None else None
        assert self._fallback is not None
        return self._fallback.process_bgra_if_changed(bgra, width, height)

    def reset(self) -> None:
        """Clear previous frame hash so the next capture emits a fresh JPEG."""
        if self._native is not None:
            self._native.reset()
        elif self._fallback is not None:
            self._fallback.reset()

    def close(self) -> None:
        """Release native GDI or fallback `mss` resources."""
        if self._native is not None:
            with contextlib.suppress(Exception):
                self._native.close()
        elif self._fallback is not None:
            with contextlib.suppress(Exception):
                self._fallback.close()


def _default_skydive_capture() -> tuple[bytes, str]:
    """Capture active monitor directly to bounded <=960x540 in-memory JPEG + privacy title."""
    import mss
    from PIL import Image

    title = _select_screen_privacy_title()
    with mss.mss() as sct:
        mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.rgb)
    try:
        return _encode_skydive_jpeg(img), title
    finally:
        img.close()


_ORIG_DEFAULT_SKYDIVE_CAPTURE = _default_skydive_capture


@dataclass(slots=True)
class _QueuedAction:
    call_id: str
    name: str
    args: dict[str, Any]
    started: bool = False
    cancelled: bool = False


class SkydiveSession(LiveVoiceSession):
    """Persistent Gemini Live vision+audio session with smart-diff, queue, and steering."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        audio_bus: AudioBus,
        reaper: IdleModelReaper,
        dispatcher: DesktopToolDispatcher,
        safety_gate: SafetyGate,
        presence_pill: PresencePillProtocol | None = None,
        tray_controller: TrayControllerProtocol | None = None,
        red_modal: NativeRedModal | None = None,
        privacy_guard: PrivacyRouterGuard | None = None,
        connect_factory: ConnectFactory | None = None,
        vad_gate: SileroVadGate | None = None,
        screen_capture_fn: Callable[[], tuple[bytes, str]] | None = None,
        screen_streamer: Any | None = None,
        offline_stt: OfflineSttEngineProtocol | None = None,
        offline_tts: _FallbackTtsProtocol | None = None,
        offline_reply_fn: Callable[[str], Awaitable[str]] | None = None,
        fast_path_router: FastPathRouter | None = None,
        overlay_handler: Callable[[str, dict[str, Any]], Awaitable[str] | str] | None = None,
        on_event: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
        on_output_audio: Callable[[bytes], Awaitable[None] | None] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        super().__init__(
            config=config,
            audio_bus=audio_bus,
            reaper=reaper,
            dispatcher=dispatcher,
            safety_gate=safety_gate,
            presence_pill=presence_pill,
            tray_controller=tray_controller,
            red_modal=red_modal,
            privacy_guard=privacy_guard,
            connect_factory=connect_factory or _default_genai_connect,
            vad_gate=vad_gate,
            screen_capture_fn=screen_capture_fn or _default_skydive_capture,
            offline_stt=offline_stt,
            offline_tts=offline_tts,
            offline_reply_fn=offline_reply_fn,
            on_event=on_event,
            on_output_audio=on_output_audio,
            clock=clock,
        )
        self._custom_screen_capture = screen_capture_fn is not None
        self._screen_streamer = screen_streamer
        self._owns_screen_streamer = False
        self._skydive_cfg = SkydiveSessionConfig.from_sushi_config(config)
        self._session_cfg = self._skydive_cfg
        self._fast_path_router = fast_path_router
        self._overlay_handler = overlay_handler

        self._skydive_state = SkydiveState.IDLE
        self._input_mode = self._skydive_cfg.input_mode
        self._silent_overlay_reply = bool(self._skydive_cfg.silent_overlay_reply)
        self._privacy_paused = False
        self._last_block_hash = ""
        self._action_queue: asyncio.Queue[_QueuedAction | None] = asyncio.Queue()
        self._pending_actions: deque[_QueuedAction] = deque()
        self._active_action: _QueuedAction | None = None
        self._queue_worker_task: asyncio.Task[None] | None = None

    @property
    def skydive_state(self) -> SkydiveState:
        """Current Skydive operational state."""
        return self._skydive_state

    @property
    def input_mode(self) -> SkydiveInputMode:
        """Current Skydive input mode (`voice` or `text`)."""
        return self._input_mode

    @property
    def silent_overlay_reply(self) -> bool:
        """True when spoken audio is suppressed in favor of silent on-screen text replies."""
        return self._silent_overlay_reply

    @property
    def privacy_paused(self) -> bool:
        """True while screen frame transmission is paused due to a sensitive window."""
        return self._privacy_paused

    def _set_skydive_state(self, state: SkydiveState, detail: str = "") -> None:
        self._skydive_state = state
        presence_map = {
            SkydiveState.IDLE: PresenceState.IDLE,
            SkydiveState.SKYDIVE_WATCHING: PresenceState.LISTENING,
            SkydiveState.SKYDIVE_ACTING: PresenceState.THINKING,
            SkydiveState.SKYDIVE_COACHING: PresenceState.SPEAKING,
            SkydiveState.SKYDIVE_RESUMING: PresenceState.THINKING,
        }
        label_map = {
            SkydiveState.IDLE: "Ready",
            SkydiveState.SKYDIVE_WATCHING: "Skydive Watching",
            SkydiveState.SKYDIVE_ACTING: "Skydive Acting",
            SkydiveState.SKYDIVE_COACHING: "Skydive Coaching",
            SkydiveState.SKYDIVE_RESUMING: "Skydive Resuming",
        }
        p_state = presence_map.get(state, PresenceState.LISTENING)
        p_label = detail or label_map.get(state, state.value)
        if state != SkydiveState.IDLE:
            mode_tag = "Text" if self._input_mode == SkydiveInputMode.TEXT else "Voice"
            if self._silent_overlay_reply:
                mode_tag = f"{mode_tag}·Silent"
            pill_label = f"{p_label} [{mode_tag}]"
        else:
            pill_label = p_label
        if self._tray is not None:
            with contextlib.suppress(Exception):
                self._tray.set_state(p_state, pill_label)
        if self._pill is not None:
            with contextlib.suppress(Exception):
                self._pill.show_state(p_state, pill_label)
        self._schedule_emit(
            {
                "type": "skydive_state",
                "state": state.value,
                "detail": p_label,
                "input_mode": self._input_mode.value,
                "silent_overlay_reply": self._silent_overlay_reply,
                "privacy_paused": self._privacy_paused,
                "skydive_active": self._running and state != SkydiveState.IDLE,
            }
        )

    def set_input_mode(self, mode: SkydiveInputMode | str) -> SkydiveInputMode:
        """Switch between Voice and Typed input inside the exact same `SkydiveSession`."""
        parsed = (
            mode
            if isinstance(mode, SkydiveInputMode)
            else SkydiveInputMode(str(mode).strip().lower())
        )
        self._input_mode = parsed
        if self._running:
            self._set_skydive_state(self._skydive_state)
        return self._input_mode

    def toggle_input_mode(self) -> SkydiveInputMode:
        """Toggle Voice <-> Text input inside the open `SkydiveSession`."""
        next_mode = (
            SkydiveInputMode.TEXT
            if self._input_mode == SkydiveInputMode.VOICE
            else SkydiveInputMode.VOICE
        )
        return self.set_input_mode(next_mode)

    def set_silent_overlay_reply(self, enabled: bool) -> bool:
        """Toggle Silent Text-Overlay Reply mode (suppresses spoken audio output)."""
        self._silent_overlay_reply = bool(enabled)
        if self._silent_overlay_reply:
            self._play_cancel.set()
            self._clear_output_buffer()
            with contextlib.suppress(Exception):
                self._audio_bus.trigger_barge_in("pill_stop", cancel_event=self._play_cancel)
            self._is_speaking = False
        if self._running:
            self._set_skydive_state(self._skydive_state)
        return self._silent_overlay_reply

    def toggle_silent_overlay_reply(self) -> bool:
        """Toggle Silent Text-Overlay Reply mode."""
        return self.set_silent_overlay_reply(not self._silent_overlay_reply)

    def _build_connect_dict(self) -> dict[str, Any]:
        return {
            "api_key": self._skydive_cfg.api_key,
            "api_version": "v1beta",
            "response_modalities": ["AUDIO"],
            "output_audio_transcription": {},
            "input_audio_transcription": {},
            "sliding_window_trigger_tokens": self._skydive_cfg.sliding_window_trigger_tokens,
            "session_resumption": True,
            "resumption_handle": self._resumption_handle,
            "duplex": True,
            "proactive_video": bool(self._skydive_cfg.proactive_video),
            "system_instruction": self._skydive_cfg.system_instruction,
            "tools": _skydive_tool_schemas(),
        }

    async def start(self, config: LiveSessionConfig | None = None) -> None:
        """Start Skydive Mode (continuous audio + <=1 FPS smart-diff screen stream)."""
        if config is not None:
            validate_model_allowed(config.model, provider="gemini")
            if isinstance(config, SkydiveSessionConfig):
                self._skydive_cfg = config
            else:
                self._skydive_cfg = SkydiveSessionConfig(
                    model=config.model,
                    api_key=config.api_key,
                    duplex=True,
                    screen_fps=min(1.0, max(0.1, float(config.screen_fps))),
                    max_duration_s=max(1.0, float(config.max_duration_s)),
                    max_reconnects=max(0, int(config.max_reconnects)),
                    sliding_window_trigger_tokens=config.sliding_window_trigger_tokens,
                    approval_ttl_s=config.approval_ttl_s,
                    session_id=config.session_id,
                )
            self._session_cfg = self._skydive_cfg
            self._input_mode = self._skydive_cfg.input_mode
            self._silent_overlay_reply = self._skydive_cfg.silent_overlay_reply

        self._privacy_paused = False
        self._last_block_hash = ""
        self._last_frame_sha256 = ""
        self._last_frame_sent_at = -1e9
        if self._screen_streamer is not None:
            with contextlib.suppress(Exception):
                self._screen_streamer.reset()
        self._pending_actions.clear()
        self._active_action = None
        while not self._action_queue.empty():
            with contextlib.suppress(asyncio.QueueEmpty):
                self._action_queue.get_nowait()

        await super().start(self._skydive_cfg)
        if self._running:
            self._screen_share_enabled = True
            self._queue_worker_task = self._spawn_task(
                self._action_queue_loop(), "sushi-skydive-actions"
            )
            self._set_skydive_state(SkydiveState.SKYDIVE_WATCHING, "Skydive Watching")

    async def stop(self) -> None:
        """Stop Skydive session, cancel pending queued actions, and restore IDLE."""
        await self.cancel_pending_actions(reason="session_stopped", notify_transport=False)
        with contextlib.suppress(asyncio.QueueFull):
            self._action_queue.put_nowait(None)
        if self._queue_worker_task is not None and not self._queue_worker_task.done():
            self._queue_worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._queue_worker_task
        self._queue_worker_task = None
        self._privacy_paused = False
        self._last_block_hash = ""
        if self._screen_streamer is not None:
            with contextlib.suppress(Exception):
                if self._owns_screen_streamer:
                    self._screen_streamer.close()
                else:
                    self._screen_streamer.reset()
        await super().stop()
        self._set_skydive_state(SkydiveState.IDLE, "Ready")

    async def emergency_kill(self, *, reason: str = "double_esc") -> None:
        """Instant Double-Esc kill switch: flush TTS, clear annotations, halt Skydive -> IDLE."""
        if self._offline_tts is not None:
            with contextlib.suppress(Exception):
                barge_reason: Literal[
                    "vad_speech", "double_clap", "hotkey", "pill_stop", "gesture_stop"
                ] = "hotkey" if reason == "double_esc" else "pill_stop"
                self._offline_tts.barge_in(reason=barge_reason)
        with contextlib.suppress(Exception):
            await self._emit_overlay_action("clear_overlay", {})
        await self.stop()

    async def feed_audio_pcm(self, pcm_int16: bytes) -> None:
        """Stream 16 kHz PCM audio unless Skydive input mode is currently `TEXT`."""
        if self._input_mode == SkydiveInputMode.TEXT:
            return
        if self._running and pcm_int16 and self._pending_actions:
            import numpy as np

            from sushi.voice.clap_vad import BLOCK_SAMPLES, _to_float32

            arr = np.frombuffer(pcm_int16, dtype=np.int16)
            speech_detected = False
            if arr.size:
                if self._vad_gate is not None and arr.size >= BLOCK_SAMPLES:
                    for idx in range(0, arr.size - BLOCK_SAMPLES + 1, BLOCK_SAMPLES):
                        if self._vad_gate.step_prob(arr[idx : idx + BLOCK_SAMPLES]) >= 0.5:
                            speech_detected = True
                            break
                else:
                    f32 = _to_float32(arr)
                    rms = float(np.sqrt(np.mean(f32 * f32)))
                    speech_detected = rms >= 0.02
            if speech_detected:
                await self.steer(reason="vad_speech")
        await super().feed_audio_pcm(pcm_int16)

    async def send_screen_frame_once(self) -> bool:
        """Capture and upload <=960x540 JPEG at <=1 FPS when changed and privacy-safe."""
        async with self._screen_lock:
            if not self._running or not self._screen_share_enabled or self._private_mode:
                return False
            transport = self._transport
            if transport is None:
                return False

            now = self._clock()
            min_interval = 1.0 / min(1.0, max(0.1, self._skydive_cfg.screen_fps))
            if (now - self._last_frame_sent_at) < min_interval:
                return False

            use_fast_streamer = (
                self._screen_streamer is not None
                or (
                    not self._custom_screen_capture
                    and _default_skydive_capture is _ORIG_DEFAULT_SKYDIVE_CAPTURE
                )
            )
            if use_fast_streamer:
                window_title = await asyncio.to_thread(_select_screen_privacy_title)
                if window_title and (
                    _SENSITIVE_WINDOW_RE.search(window_title)
                    or self._privacy_guard.scan_text(window_title).sensitive
                ):
                    await self._handle_privacy_pause(window_title)
                    return False

                if self._privacy_paused:
                    self._privacy_paused = False
                    self._set_skydive_state(self._skydive_state, "Skydive Watching")

                if self._screen_streamer is None:
                    self._screen_streamer = SkydiveScreenStreamer()
                    self._owns_screen_streamer = True
                jpeg_opt = await asyncio.to_thread(self._screen_streamer.capture_if_changed)
                if jpeg_opt is None:
                    return False
                self._last_frame_sent_at = now
                await transport.send_realtime_input(
                    video={"data": jpeg_opt, "mime_type": "image/jpeg"}
                )
                return True

            raw_frame, window_title = await asyncio.to_thread(self._screen_capture_fn)
            if window_title and (
                _SENSITIVE_WINDOW_RE.search(window_title)
                or self._privacy_guard.scan_text(window_title).sensitive
            ):
                await self._handle_privacy_pause(window_title)
                return False

            if self._privacy_paused:
                self._privacy_paused = False
                self._set_skydive_state(self._skydive_state, "Skydive Watching")

            jpeg_bytes, block_hash = await asyncio.to_thread(
                _prepare_skydive_frame, raw_frame
            )
            if block_hash == self._last_block_hash:
                return False

            self._last_block_hash = block_hash
            self._last_frame_sent_at = now
            await transport.send_realtime_input(
                video={"data": jpeg_bytes, "mime_type": "image/jpeg"}
            )
            return True

    async def _handle_privacy_pause(self, window_title: str) -> None:
        was_paused = self._privacy_paused
        self._privacy_paused = True
        safe_title = redact_secrets(
            self._privacy_guard.scan_text(window_title).redacted_text
        )
        if not was_paused:
            await self._emit(
                {
                    "type": "error",
                    "code": "VISION_PRIVACY_BLOCKED",
                    "message": (
                        f"Skydive screen stream paused on sensitive window '{safe_title}'."
                    ),
                    "details": {"window_title": safe_title, "paused": True},
                }
            )
            self._set_skydive_state(
                self._skydive_state, f"Privacy Paused ({safe_title[:18]})"
            )

    def _enqueue_output_pcm(self, chunk: bytes) -> None:
        if self._silent_overlay_reply:
            return
        super()._enqueue_output_pcm(chunk)

    def _mark_speaking(self, active: bool) -> None:
        self._is_speaking = bool(active)
        if not self._running:
            return
        if active:
            if self._pill is not None:
                with contextlib.suppress(Exception):
                    self._pill.show_state(PresenceState.SPEAKING, "Skydive Speaking")
            if self._tray is not None:
                with contextlib.suppress(Exception):
                    self._tray.set_state(PresenceState.SPEAKING, "Skydive Speaking")
        else:
            self._set_skydive_state(self._skydive_state)

    async def _emit_overlay_action(self, action: str, args: dict[str, Any]) -> str:
        output = f"overlay:{action}"
        if self._overlay_handler is not None:
            res = self._overlay_handler(action, args)
            if inspect.isawaitable(res):
                res = await res
            output = str(res)
        payload = {
            "type": "skydive_overlay",
            "action": action,
            **args,
        }
        await self._emit(payload)
        return output

    async def _execute_queued_item(self, item: _QueuedAction) -> None:
        low_name = item.name.strip().lower()
        transport = self._transport

        if low_name in SKYDIVE_OVERLAY_TOOLS:
            self._set_skydive_state(SkydiveState.SKYDIVE_COACHING, f"Coaching: {low_name}")
            try:
                out = await self._emit_overlay_action(low_name, item.args)
                outcome = ToolCallOutcome(tool=item.name, args=item.args, ok=True, output=out)
            except Exception as exc:
                outcome = ToolCallOutcome(
                    tool=item.name,
                    args=item.args,
                    ok=False,
                    error_code="OVERLAY_ERROR",
                    error=str(exc),
                )
            if transport is not None and self._running:
                await transport.send_tool_response(
                    function_responses=[
                        {"id": item.call_id, "name": item.name, "response": outcome.to_dict()}
                    ]
                )
            return

        if low_name == "fast_path" and self._fast_path_router is not None:
            self._set_skydive_state(SkydiveState.SKYDIVE_ACTING, "Acting: fast_path")
            cmd_text = str(item.args.get("command") or "").strip()
            fp = await self._fast_path_router.handle(
                cmd_text, session_id=self._skydive_cfg.session_id
            )
            outcome = ToolCallOutcome(
                tool=item.name,
                args=item.args,
                ok=bool(fp.matched),
                output=fp.reply if fp.matched else "",
                error_code="" if fp.matched else "FAST_PATH_NO_MATCH",
                error="" if fp.matched else f"No Tier-0 fast-path match for '{cmd_text}'.",
            )
            if transport is not None and self._running:
                await transport.send_tool_response(
                    function_responses=[
                        {"id": item.call_id, "name": item.name, "response": outcome.to_dict()}
                    ]
                )
            return

        self._set_skydive_state(SkydiveState.SKYDIVE_ACTING, f"Acting: {low_name}")
        await self._execute_tool_call(
            type("_FcProxy", (), {"id": item.call_id, "name": item.name, "args": item.args})()
        )

    async def _action_queue_loop(self) -> None:
        try:
            while self._running:
                item = await self._action_queue.get()
                if item is None:
                    break
                if item in self._pending_actions:
                    with contextlib.suppress(ValueError):
                        self._pending_actions.remove(item)
                if item.cancelled:
                    continue
                item.started = True
                self._active_action = item
                try:
                    await self._execute_queued_item(item)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("skydive.action_failed tool=%s err=%s", item.name, exc)
                finally:
                    self._active_action = None
                    if (
                        self._running
                        and not self._pending_actions
                        and self._action_queue.empty()
                        and self._skydive_state
                        in {SkydiveState.SKYDIVE_ACTING, SkydiveState.SKYDIVE_COACHING}
                    ):
                        self._set_skydive_state(SkydiveState.SKYDIVE_WATCHING, "Skydive Watching")
        except asyncio.CancelledError:
            raise

    async def cancel_pending_actions(
        self, *, reason: str = "user_steering", notify_transport: bool = True
    ) -> list[str]:
        """Immediately cancel all queued non-started actions in the local action queue."""
        cancelled_responses: list[dict[str, Any]] = []
        cancelled_ids: list[str] = []
        while self._pending_actions:
            item = self._pending_actions.popleft()
            if item.started or item.cancelled:
                continue
            item.cancelled = True
            cancelled_ids.append(item.call_id)
            cancelled_responses.append(
                {
                    "id": item.call_id,
                    "name": item.name,
                    "response": {
                        "tool": item.name,
                        "ok": False,
                        "cancelled": True,
                        "error_code": "STEERING_CANCELLED",
                        "error": f"Cancelled queued action '{item.name}' ({reason}).",
                    },
                }
            )
        if (
            notify_transport
            and cancelled_responses
            and self._transport is not None
            and self._running
        ):
            with contextlib.suppress(Exception):
                await self._transport.send_tool_response(function_responses=cancelled_responses)
        if cancelled_ids:
            await self._emit(
                {
                    "type": "skydive_steering_cancelled",
                    "cancelled_ids": cancelled_ids,
                    "reason": reason,
                }
            )
        return cancelled_ids

    async def interrupt(
        self,
        reason: Literal[
            "vad_speech", "double_clap", "hotkey", "pill_stop", "gesture_stop"
        ] = "pill_stop",
    ) -> BargeInEvent:
        """Cancel pending non-started actions and flush audio playback in <50ms."""
        await self.cancel_pending_actions(reason=reason)
        ev = await super().interrupt(reason=reason)
        if self._running:
            self._set_skydive_state(SkydiveState.SKYDIVE_WATCHING, "Skydive Watching")
        return ev

    async def steer(
        self,
        text: str | None = None,
        *,
        reason: Literal[
            "vad_speech", "double_clap", "hotkey", "pill_stop", "gesture_stop"
        ] = "hotkey",
    ) -> BargeInEvent:
        """Mid-task steering: cancel pending queued actions, flush TTS, and feed new text."""
        cleaned = (text or "").strip()
        if cleaned:
            if self._private_mode:
                raise PrivacyBlockedError(
                    categories=("explicit_private_tag",),
                    redacted_preview="[private] mode active",
                    message="Skydive Live blocked under [private] mode.",
                )
            scan = self._privacy_guard.scan_text(cleaned)
            if scan.sensitive:
                raise PrivacyBlockedError(
                    categories=scan.categories,
                    redacted_preview=scan.redacted_text,
                )
        ev = await self.interrupt(reason=reason)
        if cleaned:
            transport = self._transport
            if transport is None or not self._running:
                raise LiveVoiceError("Skydive Live transport is not connected.")
            await transport.send_realtime_input(text=cleaned)
            self._rolling_history.append(f"User: {cleaned}")
            await self._emit(
                {
                    "type": "live_voice_transcript",
                    "role": "user",
                    "text": cleaned,
                    "final": True,
                    "skydive": True,
                }
            )
        return ev

    async def feed_text(self, text: str) -> None:
        """Send a typed steering/chat turn directly over the active Skydive Live WebSocket."""
        cleaned = text.strip()
        if not cleaned or not self._running:
            return
        await self.steer(cleaned, reason="hotkey")

    async def _handle_server_message(self, msg: Any) -> bool:
        """Handle server turns, NON_BLOCKING tool calls, Silent Overlay text, and GoAway."""
        resumption = getattr(msg, "session_resumption_update", None)
        if resumption is not None:
            new_handle = getattr(resumption, "new_handle", None)
            if new_handle and getattr(resumption, "resumable", True):
                self._resumption_handle = str(new_handle)

        content = getattr(msg, "server_content", None)
        if content is not None:
            interrupted = getattr(content, "interrupted", False) is True
            turn_complete = bool(getattr(content, "turn_complete", False))
            if interrupted:
                self._in_tx_buf.clear()
                self._out_tx_buf.clear()
                await self.interrupt(reason="vad_speech")
                self._suppress_turn_audio = False

            model_turn = getattr(content, "model_turn", None)
            parts = getattr(model_turn, "parts", None) if model_turn is not None else None
            if parts:
                text_chunks: list[str] = []
                for part in parts:
                    inline_data = getattr(part, "inline_data", None)
                    data = getattr(inline_data, "data", None) if inline_data is not None else None
                    if (
                        isinstance(data, (bytes, bytearray))
                        and data
                        and not self._suppress_turn_audio
                        and not self._silent_overlay_reply
                    ):
                        self._enqueue_output_pcm(bytes(data))
                    part_txt = getattr(part, "text", None)
                    if isinstance(part_txt, str) and part_txt.strip():
                        text_chunks.append(part_txt.strip())
                if text_chunks and self._silent_overlay_reply:
                    combined = " ".join(text_chunks)
                    self._rolling_history.append(f"Sushi: {combined}")
                    await self._emit_overlay_action(
                        "show_overlay_text",
                        {"text": combined, "position": "top-center"},
                    )
                    await self._emit(
                        {
                            "type": "live_voice_transcript",
                            "role": "assistant",
                            "text": combined,
                            "final": turn_complete,
                            "silent_overlay": True,
                        }
                    )
            if turn_complete:
                self._suppress_turn_audio = False

            in_tx = getattr(content, "input_transcription", None)
            in_txt = str(in_tx.text) if in_tx is not None and getattr(in_tx, "text", None) else ""
            if in_txt:
                self._in_tx_buf.append(in_txt)
                if not turn_complete:
                    await self._emit(
                        {
                            "type": "live_voice_transcript",
                            "role": "user",
                            "text": in_txt,
                            "final": False,
                        }
                    )

            out_tx = getattr(content, "output_transcription", None)
            out_txt = (
                str(out_tx.text) if out_tx is not None and getattr(out_tx, "text", None) else ""
            )
            if out_txt:
                if self._in_tx_buf:
                    final_in = "".join(self._in_tx_buf)
                    self._in_tx_buf.clear()
                    self._rolling_history.append(f"User: {final_in}")
                    await self._emit(
                        {
                            "type": "live_voice_transcript",
                            "role": "user",
                            "text": final_in,
                            "final": True,
                        }
                    )
                self._out_tx_buf.append(out_txt)
                if not turn_complete:
                    if self._silent_overlay_reply:
                        await self._emit_overlay_action(
                            "show_overlay_text",
                            {"text": out_txt, "position": "top-center"},
                        )
                    await self._emit(
                        {
                            "type": "live_voice_transcript",
                            "role": "assistant",
                            "text": out_txt,
                            "final": False,
                            "silent_overlay": self._silent_overlay_reply,
                        }
                    )

            if turn_complete:
                if self._in_tx_buf:
                    final_in = "".join(self._in_tx_buf)
                    self._in_tx_buf.clear()
                    self._rolling_history.append(f"User: {final_in}")
                    await self._emit(
                        {
                            "type": "live_voice_transcript",
                            "role": "user",
                            "text": final_in,
                            "final": True,
                        }
                    )
                if self._out_tx_buf:
                    final_out = "".join(self._out_tx_buf)
                    self._out_tx_buf.clear()
                    self._rolling_history.append(f"Sushi: {final_out}")
                    if self._silent_overlay_reply:
                        await self._emit_overlay_action(
                            "show_overlay_text",
                            {"text": final_out, "position": "top-center"},
                        )
                    await self._emit(
                        {
                            "type": "live_voice_transcript",
                            "role": "assistant",
                            "text": final_out,
                            "final": True,
                            "silent_overlay": self._silent_overlay_reply,
                        }
                    )

        tool_call = getattr(msg, "tool_call", None)
        if tool_call is not None:
            for fc in getattr(tool_call, "function_calls", ()) or ():
                cid = str(getattr(fc, "id", "") or "")
                name = str(getattr(fc, "name", "") or "").strip()
                raw_args = getattr(fc, "args", None)
                args = dict(raw_args) if isinstance(raw_args, Mapping) else {}
                tier = self._safety_gate.classify(
                    ExecutionRequest(
                        tool_name=name,
                        tier_level=self._tool_tier_level(name),
                        args=args,
                        session_id=self._skydive_cfg.session_id,
                        source="skydive",
                    )
                )
                if tier == SafetyTier.RED:
                    # Red-tier actions always pause & route through SafetyGate + Quarantine HWND
                    self._set_skydive_state(SkydiveState.SKYDIVE_ACTING, f"Approve: {name}")
                    t = self._spawn_task(
                        self._execute_tool_call(fc), f"sushi-skydive-red-{cid or name}"
                    )
                    if cid:
                        self._tool_tasks[cid] = t

                        def _clear_red_task(
                            _done: asyncio.Task[None], key: str = cid
                        ) -> None:
                            self._tool_tasks.pop(key, None)

                        t.add_done_callback(_clear_red_task)
                else:
                    q_item = _QueuedAction(call_id=cid or name, name=name, args=args)
                    self._pending_actions.append(q_item)
                    self._action_queue.put_nowait(q_item)

        cancellation = getattr(msg, "tool_call_cancellation", None)
        if cancellation is not None:
            cancel_ids = {str(cid) for cid in (getattr(cancellation, "ids", ()) or ())}
            for q_item in list(self._pending_actions):
                if q_item.call_id in cancel_ids:
                    q_item.cancelled = True
                    with contextlib.suppress(ValueError):
                        self._pending_actions.remove(q_item)
            for cid in cancel_ids:
                task = self._tool_tasks.pop(cid, None)
                if task is not None and not task.done():
                    task.cancel()

        return getattr(msg, "go_away", None) is not None

    async def _receive_loop(self) -> None:
        consecutive_failures = 0
        try:
            while self._running:
                transport = self._transport
                if transport is None:
                    break
                should_reconnect = False
                is_goaway = False
                try:
                    async for msg in transport.receive():
                        if not self._running:
                            return
                        consecutive_failures = 0
                        if await self._handle_server_message(msg):
                            should_reconnect = True
                            is_goaway = True
                            break
                    if not self._running:
                        return
                    if not should_reconnect:
                        await asyncio.sleep(0.02)
                        if not self._running:
                            return
                        continue
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if not self._running:
                        return
                    if not self._is_recoverable_error(exc):
                        logger.warning("skydive.fatal_fallback err=%s", exc)
                        await self._activate_offline_fallback(str(exc))
                        return
                    logger.warning("skydive.reconnect_triggered err=%s", exc)
                    should_reconnect = True

                if should_reconnect:
                    if not is_goaway:
                        consecutive_failures += 1
                    if consecutive_failures > self._skydive_cfg.max_reconnects:
                        await self._activate_offline_fallback("Max reconnects exceeded")
                        return
                    self._set_skydive_state(
                        SkydiveState.SKYDIVE_RESUMING, "Skydive Resuming"
                    )
                    try:
                        await self._open_transport(reseed_summary=True)
                        self._set_skydive_state(
                            SkydiveState.SKYDIVE_WATCHING, "Skydive Watching"
                        )
                    except Exception as exc:
                        await self._activate_offline_fallback(str(exc))
                        return
        except asyncio.CancelledError:
            raise


__all__ = [
    "SKYDIVE_MAX_HEIGHT",
    "SKYDIVE_MAX_JPEG_BYTES",
    "SKYDIVE_MAX_SESSION_DURATION_S",
    "SKYDIVE_MAX_WIDTH",
    "SKYDIVE_OVERLAY_TOOLS",
    "SkydiveInputMode",
    "SkydiveScreenStreamer",
    "SkydiveSession",
    "SkydiveSessionConfig",
    "SkydiveState",
]
