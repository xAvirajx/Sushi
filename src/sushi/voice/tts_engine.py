"""Streaming TTS engine (`phonon` / `cloud_clone` / `piper`) with <50 ms barge-in."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import gc
import json
import logging
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

import httpx

from sushi.body.focus_guard import FocusGuardProtocol, get_focus_guard
from sushi.core.config import SushiConfig
from sushi.voice.audio_bus import AudioBus, BargeInEvent
from sushi.voice.reaper import IdleModelReaper, SpeechWorkerKind, _default_spawn_worker
from sushi.voice.stt_engine import SpeechWorkerError

logger = logging.getLogger(__name__)

_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```", re.MULTILINE)
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL_RE = re.compile(r"https?://\S+")
_MD_HEADING_RE = re.compile(r"(?m)^#{1,6}\s+")
_MD_QUOTE_RE = re.compile(r"(?m)^>\s*")
_MD_BULLET_RE = re.compile(r"(?m)^\s*(?:[-*+]\s+|\d+\.\s+)")
_MD_EMPHASIS_RE = re.compile(r"[*_~]+")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_HINGLISH_HINT_RE = re.compile(
    r"\b(?:kya|hai|hain|karo|batao|mera|meri|tera|nahi|haan|acha|theek|chalo|bhai|yaar)\b",
    re.IGNORECASE,
)
_ABBREV_RE = re.compile(r"(?:e\.g|i\.e|vs|dr|mr|mrs|ms|prof|sr|jr|etc|v\d+(?:\.\d+)?)\.$", re.I)


def strip_markdown_for_tts(text: str) -> str:
    """Strip markdown, code blocks, and URLs so TTS speaks natural prose only."""
    if not text:
        return ""
    cleaned = _FENCED_CODE_RE.sub(" ", text)
    cleaned = _MD_LINK_RE.sub(r"\1", cleaned)
    cleaned = _URL_RE.sub("", cleaned)
    cleaned = _INLINE_CODE_RE.sub(r"\1", cleaned)
    cleaned = _MD_HEADING_RE.sub("", cleaned)
    cleaned = _MD_QUOTE_RE.sub("", cleaned)
    cleaned = _MD_BULLET_RE.sub("", cleaned)
    cleaned = _MD_EMPHASIS_RE.sub("", cleaned)
    cleaned = cleaned.replace("|", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


class SentenceChunker:
    """Incremental LLM token splitter yielding clean sentences at punctuation boundaries."""

    def __init__(self, *, min_chars: int = 8) -> None:
        self._min_chars = max(1, int(min_chars))
        self._buf = ""
        self._in_code_fence = False

    def _consume_code_fences(self) -> None:
        while "```" in self._buf:
            idx = self._buf.find("```")
            if not self._in_code_fence:
                before = self._buf[:idx]
                rest = self._buf[idx + 3 :]
                self._buf = before + " "
                self._in_code_fence = True
                end_idx = rest.find("```")
                if end_idx != -1:
                    self._buf += rest[end_idx + 3 :]
                    self._in_code_fence = False
            else:
                self._buf = self._buf[idx + 3 :]
                self._in_code_fence = False

    def feed(self, delta: str) -> list[str]:
        """Consume streamed text delta and emit any complete sentences."""
        if not delta:
            return []
        if self._in_code_fence:
            self._buf += delta
            if "```" in self._buf:
                end_idx = self._buf.find("```")
                self._buf = self._buf[end_idx + 3 :]
                self._in_code_fence = False
                self._consume_code_fences()
            return []

        self._buf += delta
        self._consume_code_fences()
        if self._in_code_fence:
            return []

        out: list[str] = []
        while True:
            match = re.search(r"([.!?।]+(?:\s+|\n+)|\n{2,}|\n)", self._buf)
            if not match:
                break
            split_end = match.end()
            raw_cand = self._buf[: match.start() + len(match.group(1).rstrip())].strip()
            if match.group(1).startswith(".") and (
                _ABBREV_RE.search(raw_cand)
                or re.search(r"\d+\.\d*$", raw_cand)
            ):
                # Do not split inside decimal numbers like v1.0 or 3.14 or e.g.
                next_pos = match.end()
                tail_match = re.search(
                    r"([.!?।]+(?:\s+|\n+)|\n{2,}|\n)", self._buf[next_pos:]
                )
                if not tail_match:
                    break
                split_end = next_pos + tail_match.end()
                raw_cand = self._buf[
                    : next_pos + tail_match.start() + len(tail_match.group(1).rstrip())
                ].strip()
            self._buf = self._buf[split_end:]
            cleaned = strip_markdown_for_tts(raw_cand)
            if len(cleaned) >= self._min_chars or (cleaned and cleaned[-1] in ".!?।"):
                out.append(cleaned)
        return out

    def flush(self) -> list[str]:
        """Flush any trailing sentence fragment when LLM streaming completes."""
        if self._in_code_fence:
            self._buf = ""
            self._in_code_fence = False
            return []
        cleaned = strip_markdown_for_tts(self._buf)
        self._buf = ""
        return [cleaned] if cleaned else []


def recommend_tts_backend(
    text: str,
    config: SushiConfig,
    *,
    voice_language: str | None = None,
    phonon_ram_mb: float | None = None,
    phonon_rtf: float | None = None,
) -> str:
    """Select optimal TTS backend, auto-recommending cloud_clone for Hinglish or tight RAM."""
    configured = config.tts_backend.strip().lower() or "piper"
    has_cloud = bool(
        config.tts_cloud_provider.strip()
        and config.tts_cloud_api_key.strip()
        and config.tts_voice_id.strip()
    )
    eff_lang = (voice_language or getattr(config, "voice_language", "en") or "en").strip().lower()
    is_hinglish = (
        eff_lang in {"hi", "hinglish"}
        or bool(_DEVANAGARI_RE.search(text) or _HINGLISH_HINT_RE.search(text))
    )
    exceeds_budget = (phonon_ram_mb is not None and phonon_ram_mb > 220.0) or (
        phonon_rtf is not None and phonon_rtf > 1.0
    )
    if has_cloud and (configured == "cloud_clone" or is_hinglish or exceeds_budget):
        return "cloud_clone"
    if configured == "cloud_clone" and not has_cloud:
        return "piper"
    return configured


@dataclass(frozen=True, slots=True)
class PcmChunk:
    """Single synthesized mono `int16` PCM audio frame."""

    pcm_int16: bytes
    sample_rate: int


class TtsBackend(Protocol):
    """Minimal neural TTS synthesis backend interface."""

    def synthesize_stream(
        self, text: str, *, cancel_event: asyncio.Event
    ) -> AsyncIterator[PcmChunk]: ...

    async def unload(self) -> None: ...


class LocalTtsEngineProtocol(Protocol):
    """Public protocol for Sushi's neural TTS engine."""

    def synthesize_stream(
        self, text: str, *, cancel_event: asyncio.Event
    ) -> AsyncIterator[PcmChunk]: ...

    async def unload(self) -> None: ...


