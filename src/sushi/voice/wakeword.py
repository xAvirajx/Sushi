"""Zero-sklearn 3-stage ONNX 'Hey Sushi' wake-word runner (melspectrogram -> embedding -> cls)."""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

import numpy as np

from sushi.presence.dpi_and_dll import register_ort_dll_directories, validate_ort_dll_path
from sushi.voice.speaker_profile import SpeakerCheckResult, SpeakerProfileVerifier

logger = logging.getLogger(__name__)

WAKE_SAMPLE_RATE = 16_000
WAKE_FRAME_SAMPLES = 1280  # 80 ms at 16 kHz
DEFAULT_MELSPEC_MODEL_PATH = Path("data/models/melspectrogram.onnx")
DEFAULT_EMBEDDING_MODEL_PATH = Path("data/models/embedding_model.onnx")
DEFAULT_HEY_SUSHI_MODEL_PATH = Path("data/models/hey_sushi.onnx")


class OrtSessionProtocol(Protocol):
    """Minimal ONNX Runtime session protocol."""

    def run(self, output_names: Any, input_feed: dict[str, Any]) -> list[Any]: ...


class WakeWordEngineProtocol(Protocol):
    """Public protocol for pluggable ONNX wake-word inference."""

    @property
    def is_model_loaded(self) -> bool: ...

    def process_speech_pcm(self, pcm_int16: bytes) -> WakeDetection | None: ...


@dataclass(frozen=True, slots=True)
class WakeDetection:
    """Wake-word trigger emitted when confidence crosses threshold outside cooldown."""

    keyword: str
    confidence: float
    timestamp_s: float


def _create_low_mem_ort_session(
    model_path: Path, *, ort_module: Any | None = None
) -> OrtSessionProtocol:
    if ort_module is None:
        register_ort_dll_directories()
        import onnxruntime as ort

        validate_ort_dll_path()
    else:
        ort = ort_module
    opts_cls = getattr(ort, "SessionOptions", None)
    kwargs: dict[str, Any] = {"providers": ["CPUExecutionProvider"]}
    if callable(opts_cls):
        opts = opts_cls()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        opts.enable_cpu_mem_arena = False
        kwargs["sess_options"] = opts
    return cast(
        OrtSessionProtocol,
        ort.InferenceSession(
            str(model_path),
            **kwargs,
        ),
    )


def _first_input_name(session: OrtSessionProtocol, fallback: str) -> str:
    get_inputs = getattr(session, "get_inputs", None)
    if callable(get_inputs):
        inputs = get_inputs()
        if inputs:
            name = getattr(inputs[0], "name", None)
            if isinstance(name, str) and name:
                return name
    return fallback


