"""TDD tests with synthetic WAV fixtures for Slice 6: Double-Clap DSP, Silero VAD & Wispr/Groq."""

from __future__ import annotations

import io
import wave
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest

from sushi.body.fast_path import FastPathRouter, OSHandlers
from sushi.body.safety import SafetyGate
from sushi.core.config import BannedModelError, SushiConfig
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


def _make_clap_impulse(duration_ms: float = 30.0, peak: float = 0.8) -> np.ndarray:
    n = int(SAMPLE_RATE * duration_ms / 1000.0)
    rng = np.random.default_rng(42)
    envelope = np.hanning(n)
    wave_f32 = rng.uniform(-1.0, 1.0, size=n) * envelope
    max_abs = float(np.max(np.abs(wave_f32))) or 1.0
    wave_f32 = (wave_f32 / max_abs) * peak
    return (wave_f32 * 32767.0).astype(np.int16)


def _silence(duration_ms: float) -> np.ndarray:
    return np.zeros(int(SAMPLE_RATE * duration_ms / 1000.0), dtype=np.int16)


def _sustained_speech(duration_ms: float = 320.0, peak: float = 0.65) -> np.ndarray:
    n = int(SAMPLE_RATE * duration_ms / 1000.0)
    t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
    sig = peak * np.sin(2.0 * np.pi * 220.0 * t)
    return (sig * 32767.0).astype(np.int16)


def test_double_clap_dsp_positive_negative_and_cooldown() -> None:
    """Synthetic WAVs verify double-clap positive, chatter/slow/speech rejects, and cooldown."""
    from sushi.voice.clap_vad import DoubleClapDetector

    # 1. Positive: two 30ms claps spaced 300ms apart
    detector = DoubleClapDetector()
    pos_pcm = np.concatenate(
        [
            _silence(160),
            _make_clap_impulse(30, 0.8),
            _silence(300),
            _make_clap_impulse(30, 0.78),
            _silence(200),
        ]
    )
    pos_events = detector.process_wav_bytes(_pcm_to_wav_bytes(pos_pcm))
    assert len(pos_events) == 1
    assert 150.0 <= pos_events[0].gap_ms <= 700.0

    # 2. Negative: single clap
    detector_single = DoubleClapDetector()
    single_pcm = np.concatenate([_silence(160), _make_clap_impulse(30, 0.8), _silence(900)])
    assert detector_single.process_wav_bytes(_pcm_to_wav_bytes(single_pcm)) == []

    # 3. Negative: rapid keyboard chatter (80ms gap < 150ms)
    detector_kbd = DoubleClapDetector()
    kbd_pcm = np.concatenate(
        [
            _silence(160),
            _make_clap_impulse(20, 0.75),
            _silence(80),
            _make_clap_impulse(20, 0.75),
            _silence(80),
            _make_clap_impulse(20, 0.75),
            _silence(300),
        ]
    )
    assert detector_kbd.process_wav_bytes(_pcm_to_wav_bytes(kbd_pcm)) == []

    # 4. Negative: slow knock (900ms gap > 700ms)
    detector_slow = DoubleClapDetector()
    slow_pcm = np.concatenate(
        [
            _silence(160),
            _make_clap_impulse(30, 0.8),
            _silence(900),
            _make_clap_impulse(30, 0.8),
            _silence(200),
        ]
    )
    assert detector_slow.process_wav_bytes(_pcm_to_wav_bytes(slow_pcm)) == []

    # 5. Negative: sustained 320ms speech/hum (> 90ms impulse duration)
    detector_speech = DoubleClapDetector()
    speech_pcm = np.concatenate(
        [
            _silence(160),
            _sustained_speech(320, 0.65),
            _silence(250),
            _sustained_speech(320, 0.65),
            _silence(200),
        ]
    )
    assert detector_speech.process_wav_bytes(_pcm_to_wav_bytes(speech_pcm)) == []

    # 6. Cooldown: second double-clap within 2.0s after first trigger is suppressed
    detector_cd = DoubleClapDetector()
    double_twice = np.concatenate(
        [
            _silence(160),
            _make_clap_impulse(30, 0.8),
            _silence(300),
            _make_clap_impulse(30, 0.8),
            _silence(500),  # only ~0.5s after trigger (< 2.0s cooldown)
            _make_clap_impulse(30, 0.8),
            _silence(300),
            _make_clap_impulse(30, 0.8),
            _silence(200),
        ]
    )
    cd_events = detector_cd.process_wav_bytes(_pcm_to_wav_bytes(double_twice))
    assert len(cd_events) == 1


