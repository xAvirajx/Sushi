"""Lightweight Double-Clap DSP + Silero VAD ONNX wake pipeline (zero PyTorch)."""

from __future__ import annotations

import io
import logging
import time
import wave
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

import numpy as np
import onnxruntime as ort
import sounddevice as sd

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
BLOCK_SAMPLES = 512
CONTEXT_SAMPLES = 64

CLAP_PEAK_MIN = 0.35
CLAP_RMS_RATIO = 6.0
CLAP_MAX_DURATION_MS = 90.0
CLAP_MIN_GAP_MS = 150.0
CLAP_MAX_GAP_MS = 700.0
CLAP_COOLDOWN_S = 2.0

VAD_THRESHOLD = 0.5
VAD_END_SILENCE_MS = 700.0
VAD_MAX_SPEECH_S = 20.0
DEFAULT_SILERO_MODEL_PATH = Path("data/models/silero_vad.onnx")


class AudioDeviceUnavailableError(RuntimeError):
    """Raised when microphone input or Silero ONNX model cannot be initialized."""

    error_code = "AUDIO_DEVICE_UNAVAILABLE"

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(f"[{self.error_code}] {message}")


@dataclass(frozen=True, slots=True)
class WakeEvent:
    """Verified double-clap wake trigger emitted by `DoubleClapDetector`."""

    timestamp_s: float
    first_peak: float
    second_peak: float
    gap_ms: float


class OrtSessionProtocol(Protocol):
    """Minimal ONNX Runtime session protocol for inference and unit mocks."""

    def run(self, output_names: Any, input_feed: dict[str, Any]) -> list[Any]: ...


