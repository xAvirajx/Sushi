"""Ephemeral stdin/stdout faster-whisper tiny.en INT8 worker (zero torch)."""

from __future__ import annotations

import base64
import io
import json
import sys
from typing import Any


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


def main() -> int:
    """Serve JSON-lines WAV transcription requests until stdin closes."""
    from faster_whisper import WhisperModel

    model: Any = WhisperModel(
        "tiny.en",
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
            wav_bytes = base64.b64decode(str(req["wav_b64"]))
            language = str(req.get("language") or "en")
            segments, _info = model.transcribe(
                io.BytesIO(wav_bytes),
                language=language,
                beam_size=1,
                vad_filter=False,
            )
            text = " ".join(seg.text.strip() for seg in segments).strip()
            sys.stdout.write(json.dumps({"ok": True, "text": text}) + "\n")
        except Exception as exc:
            sys.stdout.write(json.dumps({"ok": False, "error": str(exc)}) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
