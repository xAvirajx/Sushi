"""Lightweight Double-Clap DSP + Silero VAD ONNX wake pipeline (zero PyTorch)."""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import os
import threading
import time
import wave
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast

import numpy as np
import sounddevice as sd

from sushi.presence.dpi_and_dll import register_ort_dll_directories, validate_ort_dll_path

if TYPE_CHECKING:
    from sushi.voice.audio_bus import AudioBus
    from sushi.voice.wakeword import WakeDetection, WakeWordEngineProtocol
    from sushi.voice.wispr_bridge import WisprBridge

logger = logging.getLogger(__name__)


def _load_native_audio_dsp() -> Any | None:
    """Return `sushi_native.audio_dsp` when compiled and not disabled."""
    if os.environ.get("SUSHI_DISABLE_RUST_NATIVE") == "1":
        return None
    try:
        import sushi_native

        return getattr(sushi_native, "audio_dsp", None)
    except ImportError:
        return None


def _get_ort_module() -> Any:
    cached = globals().get("ort")
    if cached is not None:
        return cached
    register_ort_dll_directories()
    import onnxruntime as _ort

    validate_ort_dll_path()
    globals()["ort"] = _ort
    return _ort


def __getattr__(name: str) -> Any:
    if name == "ort":
        return _get_ort_module()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

SAMPLE_RATE = 16_000
BLOCK_SAMPLES = 512
CONTEXT_SAMPLES = 64

CLAP_PEAK_MIN = 0.08
CLAP_RMS_RATIO = 5.0
CLAP_DIAGNOSTIC_PEAK_FLOOR = 0.10
CLAP_MAX_DURATION_MS = 140.0
CLAP_MIN_GAP_MS = 150.0
CLAP_MAX_GAP_MS = 750.0
CLAP_COOLDOWN_S = 2.0

VAD_THRESHOLD = 0.5
VAD_WHISPER_THRESHOLD = 0.30
VAD_END_SILENCE_MS = 650.0
VAD_FAST_EXIT_SILENCE_MS = 250.0
VAD_SHORT_COMMAND_MAX_S = 1.0
VAD_MAX_SPEECH_S = 20.0
VAD_PRE_SPEECH_WAIT_S = 4.0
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


