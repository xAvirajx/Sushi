"""Red-first TDD tests for Slice 2: AudioBus, ONNX WakeWordEngine, Reaper & Offline STT/TTS."""

from __future__ import annotations

import asyncio
import io
import json
import sys
import wave
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest

from sushi.body.fast_path import FastPathRouter, OSHandlers
from sushi.body.safety import SafetyGate
from sushi.body.watchdog import WatchdogSupervisor
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore

SAMPLE_RATE = 16_000


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


def _pcm_to_wav_bytes(samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.astype(np.int16).tobytes())
    return buf.getvalue()


async def test_audio_bus_upstream_vad_preroll_and_single_stream() -> None:
    """AudioBus gates WakeWordEngine upstream (~0 silence calls) and flushes 1.5s pre-roll."""
    from sushi.voice.audio_bus import AudioBus, AudioBusMode
    from sushi.voice.clap_vad import BLOCK_SAMPLES, SileroVadGate
    from sushi.voice.wakeword import WakeDetection

    class _FakeVadSession:
        def run(self, _names: Any, feed: dict[str, Any]) -> list[np.ndarray]:
            chunk = feed["input"][:, 64:]
            energy = float(np.sqrt(np.mean(chunk**2)))
            prob = 0.9 if energy > 0.12 else 0.02
            return [np.array([[prob]], dtype=np.float32), feed["state"]]

    class _CountingWakeEngine:
        def __init__(self) -> None:
            self.calls = 0
            self.received_samples = 0

        @property
        def is_model_loaded(self) -> bool:
            return True

        def process_speech_pcm(self, pcm_int16: bytes) -> WakeDetection | None:
            self.calls += 1
            self.received_samples += len(pcm_int16) // 2
            if self.calls == 2:
                return WakeDetection(keyword="hey_sushi", confidence=0.91, timestamp_s=1.0)
            return None

    t = np.arange(BLOCK_SAMPLES, dtype=np.float32) / SAMPLE_RATE
    speech_blk = (0.5 * np.sin(2.0 * np.pi * 220.0 * t) * 32767.0).astype(np.int16)
    silent_blk = np.zeros(BLOCK_SAMPLES, dtype=np.int16)

    # 30 silent blocks (~1s) -> 0 wake engine calls! Then 6 speech blocks -> pre-roll + wake trigger
    source_blocks = [silent_blk for _ in range(30)] + [speech_blk for _ in range(6)]
    vad = SileroVadGate(session=_FakeVadSession())
    wake = _CountingWakeEngine()
    detections: list[WakeDetection] = []

    bus = AudioBus(
        vad_gate=vad,
        wake_engine=wake,
        block_source=lambda: iter(source_blocks),
        on_wake_word=lambda det: detections.append(det),
    )

    try:
        # Silent phase alone triggers 0 WakeWordEngine calls
        for _ in range(30):
            bus.process_input_block(silent_blk)
        assert await asyncio.to_thread(bus.wait_wake_idle, 2.0)
        assert wake.calls == 0

        # Speech onset flushes pre-roll + triggers wake detection
        for _ in range(6):
            bus.process_input_block(speech_blk)
        assert await asyncio.to_thread(bus.wait_wake_idle, 2.0)
        assert wake.calls >= 2
        assert len(detections) == 1
        assert detections[0].keyword == "hey_sushi"
        # Pre-roll flushed > 6 speech blocks worth of samples
        assert wake.received_samples > 6 * BLOCK_SAMPLES

        # GEMINI_LIVE mode pauses wake triggers while still streaming mic subscribers
        bus.set_mode(AudioBusMode.GEMINI_LIVE)
        before_calls = wake.calls
        for _ in range(6):
            bus.process_input_block(speech_blk)
        assert await asyncio.to_thread(bus.wait_wake_idle, 2.0)
        assert wake.calls == before_calls
    finally:
        await bus.stop()


