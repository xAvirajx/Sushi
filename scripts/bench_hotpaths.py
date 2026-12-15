"""Repeatable Before/After micro-benchmark for Stage 5 Rust + Python hot paths."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import psutil

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _make_memory(tmp_path: Path) -> Any:
    from sushi.core.memory import MemoryStore

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nBench", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


def _build_32s_clap_audio(sample_rate: int = 16_000, total_frames: int = 1000) -> np.ndarray:
    """Generate 1,000 x 512-sample blocks (~32.0s) with periodic speech + double claps."""
    block_samples = 512
    total_samples = total_frames * block_samples
    rng = np.random.default_rng(2026)
    # Low ambient noise floor
    pcm = (rng.normal(0.0, 0.004, size=total_samples) * 32767.0).astype(np.int16)

    # Inject 20ms tonal speech bursts and double-clap pairs across the 32s buffer
    def _clap(n: int = 480, peak: float = 0.8) -> np.ndarray:
        env = np.hanning(n)
        sig = rng.uniform(-1.0, 1.0, size=n) * env
        sig = sig / (float(np.max(np.abs(sig))) or 1.0) * peak
        return (sig * 32767.0).astype(np.int16)

    for sec in range(1, 30, 4):
        idx1 = sec * sample_rate
        idx2 = idx1 + int(0.30 * sample_rate)
        c1 = _clap()
        c2 = _clap()
        if idx2 + c2.size < total_samples:
            pcm[idx1 : idx1 + c1.size] = c1
            pcm[idx2 : idx2 + c2.size] = c2
    return pcm


def bench_clap_vad() -> dict[str, Any]:
    from sushi.voice.clap_vad import (
        BLOCK_SAMPLES,
        SAMPLE_RATE,
        DoubleClapDetector,
        _resample_mono_int16,
    )

    total_frames = 1000
    sim_seconds = (total_frames * BLOCK_SAMPLES) / SAMPLE_RATE
    pcm_16k = _build_32s_clap_audio(SAMPLE_RATE, total_frames)

    # 1. Batch PCM scan (1,000 frames in one call)
    det_batch = DoubleClapDetector()
    t_wall0 = time.perf_counter()
    t_cpu0 = time.process_time()
    events_batch = det_batch.process_pcm(pcm_16k)
    cpu_batch_s = time.process_time() - t_cpu0
    wall_batch_ms = (time.perf_counter() - t_wall0) * 1000.0

    # 2. Per-block telemetry loop (1,000 x 32ms blocks)
    det_block = DoubleClapDetector()
    blocks = [
        pcm_16k[i * BLOCK_SAMPLES : (i + 1) * BLOCK_SAMPLES] for i in range(total_frames)
    ]
    t_wall0 = time.perf_counter()
    t_cpu0 = time.process_time()
    events_block = 0
    for blk in blocks:
        tel = det_block.process_block_with_telemetry(blk)
        if tel.wake_event is not None:
            events_block += 1
    cpu_block_s = time.process_time() - t_cpu0
    wall_block_ms = (time.perf_counter() - t_wall0) * 1000.0

    # 3. 48 kHz -> 16 kHz resampling (1,000 frames)
    src_48k = np.tile(np.arange(-1536, 1536, 2, dtype=np.int16), (1, 1))
    src_blocks = [src_48k.reshape(-1) for _ in range(total_frames)]
    t_wall0 = time.perf_counter()
    t_cpu0 = time.process_time()
    for blk in src_blocks:
        _ = _resample_mono_int16(blk, src_rate=48_000, dst_rate=16_000, out_len=BLOCK_SAMPLES)
    cpu_resamp_s = time.process_time() - t_cpu0
    wall_resamp_ms = (time.perf_counter() - t_wall0) * 1000.0

    total_cpu_pct = ((cpu_block_s + cpu_resamp_s) / sim_seconds) * 100.0
    return {
        "frames": total_frames,
        "sim_seconds": sim_seconds,
        "batch_wall_ms": round(wall_batch_ms, 3),
        "batch_us_per_frame": round((wall_batch_ms * 1000.0) / total_frames, 3),
        "batch_cpu_pct_of_realtime": round((cpu_batch_s / sim_seconds) * 100.0, 4),
        "block_wall_ms": round(wall_block_ms, 3),
        "block_us_per_frame": round((wall_block_ms * 1000.0) / total_frames, 3),
        "block_cpu_pct_of_realtime": round((cpu_block_s / sim_seconds) * 100.0, 4),
        "resample_wall_ms": round(wall_resamp_ms, 3),
        "resample_us_per_frame": round((wall_resamp_ms * 1000.0) / total_frames, 3),
        "combined_realtime_cpu_pct": round(total_cpu_pct, 4),
        "events_detected": len(events_batch),
        "block_events_detected": events_block,
    }


def bench_user_control() -> dict[str, Any]:
    from sushi.body.user_control import LLKHF_INJECTED, LLMHF_INJECTED, UserControlMonitor

    async def _run() -> dict[str, Any]:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            mem = _make_memory(Path(tmp))
            try:
                # 1. Idle CPU over 0.5s window (real monitor mode: native hooks if Win32 else poll)
                idle_mon = UserControlMonitor(
                    memory=mem,
                    poll_interval_s=0.04,
                )
                idle_mon.start(task_id="bench-idle")
                cpu_0 = time.process_time()
                wall_0 = time.perf_counter()
                await asyncio.sleep(0.5)
                idle_cpu_s = time.process_time() - cpu_0
                idle_wall_s = time.perf_counter() - wall_0
                uses_native = bool(getattr(idle_mon, "_native_guard", None) is not None)
                uses_ll_hooks = bool(getattr(idle_mon, "_hooks_active", False))
                await idle_mon.stop()
                idle_cpu_pct = (idle_cpu_s / max(idle_wall_s, 1e-6)) * 100.0

                # 1b. Polling fallback (40 ms loop) idle CPU over 0.5s window
                poll_mon = UserControlMonitor(
                    memory=mem,
                    poll_interval_s=0.04,
                    get_cursor_pos_fn=lambda: (100, 100),
                    get_last_input_ms_fn=lambda: 1000,
                    get_async_key_state_fn=lambda _vk: 0,
                    enable_ll_hooks=False,
                )
                poll_mon.start(task_id="bench-poll-idle")
                p_cpu_0 = time.process_time()
                p_wall_0 = time.perf_counter()
                await asyncio.sleep(0.5)
                poll_idle_cpu_s = time.process_time() - p_cpu_0
                poll_idle_wall_s = time.perf_counter() - p_wall_0
                await poll_mon.stop()
                poll_idle_cpu_pct = (poll_idle_cpu_s / max(poll_idle_wall_s, 1e-6)) * 100.0

                # 2. Synthetic injected event filtering latency (10,000 events)
                mon = UserControlMonitor(
                    memory=mem,
                    get_cursor_pos_fn=lambda: (100, 100),
                    get_last_input_ms_fn=lambda: 1000,
                    get_async_key_state_fn=lambda _vk: 0,
                    enable_ll_hooks=False,
                )
                mon.start(task_id="bench-synth")
                try:
                    t0 = time.perf_counter()
                    for i in range(5000):
                        mon.process_ll_keyboard_event(
                            vk_code=0x41, flags=LLKHF_INJECTED, wparam=0x0100
                        )
                        mon.process_ll_mouse_event(
                            x=100 + (i % 50),
                            y=100 + (i % 50),
                            flags=LLMHF_INJECTED,
                            wparam=0x0200,
                        )
                    synth_ms = (time.perf_counter() - t0) * 1000.0
                finally:
                    await mon.stop()

                # 3. Physical event reaction latency (median over 50 trips)
                latencies_us: list[float] = []
                for idx in range(50):
                    m = UserControlMonitor(
                        memory=mem,
                        get_cursor_pos_fn=lambda: (100, 100),
                        get_last_input_ms_fn=lambda: 1000,
                        get_async_key_state_fn=lambda _vk: 0,
                        enable_ll_hooks=False,
                    )
                    ev = m.start(task_id=f"bench-phys-{idx}")
                    try:
                        t0_ns = time.perf_counter_ns()
                        m.process_ll_keyboard_event(vk_code=0x1B, flags=0, wparam=0x0100)
                        await asyncio.wait_for(ev.wait(), timeout=0.5)
                        latencies_us.append((time.perf_counter_ns() - t0_ns) / 1000.0)
                    finally:
                        await m.stop()

                latencies_us.sort()
                return {
                    "idle_cpu_pct": round(idle_cpu_pct, 4),
                    "poll_fallback_idle_cpu_pct": round(poll_idle_cpu_pct, 4),
                    "ll_hooks_active": uses_ll_hooks,
                    "native_guard_active": uses_native,
                    "synthetic_10k_events_ms": round(synth_ms, 3),
                    "synthetic_us_per_event": round((synth_ms * 1000.0) / 10_000, 3),
                    "physical_reaction_p50_us": round(latencies_us[len(latencies_us) // 2], 2),
                    "physical_reaction_p99_us": round(
                        latencies_us[int(0.99 * (len(latencies_us) - 1))], 2
                    ),
                }
            finally:
                mem.close()

    return asyncio.run(_run())


def bench_wakeword_glue() -> dict[str, Any]:
    from sushi.voice.wakeword import WAKE_FRAME_SAMPLES, WAKE_SAMPLE_RATE, WakeWordEngine

    class _NoopSess:
        def get_inputs(self) -> list[Any]:
            return []

        def run(self, _out: Any, _feed: dict[str, Any]) -> list[np.ndarray]:
            return [np.array([[0.01]], dtype=np.float32)]

    class _NoopMelSess:
        def run(self, _out: Any, feed: dict[str, Any]) -> list[np.ndarray]:
            _ = feed
            return [np.zeros((1, 1, 5, 32), dtype=np.float32)]

    class _NoopEmbSess:
        def run(self, _out: Any, _feed: dict[str, Any]) -> list[np.ndarray]:
            return [np.zeros((1, 1, 1, 96), dtype=np.float32)]

    engine = WakeWordEngine(
        melspec_session=_NoopMelSess(),
        embedding_session=_NoopEmbSess(),
        classifier_session=_NoopSess(),
    )
    # 400 x 80ms frames = 32 seconds of 16 kHz audio
    n_frames = 400
    sim_seconds = (n_frames * WAKE_FRAME_SAMPLES) / WAKE_SAMPLE_RATE
    frame_bytes = b"\x00\x00" * WAKE_FRAME_SAMPLES
    t_wall0 = time.perf_counter()
    t_cpu0 = time.process_time()
    for _ in range(n_frames):
        engine.process_speech_pcm(frame_bytes)
    cpu_s = time.process_time() - t_cpu0
    wall_ms = (time.perf_counter() - t_wall0) * 1000.0
    return {
        "frames_80ms": n_frames,
        "sim_seconds": sim_seconds,
        "wall_ms": round(wall_ms, 3),
        "cpu_pct_of_realtime": round((cpu_s / sim_seconds) * 100.0, 4),
    }


def bench_fast_path() -> dict[str, Any]:
    from sushi.body.fast_path import FastPathRouter, OSHandlers
    from sushi.body.safety import SafetyGate

    async def _run() -> dict[str, Any]:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            mem = _make_memory(Path(tmp))
            try:
                gate = SafetyGate(mem)
                vol = [50]
                handlers = OSHandlers(
                    now_fn=lambda: datetime(2026, 12, 1, 14, 30, tzinfo=UTC),
                    battery_fn=lambda: (80, True, None),
                    cpu_percent_fn=lambda: 12.0,
                    ram_percent_fn=lambda: 40.0,
                    get_volume_fn=lambda: vol[0],
                    set_volume_fn=lambda v: vol.__setitem__(0, v) or v,
                    set_mute_fn=lambda m: m,
                    launch_app_fn=lambda a: f"Launched {a}",
                    focus_window_fn=lambda t: t,
                )
                router = FastPathRouter(safety_gate=gate, handlers=handlers)
                queries = [
                    "what time is it",
                    "today's date",
                    "battery status",
                    "25 * 4",
                    "set volume 60",
                    "open notepad",
                    "explain quantum gravity",
                ]
                latencies_ms: list[float] = []
                for idx in range(1000):
                    q = queries[idx % len(queries)]
                    t0 = time.perf_counter_ns()
                    await router.handle(q)
                    latencies_ms.append((time.perf_counter_ns() - t0) / 1_000_000.0)
                gate.close()
                latencies_ms.sort()
                return {
                    "queries": 1000,
                    "p50_ms": round(latencies_ms[499], 4),
                    "p99_ms": round(latencies_ms[989], 4),
                }
            finally:
                mem.close()

    return asyncio.run(_run())


def bench_honeytoken(*, allow_native: bool = True) -> dict[str, Any]:
    if not allow_native:
        return {"available": False}
    try:
        import sushi_native
    except ImportError:
        return {"available": False}
    ht_mod = getattr(sushi_native, "honeytoken", None)
    if ht_mod is None:
        return {"available": False}
    scanner_cls = getattr(ht_mod, "HoneytokenScanner", None) or getattr(
        ht_mod, "NativeHoneytokenScanner", None
    )
    if scanner_cls is None:
        return {"available": False}
    scanner = scanner_cls(["HONEY_TOKEN_ALPHA_998877", "HONEY_TOKEN_BETA_665544"])
    payload = ("normal assistant context and tool output line. " * 350)  # ~16 KB
    t0 = time.perf_counter_ns()
    for _ in range(1000):
        _ = scanner.scan(payload)
    elapsed_ms = (time.perf_counter_ns() - t0) / 1_000_000.0
    hit = scanner.scan(payload + " leaked HONEY_TOKEN_ALPHA_998877 end")
    return {
        "available": True,
        "1000_scans_16kb_ms": round(elapsed_ms, 3),
        "us_per_16kb_scan": round((elapsed_ms * 1000.0) / 1000.0, 3),
        "hit_detected": bool(hit),
    }


def measure_live_server_rss_mb() -> float:
    from fastapi.testclient import TestClient

    from sushi.core.config import SushiConfig, SushiMode
    from sushi.core.router import LLMRouter
    from sushi.server.app import create_app

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        mem = _make_memory(root)
        try:
            cfg = SushiConfig(
                mode=SushiMode.LOCAL,
                data_dir=root / "data",
                config_dir=root / "config",
                app_secret="bench-secret-123456",
                wake_enabled=False,
                tray_enabled=False,
                cron_enabled=False,
            )
            router = LLMRouter(cfg)
            app = create_app(cfg, memory=mem, router=router)
            with TestClient(app) as client:
                resp = client.get("/api/health")
                if resp.status_code != 200:
                    raise RuntimeError(f"/api/health returned {resp.status_code}")
                rss_mb = psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
            return round(rss_mb, 2)
        finally:
            mem.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark Sushi Stage 5 hot paths.")
    parser.add_argument("--python-only", action="store_true", help="Force pure-Python paths.")
    parser.add_argument("--json-out", type=Path, default=None, help="Write JSON report.")
    args = parser.parse_args()

    import logging

    logging.getLogger("sushi.body.user_control").setLevel(logging.ERROR)
    if args.python_only:
        os.environ["SUSHI_DISABLE_RUST_NATIVE"] = "1"

    try:
        import sushi_native  # noqa: F401

        rust_loaded = not args.python_only
    except ImportError:
        rust_loaded = False

    report = {
        "mode": "python_only" if not rust_loaded else "rust_native",
        "clap_vad": bench_clap_vad(),
        "user_control": bench_user_control(),
        "wakeword_glue": bench_wakeword_glue(),
        "fast_path": bench_fast_path(),
        "honeytoken": bench_honeytoken(allow_native=rust_loaded),
        "live_server_rss_mb": measure_live_server_rss_mb(),
    }
    print(json.dumps(report, indent=2))
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