@dataclass(frozen=True, slots=True)
class BlockTelemetry:
    """Per-block DSP telemetry for live diagnostics and clap detection."""

    rms: float
    peak: float
    noise_floor: float
    snr_ratio: float
    candidate: bool
    wake_event: WakeEvent | None
    rejection_reason: str | None = None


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
        use_native: bool | None = None,
    ) -> None:
        self._sample_rate = sample_rate
        self._peak_min = peak_min
        self._rms_ratio = rms_ratio
        self._max_duration_ms = max_duration_ms
        self._min_gap_ms = min_gap_ms
        self._max_gap_ms = max_gap_ms
        self._cooldown_s = cooldown_s

        self._native: Any | None = None
        if use_native is not False:
            audio_mod = _load_native_audio_dsp()
            if audio_mod is not None:
                self._native = audio_mod.NativeDoubleClapDetector(
                    sample_rate=sample_rate,
                    peak_min=peak_min,
                    rms_ratio=rms_ratio,
                    max_duration_ms=max_duration_ms,
                    min_gap_ms=min_gap_ms,
                    max_gap_ms=max_gap_ms,
                    cooldown_s=cooldown_s,
                )

        self._total_samples = 0
        self._noise_rms: deque[float] = deque(maxlen=25)
        self._in_impulse = False
        self._imp_start_sample = 0
        self._imp_last_sample = 0
        self._imp_peak = 0.0
        self._imp_rms = 0.0
        self._imp_noise_floor = 1e-4
        self._imp_chunks: list[np.ndarray] = []
        self._imp_too_long = False

        self._pending_clap: tuple[float, float] | None = None
        self._last_trigger_s: float | None = None
        self._chatter_suppress_until_s: float | None = None
        self._last_candidate_accepted = False
        self._last_rejection_reason: str | None = None

    def _is_broadband_impulse(self, imp_wave: np.ndarray, core_idx: np.ndarray) -> bool:
        """Return True when the impulse peak core is broadband rather than tonal/vowel speech."""
        if imp_wave.size == 0:
            return False
        if core_idx.size > 0:
            lo = int(core_idx[0])
            hi = int(core_idx[-1]) + 1
        else:
            pk = int(np.argmax(np.abs(imp_wave)))
            lo, hi = pk, pk + 1
        min_win = min(256, int(imp_wave.size))
        if (hi - lo) < min_win:
            mid = (lo + hi) // 2
            lo = max(0, mid - min_win // 2)
            hi = min(int(imp_wave.size), lo + min_win)
            lo = max(0, hi - min_win)
        core_wave = imp_wave[lo:hi]
        n_fft = max(256, int(core_wave.size))
        if core_wave.size >= 8:
            centered = core_wave.astype(np.float64) - float(np.mean(core_wave))
            windowed = centered * np.hanning(core_wave.size)
        else:
            windowed = core_wave.astype(np.float64)
        if windowed.size < n_fft:
            windowed = np.pad(windowed, (0, n_fft - windowed.size))
        spec = np.abs(np.fft.rfft(windowed)) ** 2
        freqs = np.fft.rfftfreq(n_fft, d=1.0 / self._sample_rate)
        hi_hz = min(7500.0, 0.46 * self._sample_rate)
        lo_hz = min(200.0, 0.1 * hi_hz)
        band = spec[(freqs >= lo_hz) & (freqs <= hi_hz)]
        if band.size < 4:
            return True
        total = float(np.sum(band))
        if total <= 1e-18:
            return False
        band_pos = band + 1e-18
        sfm = float(np.exp(np.mean(np.log(band_pos))) / np.mean(band_pos))
        probs = band_pos / float(np.sum(band_pos))
        spectral_entropy = float(-np.sum(probs * np.log(probs)) / np.log(band_pos.size))
        top3_share = float(np.sum(np.sort(band)[-3:]) / total)
        return sfm >= 0.02 and spectral_entropy >= 0.55 and top3_share <= 0.42

    def _finalize_impulse(self) -> WakeEvent | None:
        self._last_candidate_accepted = False
        self._last_rejection_reason = None
        if self._native is not None:
            tup = self._native.finalize_impulse()
            if tup is None:
                return None
            return WakeEvent(
                timestamp_s=float(tup[0]),
                first_peak=float(tup[1]),
                second_peak=float(tup[2]),
                gap_ms=float(tup[3]),
            )
        if not self._in_impulse:
            return None
        self._in_impulse = False
        chunks = self._imp_chunks
        self._imp_chunks = []

        imp_snr = self._imp_peak / max(self._imp_noise_floor, 1e-4)
        if self._imp_peak < self._peak_min or imp_snr < self._rms_ratio:
            self._last_rejection_reason = "low_peak"
            return None

        duration_ms = (self._imp_last_sample - self._imp_start_sample) / self._sample_rate * 1000.0
        imp_wave: np.ndarray | None = None
        core_idx = np.empty(0, dtype=np.intp)
        if not self._imp_too_long and chunks:
            # Measure peak core width (>= 50% peak) so room-reverb / Windows AGC decay tails
            # do not falsely veto claps while sustained speech still exceeds max_duration_ms.
            imp_wave = np.concatenate(chunks) if len(chunks) > 1 else chunks[0]
            imp_abs = np.abs(imp_wave)
            core_thresh = max(0.02, 0.50 * self._imp_peak, 3.0 * self._imp_noise_floor)
            core_idx = np.flatnonzero(imp_abs >= core_thresh)
            if core_idx.size > 0:
                duration_ms = (int(core_idx[-1]) - int(core_idx[0])) / self._sample_rate * 1000.0
        if self._imp_too_long or duration_ms > self._max_duration_ms:
            self._last_rejection_reason = "too_long"
            return None
        if imp_wave is not None and not self._is_broadband_impulse(imp_wave, core_idx):
            self._last_rejection_reason = "non_broadband"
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

        self._last_candidate_accepted = True
        if self._pending_clap is None:
            self._pending_clap = (clap_s, self._imp_peak)
            return None

        prev_s, prev_peak = self._pending_clap
        gap_ms = (clap_s - prev_s) * 1000.0
        if gap_ms < self._min_gap_ms:
            self._pending_clap = None
            self._chatter_suppress_until_s = clap_s + (self._min_gap_ms / 1000.0)
            self._last_candidate_accepted = False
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

    def process_block_with_telemetry(self, block: np.ndarray) -> BlockTelemetry:
        """Process one PCM block and return DSP telemetry plus any emitted `WakeEvent`."""
        self._last_candidate_accepted = False
        self._last_rejection_reason = None
        if self._native is not None:
            arr = np.asarray(block).reshape(-1)
            if arr.dtype not in (np.int16, np.float32, np.float64):
                arr = _to_float32(arr)
            elif not arr.flags["C_CONTIGUOUS"]:
                arr = np.ascontiguousarray(arr)
            rms, peak, noise_floor, snr_ratio, cand, wake_tup, rej_reason = (
                self._native.process_block_with_telemetry(arr)
            )
            self._last_candidate_accepted = bool(cand)
            self._last_rejection_reason = rej_reason
            wake_ev = (
                WakeEvent(
                    timestamp_s=float(wake_tup[0]),
                    first_peak=float(wake_tup[1]),
                    second_peak=float(wake_tup[2]),
                    gap_ms=float(wake_tup[3]),
                )
                if wake_tup is not None
                else None
            )
            return BlockTelemetry(
                rms=float(rms),
                peak=float(peak),
                noise_floor=float(noise_floor),
                snr_ratio=float(snr_ratio),
                candidate=bool(cand),
                wake_event=wake_ev,
                rejection_reason=rej_reason,
            )
        samples = _to_float32(block)
        if samples.size == 0:
            return BlockTelemetry(
                rms=0.0,
                peak=0.0,
                noise_floor=1e-4,
                snr_ratio=0.0,
                candidate=False,
                wake_event=None,
            )

        block_start = self._total_samples
        self._total_samples += int(samples.size)

        abs_samples = np.abs(samples)
        block_peak = float(np.max(abs_samples))
        block_rms = float(np.sqrt(np.mean(samples * samples)))
        noise_floor = max(float(np.median(self._noise_rms)) if self._noise_rms else 1e-4, 1e-4)
        snr_ratio = block_peak / noise_floor
        tail_cap_ms = max(450.0, self._max_duration_ms * 3.0)

        if not self._in_impulse:
            entry_thresh = max(0.02, 0.25 * block_peak)
            active_indices = np.flatnonzero(abs_samples >= entry_thresh)
            if block_peak >= self._peak_min and snr_ratio >= self._rms_ratio:
                first_idx = int(active_indices[0]) if active_indices.size else 0
                last_idx = int(active_indices[-1]) if active_indices.size else int(samples.size - 1)
                self._in_impulse = True
                self._imp_start_sample = block_start + first_idx
                self._imp_last_sample = block_start + last_idx
                self._imp_peak = block_peak
                self._imp_rms = block_rms
                self._imp_noise_floor = noise_floor
                span_ms = (
                    (self._imp_last_sample - self._imp_start_sample)
                    / self._sample_rate
                    * 1000.0
                )
                self._imp_too_long = span_ms > tail_cap_ms
                self._imp_chunks = [] if self._imp_too_long else [samples.copy()]
            else:
                self._noise_rms.append(block_rms)
            return BlockTelemetry(
                rms=block_rms,
                peak=block_peak,
                noise_floor=noise_floor,
                snr_ratio=snr_ratio,
                candidate=False,
                wake_event=None,
            )

        tail_thresh = max(0.02, 0.35 * self._imp_peak, 3.0 * noise_floor)
        active_indices = np.flatnonzero(abs_samples >= tail_thresh)
        if active_indices.size > 0 and block_peak >= tail_thresh:
            self._imp_last_sample = block_start + int(active_indices[-1])
            if block_peak >= self._imp_peak:
                self._imp_peak = block_peak
                self._imp_rms = block_rms
            self._imp_noise_floor = max(self._imp_noise_floor, noise_floor)
            span_ms = (self._imp_last_sample - self._imp_start_sample) / self._sample_rate * 1000.0
            if span_ms > tail_cap_ms:
                self._imp_too_long = True
                self._imp_chunks.clear()
            elif not self._imp_too_long:
                self._imp_chunks.append(samples.copy())
            return BlockTelemetry(
                rms=block_rms,
                peak=block_peak,
                noise_floor=noise_floor,
                snr_ratio=snr_ratio,
                candidate=False,
                wake_event=None,
            )

        imp_peak = self._imp_peak
        imp_rms = self._imp_rms
        imp_noise_floor = max(self._imp_noise_floor, 1e-4)
        self._noise_rms.append(block_rms)
        wake_ev = self._finalize_impulse()
        if self._last_candidate_accepted:
            tel_peak = imp_peak
            tel_rms = imp_rms
            tel_noise = imp_noise_floor
            tel_snr = imp_peak / imp_noise_floor
        else:
            tel_peak = block_peak
            tel_rms = block_rms
            tel_noise = noise_floor
            tel_snr = snr_ratio
        return BlockTelemetry(
            rms=tel_rms,
            peak=tel_peak,
            noise_floor=tel_noise,
            snr_ratio=tel_snr,
            candidate=self._last_candidate_accepted,
            wake_event=wake_ev,
            rejection_reason=self._last_rejection_reason,
        )

    def process_block(self, block: np.ndarray) -> WakeEvent | None:
        """Process one PCM block and emit `WakeEvent` when a valid double-clap completes."""
        return self.process_block_with_telemetry(block).wake_event

    def process_pcm(
        self,
        pcm: np.ndarray,
        *,
        block_samples: int = BLOCK_SAMPLES,
    ) -> list[WakeEvent]:
        """Scan a contiguous mono PCM array and return all emitted `WakeEvent` triggers."""
        arr = np.asarray(pcm).reshape(-1)
        if self._native is not None:
            if arr.dtype not in (np.int16, np.float32, np.float64):
                arr = _to_float32(arr)
            elif not arr.flags["C_CONTIGUOUS"]:
                arr = np.ascontiguousarray(arr)
            raw_events = self._native.process_pcm(arr, int(block_samples))
            return [
                WakeEvent(
                    timestamp_s=float(ev[0]),
                    first_peak=float(ev[1]),
                    second_peak=float(ev[2]),
                    gap_ms=float(ev[3]),
                )
                for ev in raw_events
            ]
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
    ort_mod = _get_ort_module()
    opts = ort_mod.SessionOptions()
    opts.intra_op_num_threads = 1
    opts.inter_op_num_threads = 1
    return cast(
        OrtSessionProtocol,
        ort_mod.InferenceSession(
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
        threshold: float | None = None,
        end_silence_ms: float = VAD_END_SILENCE_MS,
        fast_exit_silence_ms: float = VAD_FAST_EXIT_SILENCE_MS,
        short_command_max_s: float = VAD_SHORT_COMMAND_MAX_S,
        adaptive_endpointing: bool = True,
        vad_mode: str = "cut_at_pauses",
        max_speech_s: float = VAD_MAX_SPEECH_S,
        max_wait_s: float = VAD_PRE_SPEECH_WAIT_S,
    ) -> None:
        self._sample_rate = sample_rate
        self._vad_mode = vad_mode.strip().lower() or "cut_at_pauses"
        if threshold is not None:
            self._threshold = float(threshold)
        elif self._vad_mode == "cut_at_pauses":
            self._threshold = VAD_WHISPER_THRESHOLD
        else:
            self._threshold = VAD_THRESHOLD
        self._end_silence_blocks = max(
            1, round((end_silence_ms / 1000.0) * sample_rate / BLOCK_SAMPLES)
        )
        self._fast_exit_silence_blocks = max(
            1, round((fast_exit_silence_ms / 1000.0) * sample_rate / BLOCK_SAMPLES)
        )
        self._short_command_max_blocks = max(
            1, round(short_command_max_s * sample_rate / BLOCK_SAMPLES)
        )
        self._adaptive_endpointing = bool(adaptive_endpointing)
        self._max_speech_blocks = max(1, round(max_speech_s * sample_rate / BLOCK_SAMPLES))
        self._max_speech_samples = max(1, round(max_speech_s * sample_rate))
        self._max_wait_blocks = max(1, round(max_wait_s * sample_rate / BLOCK_SAMPLES))
        self._session = session or _create_ort_session(Path(model_path))
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, CONTEXT_SAMPLES), dtype=np.float32)

    @property
    def vad_mode(self) -> str:
        """Active Silero segmentation mode (`cut_at_pauses` or `standard`)."""
        return self._vad_mode

    @property
    def threshold(self) -> float:
        """Active speech probability threshold (e.g. `0.30` in `cut_at_pauses` mode)."""
        return self._threshold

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

    def capture_speech(
        self,
        chunks: Iterable[np.ndarray],
        *,
        max_wait_s: float | None = None,
        on_partial_wav: Callable[[bytes], None] | None = None,
        partial_interval_blocks: int = 16,
    ) -> bytes | None:
        """Segment speech from `chunks` in cut-at-pauses mode with optional partial WAV hooks."""
        self.reset()
        wait_cap = (
            self._max_wait_blocks
            if max_wait_s is None
            else max(1, round(max_wait_s * self._sample_rate / BLOCK_SAMPLES))
        )
        partial_stride = max(1, int(partial_interval_blocks))
        speech_started = False
        waited_blocks = 0
        speech_blocks = 0
        silence_blocks = 0
        captured: list[np.ndarray] = []
        captured_samples = 0
        pre_roll: deque[np.ndarray] = deque(maxlen=4)

        for raw_chunk in chunks:
            arr_i16 = _to_int16(raw_chunk)
            prob = self.step_prob(arr_i16)
            if not speech_started:
                pre_roll.append(arr_i16)
                if prob >= self._threshold:
                    speech_started = True
                    captured.extend(pre_roll)
                    captured_samples = sum(int(c.size) for c in captured)
                    speech_blocks = 1
                    silence_blocks = 0
                else:
                    waited_blocks += 1
                    if waited_blocks >= wait_cap:
                        return None
                continue

            captured.append(arr_i16)
            captured_samples += int(arr_i16.size)
            if prob >= self._threshold:
                speech_blocks += 1
                silence_blocks = 0
                if (
                    on_partial_wav is not None
                    and speech_blocks % partial_stride == 0
                    and captured
                ):
                    on_partial_wav(
                        pcm_to_wav_bytes(np.concatenate(captured), sample_rate=self._sample_rate)
                    )
            else:
                silence_blocks += 1

            silence_limit = self._end_silence_blocks
            if (
                self._adaptive_endpointing
                and speech_blocks <= self._short_command_max_blocks
            ):
                silence_limit = min(self._end_silence_blocks, self._fast_exit_silence_blocks)

            if captured_samples >= self._max_speech_samples or silence_blocks >= silence_limit:
                break

        if not captured:
            return None
        return pcm_to_wav_bytes(np.concatenate(captured), sample_rate=self._sample_rate)