def test_silero_vad_onnx_gating_and_in_memory_wav() -> None:
    """SileroVadGate tracks (2, 1, 128) state + 64-sample context and cuts at 700ms silence."""
    from sushi.voice.clap_vad import BLOCK_SAMPLES, SileroVadGate

    class _FakeOrtSession:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def run(self, _output_names: Any, feed: dict[str, Any]) -> list[np.ndarray]:
            self.calls.append(
                {
                    "input_shape": feed["input"].shape,
                    "state_shape": feed["state"].shape,
                    "sr": int(feed["sr"]),
                }
            )
            chunk = feed["input"][:, 64:]
            energy = float(np.sqrt(np.mean(chunk**2)))
            prob = 0.85 if energy > 0.1 else 0.05
            new_state = feed["state"] + 0.01
            return [np.array([[prob]], dtype=np.float32), new_state]

    fake_sess = _FakeOrtSession()
    vad = SileroVadGate(session=fake_sess)

    # 3 blocks silence, 4 blocks speech (128ms), 25 blocks silence (800ms > 700ms end threshold)
    blocks = (
        [np.zeros(BLOCK_SAMPLES, dtype=np.int16) for _ in range(3)]
        + [_sustained_speech(32, 0.5)[:BLOCK_SAMPLES] for _ in range(4)]
        + [np.zeros(BLOCK_SAMPLES, dtype=np.int16) for _ in range(25)]
    )
    wav_bytes = vad.capture_speech(iter(blocks))
    assert wav_bytes is not None
    assert fake_sess.calls[0]["input_shape"] == (1, 576)
    assert fake_sess.calls[0]["state_shape"] == (2, 1, 128)
    assert fake_sess.calls[0]["sr"] == 16_000
    # Stopped early after ~22 trailing silence blocks (700ms), not waiting indefinitely
    assert len(fake_sess.calls) < len(blocks)

    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getframerate() == 16_000
        assert wf.getnframes() >= 4 * BLOCK_SAMPLES


