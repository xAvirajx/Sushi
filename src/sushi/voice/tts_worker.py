"""Ephemeral stdin/stdout neural TTS worker (piper-tts primary, optional kokoro-onnx)."""

from __future__ import annotations

import base64
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np

_PIPER_CACHE: dict[str, Any] = {}
_KOKORO_CACHE: dict[tuple[str, str], Any] = {}


def _resolve_piper_model(voice_name: str, models_dir: Path) -> Path:
    candidate = Path(voice_name)
    if candidate.is_file():
        return candidate
    named = models_dir / f"{voice_name}.onnx"
    if named.is_file():
        return named
    raise FileNotFoundError(
        f"Piper voice ONNX missing at '{named}'. Run `scripts/download_voice_models.py` first."
    )


def _get_cached_piper_voice(voice_name: str, models_dir: Path) -> Any:
    from piper.voice import PiperVoice

    model_path = _resolve_piper_model(voice_name, models_dir)
    key = str(model_path)
    voice = _PIPER_CACHE.get(key)
    if voice is None:
        voice = PiperVoice.load(key)
        _PIPER_CACHE[key] = voice
    return voice


def _iter_piper_chunks(
    text: str, voice_name: str, models_dir: Path
) -> Iterator[tuple[bytes, int]]:
    voice = _get_cached_piper_voice(voice_name, models_dir)
    sample_rate = int(getattr(voice.config, "sample_rate", 16_000))
    if hasattr(voice, "synthesize_stream_raw"):
        for raw_bytes in voice.synthesize_stream_raw(text):
            if raw_bytes:
                yield bytes(raw_bytes), sample_rate
    else:
        for audio_chunk in voice.synthesize(text):
            audio_int16 = getattr(audio_chunk, "audio_int16_bytes", b"")
            if audio_int16:
                yield bytes(audio_int16), sample_rate


def _synth_piper(text: str, voice_name: str, models_dir: Path) -> tuple[list[bytes], int]:
    chunks: list[bytes] = []
    sr = 16_000
    for chunk, chunk_sr in _iter_piper_chunks(text, voice_name, models_dir):
        chunks.append(chunk)
        sr = chunk_sr
    return chunks, sr


def _get_cached_kokoro(models_dir: Path) -> Any:
    from kokoro_onnx import Kokoro

    model_path = models_dir / "kokoro-v1.0.int8.onnx"
    voices_path = models_dir / "voices-v1.0.bin"
    key = (str(model_path), str(voices_path))
    kokoro = _KOKORO_CACHE.get(key)
    if kokoro is None:
        kokoro = Kokoro(key[0], key[1])
        _KOKORO_CACHE[key] = kokoro
    return kokoro


def _synth_kokoro(text: str, voice_name: str, models_dir: Path) -> tuple[list[bytes], int]:
    kokoro = _get_cached_kokoro(models_dir)
    samples, sample_rate = kokoro.create(text, voice=voice_name or "af_heart", speed=1.0)
    pcm_i16 = np.clip(np.asarray(samples, dtype=np.float32) * 32767.0, -32768, 32767).astype(
        np.int16
    )
    return [pcm_i16.tobytes()], int(sample_rate)


def _synthesize_request_lines(req: dict[str, Any]) -> list[dict[str, Any]]:
    """Build JSON response payloads for one TTS request without loading models for empty text."""
    text = str(req.get("text") or "").strip()
    if not text:
        return []
    backend = str(req.get("backend") or "piper").strip().lower()
    voice_name = str(req.get("voice") or "en_US-lessac-low").strip()
    models_dir = Path(str(req.get("models_dir") or "data/models"))
    out: list[dict[str, Any]] = []
    if backend == "kokoro":
        chunks, sr = _synth_kokoro(text, voice_name, models_dir)
        for chunk in chunks:
            out.append(
                {
                    "ok": True,
                    "chunk_b64": base64.b64encode(chunk).decode("ascii"),
                    "sample_rate": sr,
                    "done": False,
                }
            )
    else:
        for chunk, sr in _iter_piper_chunks(text, voice_name, models_dir):
            out.append(
                {
                    "ok": True,
                    "chunk_b64": base64.b64encode(chunk).decode("ascii"),
                    "sample_rate": sr,
                    "done": False,
                }
            )
    return out


def main() -> int:
    """Serve JSON-lines TTS synthesis requests until stdin closes."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            text = str(req.get("text") or "").strip()
            if not text:
                sys.stdout.write(json.dumps({"ok": True, "done": True}) + "\n")
                sys.stdout.flush()
                continue
            backend = str(req.get("backend") or "piper").strip().lower()
            voice_name = str(req.get("voice") or "en_US-lessac-low").strip()
            models_dir = Path(str(req.get("models_dir") or "data/models"))
            if backend == "kokoro":
                chunks, sr = _synth_kokoro(text, voice_name, models_dir)
                for chunk in chunks:
                    sys.stdout.write(
                        json.dumps(
                            {
                                "ok": True,
                                "chunk_b64": base64.b64encode(chunk).decode("ascii"),
                                "sample_rate": sr,
                                "done": False,
                            }
                        )
                        + "\n"
                    )
                    sys.stdout.flush()
            else:
                for chunk, sr in _iter_piper_chunks(text, voice_name, models_dir):
                    sys.stdout.write(
                        json.dumps(
                            {
                                "ok": True,
                                "chunk_b64": base64.b64encode(chunk).decode("ascii"),
                                "sample_rate": sr,
                                "done": False,
                            }
                        )
                        + "\n"
                    )
                    sys.stdout.flush()
            sys.stdout.write(json.dumps({"ok": True, "done": True}) + "\n")
        except Exception as exc:
            sys.stdout.write(json.dumps({"ok": False, "error": str(exc)}) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