def _is_loopback_or_stereo_mix(device_name: str) -> bool:
    """Return True for Realtek Stereo Mix / loopback pseudo-inputs that capture silence."""
    low = (device_name or "").strip().lower()
    if not low:
        return False
    return any(
        token in low
        for token in ("stereo mix", "what u hear", "loopback", "wave out", "pc speaker", "mix wave")
    )


def is_silent_audio_pcm(
    pcm: np.ndarray,
    *,
    rms_floor: float = 1e-4,
    peak_floor: float = 5e-4,
) -> bool:
    """Return True when mono/stereo PCM contains only silence or near-zero sensor noise."""
    samples = _to_float32(pcm)
    if samples.size == 0:
        return True
    peak = float(np.max(np.abs(samples)))
    if peak >= peak_floor:
        return False
    rms = float(np.sqrt(np.mean(samples * samples)))
    return rms < rms_floor


def stereo_to_mono_best_channel(frames: np.ndarray) -> np.ndarray:
    """Collapse stereo input to mono, picking the active side if one Realtek channel is dead."""
    arr = np.asarray(frames, dtype=np.int16)
    if arr.ndim < 2 or arr.shape[1] <= 1:
        return arr.reshape(-1)
    ch0 = arr[:, 0].astype(np.float32)
    ch1 = arr[:, 1].astype(np.float32)
    rms0 = float(np.sqrt(np.mean(ch0 * ch0))) if ch0.size else 0.0
    rms1 = float(np.sqrt(np.mean(ch1 * ch1))) if ch1.size else 0.0
    # If one stereo channel is effectively dead (<10% of the other), avoid halving amplitude.
    if rms0 > 1.0 and rms1 < rms0 * 0.1:
        return arr[:, 0].copy()
    if rms1 > 1.0 and rms0 < rms1 * 0.1:
        return arr[:, 1].copy()
    return np.round(arr.astype(np.float32).mean(axis=1)).astype(np.int16)


