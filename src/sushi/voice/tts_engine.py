"""Offline neural TTS client (piper-tts / optional kokoro-onnx) with <30 ms barge-in."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import gc
import json
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from sushi.core.config import SushiConfig
from sushi.voice.audio_bus import AudioBus, BargeInEvent
from sushi.voice.reaper import IdleModelReaper, SpeechWorkerKind
from sushi.voice.stt_engine import SpeechWorkerError

logger = logging.getLogger(__name__)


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
    """Public protocol for Sushi's offline neural TTS engine."""

    def synthesize_stream(
        self, text: str, *, cancel_event: asyncio.Event
    ) -> AsyncIterator[PcmChunk]: ...

    async def unload(self) -> None: ...


class LocalTtsEngine:
    """Subprocess-isolated Piper / Kokoro TTS engine with non-blocking queue & barge-in."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        reaper: IdleModelReaper | None = None,
        audio_bus: AudioBus | None = None,
        stream_fn: Callable[[str, asyncio.Event], AsyncIterator[PcmChunk]] | None = None,
        timeout_s: float = 45.0,
    ) -> None:
        self._config = config
        self._reaper = reaper or IdleModelReaper(idle_ttl_s=config.speech_idle_ttl_s)
        self._audio_bus = audio_bus
        self._stream_fn = stream_fn
        self._timeout_s = float(timeout_s)
        self._io_lock = asyncio.Lock()
        self._active_cancel_event: asyncio.Event | None = None
        self._queue: asyncio.Queue[str] | None = None
        self._queue_task: asyncio.Task[None] | None = None

    async def synthesize_stream(
        self,
        text: str,
        *,
        cancel_event: asyncio.Event,
    ) -> AsyncIterator[PcmChunk]:
        """Yield synthesized PCM chunks while respecting `cancel_event` immediately."""
        cleaned = text.strip()
        if not cleaned:
            return
        if self._stream_fn is not None:
            async for chunk in self._stream_fn(cleaned, cancel_event):
                if cancel_event.is_set():
                    return
                yield chunk
            return

        async with self._io_lock:
            if cancel_event.is_set():
                return
            proc = await self._reaper.acquire(SpeechWorkerKind.TTS)
            if proc.stdin is None or proc.stdout is None:
                raise SpeechWorkerError("TTS worker stdio pipes unavailable.")

            req_line = (
                json.dumps(
                    {
                        "text": cleaned,
                        "backend": self._config.tts_backend,
                        "voice": self._config.piper_voice,
                        "models_dir": str(Path(self._config.data_dir) / "models"),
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

    @staticmethod
    def _write_line_sync(stdin: Any, data: bytes) -> None:
        stdin.write(data)
        stdin.flush()

    async def speak(
        self,
        text: str,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> None:
        """Synthesize `text` and stream it through `AudioBus` playback."""
        ev = cancel_event or asyncio.Event()
        self._active_cancel_event = ev
        if self._audio_bus is None:
            async for _chunk in self.synthesize_stream(text, cancel_event=ev):
                if ev.is_set():
                    break
            return

        stream = self.synthesize_stream(text, cancel_event=ev).__aiter__()
        try:
            first_chunk = await stream.__anext__()
        except StopAsyncIteration:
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

    async def enqueue_speak(self, text: str) -> None:
        """Queue non-blocking TTS playback without stalling the caller."""
        if self._queue is None:
            self._queue = asyncio.Queue(maxsize=32)
        if self._queue_task is None or self._queue_task.done():
            self._queue_task = asyncio.create_task(self._drain_queue(), name="sushi-tts-queue")
        await self._queue.put(text)

    async def _drain_queue(self) -> None:
        assert self._queue is not None
        while not self._queue.empty():
            next_text = await self._queue.get()
            try:
                await self.speak(next_text)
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
        """Abort queued/active synthesis and flush playback ring buffer immediately."""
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
        """Kill active TTS worker subprocess and run `gc.collect()`."""
        if self._queue_task is not None and not self._queue_task.done():
            self._queue_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._queue_task
        await self._reaper.kill(SpeechWorkerKind.TTS)
        gc.collect()
