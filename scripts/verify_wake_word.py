"""Test `WakeWordEngine` against a 16 kHz mono WAV file."""

from __future__ import annotations

import argparse
import wave
from pathlib import Path

from sushi.voice.wakeword import WAKE_FRAME_SAMPLES, WakeWordEngine


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify WakeWordEngine against a 16 kHz WAV file.")
    parser.add_argument("wav_path", help="Path to a 16 kHz mono 16-bit PCM WAV file.")
    parser.add_argument(
        "--model",
        default="data/models/hey_sushi.onnx",
        help="Path to hey_sushi.onnx classifier model.",
    )
    parser.add_argument("--threshold", type=float, default=0.5, help="Detection threshold.")
    args = parser.parse_args()

    engine = WakeWordEngine(model_path=args.model, threshold=args.threshold)
    if not engine.is_model_loaded:
        print(f"[verify_wake_word] degraded: model not loaded at {args.model}")
        return 1

    with wave.open(str(Path(args.wav_path)), "rb") as wf:
        if wf.getnchannels() != 1 or wf.getframerate() != 16_000 or wf.getsampwidth() != 2:
            print("[verify_wake_word] WAV must be 16 kHz mono 16-bit PCM.")
            return 2
        pcm = wf.readframes(wf.getnframes())

    frame_bytes = WAKE_FRAME_SAMPLES * 2
    hits = 0
    for offset in range(0, len(pcm), frame_bytes):
        det = engine.process_speech_pcm(pcm[offset : offset + frame_bytes])
        if det is not None:
            hits += 1
            print(f"[verify_wake_word] DETECTED {det.keyword} conf={det.confidence:.3f}")
    print(f"[verify_wake_word] total_hits={hits}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
