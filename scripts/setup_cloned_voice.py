"""Validate a 9-second user voice clip, prepare custom voice assets, and benchmark TTS."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np
import psutil

DEFAULT_MODELS_DIR = Path("data/models")
TARGET_SAMPLE_RATE = 24_000


def _convert_to_mono_wav(src: Path, dst: Path, sample_rate: int = TARGET_SAMPLE_RATE) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        cmd = [
            ffmpeg_bin,
            "-y",
            "-i",
            str(src),
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "-sample_fmt",
            "s16",
            str(dst),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise RuntimeError(f"ffmpeg failed ({res.returncode}): {res.stderr[:300]}")
        return

    if src.suffix.lower() != ".wav":
        raise RuntimeError(
            "ffmpeg is not installed on PATH; provide a 24 kHz / 16 kHz mono WAV clip."
        )
    shutil.copy2(src, dst)


def validate_and_prepare_clip(
    clip_path: Path,
    output_wav: Path = DEFAULT_MODELS_DIR / "sushi_custom_voice.wav",
    *,
    target_sr: int = TARGET_SAMPLE_RATE,
    silence_thresh: float = 0.012,
) -> dict[str, Any]:
    """Convert clip to clean 24 kHz mono WAV, trim silence, check/fix clipping."""
    src = Path(clip_path)
    if not src.is_file():
        raise FileNotFoundError(f"Voice clip not found: '{src}'")

    tmp_wav = output_wav.with_suffix(".raw.wav")
    _convert_to_mono_wav(src, tmp_wav, sample_rate=target_sr)
    try:
        with wave.open(str(tmp_wav), "rb") as wf:
            sr = wf.getframerate()
            pcm_i16 = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
    finally:
        if tmp_wav.exists():
            tmp_wav.unlink()

    if pcm_i16.size == 0:
        raise ValueError("Voice clip contains zero audio samples.")

    f32 = pcm_i16.astype(np.float32) / 32768.0
    peak_before = float(np.max(np.abs(f32)))

    # Trim leading/trailing silence using 20 ms windows
    win = max(1, int(sr * 0.02))
    active_starts: list[int] = []
    for off in range(0, f32.size, win):
        seg = f32[off : off + win]
        if seg.size and float(np.sqrt(np.mean(seg * seg))) >= silence_thresh:
            active_starts.append(off)
    if active_starts:
        start_idx = max(0, active_starts[0] - win)
        end_idx = min(f32.size, active_starts[-1] + win * 2)
        f32 = f32[start_idx:end_idx]

    clipped_before = peak_before >= 0.99
    if clipped_before or peak_before > 0.92:
        # Normalize to -1.0 dBFS (~0.891) headroom
        f32 = f32 * (0.891 / max(peak_before, 1e-6))

    peak_after = float(np.max(np.abs(f32)))
    rms_after = float(np.sqrt(np.mean(f32 * f32)))
    duration_s = round(f32.size / float(sr), 3)

    out_i16 = np.clip(np.round(f32 * 32767.0), -32768, 32767).astype(np.int16)
    output_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(output_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(out_i16.tobytes())

    return {
        "source_clip": str(src),
        "output_wav": str(output_wav),
        "sample_rate": sr,
        "duration_s": duration_s,
        "peak_before": round(peak_before, 4),
        "peak_after": round(peak_after, 4),
        "rms": round(rms_after, 4),
        "clipped_normalized": clipped_before,
        "duration_ok": 3.0 <= duration_s <= 30.0,
    }


def create_phonon_voice_asset(
    wav_path: Path,
    models_dir: Path = DEFAULT_MODELS_DIR,
    *,
    quant: str = "q8_0",
    fallback_catalog_voice: str = "Easton",
) -> dict[str, Any]:
    """Create Phonon voice asset or metadata + cloud_clone recommendation."""
    import ptts

    t0 = time.perf_counter()
    tts = ptts.TTS(lang="en", quant=quant)
    load_s = round(time.perf_counter() - t0, 3)

    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32)
        pcm /= 32768.0

    meta_path = models_dir / "sushi_custom_voice.json"
    npz_path = models_dir / "sushi_custom_voice.npz"
    supports_cloning = bool(getattr(tts, "supports_voice_cloning", False))
    cloned_embedded = False
    note = ""

    if supports_cloning:
        try:
            tts.clone_voice("sushi_custom", pcm)
            cloned_embedded = True
            note = "On-device Phonon speaker embedding created."
        except Exception as exc:
            note = (
                f"Phonon clone_voice failed ({exc}); "
                f"paired catalog voice '{fallback_catalog_voice}'."
            )
    else:
        note = (
            "Loaded Phonon checkpoint has no open speaker encoder "
            "(supports_voice_cloning=False). Paired catalog voice for local Phonon; "
            "for exact 9s voice cloning + Hinglish, set SUSHI_TTS_BACKEND=cloud_clone "
            "(Fish Audio / Cartesia / ElevenLabs / Gradium) with SUSHI_VOICE_ID in .env."
        )

    meta = {
        "backend": "phonon",
        "quant": quant,
        "model": str(getattr(ptts, "DEFAULT_MODEL", "phonon")),
        "source_wav": str(wav_path),
        "sample_rate": sr,
        "supports_voice_cloning": supports_cloning,
        "cloned_embedded": cloned_embedded,
        "embedding_file": str(npz_path) if npz_path.is_file() else "",
        "catalog_voice": fallback_catalog_voice,
        "load_s": load_s,
        "note": note,
    }
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def benchmark_tts(models_dir: Path = DEFAULT_MODELS_DIR, *, quant: str = "q8_0") -> dict[str, Any]:
    """Benchmark Phonon & Piper TTFA, RTF, and peak process RSS on this CPU."""
    proc = psutil.Process(os.getpid())
    baseline_rss_mb = round(proc.memory_info().rss / (1024 * 1024), 2)
    results: dict[str, Any] = {"baseline_rss_mb": baseline_rss_mb}
    prompt = "Sushi is online and ready to help with your tasks right now."

    # 1. Phonon (ptts)
    try:
        import ptts

        t_load0 = time.perf_counter()
        tts = ptts.TTS(lang="en", quant=quant)
        load_ms = round((time.perf_counter() - t_load0) * 1000.0, 2)
        t_gen0 = time.perf_counter()
        ttfa_ms: float | None = None
        total_samples = 0
        chunks = 0
        with tts.stream(prompt) as st:
            for chunk in st:
                if ttfa_ms is None:
                    ttfa_ms = round((time.perf_counter() - t_gen0) * 1000.0, 2)
                total_samples += len(chunk)
                chunks += 1
        total_ms = round((time.perf_counter() - t_gen0) * 1000.0, 2)
        audio_dur_s = total_samples / float(getattr(tts, "sample_rate", 24_000))
        peak_rss_mb = round(proc.memory_info().rss / (1024 * 1024), 2)
        results["phonon"] = {
            "quant": quant,
            "load_ms": load_ms,
            "ttfa_ms": ttfa_ms,
            "total_ms": total_ms,
            "audio_dur_s": round(audio_dur_s, 3),
            "rtf": round((total_ms / 1000.0) / max(audio_dur_s, 1e-3), 3),
            "chunks": chunks,
            "peak_rss_mb": peak_rss_mb,
        }
    except Exception as exc:
        results["phonon_error"] = str(exc)

    # 2. Piper (en_US-lessac-low.onnx)
    piper_onnx = models_dir / "en_US-lessac-low.onnx"
    if piper_onnx.is_file():
        try:
            from piper.voice import PiperVoice

            t_load0 = time.perf_counter()
            voice = PiperVoice.load(str(piper_onnx))
            load_ms = round((time.perf_counter() - t_load0) * 1000.0, 2)
            t_gen0 = time.perf_counter()
            ttfa_ms_p: float | None = None
            total_bytes = 0
            for c in voice.synthesize(prompt):
                if ttfa_ms_p is None:
                    ttfa_ms_p = round((time.perf_counter() - t_gen0) * 1000.0, 2)
                total_bytes += len(getattr(c, "audio_int16_bytes", b""))
            total_ms = round((time.perf_counter() - t_gen0) * 1000.0, 2)
            sr = int(getattr(voice.config, "sample_rate", 16_000))
            audio_dur_s = (total_bytes / 2.0) / float(sr)
            peak_rss_mb = round(proc.memory_info().rss / (1024 * 1024), 2)
            results["piper"] = {
                "load_ms": load_ms,
                "ttfa_ms": ttfa_ms_p,
                "total_ms": total_ms,
                "audio_dur_s": round(audio_dur_s, 3),
                "rtf": round((total_ms / 1000.0) / max(audio_dur_s, 1e-3), 3),
                "peak_rss_mb": peak_rss_mb,
            }
        except Exception as exc:
            results["piper_error"] = str(exc)

    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate 9s voice clip, prepare custom voice assets, and benchmark TTS."
    )
    parser.add_argument("--clip", required=True, help="Path to user voice clip (.mp3/.m4a/.wav).")
    parser.add_argument("--models-dir", default="data/models", help="Models output directory.")
    parser.add_argument("--quant", default="q8_0", help="Phonon quantization (default: q8_0).")
    parser.add_argument("--catalog-voice", default="Easton", help="Fallback Phonon catalog voice.")
    parser.add_argument("--skip-benchmark", action="store_true", help="Skip TTFA/RSS benchmark.")
    args = parser.parse_args()

    models_dir = Path(args.models_dir)
    out_wav = models_dir / "sushi_custom_voice.wav"
    clip_report = validate_and_prepare_clip(Path(args.clip), out_wav)
    voice_meta = create_phonon_voice_asset(
        out_wav,
        models_dir=models_dir,
        quant=args.quant,
        fallback_catalog_voice=args.catalog_voice,
    )
    report: dict[str, Any] = {
        "clip": clip_report,
        "voice_asset": voice_meta,
    }
    if not args.skip_benchmark:
        report["benchmark"] = benchmark_tts(models_dir=models_dir, quant=args.quant)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
