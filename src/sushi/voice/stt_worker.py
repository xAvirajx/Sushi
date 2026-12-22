"""Ephemeral stdin/stdout faster-whisper INT8 worker (zero torch, configurable model size)."""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import sys
from collections.abc import Sequence
from typing import Any

from sushi.core.config import SUPPORTED_STT_MODELS


def resolve_stt_language_arg(raw_lang: str | None) -> str | None:
    """Map UI/voice language setting to faster-whisper `language` argument (`None` = auto)."""
    cleaned = (raw_lang or "en").strip().lower()
    if cleaned in {"", "en", "english"}:
        return "en"
    if cleaned in {"hi", "hindi"}:
        return "hi"
    if cleaned in {"hinglish", "auto", "hi-en"}:
        return None
    return cleaned


def resolve_stt_model_name(raw_model: str | None = None) -> str:
    """Resolve and validate the configured `faster-whisper` INT8 model size."""
    chosen = (
        raw_model.strip()
        if raw_model is not None and raw_model.strip()
        else os.environ.get("SUSHI_STT_MODEL", "tiny.en").strip() or "tiny.en"
    )
    if chosen not in SUPPORTED_STT_MODELS:
        supported = ", ".join(sorted(SUPPORTED_STT_MODELS))
        raise ValueError(
            f"Unsupported SUSHI_STT_MODEL='{chosen}'. Expected one of: {supported}."
        )
    return chosen


def _patch_pyav_open_compat() -> None:
    """Drop `metadata_errors` kwarg removed in PyAV 19 when called by faster-whisper 1.2.1."""
    try:
        import av
    except Exception:
        return
    orig_open = av.open
    if getattr(orig_open, "_sushi_pyav19_patched", False):
        return

    def _compat_open(*args: Any, **kwargs: Any) -> Any:
        try:
            return orig_open(*args, **kwargs)
        except TypeError as exc:
            if "metadata_errors" in str(exc) and "metadata_errors" in kwargs:
                cleaned = dict(kwargs)
                cleaned.pop("metadata_errors", None)
                return orig_open(*args, **cleaned)
            raise

    setattr(_compat_open, "_sushi_pyav19_patched", True)  # noqa: B010
    av.open = _compat_open


_patch_pyav_open_compat()


def _build_worker_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ephemeral faster-whisper INT8 STT worker")
    parser.add_argument(
        "--model",
        default=None,
        help="faster-whisper model size (tiny.en, base.en, small.en, medium)",
    )
    return parser


def main(argv: Sequence[str] = ()) -> int:
    """Serve JSON-lines WAV transcription requests until stdin closes."""
    args = _build_worker_parser().parse_args(list(argv))
    active_model_name = resolve_stt_model_name(args.model)

    from faster_whisper import WhisperModel

    model: Any = WhisperModel(
        active_model_name,
        device="cpu",
        compute_type="int8",
        cpu_threads=2,
        num_workers=1,
    )

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            req_model_raw = req.get("model")
            if isinstance(req_model_raw, str) and req_model_raw.strip():
                requested_model = resolve_stt_model_name(req_model_raw)
                if requested_model != active_model_name:
                    model = WhisperModel(
                        requested_model,
                        device="cpu",
                        compute_type="int8",
                        cpu_threads=2,
                        num_workers=1,
                    )
                    active_model_name = requested_model
            wav_bytes = base64.b64decode(str(req["wav_b64"]))
            language = resolve_stt_language_arg(
                str(req["language"]) if req.get("language") is not None else "en"
            )
            is_partial = bool(req.get("is_partial", False))
            segments, _info = model.transcribe(
                io.BytesIO(wav_bytes),
                language=language,
                beam_size=1,
                vad_filter=False,
            )
            text = " ".join(seg.text.strip() for seg in segments).strip()
            sys.stdout.write(
                json.dumps(
                    {
                        "ok": True,
                        "text": text,
                        "is_partial": is_partial,
                        "model": active_model_name,
                    }
                )
                + "\n"
            )
        except Exception as exc:
            sys.stdout.write(json.dumps({"ok": False, "error": str(exc)}) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