def test_wakeword_engine_3stage_onnx_graceful_degradation_and_wav_fixture(tmp_path: Path) -> None:
    """WakeWordEngine runs 3-stage ONNX, applies cooldown, and degrades cleanly if model missing."""
    from sushi.voice.wakeword import WAKE_FRAME_SAMPLES, WakeWordEngine

    # 1. Missing model degrades gracefully (no crash, is_model_loaded=False, returns None)
    missing_engine = WakeWordEngine(model_path=tmp_path / "missing_hey_sushi.onnx")
    assert missing_engine.is_model_loaded is False
    assert missing_engine.process_speech_pcm(bytes(WAKE_FRAME_SAMPLES * 2)) is None

    # 2. 3-stage pipeline with fake ORT sessions + threshold + cooldown
    class _FakeMelOrt:
        def run(self, _out: Any, feed: dict[str, Any]) -> list[np.ndarray]:
            assert len(feed) == 1
            return [np.ones((1, 1, 8, 32), dtype=np.float32)]

    class _FakeEmbOrt:
        def run(self, _out: Any, feed: dict[str, Any]) -> list[np.ndarray]:
            assert len(feed) == 1
            return [np.ones((1, 1, 1, 96), dtype=np.float32)]

    class _FakeClsOrt:
        def __init__(self) -> None:
            self.scores = [0.2, 0.85, 0.90]
            self.idx = 0

        def run(self, _out: Any, feed: dict[str, Any]) -> list[np.ndarray]:
            assert len(feed) == 1
            s = self.scores[min(self.idx, len(self.scores) - 1)]
            self.idx += 1
            return [np.array([[s]], dtype=np.float32)]

    now_box = [10.0]
    engine = WakeWordEngine(
        model_path=tmp_path / "hey_sushi.onnx",
        melspec_session=_FakeMelOrt(),
        embedding_session=_FakeEmbOrt(),
        classifier_session=_FakeClsOrt(),
        threshold=0.5,
        cooldown_s=2.0,
        clock=lambda: now_box[0],
    )
    assert engine.is_model_loaded is True

    frame_bytes = np.ones(WAKE_FRAME_SAMPLES, dtype=np.int16).tobytes()
    assert engine.process_speech_pcm(frame_bytes) is None  # score 0.2 < 0.5
    det1 = engine.process_speech_pcm(frame_bytes)  # score 0.85 >= 0.5
    assert det1 is not None and det1.confidence == pytest.approx(0.85)
    # Within 2.0s cooldown -> suppressed even at score 0.90
    now_box[0] = 10.5
    assert engine.process_speech_pcm(frame_bytes) is None
    # After cooldown -> triggers again
    now_box[0] = 12.5
    det2 = engine.process_speech_pcm(frame_bytes)
    assert det2 is not None

    # 3. Verify synthetic hey_sushi_sample.wav fixture is valid 16kHz mono PCM
    fixture = Path(__file__).resolve().parent / "fixtures" / "hey_sushi_sample.wav"
    assert fixture.is_file()
    with wave.open(str(fixture), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getframerate() == 16_000
        assert wf.getsampwidth() == 2


async def test_idle_model_reaper_mutual_exclusion_ttl_and_watchdog_hook(tmp_path: Path) -> None:
    """IdleModelReaper kills opposite speech worker before spawn, reaps on TTL & soft_reap."""
    from sushi.voice.reaper import IdleModelReaper, SpeechWorkerKind

    spawned: list[tuple[SpeechWorkerKind, int]] = []
    killed_pids: list[int] = []
    next_pid = [1000]

    class _FakeProc:
        def __init__(self, kind: SpeechWorkerKind) -> None:
            next_pid[0] += 1
            self.pid = next_pid[0]
            self.kind = kind
            self.returncode: int | None = None
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO()
            spawned.append((kind, self.pid))

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            self.returncode = 0
            killed_pids.append(self.pid)

        def kill(self) -> None:
            self.returncode = -9

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            self.returncode = 0
            return 0

    reaper = IdleModelReaper(
        idle_ttl_s=0.08,
        process_factory=lambda kind: _FakeProc(kind),
        kill_fn=lambda pid: killed_pids.append(pid) or True,
    )

    stt_proc = await reaper.acquire(SpeechWorkerKind.STT)
    assert reaper.active_kind == SpeechWorkerKind.STT
    assert stt_proc.pid not in killed_pids

    # Spawning TTS MUST kill STT first (strict mutual exclusion)
    tts_proc = await reaper.acquire(SpeechWorkerKind.TTS)
    assert reaper.active_kind == SpeechWorkerKind.TTS
    assert stt_proc.pid in killed_pids
    assert tts_proc.pid not in killed_pids

    # TTL automatically reaps idle worker back to NONE (0 MB worker RSS)
    deadline = asyncio.get_running_loop().time() + 2.0
    while (
        reaper.active_kind != SpeechWorkerKind.NONE
        and asyncio.get_running_loop().time() < deadline
    ):
        await asyncio.sleep(0.01)
    assert tts_proc.pid in killed_pids
    assert reaper.active_kind == SpeechWorkerKind.NONE

    # WatchdogSupervisor._run_soft_reap() invokes IdleModelReaper.kill_all()
    stt2 = await reaper.acquire(SpeechWorkerKind.STT)
    cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
    sup = WatchdogSupervisor(
        cfg,
        rss_fn=lambda _pid: 1100.0,
        soft_reap_fn=reaper.kill_all,
    )
    snap = await sup.poll_once(12345)
    assert snap.action_taken == "soft_reap"
    assert stt2.pid in killed_pids
    assert reaper.active_kind == SpeechWorkerKind.NONE


async def test_offline_stt_local_tts_barge_in_and_wispr_fallback_chain(tmp_path: Path) -> None:
    """OfflineSttEngine, LocalTtsEngine (<30ms barge-in), and Wispr->Groq->local_whisper work."""
    from sushi.presence.pill import PresencePill
    from sushi.voice.audio_bus import AudioBus
    from sushi.voice.stt_engine import OfflineSttEngine
    from sushi.voice.tts_engine import LocalTtsEngine, PcmChunk
    from sushi.voice.wispr_bridge import WisprBridge

    # 1. OfflineSttEngine uses worker/reaper & unloads cleanly
    unloaded = [False]
    stt = OfflineSttEngine(
        config=SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config"),
        worker_transcribe_fn=lambda wav, lang: f"what is the current time ({lang}:{len(wav)})",
        on_unload=lambda: unloaded.__setitem__(0, True),
    )
    fixture_path = Path(__file__).resolve().parent / "fixtures" / "hey_sushi_sample.wav"
    fixture_bytes = fixture_path.read_bytes()
    transcript = await stt.transcribe(fixture_bytes, language="en")
    assert "what is the current time" in transcript
    await stt.unload()
    assert unloaded[0] is True

    # 2. LocalTtsEngine + AudioBus barge-in drains playback within < 30 ms
    flushed_calls: list[str] = []

    class _FakeOutputBackend:
        def start(self, sample_rate: int) -> None:
            del sample_rate

        def write(self, pcm_int16: bytes) -> None:
            del pcm_int16

        def flush(self) -> float:
            flushed_calls.append("flush")
            return 12.5

        def close(self) -> None:
            flushed_calls.append("close")

    bus = AudioBus(output_backend=_FakeOutputBackend(), block_source=lambda: iter(()))

    first_chunk_ev = asyncio.Event()

    async def _slow_synth(text: str, cancel_ev: asyncio.Event) -> Any:
        del text
        for idx in range(20):
            if cancel_ev.is_set():
                return
            yield PcmChunk(pcm_int16=b"\x01\x00" * 320, sample_rate=16_000)
            if idx == 0:
                first_chunk_ev.set()
            await asyncio.sleep(0.02)

    tts = LocalTtsEngine(
        config=SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config"),
        stream_fn=_slow_synth,
        audio_bus=bus,
    )
    cancel_ev = asyncio.Event()
    speak_task = asyncio.create_task(
        tts.speak("Hello Boss, running offline TTS.", cancel_event=cancel_ev)
    )
    await asyncio.wait_for(first_chunk_ev.wait(), timeout=1.0)
    t0 = asyncio.get_running_loop().time()
    barge_ev = tts.barge_in(reason="pill_stop", cancel_event=cancel_ev)
    barge_ms = (asyncio.get_running_loop().time() - t0) * 1000.0
    await speak_task
    assert barge_ms < 30.0
    assert barge_ev.reason == "pill_stop"
    assert "flush" in flushed_calls

    # 3. WisprBridge uses PresencePill (zero Tkinter) and falls back Wispr->Groq->local_whisper
    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    try:
        fp = FastPathRouter(safety_gate=gate, handlers=OSHandlers())
        pill = PresencePill(headless=True)

        class _OfflineStub:
            async def transcribe(self, wav_bytes: bytes, *, language: str = "en") -> str:
                del wav_bytes, language
                return "what is the current time"

            async def unload(self) -> None:
                return None

        cfg = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            voice_backend="wispr",
            groq_api_key="gsk-failing-key",
        )
        bridge = WisprBridge(
            config=cfg,
            fast_path=fp,
            presence_pill=pill,
            is_wispr_running_fn=lambda: False,
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(503, text="offline"))
            ),
            offline_stt_engine=_OfflineStub(),
        )
        res = await bridge.capture_and_route(wav_bytes=fixture_bytes)
        assert res.backend == "local_whisper"
        assert res.fallback_used is True
        assert res.fast_path is not None and res.fast_path.matched is True
        pill.close()
    finally:
        gate.close()
        mem.close()


