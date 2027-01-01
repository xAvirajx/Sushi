"""Unified single-mic 16 kHz AudioBus with upstream Silero VAD gating and miniaudio barge-in."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import queue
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
from sushi.voice.speaker_profile import SpeakerCheckResult, SpeakerProfileVerifier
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

    reason: Literal["vad_speech", "double_clap", "hotkey", "pill_stop", "gesture_stop"]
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
        self, reason: Literal["vad_speech", "double_clap", "hotkey", "pill_stop", "gesture_stop"]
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
    """WASAPI/miniaudio push-driven PCM playback with <30 ms bounded ring-buffer flush."""

    MAX_OUTPUT_QUEUE_BYTES = 960_000  # ~20s @ 24 kHz mono int16 hard memory cap

    def __init__(self, *, max_queue_bytes: int = MAX_OUTPUT_QUEUE_BYTES) -> None:
        self._lock = threading.Lock()
        self._queue: deque[bytes] = deque()
        self._queued_bytes = 0
        self._max_queue_bytes = max(4096, int(max_queue_bytes))
        self._sample_rate = 16_000
        self._device: Any = None
        self._closed = False

    @property
    def queued_bytes(self) -> int:
        """Current queued PCM byte count awaiting hardware playback."""
        with self._lock:
            return self._queued_bytes

    @property
    def max_queue_bytes(self) -> int:
        """Hard byte cap enforced on the audio output ring buffer."""
        return self._max_queue_bytes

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
                                self._queued_bytes = max(0, self._queued_bytes - len(chunk))
                            else:
                                out.extend(chunk[:need])
                                self._queue.appendleft(chunk[need:])
                                self._queued_bytes = max(0, self._queued_bytes - need)
                    if len(out) < required * 2:
                        out.extend(bytes(required * 2 - len(out)))
                    required = yield bytes(out)

            gen = _generator()
            next(gen)
            self._device = dev
        dev.start(gen)

    def write(self, pcm_int16: bytes) -> None:
        if not pcm_int16:
            return
        with self._lock:
            if len(pcm_int16) >= self._max_queue_bytes:
                self._queue.clear()
                tail = pcm_int16[-self._max_queue_bytes :]
                self._queue.append(tail)
                self._queued_bytes = len(tail)
                return
            self._queue.append(pcm_int16)
            self._queued_bytes += len(pcm_int16)
            while self._queued_bytes > self._max_queue_bytes and len(self._queue) > 1:
                dropped = self._queue.popleft()
                self._queued_bytes = max(0, self._queued_bytes - len(dropped))

    def flush(self) -> float:
        with self._lock:
            total_bytes = sum(len(c) for c in self._queue)
            self._queue.clear()
            self._queued_bytes = 0
            sr = self._sample_rate
        return ((total_bytes // 2) / sr) * 1000.0

    def close(self) -> None:
        with self._lock:
            self._closed = True
            dev = self._device
            self._device = None
            self._queue.clear()
            self._queued_bytes = 0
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
        speaker_verifier: SpeakerProfileVerifier | None = None,
        on_speaker_rejected: Callable[[SpeakerCheckResult], None] | None = None,
        rms_gate: float = 0.003,
        vad_threshold: float = 0.5,
        clock: Callable[[], float] | None = None,
        device_info_fn: Callable[[int | str | None], tuple[int | None, str]] | None = None,
    ) -> None:
        self._device = device
        self._device_info_fn = device_info_fn
        self._resolved_device_info: tuple[int | None, str] | None = None
        self._detector = detector or DoubleClapDetector()
        self._vad_gate = vad_gate
        self._wake_engine = wake_engine
        self._output = output_backend or _MiniaudioOutputBackend()
        self._block_source = block_source
        self._on_double_clap = on_double_clap
        self._on_wake_word = on_wake_word
        self._speaker_verifier = speaker_verifier
        self._on_speaker_rejected = on_speaker_rejected
        self._speaker_window_max_bytes = int(SAMPLE_RATE * 2 * 1.2)
        self._speaker_window = bytearray()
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
        self._external_capture_active = False
        self._browser_mic_last_at = -1e9
        self._wake_queue: queue.Queue[bytes | None] = queue.Queue(maxsize=64)
        self._wake_cond = threading.Condition()
        self._wake_outstanding = 0
        self._wake_thread: threading.Thread | None = None
        self._active_cancel_event: asyncio.Event | None = None
        self._barge_lock = threading.Lock()
        self._lease_lock = threading.Lock()
        self._lease_cond = threading.Condition(self._lease_lock)
        self._lease_owners: set[str] = set()
        self._capture_stream_active = False
        self._capture_pause_hooks: list[Callable[[], None]] = []
        self._own_active_stream: Any = None
        self._silent_block_count = 0
        self._non_silent_block_count = 0
        self._pending_resume_silent_blocks = 0
        self._silence_warned = False
        self._silence_last_warn_at = -1e9
        self._silence_warn_cooldown_s = 300.0

    def _get_active_device_info(self) -> tuple[int | None, str]:
        if self._resolved_device_info is not None:
            return self._resolved_device_info
        if self._device_info_fn is not None:
            try:
                idx, name = self._device_info_fn(self._device)
                self._resolved_device_info = (idx, str(name or "unknown"))
                return self._resolved_device_info
            except Exception as exc:
                logger.debug("audio_bus.device_info_fn_failed err=%s", exc)
        idx_out: int | None = self._device if isinstance(self._device, int) else None
        name_out = str(self._device) if isinstance(self._device, str) and self._device else ""
        try:
            import sounddevice as sd

            if self._device is not None:
                info = sd.query_devices(self._device, "input")
            else:
                default_devs = sd.default.device
                def_in = default_devs[0] if isinstance(default_devs, (tuple, list)) else None
                if isinstance(def_in, int) and def_in >= 0:
                    idx_out = def_in
                info = sd.query_devices(kind="input")
            if isinstance(info, dict):
                if info.get("index") is not None:
                    idx_out = int(info["index"])
                if info.get("name"):
                    name_out = str(info["name"])
        except Exception:
            if not name_out:
                name_out = "default"
        self._resolved_device_info = (idx_out, name_out or "default")
        return self._resolved_device_info

    @property
    def silent_block_count(self) -> int:
        """Consecutive zero/near-zero capture blocks observed (Realtek/stereo-mix diagnostic)."""
        return self._silent_block_count

    @property
    def is_capture_silent(self) -> bool:
        """True when consecutive silent blocks indicate muted/loopback/empty capture."""
        return self._silent_block_count >= 10

    @property
    def mode(self) -> AudioBusMode:
        """Current operational mode of the AudioBus."""
        return self._mode

    @property
    def is_running(self) -> bool:
        """True while the background microphone capture thread or shared worker is active."""
        return self._external_capture_active or (
            self._thread is not None and self._thread.is_alive()
        )

    @property
    def output_queued_bytes(self) -> int:
        """Current queued output PCM byte count awaiting hardware playback."""
        return int(getattr(self._output, "queued_bytes", 0))

    def set_external_capture_active(self, active: bool) -> None:
        """Mark capture as fed externally (e.g. shared VoiceWakeWorker stream)."""
        self._external_capture_active = bool(active)

    def note_browser_mic_frame(self) -> None:
        """Record recent binary audio from browser WebSocket to avoid double VAD feeds."""
        self._browser_mic_last_at = self._clock()

    def clear_browser_mic(self) -> None:
        """Clear browser microphone override when WebSocket disconnects."""
        self._browser_mic_last_at = -1e9

    def is_browser_mic_active(self, ttl_s: float = 2.0) -> bool:
        """True while browser `/ws/live-voice` is actively streaming PCM frames."""
        return (self._clock() - self._browser_mic_last_at) <= max(0.2, float(ttl_s))

    @property
    def is_mic_leased(self) -> bool:
        """True while an exclusive mic lease (Live Voice, Skydive, or browser) is active."""
        with self._lease_lock:
            return bool(self._lease_owners)

    @property
    def mic_lease_owners(self) -> frozenset[str]:
        """Snapshot of active microphone lease owners."""
        with self._lease_lock:
            return frozenset(self._lease_owners)

    def register_capture_pauser(self, pause_fn: Callable[[], None]) -> None:
        """Register an external capture stream pauser (e.g. `VoiceWakeWorker`)."""
        with self._lease_lock:
            if pause_fn not in self._capture_pause_hooks:
                self._capture_pause_hooks.append(pause_fn)

    def unregister_capture_pauser(self, pause_fn: Callable[[], None]) -> None:
        """Remove a previously registered external capture stream pauser."""
        with self._lease_lock, contextlib.suppress(ValueError):
            self._capture_pause_hooks.remove(pause_fn)

    def notify_capture_acquired(self) -> None:
        """Mark hardware capture stream handle as open."""
        with self._lease_cond:
            self._capture_stream_active = True

    def notify_capture_released(self) -> None:
        """Mark hardware capture stream handle as closed and wake lease waiters."""
        with self._lease_cond:
            self._capture_stream_active = False
            self._lease_cond.notify_all()

    def _on_own_stream_open(self, stream: Any) -> None:
        if stream is not None and (self.is_mic_leased or self._stop_event.is_set()):
            self._own_active_stream = None
            abort_fn = getattr(stream, "abort", None)
            stop_fn = getattr(stream, "stop", None)
            if callable(abort_fn):
                with contextlib.suppress(Exception):
                    abort_fn()
            elif callable(stop_fn):
                with contextlib.suppress(Exception):
                    stop_fn()
            self.notify_capture_released()
            return
        self._own_active_stream = stream
        if stream is not None:
            self.notify_capture_acquired()
        else:
            self.notify_capture_released()

    def _abort_own_stream(self) -> None:
        stream = self._own_active_stream
        if stream is None:
            return
        abort_fn = getattr(stream, "abort", None)
        stop_fn = getattr(stream, "stop", None)
        if callable(abort_fn):
            with contextlib.suppress(Exception):
                abort_fn()
        elif callable(stop_fn):
            with contextlib.suppress(Exception):
                stop_fn()

    def acquire_mic_lease(self, owner: str, *, wait_release_timeout_s: float = 2.0) -> bool:
        """Pause passive `clap_vad` capture and wait until its MME handle closes."""
        clean_owner = owner.strip() or "external"
        with self._lease_cond:
            self._lease_owners.add(clean_owner)
            hooks = list(self._capture_pause_hooks)
        self._abort_own_stream()
        for hook in hooks:
            with contextlib.suppress(Exception):
                hook()
        deadline = time.monotonic() + max(0.0, float(wait_release_timeout_s))
        with self._lease_cond:
            while self._capture_stream_active:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return False
                self._abort_own_stream()
                self._lease_cond.wait(timeout=min(0.05, remaining))
            return True

    def release_mic_lease(self, owner: str) -> None:
        """Release a microphone lease and allow `clap_vad` capture to resume."""
        clean_owner = owner.strip() or "external"
        with self._lease_cond:
            self._lease_owners.discard(clean_owner)
            self._lease_cond.notify_all()

    @contextlib.contextmanager
    def mic_lease(
        self, owner: str, *, wait_release_timeout_s: float = 2.0
    ) -> Any:
        """Context manager acquiring and deterministically releasing an exclusive mic lease."""
        self.acquire_mic_lease(owner, wait_release_timeout_s=wait_release_timeout_s)
        try:
            yield
        finally:
            self.release_mic_lease(owner)

    def wait_while_mic_leased(
        self,
        stop_event: threading.Event | None = None,
        *,
        poll_s: float = 0.05,
    ) -> bool:
        """Block capture thread cleanly while any exclusive mic lease is held."""
        while not (stop_event is not None and stop_event.is_set()):
            with self._lease_cond:
                if not self._lease_owners:
                    return True
                self._lease_cond.wait(timeout=max(0.01, float(poll_s)))
        return False

    def _drain_wake_queue_locked(self) -> None:
        while True:
            try:
                item = self._wake_queue.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                self._wake_outstanding = max(0, self._wake_outstanding - 1)
        self._wake_cond.notify_all()

    def set_mode(self, mode: AudioBusMode) -> None:
        """Switch AudioBus routing mode and drop pending wake chunks if leaving wake mode."""
        with self._wake_cond:
            self._mode = mode
            if mode != AudioBusMode.PASSIVE_WAKE:
                self._drain_wake_queue_locked()

    def wait_wake_idle(self, timeout_s: float = 2.0) -> bool:
        """Block until queued wake chunks finish processing or `timeout_s` elapses."""
        deadline = time.monotonic() + max(0.0, timeout_s)
        with self._wake_cond:
            while self._wake_outstanding > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return False
                self._wake_cond.wait(timeout=remaining)
        return True

    def _publish_to_subscribers(self, pcm_bytes: bytes) -> None:
        with self._sub_lock:
            targets = list(self._subscribers.values())
        for loop, sub_queue in targets:
            if loop.is_closed():
                continue

            def _put(q: asyncio.Queue[bytes] = sub_queue, data: bytes = pcm_bytes) -> None:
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

        if self._mode == AudioBusMode.MUTED:
            return

        samples_f32 = _to_float32(arr_i16)
        rms = float(np.sqrt(np.mean(samples_f32 * samples_f32))) if samples_f32.size else 0.0
        peak = float(np.max(np.abs(samples_f32))) if samples_f32.size else 0.0
        if rms < 1e-4 and peak < 5e-4:
            self._silent_block_count += 1
            self._non_silent_block_count = 0
            if self._silence_warned:
                self._pending_resume_silent_blocks = max(
                    self._pending_resume_silent_blocks, self._silent_block_count
                )
            now = self._clock()
            if (
                self._silent_block_count >= 10
                and (now - self._silence_last_warn_at) >= self._silence_warn_cooldown_s
            ):
                self._silence_warned = True
                self._silence_last_warn_at = now
                self._pending_resume_silent_blocks = self._silent_block_count
                dev_idx, dev_name = self._get_active_device_info()
                logger.warning(
                    "audio_bus.silent_capture_detected blocks=%d device_name=%s device_index=%s "
                    "(check Windows mic mute or Realtek Stereo Mix selection)",
                    self._silent_block_count,
                    dev_name,
                    dev_idx,
                )
        else:
            if self._silent_block_count > 0:
                self._pending_resume_silent_blocks = max(
                    self._pending_resume_silent_blocks, self._silent_block_count
                )
            self._silent_block_count = 0
            self._non_silent_block_count += 1
            if self._non_silent_block_count >= 2:
                if self._silence_warned:
                    dev_idx, dev_name = self._get_active_device_info()
                    logger.info(
                        "audio_bus.audio_resumed after_silent_blocks=%d "
                        "device_name=%s device_index=%s",
                        self._pending_resume_silent_blocks,
                        dev_name,
                        dev_idx,
                    )
                self._silence_warned = False
                self._pending_resume_silent_blocks = 0

        clap_ev = self._detector.process_block(arr_i16)
        if clap_ev is not None and self._on_double_clap is not None:
            self._on_double_clap(clap_ev)

        if self._mode != AudioBusMode.PASSIVE_WAKE or self._wake_engine is None:
            return
        if not self._wake_engine.is_model_loaded:
            return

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
            self._ensure_wake_worker_running()
            if was_idle and self._pre_roll:
                for pre_chunk in list(self._pre_roll):
                    self._enqueue_wake_pcm(pre_chunk)
                self._pre_roll.clear()
            self._enqueue_wake_pcm(pcm_bytes)
        elif self._vad_hangover > 0:
            self._vad_hangover -= 1
            self._ensure_wake_worker_running()
            self._enqueue_wake_pcm(pcm_bytes)
        else:
            self._pre_roll.append(pcm_bytes)

    def _enqueue_wake_pcm(self, pcm_bytes: bytes) -> None:
        with self._wake_cond:
            if self._mode != AudioBusMode.PASSIVE_WAKE:
                return
            if self._wake_queue.full():
                with contextlib.suppress(queue.Empty):
                    dropped = self._wake_queue.get_nowait()
                    if dropped is not None:
                        self._wake_outstanding = max(0, self._wake_outstanding - 1)
            try:
                self._wake_queue.put_nowait(pcm_bytes)
                self._wake_outstanding += 1
            except queue.Full:
                return

    def _ensure_wake_worker_running(self) -> None:
        if self._wake_thread is not None and self._wake_thread.is_alive():
            return
        self._stop_event.clear()
        self._wake_thread = threading.Thread(
            target=self._wake_worker_loop, name="sushi-wake-infer", daemon=True
        )
        self._wake_thread.start()

    def set_speaker_verifier(self, verifier: SpeakerProfileVerifier | None) -> None:
        """Attach or replace the optional local speaker verifier."""
        self._speaker_verifier = verifier

    def verify_command_pcm(self, pcm_int16: bytes) -> SpeakerCheckResult:
        """Verify spoken command PCM against the enrolled voiceprint (allows when disabled)."""
        if self._speaker_verifier is None:
            return SpeakerCheckResult(
                verified=True,
                score=1.0,
                threshold=0.0,
                enabled=False,
                enrolled=False,
                reason="not_configured",
            )
        result = self._speaker_verifier.verify(pcm_int16)
        if not result.verified and self._on_speaker_rejected is not None:
            with contextlib.suppress(Exception):
                self._on_speaker_rejected(result)
        return result

    def _wake_worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                chunk = self._wake_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if chunk is None:
                break
            try:
                if self._stop_event.is_set():
                    break
                if self._mode != AudioBusMode.PASSIVE_WAKE:
                    continue
                self._speaker_window.extend(chunk)
                if len(self._speaker_window) > self._speaker_window_max_bytes:
                    del self._speaker_window[
                        : len(self._speaker_window) - self._speaker_window_max_bytes
                    ]
                engine = self._wake_engine
                if engine is None or not engine.is_model_loaded:
                    continue
                try:
                    det = engine.process_speech_pcm(chunk)
                except Exception as exc:
                    logger.warning("audio_bus.wake_infer_error err=%s", exc)
                    continue
                if (
                    det is not None
                    and self._on_wake_word is not None
                    and self._mode == AudioBusMode.PASSIVE_WAKE
                ):
                    if (
                        self._speaker_verifier is not None
                        and self._speaker_verifier.is_enforced
                    ):
                        check = self._speaker_verifier.verify(bytes(self._speaker_window))
                        if not check.verified:
                            logger.info(
                                "audio_bus.wake_speaker_rejected score=%.3f threshold=%.3f",
                                check.score,
                                check.threshold,
                            )
                            if self._on_speaker_rejected is not None:
                                with contextlib.suppress(Exception):
                                    self._on_speaker_rejected(check)
                            continue
                    with contextlib.suppress(Exception):
                        self._on_wake_word(det)
            finally:
                with self._wake_cond:
                    self._wake_outstanding = max(0, self._wake_outstanding - 1)
                    self._wake_cond.notify_all()

    def open_mic_queue(self, consumer: str, *, maxsize: int = 128) -> asyncio.Queue[bytes]:
        """Synchronously register a bounded asyncio queue for live 16 kHz mic blocks."""
        loop = asyncio.get_running_loop()
        sub_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=max(1, int(maxsize)))
        with self._sub_lock:
            self._subscribers[consumer] = (loop, sub_q)
        return sub_q

    def close_mic_queue(self, consumer: str) -> None:
        """Unregister a previously opened microphone subscriber queue."""
        with self._sub_lock:
            self._subscribers.pop(consumer, None)

    async def subscribe_mic(self, consumer: str) -> AsyncIterator[bytes]:
        """Yield live 16 kHz mono int16 PCM blocks for `consumer`."""
        sub_q = self.open_mic_queue(consumer)
        try:
            while True:
                chunk = await sub_q.get()
                yield chunk
        finally:
            self.close_mic_queue(consumer)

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
        reason: Literal["vad_speech", "double_clap", "hotkey", "pill_stop", "gesture_stop"],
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
        attempt = 0
        while not self._stop_event.is_set():
            if self.is_mic_leased:
                attempt = 0
                if not self.wait_while_mic_leased(self._stop_event):
                    break
                continue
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
                        on_stream_open=self._on_own_stream_open,
                    )
                )
                try:
                    for blk in source:
                        if self._stop_event.is_set() or self.is_mic_leased:
                            break
                        attempt = 0
                        self.process_input_block(blk)
                finally:
                    close_fn = getattr(source, "close", None)
                    if callable(close_fn):
                        with contextlib.suppress(Exception):
                            close_fn()
                    self._own_active_stream = None
                    self.notify_capture_released()
                if self._block_source is not None and not self.is_mic_leased:
                    break
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                if self.is_mic_leased:
                    attempt = 0
                    continue
                delay = min(15.0, float(2**min(attempt, 4)))
                attempt += 1
                logger.warning("audio_bus.mic_loop_error delay_s=%.1f err=%s", delay, exc)
                self._stop_event.wait(delay)

    def start(self) -> None:
        """Start the single-mic capture thread."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._ensure_wake_worker_running()
        self._thread = threading.Thread(
            target=self._run_loop, name="sushi-audio-bus", daemon=True
        )
        self._thread.start()

    async def stop(self) -> None:
        """Stop mic capture, wake worker, and close playback output cleanly."""
        self._stop_event.set()
        self._abort_own_stream()
        with self._lease_cond:
            self._lease_owners.clear()
            self._lease_cond.notify_all()
        self._external_capture_active = False
        with self._wake_cond:
            self._drain_wake_queue_locked()
        with contextlib.suppress(queue.Full):
            self._wake_queue.put_nowait(None)
        wake_thread = self._wake_thread
        if wake_thread is not None:
            await asyncio.to_thread(wake_thread.join, 2.0)
            self._wake_thread = None
        thread = self._thread
        if thread is not None:
            await asyncio.to_thread(thread.join, 2.0)
            self._thread = None
        self._output.close()