def _resample_mono_int16(
    samples: np.ndarray,
    *,
    src_rate: int,
    dst_rate: int,
    out_len: int,
) -> np.ndarray:
    raw_arr = np.asarray(samples, dtype=np.int16)
    if raw_arr.ndim >= 2 and raw_arr.shape[1] > 1:
        raw_arr = stereo_to_mono_best_channel(raw_arr)
    audio_mod = _load_native_audio_dsp()
    if audio_mod is not None and out_len <= 1_000_000:
        if not raw_arr.flags["C_CONTIGUOUS"]:
            raw_arr = np.ascontiguousarray(raw_arr)
        raw_bytes = audio_mod.resample_mono_i16(raw_arr, int(src_rate), int(dst_rate), int(out_len))
        return np.frombuffer(raw_bytes, dtype=np.int16).copy()
    if raw_arr.ndim >= 2:
        raw_arr = raw_arr[:, 0]
    arr = raw_arr.reshape(-1)
    if src_rate == dst_rate and arr.size == out_len:
        return arr.copy()
    if arr.size == 0:
        return np.zeros(out_len, dtype=np.int16)
    if arr.size == 1:
        return np.full(out_len, int(arr[0]), dtype=np.int16)
    src_idx = np.linspace(0.0, float(arr.size - 1), num=out_len, dtype=np.float32)
    base_idx = np.arange(arr.size, dtype=np.float32)
    interp_f32 = np.interp(src_idx, base_idx, arr.astype(np.float32))
    return cast(np.ndarray, np.clip(np.round(interp_f32), -32768, 32767).astype(np.int16))


def _pick_wasapi_default_input() -> tuple[int, str, float] | None:
    """Return `(device_idx, name, default_sr)` for Windows WASAPI shared-mode input if available."""
    query_apis = getattr(sd, "query_hostapis", None)
    if not callable(query_apis):
        return None
    try:
        hostapis = query_apis()
    except Exception:
        return None
    for api in hostapis or ():
        if not isinstance(api, dict):
            continue
        if "wasapi" not in str(api.get("name") or "").lower():
            continue
        raw_idx = api.get("default_input_device")
        if raw_idx is None:
            continue
        try:
            dev_idx = int(raw_idx)
        except (TypeError, ValueError):
            continue
        if dev_idx < 0:
            continue
        try:
            info = sd.query_devices(dev_idx, kind="input")
        except Exception as exc:
            logger.debug("clap_vad.wasapi_query_skipped dev=%s err=%s", dev_idx, exc)
            continue
        if isinstance(info, dict):
            reported_idx = info.get("index")
            if reported_idx is not None and int(reported_idx) != dev_idx:
                continue
            return (
                dev_idx,
                str(info.get("name") or f"wasapi-{dev_idx}"),
                float(info.get("default_samplerate") or 48_000.0),
            )
    return None


def _probe_device_settings(
    resolved_device: int | str | None,
    default_sr: float,
    target_rate: int,
) -> tuple[int, int] | None:
    candidates: list[int] = []
    for sr in (round(default_sr), 48_000, 44_100, target_rate, 16_000):
        if sr > 0 and sr not in candidates:
            candidates.append(sr)
    check_fn = getattr(sd, "check_input_settings", None)
    if not callable(check_fn):
        return (candidates[0] if candidates else target_rate), 1
    for ch in (1, 2):
        for sr in candidates:
            try:
                if resolved_device is not None:
                    check_fn(
                        device=resolved_device,
                        samplerate=sr,
                        channels=ch,
                        dtype="int16",
                    )
                else:
                    check_fn(samplerate=sr, channels=ch, dtype="int16")
                return sr, ch
            except Exception as exc:
                logger.debug(
                    "clap_vad.sample_rate_probe_failed sr=%s ch=%s err=%s",
                    sr,
                    ch,
                    exc,
                )
    return None


def select_input_stream_params_ex(
    target_rate: int = SAMPLE_RATE,
    device: int | str | None = None,
) -> tuple[int, int | str | None, str, float, int]:
    """Select an active input device, sample rate, and channel count (1 -> 2 fallback)."""
    dev_name = "default"
    default_sr = float(target_rate)
    resolved_device: int | str | None = device

    if device is None:
        wasapi = _pick_wasapi_default_input()
        if wasapi is not None and not _is_loopback_or_stereo_mix(wasapi[1]):
            w_idx, w_name, w_sr = wasapi
            probed = _probe_device_settings(w_idx, w_sr, target_rate)
            if probed is not None:
                return probed[0], w_idx, w_name, w_sr, probed[1]

    try:
        info = sd.query_devices(device, kind="input")
        if isinstance(info, dict):
            cand_name = str(info.get("name") or "default")
            if device is None and _is_loopback_or_stereo_mix(cand_name):
                raise RuntimeError(f"Skipping loopback/stereo-mix input '{cand_name}'.")
            dev_name = cand_name
            default_sr = float(info.get("default_samplerate") or target_rate)
            if resolved_device is None and "index" in info:
                resolved_device = int(info["index"])
        elif device is None:
            raise RuntimeError("Default input device query did not return a device dict.")
    except Exception as exc:
        if device is not None:
            raise AudioDeviceUnavailableError(
                f"Configured input device '{device}' unavailable: {exc}"
            ) from exc
        try:
            all_devs = sd.query_devices()
            fallback_loopback: tuple[int, str, float] | None = None
            for idx, dev in enumerate(all_devs):
                if isinstance(dev, dict) and int(dev.get("max_input_channels") or 0) > 0:
                    cand_name = str(dev.get("name") or f"device-{idx}")
                    cand_sr = float(dev.get("default_samplerate") or target_rate)
                    if _is_loopback_or_stereo_mix(cand_name):
                        if fallback_loopback is None:
                            fallback_loopback = (idx, cand_name, cand_sr)
                        continue
                    resolved_device = idx
                    dev_name = cand_name
                    default_sr = cand_sr
                    break
            if resolved_device is None and fallback_loopback is not None:
                resolved_device, dev_name, default_sr = fallback_loopback
        except Exception as list_exc:
            logger.debug("clap_vad.query_devices_note err=%s", list_exc)

    probed = _probe_device_settings(resolved_device, default_sr, target_rate)
    if probed is not None:
        return probed[0], resolved_device, dev_name, default_sr, probed[1]

    fallback_sr = round(default_sr) if default_sr > 0 else target_rate
    return fallback_sr, resolved_device, dev_name, default_sr, 1