def test_download_voice_models_cli_check_and_wakeword_docs(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """download_voice_models.py --check reports missing models cleanly & training doc exists."""
    import subprocess

    doc = Path(__file__).resolve().parent.parent / "docs" / "hey_sushi_wakeword_training.md"
    assert doc.is_file()
    doc_txt = doc.read_text(encoding="utf-8")
    assert "hey_sushi.onnx" in doc_txt

    script = Path(__file__).resolve().parent.parent / "scripts" / "download_voice_models.py"
    assert script.is_file()
    proc = subprocess.run(
        [sys.executable, str(script), "--models-dir", str(tmp_path), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    out = json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else proc.stdout
    assert "silero_vad.onnx" in str(out)
    assert isinstance(out, dict) and out.get("hey_sushi.onnx") == "optional_untrained"

    # Base models OK + optional hey_sushi.onnx absent -> --check exits 0 cleanly; log hint
    import importlib.util
    import logging

    from sushi.voice.wakeword import WakeWordEngine

    spec = importlib.util.spec_from_file_location("download_voice_models", script)
    assert spec is not None and spec.loader is not None
    dl_mod = importlib.util.module_from_spec(spec)
    sys.modules["download_voice_models"] = dl_mod
    try:
        spec.loader.exec_module(dl_mod)

        base_dir = tmp_path / "base_only"
        base_dir.mkdir()
        (base_dir / "silero_vad.onnx").write_bytes(b"ok-vad")
        monkeypatch_list = (
            dl_mod.VoiceModelSpec("silero_vad.onnx", "https://example/vad.onnx", 4, None),
        )
        orig_specs = dl_mod.DEFAULT_VOICE_MODELS
        dl_mod.DEFAULT_VOICE_MODELS = monkeypatch_list
        try:
            orig_argv = sys.argv
            sys.argv = ["download_voice_models.py", "--models-dir", str(base_dir), "--check"]
            try:
                assert dl_mod.main() == 0
            finally:
                sys.argv = orig_argv
        finally:
            dl_mod.DEFAULT_VOICE_MODELS = orig_specs
    finally:
        sys.modules.pop("download_voice_models", None)

    with caplog.at_level(logging.WARNING, logger="sushi.voice.wakeword"):
        eng = WakeWordEngine(model_path=base_dir / "hey_sushi.onnx")
        assert eng.is_model_loaded is False
    assert any(
        "hey_sushi_wakeword_training.md" in r.getMessage() for r in caplog.records
    )
