"""Optional local pure-NumPy speaker verification (no torch/sklearn, no raw audio stored)."""

from __future__ import annotations

import json
import logging
import math
import os
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

SPEAKER_SAMPLE_RATE = 16_000
EMBEDDING_DIM = 32
DEFAULT_SPEAKER_THRESHOLD = 0.80
MIN_SPEAKER_THRESHOLD = 0.50
MAX_SPEAKER_THRESHOLD = 0.99
MIN_SPEECH_BYTES = 1600 * 2  # >= 100 ms @ 16 kHz mono int16
MIN_SIGNAL_RMS = 0.005
MAX_PROFILE_FILE_BYTES = 64 * 1024
DEFAULT_SPEAKER_PROFILE_PATH = Path("data/voice/speaker_profile.json")


@dataclass(frozen=True, slots=True)
class SpeakerCheckResult:
    """Outcome of checking PCM speech against the local enrolled voiceprint."""

    verified: bool
    score: float
    threshold: float
    enabled: bool
    enrolled: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize for status/event payloads."""
        return {
            "verified": self.verified,
            "score": round(self.score, 4),
            "threshold": round(self.threshold, 4),
            "enabled": self.enabled,
            "enrolled": self.enrolled,
            "reason": self.reason,
        }


def _hz_to_mel(hz: float) -> float:
    return 2595.0 * math.log10(1.0 + hz / 700.0)


def _mel_to_hz(mel: float) -> float:
    return float(700.0 * (10.0 ** (mel / 2595.0) - 1.0))


def _build_mel_filterbank(
    num_bands: int = EMBEDDING_DIM,
    n_fft: int = 512,
    sample_rate: int = SPEAKER_SAMPLE_RATE,
) -> np.ndarray:
    """Create a deterministic triangular mel filterbank matrix `(num_bands, n_fft // 2 + 1)`."""
    n_bins = n_fft // 2 + 1
    mel_min = _hz_to_mel(80.0)
    mel_max = _hz_to_mel(min(7600.0, sample_rate / 2.0))
    mel_points = np.linspace(mel_min, mel_max, num_bands + 2)
    hz_points = np.array([_mel_to_hz(float(m)) for m in mel_points], dtype=np.float32)
    bin_points = np.floor((n_fft + 1) * hz_points / sample_rate).astype(int)
    bin_points = np.clip(bin_points, 0, n_bins - 1)

    bank = np.zeros((num_bands, n_bins), dtype=np.float32)
    for b in range(num_bands):
        left, center, right = int(bin_points[b]), int(bin_points[b + 1]), int(bin_points[b + 2])
        if center <= left:
            center = min(n_bins - 1, left + 1)
        if right <= center:
            right = min(n_bins - 1, center + 1)
        for k in range(left, center):
            bank[b, k] = (k - left) / max(1, center - left)
        for k in range(center, right + 1):
            bank[b, k] = (right - k) / max(1, right - center)
    return bank


_MEL_BANK = _build_mel_filterbank()
_HANN_512 = np.hanning(512).astype(np.float32)


def compute_speaker_embedding(
    pcm_int16: bytes,
    *,
    sample_rate: int = SPEAKER_SAMPLE_RATE,
) -> np.ndarray | None:
    """Compute a volume-invariant 32-dim L2-normalized log-mel spectral voiceprint.

    Returns `None` for silent, empty, or too-short audio. Pure NumPy, zero external models.
    """
    if not pcm_int16 or len(pcm_int16) < MIN_SPEECH_BYTES:
        return None
    aligned_len = len(pcm_int16) - (len(pcm_int16) % 2)
    if aligned_len < MIN_SPEECH_BYTES:
        return None
    arr = np.frombuffer(pcm_int16[:aligned_len], dtype=np.int16).astype(np.float32) / 32768.0
    if arr.size < 512:
        return None
    rms = float(np.sqrt(np.mean(arr * arr)))
    if not math.isfinite(rms) or rms < MIN_SIGNAL_RMS:
        return None

    # Pre-emphasis emphasizes vocal formant differences and suppresses low rumble
    emphasized = np.empty_like(arr)
    emphasized[0] = arr[0]
    emphasized[1:] = arr[1:] - 0.97 * arr[:-1]

    hop = 256
    frame_len = 512
    # Cap analyzed frames to keep latency < 5 ms even for long clips
    max_samples = sample_rate * 4
    if emphasized.size > max_samples:
        emphasized = emphasized[-max_samples:]

    frames: list[np.ndarray] = []
    for start in range(0, emphasized.size - frame_len + 1, hop):
        frame = emphasized[start : start + frame_len]
        frame_rms = float(np.sqrt(np.mean(frame * frame)))
        if frame_rms < MIN_SIGNAL_RMS * 0.5:
            continue
        windowed = frame * _HANN_512
        spec = np.fft.rfft(windowed, n=frame_len)
        power = (spec.real * spec.real + spec.imag * spec.imag).astype(np.float32)
        mel_energies = _MEL_BANK @ power
        log_mel = np.log(np.maximum(mel_energies, 1e-8))
        # Per-frame mean-variance standardization gives strong gain & channel invariance
        mean_val = float(np.mean(log_mel))
        std_val = float(np.std(log_mel))
        if std_val > 1e-5:
            frames.append((log_mel - mean_val) / std_val)

    if not frames:
        return None

    vec = np.mean(np.stack(frames, axis=0), axis=0).astype(np.float32)
    norm = float(np.linalg.norm(vec))
    if not math.isfinite(norm) or norm < 1e-6:
        return None
    out: np.ndarray = vec / norm
    if not np.all(np.isfinite(out)):
        return None
    return out


class SpeakerProfileVerifier:
    """Thread-safe local speaker voiceprint store and cosine-similarity verifier."""

    def __init__(
        self,
        *,
        profile_path: Path | str = DEFAULT_SPEAKER_PROFILE_PATH,
        threshold: float = DEFAULT_SPEAKER_THRESHOLD,
        enabled: bool | None = None,
    ) -> None:
        self._path = Path(profile_path)
        self._lock = threading.RLock()
        self._threshold = self._clamp_threshold(threshold)
        self._enabled = False
        self._label = "owner"
        self._embedding: np.ndarray | None = None
        self._updated_at = ""
        self._load()
        if enabled is not None:
            self._enabled = bool(enabled)

    @staticmethod
    def _clamp_threshold(value: float) -> float:
        if not math.isfinite(value):
            return DEFAULT_SPEAKER_THRESHOLD
        return max(MIN_SPEAKER_THRESHOLD, min(MAX_SPEAKER_THRESHOLD, float(value)))

    def _load(self) -> None:
        if not self._path.is_file():
            return
        try:
            if self._path.stat().st_size > MAX_PROFILE_FILE_BYTES:
                logger.warning("speaker_profile.file_too_large path=%s", self._path)
                return
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("speaker_profile.load_failed path=%s err=%s", self._path, exc)
            return
        if not isinstance(raw, dict):
            return
        emb_raw = raw.get("embedding")
        if not isinstance(emb_raw, list) or len(emb_raw) != EMBEDDING_DIM:
            return
        try:
            arr = np.array([float(x) for x in emb_raw], dtype=np.float32)
        except (TypeError, ValueError):
            return
        if not np.all(np.isfinite(arr)):
            logger.warning("speaker_profile.invalid_embedding_values path=%s", self._path)
            return
        norm = float(np.linalg.norm(arr))
        if not math.isfinite(norm) or norm < 1e-6:
            return
        self._embedding = arr / norm
        self._enabled = bool(raw.get("enabled", False))
        self._threshold = self._clamp_threshold(
            float(raw.get("threshold", self._threshold))
        )
        label = str(raw.get("label") or "owner").strip()
        self._label = label[:64] or "owner"
        self._updated_at = str(raw.get("updated_at") or "")

    def _persist_locked(self) -> None:
        if self._embedding is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "dim": EMBEDDING_DIM,
            "label": self._label,
            "enabled": self._enabled,
            "threshold": round(self._threshold, 4),
            "updated_at": self._updated_at,
            "embedding": [round(float(x), 6) for x in self._embedding.tolist()],
        }
        tmp_path = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp_path, self._path)

    @property
    def is_enrolled(self) -> bool:
        """True when a valid local speaker voiceprint is enrolled."""
        with self._lock:
            return self._embedding is not None

    @property
    def is_enabled(self) -> bool:
        """True when speaker verification toggle is turned on."""
        with self._lock:
            return self._enabled

    @property
    def is_enforced(self) -> bool:
        """True when verification is both enabled and backed by an enrolled voiceprint."""
        with self._lock:
            return self._enabled and self._embedding is not None

    def status(self) -> dict[str, Any]:
        """Return non-sensitive speaker verification status."""
        with self._lock:
            return {
                "enabled": self._enabled,
                "enrolled": self._embedding is not None,
                "enforced": self._enabled and self._embedding is not None,
                "label": self._label if self._embedding is not None else "",
                "threshold": round(self._threshold, 4),
                "updated_at": self._updated_at,
                "local_only": True,
            }

    def enroll(
        self,
        samples_pcm_int16: Sequence[bytes] | bytes,
        *,
        label: str = "owner",
        threshold: float | None = None,
    ) -> dict[str, Any]:
        """Enroll one or more 16 kHz mono int16 samples as a local numeric voiceprint."""
        chunks: list[bytes] = (
            [samples_pcm_int16]
            if isinstance(samples_pcm_int16, (bytes, bytearray))
            else [bytes(s) for s in samples_pcm_int16]
        )
        embeddings: list[np.ndarray] = []
        for chunk in chunks:
            emb = compute_speaker_embedding(chunk)
            if emb is not None:
                embeddings.append(emb)
        if not embeddings:
            raise ValueError("Audio sample is too quiet or too short to enroll a voiceprint.")

        centroid = np.mean(np.stack(embeddings, axis=0), axis=0).astype(np.float32)
        norm = float(np.linalg.norm(centroid))
        if not math.isfinite(norm) or norm < 1e-6:
            raise ValueError("Could not derive a stable speaker embedding.")
        centroid = centroid / norm

        with self._lock:
            self._embedding = centroid
            self._label = (label.strip() or "owner")[:64]
            if threshold is not None:
                self._threshold = self._clamp_threshold(threshold)
            self._updated_at = datetime.now(UTC).isoformat()
            self._persist_locked()
            return self.status()

    def set_enabled(self, enabled: bool, *, threshold: float | None = None) -> dict[str, Any]:
        """Enable or disable local speaker verification and persist preference."""
        with self._lock:
            self._enabled = bool(enabled)
            if threshold is not None:
                self._threshold = self._clamp_threshold(threshold)
            self._updated_at = datetime.now(UTC).isoformat()
            if self._embedding is not None:
                self._persist_locked()
            return self.status()

    def clear(self) -> bool:
        """Delete the local speaker profile and disable verification."""
        with self._lock:
            existed = self._embedding is not None or self._path.exists()
            self._embedding = None
            self._enabled = False
            self._updated_at = ""
            if self._path.exists():
                self._path.unlink(missing_ok=True)
            return existed

    def verify(self, pcm_int16: bytes) -> SpeakerCheckResult:
        """Verify `pcm_int16` against the enrolled voiceprint (opt-in; fail-closed if enabled)."""
        with self._lock:
            enabled = self._enabled
            enrolled_vec = self._embedding.copy() if self._embedding is not None else None
            threshold = self._threshold

        if enrolled_vec is None:
            return SpeakerCheckResult(
                verified=True,
                score=1.0,
                threshold=threshold,
                enabled=enabled,
                enrolled=False,
                reason="not_enrolled",
            )
        if not enabled:
            return SpeakerCheckResult(
                verified=True,
                score=1.0,
                threshold=threshold,
                enabled=False,
                enrolled=True,
                reason="disabled",
            )

        candidate = compute_speaker_embedding(pcm_int16)
        if candidate is None:
            return SpeakerCheckResult(
                verified=False,
                score=0.0,
                threshold=threshold,
                enabled=True,
                enrolled=True,
                reason="insufficient_audio",
            )
        score = float(np.dot(candidate, enrolled_vec))
        if not math.isfinite(score):
            return SpeakerCheckResult(
                verified=False,
                score=0.0,
                threshold=threshold,
                enabled=True,
                enrolled=True,
                reason="invalid_score",
            )
        ok = score >= threshold
        return SpeakerCheckResult(
            verified=ok,
            score=score,
            threshold=threshold,
            enabled=True,
            enrolled=True,
            reason="matched" if ok else "voice_mismatch",
        )
