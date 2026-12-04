"""Download or verify the standalone Silero VAD ONNX model (~1.8 MB, zero PyTorch)."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

import httpx

SILERO_VAD_TAG = "v5.1.2"
SILERO_VAD_ONNX_URL = (
    f"https://github.com/snakers4/silero-vad/raw/{SILERO_VAD_TAG}/src/silero_vad/data/silero_vad.onnx"
)
SILERO_VAD_SHA256 = "2623a2953f6ff3d2c1e61740c6cdb7168133479b267dfef114a4a3cc5bdd788f"
DEFAULT_MODEL_PATH = Path("data/models/silero_vad.onnx")


def download_silero_vad(
    dest: Path = DEFAULT_MODEL_PATH,
    *,
    expected_sha256: str | None = SILERO_VAD_SHA256,
) -> Path:
    """Download `silero_vad.onnx` into gitignored `data/models/` and verify SHA-256."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with httpx.Client(follow_redirects=True, timeout=60.0) as client:
        resp = client.get(SILERO_VAD_ONNX_URL)
        resp.raise_for_status()
        data = resp.content
    if len(data) < 100_000:
        raise RuntimeError(f"Downloaded Silero VAD payload unexpectedly small ({len(data)} bytes).")
    digest = hashlib.sha256(data).hexdigest()
    if expected_sha256 is not None and digest.lower() != expected_sha256.strip().lower():
        if dest.exists():
            dest.unlink()
        raise RuntimeError(
            f"Silero VAD SHA-256 mismatch: expected {expected_sha256}, got {digest}."
        )
    dest.write_bytes(data)
    print(f"[download_silero_vad] saved {dest} ({len(data)} bytes, sha256={digest})")
    return dest


def main() -> int:
    parser = argparse.ArgumentParser(description="Download/verify Silero VAD ONNX model.")
    parser.add_argument("--dest", default=str(DEFAULT_MODEL_PATH), help="Target ONNX file path.")
    parser.add_argument(
        "--check", action="store_true", help="Verify existence without downloading."
    )
    parser.add_argument(
        "--expected-sha256",
        default=SILERO_VAD_SHA256,
        help="Expected hex SHA-256 digest to enforce after download or --check.",
    )
    args = parser.parse_args()

    dest = Path(args.dest)
    if args.check:
        if dest.is_file() and dest.stat().st_size >= 100_000:
            digest = hashlib.sha256(dest.read_bytes()).hexdigest()
            if (
                args.expected_sha256
                and digest.lower() != args.expected_sha256.strip().lower()
            ):
                print(
                    f"[download_silero_vad] SHA256_MISMATCH {dest} "
                    f"(expected={args.expected_sha256}, got={digest})"
                )
                return 1
            print(f"[download_silero_vad] OK {dest} (sha256={digest})")
            return 0
        print(f"[download_silero_vad] MISSING {dest}")
        return 1

    download_silero_vad(dest, expected_sha256=args.expected_sha256)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
