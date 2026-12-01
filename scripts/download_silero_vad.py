"""Download or verify the standalone Silero VAD ONNX model (~1.8 MB, zero PyTorch)."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

import httpx

SILERO_VAD_ONNX_URL = (
    "https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx"
)
DEFAULT_MODEL_PATH = Path("data/models/silero_vad.onnx")


def download_silero_vad(dest: Path = DEFAULT_MODEL_PATH) -> Path:
    """Download `silero_vad.onnx` into gitignored `data/models/` and log its SHA-256."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with httpx.Client(follow_redirects=True, timeout=60.0) as client:
        resp = client.get(SILERO_VAD_ONNX_URL)
        resp.raise_for_status()
        data = resp.content
    if len(data) < 100_000:
        raise RuntimeError(f"Downloaded Silero VAD payload unexpectedly small ({len(data)} bytes).")
    dest.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    print(f"[download_silero_vad] saved {dest} ({len(data)} bytes, sha256={digest})")
    return dest


def main() -> int:
    parser = argparse.ArgumentParser(description="Download/verify Silero VAD ONNX model.")
    parser.add_argument("--dest", default=str(DEFAULT_MODEL_PATH), help="Target ONNX file path.")
    parser.add_argument(
        "--check", action="store_true", help="Verify existence without downloading."
    )
    args = parser.parse_args()

    dest = Path(args.dest)
    if args.check:
        if dest.is_file() and dest.stat().st_size >= 100_000:
            digest = hashlib.sha256(dest.read_bytes()).hexdigest()
            print(f"[download_silero_vad] OK {dest} (sha256={digest})")
            return 0
        print(f"[download_silero_vad] MISSING {dest}")
        return 1

    download_silero_vad(dest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
