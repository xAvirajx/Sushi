"""Wispr Flow hotkey bridge (`Ctrl+Win+Space`), ephemeral pill & Groq Whisper fallback."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import inspect
import logging
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from ctypes import wintypes
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

import httpx
import psutil

from sushi.body.fast_path import FastPathResult, FastPathRouter
from sushi.core.config import SushiConfig, validate_model_allowed
from sushi.core.redaction import scrub_child_env

if TYPE_CHECKING:
    from sushi.voice.stt_engine import OfflineSttEngineProtocol

logger = logging.getLogger(__name__)

GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
_IS_WIN = sys.platform == "win32"

_INPUT_KEYBOARD = 1
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_EXTENDED_VKS = frozenset({0x5B, 0x5C})

_MODIFIER_VKS: dict[str, int] = {
    "ctrl": 0x11,
    "control": 0x11,
    "win": 0x5B,
    "lwin": 0x5B,
    "rwin": 0x5C,
    "alt": 0x12,
    "shift": 0x10,
}

_KEY_VKS: dict[str, int] = {
    **_MODIFIER_VKS,
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
}


class VoiceBackendError(RuntimeError):
    """Structured error raised by Wispr/Groq/Handy voice backends."""

    error_code = "VOICE_BACKEND_ERROR"

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(f"[{self.error_code}] {message}")


class EmptyDictationError(VoiceBackendError):
    """Raised when dictation capture produces empty or whitespace-only text."""


@dataclass(frozen=True, slots=True)
class DictationResult:
    """Outcome of voice capture, transcription, and fast-path/agent dispatch."""

    text: str
    backend: str
    fast_path: FastPathResult | None = None
    agent_reply: str | None = None
    fallback_used: bool = False
    latency_ms: float = 0.0
    silent_noop: bool = False


class CapturePillProtocol(Protocol):
    """Ephemeral on-demand dictation window contract (`0 MiB` idle RAM)."""

    def focus(self) -> None: ...

    def await_text(self, timeout_s: float) -> str: ...

    def destroy(self) -> None: ...


def _resolve_vk(token: str) -> int:
    clean = token.strip().lower()
    if clean in _KEY_VKS:
        return _KEY_VKS[clean]
    if len(clean) == 1 and clean.isalnum():
        return ord(clean.upper())
    raise VoiceBackendError(f"Unsupported hotkey token '{token}'.")


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


def _default_win32_key_event(vk: int, key_up: bool) -> None:
    if not _IS_WIN:
        raise VoiceBackendError("Win32 SendInput hotkey synthesis is only supported on Windows.")
    u32 = ctypes.windll.user32
    u32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
    u32.SendInput.restype = wintypes.UINT
    flags = _KEYEVENTF_KEYUP if key_up else 0
    if vk in _EXTENDED_VKS:
        flags |= _KEYEVENTF_EXTENDEDKEY
    inp = _INPUT(
        type=_INPUT_KEYBOARD,
        union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)),
    )
    sent = int(u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)))
    if sent != 1:
        raise VoiceBackendError(f"Win32 SendInput failed for vk=0x{vk:02X} key_up={key_up}.")


def send_hotkey(
    hotkey: str = "ctrl+win+space",
    *,
    key_event_fn: Callable[[int, bool], None] | None = None,
) -> None:
    """Synthesize a desktop hotkey with guaranteed modifier & regular key-release in `finally:`."""
    emitter = key_event_fn or _default_win32_key_event
    raw = hotkey.strip().lower()
    double_tap = False
    if raw.startswith("double_tap:"):
        double_tap = True
        raw = raw.split(":", 1)[1].strip()

    tokens = [tok.strip() for tok in raw.split("+") if tok.strip()]
    if not tokens:
        raise VoiceBackendError(f"Empty hotkey specification '{hotkey}'.")

    vks = [_resolve_vk(tok) for tok in tokens]
    modifiers = [vk for tok, vk in zip(tokens, vks, strict=True) if tok in _MODIFIER_VKS]
    regulars = [vk for tok, vk in zip(tokens, vks, strict=True) if tok not in _MODIFIER_VKS]

    repeats = 2 if double_tap else 1
    for rep_idx in range(repeats):
        pressed_mods: list[int] = []
        pressed_regulars: list[int] = []
        try:
            for mod_vk in modifiers:
                emitter(mod_vk, False)
                pressed_mods.append(mod_vk)
            for key_vk in regulars:
                emitter(key_vk, False)
                pressed_regulars.append(key_vk)
                emitter(key_vk, True)
                pressed_regulars.pop()
        finally:
            for key_vk in reversed(pressed_regulars):
                try:
                    emitter(key_vk, True)
                except Exception as exc:
                    logger.error(
                        "wispr_bridge.key_release_failed vk=0x%02X err=%s", key_vk, exc
                    )
            for mod_vk in reversed(pressed_mods):
                try:
                    emitter(mod_vk, True)
                except Exception as exc:
                    logger.error(
                        "wispr_bridge.modifier_release_failed vk=0x%02X err=%s", mod_vk, exc
                    )
        if rep_idx + 1 < repeats:
            time.sleep(0.05)


def _default_is_wispr_running() -> bool:
    for proc in psutil.process_iter(attrs=["name"]):
        try:
            name = str(proc.info.get("name") or "").lower()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if "wispr" in name:
            return True
    return False


class _EphemeralTkCapturePill:
    """On-demand borderless Tkinter input pill created per wake and destroyed immediately."""

    def __init__(self) -> None:
        try:
            import tkinter as tk
        except Exception as exc:
            raise VoiceBackendError(f"Tkinter unavailable for ephemeral pill: {exc}") from exc

        self._tk = tk
        self._root = tk.Tk()
        self._root.title("Sushi Dictation Pill")
        self._root.attributes("-topmost", True)
        self._root.geometry("420x52+40+40")
        self._var = tk.StringVar()
        self._submitted = False
        self._entry = tk.Entry(self._root, textvariable=self._var, font=("Segoe UI", 12))
        self._entry.pack(fill="both", expand=True, padx=8, pady=8)
        self._entry.bind("<Return>", self._on_submit)
        self._root.update_idletasks()

    def _on_submit(self, _event: Any) -> None:
        self._submitted = True

    def focus(self) -> None:
        self._root.deiconify()
        self._root.lift()
        self._root.focus_force()
        self._entry.focus_set()
        self._root.update()

    def await_text(self, timeout_s: float) -> str:
        deadline = time.monotonic() + timeout_s
        last_val = ""
        last_change: float | None = None
        while not self._submitted and time.monotonic() < deadline:
            self._root.update()
            cur = self._var.get().strip()
            now = time.monotonic()
            if cur and cur != last_val:
                last_val = cur
                last_change = now
            elif cur and last_change is not None and (now - last_change) >= 0.6:
                break
            time.sleep(0.02)
        return self._var.get().strip()

    def destroy(self) -> None:
        try:
            self._root.destroy()
        except Exception as exc:
            logger.debug("wispr_bridge.pill_destroy_note err=%s", exc)


def _default_pill_factory() -> CapturePillProtocol:
    return _EphemeralTkCapturePill()


def _default_presence_pill_factory(config: SushiConfig) -> CapturePillProtocol:
    from sushi.presence.pill import PresencePill

    return PresencePill(
        headless=(not _IS_WIN) or (not config.tray_enabled),
        hotkey=config.pill_hotkey,
    )


def _default_http_client_factory() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=30.0)


async def transcribe_groq_wav(
    wav_bytes: bytes,
    config: SushiConfig,
    *,
    http_client: httpx.AsyncClient | None = None,
    http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
) -> str:
    """Forward in-memory WAV bytes to Groq `whisper-large-v3` (zero ffmpeg/disk)."""
    validate_model_allowed(config.groq_stt_model, provider="groq")
    if not config.groq_api_key:
        raise VoiceBackendError("GROQ_API_KEY is not configured for Groq Whisper STT.")
    if not wav_bytes:
        raise VoiceBackendError("Cannot transcribe empty WAV buffer.")

    async def _post(client: httpx.AsyncClient) -> httpx.Response:
        return await client.post(
            GROQ_STT_URL,
            headers={"Authorization": f"Bearer {config.groq_api_key}"},
            data={"model": config.groq_stt_model},
            files={"file": ("speech.wav", wav_bytes, "audio/wav")},
        )

    try:
        if http_client is not None:
            resp = await _post(http_client)
        else:
            client_factory = http_client_factory or _default_http_client_factory
            async with client_factory() as client:
                resp = await _post(client)
    except httpx.HTTPError as exc:
        raise VoiceBackendError(f"Groq Whisper request failed: {exc}") from exc

    if resp.status_code >= 400:
        raise VoiceBackendError(f"Groq Whisper HTTP {resp.status_code}: {resp.text[:200]}")
    try:
        payload = resp.json()
    except ValueError as exc:
        raise VoiceBackendError(f"Invalid Groq Whisper JSON response: {exc}") from exc
    return str(payload.get("text", "")).strip()


class WisprBridge:
    """Hands-free dictation coordinator (`wispr` -> `groq` -> `local_whisper`)."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        fast_path: FastPathRouter,
        agent_fallback_fn: Callable[[str], Awaitable[str] | str] | None = None,
        is_wispr_running_fn: Callable[[], bool] | None = None,
        pill_factory: Callable[[], CapturePillProtocol] | None = None,
        presence_pill: CapturePillProtocol | None = None,
        offline_stt_engine: OfflineSttEngineProtocol | None = None,
        hotkey_fn: Callable[[str], None] | None = None,
        http_client: httpx.AsyncClient | None = None,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
        handy_path: str = "",
        pill_timeout_s: float = 15.0,
        focus_settle_s: float = 0.05,
    ) -> None:
        self._config = config
        self._fast_path = fast_path
        self._agent_fallback = agent_fallback_fn
        self._is_wispr_running = is_wispr_running_fn or _default_is_wispr_running
        self._presence_pill = presence_pill
        self._pill_factory = pill_factory or (
            (lambda: presence_pill)
            if presence_pill is not None
            else (lambda: _default_presence_pill_factory(config))
        )
        self._offline_stt = offline_stt_engine
        self._hotkey_fn = hotkey_fn or (lambda hk: send_hotkey(hk))
        self._http_client = http_client
        self._http_client_factory = http_client_factory
        self._handy_path = handy_path or config.handy_path
        self._pill_timeout_s = pill_timeout_s
        self._focus_settle_s = focus_settle_s

    @staticmethod
    def _await_pill_dictation(pill: Any, timeout_s: float) -> str:
        try:
            sig = inspect.signature(pill.await_text)
            if "auto_settle_s" in sig.parameters:
                return str(pill.await_text(timeout_s, auto_settle_s=0.6))
        except (TypeError, ValueError):
            pass
        return str(pill.await_text(timeout_s))

    def _capture_via_wispr(self) -> str:
        if self._presence_pill is not None:
            self._presence_pill.focus()
            try:
                if self._focus_settle_s > 0:
                    time.sleep(self._focus_settle_s)
                self._hotkey_fn(self._config.wispr_hotkey)
            except Exception:
                hide_fn = getattr(self._presence_pill, "hide_input", None)
                if callable(hide_fn):
                    with contextlib.suppress(Exception):
                        hide_fn()
                raise
            return self._await_pill_dictation(self._presence_pill, self._pill_timeout_s)

        pill = self._pill_factory()
        try:
            pill.focus()
            if self._focus_settle_s > 0:
                time.sleep(self._focus_settle_s)
            self._hotkey_fn(self._config.wispr_hotkey)
            return self._await_pill_dictation(pill, self._pill_timeout_s)
        finally:
            close_fn = getattr(pill, "close", None)
            if callable(close_fn):
                close_fn()
            else:
                pill.destroy()

    async def handle_dictated_text(
        self,
        text: str,
        *,
        backend: str = "wispr",
        fallback_used: bool = False,
        started_at: float | None = None,
    ) -> DictationResult:
        """Route transcribed text through `FastPathRouter` first, falling back to agent."""
        t0 = started_at if started_at is not None else time.perf_counter()
        cleaned = text.strip()
        if not cleaned:
            raise EmptyDictationError("Captured dictation text was empty.")

        fp_res = await self._fast_path.handle(cleaned)
        agent_reply: str | None = None
        if not fp_res.matched and self._agent_fallback is not None:
            raw_reply = self._agent_fallback(cleaned)
            agent_reply = str(
                await raw_reply if inspect.isawaitable(raw_reply) else raw_reply
            )

        latency_ms = (time.perf_counter() - t0) * 1000.0
        return DictationResult(
            text=cleaned,
            backend=backend,
            fast_path=fp_res,
            agent_reply=agent_reply,
            fallback_used=fallback_used,
            latency_ms=latency_ms,
        )

    def _reset_pill_idle(self) -> None:
        if self._presence_pill is None:
            return
        hide_fn = getattr(self._presence_pill, "hide_input", None)
        if callable(hide_fn):
            with contextlib.suppress(Exception):
                hide_fn()
        show_fn = getattr(self._presence_pill, "show_state", None)
        if callable(show_fn):
            from sushi.presence.tray import PresenceState

            with contextlib.suppress(Exception):
                show_fn(PresenceState.IDLE, "Ready")

    def _ensure_offline_stt(self) -> OfflineSttEngineProtocol:
        if self._offline_stt is None:
            from sushi.voice.stt_engine import OfflineSttEngine

            self._offline_stt = OfflineSttEngine(config=self._config)
        return self._offline_stt

    def _wav_is_silent(self, wav_bytes: bytes) -> bool:
        import io as _io
        import wave as _wave

        import numpy as _np

        from sushi.voice.clap_vad import is_silent_audio_pcm

        if not wav_bytes:
            return True
        try:
            with _wave.open(_io.BytesIO(wav_bytes), "rb") as wf:
                raw = wf.readframes(wf.getnframes())
                if not raw:
                    return True
                pcm = _np.frombuffer(raw, dtype=_np.int16)
                return is_silent_audio_pcm(pcm)
        except Exception:
            return False

    def _voice_language(self) -> str:
        return (getattr(self._config, "voice_language", "en") or "en").strip().lower() or "en"

    async def _run_local_stt(self, wav_bytes: bytes, *, t0: float) -> DictationResult:
        from sushi.voice.stt_engine import SpeechWorkerError

        engine = self._ensure_offline_stt()
        try:
            local_text = await engine.transcribe(wav_bytes, language=self._voice_language())
        except SpeechWorkerError as exc:
            raise VoiceBackendError(str(exc)) from exc
        return await self.handle_dictated_text(
            local_text,
            backend="local_whisper",
            fallback_used=True,
            started_at=t0,
        )

    async def _transcribe_with_groq_or_local(
        self, wav_bytes: bytes, *, primary_backend: str, t0: float
    ) -> DictationResult:
        if not self._config.groq_api_key:
            logger.info("wispr_bridge.offline_stt_fallback reason=groq_key_unset")
            return await self._run_local_stt(wav_bytes, t0=t0)
        try:
            text = await transcribe_groq_wav(
                wav_bytes,
                self._config,
                http_client=self._http_client,
                http_client_factory=self._http_client_factory,
            )
            return await self.handle_dictated_text(
                text,
                backend="groq",
                fallback_used=(primary_backend != "groq"),
                started_at=t0,
            )
        except EmptyDictationError:
            raise
        except VoiceBackendError as groq_exc:
            logger.warning(
                "wispr_bridge.groq_fallback_local_whisper err=%s", groq_exc.message
            )
            try:
                return await self._run_local_stt(wav_bytes, t0=t0)
            except EmptyDictationError:
                raise
            except VoiceBackendError as local_exc:
                raise VoiceBackendError(
                    f"{groq_exc.message}; offline fallback failed: {local_exc.message}"
                ) from local_exc

    async def capture_and_route(
        self,
        *,
        wav_bytes: bytes | None = None,
        wav_supplier: Callable[[], Awaitable[bytes | None] | bytes | None] | None = None,
    ) -> DictationResult:
        """Capture dictation via `wispr|groq|local_whisper|handy` and route."""
        t0 = time.perf_counter()
        mode = self._config.voice_backend.strip().lower()

        if mode == "wispr":
            if self._is_wispr_running():
                text = await asyncio.to_thread(self._capture_via_wispr)
                if text.strip():
                    return await self.handle_dictated_text(
                        text, backend="wispr", fallback_used=False, started_at=t0
                    )
                fallback_wav = wav_bytes
                if fallback_wav is None and wav_supplier is not None:
                    supplied = wav_supplier()
                    fallback_wav = (
                        await supplied if inspect.isawaitable(supplied) else supplied
                    )
                if fallback_wav:
                    logger.info(
                        "wispr_bridge.empty_wispr_fallback_stt wav_bytes=%d",
                        len(fallback_wav),
                    )
                    try:
                        return await self._transcribe_with_groq_or_local(
                            fallback_wav, primary_backend="wispr", t0=t0
                        )
                    except EmptyDictationError:
                        pass
                self._reset_pill_idle()
                logger.info("wispr_bridge.silent_noop reason=empty_dictation")
                return DictationResult(
                    text="",
                    backend="noop",
                    fast_path=None,
                    agent_reply=None,
                    fallback_used=bool(fallback_wav),
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    silent_noop=True,
                )

            fallback_wav = wav_bytes
            if fallback_wav is None and wav_supplier is not None:
                supplied = wav_supplier()
                fallback_wav = (
                    await supplied if inspect.isawaitable(supplied) else supplied
                )
                if not fallback_wav:
                    self._reset_pill_idle()
                    logger.info("wispr_bridge.silent_noop reason=no_speech_in_bus")
                    return DictationResult(
                        text="",
                        backend="noop",
                        fallback_used=False,
                        latency_ms=(time.perf_counter() - t0) * 1000.0,
                        silent_noop=True,
                    )
            if fallback_wav is None:
                raise VoiceBackendError(
                    "Wispr Flow process not running and no VAD WAV audio provided "
                    "for Groq/local_whisper fallback."
                )
            try:
                return await self._transcribe_with_groq_or_local(
                    fallback_wav, primary_backend="wispr", t0=t0
                )
            except EmptyDictationError:
                self._reset_pill_idle()
                logger.info("wispr_bridge.silent_noop reason=stt_empty")
                return DictationResult(
                    text="",
                    backend="noop",
                    fallback_used=True,
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    silent_noop=True,
                )

        if mode == "groq":
            if wav_bytes is None:
                raise VoiceBackendError("VOICE_BACKEND=groq requires captured WAV bytes.")
            return await self._transcribe_with_groq_or_local(
                wav_bytes, primary_backend="groq", t0=t0
            )

        if mode == "local_whisper":
            if wav_bytes is None:
                raise VoiceBackendError("VOICE_BACKEND=local_whisper requires captured WAV bytes.")
            if self._wav_is_silent(wav_bytes):
                self._reset_pill_idle()
                logger.info("wispr_bridge.silent_noop reason=silent_capture")
                return DictationResult(
                    text="",
                    backend="noop",
                    fallback_used=False,
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    silent_noop=True,
                )
            if self._offline_stt is None:
                from sushi.voice.stt_engine import OfflineSttEngine

                self._offline_stt = OfflineSttEngine(config=self._config)
            local_text = await self._offline_stt.transcribe(
                wav_bytes, language=self._voice_language()
            )
            return await self.handle_dictated_text(
                local_text, backend="local_whisper", fallback_used=False, started_at=t0
            )

        if mode == "handy":
            if not self._handy_path:
                raise VoiceBackendError("VOICE_BACKEND=handy requires SUSHI_HANDY_PATH to be set.")
            try:
                proc = await asyncio.to_thread(
                    subprocess.run,
                    [self._handy_path],
                    shell=False,
                    env=scrub_child_env(),
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=30.0,
                )
            except subprocess.TimeoutExpired as exc:
                raise VoiceBackendError("Handy binary timed out after 30s.") from exc
            except (OSError, subprocess.SubprocessError) as exc:
                raise VoiceBackendError(f"Failed to execute Handy binary: {exc}") from exc
            if proc.returncode != 0:
                raise VoiceBackendError(
                    f"Handy exited with code {proc.returncode}: {proc.stderr.strip()}"
                )
            return await self.handle_dictated_text(
                proc.stdout, backend="handy", fallback_used=False, started_at=t0
            )

        raise VoiceBackendError(f"Unsupported VOICE_BACKEND '{self._config.voice_backend}'.")