def select_input_stream_params(
    target_rate: int = SAMPLE_RATE,
    device: int | str | None = None,
) -> tuple[int, int | str | None, str, float]:
    """Select an active input device and supported capture sample rate."""
    sr, resolved_device, dev_name, default_sr, _ch = select_input_stream_params_ex(
        target_rate=target_rate,
        device=device,
    )
    return sr, resolved_device, dev_name, default_sr


def iter_microphone_blocks(
    *,
    sample_rate: int = SAMPLE_RATE,
    block_samples: int = BLOCK_SAMPLES,
    max_seconds: float | None = 30.0,
    max_reconnects: int = 3,
    reconnect_delay_s: float = 0.5,
    device: int | str | None = None,
    stop_event: threading.Event | None = None,
    on_stream_open: Callable[[Any], None] | None = None,
) -> Iterator[np.ndarray]:
    """Yield mono `int16` 16 kHz blocks from mic with sample-rate & stereo fallback."""
    max_blocks = (
        max(1, round(max_seconds * sample_rate / block_samples))
        if max_seconds is not None
        else None
    )
    emitted = 0
    reconnects = 0
    while (max_blocks is None or emitted < max_blocks) and not (
        stop_event is not None and stop_event.is_set()
    ):
        try:
            native_rate, selected_dev, _dev_name, _def_sr, channels = select_input_stream_params_ex(
                sample_rate, device=device
            )
            native_block = max(1, round(block_samples * native_rate / sample_rate))
            stream_kwargs: dict[str, Any] = {
                "samplerate": native_rate,
                "channels": channels,
                "dtype": "int16",
                "blocksize": native_block,
            }
            if selected_dev is not None:
                stream_kwargs["device"] = selected_dev

            try:
                with sd.InputStream(**stream_kwargs) as stream:
                    if on_stream_open is not None:
                        on_stream_open(stream)
                    reconnects = 0
                    while (max_blocks is None or emitted < max_blocks) and not (
                        stop_event is not None and stop_event.is_set()
                    ):
                        frames, overflowed = stream.read(native_block)
                        if overflowed:
                            logger.debug("clap_vad.input_overflow")
                        emitted += 1
                        yield _resample_mono_int16(
                            frames,
                            src_rate=native_rate,
                            dst_rate=sample_rate,
                            out_len=block_samples,
                        )
            finally:
                if on_stream_open is not None:
                    on_stream_open(None)
        except Exception as exc:
            if stop_event is not None and stop_event.is_set():
                break
            reconnects += 1
            if reconnects > max_reconnects:
                raise AudioDeviceUnavailableError(f"Microphone stream failed: {exc}") from exc
            logger.warning(
                "clap_vad.mic_reconnect attempt=%d/%d err=%s",
                reconnects,
                max_reconnects,
                exc,
            )
            if reconnect_delay_s > 0:
                if stop_event is not None:
                    stop_event.wait(reconnect_delay_s)
                else:
                    time.sleep(reconnect_delay_s)


