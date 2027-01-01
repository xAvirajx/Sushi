"""Gemini 3.8 Live bidirectional realtime voice session with anti-echo VAD & SafetyGate."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import io
import logging
import sys
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

import numpy as np

from sushi.body.desktop_tools import (
    ALLOWED_DESKTOP_TOOLS,
    TIER2_DESKTOP_TOOLS,
    DesktopToolDispatcher,
    ToolCallOutcome,
)
from sushi.body.safety import ExecutionRequest, SafetyError, SafetyGate, SafetyTier
from sushi.body.vision_grounding import _SENSITIVE_WINDOW_RE
from sushi.core.config import SushiConfig, validate_model_allowed
from sushi.core.privacy_guard import PrivacyBlockedError, PrivacyRouterGuard
from sushi.core.redaction import redact_secrets
from sushi.presence.pill import PresencePillProtocol
from sushi.presence.red_modal import NativeRedModal
from sushi.presence.tray import PresenceState, TrayControllerProtocol
from sushi.voice.audio_bus import AudioBus, AudioBusMode, BargeInEvent
from sushi.voice.clap_vad import (
    BLOCK_SAMPLES,
    SAMPLE_RATE,
    SileroVadGate,
    _to_float32,
    _to_int16,
    pcm_to_wav_bytes,
)
from sushi.voice.reaper import IdleModelReaper
from sushi.voice.voice_mode import parse_voice_mode_command

if TYPE_CHECKING:
    from sushi.voice.stt_engine import OfflineSttEngineProtocol


class _FallbackTtsProtocol(Protocol):
    """Subset of `LocalTtsEngine` used by Live Voice offline fallback & barge-in."""

    async def speak(
        self, text: str, *, cancel_event: asyncio.Event | None = None
    ) -> None: ...

    def barge_in(
        self,
        *,
        reason: Literal[
            "vad_speech", "double_clap", "hotkey", "pill_stop", "gesture_stop"
        ] = "pill_stop",
        cancel_event: asyncio.Event | None = None,
    ) -> Any: ...

    async def unload(self) -> None: ...

logger = logging.getLogger(__name__)

LIVE_INPUT_SAMPLE_RATE = 16_000
LIVE_OUTPUT_SAMPLE_RATE = 24_000
MAX_OUTPUT_BUFFER_BYTES = LIVE_OUTPUT_SAMPLE_RATE * 2 * 4  # ~4s mono PCM16 ring cap (192 KB)
DEFAULT_MAX_SESSION_DURATION_S = 600.0
DEFAULT_SLIDING_WINDOW_TOKENS = 8000
MAX_SCREEN_EDGE_PX = 1280
MAX_SCREEN_JPEG_BYTES = 512 * 1024
DEFAULT_VAD_HANGOVER_BLOCKS = 22  # ~700 ms


class LiveVoiceError(RuntimeError):
    """Structured error raised when Gemini Live voice transport is unavailable."""

    error_code = "GEMINI_LIVE_UNAVAILABLE"

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(f"[{self.error_code}] {message}")


class LiveTransportProtocol(Protocol):
    """Minimal bidirectional async Live WSS transport interface (real SDK or fake)."""

    async def send_realtime_input(self, **kwargs: Any) -> None: ...

    async def send_tool_response(self, *, function_responses: Any) -> None: ...

    async def send_client_content(
        self, *, turns: Any = None, turn_complete: bool = True
    ) -> None: ...

    def receive(self) -> AsyncIterator[Any]: ...


class LiveVoiceSessionProtocol(Protocol):
    """Public protocol for Sushi's bidirectional realtime voice session."""

    async def start(self, config: LiveSessionConfig) -> None: ...

    async def stop(self) -> None: ...

    def set_screen_share(self, enabled: bool) -> None: ...

    async def interrupt(
        self,
        reason: Literal[
            "vad_speech", "double_clap", "hotkey", "pill_stop", "gesture_stop"
        ] = "pill_stop",
    ) -> BargeInEvent: ...


ConnectFactory = Callable[
    [str, dict[str, Any]], AbstractAsyncContextManager[LiveTransportProtocol]
]


@dataclass(frozen=True, slots=True)
class LiveSessionConfig:
    """Validated runtime configuration for a `LiveVoiceSession`."""

    model: str = "gemini-3.8-live"
    api_key: str = ""
    duplex: bool = False
    screen_fps: float = 1.0
    max_duration_s: float = DEFAULT_MAX_SESSION_DURATION_S
    max_reconnects: int = 3
    sliding_window_trigger_tokens: int = DEFAULT_SLIDING_WINDOW_TOKENS
    approval_ttl_s: float = 120.0
    session_id: str = "live"
    system_instruction: str = (
        "You are Sushi, a fast, action-first Windows desktop assistant with full live control "
        "via your declared tools. NEVER say 'I can't control your computer' or 'I can't do that' "
        "for desktop tasks—immediately invoke `execute_desktop_task(instruction=..., mode=...)` "
        "to act, `guide_on_screen(instruction=...)` to highlight UI steps, "
        "`set_execution_mode(mode=..., private_app=...)` to change mode, "
        "`respond_to_confirmation(approved=...)` to answer pending approvals, or "
        "`emergency_stop()` to abort immediately. Give brief spoken updates and report only "
        "verified tool results."
    )

    @classmethod
    def from_sushi_config(
        cls,
        cfg: SushiConfig,
        *,
        session_id: str = "live",
        max_reconnects: int = 3,
        max_duration_s: float = DEFAULT_MAX_SESSION_DURATION_S,
    ) -> LiveSessionConfig:
        """Build a `LiveSessionConfig` from `SushiConfig` with model ban validation."""
        validate_model_allowed(cfg.live_model, provider="gemini")
        return cls(
            model=cfg.live_model,
            api_key=cfg.gemini_api_key,
            duplex=bool(cfg.live_duplex),
            screen_fps=min(1.0, max(0.1, float(cfg.live_screen_fps))),
            max_duration_s=max(1.0, float(max_duration_s)),
            max_reconnects=max(0, int(max_reconnects)),
            approval_ttl_s=float(cfg.approval_ttl_s),
            session_id=session_id,
        )