async def test_wispr_hotkey_releases_modifiers_and_routes_fast_path(tmp_path: Path) -> None:
    """WisprBridge uses ephemeral pill, releases modifiers in finally, routes fast-path."""
    from sushi.voice.wispr_bridge import WisprBridge, send_hotkey

    # 1. send_hotkey guarantees modifier key-release in finally even if keystroke fails
    events: list[tuple[int, bool]] = []

    def _failing_key_event(vk: int, key_up: bool) -> None:
        events.append((vk, key_up))
        if vk == 0x20 and not key_up:  # fail on Space key-down
            raise RuntimeError("Injected SendInput failure")

    with pytest.raises(RuntimeError, match="SendInput failure"):
        send_hotkey("ctrl+win+space", key_event_fn=_failing_key_event)

    # Both modifiers (Ctrl=0x11, LWin=0x5B) MUST have received key_up=True in finally!
    releases = [vk for vk, is_up in events if is_up]
    assert 0x11 in releases and 0x5B in releases

    # 2. Wispr backend with running Wispr process -> pill created, focused, hotkey sent, destroyed
    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        fp = FastPathRouter(
            safety_gate=gate,
            handlers=OSHandlers(now_fn=lambda: datetime(2026, 12, 1, 15, 0, tzinfo=UTC)),
        )
        cfg = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            voice_backend="wispr",
            wispr_hotkey="ctrl+win+space",
        )
        pill_lifecycle: list[str] = []
        hotkey_calls: list[str] = []

        class _FakePill:
            def focus(self) -> None:
                pill_lifecycle.append("focus")

            def await_text(self, _timeout_s: float) -> str:
                pill_lifecycle.append("await_text")
                return "what is the current time"

            def destroy(self) -> None:
                pill_lifecycle.append("destroy")

        def _pill_factory() -> _FakePill:
            pill_lifecycle.append("create")
            return _FakePill()

        bridge = WisprBridge(
            config=cfg,
            fast_path=fp,
            is_wispr_running_fn=lambda: True,
            pill_factory=_pill_factory,
            hotkey_fn=lambda hk: hotkey_calls.append(hk),
        )
        res = await bridge.capture_and_route()
        assert res.backend == "wispr"
        assert res.fallback_used is False
        assert res.text == "what is the current time"
        assert res.fast_path is not None and res.fast_path.matched is True
        assert "3:00 PM" in res.fast_path.reply
        assert pill_lifecycle == ["create", "focus", "await_text", "destroy"]
        assert hotkey_calls == ["ctrl+win+space"]
    finally:
        mem.close()


async def test_wispr_groq_fallback_and_banned_model_rejection(tmp_path: Path) -> None:
    """VOICE_BACKEND=groq (or absent Wispr) forwards WAV BytesIO to Groq whisper-large-v3."""
    from sushi.voice.wispr_bridge import WisprBridge, transcribe_groq_wav

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        fp = FastPathRouter(safety_gate=gate)
        agent_calls: list[str] = []

        async def _fake_agent(text: str) -> str:
            agent_calls.append(text)
            return f"agent:{text}"

        wav_bytes = _pcm_to_wav_bytes(_sustained_speech(100, 0.4))

        def _groq_transport() -> httpx.AsyncClient:
            def _handler(request: httpx.Request) -> httpx.Response:
                assert request.url.path == "/openai/v1/audio/transcriptions"
                assert b"whisper-large-v3" in request.content
                return httpx.Response(200, json={"text": "summarize my notes"})

            return httpx.AsyncClient(transport=httpx.MockTransport(_handler))

        # 1. Explicit VOICE_BACKEND=groq
        cfg_groq = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            voice_backend="groq",
            groq_api_key="gsk-test-key",
        )
        bridge_groq = WisprBridge(
            config=cfg_groq,
            fast_path=fp,
            agent_fallback_fn=_fake_agent,
            http_client_factory=_groq_transport,
        )
        res_groq = await bridge_groq.capture_and_route(wav_bytes=wav_bytes)
        assert res_groq.backend == "groq"
        assert res_groq.text == "summarize my notes"
        assert res_groq.fast_path is not None and res_groq.fast_path.matched is False
        assert agent_calls == ["summarize my notes"]

        # 2. VOICE_BACKEND=wispr with Wispr process absent -> automatic Groq fallback
        cfg_wispr = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            voice_backend="wispr",
            groq_api_key="gsk-test-key",
        )
        bridge_auto = WisprBridge(
            config=cfg_wispr,
            fast_path=fp,
            is_wispr_running_fn=lambda: False,
            http_client_factory=_groq_transport,
        )
        res_auto = await bridge_auto.capture_and_route(wav_bytes=wav_bytes)
        assert res_auto.backend == "groq"
        assert res_auto.fallback_used is True

        # 3. Banned STT model rejected hard
        cfg_banned = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            groq_api_key="gsk-test-key",
            groq_stt_model="gemini-2.0-flash",
        )
        with pytest.raises(BannedModelError):
            await transcribe_groq_wav(wav_bytes, cfg_banned, http_client_factory=_groq_transport)
    finally:
        mem.close()
