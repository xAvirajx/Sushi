"""Unified single-mic 16 kHz AudioBus with upstream Silero VAD gating and miniaudio barge-in."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal, Protocol

import numpy as np

from sushi.voice.clap_vad import (
    BLOCK_SAMPLES,
    SAMPLE_RATE,
    DoubleClapDetector,
    SileroVadGate,
    WakeEvent,
    _to_float32,
    _to_int16,
    iter_microphone_blocks,
)
from sushi.voice.wakeword import WakeDetection, WakeWordEngineProtocol

logger = logging.getLogger(__name__)

PRE_ROLL_BLOCKS = 47  # ~1.5 s at 512 samples / 16 kHz
DEFAULT_VAD_HANGOVER_BLOCKS = 22  # ~700 ms


class AudioBusMode(StrEnum):
    """Operational states of the single shared microphone AudioBus."""

    PASSIVE_WAKE = "passive_wake"
    ACTIVE_STT = "active_stt"
    GEMINI_LIVE = "gemini_live"
    MUTED = "muted"


@dataclass(frozen=True, slots=True)
class BargeInEvent:
    """Instant audio interruption event with ring-buffer flush telemetry."""

    reason: Literal["vad_speech", "double_clap", "hotkey", "pill_stop"]
    timestamp: float
    flushed_ms: float


class AudioOutputBackendProtocol(Protocol):
    """Push-driven PCM playback device protocol (`miniaudio` or headless test stub)."""

    def start(self, sample_rate: int) -> None: ...

    def write(self, pcm_int16: bytes) -> None: ...

    def flush(self) -> float: ...

    def close(self) -> None: ...


class AudioBusProtocol(Protocol):
    """Public protocol for shared mic subscriptions, playback, and barge-in."""

    def subscribe_mic(self, consumer: str) -> AsyncIterator[bytes]: ...

    def set_mode(self, mode: AudioBusMode) -> None: ...

    async def play_pcm(
        self,
        chunks: AsyncIterator[bytes],
        *,
        sample_rate: int,
        cancel_event: asyncio.Event,
    ) -> None: ...

    def trigger_barge_in(
        self, reason: Literal["vad_speech", "double_clap", "hotkey", "pill_stop"]
    ) -> BargeInEvent: ...


class _HeadlessOutputBackend:
    """No-op audio output backend for CI/headless environments."""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._sample_rate = 16_000

    def start(self, sample_rate: int) -> None:
        self._sample_rate = max(8000, int(sample_rate))

    def write(self, pcm_int16: bytes) -> None:
        self._buffer.extend(pcm_int16)

    def flush(self) -> float:
        flushed_samples = len(self._buffer) // 2
        self._buffer.clear()
        return (flushed_samples / self._sample_rate) * 1000.0

    def close(self) -> None:
        self._buffer.clear()


class _MiniaudioOutputBackend:
    """WASAPI/miniaudio push-driven PCM playback with <30 ms ring-buffer flush."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: deque[bytes] = deque()
        self._sample_rate = 16_000
        self._device: Any = None
        self._closed = False

    def start(self, sample_rate: int) -> None:
        sr = max(8000, int(sample_rate))
        with self._lock:
            if self._device is not None and self._sample_rate == sr:
                return
        self.close()
        import miniaudio

        with self._lock:
            self._sample_rate = sr
            self._closed = False
            dev = miniaudio.PlaybackDevice(
                output_format=miniaudio.SampleFormat.SIGNED16,
                nchannels=1,
                sample_rate=sr,
            )

            def _generator() -> Any:
                required = yield b""
                while not self._closed:
                    out = bytearray()
                    with self._lock:
                        while self._queue and len(out) < required * 2:
                            chunk = self._queue.popleft()
                            need = required * 2 - len(out)
                            if len(chunk) <= need:
                                out.extend(chunk)
                            else:
                                out.extend(chunk[:need])
                                self._queue.appendleft(chunk[need:])
                    if len(out) < required * 2:
                        out.extend(bytes(required * 2 - len(out)))
                    required = yield bytes(out)

            gen = _generator()
            next(gen)
            dev.start(gen)
            self._device = dev

    def write(self, pcm_int16: bytes) -> None:
        if not pcm_int16:
            return
        with self._lock:
            self._queue.append(pcm_int16)

    def flush(self) -> float:
        with self._lock:
            total_bytes = sum(len(c) for c in self._queue)
            self._queue.clear()
            sr = self._sample_rate
        return ((total_bytes // 2) / sr) * 1000.0

    def close(self) -> None:
        with self._lock:
            self._closed = True
            dev = self._device
            self._device = None
            self._queue.clear()
        if dev is not None:
            with contextlib.suppress(Exception):
                dev.close()


class AudioBus:
    """Single-mic 16 kHz capture bus with upstream VAD gating and miniaudio barge-in."""

    def __init__(
        self,
        *,
        device: int | str | None = None,
        detector: DoubleClapDetector | None = None,
        vad_gate: SileroVadGate | None = None,
        wake_engine: WakeWordEngineProtocol | None = None,
        output_backend: AudioOutputBackendProtocol | None = None,
        block_source: Callable[[], Iterable[np.ndarray]] | None = None,
        on_double_clap: Callable[[WakeEvent], None] | None = None,
        on_wake_word: Callable[[WakeDetection], None] | None = None,
        rms_gate: float = 0.003,
        vad_threshold: float = 0.5,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._device = device
        self._detector = detector or DoubleClapDetector()
        self._vad_gate = vad_gate
        self._wake_engine = wake_engine
        self._output = output_backend or _MiniaudioOutputBackend()
        self._block_source = block_source
        self._on_double_clap = on_double_clap
        self._on_wake_word = on_wake_word
        self._rms_gate = float(rms_gate)
        self._vad_threshold = float(vad_threshold)
        self._clock = clock or time.monotonic

        self._mode = AudioBusMode.PASSIVE_WAKE
        self._pre_roll: deque[bytes] = deque(maxlen=PRE_ROLL_BLOCKS)
        self._vad_hangover = 0
        self._subscribers: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Queue[bytes]]] = {}
        self._sub_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._active_cancel_event: asyncio.Event | None = None
        self._barge_lock = threading.Lock()

    @property
    def mode(self) -> AudioBusMode:
        """Current operational mode of the AudioBus."""
        return self._mode

    @property
    def is_running(self) -> bool:
        """True while the background microphone capture thread is active."""
        return self._thread is not None and self._thread.is_alive()

    def set_mode(self, mode: AudioBusMode) -> None:
        """Switch AudioBus routing mode."""
        self._mode = mode

    def _publish_to_subscribers(self, pcm_bytes: bytes) -> None:
        with self._sub_lock:
            targets = list(self._subscribers.values())
        for loop, queue in targets:
            if loop.is_closed():
                continue

            def _put(q: asyncio.Queue[bytes] = queue, data: bytes = pcm_bytes) -> None:
                if q.full():
                    with contextlib.suppress(asyncio.QueueEmpty):
                        q.get_nowait()
                with contextlib.suppress(asyncio.QueueFull):
                    q.put_nowait(data)

            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(_put)

    def process_input_block(self, block: np.ndarray) -> None:
        """Process one 512-sample 16 kHz block through subscribers, clap DSP, and upstream VAD."""
        arr_i16 = _to_int16(block)
        pcm_bytes = arr_i16.tobytes()
        self._publish_to_subscribers(pcm_bytes)

        if self._mode in (AudioBusMode.MUTED, AudioBusMode.GEMINI_LIVE):
            return

        clap_ev = self._detector.process_block(arr_i16)
        if clap_ev is not None and self._on_double_clap is not None:
            self._on_double_clap(clap_ev)

        if self._mode != AudioBusMode.PASSIVE_WAKE or self._wake_engine is None:
            return
        if not self._wake_engine.is_model_loaded:
            return

        samples_f32 = _to_float32(arr_i16)
        rms = float(np.sqrt(np.mean(samples_f32 * samples_f32))) if samples_f32.size else 0.0

        # Keep ~0% CPU during silence by gating Silero + WakeWord behind cheap RMS when idle
        if self._vad_hangover <= 0 and rms < self._rms_gate:
            self._pre_roll.append(pcm_bytes)
            return

        speech_active = True
        if self._vad_gate is not None:
            prob = self._vad_gate.step_prob(arr_i16)
            speech_active = prob >= self._vad_threshold

        if speech_active:
            was_idle = self._vad_hangover <= 0
            self._vad_hangover = DEFAULT_VAD_HANGOVER_BLOCKS
            if was_idle and self._pre_roll:
                for pre_chunk in list(self._pre_roll):
                    det = self._wake_engine.process_speech_pcm(pre_chunk)
                    if det is not None and self._on_wake_word is not None:
                        self._on_wake_word(det)
                self._pre_roll.clear()
            det = self._wake_engine.process_speech_pcm(pcm_bytes)
            if det is not None and self._on_wake_word is not None:
                self._on_wake_word(det)
        elif self._vad_hangover > 0:
            self._vad_hangover -= 1
            det = self._wake_engine.process_speech_pcm(pcm_bytes)
            if det is not None and self._on_wake_word is not None:
                self._on_wake_word(det)
        else:
            self._pre_roll.append(pcm_bytes)

    async def subscribe_mic(self, consumer: str) -> AsyncIterator[bytes]:
        """Yield live 16 kHz mono int16 PCM blocks for `consumer`."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=128)
        with self._sub_lock:
            self._subscribers[consumer] = (loop, queue)
        try:
            while True:
                chunk = await queue.get()
                yield chunk
        finally:
            with self._sub_lock:
                self._subscribers.pop(consumer, None)

    async def play_pcm(
        self,
        chunks: AsyncIterator[bytes],
        *,
        sample_rate: int = SAMPLE_RATE,
        cancel_event: asyncio.Event | None = None,
    ) -> None:
        """Stream PCM chunks to output backend until complete or `cancel_event` is set."""
        ev = cancel_event or asyncio.Event()
        with self._barge_lock:
            self._active_cancel_event = ev
        self._output.start(sample_rate)
        try:
            async for chunk in chunks:
                if ev.is_set():
                    self._output.flush()
                    break
                self._output.write(chunk)
        finally:
            with self._barge_lock:
                if self._active_cancel_event is ev:
                    self._active_cancel_event = None

    def trigger_barge_in(
        self,
        reason: Literal["vad_speech", "double_clap", "hotkey", "pill_stop"],
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> BargeInEvent:
        """Cancel active playback and flush queued audio in <30 ms."""
        with self._barge_lock:
            active_ev = cancel_event or self._active_cancel_event
        if active_ev is not None:
            active_ev.set()
        flushed_ms = self._output.flush()
        return BargeInEvent(
            reason=reason,
            timestamp=self._clock(),
            flushed_ms=flushed_ms,
        )

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                source = (
                    self._block_source()
                    if self._block_source is not None
                    else iter_microphone_blocks(
                        sample_rate=SAMPLE_RATE,
                        block_samples=BLOCK_SAMPLES,
                        max_seconds=None,
                        device=self._device,
                        stop_event=self._stop_event,
                    )
                )
                for blk in source:
                    if self._stop_event.is_set():
                        break
                    self.process_input_block(blk)
                if self._block_source is not None:
                    break
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                logger.warning("audio_bus.mic_loop_error err=%s", exc)
                self._stop_event.wait(0.5)

    def start(self) -> None:
        """Start the single-mic capture thread."""
        if self.is_running:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="sushi-audio-bus", daemon=True
        )
        self._thread.start()

    async def stop(self) -> None:
        """Stop mic capture and close playback output cleanly."""
        self._stop_event.set()
        thread = self._thread
        if thread is not None:
            await asyncio.to_thread(thread.join, 2.0)
            self._thread = None
        self._output.close()
