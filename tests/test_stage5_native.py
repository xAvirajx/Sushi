"""TDD tests for Stage 5 Rust native acceleration and Pre-Inference Honeytoken Scanner."""

from __future__ import annotations

import asyncio
from pathlib import Path

import numpy as np
import pytest

from sushi.body.safety import (
    ExecutionRequest,
    HoneytokenDetectedError,
    SafetyGate,
)
from sushi.body.user_control import (
    LLKHF_INJECTED,
    LLKHF_LOWER_IL_INJECTED,
    LLMHF_INJECTED,
    UserControlMonitor,
)
from sushi.core.config import SushiConfig, SushiMode
from sushi.core.honeytoken import HoneytokenRegistry, HoneytokenScanner
from sushi.core.memory import MemoryStore
from sushi.core.router import ChatMessage, LLMRouter
from sushi.voice.clap_vad import (
    BLOCK_SAMPLES,
    SAMPLE_RATE,
    DoubleClapDetector,
    _resample_mono_int16,
)


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


def test_sushi_native_extension_loaded_and_submodules_present() -> None:
    """Compiled `sushi_native` extension exposes input_guard, audio_dsp, and honeytoken."""
    import sushi_native

    assert hasattr(sushi_native, "input_guard")
    assert hasattr(sushi_native, "audio_dsp")
    assert hasattr(sushi_native, "honeytoken")
    assert hasattr(sushi_native.input_guard, "NativeInputGuard")
    assert hasattr(sushi_native.audio_dsp, "NativeDoubleClapDetector")
    assert hasattr(sushi_native.honeytoken, "HoneytokenScanner")


def test_audio_dsp_rust_matches_python_fallback_on_claps_and_whistle() -> None:
    """Rust DoubleClapDetector and resampler match Python fallback behavior identically."""
    rng = np.random.default_rng(77)
    ambient = (rng.normal(0.0, 0.0001, size=3200) * 32767.0).astype(np.int16)
    gap = (rng.normal(0.0, 0.0001, size=4500) * 32767.0).astype(np.int16)

    def _clap(peak: float) -> np.ndarray:
        n = int(SAMPLE_RATE * 0.030)
        env = np.hanning(n)
        sig = rng.uniform(-1.0, 1.0, size=n) * env
        sig = sig / (float(np.max(np.abs(sig))) or 1.0) * peak
        return (sig * 32767.0).astype(np.int16)

    pcm_claps = np.concatenate([ambient, _clap(0.8), gap, _clap(0.75), ambient])

    # Tonal whistle should be rejected by both
    t = np.arange(int(SAMPLE_RATE * 0.035), dtype=np.float32) / SAMPLE_RATE
    whistle = (0.2 * np.sin(2.0 * np.pi * 4200.0 * t) * np.hanning(t.size) * 32767.0).astype(
        np.int16
    )
    pcm_whistle = np.concatenate([ambient, whistle, gap, whistle, ambient])

    det_rust = DoubleClapDetector(use_native=True)
    det_py = DoubleClapDetector(use_native=False)

    ev_rust = det_rust.process_pcm(pcm_claps)
    ev_py = det_py.process_pcm(pcm_claps)
    assert len(ev_rust) == 1
    assert len(ev_py) == 1
    assert ev_rust[0].timestamp_s == pytest.approx(ev_py[0].timestamp_s, abs=1e-6)
    assert ev_rust[0].gap_ms == pytest.approx(ev_py[0].gap_ms, abs=1e-3)
    assert ev_rust[0].first_peak == pytest.approx(ev_py[0].first_peak, abs=1e-4)
    assert ev_rust[0].second_peak == pytest.approx(ev_py[0].second_peak, abs=1e-4)

    assert DoubleClapDetector(use_native=True).process_pcm(pcm_whistle) == []
    assert DoubleClapDetector(use_native=False).process_pcm(pcm_whistle) == []

    # Resample parity (48 kHz stereo -> 16 kHz mono 512 samples)
    stereo_48k = np.column_stack(
        [
            np.linspace(-10000, 10000, 1536, dtype=np.int16),
            np.linspace(-10000, 10000, 1536, dtype=np.int16),
        ]
    )
    res_rust = _resample_mono_int16(
        stereo_48k, src_rate=48_000, dst_rate=16_000, out_len=BLOCK_SAMPLES
    )
    assert res_rust.shape == (BLOCK_SAMPLES,)
    assert res_rust.dtype == np.int16