def pcm_to_wav_bytes(pcm: np.ndarray, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Encode mono `int16` PCM samples to an in-memory RIFF WAV byte buffer."""
    arr = np.asarray(pcm, dtype=np.int16).reshape(-1)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(arr.tobytes())
    return buf.getvalue()


def _to_float32(block: np.ndarray) -> np.ndarray:
    arr = np.asarray(block).reshape(-1)
    if np.issubdtype(arr.dtype, np.integer):
        return arr.astype(np.float32) / 32768.0
    return arr.astype(np.float32)


def _to_int16(block: np.ndarray) -> np.ndarray:
    arr = np.asarray(block).reshape(-1)
    if np.issubdtype(arr.dtype, np.floating):
        return cast(np.ndarray, (np.clip(arr, -1.0, 1.0) * 32767.0).astype(np.int16))
    return arr.astype(np.int16)


class DoubleClapDetector:
    """Low-CPU DSP gate detecting two sharp claps while rejecting speech & typing chatter."""

    def __init__(
        self,
        *,
        sample_rate: int = SAMPLE_RATE,
        peak_min: float = CLAP_PEAK_MIN,
        rms_ratio: float = CLAP_RMS_RATIO,
        max_duration_ms: float = CLAP_MAX_DURATION_MS,
        min_gap_ms: float = CLAP_MIN_GAP_MS,
        max_gap_ms: float = CLAP_MAX_GAP_MS,
        cooldown_s: float = CLAP_COOLDOWN_S,
    ) -> None:
        self._sample_rate = sample_rate
        self._peak_min = peak_min
        self._rms_ratio = rms_ratio
        self._max_duration_ms = max_duration_ms
        self._min_gap_ms = min_gap_ms
        self._max_gap_ms = max_gap_ms
        self._cooldown_s = cooldown_s

        self._total_samples = 0
        self._noise_rms: deque[float] = deque(maxlen=25)
        self._in_impulse = False
        self._imp_start_sample = 0
        self._imp_last_sample = 0
        self._imp_peak = 0.0
        self._imp_too_long = False

        self._pending_clap: tuple[float, float] | None = None
        self._last_trigger_s: float | None = None
        self._chatter_suppress_until_s: float | None = None

    def _finalize_impulse(self) -> WakeEvent | None:
        if not self._in_impulse:
            return None
        self._in_impulse = False
        duration_ms = (self._imp_last_sample - self._imp_start_sample) / self._sample_rate * 1000.0
        if self._imp_too_long or duration_ms > self._max_duration_ms:
            return None

        clap_s = self._imp_start_sample / self._sample_rate
        if (
            self._last_trigger_s is not None
            and (clap_s - self._last_trigger_s) < self._cooldown_s
        ):
            return None
        if (
            self._chatter_suppress_until_s is not None
            and clap_s < self._chatter_suppress_until_s
        ):
            self._chatter_suppress_until_s = clap_s + (self._min_gap_ms / 1000.0)
            self._pending_clap = None
            return None

        if self._pending_clap is None:
            self._pending_clap = (clap_s, self._imp_peak)
            return None

        prev_s, prev_peak = self._pending_clap
        gap_ms = (clap_s - prev_s) * 1000.0
        if gap_ms < self._min_gap_ms:
            self._pending_clap = None
            self._chatter_suppress_until_s = clap_s + (self._min_gap_ms / 1000.0)
            return None
        if gap_ms <= self._max_gap_ms:
            self._pending_clap = None
            self._last_trigger_s = clap_s
            return WakeEvent(
                timestamp_s=clap_s,
                first_peak=prev_peak,
                second_peak=self._imp_peak,
                gap_ms=gap_ms,
            )

        self._pending_clap = (clap_s, self._imp_peak)
        return None

    def process_block(self, block: np.ndarray) -> WakeEvent | None:
        """Process one PCM block and emit `WakeEvent` when a valid double-clap completes."""
        samples = _to_float32(block)
        if samples.size == 0:
            return None

        block_start = self._total_samples
        self._total_samples += int(samples.size)

        abs_samples = np.abs(samples)
        block_peak = float(np.max(abs_samples))
        block_rms = float(np.sqrt(np.mean(samples * samples)))
        noise_floor = max(float(np.mean(self._noise_rms)) if self._noise_rms else 1e-4, 1e-4)

        active_indices = np.flatnonzero(abs_samples >= 0.12)
        if not self._in_impulse:
            if block_peak >= self._peak_min and block_peak >= self._rms_ratio * noise_floor:
                first_idx = int(active_indices[0]) if active_indices.size else 0
                last_idx = int(active_indices[-1]) if active_indices.size else int(samples.size - 1)
                self._in_impulse = True
                self._imp_start_sample = block_start + first_idx
                self._imp_last_sample = block_start + last_idx
                self._imp_peak = block_peak
                self._imp_too_long = (
                    (self._imp_last_sample - self._imp_start_sample) / self._sample_rate * 1000.0
                ) > self._max_duration_ms
            else:
                self._noise_rms.append(block_rms)
            return None

        if active_indices.size > 0 and block_peak >= 0.12:
            self._imp_last_sample = block_start + int(active_indices[-1])
            self._imp_peak = max(self._imp_peak, block_peak)
            if (
                (self._imp_last_sample - self._imp_start_sample) / self._sample_rate * 1000.0
            ) > self._max_duration_ms:
                self._imp_too_long = True
            return None

        self._noise_rms.append(block_rms)
        return self._finalize_impulse()

    def process_pcm(
        self,
        pcm: np.ndarray,
        *,
        block_samples: int = BLOCK_SAMPLES,
    ) -> list[WakeEvent]:
        """Scan a contiguous mono PCM array and return all emitted `WakeEvent` triggers."""
        arr = np.asarray(pcm).reshape(-1)
        events: list[WakeEvent] = []
        for offset in range(0, arr.size, block_samples):
            ev = self.process_block(arr[offset : offset + block_samples])
            if ev is not None:
                events.append(ev)
        tail_ev = self._finalize_impulse()
        if tail_ev is not None:
            events.append(tail_ev)
        return events

    def process_wav_bytes(self, wav_bytes: bytes) -> list[WakeEvent]:
        """Decode an in-memory mono 16-bit WAV buffer and run double-clap detection."""
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            channels = wf.getnchannels()
            pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
            if channels > 1:
                pcm = pcm.reshape(-1, channels)[:, 0]
        return self.process_pcm(pcm)


def _create_ort_session(model_path: Path) -> OrtSessionProtocol:
    if not model_path.is_file():
        raise AudioDeviceUnavailableError(
            f"Silero VAD ONNX model missing at '{model_path}'. "
            "Run `uv run python scripts/download_silero_vad.py` first."
        )
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1
    opts.inter_op_num_threads = 1
    return cast(
        OrtSessionProtocol,
        ort.InferenceSession(
            str(model_path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        ),
    )


class SileroVadGate:
    """Single-threaded Silero VAD ONNX speech segmenter producing in-memory WAV bytes."""

    def __init__(
        self,
        *,
        model_path: Path | str = DEFAULT_SILERO_MODEL_PATH,
        session: OrtSessionProtocol | None = None,
        sample_rate: int = SAMPLE_RATE,
        threshold: float = VAD_THRESHOLD,
        end_silence_ms: float = VAD_END_SILENCE_MS,
        max_speech_s: float = VAD_MAX_SPEECH_S,
    ) -> None:
        self._sample_rate = sample_rate
        self._threshold = threshold
        self._end_silence_blocks = max(
            1, round((end_silence_ms / 1000.0) * sample_rate / BLOCK_SAMPLES)
        )
        self._max_speech_blocks = max(1, round(max_speech_s * sample_rate / BLOCK_SAMPLES))
        self._max_speech_samples = max(1, round(max_speech_s * sample_rate))
        self._session = session or _create_ort_session(Path(model_path))
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, CONTEXT_SAMPLES), dtype=np.float32)

    def reset(self) -> None:
        """Reset recurrent VAD state and 64-sample context window."""
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, CONTEXT_SAMPLES), dtype=np.float32)

    def step_prob(self, block: np.ndarray) -> float:
        """Compute speech probability for a 512-sample chunk using `(2, 1, 128)` state."""
        f32 = _to_float32(block).reshape(1, -1)
        if f32.shape[1] < BLOCK_SAMPLES:
            pad = np.zeros((1, BLOCK_SAMPLES - f32.shape[1]), dtype=np.float32)
            f32 = np.concatenate([f32, pad], axis=1)
        elif f32.shape[1] > BLOCK_SAMPLES:
            f32 = f32[:, :BLOCK_SAMPLES]

        model_input = np.concatenate([self._context, f32], axis=1).astype(np.float32)
        outputs = self._session.run(
            None,
            {
                "input": model_input,
                "state": self._state,
                "sr": np.array(self._sample_rate, dtype=np.int64),
            },
        )
        prob_arr = np.asarray(outputs[0], dtype=np.float32).reshape(-1)
        self._state = np.asarray(outputs[1], dtype=np.float32)
        self._context = f32[:, -CONTEXT_SAMPLES:]
        return float(prob_arr[0])

    def capture_speech(self, chunks: Iterable[np.ndarray]) -> bytes | None:
        """Segment speech from `chunks` until `700 ms` silence or `20s` cap; return WAV bytes."""
        self.reset()
        speech_started = False
        silence_blocks = 0
        captured: list[np.ndarray] = []
        captured_samples = 0
        pre_roll: deque[np.ndarray] = deque(maxlen=2)

        for raw_chunk in chunks:
            arr_i16 = _to_int16(raw_chunk)
            prob = self.step_prob(arr_i16)
            if not speech_started:
                pre_roll.append(arr_i16)
                if prob >= self._threshold:
                    speech_started = True
                    captured.extend(pre_roll)
                    captured_samples = sum(int(c.size) for c in captured)
                    silence_blocks = 0
                continue

            captured.append(arr_i16)
            captured_samples += int(arr_i16.size)
            if prob >= self._threshold:
                silence_blocks = 0
            else:
                silence_blocks += 1

            if (
                captured_samples >= self._max_speech_samples
                or silence_blocks >= self._end_silence_blocks
            ):
                break

        if not captured:
            return None
        return pcm_to_wav_bytes(np.concatenate(captured), sample_rate=self._sample_rate)


def iter_microphone_blocks(
    *,
    sample_rate: int = SAMPLE_RATE,
    block_samples: int = BLOCK_SAMPLES,
    max_seconds: float | None = 30.0,
    max_reconnects: int = 3,
    reconnect_delay_s: float = 0.5,
) -> Iterator[np.ndarray]:
    """Yield mono `int16` audio blocks from default mic with bounded disconnect recovery."""
    max_blocks = (
        max(1, round(max_seconds * sample_rate / block_samples))
        if max_seconds is not None
        else None
    )
    emitted = 0
    reconnects = 0
    while max_blocks is None or emitted < max_blocks:
        try:
            with sd.InputStream(
                samplerate=sample_rate,
                channels=1,
                dtype="int16",
                blocksize=block_samples,
            ) as stream:
                reconnects = 0
                while max_blocks is None or emitted < max_blocks:
                    frames, overflowed = stream.read(block_samples)
                    if overflowed:
                        logger.debug("clap_vad.input_overflow")
                    emitted += 1
                    yield np.asarray(frames, dtype=np.int16).reshape(-1).copy()
        except Exception as exc:
            reconnects += 1
            if reconnects > max_reconnects:
                raise AudioDeviceUnavailableError(f"Microphone stream failed: {exc}") from exc
            logger.warning(
                "clap_vad.mic_reconnect attempt=%d/%d err=%s",
                reconnects,
                max_reconnects,
                exc,
            )
            if hasattr(sd, "_terminate") and hasattr(sd, "_initialize"):
                try:
                    sd._terminate()
                    sd._initialize()
                except Exception as reinit_exc:
                    logger.debug("clap_vad.sd_reinit_note err=%s", reinit_exc)
            if reconnect_delay_s > 0:
                time.sleep(reconnect_delay_s)
