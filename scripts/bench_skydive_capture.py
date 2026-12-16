"""Before/After benchmark for Stage 11 Skydive screen capture, smart-diff, and JPEG encoding."""

from __future__ import annotations

import argparse
import gc
import json
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Any

import psutil
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _rss_mb() -> float:
    return psutil.Process(os.getpid()).memory_info().rss / (1024.0 * 1024.0)


def _make_bgra_frame(width: int, height: int, *, stripe_x: int | None = None) -> bytes:
    """Create a synthetic desktop BGRA frame buffer (`width * height * 4` bytes)."""
    row = bytearray(b"\x28\x1e\x14\xff" * width)
    if stripe_x is not None:
        sx = max(0, min(width - 40, stripe_x))
        for x in range(sx, sx + 40):
            off = x * 4
            row[off : off + 4] = b"\xff\xff\xff\xff"
    return bytes(row) * height


def _summarize(
    *,
    label: str,
    frames: int,
    latencies_ms: list[float],
    cpu_s: float,
    wall_s: float,
    skipped: int,
    sent_sizes: list[int],
    rss_start_mb: float,
    rss_end_mb: float,
    rss_peak_mb: float,
) -> dict[str, Any]:
    sorted_ms = sorted(latencies_ms)
    n = len(sorted_ms)
    p50 = sorted_ms[n // 2] if n else 0.0
    p95 = sorted_ms[min(n - 1, int(0.95 * (n - 1)))] if n else 0.0
    mean_ms = statistics.fmean(sorted_ms) if n else 0.0
    idle_skip_pct = (skipped / frames * 100.0) if frames else 0.0
    cpu_pct_of_1fps = (cpu_s / max(float(frames), 1e-6)) * 100.0
    cpu_pct_of_wall = (cpu_s / max(wall_s, 1e-6)) * 100.0
    avg_jpeg_kb = (statistics.fmean(sent_sizes) / 1024.0) if sent_sizes else 0.0
    max_jpeg_kb = (max(sent_sizes) / 1024.0) if sent_sizes else 0.0
    return {
        "label": label,
        "frames": frames,
        "mean_ms_per_frame": round(mean_ms, 3),
        "p50_ms_per_frame": round(p50, 3),
        "p95_ms_per_frame": round(p95, 3),
        "cpu_s": round(cpu_s, 4),
        "wall_s": round(wall_s, 4),
        "cpu_pct_at_1fps": round(cpu_pct_of_1fps, 3),
        "cpu_pct_during_burst": round(cpu_pct_of_wall, 2),
        "skipped_frames": skipped,
        "sent_frames": frames - skipped,
        "idle_skip_rate_pct": round(idle_skip_pct, 2),
        "avg_jpeg_kb": round(avg_jpeg_kb, 2),
        "max_jpeg_kb": round(max_jpeg_kb, 2),
        "rss_start_mb": round(rss_start_mb, 3),
        "rss_end_mb": round(rss_end_mb, 3),
        "rss_peak_mb": round(rss_peak_mb, 3),
        "rss_delta_mb": round(rss_end_mb - rss_start_mb, 3),
    }


def bench_python_live_capture(frames: int = 60) -> dict[str, Any]:
    """Benchmark Stage 9 Python `mss` + PIL capture, block-hash diff, and JPEG encode."""
    from sushi.voice.skydive_session import _default_skydive_capture, _prepare_skydive_frame

    # Warm up imports / buffers before RSS baseline
    warmup_raw, _ = _default_skydive_capture()
    _ = _prepare_skydive_frame(warmup_raw)
    del warmup_raw
    gc.collect()

    rss_start = _rss_mb()
    rss_peak = rss_start
    last_hash = ""
    skipped = 0
    latencies_ms: list[float] = []
    sent_sizes: list[int] = []

    t_wall0 = time.perf_counter()
    t_cpu0 = time.process_time()
    for idx in range(frames):
        t0 = time.perf_counter()
        raw_frame, _title = _default_skydive_capture()
        jpeg_bytes, block_hash = _prepare_skydive_frame(raw_frame)
        if block_hash == last_hash:
            skipped += 1
        else:
            last_hash = block_hash
            sent_sizes.append(len(jpeg_bytes))
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        if idx % 30 == 29:
            rss_peak = max(rss_peak, _rss_mb())
    cpu_s = time.process_time() - t_cpu0
    wall_s = time.perf_counter() - t_wall0

    gc.collect()
    rss_end = _rss_mb()
    rss_peak = max(rss_peak, rss_end)
    return _summarize(
        label="python_stage9_live_desktop",
        frames=frames,
        latencies_ms=latencies_ms,
        cpu_s=cpu_s,
        wall_s=wall_s,
        skipped=skipped,
        sent_sizes=sent_sizes,
        rss_start_mb=rss_start,
        rss_end_mb=rss_end,
        rss_peak_mb=rss_peak,
    )


def bench_python_synthetic(width: int, height: int, frames: int = 60) -> dict[str, Any]:
    """Benchmark Stage 9 Python PIL downscale + block-hash + JPEG on synthetic BGRA buffers."""
    from sushi.voice.skydive_session import _compute_perceptual_block_hash, _encode_skydive_jpeg

    frame_a = _make_bgra_frame(width, height, stripe_x=100)
    frame_b = _make_bgra_frame(width, height, stripe_x=width // 2)

    # Warm up before RSS baseline
    img0 = Image.frombytes("RGB", (width, height), frame_a, "raw", "BGRX")
    _ = _compute_perceptual_block_hash(img0)
    _ = _encode_skydive_jpeg(img0)
    img0.close()
    gc.collect()

    rss_start = _rss_mb()
    rss_peak = rss_start
    last_hash = ""
    skipped = 0
    latencies_ms: list[float] = []
    sent_sizes: list[int] = []

    t_wall0 = time.perf_counter()
    t_cpu0 = time.process_time()
    for idx in range(frames):
        # 10% changed frames, 90% idle frames (realistic 1 FPS desktop)
        raw = frame_b if (idx % 10 == 5) else frame_a
        t0 = time.perf_counter()
        img = Image.frombytes("RGB", (width, height), raw, "raw", "BGRX")
        try:
            block_hash = _compute_perceptual_block_hash(img)
            jpeg_bytes = _encode_skydive_jpeg(img)
        finally:
            img.close()
        if block_hash == last_hash:
            skipped += 1
        else:
            last_hash = block_hash
            sent_sizes.append(len(jpeg_bytes))
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        if idx % 30 == 29:
            rss_peak = max(rss_peak, _rss_mb())
    cpu_s = time.process_time() - t_cpu0
    wall_s = time.perf_counter() - t_wall0

    gc.collect()
    rss_end = _rss_mb()
    rss_peak = max(rss_peak, rss_end)
    return _summarize(
        label=f"python_stage9_{width}x{height}",
        frames=frames,
        latencies_ms=latencies_ms,
        cpu_s=cpu_s,
        wall_s=wall_s,
        skipped=skipped,
        sent_sizes=sent_sizes,
        rss_start_mb=rss_start,
        rss_end_mb=rss_end,
        rss_peak_mb=rss_peak,
    )


def bench_rust_live_capture(frames: int = 60) -> dict[str, Any]:
    """Benchmark Rust `sushi_native.screen_streamer.NativeScreenStreamer` live desktop capture."""
    import sushi_native

    streamer_cls = sushi_native.screen_streamer.NativeScreenStreamer
    streamer = streamer_cls(max_width=960, max_height=540, quality=72, max_jpeg_bytes=60 * 1024)
    try:
        # Warm up reusable GDI buffers before RSS baseline
        for _ in range(5):
            _ = streamer.capture_if_changed()
        gc.collect()
        streamer.reset()

        rss_start = _rss_mb()
        rss_peak = rss_start
        skipped = 0
        latencies_ms = [0.0] * frames
        sent_sizes: list[int] = []

        t_wall0 = time.perf_counter()
        t_cpu0 = time.process_time()
        for idx in range(frames):
            t0 = time.perf_counter()
            jpeg = streamer.capture_if_changed()
            latencies_ms[idx] = (time.perf_counter() - t0) * 1000.0
            if jpeg is None:
                skipped += 1
            else:
                sent_sizes.append(len(jpeg))
            if idx % 30 == 29:
                rss_peak = max(rss_peak, _rss_mb())
        cpu_s = time.process_time() - t_cpu0
        wall_s = time.perf_counter() - t_wall0

        gc.collect()
        rss_end = _rss_mb()
        rss_peak = max(rss_peak, rss_end)
        return _summarize(
            label="rust_screen_streamer_live_desktop",
            frames=frames,
            latencies_ms=latencies_ms,
            cpu_s=cpu_s,
            wall_s=wall_s,
            skipped=skipped,
            sent_sizes=sent_sizes,
            rss_start_mb=rss_start,
            rss_end_mb=rss_end,
            rss_peak_mb=rss_peak,
        )
    finally:
        streamer.close()


def bench_rust_synthetic(width: int, height: int, frames: int = 60) -> dict[str, Any]:
    """Benchmark Rust `NativeScreenStreamer.process_bgra_if_changed` on synthetic BGRA buffers."""
    import sushi_native

    streamer = sushi_native.screen_streamer.NativeScreenStreamer(
        max_width=960, max_height=540, quality=72, max_jpeg_bytes=60 * 1024
    )
    try:
        frame_a = _make_bgra_frame(width, height, stripe_x=100)
        frame_b = _make_bgra_frame(width, height, stripe_x=width // 2)

        _ = streamer.process_bgra_if_changed(frame_a, width, height)
        gc.collect()
        streamer.reset()

        rss_start = _rss_mb()
        rss_peak = rss_start
        skipped = 0
        latencies_ms: list[float] = []
        sent_sizes: list[int] = []

        t_wall0 = time.perf_counter()
        t_cpu0 = time.process_time()
        for idx in range(frames):
            raw = frame_b if (idx % 10 == 5) else frame_a
            t0 = time.perf_counter()
            jpeg = streamer.process_bgra_if_changed(raw, width, height)
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            if jpeg is None:
                skipped += 1
            else:
                sent_sizes.append(len(jpeg))
            if idx % 30 == 29:
                rss_peak = max(rss_peak, _rss_mb())
        cpu_s = time.process_time() - t_cpu0
        wall_s = time.perf_counter() - t_wall0

        gc.collect()
        rss_end = _rss_mb()
        rss_peak = max(rss_peak, rss_end)
        return _summarize(
            label=f"rust_screen_streamer_{width}x{height}",
            frames=frames,
            latencies_ms=latencies_ms,
            cpu_s=cpu_s,
            wall_s=wall_s,
            skipped=skipped,
            sent_sizes=sent_sizes,
            rss_start_mb=rss_start,
            rss_end_mb=rss_end,
            rss_peak_mb=rss_peak,
        )
    finally:
        streamer.close()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Benchmark Stage 11 Skydive screen capture.")
    parser.add_argument(
        "--mode",
        choices=("python", "rust", "both"),
        default="both",
        help="Which implementation to benchmark.",
    )
    parser.add_argument("--frames", type=int, default=60, help="Frames per benchmark run.")
    parser.add_argument(
        "--no-live",
        action="store_true",
        help="Skip live desktop capture and run synthetic 1366x768 & 1920x1080 only.",
    )
    parser.add_argument("--json-out", type=Path, default=None, help="Optional JSON output path.")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    results: list[dict[str, Any]] = []

    if args.mode in ("python", "both"):
        if not args.no_live:
            results.append(bench_python_live_capture(args.frames))
        results.append(bench_python_synthetic(1366, 768, args.frames))
        results.append(bench_python_synthetic(1920, 1080, args.frames))

    if args.mode in ("rust", "both"):
        try:
            import sushi_native

            has_streamer = hasattr(sushi_native, "screen_streamer")
        except ImportError:
            has_streamer = False
        if not has_streamer:
            if args.mode == "rust":
                print("ERROR: sushi_native.screen_streamer is not compiled.", file=sys.stderr)
                return 1
        else:
            if not args.no_live:
                results.append(bench_rust_live_capture(args.frames))
            results.append(bench_rust_synthetic(1366, 768, args.frames))
            results.append(bench_rust_synthetic(1920, 1080, args.frames))

    payload = {"frames": args.frames, "results": results}
    print(json.dumps(payload, indent=2))
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
