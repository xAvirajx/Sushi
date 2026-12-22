"""Download or verify SHA-256-checked offline voice ONNX models (zero PyTorch)."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx


@dataclass(frozen=True, slots=True)
class VoiceModelSpec:
    """Downloadable ONNX voice model artifact specification."""

    filename: str
    url: str
    min_bytes: int
    expected_sha256: str | None = None


DEFAULT_VOICE_MODELS: tuple[VoiceModelSpec, ...] = (
    VoiceModelSpec(
        filename="silero_vad.onnx",
        url=(
            "https://github.com/snakers4/silero-vad/raw/v5.1.2/"
            "src/silero_vad/data/silero_vad.onnx"
        ),
        min_bytes=100_000,
        expected_sha256="2623a2953f6ff3d2c1e61740c6cdb7168133479b267dfef114a4a3cc5bdd788f",
    ),
    VoiceModelSpec(
        filename="melspectrogram.onnx",
        url=(
            "https://github.com/dscripka/openWakeWord/releases/download/"
            "v0.5.1/melspectrogram.onnx"
        ),
        min_bytes=100_000,
        expected_sha256="ba2b0e0f8b7b875369a2c89cb13360ff53bac436f2895cced9f479fa65eb176f",
    ),
    VoiceModelSpec(
        filename="embedding_model.onnx",
        url=(
            "https://github.com/dscripka/openWakeWord/releases/download/"
            "v0.5.1/embedding_model.onnx"
        ),
        min_bytes=100_000,
        expected_sha256="70d164290c1d095d1d4ee149bc5e00543250a7316b59f31d056cff7bd3075c1f",
    ),
    VoiceModelSpec(
        filename="en_US-lessac-low.onnx",
        url=(
            "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/"
            "en/en_US/lessac/low/en_US-lessac-low.onnx"
        ),
        min_bytes=1_000_000,
        expected_sha256="f7d01dde371555732c4c314111ac79672b1a5ce2fc19266ab42178fd8df7f375",
    ),
    VoiceModelSpec(
        filename="en_US-lessac-low.onnx.json",
        url=(
            "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/"
            "en/en_US/lessac/low/en_US-lessac-low.onnx.json"
        ),
        min_bytes=500,
        expected_sha256="45754dfdebb3b8661c3fc564713772deec6e064feeb5b4e9594857dc7305193a",
    ),
)


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65_536):
            h.update(chunk)
    return h.hexdigest()


def verify_wakeword_model(
    model_path: Path,
    *,
    expected_sha256: str | None = None,
    min_bytes: int = 1024,
) -> dict[str, object]:
    """Verify `hey_sushi.onnx` presence, minimum size, and optional SHA-256 digest."""
    if not model_path.is_file():
        return {
            "status": "optional_untrained",
            "path": str(model_path),
            "bytes": 0,
            "sha256": None,
            "guide": "docs/hey_sushi_wakeword_training.md",
        }
    size = model_path.stat().st_size
    if size < min_bytes:
        return {
            "status": "too_small",
            "path": str(model_path),
            "bytes": size,
            "sha256": None,
            "guide": "docs/hey_sushi_wakeword_training.md",
        }
    digest = _file_sha256(model_path)
    if expected_sha256 and digest.lower() != expected_sha256.strip().lower():
        return {
            "status": "sha256_mismatch",
            "path": str(model_path),
            "bytes": size,
            "sha256": digest,
            "expected_sha256": expected_sha256.strip().lower(),
        }
    return {
        "status": "ok",
        "path": str(model_path),
        "bytes": size,
        "sha256": digest,
    }


def check_voice_models(
    models_dir: Path,
    *,
    hey_sushi_sha256: str | None = None,
) -> dict[str, str]:
    """Return status map (`ok` | `missing` | `too_small` | `sha256_mismatch`) for voice models."""
    statuses: dict[str, str] = {}
    for spec in DEFAULT_VOICE_MODELS:
        target = models_dir / spec.filename
        if not target.is_file():
            statuses[spec.filename] = "missing"
        elif target.stat().st_size < spec.min_bytes:
            statuses[spec.filename] = "too_small"
        elif spec.expected_sha256 and _file_sha256(target).lower() != spec.expected_sha256.lower():
            statuses[spec.filename] = "sha256_mismatch"
        else:
            statuses[spec.filename] = "ok"
    hey_info = verify_wakeword_model(
        models_dir / "hey_sushi.onnx",
        expected_sha256=hey_sushi_sha256,
    )
    statuses["hey_sushi.onnx"] = str(hey_info["status"])
    return statuses


def download_voice_models(
    models_dir: Path = Path("data/models"),
    *,
    force: bool = False,
) -> list[Path]:
    """Download and verify SHA-256 hashes of base voice models into `models_dir`."""
    models_dir.mkdir(parents=True, exist_ok=True)
    saved: list[Path] = []
    with httpx.Client(follow_redirects=True, timeout=120.0) as client:
        for spec in DEFAULT_VOICE_MODELS:
            dest = models_dir / spec.filename
            if (
                not force
                and dest.is_file()
                and dest.stat().st_size >= spec.min_bytes
                and (
                    not spec.expected_sha256
                    or _file_sha256(dest).lower() == spec.expected_sha256.lower()
                )
            ):
                saved.append(dest)
                continue
            resp = client.get(spec.url)
            resp.raise_for_status()
            data = resp.content
            if len(data) < spec.min_bytes:
                raise RuntimeError(
                    f"{spec.filename} download unexpectedly small ({len(data)} bytes)."
                )
            digest = hashlib.sha256(data).hexdigest()
            if spec.expected_sha256 and digest.lower() != spec.expected_sha256.lower():
                raise RuntimeError(
                    f"SHA-256 mismatch for {spec.filename}: "
                    f"expected {spec.expected_sha256}, got {digest}"
                )
            dest.write_bytes(data)
            saved.append(dest)
            print(f"[download_voice_models] saved {dest} ({len(data)} bytes, sha256={digest})")
    return saved


def main() -> int:
    parser = argparse.ArgumentParser(description="Download or verify Phase 8 voice ONNX models.")
    parser.add_argument("--models-dir", default="data/models", help="Target model directory.")
    parser.add_argument("--check", action="store_true", help="Check presence without downloading.")
    parser.add_argument("--force", action="store_true", help="Re-download existing models.")
    parser.add_argument(
        "--hey-sushi-sha256",
        default=None,
        help="Optional expected SHA-256 digest for data/models/hey_sushi.onnx.",
    )
    parser.add_argument(
        "--verify-hey-sushi",
        action="store_true",
        help="Verify data/models/hey_sushi.onnx and print JSON metadata.",
    )
    args = parser.parse_args()

    models_dir = Path(args.models_dir)
    if args.verify_hey_sushi:
        info = verify_wakeword_model(
            models_dir / "hey_sushi.onnx",
            expected_sha256=args.hey_sushi_sha256,
        )
        print(json.dumps(info, indent=2))
        return 0 if info["status"] in {"ok", "optional_untrained"} else 1
    if args.check:
        statuses = check_voice_models(models_dir, hey_sushi_sha256=args.hey_sushi_sha256)
        print(json.dumps(statuses, indent=2))
        if statuses.get("hey_sushi.onnx") == "optional_untrained":
            print(
                "[download_voice_models] Note: optional 'hey_sushi.onnx' is not trained yet "
                "(double-clap + Silero VAD remain active; see "
                "docs/hey_sushi_wakeword_training.md).",
                file=sys.stderr,
            )
        base_ok = all(statuses.get(spec.filename) == "ok" for spec in DEFAULT_VOICE_MODELS)
        return 0 if base_ok else 1

    download_voice_models(models_dir, force=bool(args.force))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