def run_mic_diagnostic(
    *,
    duration_s: float = 15.0,
    device: int | str | None = None,
    peak_min: float | None = None,
    rms_ratio: float | None = None,
    max_duration_ms: float | None = None,
    min_gap_ms: float | None = None,
    max_gap_ms: float | None = None,
    cooldown_s: float | None = None,
) -> int:
    """Print active input device, live RMS/peak meter, and clap detections for `duration_s`."""
    try:
        native_rate, selected_dev, dev_name, def_sr, _channels = select_input_stream_params_ex(
            SAMPLE_RATE, device=device
        )
    except AudioDeviceUnavailableError as exc:
        logger.warning("clap_vad.mic_test_device_unavailable err=%s", exc)
        print(f"[sushi mic-test] No active microphone available: {exc}")
        return 1
    detector = DoubleClapDetector(
        peak_min=peak_min if peak_min is not None else CLAP_PEAK_MIN,
        rms_ratio=rms_ratio if rms_ratio is not None else CLAP_RMS_RATIO,
        max_duration_ms=max_duration_ms if max_duration_ms is not None else CLAP_MAX_DURATION_MS,
        min_gap_ms=min_gap_ms if min_gap_ms is not None else CLAP_MIN_GAP_MS,
        max_gap_ms=max_gap_ms if max_gap_ms is not None else CLAP_MAX_GAP_MS,
        cooldown_s=cooldown_s if cooldown_s is not None else CLAP_COOLDOWN_S,
    )
    print(
        f"[sushi mic-test] device='{dev_name}' (default_sr={def_sr:.0f} Hz, "
        f"capture_sr={native_rate} Hz -> {SAMPLE_RATE} Hz, "
        f"peak_min={detector._peak_min:.2f}, rms_ratio={detector._rms_ratio:.1f}x, "
        f"gap={detector._min_gap_ms:.0f}-{detector._max_gap_ms:.0f} ms)"
    )
    print(f"[sushi mic-test] Listening for {duration_s:.1f}s — clap twice to test wake...")

    candidates = 0
    wakes = 0
    rejected_too_long = 0
    rejected_non_broadband = 0
    max_peak_seen = 0.0
    max_snr_seen = 0.0
    blocks_per_report = max(1, round(0.5 * SAMPLE_RATE / BLOCK_SAMPLES))
    window_peaks: list[float] = []
    window_rms: list[float] = []
    noise_floors: list[float] = []
    candidate_peaks: list[float] = []

    try:
        for idx, blk in enumerate(
            iter_microphone_blocks(max_seconds=duration_s, device=selected_dev),
            start=1,
        ):
            tel = detector.process_block_with_telemetry(blk)
            max_peak_seen = max(max_peak_seen, tel.peak)
            max_snr_seen = max(max_snr_seen, tel.snr_ratio)
            window_peaks.append(tel.peak)
            window_rms.append(tel.rms)
            noise_floors.append(tel.noise_floor)
            if tel.rejection_reason == "too_long":
                rejected_too_long += 1
            elif tel.rejection_reason == "non_broadband":
                rejected_non_broadband += 1

            if tel.candidate:
                candidates += 1
                candidate_peaks.append(tel.peak)
                print(
                    f"  [CLAP_CANDIDATE #{candidates}] peak={tel.peak:.4f} "
                    f"rms={tel.rms:.4f} noise={tel.noise_floor:.4f} snr={tel.snr_ratio:.1f}x"
                )
            if tel.wake_event is not None:
                wakes += 1
                ev = tel.wake_event
                print(
                    f"  [DOUBLE_CLAP_WAKE #{wakes}] first_peak={ev.first_peak:.4f} "
                    f"second_peak={ev.second_peak:.4f} gap={ev.gap_ms:.0f}ms"
                )
            if idx % blocks_per_report == 0:
                avg_rms = sum(window_rms) / len(window_rms)
                win_peak = max(window_peaks)
                print(
                    f"  [meter] rms={avg_rms:.4f} peak={win_peak:.4f} "
                    f"noise_floor={tel.noise_floor:.4f} snr={win_peak / tel.noise_floor:.1f}x"
                )
                window_peaks.clear()
                window_rms.clear()
    except AudioDeviceUnavailableError as exc:
        print(f"[sushi mic-test] ERROR: {exc}")
        return 1

    ambient_floor = max(float(np.median(noise_floors)) if noise_floors else 1e-4, 1e-4)
    if candidate_peaks:
        rec_peak_min = max(
            CLAP_DIAGNOSTIC_PEAK_FLOOR,
            min(0.5, round(0.55 * min(candidate_peaks), 3)),
        )
        rec_rms_ratio = max(
            5.0,
            min(14.0, round((rec_peak_min / ambient_floor) * 0.7, 1)),
        )
    elif (
        rejected_too_long > 0 or rejected_non_broadband > 0
    ) and max_peak_seen >= detector._peak_min:
        peak_cap = max(CLAP_DIAGNOSTIC_PEAK_FLOOR, detector._peak_min)
        rec_peak_min = max(
            CLAP_DIAGNOSTIC_PEAK_FLOOR,
            min(peak_cap, round(0.55 * max_peak_seen, 3)),
        )
        rec_rms_ratio = max(3.5, min(detector._rms_ratio, 8.0))
    else:
        rec_peak_min = max(
            CLAP_DIAGNOSTIC_PEAK_FLOOR,
            min(0.5, round(max(ambient_floor * 6.0, max_peak_seen * 0.6, CLAP_PEAK_MIN), 3)),
        )
        rec_rms_ratio = max(
            5.0,
            min(14.0, round((rec_peak_min / ambient_floor) * 0.7, 1)),
        )
    print(
        f"[sushi mic-test] Done: ambient_noise_floor={ambient_floor:.4f}, "
        f"max_peak={max_peak_seen:.4f}, max_snr={max_snr_seen:.1f}x, "
        f"clap_candidates={candidates}, double_clap_wakes={wakes}"
    )
    if rejected_too_long > 0 and candidates == 0:
        print(
            f"[sushi mic-test] Hint: {rejected_too_long} impulse(s) cleared peak/SNR "
            f"but exceeded max_duration_ms={detector._max_duration_ms:.0f}ms."
        )
    if rejected_non_broadband > 0 and candidates == 0:
        print(
            f"[sushi mic-test] Hint: {rejected_non_broadband} impulse(s) cleared peak/SNR "
            "but were rejected as narrowband/tonal."
        )
    print("[sushi mic-test] Recommended .env values:")
    print(f"  SUSHI_CLAP_PEAK_MIN={rec_peak_min:.3f}")
    print(f"  SUSHI_CLAP_RMS_RATIO={rec_rms_ratio:.1f}")
    return 0


def summarize_probe_blocks(
    blocks: Iterable[np.ndarray],
    *,
    device_name: str,
    native_rate: int,
    channels: int,
    peak_min: float | None = None,
    rms_ratio: float | None = None,
    source: str = "direct_input",
) -> dict[str, Any]:
    """Summarize RMS, peak, noise floor, and clap telemetry from captured PCM blocks."""
    eff_peak = peak_min if peak_min is not None else CLAP_PEAK_MIN
    eff_ratio = rms_ratio if rms_ratio is not None else CLAP_RMS_RATIO
    detector = DoubleClapDetector(peak_min=eff_peak, rms_ratio=eff_ratio)
    peaks: list[float] = []
    rms_vals: list[float] = []
    floors: list[float] = []
    candidates = 0
    wakes = 0
    for blk in blocks:
        tel = detector.process_block_with_telemetry(blk)
        peaks.append(tel.peak)
        rms_vals.append(tel.rms)
        floors.append(tel.noise_floor)
        if tel.candidate:
            candidates += 1
        if tel.wake_event is not None:
            wakes += 1

    max_peak = max(peaks) if peaks else 0.0
    avg_rms = (sum(rms_vals) / len(rms_vals)) if rms_vals else 0.0
    floor = max(float(np.median(floors)) if floors else 1e-4, 1e-4)
    snr = round(max_peak / floor, 2)
    return {
        "ok": True,
        "source": source,
        "device_name": device_name,
        "native_rate": native_rate,
        "channels": channels,
        "rms": round(avg_rms, 5),
        "peak": round(max_peak, 5),
        "noise_floor": round(floor, 5),
        "snr_ratio": snr,
        "clap_candidates": candidates,
        "double_clap_wakes": wakes,
        "clap_peak_min": eff_peak,
        "clap_rms_ratio": eff_ratio,
        "recommended_peak_min": eff_peak,
        "recommended_rms_ratio": eff_ratio,
    }