class CloudCloneTtsAdapter:
    """Zero-local-RAM streaming HTTP voice-clone adapter (Fish/Cartesia/ElevenLabs/Gradium)."""

    def __init__(
        self,
        *,
        provider: str,
        api_key: str,
        voice_id: str,
        http_client: httpx.AsyncClient | None = None,
        timeout_s: float = 20.0,
    ) -> None:
        self._provider = provider.strip().lower()
        self._api_key = api_key.strip()
        self._voice_id = voice_id.strip()
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=timeout_s)

    def _build_request(self, text: str) -> tuple[str, dict[str, str], dict[str, Any], int]:
        if self._provider == "fish":
            return (
                "https://api.fish.audio/v1/tts",
                {
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                {
                    "text": text,
                    "reference_id": self._voice_id,
                    "format": "pcm",
                    "sample_rate": 24_000,
                },
                24_000,
            )
        if self._provider == "cartesia":
            return (
                "https://api.cartesia.ai/tts/bytes",
                {
                    "X-API-Key": self._api_key,
                    "Cartesia-Version": "2024-06-10",
                    "Content-Type": "application/json",
                },
                {
                    "model_id": "sonic-2",
                    "transcript": text,
                    "voice": {"mode": "id", "id": self._voice_id},
                    "output_format": {
                        "container": "raw",
                        "encoding": "pcm_s16le",
                        "sample_rate": 24_000,
                    },
                },
                24_000,
            )
        if self._provider == "elevenlabs":
            return (
                f"https://api.elevenlabs.io/v1/text-to-speech/{self._voice_id}"
                "/stream?output_format=pcm_24000",
                {
                    "xi-api-key": self._api_key,
                    "Content-Type": "application/json",
                },
                {"text": text, "model_id": "eleven_multilingual_v2"},
                24_000,
            )
        if self._provider == "gradium":
            return (
                "https://api.gradium.ai/v1/tts/stream",
                {
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                {
                    "text": text,
                    "voice_id": self._voice_id,
                    "output_format": "pcm_24000",
                },
                24_000,
            )
        raise SpeechWorkerError(f"Unsupported cloud_clone provider '{self._provider}'.")

    async def synthesize_stream(
        self, text: str, *, cancel_event: asyncio.Event
    ) -> AsyncIterator[PcmChunk]:
        """Stream PCM16 audio bytes directly from configured cloud clone API (0 MB local RAM)."""
        if not (self._provider and self._api_key and self._voice_id):
            raise SpeechWorkerError("cloud_clone credentials or SUSHI_VOICE_ID not configured.")
        url, headers, payload, sample_rate = self._build_request(text)
        async with self._client.stream("POST", url, headers=headers, json=payload) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", errors="replace")[:200]
                raise SpeechWorkerError(
                    f"cloud_clone HTTP {resp.status_code} from {self._provider}: {body}"
                )
            remainder = b""
            async for raw in resp.aiter_bytes(chunk_size=4096):
                if cancel_event.is_set():
                    return
                if not raw:
                    continue
                buf = remainder + raw
                even_len = len(buf) - (len(buf) % 2)
                remainder = buf[even_len:]
                if even_len > 0:
                    yield PcmChunk(pcm_int16=buf[:even_len], sample_rate=sample_rate)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class LocalTtsEngine:
    """Unified TTS engine (`phonon` / `cloud_clone` / `piper`) with non-blocking queue."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        reaper: IdleModelReaper | None = None,
        audio_bus: AudioBus | None = None,
        stream_fn: Callable[[str, asyncio.Event], AsyncIterator[PcmChunk]] | None = None,
        cloud_adapter: CloudCloneTtsAdapter | None = None,
        timeout_s: float = 45.0,
        focus_guard: FocusGuardProtocol | None = None,
    ) -> None:
        self._config = config
        self._reaper = reaper or IdleModelReaper(idle_ttl_s=config.speech_idle_ttl_s)
        self._audio_bus = audio_bus
        self._stream_fn = stream_fn
        self._cloud_adapter = cloud_adapter
        self._timeout_s = float(timeout_s)
        self._focus_guard = focus_guard
        self._io_lock = asyncio.Lock()
        self._active_cancel_event: asyncio.Event | None = None
        self._queue: asyncio.Queue[tuple[str, bool]] | None = None
        self._queue_task: asyncio.Task[None] | None = None
        self._queue_gen = 0

    def _get_focus_guard(self) -> FocusGuardProtocol:
        return self._focus_guard if self._focus_guard is not None else get_focus_guard()

    def _has_local_piper_asset(self) -> bool:
        models_dir = Path(self._config.data_dir) / "models"
        voice = self._config.piper_voice.strip() or "en_US-lessac-low"
        return Path(voice).is_file() or (models_dir / f"{voice}.onnx").is_file()

    def _get_cloud_adapter(self) -> CloudCloneTtsAdapter | None:
        if self._cloud_adapter is not None:
            return self._cloud_adapter
        if (
            self._config.tts_cloud_provider.strip()
            and self._config.tts_cloud_api_key.strip()
            and self._config.tts_voice_id.strip()
        ):
            self._cloud_adapter = CloudCloneTtsAdapter(
                provider=self._config.tts_cloud_provider,
                api_key=self._config.tts_cloud_api_key,
                voice_id=self._config.tts_voice_id,
            )
            return self._cloud_adapter
        return None

    async def _synthesize_worker_stream(
        self,
        cleaned: str,
        *,
        backend: str,
        cancel_event: asyncio.Event,
    ) -> AsyncIterator[PcmChunk]:
        models_dir = Path(self._config.data_dir) / "models"
        uses_default_spawner = (
            getattr(self._reaper, "_process_factory", None) is _default_spawn_worker
        )
        if backend == "piper" and uses_default_spawner and not self._has_local_piper_asset():
            raise SpeechWorkerError(
                f"Piper model missing at '{models_dir / (self._config.piper_voice + '.onnx')}'."
            )

        async with self._io_lock:
            if cancel_event.is_set():
                return
            proc = await self._reaper.acquire(SpeechWorkerKind.TTS)
            if proc.stdin is None or proc.stdout is None:
                raise SpeechWorkerError("TTS worker stdio pipes unavailable.")

            voice = (
                self._config.phonon_voice
                if backend == "phonon"
                else self._config.piper_voice
            )
            req_line = (
                json.dumps(
                    {
                        "text": cleaned,
                        "backend": backend,
                        "voice": voice,
                        "quant": self._config.phonon_quant,
                        "models_dir": str(models_dir),
                    }
                ).encode("utf-8")
                + b"\n"
            )
            completed = False
            try:
                await asyncio.to_thread(self._write_line_sync, proc.stdin, req_line)

                while not cancel_event.is_set():
                    raw_line = await asyncio.wait_for(
                        asyncio.to_thread(proc.stdout.readline),
                        timeout=self._timeout_s,
                    )
                    if not raw_line:
                        break
                    payload = json.loads(raw_line.decode("utf-8"))
                    if not payload.get("ok"):
                        raise SpeechWorkerError(
                            str(payload.get("error") or "TTS synthesis failed.")
                        )
                    if payload.get("done"):
                        completed = True
                        break
                    chunk_bytes = base64.b64decode(str(payload["chunk_b64"]))
                    sample_rate = int(payload.get("sample_rate") or 16_000)
                    yield PcmChunk(pcm_int16=chunk_bytes, sample_rate=sample_rate)
            finally:
                if cancel_event.is_set() or not completed:
                    await self._reaper.kill(SpeechWorkerKind.TTS)
            self._reaper.touch()

    async def synthesize_stream(
        self,
        text: str,
        *,
        cancel_event: asyncio.Event,
        urgent: bool = False,
    ) -> AsyncIterator[PcmChunk]:
        """Yield synthesized PCM chunks while respecting `cancel_event` and FocusGuard."""
        cleaned = strip_markdown_for_tts(text)
        if not cleaned:
            return
        guard = self._get_focus_guard()
        if guard.should_suppress_tts(urgent=urgent):
            logger.info("tts.suppressed_by_focus_guard reason=%s", guard.reason)
            return
        if self._stream_fn is not None:
            async for chunk in self._stream_fn(cleaned, cancel_event):
                if cancel_event.is_set():
                    return
                yield chunk
            return

        selected = recommend_tts_backend(cleaned, self._config)
        if selected == "cloud_clone":
            adapter = self._get_cloud_adapter()
            if adapter is not None:
                try:
                    async for chunk in adapter.synthesize_stream(
                        cleaned, cancel_event=cancel_event
                    ):
                        if cancel_event.is_set():
                            return
                        yield chunk
                    return
                except Exception as exc:
                    logger.warning("tts.cloud_clone_fallback_to_piper err=%s", exc)
            selected = "piper"

        try:
            async for chunk in self._synthesize_worker_stream(
                cleaned, backend=selected, cancel_event=cancel_event
            ):
                yield chunk
        except SpeechWorkerError:
            if selected != "piper" and self._has_local_piper_asset():
                async for chunk in self._synthesize_worker_stream(
                    cleaned, backend="piper", cancel_event=cancel_event
                ):
                    yield chunk
            else:
                raise

    @staticmethod
    def _write_line_sync(stdin: Any, data: bytes) -> None:
        stdin.write(data)
        stdin.flush()

    async def speak(
        self,
        text: str,
        *,
        cancel_event: asyncio.Event | None = None,
        urgent: bool = False,
    ) -> None:
        """Synthesize `text` and stream it through `AudioBus` playback."""
        cleaned = strip_markdown_for_tts(text)
        if not cleaned:
            return
        guard = self._get_focus_guard()
        if guard.should_suppress_tts(urgent=urgent):
            logger.info("tts.speak_suppressed_by_focus_guard reason=%s", guard.reason)
            return
        ev = cancel_event or asyncio.Event()
        self._active_cancel_event = ev
        if self._audio_bus is None:
            async for _chunk in self.synthesize_stream(
                cleaned, cancel_event=ev, urgent=urgent
            ):
                if ev.is_set():
                    break
            return

        stream = self.synthesize_stream(cleaned, cancel_event=ev, urgent=urgent).__aiter__()
        try:
            first_chunk = await stream.__anext__()
        except StopAsyncIteration:
            return
        except SpeechWorkerError as exc:
            logger.debug("tts.speak_skipped_unavailable err=%s", exc)
            return
        if ev.is_set():
            return

        async def _chained() -> AsyncIterator[bytes]:
            yield first_chunk.pcm_int16
            async for chunk in stream:
                if ev.is_set():
                    return
                yield chunk.pcm_int16

        await self._audio_bus.play_pcm(
            _chained(), sample_rate=first_chunk.sample_rate, cancel_event=ev
        )

    async def enqueue_speak(self, text: str, *, urgent: bool = False) -> None:
        """Queue non-blocking sentence TTS playback without stalling the caller."""
        cleaned = strip_markdown_for_tts(text)
        if not cleaned:
            return
        guard = self._get_focus_guard()
        if guard.should_suppress_tts(urgent=urgent):
            logger.info("tts.enqueue_suppressed_by_focus_guard reason=%s", guard.reason)
            return
        if self._queue is None:
            self._queue = asyncio.Queue(maxsize=64)
        if self._queue_task is None or self._queue_task.done():
            gen = self._queue_gen
            self._queue_task = asyncio.create_task(
                self._drain_queue(gen), name="sushi-tts-queue"
            )
        if self._queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self._queue.get_nowait()
                self._queue.task_done()
        await self._queue.put((cleaned, urgent))

    async def _drain_queue(self, gen: int) -> None:
        assert self._queue is not None
        while not self._queue.empty() and self._queue_gen == gen:
            next_text, is_urgent = await self._queue.get()
            try:
                if self._queue_gen == gen:
                    await self.speak(next_text, urgent=is_urgent)
            except Exception as exc:
                logger.warning("tts.queued_speak_failed err=%s", exc)
            finally:
                self._queue.task_done()

    def barge_in(
        self,
        *,
        reason: Literal[
            "vad_speech", "double_clap", "hotkey", "pill_stop", "gesture_stop"
        ] = "pill_stop",
        cancel_event: asyncio.Event | None = None,
    ) -> BargeInEvent:
        """Abort queued/active synthesis and flush playback ring buffer in <50 ms."""
        self._queue_gen += 1
        ev = cancel_event or self._active_cancel_event
        if ev is not None:
            ev.set()
        if self._reaper.active_kind == SpeechWorkerKind.TTS:
            proc = getattr(self._reaper, "_active_proc", None)
            if proc is not None and hasattr(proc, "kill"):
                with contextlib.suppress(Exception):
                    proc.kill()
        if self._queue is not None:
            while not self._queue.empty():
                with contextlib.suppress(asyncio.QueueEmpty):
                    self._queue.get_nowait()
                    self._queue.task_done()
        if self._audio_bus is not None:
            return self._audio_bus.trigger_barge_in(reason, cancel_event=ev)
        return BargeInEvent(reason=reason, timestamp=0.0, flushed_ms=0.0)

    cancel = barge_in

    async def unload(self) -> None:
        """Kill active TTS worker subprocess, close cloud client, and run `gc.collect()`."""
        self._queue_gen += 1
        if self._queue_task is not None and not self._queue_task.done():
            self._queue_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._queue_task
        if self._cloud_adapter is not None:
            with contextlib.suppress(Exception):
                await self._cloud_adapter.aclose()
        await self._reaper.kill(SpeechWorkerKind.TTS)
        gc.collect()