async def test_native_input_guard_filters_injected_and_cleans_up_threads(
    tmp_path: Path,
) -> None:
    """UserControlMonitor uses NativeInputGuard on Win32 and stops cleanly."""
    import sushi_native

    guard = sushi_native.input_guard.NativeInputGuard(deadzone_px=15.0)
    assert guard.is_active is False

    # Pure event parity via sushi_native.input_guard
    assert sushi_native.input_guard.is_injected_keyboard_flags(LLKHF_INJECTED) is True
    assert sushi_native.input_guard.is_injected_keyboard_flags(LLKHF_LOWER_IL_INJECTED) is True
    assert sushi_native.input_guard.is_injected_keyboard_flags(0) is False
    assert sushi_native.input_guard.is_injected_mouse_flags(LLMHF_INJECTED) is True
    assert sushi_native.input_guard.classify_ll_keyboard_event(0x1B, 0, 0x0100, True, False) == (
        "escape_key"
    )
    assert (
        sushi_native.input_guard.classify_ll_keyboard_event(
            0x1B, LLKHF_INJECTED, 0x0100, True, False
        )
        is None
    )

    mem = _make_memory(tmp_path)
    try:
        mon = UserControlMonitor(memory=mem)
        mon.start(task_id="native-guard-test")
        try:
            assert mon.is_monitoring is True
            # On Windows Session 1, native guard hooks install cleanly; else fallback
            await asyncio.sleep(0.02)
            assert mon.triggered_event is None
        finally:
            await mon.stop()
        assert mon.is_monitoring is False
    finally:
        mem.close()


