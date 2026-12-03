"""Ephemeral stdin/stdout neural TTS worker (piper-tts primary, optional kokoro-onnx)."""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np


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


def _synth_piper(text: str, voice_name: str, models_dir: Path) -> tuple[list[bytes], int]:
    from piper.voice import PiperVoice

    model_path = _resolve_piper_model(voice_name, models_dir)
    voice: Any = PiperVoice.load(str(model_path))
    sample_rate = int(getattr(voice.config, "sample_rate", 16_000))
    chunks: list[bytes] = []
    if hasattr(voice, "synthesize_stream_raw"):
        for raw_bytes in voice.synthesize_stream_raw(text):
            chunks.append(bytes(raw_bytes))
    else:
        for audio_chunk in voice.synthesize(text):
            audio_int16 = getattr(audio_chunk, "audio_int16_bytes", b"")
            if audio_int16:
                chunks.append(bytes(audio_int16))
    return chunks, sample_rate


def _synth_kokoro(text: str, voice_name: str, models_dir: Path) -> tuple[list[bytes], int]:
    from kokoro_onnx import Kokoro

    model_path = models_dir / "kokoro-v1.0.int8.onnx"
    voices_path = models_dir / "voices-v1.0.bin"
    kokoro: Any = Kokoro(str(model_path), str(voices_path))
    samples, sample_rate = kokoro.create(text, voice=voice_name or "af_heart", speed=1.0)
    pcm_i16 = np.clip(np.asarray(samples, dtype=np.float32) * 32767.0, -32768, 32767).astype(
        np.int16
    )
    return [pcm_i16.tobytes()], int(sample_rate)


def main() -> int:
    """Serve JSON-lines TTS synthesis requests until stdin closes."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            text = str(req.get("text") or "").strip()
            backend = str(req.get("backend") or "piper").strip().lower()
            voice_name = str(req.get("voice") or "en_US-lessac-low").strip()
            models_dir = Path(str(req.get("models_dir") or "data/models"))
            if backend == "kokoro":
                chunks, sr = _synth_kokoro(text, voice_name, models_dir)
            else:
                chunks, sr = _synth_piper(text, voice_name, models_dir)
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
            sys.stdout.write(json.dumps({"ok": True, "done": True}) + "\n")
        except Exception as exc:
            sys.stdout.write(json.dumps({"ok": False, "error": str(exc)}) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