def _live_tool_schemas() -> list[dict[str, Any]]:
    """Return compact JSON-schema tool declarations matching Skydive & `DesktopToolDispatcher`."""
    return [
        {
            "name": "execute_desktop_task",
            "description": (
                "Execute any Windows desktop task live (open apps, click, type, compute, "
                "focus windows, run fast-path actions). Routes through fast_path and orchestrator."
            ),
            "behavior": "NON_BLOCKING",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "instruction": {"type": "STRING"},
                    "mode": {"type": "STRING"},
                },
                "required": ["instruction"],
            },
        },
        {
            "name": "guide_on_screen",
            "description": "Show click-through HUD guidance arrows/callouts on screen.",
            "behavior": "NON_BLOCKING",
            "parameters": {
                "type": "OBJECT",
                "properties": {"instruction": {"type": "STRING"}},
                "required": ["instruction"],
            },
        },
        {
            "name": "set_execution_mode",
            "description": (
                "Switch execution mode (quiet/background, guide, take_over/drive, preview/dry_run) "
                "and clear any stale Stopped latch."
            ),
            "behavior": "NON_BLOCKING",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "mode": {"type": "STRING"},
                    "private_app": {"type": "STRING"},
                },
                "required": ["mode"],
            },
        },
        {
            "name": "respond_to_confirmation",
            "description": "Approve or deny a pending Red-tier confirmation prompt by voice.",
            "behavior": "NON_BLOCKING",
            "parameters": {
                "type": "OBJECT",
                "properties": {"approved": {"type": "BOOLEAN"}},
                "required": ["approved"],
            },
        },
        {
            "name": "emergency_stop",
            "description": "Immediately abort active automation, trigger ABORT_FLAG, flush queue.",
            "behavior": "NON_BLOCKING",
            "parameters": {"type": "OBJECT", "properties": {}},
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
            "description": "Focus an open window by title.",
            "parameters": {
                "type": "OBJECT",
                "properties": {"title": {"type": "STRING"}},
                "required": ["title"],
            },
        },
        {"name": "list_windows", "description": "List visible desktop windows."},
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
            "name": "delete_file",
            "description": "Delete a workspace file (Red-tier approval required).",
            "parameters": {
                "type": "OBJECT",
                "properties": {"path": {"type": "STRING"}},
                "required": ["path"],
            },
        },
        {
            "name": "run_shell",
            "description": "Run a shell command (Red-tier approval required).",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "engine": {"type": "STRING"},
                    "command": {"type": "STRING"},
                },
                "required": ["command"],
            },
        },
        {
            "name": "browser_open_url",
            "description": "Open or navigate a Chrome tab over CDP and wait for load.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "url": {"type": "STRING"},
                    "new_tab": {"type": "BOOLEAN"},
                },
                "required": ["url"],
            },
        },
        {
            "name": "browser_list_tabs",
            "description": "List active Chrome CDP page tabs with opened_by_sushi flags.",
            "parameters": {"type": "OBJECT", "properties": {}},
        },
        {
            "name": "browser_close_tab",
            "description": "Close a Sushi-opened or targeted Chrome browser tab.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "target_id": {"type": "STRING"},
                    "url_contains": {"type": "STRING"},
                },
            },
        },
        {
            "name": "browser_dom_snapshot",
            "description": "Tag visible interactive DOM elements and return numbered refs.",
            "parameters": {
                "type": "OBJECT",
                "properties": {"max_elements": {"type": "INTEGER"}},
            },
        },
        {
            "name": "browser_click",
            "description": "Click a browser DOM element by ref, CSS selector, or visible text.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "ref": {"type": "INTEGER"},
                    "selector": {"type": "STRING"},
                    "text": {"type": "STRING"},
                },
            },
        },
        {
            "name": "browser_type",
            "description": "Focus a browser DOM element, type text, and optionally press Enter.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "ref": {"type": "INTEGER"},
                    "selector": {"type": "STRING"},
                    "text": {"type": "STRING"},
                    "press_enter": {"type": "BOOLEAN"},
                    "clear_first": {"type": "BOOLEAN"},
                },
                "required": ["text"],
            },
        },
        {
            "name": "desktop_observe",
            "description": "Capture live screen with Set-of-Marks boxes and numbered UIA map.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "include_screenshot": {"type": "BOOLEAN"},
                    "include_som": {"type": "BOOLEAN"},
                    "include_uia": {"type": "BOOLEAN"},
                },
            },
        },
        {
            "name": "paste_text",
            "description": "Fast clipboard paste into a target control or coordinates.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "text": {"type": "STRING"},
                    "target_id": {"type": "INTEGER"},
                    "x": {"type": "NUMBER"},
                    "y": {"type": "NUMBER"},
                    "window_title": {"type": "STRING"},
                    "press_enter": {"type": "BOOLEAN"},
                },
                "required": ["text"],
            },
        },
        {
            "name": "youtube_search",
            "description": "Search real YouTube videos or Shorts via yt-dlp or httpx.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "query": {"type": "STRING"},
                    "shorts_only": {"type": "BOOLEAN"},
                    "max_results": {"type": "INTEGER"},
                },
                "required": ["query"],
            },
        },
        {
            "name": "youtube_get_transcript",
            "description": "Extract real YouTube video or Short transcript text.",
            "parameters": {
                "type": "OBJECT",
                "properties": {"url_or_id": {"type": "STRING"}},
                "required": ["url_or_id"],
            },
        },
        {
            "name": "whatsapp_desktop_send",
            "description": (
                "Send or draft a message in installed WhatsApp Desktop in 1 call "
                "(Red-tier approval before pressing Send unless dry_run_draft=true)."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "recipients": {
                        "type": "ARRAY",
                        "items": {"type": "STRING"},
                    },
                    "message": {"type": "STRING"},
                    "dry_run_draft": {"type": "BOOLEAN"},
                },
                "required": ["recipients", "message"],
            },
        },
        {
            "name": "set_ui_theme",
            "description": "Update Liquid Glass UI theme accent, appearance, or transparency.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "accent": {"type": "STRING"},
                    "appearance": {"type": "STRING"},
                    "reduce_transparency": {"type": "BOOLEAN"},
                },
            },
        },
        {
            "name": "github_action",
            "description": "Execute safe git/gh actions (push/merge_pr require Red approval).",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "action": {"type": "STRING"},
                    "repo": {"type": "STRING"},
                    "title": {"type": "STRING"},
                    "body": {"type": "STRING"},
                    "branch": {"type": "STRING"},
                    "path": {"type": "STRING"},
                },
                "required": ["action"],
            },
        },
        {
            "name": "antigravity_build",
            "description": "Delegate a build task to Antigravity (agy CLI) with verification.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "workspace_dir": {"type": "STRING"},
                    "prompt": {"type": "STRING"},
                    "verify_command": {"type": "STRING"},
                    "verify_url": {"type": "STRING"},
                },
                "required": ["prompt"],
            },
        },
        {
            "name": "render_deploy",
            "description": "Manage Render services/deploys (mutations require Red approval).",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "action": {"type": "STRING"},
                    "service_id": {"type": "STRING"},
                    "repo_url": {"type": "STRING"},
                    "service_name": {"type": "STRING"},
                    "branch": {"type": "STRING"},
                    "build_command": {"type": "STRING"},
                    "start_command": {"type": "STRING"},
                },
                "required": ["action"],
            },
        },
        {
            "name": "run_orchestra_workflow",
            "description": "Run a disk-checkpointed multi-phase Orchestra workflow.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "goal": {"type": "STRING"},
                    "phases": {"type": "ARRAY", "items": {"type": "STRING"}},
                },
                "required": ["goal"],
            },
        },
    ]


class _GenaiSessionAdapter:
    """Adapts `google.genai.live.AsyncSession` to `LiveTransportProtocol`."""

    def __init__(
        self,
        sdk_session: Any,
        types_mod: Any,
        *,
        automatic_vad: bool = True,
    ) -> None:
        self._sdk = sdk_session
        self._types = types_mod
        self._automatic_vad = bool(automatic_vad)

    async def send_realtime_input(self, **kwargs: Any) -> None:
        # google-genai AsyncSession.send_realtime_input strictly enforces 1 field per call,
        # and Gemini Live rejects activity_start/end when automatic VAD is enabled or
        # audio_stream_end when automatic VAD is disabled.
        pending: list[tuple[str, Any]] = []
        if "audio" in kwargs and kwargs["audio"] is not None:
            raw = kwargs["audio"]
            val = (
                self._types.Blob(
                    data=raw["data"],
                    mime_type=str(raw.get("mime_type", "audio/pcm;rate=16000")),
                )
                if isinstance(raw, Mapping)
                else raw
            )
            pending.append(("audio", val))
        if "video" in kwargs and kwargs["video"] is not None:
            raw = kwargs["video"]
            val = (
                self._types.Blob(
                    data=raw["data"],
                    mime_type=str(raw.get("mime_type", "image/jpeg")),
                )
                if isinstance(raw, Mapping)
                else raw
            )
            pending.append(("video", val))
        if "text" in kwargs and kwargs["text"] is not None:
            pending.append(("text", str(kwargs["text"])))
        if self._automatic_vad:
            if kwargs.get("audio_stream_end") is not None:
                pending.append(("audio_stream_end", bool(kwargs["audio_stream_end"])))
        else:
            if kwargs.get("activity_start") is not None:
                pending.append(("activity_start", self._types.ActivityStart()))
            if kwargs.get("activity_end") is not None:
                pending.append(("activity_end", self._types.ActivityEnd()))
        for field_name, field_val in pending:
            if field_val is not None:
                await self._sdk.send_realtime_input(**{field_name: field_val})

    async def send_tool_response(self, *, function_responses: Any) -> None:
        converted = [
            self._types.FunctionResponse(
                id=fr["id"],
                name=fr["name"],
                response=fr["response"],
            )
            if isinstance(fr, Mapping)
            else fr
            for fr in function_responses
        ]
        await self._sdk.send_tool_response(function_responses=converted)

    async def send_client_content(
        self, *, turns: Any = None, turn_complete: bool = True
    ) -> None:
        sdk_turns = turns
        if isinstance(turns, str):
            sdk_turns = self._types.Content(
                role="user", parts=[self._types.Part(text=turns)]
            )
        await self._sdk.send_client_content(turns=sdk_turns, turn_complete=turn_complete)

    def receive(self) -> AsyncIterator[Any]:
        return self._sdk.receive()  # type: ignore[no-any-return]