def run_mic_probe(
    *,
    duration_s: float = 0.75,
    device: int | str | None = None,
    peak_min: float | None = None,
    rms_ratio: float | None = None,
) -> dict[str, Any]:
    """Run a quick non-interactive microphone probe returning live device & RMS/SNR JSON."""
    eff_peak = peak_min if peak_min is not None else CLAP_PEAK_MIN
    eff_ratio = rms_ratio if rms_ratio is not None else CLAP_RMS_RATIO
    try:
        native_rate, selected_dev, dev_name, _def_sr, channels = select_input_stream_params_ex(
            SAMPLE_RATE, device=device
        )
    except AudioDeviceUnavailableError as exc:
        return {
            "ok": False,
            "error": str(exc),
            "device_name": "unavailable",
            "native_rate": 0,
            "channels": 0,
            "rms": 0.0,
            "peak": 0.0,
            "noise_floor": 1e-4,
            "snr_ratio": 0.0,
            "clap_peak_min": eff_peak,
            "clap_rms_ratio": eff_ratio,
            "recommended_peak_min": eff_peak,
            "recommended_rms_ratio": eff_ratio,
        }

    try:
        blocks = list(
            iter_microphone_blocks(
                max_seconds=max(0.15, float(duration_s)),
                device=selected_dev,
                max_reconnects=0,
            )
        )
    except AudioDeviceUnavailableError as exc:
        return {
            "ok": False,
            "error": str(exc),
            "device_name": dev_name,
            "native_rate": native_rate,
            "channels": channels,
            "rms": 0.0,
            "peak": 0.0,
            "noise_floor": 1e-4,
            "snr_ratio": 0.0,
            "clap_peak_min": eff_peak,
            "clap_rms_ratio": eff_ratio,
            "recommended_peak_min": eff_peak,
            "recommended_rms_ratio": eff_ratio,
        }

    return summarize_probe_blocks(
        blocks,
        device_name=dev_name,
        native_rate=native_rate,
        channels=channels,
        peak_min=eff_peak,
        rms_ratio=eff_ratio,
        source="direct_input",
    )


_ORIG_RUN_MIC_PROBE = run_mic_probe