class WakeWordEngine:
    """Pure-NumPy + onnxruntime 3-stage openWakeWord-compatible 'Hey Sushi' engine."""

    def __init__(
        self,
        *,
        model_path: Path | str = DEFAULT_HEY_SUSHI_MODEL_PATH,
        melspec_path: Path | str = DEFAULT_MELSPEC_MODEL_PATH,
        embedding_path: Path | str = DEFAULT_EMBEDDING_MODEL_PATH,
        keyword: str = "hey_sushi",
        threshold: float = 0.5,
        cooldown_s: float = 2.0,
        melspec_session: OrtSessionProtocol | None = None,
        embedding_session: OrtSessionProtocol | None = None,
        classifier_session: OrtSessionProtocol | None = None,
        ort_module: Any | None = None,
        speaker_verifier: SpeakerProfileVerifier | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._model_path = Path(model_path)
        self._melspec_path = Path(melspec_path)
        self._embedding_path = Path(embedding_path)
        self._keyword = keyword
        self._threshold = float(threshold)
        self._cooldown_s = float(cooldown_s)
        self._clock = clock or time.monotonic
        self._speaker_verifier = speaker_verifier
        self._last_speaker_check: SpeakerCheckResult | None = None
        self._recent_pcm_max_bytes = int(WAKE_SAMPLE_RATE * 2 * 1.2)
        self._recent_speech_pcm = bytearray()

        self._ort_module = ort_module
        self._melspec_sess = melspec_session
        self._embedding_sess = embedding_session
        self._classifier_sess = classifier_session
        self._melspec_in = "input"
        self._embedding_in = "input_1"
        self._classifier_in = "input"
        self._model_loaded = False
        self._pcm_buffer = bytearray()
        self._mel_history: deque[np.ndarray] = deque(maxlen=76)
        self._emb_history: deque[np.ndarray] = deque(maxlen=16)
        self._last_trigger_s: float | None = None

        self._load_sessions()

    def _cache_input_names(self) -> None:
        if self._melspec_sess is not None:
            self._melspec_in = _first_input_name(self._melspec_sess, "input")
        if self._embedding_sess is not None:
            self._embedding_in = _first_input_name(self._embedding_sess, "input_1")
        if self._classifier_sess is not None:
            self._classifier_in = _first_input_name(self._classifier_sess, "input")

    def _load_sessions(self) -> None:
        if self._classifier_sess is not None:
            self._cache_input_names()
            self._model_loaded = True
            return

        if not self._model_path.is_file():
            logger.warning(
                "wakeword.model_missing_degraded path=%s "
                "(optional custom model; double-clap wake remains active; "
                "train via docs/hey_sushi_wakeword_training.md)",
                self._model_path,
            )
            self._model_loaded = False
            return

        try:
            self._classifier_sess = _create_low_mem_ort_session(
                self._model_path, ort_module=self._ort_module
            )
            if self._melspec_sess is None and self._melspec_path.is_file():
                self._melspec_sess = _create_low_mem_ort_session(
                    self._melspec_path, ort_module=self._ort_module
                )
            if self._embedding_sess is None and self._embedding_path.is_file():
                self._embedding_sess = _create_low_mem_ort_session(
                    self._embedding_path, ort_module=self._ort_module
                )
            self._cache_input_names()
            self._model_loaded = True
        except Exception as exc:
            logger.warning("wakeword.load_failed_degraded err=%s", exc)
            self._model_loaded = False

    @property
    def is_model_loaded(self) -> bool:
        """True when ONNX wake-word model is ready for inference."""
        return self._model_loaded

    @property
    def last_speaker_check(self) -> SpeakerCheckResult | None:
        """Most recent speaker verification result, if speaker check ran."""
        return self._last_speaker_check

    def wakeword_status(self) -> dict[str, Any]:
        """Return structured wake-word model status with fallback & training guide path."""
        exists = self._model_path.is_file()
        if self._model_loaded:
            status = "loaded"
        elif not exists:
            status = "degraded_missing"
        else:
            status = "degraded_load_failed"
        payload: dict[str, Any] = {
            "loaded": self._model_loaded,
            "model_path": str(self._model_path),
            "exists": exists,
            "status": status,
            "fallback": "double_clap",
            "guide": "docs/hey_sushi_wakeword_training.md",
        }
        if self._speaker_verifier is not None:
            payload["speaker_check"] = self._speaker_verifier.status()
        return payload

    def reset(self) -> None:
        """Clear buffered PCM and feature windows."""
        self._pcm_buffer.clear()
        self._recent_speech_pcm.clear()
        self._mel_history.clear()
        self._emb_history.clear()

    def _infer_frame_score(self, frame_i16: np.ndarray) -> float:
        assert self._classifier_sess is not None
        pcm_f32 = frame_i16.astype(np.float32).reshape(1, -1)

        if self._melspec_sess is not None and self._embedding_sess is not None:
            mel_out = np.asarray(
                self._melspec_sess.run(None, {self._melspec_in: pcm_f32})[0],
                dtype=np.float32,
            )
            # openWakeWord transform: mel / 10 + 2
            mel_scaled = (mel_out / 10.0) + 2.0
            mel_2d = mel_scaled.reshape(-1, mel_scaled.shape[-1])
            for row in mel_2d:
                self._mel_history.append(row)
            mel_window = np.stack(list(self._mel_history), axis=0)
            if mel_window.shape[0] < 76:
                pad = np.zeros((76 - mel_window.shape[0], mel_window.shape[1]), dtype=np.float32)
                mel_window = np.concatenate([pad, mel_window], axis=0)
            emb_feed = mel_window[-76:].reshape(1, 76, mel_window.shape[1], 1)
            emb_out = np.asarray(
                self._embedding_sess.run(None, {self._embedding_in: emb_feed})[0],
                dtype=np.float32,
            ).reshape(-1)
            self._emb_history.append(emb_out)
            emb_window = np.stack(list(self._emb_history), axis=0)
            if emb_window.shape[0] < 16:
                pad_e = np.zeros((16 - emb_window.shape[0], emb_window.shape[1]), dtype=np.float32)
                emb_window = np.concatenate([pad_e, emb_window], axis=0)
            cls_feed_arr = emb_window[-16:].reshape(1, 16, emb_window.shape[1])
            score_out = self._classifier_sess.run(None, {self._classifier_in: cls_feed_arr})[0]
        else:
            score_out = self._classifier_sess.run(
                None, {self._classifier_in: pcm_f32 / 32768.0}
            )[0]

        return float(np.asarray(score_out, dtype=np.float32).reshape(-1)[0])

    def process_speech_pcm(self, pcm_int16: bytes) -> WakeDetection | None:
        """Process 16 kHz mono int16 speech bytes in 1280-sample (80 ms) frames."""
        if not self._model_loaded or not pcm_int16:
            return None
        self._pcm_buffer.extend(pcm_int16)
        frame_bytes = WAKE_FRAME_SAMPLES * 2
        latest_detection: WakeDetection | None = None
        while len(self._pcm_buffer) >= frame_bytes:
            chunk = bytes(self._pcm_buffer[:frame_bytes])
            del self._pcm_buffer[:frame_bytes]
            self._recent_speech_pcm.extend(chunk)
            if len(self._recent_speech_pcm) > self._recent_pcm_max_bytes:
                del self._recent_speech_pcm[
                    : len(self._recent_speech_pcm) - self._recent_pcm_max_bytes
                ]
            frame_arr = np.frombuffer(chunk, dtype=np.int16)
            score = self._infer_frame_score(frame_arr)
            if score >= self._threshold:
                now = self._clock()
                if self._last_trigger_s is None or (now - self._last_trigger_s) >= self._cooldown_s:
                    if (
                        self._speaker_verifier is not None
                        and self._speaker_verifier.is_enforced
                    ):
                        check = self._speaker_verifier.verify(bytes(self._recent_speech_pcm))
                        self._last_speaker_check = check
                        if not check.verified:
                            logger.info(
                                "wakeword.speaker_rejected score=%.3f threshold=%.3f reason=%s",
                                check.score,
                                check.threshold,
                                check.reason,
                            )
                            continue
                    self._last_trigger_s = now
                    latest_detection = WakeDetection(
                        keyword=self._keyword,
                        confidence=score,
                        timestamp_s=now,
                    )
        return latest_detection