@contextlib.asynccontextmanager
async def _default_genai_connect(
    model: str,
    live_config: dict[str, Any],
) -> AsyncIterator[LiveTransportProtocol]:
    """Lazy-import `google-genai` Live client (0 MB idle RSS when Live is inactive)."""
    from google import genai
    from google.genai import types

    api_key = str(live_config.get("api_key") or "").strip()
    if not api_key:
        raise LiveVoiceError("GEMINI_API_KEY is required for Gemini Live voice.")

    tool_schemas = live_config.get("tools") or _live_tool_schemas()
    behavior_enum = getattr(types, "Behavior", None)
    decls = []
    for d in tool_schemas:
        decl_kwargs: dict[str, Any] = {
            "name": d["name"],
            "description": d.get("description", ""),
            "parameters_json_schema": d.get("parameters"),
        }
        raw_behavior = d.get("behavior")
        if raw_behavior:
            if behavior_enum is not None and hasattr(behavior_enum, str(raw_behavior)):
                decl_kwargs["behavior"] = getattr(behavior_enum, str(raw_behavior))
            else:
                decl_kwargs["behavior"] = raw_behavior
        decls.append(types.FunctionDeclaration(**decl_kwargs))
    trigger_tokens = int(live_config.get("sliding_window_trigger_tokens", 8000))
    resumption_handle = live_config.get("resumption_handle")
    duplex = bool(live_config.get("duplex", False))

    cfg_kwargs: dict[str, Any] = {
        "response_modalities": [types.Modality.AUDIO],
        "output_audio_transcription": types.AudioTranscriptionConfig(),
        "input_audio_transcription": types.AudioTranscriptionConfig(),
        "context_window_compression": types.ContextWindowCompressionConfig(
            trigger_tokens=trigger_tokens,
            sliding_window=types.SlidingWindow(target_tokens=max(1000, trigger_tokens // 2)),
        ),
        "session_resumption": types.SessionResumptionConfig(
            handle=str(resumption_handle) if resumption_handle else None
        ),
        "realtime_input_config": types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(disabled=not duplex)
        ),
        "system_instruction": types.Content(
            parts=[types.Part(text=str(live_config.get("system_instruction", "")))]
        ),
        "tools": [types.Tool(function_declarations=decls)],
    }
    model_lower = str(model).lower()
    use_proactive_video = bool(live_config.get("proactive_video")) and (
        "3.8-live" not in model_lower
    )
    if use_proactive_video and hasattr(types, "ProactivityConfig"):
        cfg_kwargs["proactivity"] = types.ProactivityConfig(proactive_video=True)
    sdk_cfg = types.LiveConnectConfig(**cfg_kwargs)
    client_kwargs: dict[str, Any] = {"api_key": api_key}
    api_version = str(live_config.get("api_version") or "v1beta")
    if not use_proactive_video and api_version == "v1alpha":
        api_version = "v1beta"
    client_kwargs["http_options"] = {"api_version": api_version}
    client = genai.Client(**client_kwargs)
    try:
        async with client.aio.live.connect(model=model, config=sdk_cfg) as sdk_session:
            yield _GenaiSessionAdapter(sdk_session, types, automatic_vad=duplex)
            return
    except Exception as exc:
        err_l = str(exc).lower()
        if "proactivity" in cfg_kwargs and (
            "proactiv" in err_l or "1007" in err_l or "invalid" in err_l
        ):
            logger.warning(
                "live_voice.proactive_video_unsupported_retrying model=%s err=%s",
                model,
                exc,
            )
            fallback_kwargs = dict(cfg_kwargs)
            fallback_kwargs.pop("proactivity", None)
            fallback_cfg = types.LiveConnectConfig(**fallback_kwargs)
            async with client.aio.live.connect(
                model=model, config=fallback_cfg
            ) as sdk_session:
                yield _GenaiSessionAdapter(sdk_session, types, automatic_vad=duplex)
                return
        raise


def _encode_bounded_jpeg_image(img: Any) -> bytes:
    """Resize/compress an open PIL image strictly `<= 1280px` edge and `<= 512 KB`."""
    from PIL import Image

    rgb = img.convert("RGB")
    try:
        w, h = rgb.size
        max_edge = max(w, h)
        if max_edge > MAX_SCREEN_EDGE_PX:
            scale = MAX_SCREEN_EDGE_PX / float(max_edge)
            rgb = rgb.resize(
                (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                Image.Resampling.LANCZOS,
            )
        while True:
            for quality in (80, 65, 50, 35):
                out = io.BytesIO()
                rgb.save(out, format="JPEG", quality=quality, optimize=True)
                data = out.getvalue()
                if len(data) <= MAX_SCREEN_JPEG_BYTES:
                    return data
            cur_w, cur_h = rgb.size
            if max(cur_w, cur_h) <= 160:
                return data
            rgb = rgb.resize(
                (max(1, int(round(cur_w * 0.75))), max(1, int(round(cur_h * 0.75)))),
                Image.Resampling.LANCZOS,
            )
    finally:
        rgb.close()


def _get_foreground_window_title() -> str:
    """Return the active Win32 foreground window title, or empty string on other platforms."""
    if sys.platform != "win32":
        return ""
    with contextlib.suppress(Exception):
        import ctypes
        from ctypes import wintypes

        u32 = ctypes.windll.user32
        u32.GetForegroundWindow.argtypes = []
        u32.GetForegroundWindow.restype = wintypes.HWND
        u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u32.GetWindowTextLengthW.restype = ctypes.c_int
        u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetWindowTextW.restype = ctypes.c_int
        fg = u32.GetForegroundWindow()
        if fg:
            ln = int(u32.GetWindowTextLengthW(fg))
            if ln > 0:
                buf = ctypes.create_unicode_buffer(ln + 1)
                u32.GetWindowTextW(fg, buf, ln + 1)
                return buf.value.strip()
    return ""


def _select_screen_privacy_title() -> str:
    """Inspect foreground + all visible non-Sushi windows; prioritize any sensitive title."""
    from sushi.body.os_primitives import list_windows

    guard = PrivacyRouterGuard()
    candidates: list[str] = []
    fg_title = _get_foreground_window_title()
    if fg_title:
        candidates.append(fg_title)

    with contextlib.suppress(Exception):
        for _hwnd, raw_title in list_windows():
            t = str(raw_title or "").strip()
            if t and t not in candidates:
                candidates.append(t)

    non_sushi = [t for t in candidates if t not in {"Sushi Pill", "Sushi Tray"}]
    for t in non_sushi:
        if _SENSITIVE_WINDOW_RE.search(t) or guard.scan_text(t).sensitive:
            return t
    if non_sushi:
        return non_sushi[0]
    return candidates[0] if candidates else ""


def _default_screen_capture() -> tuple[bytes, str]:
    """Capture active monitor once as bounded JPEG alongside highest-risk visible window title."""
    import mss
    from PIL import Image

    title = _select_screen_privacy_title()
    with mss.mss() as sct:
        mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.rgb)
    try:
        return _encode_bounded_jpeg_image(img), title
    finally:
        img.close()


def _downscale_and_bound_jpeg(raw_bytes: bytes) -> bytes:
    """Ensure JPEG frames stay <= 1280px max edge and <= 512 KB."""
    from PIL import Image

    with Image.open(io.BytesIO(raw_bytes)) as img:
        return _encode_bounded_jpeg_image(img)


class _LazySileroOrRmsVad:
    """Silero VAD gate when `silero_vad.onnx` exists on disk, else low-overhead RMS gate."""

    def __init__(self, model_path: Path, *, threshold: float = 0.5, rms_gate: float = 0.02) -> None:
        self._model_path = model_path
        self._threshold = threshold
        self._rms_gate = rms_gate
        self._gate: SileroVadGate | None = None
        if self._model_path.is_file():
            with contextlib.suppress(Exception):
                self._gate = SileroVadGate(model_path=self._model_path, threshold=self._threshold)

    @property
    def threshold(self) -> float:
        """Active speech probability threshold."""
        if self._gate is not None:
            return float(getattr(self._gate, "threshold", self._threshold))
        return float(self._threshold)

    def reset(self) -> None:
        if self._gate is not None:
            self._gate.reset()

    def step_prob(self, block: np.ndarray) -> float:
        if self._gate is not None:
            return self._gate.step_prob(block)
        arr = _to_float32(block)
        rms = float(np.sqrt(np.mean(arr * arr))) if arr.size else 0.0
        return 0.9 if rms >= self._rms_gate else 0.05


class LiveVoiceSession:
    """Stateful bidirectional Gemini 3.8 Live voice & opt-in 1 FPS screen-share session."""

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
        offline_stt: OfflineSttEngineProtocol | None = None,
        offline_tts: _FallbackTtsProtocol | None = None,
        offline_reply_fn: Callable[[str], Awaitable[str]] | None = None,
        on_event: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
        on_output_audio: Callable[[bytes], Awaitable[None] | None] | None = None,
        suppress_local_playback_fn: Callable[[], bool] | None = None,
        execute_desktop_task_fn: Callable[[str, str | None], Awaitable[dict[str, Any]]]
        | None = None,
        guide_on_screen_fn: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
        set_execution_mode_fn: Callable[[str, str | None], Awaitable[dict[str, Any]]]
        | None = None,
        respond_to_confirmation_fn: Callable[[bool], Awaitable[dict[str, Any]]] | None = None,
        emergency_stop_fn: Callable[[], Awaitable[dict[str, Any]]] | None = None,
        clock: Callable[[], float] | None = None,
        max_output_buffer_bytes: int = MAX_OUTPUT_BUFFER_BYTES,
    ) -> None:
        validate_model_allowed(config.live_model, provider="gemini")
        self._sushi_config = config
        self._session_cfg = LiveSessionConfig.from_sushi_config(config)
        self._audio_bus = audio_bus
        self._reaper = reaper
        self._dispatcher = dispatcher
        self._safety_gate = safety_gate
        self._pill = presence_pill
        self._tray = tray_controller
        self._red_modal = red_modal
        self._privacy_guard = privacy_guard or PrivacyRouterGuard()
        self._connect_factory: ConnectFactory = connect_factory or _default_genai_connect
        self._vad_gate: Any = vad_gate or _LazySileroOrRmsVad(
            Path(config.data_dir) / "models" / "silero_vad.onnx"
        )
        self._screen_capture_fn = screen_capture_fn or _default_screen_capture
        self._uses_default_capture = screen_capture_fn is None
        self._offline_stt = offline_stt
        self._offline_tts = offline_tts
        self._offline_reply_fn = offline_reply_fn
        self._on_event = on_event
        self._on_output_audio = on_output_audio
        self._suppress_local_playback_fn = suppress_local_playback_fn
        self._last_output_sample_rate = 0
        self._execute_desktop_task_fn = execute_desktop_task_fn
        self._guide_on_screen_fn = guide_on_screen_fn
        self._set_execution_mode_fn = set_execution_mode_fn
        self._respond_to_confirmation_fn = respond_to_confirmation_fn
        self._emergency_stop_fn = emergency_stop_fn
        self._clock = clock or time.monotonic

        self._max_out_bytes = max(4096, int(max_output_buffer_bytes))
        self._out_queue: deque[bytes] = deque()
        self._out_bytes = 0
        self._out_notify = asyncio.Event()
        self._play_cancel = asyncio.Event()
        self._playback_gen = 0
        self._suppress_turn_audio = False

        self._running = False
        self._in_offline_fallback = False
        self._offline_duplex_running = False
        self._offline_duplex_task: asyncio.Task[None] | None = None
        self._offline_speak_task: asyncio.Task[None] | None = None
        self._offline_tts_cancel: asyncio.Event | None = None
        self._offline_browser_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=2048)
        self._offline_pcm_rem = bytearray()
        self._private_mode = False
        self._screen_share_enabled = False
        self._is_speaking = False
        self._vad_speaking = False
        self._vad_hangover = 0

        self._resumption_handle: str | None = None
        self._last_frame_sha256 = ""
        self._last_frame_sent_at = -1e9
        self._rolling_history: deque[str] = deque(maxlen=12)
        self._in_tx_buf: list[str] = []
        self._out_tx_buf: list[str] = []

        self._transport: LiveTransportProtocol | None = None
        self._session_cm: AbstractAsyncContextManager[LiveTransportProtocol] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._tool_tasks: dict[str, asyncio.Task[None]] = {}
        self._connect_lock = asyncio.Lock()
        self._screen_lock = asyncio.Lock()
        self._started_at = 0.0

    @property
    def is_running(self) -> bool:
        """True while the Gemini Live WebSocket session is active."""
        return self._running

    @property
    def is_offline_duplex_active(self) -> bool:
        """True while local VAD->STT->LLM->TTS duplex fallback loop is active."""
        return self._offline_duplex_running

    @property
    def is_duplex_active(self) -> bool:
        """True while either Gemini Live or offline duplex fallback is running."""
        return self._running or self._offline_duplex_running

    @property
    def is_accepting_audio(self) -> bool:
        """True when incoming browser PCM should be routed (Gemini Live or offline duplex)."""
        return self._running or self._offline_duplex_running

    @property
    def live_voice_mode(self) -> str:
        """Canonical session mode: `'live'`, `'offline_duplex'`, or `'off'`."""
        if self._running and not self._in_offline_fallback:
            return "live"
        if self._offline_duplex_running:
            return "offline_duplex"
        return "off"

    @property
    def in_offline_fallback(self) -> bool:
        """True when Live API failed/missing key and session fell back to offline STT+TTS."""
        return self._in_offline_fallback

    @property
    def screen_share_enabled(self) -> bool:
        """True only after explicit user opt-in during this session."""
        return self._screen_share_enabled

    @property
    def private_mode(self) -> bool:
        """True when `[private]` mode blocks Gemini Live cloud streaming."""
        return self._private_mode

    @property
    def resumption_handle(self) -> str | None:
        """Latest Gemini Live `session_resumption_update.new_handle`."""
        return self._resumption_handle

    @property
    def output_buffer_bytes(self) -> int:
        """Current queued 24 kHz PCM bytes in bounded jitter buffer."""
        return self._out_bytes

    @property
    def max_output_buffer_bytes(self) -> int:
        """Hard byte cap for the 24 kHz PCM jitter buffer."""
        return self._max_out_bytes

    def set_private_mode(self, enabled: bool) -> None:
        """Enable/disable `[private]` mode (auto-stops screen share and blocks Live cloud)."""
        self._private_mode = bool(enabled)
        if self._private_mode and self._screen_share_enabled:
            self._screen_share_enabled = False

    def set_screen_share(self, enabled: bool) -> None:
        """Toggle opt-in `<= 1 FPS` JPEG screen share (strictly OFF by default)."""
        want = bool(enabled)
        if want and self._private_mode:
            raise PermissionError("Screen share refused while [private] mode is active.")
        self._screen_share_enabled = want
        if not want:
            self._last_frame_sha256 = ""

    def _sync_presence(self, state: PresenceState, detail: str = "") -> None:
        if self._tray is not None:
            with contextlib.suppress(Exception):
                self._tray.set_state(state, detail)
        if self._pill is not None:
            with contextlib.suppress(Exception):
                self._pill.show_state(state, detail)
        mode_str = self.live_voice_mode
        self._schedule_emit(
            {
                "type": "presence_state",
                "state": state.value,
                "detail": detail,
                "live_voice": mode_str != "off",
                "live_voice_mode": mode_str,
                "screen_share": self._screen_share_enabled,
            }
        )

    def _schedule_emit(self, payload: dict[str, Any]) -> None:
        if self._on_event is None:
            return
        try:
            res = self._on_event(payload)
            if inspect.isawaitable(res):
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    return
                t = loop.create_task(self._await_ignored(res), name="sushi-live-emit")
                self._tasks.add(t)
                t.add_done_callback(self._tasks.discard)
        except Exception as exc:
            logger.debug("live_voice.emit_failed err=%s", exc)

    @staticmethod
    async def _await_ignored(coro: Any) -> None:
        with contextlib.suppress(Exception):
            await coro

    async def _emit(self, payload: dict[str, Any]) -> None:
        if self._on_event is None:
            return
        res = self._on_event(payload)
        if inspect.isawaitable(res):
            await res

    def _mark_speaking(self, active: bool) -> None:
        self._is_speaking = bool(active)
        if active:
            self._sync_presence(PresenceState.SPEAKING, "Live Voice")
        elif self._running:
            self._sync_presence(PresenceState.LISTENING, "Live Voice")

    def _enqueue_output_pcm(self, chunk: bytes) -> None:
        if not chunk:
            return
        if not self._out_queue and self._play_cancel.is_set():
            self._play_cancel = asyncio.Event()
        if len(chunk) >= self._max_out_bytes:
            self._out_queue.clear()
            tail = chunk[-self._max_out_bytes :]
            self._out_queue.append(tail)
            self._out_bytes = len(tail)
            self._out_notify.set()
            return
        while self._out_bytes + len(chunk) > self._max_out_bytes and self._out_queue:
            dropped = self._out_queue.popleft()
            self._out_bytes = max(0, self._out_bytes - len(dropped))
        self._out_queue.append(chunk)
        self._out_bytes += len(chunk)
        self._out_notify.set()

    def _clear_output_buffer(self) -> None:
        self._out_queue.clear()
        self._out_bytes = 0

    def _build_connect_dict(self) -> dict[str, Any]:
        return {
            "api_key": self._session_cfg.api_key,
            "response_modalities": ["AUDIO"],
            "output_audio_transcription": {},
            "input_audio_transcription": {},
            "sliding_window_trigger_tokens": self._session_cfg.sliding_window_trigger_tokens,
            "session_resumption": True,
            "resumption_handle": self._resumption_handle,
            "duplex": self._session_cfg.duplex,
            "system_instruction": self._session_cfg.system_instruction,
            "tools": _live_tool_schemas(),
        }

    async def _open_transport(self, *, reseed_summary: bool) -> LiveTransportProtocol:
        async with self._connect_lock:
            await self._close_transport()
            cm = self._connect_factory(self._session_cfg.model, self._build_connect_dict())
            transport = await cm.__aenter__()
            self._session_cm = cm
            self._transport = transport
            if reseed_summary and self._rolling_history and not self._resumption_handle:
                summary = "Previous live conversation context:\n" + "\n".join(
                    self._rolling_history
                )
                await transport.send_client_content(turns=summary, turn_complete=False)
            return transport

    async def _close_transport(self) -> None:
        cm = self._session_cm
        self._session_cm = None
        self._transport = None
        if cm is not None:
            with contextlib.suppress(Exception):
                await cm.__aexit__(None, None, None)

    async def start(self, config: LiveSessionConfig | None = None) -> None:
        """Start Gemini Live session, killing offline speech workers (0 MB idle STT/TTS)."""
        if config is not None:
            validate_model_allowed(config.model, provider="gemini")
            self._session_cfg = config
        if self._private_mode:
            raise PrivacyBlockedError(
                categories=("explicit_private_tag",),
                redacted_preview="[private] mode active",
                message="Gemini Live blocked under [private] mode.",
            )
        if self._running:
            return

        # Strict mutual exclusion: kill offline STT/TTS workers before starting Live
        await self._reaper.kill_all()
        self._audio_bus.set_mode(AudioBusMode.GEMINI_LIVE)
        self._screen_share_enabled = False
        self._in_offline_fallback = False
        self._running = True
        self._started_at = self._clock()
        self._play_cancel = asyncio.Event()
        self._clear_output_buffer()

        if not self._session_cfg.api_key.strip():
            await self._activate_offline_fallback("GEMINI_API_KEY missing")
            return

        try:
            await self._open_transport(reseed_summary=False)
        except Exception as exc:
            logger.warning("live_voice.connect_failed err=%s", exc)
            await self._activate_offline_fallback(str(exc))
            return

        self._sync_presence(PresenceState.LISTENING, "Live Voice")
        self._spawn_task(self._receive_loop(), "sushi-live-recv")
        self._spawn_task(self._playback_loop(), "sushi-live-play")
        self._spawn_task(self._mic_subscribe_loop(), "sushi-live-mic")
        self._spawn_task(self._screen_share_loop(), "sushi-live-screen")
        self._spawn_task(self._duration_watchdog_loop(), "sushi-live-ttl")

    def _spawn_task(self, coro: Any, name: str) -> asyncio.Task[None]:
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _should_play_local(self) -> bool:
        if self._suppress_local_playback_fn is None:
            return True
        try:
            return not bool(self._suppress_local_playback_fn())
        except Exception:
            return True

    def _vad_threshold(self, default: float = 0.5) -> float:
        if self._vad_gate is None:
            return default
        raw = getattr(self._vad_gate, "threshold", None)
        if raw is None:
            raw = getattr(self._vad_gate, "_threshold", default)
        if raw is None:
            return default
        try:
            return float(raw)
        except (TypeError, ValueError):
            return default

    async def _emit_output_pcm(self, chunk: bytes, *, sample_rate: int) -> None:
        if not chunk:
            return
        sr = max(8000, int(sample_rate))
        if self._last_output_sample_rate != sr:
            self._last_output_sample_rate = sr
            await self._emit({"type": "live_voice_audio_meta", "sample_rate": sr})
        if self._on_output_audio is not None:
            res = self._on_output_audio(chunk)
            if inspect.isawaitable(res):
                await res

    def _clear_offline_browser_queue(self) -> None:
        self._offline_pcm_rem.clear()
        while True:
            try:
                self._offline_browser_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    def _enqueue_offline_browser_block(self, block: bytes) -> None:
        if self._offline_browser_queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self._offline_browser_queue.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            self._offline_browser_queue.put_nowait(block)

    async def _activate_offline_fallback(self, reason: str) -> None:
        self._in_offline_fallback = True
        self._running = False
        self._screen_share_enabled = False
        self._is_speaking = False
        self._last_output_sample_rate = 0
        self._play_cancel.set()
        self._clear_output_buffer()
        self._clear_offline_browser_queue()
        self._in_tx_buf.clear()
        self._out_tx_buf.clear()
        self._out_notify.set()
        current = asyncio.current_task()
        to_cancel = [t for t in list(self._tasks) if t is not current and not t.done()]
        for task in to_cancel:
            task.cancel()
        for task in to_cancel:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._tasks.clear()
        await self._close_transport()
        self._audio_bus.set_mode(AudioBusMode.ACTIVE_STT)
        start_duplex = self._offline_stt is not None and not self._offline_duplex_running
        if start_duplex:
            self._offline_duplex_running = True
            self._sync_presence(PresenceState.LISTENING, "Offline Voice Fallback")
        else:
            self._sync_presence(PresenceState.IDLE, "Offline Voice Fallback")
        await self._emit(
            {
                "type": "live_voice_fallback",
                "reason": reason,
                "mode": "local_whisper_piper",
                "offline_duplex": self._offline_duplex_running,
                "live_voice_mode": self.live_voice_mode,
            }
        )
        if start_duplex:
            ready_ev = asyncio.Event()
            self._offline_duplex_task = asyncio.create_task(
                self._offline_duplex_loop(ready_ev=ready_ev),
                name="sushi-offline-live-duplex",
            )
            await ready_ev.wait()

    async def _speak_offline_reply(self, reply_text: str) -> None:
        if self._offline_tts is None or not reply_text:
            return
        cancel_ev = asyncio.Event()
        self._offline_tts_cancel = cancel_ev
        self._is_speaking = True
        self._sync_presence(PresenceState.SPEAKING, "[LIVE JARVIS]")
        try:
            synth_fn = getattr(self._offline_tts, "synthesize_stream", None)
            if callable(synth_fn) and (
                self._on_output_audio is not None or not self._should_play_local()
            ):
                play_local = self._should_play_local()
                try:
                    # Active user-initiated Live Voice replies must not be muted by FocusGuard.
                    synth_params = inspect.signature(synth_fn).parameters
                    synth_kw: dict[str, Any] = {"cancel_event": cancel_ev}
                    if "urgent" in synth_params:
                        synth_kw["urgent"] = True
                    stream = synth_fn(reply_text, **synth_kw).__aiter__()
                    try:
                        first = await stream.__anext__()
                    except StopAsyncIteration:
                        return
                    if cancel_ev.is_set():
                        return
                    first_rate = int(getattr(first, "sample_rate", LIVE_OUTPUT_SAMPLE_RATE))

                    async def _relay_gen(
                        head: Any = first, it: Any = stream
                    ) -> AsyncIterator[bytes]:
                        pcm_head = bytes(getattr(head, "pcm_int16", b""))
                        sr_head = int(getattr(head, "sample_rate", first_rate))
                        if pcm_head:
                            await self._emit_output_pcm(pcm_head, sample_rate=sr_head)
                            yield pcm_head
                        async for item in it:
                            if cancel_ev.is_set():
                                return
                            pcm_b = bytes(getattr(item, "pcm_int16", b""))
                            sr_i = int(getattr(item, "sample_rate", sr_head))
                            if pcm_b:
                                await self._emit_output_pcm(pcm_b, sample_rate=sr_i)
                                yield pcm_b

                    if play_local:
                        await self._audio_bus.play_pcm(
                            _relay_gen(),
                            sample_rate=first_rate,
                            cancel_event=cancel_ev,
                        )
                    else:
                        async for _chunk in _relay_gen():
                            if cancel_ev.is_set():
                                break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("live_voice.offline_tts_stream_failed err=%s", exc)
            else:
                speak_params = inspect.signature(self._offline_tts.speak).parameters
                speak_kw: dict[str, Any] = {"cancel_event": cancel_ev}
                if "urgent" in speak_params:
                    speak_kw["urgent"] = True
                await self._offline_tts.speak(reply_text, **speak_kw)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("live_voice.offline_tts_speak_failed err=%s", exc)
        finally:
            self._is_speaking = False
            if self._offline_tts_cancel is cancel_ev:
                self._offline_tts_cancel = None
            if self._offline_duplex_running:
                self._sync_presence(PresenceState.LISTENING, "[LIVE JARVIS]")

    async def _run_offline_text_turn(
        self,
        text: str,
        *,
        emit_user_transcript: bool = True,
        await_tts: bool = False,
    ) -> str:
        if emit_user_transcript:
            await self._emit(
                {
                    "type": "live_voice_transcript",
                    "role": "user",
                    "text": text,
                    "final": True,
                    "offline": True,
                }
            )
        cmd = parse_voice_mode_command(text)
        if cmd == "exit_live":
            self._offline_duplex_running = False
            self._sync_presence(PresenceState.IDLE, "Ready")
            return ""
        if cmd == "barge_in":
            await self.interrupt(reason="vad_speech")
            return ""
        if self._offline_speak_task is not None and not self._offline_speak_task.done():
            await self.interrupt(reason="vad_speech")
            self._offline_speak_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._offline_speak_task
        try:
            reply = (
                await self._offline_reply_fn(text)
                if self._offline_reply_fn is not None
                else f"Offline echo: {text}"
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("live_voice.offline_reply_failed err=%s", exc)
            reply = f"Local fallback error: {redact_secrets(str(exc))}"
        await self._emit(
            {
                "type": "live_voice_transcript",
                "role": "assistant",
                "text": reply,
                "final": True,
                "offline": True,
            }
        )
        if not reply:
            return ""
        if await_tts:
            await self._speak_offline_reply(reply)
        else:
            def _on_speak_done(done_task: asyncio.Task[None]) -> None:
                if done_task.cancelled():
                    return
                with contextlib.suppress(Exception):
                    exc = done_task.exception()
                    if exc is not None:
                        logger.warning("live_voice.offline_tts_turn_failed err=%s", exc)

            self._offline_speak_task = asyncio.create_task(
                self._speak_offline_reply(reply), name="sushi-offline-tts-turn"
            )
            self._offline_speak_task.add_done_callback(_on_speak_done)
        return reply

    async def _offline_duplex_loop(
        self, *, ready_ev: asyncio.Event | None = None
    ) -> None:
        """Continuous local VAD -> STT -> LLM -> TTS duplex fallback loop with barge-in."""
        speech_blocks: list[np.ndarray] = []
        in_speech = False
        speech_count = 0
        silence_count = 0
        vad_thresh = self._vad_threshold(0.30)
        end_blocks = int(getattr(self._vad_gate, "_end_silence_blocks", 20))
        fast_blocks = int(getattr(self._vad_gate, "_fast_exit_silence_blocks", 8))
        short_max = int(getattr(self._vad_gate, "_short_command_max_blocks", 31))
        merged_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=2048)
        is_browser_active = getattr(self._audio_bus, "is_browser_mic_active", None)
        open_q_fn = getattr(self._audio_bus, "open_mic_queue", None)
        close_q_fn = getattr(self._audio_bus, "close_mic_queue", None)
        hw_queue: asyncio.Queue[bytes] | None = (
            open_q_fn("offline_live_duplex") if callable(open_q_fn) else None
        )

        def _push_merged(pcm_chunk: bytes) -> None:
            if merged_queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    merged_queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                merged_queue.put_nowait(pcm_chunk)

        async def _pump_hw_mic() -> None:
            try:
                if hw_queue is not None:
                    while self._offline_duplex_running:
                        chunk = await hw_queue.get()
                        if not self._offline_duplex_running:
                            break
                        if callable(is_browser_active) and is_browser_active():
                            continue
                        _push_merged(chunk)
                else:
                    async for chunk in self._audio_bus.subscribe_mic("offline_live_duplex"):
                        if not self._offline_duplex_running:
                            break
                        if callable(is_browser_active) and is_browser_active():
                            continue
                        _push_merged(chunk)
            except asyncio.CancelledError:
                raise

        async def _pump_browser_mic() -> None:
            try:
                while self._offline_duplex_running:
                    chunk = await self._offline_browser_queue.get()
                    _push_merged(chunk)
            except asyncio.CancelledError:
                raise

        hw_pump = asyncio.create_task(_pump_hw_mic(), name="sushi-offline-hw-pump")
        br_pump = asyncio.create_task(_pump_browser_mic(), name="sushi-offline-br-pump")
        if ready_ev is not None:
            ready_ev.set()

        try:
            while self._offline_duplex_running:
                chunk = await merged_queue.get()
                if not self._offline_duplex_running:
                    break
                arr = np.frombuffer(chunk, dtype=np.int16)
                if not arr.size:
                    continue
                prob = (
                    self._vad_gate.step_prob(arr)
                    if self._vad_gate is not None
                    else (
                        0.8
                        if float(np.sqrt(np.mean(_to_float32(arr) ** 2))) >= 0.02
                        else 0.0
                    )
                )
                is_speech = prob >= vad_thresh
                if is_speech and self._is_speaking:
                    await self.interrupt(reason="vad_speech")
                if not in_speech:
                    if is_speech:
                        in_speech = True
                        speech_blocks = [arr.copy()]
                        speech_count = 1
                        silence_count = 0
                    continue

                speech_blocks.append(arr.copy())
                if is_speech:
                    speech_count += 1
                    silence_count = 0
                else:
                    silence_count += 1

                limit = (
                    min(end_blocks, fast_blocks)
                    if speech_count <= short_max
                    else end_blocks
                )
                if silence_count >= limit or len(speech_blocks) >= 625:
                    wav_bytes = pcm_to_wav_bytes(
                        np.concatenate(speech_blocks), sample_rate=SAMPLE_RATE
                    )
                    in_speech = False
                    speech_blocks = []
                    speech_count = 0
                    silence_count = 0
                    if self._offline_stt is None:
                        continue
                    text = await self._offline_stt.transcribe(wav_bytes, language="en")
                    if not text.strip():
                        continue
                    await self._run_offline_text_turn(
                        text, emit_user_transcript=True, await_tts=False
                    )
                    if not self._offline_duplex_running:
                        break
        except asyncio.CancelledError:
            raise
        finally:
            for pump in (hw_pump, br_pump):
                if not pump.done():
                    pump.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await pump
            if hw_queue is not None and callable(close_q_fn):
                close_q_fn("offline_live_duplex")
            if (
                self._offline_speak_task is not None
                and not self._offline_speak_task.done()
            ):
                self._offline_speak_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._offline_speak_task
            self._offline_speak_task = None
            was_running = self._offline_duplex_running
            self._offline_duplex_running = False
            if was_running:
                self._sync_presence(PresenceState.IDLE, "Ready")

    async def run_offline_fallback_turn(
        self, wav_bytes: bytes, *, language: str = "en"
    ) -> str:
        """Execute a full local offline STT -> LLMRouter/fallback -> LocalTts turn."""
        if self._offline_stt is None:
            raise LiveVoiceError("Offline STT fallback engine is not configured.")
        text = await self._offline_stt.transcribe(wav_bytes, language=language)
        await self._emit(
            {
                "type": "live_voice_transcript",
                "role": "user",
                "text": text,
                "final": True,
                "offline": True,
            }
        )
        if not text:
            return ""
        reply = (
            await self._offline_reply_fn(text)
            if self._offline_reply_fn is not None
            else f"Offline echo: {text}"
        )
        await self._emit(
            {
                "type": "live_voice_transcript",
                "role": "assistant",
                "text": reply,
                "final": True,
                "offline": True,
            }
        )
        if self._offline_tts is not None and reply:
            await self._speak_offline_reply(reply)
        return reply

    async def feed_audio_pcm(self, pcm_int16: bytes) -> None:
        """Feed 16 kHz mono int16 PCM input through Live WSS or offline duplex fallback."""
        if not pcm_int16 or not self.is_accepting_audio:
            return
        if self._in_offline_fallback:
            frame_bytes = BLOCK_SAMPLES * 2
            self._offline_pcm_rem.extend(pcm_int16)
            while len(self._offline_pcm_rem) >= frame_bytes:
                blk = bytes(self._offline_pcm_rem[:frame_bytes])
                del self._offline_pcm_rem[:frame_bytes]
                self._enqueue_offline_browser_block(blk)
            return
        transport = self._transport
        if transport is None:
            return

        arr = np.frombuffer(pcm_int16, dtype=np.int16)
        vad_thresh = self._vad_threshold(0.5)
        speech_active = False
        if arr.size:
            f32 = _to_float32(arr)
            rms = float(np.sqrt(np.mean(f32 * f32)))
            if self._vad_gate is not None and arr.size >= BLOCK_SAMPLES:
                # Step VAD on 512-sample chunks using the gate's configured threshold
                for idx in range(0, arr.size - BLOCK_SAMPLES + 1, BLOCK_SAMPLES):
                    prob = self._vad_gate.step_prob(arr[idx : idx + BLOCK_SAMPLES])
                    if prob >= vad_thresh:
                        speech_active = True
            else:
                speech_active = rms >= 0.02

        if self._is_speaking:
            if not self._session_cfg.duplex:
                # Anti-echo default: suppress mic upload while 24 kHz speaker audio plays
                return
            if speech_active:
                await self.interrupt(reason="vad_speech")

        if self._session_cfg.duplex:
            # Server-side automatic VAD is enabled (disabled=False):
            # emit audio_stream_end=True when speech stops/pauses; NEVER activity_start/end.
            if speech_active:
                self._vad_speaking = True
                self._vad_hangover = DEFAULT_VAD_HANGOVER_BLOCKS
            elif self._vad_speaking:
                if self._vad_hangover > 0:
                    self._vad_hangover -= 1
                else:
                    self._vad_speaking = False
                    await transport.send_realtime_input(audio_stream_end=True)
                    return
        else:
            # Manual client-side VAD (disabled=True):
            # emit activity_start / activity_end only; NEVER audio_stream_end.
            if speech_active:
                if not self._vad_speaking:
                    self._vad_speaking = True
                    await transport.send_realtime_input(activity_start={})
                self._vad_hangover = DEFAULT_VAD_HANGOVER_BLOCKS
            elif self._vad_speaking:
                if self._vad_hangover > 0:
                    self._vad_hangover -= 1
                else:
                    self._vad_speaking = False
                    await transport.send_realtime_input(activity_end={})
                    return
            else:
                return

        await transport.send_realtime_input(
            audio={"data": pcm_int16, "mime_type": f"audio/pcm;rate={LIVE_INPUT_SAMPLE_RATE}"}
        )

    async def feed_text(self, text: str) -> None:
        """Send text into active Live session or offline duplex fallback after screening."""
        cleaned = text.strip()
        if not cleaned:
            return
        if not self._running:
            if self._in_offline_fallback or self._offline_duplex_running:
                await self._run_offline_text_turn(
                    cleaned, emit_user_transcript=True, await_tts=True
                )
            return
        if self._private_mode:
            raise PrivacyBlockedError(
                categories=("explicit_private_tag",),
                redacted_preview="[private] mode active",
                message="Gemini Live blocked under [private] mode.",
            )
        scan = self._privacy_guard.scan_text(cleaned)
        if scan.sensitive:
            raise PrivacyBlockedError(
                categories=scan.categories,
                redacted_preview=scan.redacted_text,
            )
        transport = self._transport
        if transport is None:
            raise LiveVoiceError("Live transport is not connected.")
        await transport.send_realtime_input(text=cleaned)

    async def send_screen_frame_once(self) -> bool:
        """Capture and upload one `<= 1 FPS` JPEG frame if enabled and privacy-safe."""
        async with self._screen_lock:
            if not self._running or not self._screen_share_enabled or self._private_mode:
                return False
            transport = self._transport
            if transport is None:
                return False

            now = self._clock()
            min_interval = 1.0 / min(1.0, max(0.1, self._session_cfg.screen_fps))
            if (now - self._last_frame_sent_at) < min_interval:
                return False

            raw_bytes, window_title = await asyncio.to_thread(self._screen_capture_fn)
            if window_title and (
                _SENSITIVE_WINDOW_RE.search(window_title)
                or self._privacy_guard.scan_text(window_title).sensitive
            ):
                self._screen_share_enabled = False
                safe_title = redact_secrets(
                    self._privacy_guard.scan_text(window_title).redacted_text
                )
                await self._emit(
                    {
                        "type": "error",
                        "code": "VISION_PRIVACY_BLOCKED",
                        "message": f"Screen share paused on sensitive window '{safe_title}'.",
                        "details": {"window_title": safe_title},
                    }
                )
                return False

            bounded_jpeg = (
                raw_bytes
                if self._uses_default_capture and len(raw_bytes) <= MAX_SCREEN_JPEG_BYTES
                else await asyncio.to_thread(_downscale_and_bound_jpeg, raw_bytes)
            )
            frame_hash = hashlib.sha256(bounded_jpeg).hexdigest()
            if frame_hash == self._last_frame_sha256:
                return False

            self._last_frame_sha256 = frame_hash
            self._last_frame_sent_at = now
            await transport.send_realtime_input(
                video={"data": bounded_jpeg, "mime_type": "image/jpeg"}
            )
            return True

    async def interrupt(
        self,
        reason: Literal[
            "vad_speech", "double_clap", "hotkey", "pill_stop", "gesture_stop"
        ] = "pill_stop",
    ) -> BargeInEvent:
        """Immediately cancel/flush 24 kHz playback & sync PresencePill -> LISTENING."""
        self._playback_gen += 1
        self._suppress_turn_audio = True
        self._play_cancel.set()
        self._clear_output_buffer()
        ev = self._audio_bus.trigger_barge_in(reason, cancel_event=self._play_cancel)
        if (
            reason != "vad_speech"
            and not self._session_cfg.duplex
            and self._transport is not None
            and self._running
        ):
            with contextlib.suppress(Exception):
                await self._transport.send_realtime_input(activity_start={})
        if self._offline_tts_cancel is not None:
            self._offline_tts_cancel.set()
        if self._offline_tts is not None:
            with contextlib.suppress(Exception):
                self._offline_tts.barge_in(reason=reason, cancel_event=self._offline_tts_cancel)
        self._is_speaking = False
        self._sync_presence(PresenceState.LISTENING, "Listening")
        await self._emit(
            {
                "type": "barge_in",
                "reason": ev.reason,
                "flushed_ms": ev.flushed_ms,
            }
        )
        return ev

    async def _mic_subscribe_loop(self) -> None:
        is_browser_active = getattr(self._audio_bus, "is_browser_mic_active", None)
        try:
            async for chunk in self._audio_bus.subscribe_mic("gemini_live"):
                if not self._running:
                    break
                if callable(is_browser_active) and is_browser_active():
                    continue
                if self._audio_bus.is_running:
                    await self.feed_audio_pcm(chunk)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("live_voice.mic_loop_stopped err=%s", exc)
            await self._emit(
                {
                    "type": "error",
                    "code": "live_voice_error",
                    "message": redact_secrets(str(exc)),
                    "details": {},
                }
            )

    async def _screen_share_loop(self) -> None:
        interval = 1.0 / min(1.0, max(0.1, self._session_cfg.screen_fps))
        try:
            while self._running:
                await asyncio.sleep(interval)
                if self._screen_share_enabled:
                    try:
                        await self.send_screen_frame_once()
                    except Exception as exc:
                        logger.warning("live_voice.screen_share_frame_failed err=%s", exc)
        except asyncio.CancelledError:
            raise

    async def _duration_watchdog_loop(self) -> None:
        try:
            while self._running:
                elapsed = self._clock() - self._started_at
                if elapsed >= self._session_cfg.max_duration_s:
                    logger.info(
                        "live_voice.max_duration_reached elapsed_s=%.1f", elapsed
                    )
                    await self.stop()
                    return
                await asyncio.sleep(min(1.0, max(0.05, self._session_cfg.max_duration_s / 10.0)))
        except asyncio.CancelledError:
            raise

    async def _playback_loop(self) -> None:
        try:
            while self._running:
                if not self._out_queue:
                    while (
                        self._running
                        and self._is_speaking
                        and not self._play_cancel.is_set()
                        and int(getattr(self._audio_bus, "output_queued_bytes", 0)) > 0
                    ):
                        await asyncio.sleep(0.02)
                    self._out_notify.clear()
                    if self._is_speaking:
                        self._mark_speaking(False)
                    if not self._out_queue and self._running:
                        await self._out_notify.wait()
                    continue

                if self._play_cancel.is_set():
                    self._play_cancel = asyncio.Event()
                cancel_ev = self._play_cancel
                batch_gen = self._playback_gen
                self._mark_speaking(True)

                async def _chunk_gen(
                    ev: asyncio.Event = cancel_ev, gen_id: int = batch_gen
                ) -> AsyncIterator[bytes]:
                    while (
                        self._running
                        and not ev.is_set()
                        and self._playback_gen == gen_id
                    ):
                        if self._out_queue:
                            chunk = self._out_queue.popleft()
                            self._out_bytes = max(0, self._out_bytes - len(chunk))
                            yield chunk
                            await self._emit_output_pcm(chunk, sample_rate=LIVE_OUTPUT_SAMPLE_RATE)
                        else:
                            self._out_notify.clear()
                            try:
                                await asyncio.wait_for(self._out_notify.wait(), timeout=0.05)
                            except TimeoutError:
                                break

                if self._should_play_local():
                    await self._audio_bus.play_pcm(
                        _chunk_gen(),
                        sample_rate=LIVE_OUTPUT_SAMPLE_RATE,
                        cancel_event=cancel_ev,
                    )
                else:
                    async for _chunk in _chunk_gen():
                        if cancel_ev.is_set():
                            break
        except asyncio.CancelledError:
            raise

    @staticmethod
    def _redact_tool_value(
        value: Any, guard: PrivacyRouterGuard, *, _depth: int = 0
    ) -> Any:
        if _depth >= 4:
            return "[...]"
        if isinstance(value, str):
            return redact_secrets(guard.scan_text(value).redacted_text)
        if isinstance(value, Mapping):
            return {
                str(k): LiveVoiceSession._redact_tool_value(v, guard, _depth=_depth + 1)
                for k, v in value.items()
            }
        if isinstance(value, list | tuple):
            return [
                LiveVoiceSession._redact_tool_value(item, guard, _depth=_depth + 1)
                for item in value
            ]
        return value

    @staticmethod
    def _tool_tier_level(name: str) -> int:
        if name.strip().lower() in TIER2_DESKTOP_TOOLS:
            return 2
        return 0

    async def _execute_tool_call(self, fc: Any) -> None:
        call_id = str(getattr(fc, "id", "") or "")
        name = str(getattr(fc, "name", "") or "").strip()
        low_name = name.lower()
        raw_args = getattr(fc, "args", None)
        args_obj = dict(raw_args) if isinstance(raw_args, Mapping) else {}
        if low_name in {
            "execute_desktop_task",
            "guide_on_screen",
            "set_execution_mode",
            "respond_to_confirmation",
            "emergency_stop",
        }:
            await self._emit(
                {
                    "type": "live_tool_status",
                    "call_id": call_id or name,
                    "tool": low_name,
                    "status": "running",
                }
            )
            try:
                if low_name == "execute_desktop_task":
                    instruction = str(args_obj.get("instruction") or "").strip()
                    mode_opt = (
                        str(args_obj["mode"]).strip() if args_obj.get("mode") is not None else None
                    )
                    if not instruction:
                        resp: dict[str, Any] = {
                            "ok": False,
                            "error_code": "INVALID_INSTRUCTION",
                            "error": "instruction is required.",
                        }
                    elif self._execute_desktop_task_fn is not None:
                        resp = await self._execute_desktop_task_fn(instruction, mode_opt)
                    else:
                        resp = {
                            "ok": False,
                            "error_code": "DESKTOP_TASK_UNAVAILABLE",
                            "error": "Desktop task handler is not configured.",
                        }
                elif low_name == "guide_on_screen":
                    instruction = str(args_obj.get("instruction") or "").strip()
                    if self._guide_on_screen_fn is not None:
                        resp = await self._guide_on_screen_fn(instruction)
                    else:
                        resp = {"ok": False, "error_code": "GUIDE_UNAVAILABLE"}
                elif low_name == "set_execution_mode":
                    mode_val = str(args_obj.get("mode") or "background").strip()
                    priv_app = (
                        str(args_obj["private_app"]).strip()
                        if args_obj.get("private_app") is not None
                        else None
                    )
                    if self._set_execution_mode_fn is not None:
                        resp = await self._set_execution_mode_fn(mode_val, priv_app)
                    else:
                        resp = {"ok": False, "error_code": "MODE_SWITCH_UNAVAILABLE"}
                elif low_name == "respond_to_confirmation":
                    approved_val = bool(args_obj.get("approved", False))
                    if self._respond_to_confirmation_fn is not None:
                        resp = await self._respond_to_confirmation_fn(approved_val)
                    else:
                        resp = {"ok": False, "error_code": "CONFIRMATION_UNAVAILABLE"}
                else:  # emergency_stop
                    await self.interrupt(reason="pill_stop")
                    if self._emergency_stop_fn is not None:
                        resp = await self._emergency_stop_fn()
                    else:
                        flushed = 0
                        with contextlib.suppress(Exception):
                            import sushi_native

                            flushed = int(sushi_native.input_guard.trigger_global_abort() or 0)
                        resp = {"ok": True, "aborted": True, "flushed_count": flushed}
            except asyncio.CancelledError:
                await self._emit(
                    {
                        "type": "live_tool_status",
                        "call_id": call_id or name,
                        "tool": low_name,
                        "status": "cancelled",
                    }
                )
                raise
            except Exception as exc:
                resp = {
                    "ok": False,
                    "error_code": "TOOL_EXECUTION_ERROR",
                    "error": redact_secrets(str(exc)),
                }
            await self._emit(
                {
                    "type": "live_tool_status",
                    "call_id": call_id or name,
                    "tool": low_name,
                    "status": "ok" if resp.get("ok") else "error",
                    "result": resp,
                }
            )
            transport = self._transport
            if transport is not None and self._running:
                await transport.send_tool_response(
                    function_responses=[
                        {"id": call_id or name, "name": name, "response": resp}
                    ]
                )
            return

        outcome: ToolCallOutcome
        if low_name not in ALLOWED_DESKTOP_TOOLS:
            outcome = ToolCallOutcome(
                tool=name,
                args={},
                ok=False,
                error_code="UNKNOWN_TOOL",
                error=f"Unsupported desktop tool '{name}'.",
                safety_tier=SafetyTier.RED,
            )
            transport = self._transport
            if transport is not None and self._running:
                await transport.send_tool_response(
                    function_responses=[
                        {
                            "id": call_id or name,
                            "name": name,
                            "response": outcome.to_dict(),
                        }
                    ]
                )
            return

        if raw_args is not None and not isinstance(raw_args, Mapping):
            outcome = ToolCallOutcome(
                tool=name,
                args={},
                ok=False,
                error_code="INVALID_TOOL_ARGS",
                error=f"Desktop tool '{name}' arguments must be a JSON object.",
                safety_tier=SafetyTier.RED,
            )
            transport = self._transport
            if transport is not None and self._running:
                await transport.send_tool_response(
                    function_responses=[
                        {
                            "id": call_id or name,
                            "name": name,
                            "response": outcome.to_dict(),
                        }
                    ]
                )
            return

        args = dict(raw_args) if isinstance(raw_args, Mapping) else {}
        safe_modal_args = self._redact_tool_value(args, self._privacy_guard)
        tier_level = self._tool_tier_level(name)
        tier = self._safety_gate.classify(
            ExecutionRequest(
                tool_name=name,
                tier_level=tier_level,
                args=args,
                session_id=self._session_cfg.session_id,
                source="live_voice",
            )
        )

        try:
            gate_owns_modal = (
                getattr(self._safety_gate, "_red_modal", None) is self._red_modal
            )
            if tier == SafetyTier.RED and self._red_modal is not None and not gate_owns_modal:
                exec_task = asyncio.create_task(
                    self._dispatcher.execute(
                        name, args, session_id=self._session_cfg.session_id
                    ),
                    name=f"live-tool-{call_id or name}",
                )
                modal_req_id = await self._safety_gate.wait_for_pending_request_id(exec_task)
                if modal_req_id is None or exec_task.done():
                    outcome = await exec_task
                else:
                    self._sync_presence(PresenceState.APPROVAL_NEEDED, f"Approve: {name}")
                    modal_task = asyncio.create_task(
                        self._red_modal.prompt_approval(
                            modal_req_id,
                            action=name,
                            summary=f"Gemini Live tool '{name}' ({safe_modal_args})",
                            timeout_s=self._session_cfg.approval_ttl_s,
                        ),
                        name=f"live-modal-{modal_req_id}",
                    )
                    done, _ = await asyncio.wait(
                        {exec_task, modal_task}, return_when=asyncio.FIRST_COMPLETED
                    )
                    if modal_task in done and not exec_task.done():
                        modal_res = await modal_task
                        if modal_res.decision in ("approve", "deny"):
                            with contextlib.suppress(Exception):
                                self._safety_gate.resolve_approval(
                                    modal_req_id, decision=modal_res.decision
                                )
                            outcome = await exec_task
                        else:
                            exec_task.cancel()
                            with contextlib.suppress(asyncio.CancelledError, Exception):
                                await exec_task
                            outcome = ToolCallOutcome(
                                tool=name,
                                args=args,
                                ok=False,
                                error_code="APPROVAL_TIMEOUT_FAIL_CLOSED",
                                error=f"Red-tier tool '{name}' timed out fail-closed.",
                                safety_tier=SafetyTier.RED,
                            )
                    else:
                        if not modal_task.done():
                            modal_task.cancel()
                            with contextlib.suppress(asyncio.CancelledError, Exception):
                                await modal_task
                        outcome = await exec_task
            else:
                if tier == SafetyTier.RED:
                    self._sync_presence(PresenceState.APPROVAL_NEEDED, f"Approve: {name}")
                outcome = await self._dispatcher.execute(
                    name, args, session_id=self._session_cfg.session_id
                )
        except SafetyError as exc:
            outcome = ToolCallOutcome(
                tool=name,
                args=args,
                ok=False,
                error_code=exc.error_code,
                error=exc.message,
                safety_tier=tier,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            outcome = ToolCallOutcome(
                tool=name,
                args=args,
                ok=False,
                error_code="TOOL_EXECUTION_ERROR",
                error=str(exc),
                safety_tier=tier,
            )
        finally:
            if self._running:
                self._sync_presence(PresenceState.LISTENING, "Live Voice")

        transport = self._transport
        if transport is not None and self._running:
            await transport.send_tool_response(
                function_responses=[
                    {"id": call_id, "name": name, "response": outcome.to_dict()}
                ]
            )

    async def _handle_server_message(self, msg: Any) -> bool:
        """Process one LiveServerMessage; return True if GoAway requires reconnect."""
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
            if parts and not self._suppress_turn_audio:
                for part in parts:
                    inline_data = getattr(part, "inline_data", None)
                    data = getattr(inline_data, "data", None) if inline_data is not None else None
                    if isinstance(data, (bytes, bytearray)) and data:
                        self._enqueue_output_pcm(bytes(data))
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
                    await self._emit(
                        {
                            "type": "live_voice_transcript",
                            "role": "assistant",
                            "text": out_txt,
                            "final": False,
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
                    await self._emit(
                        {
                            "type": "live_voice_transcript",
                            "role": "assistant",
                            "text": final_out,
                            "final": True,
                        }
                    )

        tool_call = getattr(msg, "tool_call", None)
        if tool_call is not None:
            for fc in getattr(tool_call, "function_calls", ()) or ():
                cid = str(getattr(fc, "id", "") or "")
                t = self._spawn_task(self._execute_tool_call(fc), f"sushi-live-tool-{cid}")
                if cid:
                    self._tool_tasks[cid] = t

                    def _clear_tool_task(
                        _done: asyncio.Task[None], key: str = cid
                    ) -> None:
                        self._tool_tasks.pop(key, None)

                    t.add_done_callback(_clear_tool_task)

        cancellation = getattr(msg, "tool_call_cancellation", None)
        if cancellation is not None:
            for cid in getattr(cancellation, "ids", ()) or ():
                task = self._tool_tasks.pop(str(cid), None)
                if task is not None and not task.done():
                    task.cancel()

        return getattr(msg, "go_away", None) is not None

    @staticmethod
    def _is_recoverable_error(exc: BaseException) -> bool:
        msg = str(exc).lower()
        if any(code in msg for code in ("1007", "1011", "go_away", "goaway", "1006")):
            return True
        return not any(
            fatal in msg for fatal in ("429", "quota", "resource_exhausted", "401", "403")
        )

    async def _receive_loop(self) -> None:
        reconnects = 0
        try:
            while self._running:
                transport = self._transport
                if transport is None:
                    break
                should_reconnect = False
                try:
                    async for msg in transport.receive():
                        if not self._running:
                            return
                        if await self._handle_server_message(msg):
                            should_reconnect = True
                            break
                    if not self._running:
                        return
                    if not should_reconnect:
                        # Clean stream end without reconnect request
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
                        logger.warning("live_voice.fatal_fallback err=%s", exc)
                        await self._activate_offline_fallback(str(exc))
                        return
                    logger.warning("live_voice.reconnect_triggered err=%s", exc)
                    should_reconnect = True

                if should_reconnect:
                    reconnects += 1
                    if reconnects > self._session_cfg.max_reconnects:
                        await self._activate_offline_fallback("Max reconnects exceeded")
                        return
                    try:
                        await self._open_transport(reseed_summary=True)
                    except Exception as exc:
                        await self._activate_offline_fallback(str(exc))
                        return
        except asyncio.CancelledError:
            raise

    async def stop(self) -> None:
        """Cleanly stop Live session, flush audio, and restore AudioBus to PASSIVE_WAKE."""
        if (
            not self._running
            and not self._offline_duplex_running
            and self._transport is None
            and not self._in_offline_fallback
        ):
            return
        self._running = False
        self._offline_duplex_running = False
        self._in_offline_fallback = False
        self._screen_share_enabled = False
        self._is_speaking = False
        self._last_output_sample_rate = 0
        self._play_cancel.set()
        if self._offline_tts_cancel is not None:
            self._offline_tts_cancel.set()
        self._clear_output_buffer()
        self._clear_offline_browser_queue()
        self._in_tx_buf.clear()
        self._out_tx_buf.clear()
        self._out_notify.set()

        if self._offline_speak_task is not None:
            st = self._offline_speak_task
            self._offline_speak_task = None
            if not st.done() and st is not asyncio.current_task():
                st.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await st

        if self._offline_duplex_task is not None:
            dt = self._offline_duplex_task
            self._offline_duplex_task = None
            if not dt.done() and dt is not asyncio.current_task():
                dt.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await dt

        for _cid, task in list(self._tool_tasks.items()):
            if not task.done():
                task.cancel()
        self._tool_tasks.clear()

        current = asyncio.current_task()
        to_cancel = [t for t in list(self._tasks) if t is not current and not t.done()]
        for t in to_cancel:
            t.cancel()
        for t in to_cancel:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._tasks.clear()

        await self._close_transport()
        with contextlib.suppress(Exception):
            self._audio_bus.trigger_barge_in("pill_stop", cancel_event=self._play_cancel)
        self._audio_bus.set_mode(AudioBusMode.PASSIVE_WAKE)
        self._sync_presence(PresenceState.IDLE, "Ready")
        # Ensure emitted sync events settle cleanly
        await asyncio.sleep(0)
        _ = BLOCK_SAMPLES
        _ = SAMPLE_RATE
        _ = _to_int16


__all__ = [
    "LIVE_INPUT_SAMPLE_RATE",
    "LIVE_OUTPUT_SAMPLE_RATE",
    "LiveSessionConfig",
    "LiveTransportProtocol",
    "LiveVoiceError",
    "LiveVoiceSession",
    "LiveVoiceSessionProtocol",
]