class VoiceWakeWorker:
    """Background Double-Clap + Silero VAD + WakeWord listener with clean thread shutdown."""

    def __init__(
        self,
        *,
        bridge: WisprBridge,
        model_path: Path | str = DEFAULT_SILERO_MODEL_PATH,
        detector_factory: Callable[[], DoubleClapDetector] | None = None,
        vad_factory: Callable[[], SileroVadGate] | None = None,
        wake_engine: WakeWordEngineProtocol | None = None,
        audio_bus: AudioBus | None = None,
        device: int | str | None = None,
        on_wake: Callable[[WakeEvent], None] | None = None,
        on_wake_word: Callable[[WakeDetection], None] | None = None,
        mic_reprobe_base_s: float = 1.0,
        mic_reprobe_max_s: float = 15.0,
    ) -> None:
        self._bridge = bridge
        self._model_path = Path(model_path)
        self._detector_factory = detector_factory or DoubleClapDetector
        self._vad_factory = vad_factory or (
            lambda: SileroVadGate(model_path=self._model_path)
        )
        self._wake_engine = wake_engine
        self._audio_bus = audio_bus
        self._device = device
        self._on_wake = on_wake
        self._on_wake_word = on_wake_word
        self._mic_reprobe_base_s = max(0.0, float(mic_reprobe_base_s))
        self._mic_reprobe_max_s = max(self._mic_reprobe_base_s, float(mic_reprobe_max_s))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._dispatch_tasks: set[asyncio.Task[None]] = set()
        self._dispatch_active = threading.Event()
        self._empty_noop_cooldown_until = 0.0
        self._stream_lock = threading.Lock()
        self._active_stream: Any = None

    def _set_active_stream(self, stream: Any) -> None:
        with self._stream_lock:
            self._active_stream = stream
        if self._audio_bus is not None:
            if stream is not None:
                self._audio_bus.notify_capture_acquired()
            else:
                self._audio_bus.notify_capture_released()

    def abort_active_stream(self) -> None:
        """Abort the active `sd.InputStream` so a mic lease can take over cleanly."""
        with self._stream_lock:
            stream = self._active_stream
        if stream is not None:
            abort_fn = getattr(stream, "abort", None)
            stop_fn = getattr(stream, "stop", None)
            if callable(abort_fn):
                with contextlib.suppress(Exception):
                    abort_fn()
            elif callable(stop_fn):
                with contextlib.suppress(Exception):
                    stop_fn()

    @property
    def is_running(self) -> bool:
        """Return True while the background microphone capture thread is alive."""
        return self._thread is not None and self._thread.is_alive()

    def _schedule_route(self, wav_bytes: bytes | None) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        if self._dispatch_active.is_set() or time.monotonic() < self._empty_noop_cooldown_until:
            logger.debug("voice_wake.dispatch_skipped_active")
            return
        self._dispatch_active.set()

        async def _dispatch() -> None:
            from sushi.voice.wispr_bridge import EmptyDictationError

            bus = self._audio_bus
            collected: list[np.ndarray] = []
            block_rms_values: list[float] = []
            speech_blocks = 0
            rec_task: asyncio.Task[None] | None = None

            if wav_bytes is None and bus is not None:

                async def _record_fallback() -> None:
                    nonlocal speech_blocks
                    async for pcm_bytes in bus.subscribe_mic("wispr_fallback"):
                        arr = np.frombuffer(pcm_bytes, dtype=np.int16)
                        if arr.size:
                            f32 = _to_float32(arr)
                            rms = float(np.sqrt(np.mean(f32 * f32)))
                            collected.append(arr)
                            block_rms_values.append(rms)
                            if rms >= 0.003:
                                speech_blocks += 1
                        if len(collected) >= 625:
                            break

                rec_task = asyncio.create_task(_record_fallback(), name="sushi-wispr-fallback-rec")
                await asyncio.sleep(0)

            async def _collect_fallback_wav() -> bytes | None:
                if rec_task is None:
                    return None
                await asyncio.sleep(0.02)
                if not rec_task.done():
                    rec_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await rec_task
                if not collected:
                    return None
                vad_gate: SileroVadGate | None = None
                with contextlib.suppress(AudioDeviceUnavailableError):
                    vad_gate = self._vad_factory()
                if vad_gate is not None:
                    return vad_gate.capture_speech(
                        collected, max_wait_s=VAD_MAX_SPEECH_S
                    )
                if speech_blocks < 4:
                    return None
                active_indices = [i for i, r in enumerate(block_rms_values) if r >= 0.002]
                if not active_indices:
                    return None
                start_idx = max(0, active_indices[0] - 2)
                end_idx = min(len(collected), active_indices[-1] + 3)
                return pcm_to_wav_bytes(
                    np.concatenate(collected[start_idx:end_idx]), sample_rate=SAMPLE_RATE
                )

            try:
                if rec_task is not None:
                    res = await self._bridge.capture_and_route(
                        wav_bytes=wav_bytes, wav_supplier=_collect_fallback_wav
                    )
                else:
                    res = await self._bridge.capture_and_route(wav_bytes=wav_bytes)
                if res.silent_noop or not res.text.strip():
                    self._empty_noop_cooldown_until = time.monotonic() + 0.8
                    logger.info(
                        "voice_wake.dictation_empty_or_cancelled backend=%s",
                        res.backend,
                    )
                else:
                    logger.info(
                        "voice_wake.dispatched backend=%s text=%r",
                        res.backend,
                        res.text[:80],
                    )
            except EmptyDictationError as exc:
                self._empty_noop_cooldown_until = time.monotonic() + 0.8
                logger.info("voice_wake.dictation_empty_or_cancelled err=%s", exc)
            except Exception as exc:
                logger.warning("voice_wake.dispatch_failed err=%s", exc)
            finally:
                if rec_task is not None and not rec_task.done():
                    rec_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await rec_task
                self._dispatch_active.clear()

        def _spawn() -> None:
            if self._stop_event.is_set():
                self._dispatch_active.clear()
                return
            task = loop.create_task(_dispatch(), name="sushi-voice-dispatch")
            self._dispatch_tasks.add(task)
            task.add_done_callback(self._dispatch_tasks.discard)

        try:
            loop.call_soon_threadsafe(_spawn)
        except RuntimeError:
            self._dispatch_active.clear()

    def _wait_retry_backoff(self, attempt: int) -> tuple[float, int]:
        delay = min(
            self._mic_reprobe_max_s,
            self._mic_reprobe_base_s * (2**attempt),
        )
        next_attempt = min(attempt + 1, 10)
        return delay, next_attempt

    def _run_thread(self) -> None:
        detector = self._detector_factory()
        vad: SileroVadGate | None = None
        reprobe_attempt = 0
        if self._audio_bus is not None:
            self._audio_bus.set_external_capture_active(True)
            self._audio_bus.register_capture_pauser(self.abort_active_stream)
        try:
            while not self._stop_event.is_set():
                if self._audio_bus is not None and self._audio_bus.is_mic_leased:
                    reprobe_attempt = 0
                    if not self._audio_bus.wait_while_mic_leased(self._stop_event):
                        break
                    continue
                try:
                    blocks = iter_microphone_blocks(
                        max_seconds=None,
                        device=self._device,
                        stop_event=self._stop_event,
                        on_stream_open=self._set_active_stream,
                    )
                    for blk in blocks:
                        if self._stop_event.is_set():
                            break
                        if self._audio_bus is not None and self._audio_bus.is_mic_leased:
                            break
                        reprobe_attempt = 0
                        if self._audio_bus is not None:
                            self._audio_bus.process_input_block(blk)
                            mode_val = getattr(self._audio_bus.mode, "value", "passive_wake")
                            if mode_val != "passive_wake":
                                continue
                        ev = detector.process_block(blk)
                        wake_word_hit = False
                        if (
                            ev is None
                            and self._audio_bus is None
                            and self._wake_engine is not None
                            and self._wake_engine.is_model_loaded
                        ):
                            blk_f32 = _to_float32(blk)
                            rms = (
                                float(np.sqrt(np.mean(blk_f32 * blk_f32)))
                                if blk_f32.size
                                else 0.0
                            )
                            if rms >= 0.003:
                                if vad is None:
                                    with contextlib.suppress(AudioDeviceUnavailableError):
                                        vad = self._vad_factory()
                                if vad is None or vad.step_prob(blk) >= vad._threshold:
                                    det = self._wake_engine.process_speech_pcm(
                                        _to_int16(blk).tobytes()
                                    )
                                    if det is not None:
                                        wake_word_hit = True
                                        if self._on_wake_word is not None:
                                            self._on_wake_word(det)
                        if ev is None and not wake_word_hit:
                            continue
                        if self._dispatch_active.is_set():
                            logger.debug("voice_wake.dispatch_skipped_active")
                            continue
                        if ev is not None:
                            logger.info(
                                "voice_wake.double_clap gap_ms=%.1f p1=%.3f p2=%.3f",
                                ev.gap_ms,
                                ev.first_peak,
                                ev.second_peak,
                            )
                            if self._on_wake is not None:
                                self._on_wake(ev)

                        backend = self._bridge._config.voice_backend.strip().lower()
                        needs_vad = backend == "groq" or (
                            backend == "wispr" and not self._bridge._is_wispr_running()
                        )
                        wav_bytes: bytes | None = None
                        if needs_vad:
                            if vad is None:
                                try:
                                    vad = self._vad_factory()
                                except AudioDeviceUnavailableError as exc:
                                    logger.warning("voice_wake.vad_unavailable err=%s", exc)
                                    continue
                            wav_bytes = vad.capture_speech(blocks)
                            if wav_bytes is None:
                                continue
                        self._schedule_route(wav_bytes)
                except AudioDeviceUnavailableError as exc:
                    if self._stop_event.is_set():
                        break
                    if self._audio_bus is not None and self._audio_bus.is_mic_leased:
                        reprobe_attempt = 0
                        continue
                    delay, reprobe_attempt = self._wait_retry_backoff(reprobe_attempt)
                    if reprobe_attempt == 1:
                        logger.warning(
                            "voice_wake.mic_unavailable_reprobing delay_s=%.2f err=%s",
                            delay,
                            exc,
                        )
                    else:
                        logger.debug(
                            "voice_wake.mic_reprobe attempt=%d delay_s=%.2f",
                            reprobe_attempt,
                            delay,
                        )
                    if delay > 0:
                        self._stop_event.wait(delay)
                except Exception:
                    if self._stop_event.is_set():
                        break
                    if self._audio_bus is not None and self._audio_bus.is_mic_leased:
                        reprobe_attempt = 0
                        continue
                    delay, reprobe_attempt = self._wait_retry_backoff(reprobe_attempt)
                    logger.exception("voice_wake.loop_error_retrying delay_s=%.2f", delay)
                    if delay > 0:
                        self._stop_event.wait(delay)
        finally:
            if self._audio_bus is not None:
                self._audio_bus.unregister_capture_pauser(self.abort_active_stream)
                self._audio_bus.notify_capture_released()
                self._audio_bus.set_external_capture_active(False)

    def start(self) -> None:
        """Start the background audio wake listener thread."""
        if self.is_running:
            return
        self._loop = asyncio.get_running_loop()
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_thread,
            name="sushi-voice-wake",
            daemon=True,
        )
        self._thread.start()

    async def stop(self) -> None:
        """Signal the mic loop to stop, abort active stream, join thread, and cancel dispatches."""
        self._stop_event.set()
        with self._stream_lock:
            stream = self._active_stream
        if stream is not None:
            # Only abort/stop to unblock `stream.read()`; let `with sd.InputStream(...)`
            # on the capture thread call `close()` once so PortAudio never double-closes.
            abort_fn = getattr(stream, "abort", None)
            stop_fn = getattr(stream, "stop", None)
            if callable(abort_fn):
                with contextlib.suppress(Exception):
                    abort_fn()
            elif callable(stop_fn):
                with contextlib.suppress(Exception):
                    stop_fn()
        thread = self._thread
        if thread is not None:
            await asyncio.to_thread(thread.join, 2.0)
            self._thread = None
        for task in list(self._dispatch_tasks):
            task.cancel()
        for task in list(self._dispatch_tasks):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._dispatch_tasks.clear()