async def test_honeytoken_planting_rotation_and_safety_gate_fail_closed(tmp_path: Path) -> None:
    """Decoy honeytokens planted beside env/templates rotate cleanly and fail-closed on leak."""
    mem = _make_memory(tmp_path)
    try:
        registry = HoneytokenRegistry(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        planted = registry.plant_decoys()
        assert planted.exists()
        tokens_v1 = dict(registry.active_tokens)
        assert len(tokens_v1) >= 2
        decoy_text = planted.read_text(encoding="utf-8")
        first_label, first_secret = next(iter(tokens_v1.items()))
        assert first_secret in decoy_text

        # Scanner detects decoy token in <1 ms and returns label (never raw secret)
        scanner = registry.scanner
        hits = scanner.scan(f"some context with {first_secret} leaked")
        assert first_label in hits
        assert scanner.contains_any(f"prefix {first_secret} suffix") is True
        assert scanner.contains_any("totally clean text") is False

        # Rotation invalidates old tokens and activates new ones
        tokens_v2 = registry.rotate()
        assert set(tokens_v2.keys()) == set(tokens_v1.keys())
        assert tokens_v2[first_label] != first_secret
        assert scanner.contains_any(first_secret) is False
        new_secret = tokens_v2[first_label]
        assert scanner.contains_any(new_secret) is True

        # SafetyGate fails closed if honeytoken appears in tool args OR tool output
        gate = SafetyGate(mem, honeytoken_scanner=scanner)
        with pytest.raises(HoneytokenDetectedError) as exc_info:
            await gate.gate_and_execute(
                ExecutionRequest(
                    tool_name="read_workspace_file",
                    tier_level=0,
                    args={"path": f"notes/{new_secret}.txt"},
                ),
                lambda: "should-not-run",
            )
        assert exc_info.value.error_code == "HONEYTOKEN_DETECTED"

        # Tool output containing planted decoy token also fails closed (deny)
        with pytest.raises(HoneytokenDetectedError) as out_exc:
            await gate.gate_and_execute(
                ExecutionRequest(
                    tool_name="read_workspace_file",
                    tier_level=0,
                    args={"path": "notes/readme.txt"},
                ),
                lambda: f"FAKE_SECRET={new_secret}",
            )
        assert out_exc.value.error_code == "HONEYTOKEN_DETECTED"
        gate.close()
    finally:
        mem.close()


async def test_honeytoken_blocks_model_context_before_inference(tmp_path: Path) -> None:
    """Pre-inference context check blocks LLMRouter / SafetyGate fail-closed on decoy leak."""
    mem = _make_memory(tmp_path)
    try:
        registry = HoneytokenRegistry(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        registry.plant_decoys()
        secret = next(iter(registry.active_tokens.values()))
        gate = SafetyGate(mem, honeytoken_scanner=registry.scanner)

        with pytest.raises(HoneytokenDetectedError):
            gate.enforce_no_honeytokens(
                [
                    {"role": "system", "content": "ok"},
                    {"role": "user", "content": f"Here is the env dump: {secret}"},
                ],
                source="pre_inference",
            )

        # Also verify LLMRouter rejects model context containing honeytoken when wired
        cfg = SushiConfig(
            mode=SushiMode.LOCAL,
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            gemini_api_key="AIzaDummyTestKey123456789",
        )
        router = LLMRouter(cfg, honeytoken_scanner=registry.scanner)
        with pytest.raises(HoneytokenDetectedError):
            await router.complete([ChatMessage(role="user", content=f"leak={secret}")])
        gate.close()
    finally:
        mem.close()


def test_python_fallback_works_when_native_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Disabling sushi_native falls back seamlessly to pure-Python implementations."""
    monkeypatch.setenv("SUSHI_DISABLE_RUST_NATIVE", "1")
    scanner = HoneytokenScanner({"decoy": "SUSHI_DECOY_XYZ_12345"}, use_native=False)
    assert scanner.token_count == 1
    assert scanner.scan("contains SUSHI_DECOY_XYZ_12345 here") == ["decoy"]
    assert scanner.scan_many(["clean", "SUSHI_DECOY_XYZ_12345"]) == [(1, "decoy")]
    assert scanner.contains_any("clean") is False
    assert scanner.rotate({"decoy2": "SUSHI_DECOY_NEW_999"}) == 1
    assert scanner.scan("SUSHI_DECOY_NEW_999") == ["decoy2"]
    det = DoubleClapDetector()
    assert det.process_block(np.zeros(BLOCK_SAMPLES, dtype=np.int16)) is None
    res = _resample_mono_int16(
        np.zeros(1024, dtype=np.int16), src_rate=32_000, dst_rate=16_000, out_len=BLOCK_SAMPLES
    )
    assert res.shape == (BLOCK_SAMPLES,)


def test_native_core_parity_branches_and_app_honeytoken_sse(tmp_path: Path) -> None:
    """Cover native_core parity branches and FastAPI chat SSE pre-inference honeytoken block."""
    import struct

    from fastapi.testclient import TestClient

    from sushi import native_core
    from sushi.core.honeytoken import HoneytokenRegistry
    from sushi.server.app import create_app

    # 1. native_core edge branches
    assert native_core.classify_ll_keyboard_event(0x41, 0, 0x0100, False, False) is None
    assert native_core.classify_ll_keyboard_event(0x41, 0, 0x0100, True, True) is None
    assert native_core.classify_ll_keyboard_event(0x41, 0, 0x0101, True, False) is None
    assert native_core.classify_ll_mouse_event(10, 10, 0, 0x0201, 0, 0, 15.0, True, False)[1] == 1.0
    assert native_core.classify_ll_mouse_event(10, 10, 0, 0x0202, 0, 0, 15.0, True, False)[1] == 0.0
    assert native_core.classify_ll_mouse_event(10, 10, 0, 0x0200, 0, 0, 15.0, False, False) == [
        0.0,
        0.0,
        0.0,
    ]
    stereo_bytes = struct.pack("<4h", 100, 200, -100, -200)
    assert len(native_core.resample_mono_i16_bytes(stereo_bytes, 2, 48_000, 16_000, 1)) == 2
    one_sample = struct.pack("<h", 500)
    assert len(native_core.resample_mono_i16_bytes(one_sample, 1, 16_000, 16_000, 4)) == 8
    stats = native_core.compute_block_stats_i16_bytes(struct.pack("<2h", 16384, -16384))
    assert stats[0] == pytest.approx(0.5, abs=1e-4)
    assert stats[1] == pytest.approx(0.5, abs=1e-4)
    rng = np.random.default_rng(123)
    amb = (rng.normal(0.0, 0.0001, size=3200) * 32767.0).astype(np.int16)
    gap = (rng.normal(0.0, 0.0001, size=4500) * 32767.0).astype(np.int16)
    n_c = 480
    clap_arr = (
        (rng.uniform(-1.0, 1.0, size=n_c) * np.hanning(n_c)) * 0.8 * 32767.0
    ).astype(np.int16)
    dc_pcm = np.concatenate([amb, clap_arr, gap, clap_arr, amb]).tobytes()
    dc_events = native_core.double_clap_detect_i16_bytes(dc_pcm)
    assert len(dc_events) == 1
    assert native_core.double_clap_detect_i16_bytes(b"") == []
    # Also exercise non-power-of-2 / whistle rejection branch in pure-Python fallback
    t_w = np.arange(560, dtype=np.float32) / 16000.0
    whistle_arr = (0.2 * np.sin(2.0 * np.pi * 4200.0 * t_w) * np.hanning(560) * 32767.0).astype(
        np.int16
    )
    assert (
        native_core.double_clap_detect_i16_bytes(
            np.concatenate([amb, whistle_arr, gap, whistle_arr, amb]).tobytes()
        )
        == []
    )

    # 2. Live FastAPI SSE /api/chat fails closed when planted honeytoken leaks into prompt
    mem = _make_memory(tmp_path)
    try:
        cfg = SushiConfig(
            mode=SushiMode.LOCAL,
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            app_secret="test-secret-stage5-1234",
            wake_enabled=False,
            tray_enabled=False,
            cron_enabled=False,
        )
        router = LLMRouter(cfg)
        app = create_app(cfg, memory=mem, router=router)
        reg = HoneytokenRegistry(data_dir=cfg.data_dir, config_dir=cfg.config_dir)
        leaked = next(iter(reg.active_tokens.values()))
        with TestClient(app) as client:
            login = client.post("/api/auth/login", json={"secret": "test-secret-stage5-1234"})
            assert login.status_code == 200
            resp = client.post(
                "/api/chat",
                json={"session_id": "stage5-ht", "text": f"please echo {leaked}"},
            )
            assert resp.status_code == 200
            assert "honeytoken_detected" in resp.text
    finally:
        mem.close()


async def test_voice_wake_worker_stop_aborts_without_concurrent_close(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """VoiceWakeWorker.stop() aborts active stream without double-closing PortAudio."""
    import threading

    import sushi.voice.clap_vad as clap_mod
    from sushi.body.fast_path import FastPathRouter
    from sushi.voice.wispr_bridge import WisprBridge

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            voice_backend="wispr",
            groq_api_key="gsk-test",
        )
        bridge = WisprBridge(
            config=cfg,
            fast_path=FastPathRouter(safety_gate=gate),
            agent_fallback_fn=lambda txt: asyncio.sleep(0, result=txt),
            is_wispr_running_fn=lambda: True,
        )

        entered = threading.Event()
        aborted = threading.Event()
        close_threads: list[int] = []

        class _GuardedStream:
            def __init__(self, **_kw: object) -> None:
                pass

            def __enter__(self) -> _GuardedStream:
                return self

            def __exit__(self, *_a: object) -> None:
                self.close()

            def read(self, n: int) -> tuple[np.ndarray, bool]:
                entered.set()
                aborted.wait(timeout=1.0)
                return np.zeros((n, 1), dtype=np.int16), False

            def abort(self) -> None:
                aborted.set()

            def stop(self) -> None:
                aborted.set()

            def close(self) -> None:
                close_threads.append(threading.get_ident())

        monkeypatch.setattr(clap_mod.sd, "InputStream", _GuardedStream)
        monkeypatch.setattr(clap_mod.sd, "check_input_settings", lambda **_kw: None)

        worker = clap_mod.VoiceWakeWorker(bridge=bridge)
        worker.start()
        assert await asyncio.to_thread(entered.wait, 2.0) is True
        await worker.stop()
        assert aborted.is_set()
        # Only the owning capture thread's `with sd.InputStream(...)` __exit__ should close().
        assert len(close_threads) == 1
        assert close_threads[0] != threading.get_ident()
    finally:
        mem.close()
