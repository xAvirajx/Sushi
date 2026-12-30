"""TDD tests with synthetic WAV fixtures for Slice 6: Double-Clap DSP, Silero VAD & Wispr/Groq."""

from __future__ import annotations

import io
import sys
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


async def test_voice_wake_edge_cases_handy_win32_sendinput_and_ort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers ORT thread config, microphone stream error, double_tap hotkey, handy, and errors."""
    import ctypes
    from types import SimpleNamespace

    import sushi.voice.clap_vad as clap_mod
    import sushi.voice.wispr_bridge as wispr_mod

    # 1. SileroVadGate missing ONNX file -> AudioDeviceUnavailableError
    with pytest.raises(clap_mod.AudioDeviceUnavailableError, match="Silero VAD ONNX"):
        clap_mod.SileroVadGate(model_path=tmp_path / "missing.onnx")

    # 2. _create_ort_session sets intra_op_num_threads=1 and inter_op_num_threads=1
    dummy_model = tmp_path / "silero_vad.onnx"
    dummy_model.write_bytes(b"onnx")
    captured_opts: list[Any] = []

    def _fake_ort_sess(_path: str, *, sess_options: Any, providers: list[str]) -> Any:
        captured_opts.append(
            (sess_options.intra_op_num_threads, sess_options.inter_op_num_threads, providers)
        )
        return object()

    monkeypatch.setattr(clap_mod.ort, "InferenceSession", _fake_ort_sess)
    clap_mod._create_ort_session(dummy_model)
    assert captured_opts == [(1, 1, ["CPUExecutionProvider"])]

    # 3. iter_microphone_blocks wraps PortAudio/OSError cleanly
    class _FailingStream:
        def __init__(self, **_kw: Any) -> None:
            raise OSError("No audio device")

    monkeypatch.setattr(clap_mod.sd, "InputStream", _FailingStream)
    with pytest.raises(clap_mod.AudioDeviceUnavailableError, match="Microphone stream failed"):
        list(clap_mod.iter_microphone_blocks(max_seconds=0.1))

    # 4. send_hotkey double_tap + invalid token + Win32 SendInput path
    taps: list[tuple[int, bool]] = []
    wispr_mod.send_hotkey(
        "double_tap:ctrl+win+a", key_event_fn=lambda vk, up: taps.append((vk, up))
    )
    assert len(taps) == 12  # 2 repeats * (2 mod down + 1 key down + 1 key up + 2 mod up)

    with pytest.raises(wispr_mod.VoiceBackendError, match="Unsupported hotkey"):
        wispr_mod.send_hotkey("ctrl+unknown_key_xyz", key_event_fn=lambda _v, _u: None)
    with pytest.raises(wispr_mod.VoiceBackendError, match="Empty hotkey"):
        wispr_mod.send_hotkey("   ", key_event_fn=lambda _v, _u: None)

    monkeypatch.setattr(wispr_mod, "_IS_WIN", True)
    monkeypatch.setattr(
        ctypes,
        "windll",
        SimpleNamespace(user32=SimpleNamespace(SendInput=lambda _n, _arr, _sz: 1)),
        raising=False,
    )
    wispr_mod._default_win32_key_event(0x20, False)

    monkeypatch.setattr(
        wispr_mod.psutil,
        "process_iter",
        lambda **_kw: [SimpleNamespace(info={"name": "WisprFlow.exe"})],
    )
    assert wispr_mod._default_is_wispr_running() is True
    monkeypatch.setattr(
        wispr_mod.psutil,
        "process_iter",
        lambda **_kw: [SimpleNamespace(info={"name": "notepad.exe"})],
    )
    assert wispr_mod._default_is_wispr_running() is False

    # 5. Groq error handling + Handy backend + empty dictation rejection
    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        fp = FastPathRouter(safety_gate=gate)
        cfg_nokey = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
        with pytest.raises(wispr_mod.VoiceBackendError, match="GROQ_API_KEY"):
            await wispr_mod.transcribe_groq_wav(b"wav", cfg_nokey)
        cfg_key = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            groq_api_key="gsk-test",
        )
        with pytest.raises(wispr_mod.VoiceBackendError, match="empty WAV"):
            await wispr_mod.transcribe_groq_wav(b"", cfg_key)
        with pytest.raises(wispr_mod.VoiceBackendError, match="HTTP 500"):
            await wispr_mod.transcribe_groq_wav(
                b"wav",
                cfg_key,
                http_client_factory=lambda: httpx.AsyncClient(
                    transport=httpx.MockTransport(
                        lambda _r: httpx.Response(500, text="server error")
                    )
                ),
            )
        with pytest.raises(wispr_mod.VoiceBackendError, match="Invalid Groq"):
            await wispr_mod.transcribe_groq_wav(
                b"wav",
                cfg_key,
                http_client_factory=lambda: httpx.AsyncClient(
                    transport=httpx.MockTransport(
                        lambda _r: httpx.Response(200, content=b"not-json")
                    )
                ),
            )

        cfg_handy = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            voice_backend="handy",
        )
        bridge_no_handy = wispr_mod.WisprBridge(config=cfg_handy, fast_path=fp, handy_path="")
        with pytest.raises(wispr_mod.VoiceBackendError, match="SUSHI_HANDY_PATH"):
            await bridge_no_handy.capture_and_route()

        monkeypatch.setattr(
            wispr_mod.subprocess,
            "run",
            lambda *_a, **_kw: SimpleNamespace(returncode=2, stdout="", stderr="mic err"),
        )
        bridge_handy_err = wispr_mod.WisprBridge(
            config=cfg_handy, fast_path=fp, handy_path="handy.exe"
        )
        with pytest.raises(wispr_mod.VoiceBackendError, match="code 2"):
            await bridge_handy_err.capture_and_route()

        monkeypatch.setattr(
            wispr_mod.subprocess,
            "run",
            lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="today's date", stderr=""),
        )
        bridge_handy = wispr_mod.WisprBridge(config=cfg_handy, fast_path=fp, handy_path="handy.exe")
        res_handy = await bridge_handy.capture_and_route()
        assert res_handy.backend == "handy"
        assert res_handy.fast_path is not None and res_handy.fast_path.matched is True

        with pytest.raises(wispr_mod.VoiceBackendError, match="empty"):
            await bridge_handy.handle_dictated_text("   ")

        # 6. _EphemeralTkCapturePill lifecycle with mocked tkinter + SendInput failure guard
        tk_calls: list[str] = []

        class _FakeWidget:
            def title(self, *_a: Any) -> None:
                return None

            def attributes(self, *_a: Any) -> None:
                return None

            def geometry(self, *_a: Any) -> None:
                return None

            def update_idletasks(self) -> None:
                return None

            def deiconify(self) -> None:
                tk_calls.append("deiconify")

            def lift(self) -> None:
                return None

            def focus_force(self) -> None:
                return None

            def update(self) -> None:
                return None

            def destroy(self) -> None:
                tk_calls.append("destroy")

            def pack(self, **_kw: Any) -> None:
                return None

            def bind(self, _ev: str, cb: Any) -> None:
                cb(None)

            def focus_set(self) -> None:
                tk_calls.append("entry_focus")

        class _FakeVar:
            def get(self) -> str:
                return "time now"

        fake_tk = SimpleNamespace(
            Tk=lambda: _FakeWidget(),
            Entry=lambda *_a, **_kw: _FakeWidget(),
            StringVar=lambda: _FakeVar(),
        )
        monkeypatch.setitem(sys.modules, "tkinter", fake_tk)
        pill = wispr_mod._default_pill_factory()
        pill.focus()
        assert pill.await_text(0.1) == "time now"
        pill.destroy()
        assert tk_calls == ["deiconify", "entry_focus", "destroy"]

        monkeypatch.setattr(
            ctypes,
            "windll",
            SimpleNamespace(user32=SimpleNamespace(SendInput=lambda _n, _arr, _sz: 0)),
            raising=False,
        )
        with pytest.raises(wispr_mod.VoiceBackendError, match="SendInput failed"):
            wispr_mod._default_win32_key_event(0x20, False)
    finally:
        mem.close()


async def test_win64_sendinput_struct_size_handy_config_vad_float32_and_mic_reconnect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Win64 INPUT==40B, key release, handy config, float32 VAD, and mic retry."""
    import ctypes
    import subprocess
    from types import SimpleNamespace

    import sushi.voice.clap_vad as clap_mod
    import sushi.voice.wispr_bridge as wispr_mod
    from sushi.core.config import load_config

    # 1. Win64 INPUT struct MUST be 40 bytes (28 on 32-bit)
    expected_sz = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
    assert ctypes.sizeof(wispr_mod._INPUT) == expected_sz

    # Extended flag set on VK_LWIN (0x5B) and regular key released even if key_up fails
    captured_flags: list[tuple[int, int]] = []

    def _rec_sendinput(_n: int, arr: Any, _sz: int) -> int:
        inp = arr._obj
        captured_flags.append((int(inp.union.ki.wVk), int(inp.union.ki.dwFlags)))
        return 1

    monkeypatch.setattr(wispr_mod, "_IS_WIN", True)
    monkeypatch.setattr(
        ctypes,
        "windll",
        SimpleNamespace(user32=SimpleNamespace(SendInput=_rec_sendinput)),
        raising=False,
    )
    wispr_mod._default_win32_key_event(0x5B, False)
    assert captured_flags == [(0x5B, wispr_mod._KEYEVENTF_EXTENDEDKEY)]

    rel_events: list[tuple[int, bool]] = []

    def _fail_regular_up(vk: int, key_up: bool) -> None:
        rel_events.append((vk, key_up))
        if vk == 0x20 and key_up:
            raise RuntimeError("Injected space key-up failure")

    with pytest.raises(RuntimeError, match="space key-up failure"):
        wispr_mod.send_hotkey("ctrl+win+space", key_event_fn=_fail_regular_up)
    assert (0x20, True) in rel_events
    assert (0x5B, True) in rel_events
    assert (0x11, True) in rel_events

    # 2. SUSHI_HANDY_PATH parsed into config + subprocess timeout handled as VoiceBackendError
    cfg = load_config(
        env_file=tmp_path / "missing.env",
        environ={"VOICE_BACKEND": "handy", "SUSHI_HANDY_PATH": "C:\\Tools\\handy.exe"},
    )
    assert cfg.handy_path == "C:\\Tools\\handy.exe"

    mem = _make_memory(tmp_path)
    try:
        fp = FastPathRouter(safety_gate=SafetyGate(mem))
        bridge = wispr_mod.WisprBridge(config=cfg, fast_path=fp)
        assert bridge._handy_path == "C:\\Tools\\handy.exe"

        def _timeout_run(*_a: Any, **_kw: Any) -> Any:
            raise subprocess.TimeoutExpired(cmd="handy.exe", timeout=30)

        monkeypatch.setattr(wispr_mod.subprocess, "run", _timeout_run)
        with pytest.raises(wispr_mod.VoiceBackendError, match="timed out"):
            await bridge.capture_and_route()
    finally:
        mem.close()

    # 3. SileroVadGate.capture_speech preserves float32 amplitude (no truncation to 0)
    class _FloatVadSession:
        def run(self, _names: Any, feed: dict[str, Any]) -> list[np.ndarray]:
            chunk = feed["input"][:, 64:]
            prob = 0.9 if float(np.max(np.abs(chunk))) > 0.1 else 0.01
            return [np.array([[prob]], dtype=np.float32), feed["state"]]

    vad = clap_mod.SileroVadGate(session=_FloatVadSession())
    t = np.arange(clap_mod.BLOCK_SAMPLES, dtype=np.float32) / SAMPLE_RATE
    f32_speech = (0.5 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.float32)
    f32_sil = np.zeros(clap_mod.BLOCK_SAMPLES, dtype=np.float32)
    wav_bytes = vad.capture_speech([f32_sil, f32_speech, f32_speech] + [f32_sil] * 25)
    assert wav_bytes is not None
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
    assert int(np.max(np.abs(pcm))) > 5000

    # 4. iter_microphone_blocks recovers after transient PortAudio disconnect
    attempts = 0

    class _FlakyStream:
        def __init__(self, **_kw: Any) -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("Device disconnected")

        def __enter__(self) -> _FlakyStream:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def read(self, n: int) -> tuple[np.ndarray, bool]:
            return np.zeros((n, 1), dtype=np.int16), False

    monkeypatch.setattr(clap_mod.sd, "InputStream", _FlakyStream)
    blocks = list(
        clap_mod.iter_microphone_blocks(
            max_seconds=0.05, max_reconnects=2, reconnect_delay_s=0.0
        )
    )
    assert attempts == 2 and len(blocks) >= 1


async def test_real_mic_dsp_thresholds_sample_rate_resample_wake_worker_and_mic_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Covers quiet/reverb claps, 44.1k->16k resampling, lifespan wake worker, and mic-test CLI."""
    import threading

    from fastapi.testclient import TestClient

    import sushi
    import sushi.voice.clap_vad as clap_mod
    from sushi.core.config import load_config
    from sushi.server.app import create_app

    # 1. Quiet & mildly reverberant claps (real HP EliteBook mic profile: peak ~0.11, 105ms tail)
    rng = np.random.default_rng(123)
    noise_bg = (rng.normal(0.0, 0.004, size=int(SAMPLE_RATE * 0.2)) * 32767.0).astype(np.int16)
    reverb_clap = _make_clap_impulse(duration_ms=105.0, peak=0.11)
    gap = (rng.normal(0.0, 0.004, size=int(SAMPLE_RATE * 0.32)) * 32767.0).astype(np.int16)
    tail = (rng.normal(0.0, 0.004, size=int(SAMPLE_RATE * 0.2)) * 32767.0).astype(np.int16)
    quiet_pcm = np.concatenate([noise_bg, reverb_clap, gap, reverb_clap, tail])

    detector = clap_mod.DoubleClapDetector(peak_min=0.08, rms_ratio=5.0)
    events = detector.process_wav_bytes(_pcm_to_wav_bytes(quiet_pcm))
    assert len(events) == 1
    assert 150.0 <= events[0].gap_ms <= 750.0

    # 2. Sample-rate fallback (16000 unsupported -> 44100 Hz) + clean resample to 512-sample blocks
    opened_rates: list[int] = []

    class _RateFallbackStream:
        def __init__(self, *, samplerate: int, blocksize: int, **_kw: Any) -> None:
            opened_rates.append(samplerate)
            if samplerate == 16_000:
                raise OSError("PaErrorCode -9997: Invalid sample rate")
            self._n = blocksize

        def __enter__(self) -> _RateFallbackStream:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def read(self, n: int) -> tuple[np.ndarray, bool]:
            t = np.arange(n, dtype=np.float32) / 44_100.0
            tone = (0.25 * np.sin(2.0 * np.pi * 440.0 * t) * 32767.0).astype(np.int16)
            return tone.reshape(-1, 1), False

    monkeypatch.setattr(clap_mod.sd, "InputStream", _RateFallbackStream)
    monkeypatch.setattr(
        clap_mod.sd,
        "query_devices",
        lambda *_a, **_kw: {"name": "Fake Realtek Mic", "index": 1, "default_samplerate": 44100.0},
    )

    def _check_settings(*, samplerate: int, **_kw: Any) -> None:
        if samplerate == 16_000:
            raise OSError("Invalid sample rate")

    monkeypatch.setattr(clap_mod.sd, "check_input_settings", _check_settings)
    resampled_blocks = list(clap_mod.iter_microphone_blocks(max_seconds=0.1, max_reconnects=1))
    assert opened_rates[0] == 44_100
    assert len(resampled_blocks) >= 2
    assert all(
        b.shape == (clap_mod.BLOCK_SAMPLES,) and b.dtype == np.int16
        for b in resampled_blocks
    )

    # 3. load_config parses SUSHI_WAKE_ENABLED (default true) & lifespan starts/stops worker
    cfg_default = load_config(env_file=tmp_path / "missing.env", environ={})
    assert cfg_default.wake_enabled is True
    cfg_off = load_config(
        env_file=tmp_path / "missing.env", environ={"SUSHI_WAKE_ENABLED": "false"}
    )
    assert cfg_off.wake_enabled is False

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    cfg_wake = SushiConfig(
        app_secret="wake-secret",
        data_dir=data_dir,
        config_dir=cfg_dir,
        wake_enabled=True,
    )

    class _QuietStream:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> _QuietStream:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def read(self, n: int) -> tuple[np.ndarray, bool]:
            return np.zeros((n, 1), dtype=np.int16), False

    monkeypatch.setattr(clap_mod.sd, "InputStream", _QuietStream)
    monkeypatch.setattr(clap_mod.sd, "check_input_settings", lambda **_kw: None)

    threads_before = threading.active_count()
    app = create_app(cfg_wake)
    with TestClient(app):
        assert app.state.wake_worker is not None
        assert app.state.wake_worker.is_running is True
    assert app.state.wake_worker.is_running is False
    assert threading.active_count() <= threads_before

    # 4. `sushi mic-test` CLI prints input device, RMS/peak levels, and clap detections
    blk_sz = clap_mod.BLOCK_SAMPLES
    stream_chunks = iter(
        [quiet_pcm[i : i + blk_sz] for i in range(0, quiet_pcm.size, blk_sz)]
    )

    class _PlaybackStream:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> _PlaybackStream:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def read(self, n: int) -> tuple[np.ndarray, bool]:
            blk = next(stream_chunks, np.zeros(n, dtype=np.int16))
            if blk.size < n:
                blk = np.pad(blk, (0, n - blk.size))
            return blk.reshape(-1, 1), False

    monkeypatch.setattr(clap_mod.sd, "InputStream", _PlaybackStream)
    monkeypatch.setattr(
        clap_mod.sd,
        "query_devices",
        lambda *_a, **_kw: {
            "name": "HP EliteBook Mic",
            "index": 1,
            "max_input_channels": 2,
            "default_samplerate": 44100.0,
        },
    )
    rc = sushi.main(
        [
            "mic-test",
            "--duration",
            "0.9",
            "--peak-min",
            "0.08",
            "--rms-ratio",
            "5.0",
            "--env-file",
            str(tmp_path / "missing.env"),
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "HP EliteBook Mic" in out
    assert "rms=" in out.lower() and "peak=" in out.lower()
    assert "DOUBLE_CLAP_WAKE" in out


async def test_voice_wake_worker_dispatches_wispr_and_groq_vad_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """VoiceWakeWorker dispatches double-clap wake events to WisprBridge and cleans up."""
    import asyncio
    from datetime import UTC, datetime

    import sushi.voice.clap_vad as clap_mod
    from sushi.voice.wispr_bridge import WisprBridge

    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        fp = FastPathRouter(
            safety_gate=gate,
            handlers=OSHandlers(now_fn=lambda: datetime(2026, 12, 1, 16, 0, tzinfo=UTC)),
        )
        cfg = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            voice_backend="wispr",
            groq_api_key="gsk-test",
        )
        dispatched: list[str] = []
        done_ev = asyncio.Event()

        class _FakePill:
            def focus(self) -> None:
                return None

            def await_text(self, _t: float) -> str:
                return "time now"

            def destroy(self) -> None:
                return None

        async def _agent_cb(txt: str) -> str:
            dispatched.append(txt)
            return txt

        bridge = WisprBridge(
            config=cfg,
            fast_path=fp,
            agent_fallback_fn=_agent_cb,
            is_wispr_running_fn=lambda: True,
            pill_factory=_FakePill,
            hotkey_fn=lambda _hk: None,
            focus_settle_s=0.0,
        )

        # Feed double-clap blocks followed by silence
        clap_pcm = np.concatenate(
            [_silence(120), _make_clap_impulse(30, 0.5), _silence(280), _make_clap_impulse(30, 0.5)]
        )
        feed_blocks = [
            clap_pcm[i : i + clap_mod.BLOCK_SAMPLES]
            for i in range(0, clap_pcm.size, clap_mod.BLOCK_SAMPLES)
        ] + [np.zeros(clap_mod.BLOCK_SAMPLES, dtype=np.int16) for _ in range(4)]

        idx_box = [0]

        class _WakeStream:
            def __init__(self, **_kw: Any) -> None:
                pass

            def __enter__(self) -> _WakeStream:
                return self

            def __exit__(self, *_a: Any) -> None:
                return None

            def read(self, n: int) -> tuple[np.ndarray, bool]:
                i = idx_box[0]
                idx_box[0] += 1
                if i < len(feed_blocks):
                    blk = feed_blocks[i]
                    if blk.size < n:
                        blk = np.pad(blk, (0, n - blk.size))
                    return blk.reshape(-1, 1), False
                return np.zeros((n, 1), dtype=np.int16), False

        monkeypatch.setattr(clap_mod.sd, "InputStream", _WakeStream)
        monkeypatch.setattr(clap_mod.sd, "check_input_settings", lambda **_kw: None)

        seen_wakes: list[clap_mod.WakeEvent] = []
        loop = asyncio.get_running_loop()
        worker = clap_mod.VoiceWakeWorker(
            bridge=bridge,
            on_wake=lambda ev: (seen_wakes.append(ev), loop.call_soon_threadsafe(done_ev.set)),
        )
        worker.start()
        try:
            await asyncio.wait_for(done_ev.wait(), timeout=2.0)
            await asyncio.sleep(0.05)
            assert len(seen_wakes) == 1
        finally:
            await worker.stop()
        assert worker.is_running is False
    finally:
        mem.close()


def test_config_clap_calibration_and_mic_device_validation(tmp_path: Path) -> None:
    """SushiConfig parses SUSHI_MIC_DEVICE and SUSHI_CLAP_* with bounded validation."""
    from sushi.core.config import ConfigError, load_config

    missing = tmp_path / "missing.env"
    cfg_def = load_config(env_file=missing, environ={})
    assert cfg_def.mic_device == ""
    assert cfg_def.resolved_mic_device is None
    assert cfg_def.clap_peak_min == 0.08
    assert cfg_def.clap_rms_ratio == 5.0
    assert cfg_def.clap_max_duration_ms == 140.0
    assert cfg_def.clap_min_gap_ms == 150.0
    assert cfg_def.clap_max_gap_ms == 750.0
    assert cfg_def.clap_cooldown_s == 2.0

    cfg_idx = load_config(
        env_file=missing,
        environ={
            "SUSHI_MIC_DEVICE": "2",
            "SUSHI_CLAP_PEAK_MIN": "0.12",
            "SUSHI_CLAP_RMS_RATIO": "6.5",
            "SUSHI_CLAP_MAX_DURATION_MS": "160",
            "SUSHI_CLAP_MIN_GAP_MS": "180",
            "SUSHI_CLAP_MAX_GAP_MS": "800",
            "SUSHI_CLAP_COOLDOWN_S": "1.5",
        },
    )
    assert cfg_idx.resolved_mic_device == 2
    assert cfg_idx.clap_peak_min == 0.12
    assert cfg_idx.clap_rms_ratio == 6.5

    cfg_name = load_config(env_file=missing, environ={"SUSHI_MIC_DEVICE": "Realtek Audio"})
    assert cfg_name.resolved_mic_device == "Realtek Audio"

    for bad_env in (
        {"SUSHI_CLAP_PEAK_MIN": "0"},
        {"SUSHI_CLAP_PEAK_MIN": "1.5"},
        {"SUSHI_CLAP_RMS_RATIO": "0.5"},
        {"SUSHI_CLAP_MAX_DURATION_MS": "0"},
        {"SUSHI_CLAP_MIN_GAP_MS": "0"},
        {"SUSHI_CLAP_MIN_GAP_MS": "400", "SUSHI_CLAP_MAX_GAP_MS": "300"},
        {"SUSHI_CLAP_COOLDOWN_S": "-1"},
    ):
        with pytest.raises(ConfigError):
            load_config(env_file=missing, environ=bad_env)


def test_select_input_stream_params_probes_native_rate_first_with_resolved_device(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """select_input_stream_params probes native default_samplerate first using resolved_device."""
    import sushi.voice.clap_vad as clap_mod

    probed: list[tuple[Any, int]] = []
    monkeypatch.setattr(
        clap_mod.sd,
        "query_devices",
        lambda *_a, **_kw: {"name": "HP Array Mic", "index": 3, "default_samplerate": 48000.0},
    )

    def _check_settings(**kw: Any) -> None:
        probed.append((kw.get("device"), int(kw["samplerate"])))
        if int(kw["samplerate"]) == 48000:
            raise OSError("48k busy")

    monkeypatch.setattr(clap_mod.sd, "check_input_settings", _check_settings)
    sr, dev, dev_name, def_sr = clap_mod.select_input_stream_params(16_000, device=None)
    assert probed[0] == (3, 48_000)
    assert probed[1] == (3, 44_100)
    assert sr == 44_100
    assert dev == 3
    assert dev_name == "HP Array Mic"
    assert def_sr == 48000.0


async def test_voice_wake_worker_graceful_no_mic_reprobe_and_config_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """VoiceWakeWorker degrades gracefully without mic, recovers on attach, and uses config DSP."""
    import asyncio

    from fastapi.testclient import TestClient

    import sushi.voice.clap_vad as clap_mod
    from sushi.server.app import create_app
    from sushi.voice.wispr_bridge import WisprBridge

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    # 1. Start with no mic (OSError x2), then mic attaches -> worker stays alive and recovers
    probe_calls = 0
    recovered_ev = asyncio.Event()
    loop = asyncio.get_running_loop()

    class _ReprobingStream:
        def __init__(self, **_kw: Any) -> None:
            nonlocal probe_calls
            probe_calls += 1
            if probe_calls <= 4:  # initial + 3 reconnects inside first iter_microphone_blocks
                raise OSError("No microphone attached")
            loop.call_soon_threadsafe(recovered_ev.set)

        def __enter__(self) -> _ReprobingStream:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def read(self, n: int) -> tuple[np.ndarray, bool]:
            return np.zeros((n, 1), dtype=np.int16), False

    monkeypatch.setattr(
        clap_mod.sd,
        "query_devices",
        lambda device=None, kind=None: {
            "name": "Fake Reprobe Mic",
            "index": 1,
            "max_input_channels": 1,
            "default_samplerate": 16000.0,
        },
    )
    monkeypatch.setattr(clap_mod.sd, "InputStream", _ReprobingStream)
    monkeypatch.setattr(clap_mod.sd, "check_input_settings", lambda **_kw: None)

    mem = _make_memory(tmp_path)
    try:
        cfg = SushiConfig(
            app_secret="mic-reprobe-secret",
            data_dir=data_dir,
            config_dir=cfg_dir,
            wake_enabled=True,
            mic_device="1",
            clap_peak_min=0.11,
            clap_rms_ratio=6.0,
            clap_max_duration_ms=130.0,
            clap_min_gap_ms=160.0,
            clap_max_gap_ms=700.0,
            clap_cooldown_s=1.5,
        )
        bridge = WisprBridge(config=cfg, fast_path=FastPathRouter(safety_gate=SafetyGate(mem)))
        worker = clap_mod.VoiceWakeWorker(
            bridge=bridge,
            device=cfg.resolved_mic_device,
            mic_reprobe_base_s=0.01,
            mic_reprobe_max_s=0.02,
        )
        worker.start()
        try:
            await asyncio.wait_for(recovered_ev.wait(), timeout=5.0)
            assert worker.is_running is True
        finally:
            await worker.stop()
        assert worker.is_running is False

        # 2. create_app wires SUSHI_MIC_DEVICE & SUSHI_CLAP_* into VoiceWakeWorker
        app = create_app(cfg, memory=mem)
        with TestClient(app):
            wk = app.state.wake_worker
            assert wk is not None
            assert wk._device == 1
            det = wk._detector_factory()
            assert det._peak_min == 0.11
            assert det._rms_ratio == 6.0
            assert det._max_duration_ms == 130.0
            assert det._min_gap_ms == 160.0
            assert det._max_gap_ms == 700.0
            assert det._cooldown_s == 1.5
    finally:
        mem.close()


def test_run_mic_diagnostic_prints_env_recommendations_and_handles_no_mic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """sushi mic-test emits .env threshold recommendations and exits 1 cleanly without mic."""
    import sushi
    import sushi.voice.clap_vad as clap_mod

    rng = np.random.default_rng(7)
    noise_bg = (rng.normal(0.0, 0.005, size=int(SAMPLE_RATE * 0.25)) * 32767.0).astype(np.int16)
    clap = _make_clap_impulse(duration_ms=90.0, peak=0.14)
    pcm = np.concatenate([noise_bg, clap, noise_bg, clap, noise_bg])
    blk_sz = clap_mod.BLOCK_SAMPLES
    chunks = iter([pcm[i : i + blk_sz] for i in range(0, pcm.size, blk_sz)])

    class _DiagStream:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> _DiagStream:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def read(self, n: int) -> tuple[np.ndarray, bool]:
            blk = next(chunks, np.zeros(n, dtype=np.int16))
            if blk.size < n:
                blk = np.pad(blk, (0, n - blk.size))
            return blk.reshape(-1, 1), False

    monkeypatch.setattr(clap_mod.sd, "InputStream", _DiagStream)
    monkeypatch.setattr(
        clap_mod.sd,
        "query_devices",
        lambda *_a, **_kw: {
            "name": "HP EliteBook Mic",
            "index": 1,
            "max_input_channels": 2,
            "default_samplerate": 48000.0,
        },
    )
    monkeypatch.setattr(clap_mod.sd, "check_input_settings", lambda **_kw: None)

    rc = sushi.main(
        [
            "mic-test",
            "--duration",
            "0.9",
            "--env-file",
            str(tmp_path / "missing.env"),
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "SUSHI_CLAP_PEAK_MIN=" in out
    assert "SUSHI_CLAP_RMS_RATIO=" in out

    # Graceful exit 1 when no mic is available
    class _BrokenStream:
        def __init__(self, **_kw: Any) -> None:
            raise OSError("PortAudio: no input device")

    monkeypatch.setattr(clap_mod.sd, "InputStream", _BrokenStream)
    rc_err = clap_mod.run_mic_diagnostic(duration_s=0.1)
    assert rc_err == 1


def test_silero_vad_exits_pre_speech_wait_so_false_clap_does_not_wedge_worker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """False double-clap followed by low VAD probs must time out cleanly and re-arm worker."""
    import threading

    import sushi.voice.clap_vad as clap_mod
    from sushi.voice.wispr_bridge import WisprBridge

    class _FakeVadSession:
        def get_inputs(self) -> list[Any]:
            return []

        def run(self, _names: Any, feeds: dict[str, Any]) -> list[np.ndarray]:
            inp = np.asarray(feeds["input"])
            rms = float(np.sqrt(np.mean(np.square(inp)))) if inp.size else 0.0
            prob = 0.9 if rms > 0.25 else 0.01
            return [np.array([[prob]], dtype=np.float32), np.zeros((2, 1, 128), dtype=np.float32)]

    # Build a synthetic gate directly with low pre-speech timeout (blocks)
    vad = clap_mod.SileroVadGate.__new__(clap_mod.SileroVadGate)
    vad._session = _FakeVadSession()
    vad._sample_rate = clap_mod.SAMPLE_RATE
    vad._threshold = 0.5
    vad._end_silence_blocks = 4
    vad._max_speech_samples = clap_mod.SAMPLE_RATE * 20
    vad._max_wait_blocks = 8
    vad.reset()

    silence_blocks = [np.zeros(clap_mod.BLOCK_SAMPLES, dtype=np.int16) for _ in range(30)]
    assert vad.capture_speech(iter(silence_blocks)) is None

    # End-to-end VoiceWakeWorker: false double-clap + silence + second double-clap still triggers!
    clap_blk = _make_clap_impulse(duration_ms=40.0, peak=0.75)
    quiet = _silence(32.0)
    gap = _silence(220.0)
    stream_seq = [
        *[quiet for _ in range(3)],
        clap_blk,
        gap,
        clap_blk,
        *[quiet for _ in range(25)],  # false clap followed by silence
        clap_blk,
        gap,
        clap_blk,
        *[quiet for _ in range(5)],
    ]
    wake_count = 0
    two_wakes = threading.Event()
    idx_box = [0]

    def _fake_blocks(**_kw: Any) -> Any:
        while True:
            if idx_box[0] < len(stream_seq):
                blk = stream_seq[idx_box[0]]
                idx_box[0] += 1
                yield blk
            else:
                two_wakes.wait(timeout=0.05)
                yield np.zeros(clap_mod.BLOCK_SAMPLES, dtype=np.int16)

    monkeypatch.setattr(clap_mod, "iter_microphone_blocks", _fake_blocks)

    def _on_wake(_ev: Any) -> None:
        nonlocal wake_count
        wake_count += 1
        if wake_count >= 2:
            two_wakes.set()

    mem = _make_memory(tmp_path)
    try:
        cfg = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            voice_backend="groq",
            groq_api_key="gsk_test",
        )
        mock_stt = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"text": "time now"}))
        )
        bridge = WisprBridge(
            config=cfg,
            fast_path=FastPathRouter(safety_gate=SafetyGate(mem)),
            http_client_factory=lambda: mock_stt,
        )
        worker = clap_mod.VoiceWakeWorker(
            bridge=bridge,
            detector_factory=lambda: clap_mod.DoubleClapDetector(cooldown_s=0.0),
            vad_factory=lambda: vad,
            on_wake=_on_wake,
        )

        async def _run() -> None:
            worker.start()
            try:
                assert await asyncio.to_thread(two_wakes.wait, 3.0)
            finally:
                await worker.stop()

        import asyncio

        asyncio.run(_run())
        assert wake_count >= 2
    finally:
        asyncio.run(mock_stt.aclose())
        mem.close()


def test_hardware_mic_selection_stereo_fallback_diagnostic_config_and_worker_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit missing mic fails closed, stereo-only mic falls back cleanly, worker recovers."""
    import asyncio
    import threading

    import sushi.voice.clap_vad as clap_mod
    from sushi.server.app import create_app
    from sushi.voice.wispr_bridge import WisprBridge

    # 1. Explicit invalid device MUST raise AudioDeviceUnavailableError (not fall back to dev 0)
    def _fail_explicit_query(device: Any = None, **_kw: Any) -> Any:
        if device == "Missing USB Mic":
            raise ValueError("No such device")
        return [{"name": "Fallback Builtin", "max_input_channels": 2, "default_samplerate": 48000}]

    monkeypatch.setattr(clap_mod.sd, "query_devices", _fail_explicit_query)
    with pytest.raises(clap_mod.AudioDeviceUnavailableError):
        clap_mod.select_input_stream_params(device="Missing USB Mic")

    # 2. Stereo-only mic (channels=1 fails, channels=2 succeeds) falls back to channels=2
    monkeypatch.setattr(
        clap_mod.sd,
        "query_devices",
        lambda *_a, **_kw: {
            "name": "Stereo Realtek",
            "index": 0,
            "max_input_channels": 2,
            "default_samplerate": 48000.0,
        },
    )

    def _stereo_only_check(**kwargs: Any) -> None:
        if kwargs.get("channels") == 1:
            raise ValueError("Mono unsupported")

    monkeypatch.setattr(clap_mod.sd, "check_input_settings", _stereo_only_check)
    sr, dev, _name, _def_sr, channels = clap_mod.select_input_stream_params_ex(device=0)
    assert sr == 48_000 and dev == 0 and channels == 2

    # 3. run_mic_diagnostic accepts & forwards full clap config thresholds
    seen_det_args: dict[str, float] = {}
    orig_det = clap_mod.DoubleClapDetector

    class _SpyDetector(orig_det):
        def __init__(self, **kw: Any) -> None:
            seen_det_args.update(kw)
            super().__init__(**kw)

    monkeypatch.setattr(clap_mod, "DoubleClapDetector", _SpyDetector)
    monkeypatch.setattr(
        clap_mod,
        "iter_microphone_blocks",
        lambda **_kw: iter([np.zeros(clap_mod.BLOCK_SAMPLES, dtype=np.int16)]),
    )
    rc = clap_mod.run_mic_diagnostic(
        duration_s=0.1,
        max_duration_ms=111.0,
        min_gap_ms=122.0,
        max_gap_ms=633.0,
        cooldown_s=3.5,
    )
    assert rc == 0
    assert seen_det_args["max_duration_ms"] == 111.0
    assert seen_det_args["min_gap_ms"] == 122.0
    assert seen_det_args["max_gap_ms"] == 633.0
    assert seen_det_args["cooldown_s"] == 3.5

    # 4. Transient non-device error in VoiceWakeWorker loop retries instead of killing thread
    attempts = [0]
    recovered = threading.Event()

    class _FlakyDet:
        def process_block(self, _blk: np.ndarray) -> None:
            attempts[0] += 1
            if attempts[0] == 1:
                raise RuntimeError("transient dsp glitch")
            recovered.set()
            return None

    monkeypatch.setattr(
        clap_mod,
        "iter_microphone_blocks",
        lambda **_kw: iter([np.zeros(clap_mod.BLOCK_SAMPLES, dtype=np.int16)]),
    )
    mem = _make_memory(tmp_path)
    try:
        cfg = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            wake_enabled=True,
        )
        bridge = WisprBridge(config=cfg, fast_path=FastPathRouter(safety_gate=SafetyGate(mem)))
        worker = clap_mod.VoiceWakeWorker(
            bridge=bridge,
            detector_factory=lambda: _FlakyDet(),  # type: ignore[arg-type]
            mic_reprobe_base_s=0.005,
            mic_reprobe_max_s=0.01,
        )

        async def _verify_recover() -> None:
            worker.start()
            try:
                assert await asyncio.to_thread(recovered.wait, 5.0)
            finally:
                await worker.stop()

        asyncio.run(_verify_recover())

        # 5. create_app passes long-lived stt_client factory to WisprBridge (reusing voice_http)
        shared_stt = httpx.AsyncClient()
        try:
            app = create_app(cfg, memory=mem, stt_client=shared_stt)
            wk = app.state.wake_worker
            assert wk is not None
            assert wk._bridge._http_client is shared_stt
        finally:
            asyncio.run(shared_stt.aclose())
    finally:
        mem.close()


def test_double_clap_realtek_reverb_tail_and_mic_diagnostic_calibration(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Realtek mic claps with >140ms reverb tails wake cleanly; duration vetoes preserve min."""
    import sushi.voice.clap_vad as clap_mod
    from sushi.voice.clap_vad import DoubleClapDetector, run_mic_diagnostic

    def _clap_with_reverb(
        peak: float, burst_ms: float = 22.0, tail_ms: float = 210.0
    ) -> np.ndarray:
        burst = _make_clap_impulse(burst_ms, peak)
        n_tail = int(SAMPLE_RATE * tail_ms / 1000.0)
        t = np.linspace(0.0, 1.0, n_tail, dtype=np.float32)
        carrier = np.sign(np.sin(2.0 * np.pi * 430.0 * np.arange(n_tail) / SAMPLE_RATE))
        # Realistic 0.042 -> 0.022 room-reverb / Windows AGC tail (>200ms total span above 0.02)
        env = 0.042 * np.exp(-0.65 * t)
        tail = (carrier * env * 32767.0).astype(np.int16)
        return np.concatenate([burst, tail])

    # 1. Two real-world Realtek claps (peak=0.0996 & peak=0.1683, reverb tail >140ms) MUST wake
    #    when calibrated to 0.08 (explicit custom calibration below safe 0.12 default)
    pcm_reverb = np.concatenate(
        [
            _silence(200),
            _clap_with_reverb(0.0996),
            _silence(320),
            _clap_with_reverb(0.1683),
            _silence(200),
        ]
    )
    det = DoubleClapDetector(peak_min=0.08, rms_ratio=5.0)
    events = det.process_wav_bytes(_pcm_to_wav_bytes(pcm_reverb))
    assert len(events) == 1, f"Expected 1 double-clap wake on Realtek reverb claps, got {events}"

    # 2. Sustained 320ms speech must STILL be rejected
    pcm_speech = np.concatenate(
        [
            _silence(160),
            _sustained_speech(320, 0.65),
            _silence(250),
            _sustained_speech(320, 0.65),
            _silence(200),
        ]
    )
    assert det.process_wav_bytes(_pcm_to_wav_bytes(pcm_speech)) == []

    # 3. run_mic_diagnostic with duration-vetoed speech keeps rec_peak in [0.10, 0.12] & ratio<=8
    veto_pcm = np.concatenate(
        [
            _silence(200),
            _sustained_speech(220, 0.16),
            _silence(400),
        ]
    )
    blk_sz = clap_mod.BLOCK_SAMPLES
    chunks = iter([veto_pcm[i : i + blk_sz] for i in range(0, veto_pcm.size, blk_sz)])

    class _Stream:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> _Stream:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def read(self, n: int) -> tuple[np.ndarray, bool]:
            blk = next(chunks, np.zeros(n, dtype=np.int16))
            if blk.size < n:
                blk = np.pad(blk, (0, n - blk.size))
            return blk.reshape(-1, 1), False

    monkeypatch.setattr(clap_mod.sd, "InputStream", _Stream)
    monkeypatch.setattr(
        clap_mod.sd,
        "query_devices",
        lambda *_a, **_kw: {
            "name": "Realtek Mic Array",
            "index": 1,
            "max_input_channels": 2,
            "default_samplerate": 48000.0,
        },
    )
    monkeypatch.setattr(clap_mod.sd, "check_input_settings", lambda **_kw: None)

    rc = run_mic_diagnostic(duration_s=0.9, peak_min=0.12, rms_ratio=6.0)
    out = capsys.readouterr().out
    assert rc == 0
    assert "clap_candidates=0" in out
    peak_line = [ln for ln in out.splitlines() if "SUSHI_CLAP_PEAK_MIN=" in ln][0]
    ratio_line = [ln for ln in out.splitlines() if "SUSHI_CLAP_RMS_RATIO=" in ln][0]
    rec_peak = float(peak_line.split("=", 1)[1].strip())
    rec_ratio = float(ratio_line.split("=", 1)[1].strip())
    assert 0.10 <= rec_peak <= 0.12, (
        f"Duration veto produced out-of-range SUSHI_CLAP_PEAK_MIN={rec_peak}"
    )
    assert rec_ratio <= 8.0, (
        f"Duration veto inflated recommended SUSHI_CLAP_RMS_RATIO to {rec_ratio}"
    )


def test_quiet_room_speech_plosive_rejection() -> None:
    """Test A: Quiet room (floor=0.0001) speech plosives must yield 0 candidates and 0 wakes."""
    from sushi.voice.clap_vad import BLOCK_SAMPLES, DoubleClapDetector

    rng = np.random.default_rng(101)
    ambient = (rng.normal(0.0, 0.0001, size=int(SAMPLE_RATE * 0.2)) * 32767.0).astype(np.int16)
    gap = (rng.normal(0.0, 0.0001, size=int(SAMPLE_RATE * 0.286)) * 32767.0).astype(np.int16)

    # 1. Two sharp speech-level bursts (peak=0.014 and 0.022, snr > 120x on 0.0001 floor)
    burst_1 = _make_clap_impulse(duration_ms=24.0, peak=0.014)
    burst_2 = _make_clap_impulse(duration_ms=24.0, peak=0.022)
    pcm_low = np.concatenate([ambient, burst_1, gap, burst_2, ambient])

    det = DoubleClapDetector()
    candidates = 0
    wakes = 0
    for off in range(0, pcm_low.size, BLOCK_SAMPLES):
        tel = det.process_block_with_telemetry(pcm_low[off : off + BLOCK_SAMPLES])
        if tel.candidate:
            candidates += 1
        if tel.wake_event is not None:
            wakes += 1
    assert candidates == 0
    assert wakes == 0

    # 2. Sub-threshold speech-level plosives (peak=0.065) must be rejected under default (0.08),
    #    and borderline 0.095 plosives are rejected when strict peak_min=0.12 is set.
    plosive_sub_1 = _make_clap_impulse(duration_ms=24.0, peak=0.065)
    plosive_sub_2 = _make_clap_impulse(duration_ms=24.0, peak=0.065)
    pcm_sub = np.concatenate([ambient, plosive_sub_1, gap, plosive_sub_2, ambient])

    det_default = DoubleClapDetector()
    border_candidates = 0
    border_wakes = 0
    for off in range(0, pcm_sub.size, BLOCK_SAMPLES):
        tel = det_default.process_block_with_telemetry(pcm_sub[off : off + BLOCK_SAMPLES])
        if tel.candidate:
            border_candidates += 1
        if tel.wake_event is not None:
            border_wakes += 1
    assert border_candidates == 0
    assert border_wakes == 0

    plosive_1 = _make_clap_impulse(duration_ms=24.0, peak=0.095)
    plosive_2 = _make_clap_impulse(duration_ms=24.0, peak=0.095)
    pcm_borderline = np.concatenate([ambient, plosive_1, gap, plosive_2, ambient])
    det_strict = DoubleClapDetector(peak_min=0.12, rms_ratio=14.0)
    assert det_strict.process_wav_bytes(_pcm_to_wav_bytes(pcm_borderline)) == []

    # 3. Default peak_min=0.08 candidate telemetry must never log trailing decay peak
    det_low = DoubleClapDetector(peak_min=0.08, rms_ratio=14.0)
    cand_peaks: list[float] = []
    for off in range(0, pcm_borderline.size, BLOCK_SAMPLES):
        tel = det_low.process_block_with_telemetry(pcm_borderline[off : off + BLOCK_SAMPLES])
        if tel.candidate:
            cand_peaks.append(tel.peak)
    assert cand_peaks and all(p >= 0.08 for p in cand_peaks)


def test_high_pitched_tonal_whistle_rejection(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Test B: Narrowband high-pitched tonal/whistle bursts (peak=0.18) must be rejected."""
    import sushi.voice.clap_vad as clap_mod
    from sushi.voice.clap_vad import DoubleClapDetector, run_mic_diagnostic

    def _whistle_burst(freq_hz: float, duration_ms: float = 35.0, peak: float = 0.18) -> np.ndarray:
        n = int(SAMPLE_RATE * duration_ms / 1000.0)
        t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
        sig = peak * np.sin(2.0 * np.pi * freq_hz * t) * np.hanning(n)
        return (sig * 32767.0).astype(np.int16)

    rng = np.random.default_rng(202)
    ambient = (rng.normal(0.0, 0.0001, size=int(SAMPLE_RATE * 0.2)) * 32767.0).astype(np.int16)
    gap = (rng.normal(0.0, 0.0001, size=int(SAMPLE_RATE * 0.28)) * 32767.0).astype(np.int16)

    for freq in (3800.0, 5200.0):
        pcm = np.concatenate(
            [
                ambient,
                _whistle_burst(freq, duration_ms=35.0, peak=0.18),
                gap,
                _whistle_burst(freq, duration_ms=35.0, peak=0.18),
                ambient,
            ]
        )
        det = DoubleClapDetector()
        assert det.process_wav_bytes(_pcm_to_wav_bytes(pcm)) == []

    # Diagnostic run on narrowband whistle surfaces narrowband rejection hint without lowering floor
    whistle_pcm = np.concatenate(
        [
            ambient,
            _whistle_burst(4200.0, duration_ms=35.0, peak=0.18),
            gap,
            _whistle_burst(4200.0, duration_ms=35.0, peak=0.18),
            ambient,
        ]
    )
    blk_sz = clap_mod.BLOCK_SAMPLES
    chunks = iter([whistle_pcm[i : i + blk_sz] for i in range(0, whistle_pcm.size, blk_sz)])

    class _WhistleStream:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> _WhistleStream:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def read(self, n: int) -> tuple[np.ndarray, bool]:
            blk = next(chunks, np.zeros(n, dtype=np.int16))
            if blk.size < n:
                blk = np.pad(blk, (0, n - blk.size))
            return blk.reshape(-1, 1), False

    monkeypatch.setattr(clap_mod.sd, "InputStream", _WhistleStream)
    monkeypatch.setattr(
        clap_mod.sd,
        "query_devices",
        lambda *_a, **_kw: {
            "name": "Realtek Mic",
            "index": 1,
            "max_input_channels": 2,
            "default_samplerate": 16000.0,
        },
    )
    monkeypatch.setattr(clap_mod.sd, "check_input_settings", lambda **_kw: None)
    assert run_mic_diagnostic(duration_s=0.9) == 0
    out = capsys.readouterr().out
    assert "clap_candidates=0" in out
    assert "narrowband/tonal" in out


def test_real_broadband_double_clap_acceptance() -> None:
    """Test C: Real broadband impulsive claps (peak=0.24-0.33, 286ms gap) trigger 1 wake."""
    from sushi.voice.clap_vad import DoubleClapDetector

    def _broadband_clap(peak: float, seed: int) -> np.ndarray:
        rng_c = np.random.default_rng(seed)
        n = int(SAMPLE_RATE * 0.045)
        t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
        sig = rng_c.normal(0.0, 1.0, size=n).astype(np.float32) * np.exp(-t / 0.008)
        sig = sig / (float(np.max(np.abs(sig))) or 1.0) * peak
        return (sig * 32767.0).astype(np.int16)

    rng = np.random.default_rng(303)
    ambient = (rng.normal(0.0, 0.0001, size=int(SAMPLE_RATE * 0.2)) * 32767.0).astype(np.int16)
    gap = (rng.normal(0.0, 0.0001, size=int(SAMPLE_RATE * 0.286)) * 32767.0).astype(np.int16)
    pcm = np.concatenate(
        [
            ambient,
            _broadband_clap(0.2401, seed=11),
            gap,
            _broadband_clap(0.3313, seed=22),
            ambient,
        ]
    )

    det = DoubleClapDetector()
    events = det.process_wav_bytes(_pcm_to_wav_bytes(pcm))
    assert len(events) == 1
    assert 200.0 <= events[0].gap_ms <= 380.0
    assert events[0].first_peak >= 0.20
    assert events[0].second_peak >= 0.25


def test_safe_diagnostic_floor_recommendation_on_quiet_mic(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Test D: run_mic_diagnostic never recommends SUSHI_CLAP_PEAK_MIN < 0.10 on 0.0001 floor."""
    import sushi.voice.clap_vad as clap_mod
    from sushi.voice.clap_vad import run_mic_diagnostic

    rng = np.random.default_rng(404)
    quiet_pcm = (rng.normal(0.0, 0.0001, size=int(SAMPLE_RATE * 0.9)) * 32767.0).astype(np.int16)
    # Inject a subtle speech-level burst (0.02) and ensure floor stays >= 0.10
    burst = _make_clap_impulse(duration_ms=25.0, peak=0.02)
    quiet_pcm[int(SAMPLE_RATE * 0.3) : int(SAMPLE_RATE * 0.3) + burst.size] = burst

    blk_sz = clap_mod.BLOCK_SAMPLES
    chunks = iter([quiet_pcm[i : i + blk_sz] for i in range(0, quiet_pcm.size, blk_sz)])

    class _QuietRealtekStream:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> _QuietRealtekStream:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def read(self, n: int) -> tuple[np.ndarray, bool]:
            blk = next(chunks, np.zeros(n, dtype=np.int16))
            if blk.size < n:
                blk = np.pad(blk, (0, n - blk.size))
            return blk.reshape(-1, 1), False

    monkeypatch.setattr(clap_mod.sd, "InputStream", _QuietRealtekStream)
    monkeypatch.setattr(
        clap_mod.sd,
        "query_devices",
        lambda *_a, **_kw: {
            "name": "Realtek High Definition Audio",
            "index": 1,
            "max_input_channels": 2,
            "default_samplerate": 48000.0,
        },
    )
    monkeypatch.setattr(clap_mod.sd, "check_input_settings", lambda **_kw: None)

    rc = run_mic_diagnostic(duration_s=0.9)
    out = capsys.readouterr().out
    assert rc == 0
    peak_line = [ln for ln in out.splitlines() if "SUSHI_CLAP_PEAK_MIN=" in ln][0]
    rec_peak = float(peak_line.split("=", 1)[1].strip())
    assert rec_peak >= 0.10, f"Recommended SUSHI_CLAP_PEAK_MIN={rec_peak} dropped below 0.10"


def test_env_clap_settings_wired_to_create_app_and_voice_wake_worker(tmp_path: Path) -> None:
    """create_app passes all SUSHI_CLAP_* settings from .env to AudioBus and VoiceWakeWorker."""
    from sushi.core.config import load_config
    from sushi.server.app import create_app

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    env_path = tmp_path / "custom.env"
    env_path.write_text(
        "\n".join(
            [
                f"SUSHI_DATA_DIR={data_dir}",
                f"SUSHI_CONFIG_DIR={cfg_dir}",
                "SUSHI_APP_SECRET=env-clap-wiring-secret",
                "SUSHI_WAKE_ENABLED=true",
                "SUSHI_CLAP_PEAK_MIN=0.15",
                "SUSHI_CLAP_RMS_RATIO=16.5",
                "SUSHI_CLAP_MAX_DURATION_MS=125.0",
                "SUSHI_CLAP_MIN_GAP_MS=175.0",
                "SUSHI_CLAP_MAX_GAP_MS=680.0",
                "SUSHI_CLAP_COOLDOWN_S=2.5",
            ]
        ),
        encoding="utf-8",
    )

    cfg = load_config(env_file=env_path, environ={})
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)
    try:
        app = create_app(cfg, memory=mem)
        wk = app.state.wake_worker
        assert wk is not None
        wk_det = wk._detector_factory()
        bus_det = wk._audio_bus._detector
        for det in (wk_det, bus_det):
            assert det._peak_min == 0.15
            assert det._rms_ratio == 16.5
            assert det._max_duration_ms == 125.0
            assert det._min_gap_ms == 175.0
            assert det._max_gap_ms == 680.0
            assert det._cooldown_s == 2.5

        sub_threshold = np.concatenate(
            [
                _silence(160),
                _make_clap_impulse(25, 0.13),
                _silence(260),
                _make_clap_impulse(25, 0.13),
            ]
        )
        assert wk_det.process_wav_bytes(_pcm_to_wav_bytes(sub_threshold)) == []
        above_threshold = np.concatenate(
            [
                _silence(160),
                _make_clap_impulse(25, 0.24),
                _silence(260),
                _make_clap_impulse(25, 0.24),
            ]
        )
        assert len(wk_det.process_wav_bytes(_pcm_to_wav_bytes(above_threshold))) == 1
    finally:
        mem.close()


def test_tts_worker_piper_fallback_kokoro_and_request_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers tts_worker explicit path, legacy Piper synthesize, Kokoro lines, and empty stdin."""
    import json
    import types
    from types import SimpleNamespace

    import sushi.voice.tts_worker as tts_worker

    models_dir = tmp_path / "models"
    models_dir.mkdir()
    explicit_onnx = tmp_path / "custom_voice.onnx"
    explicit_onnx.write_bytes(b"onnx-data")
    assert tts_worker._resolve_piper_model(str(explicit_onnx), models_dir) == explicit_onnx

    class _LegacyPiperVoice:
        config = SimpleNamespace(sample_rate=22_050)

        @classmethod
        def load(cls, _path: str) -> _LegacyPiperVoice:
            return cls()

        def synthesize(self, _text: str) -> list[Any]:
            return [
                SimpleNamespace(audio_int16_bytes=b""),
                SimpleNamespace(audio_int16_bytes=b"\x01\x00\x02\x00"),
            ]

    class _FakeKokoro:
        def __init__(self, *_a: Any) -> None:
            pass

        def create(self, *_a: Any, **_kw: Any) -> tuple[np.ndarray, int]:
            return np.array([0.2, -0.2], dtype=np.float32), 24_000

    tts_worker._PIPER_CACHE.clear()
    tts_worker._KOKORO_CACHE.clear()
    fake_piper_pkg = types.ModuleType("piper")
    fake_piper_voice = types.ModuleType("piper.voice")
    fake_piper_voice.PiperVoice = _LegacyPiperVoice  # type: ignore[attr-defined]
    fake_kokoro = types.ModuleType("kokoro_onnx")
    fake_kokoro.Kokoro = _FakeKokoro  # type: ignore[attr-defined]

    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "piper", fake_piper_pkg)
        mp.setitem(sys.modules, "piper.voice", fake_piper_voice)
        mp.setitem(sys.modules, "kokoro_onnx", fake_kokoro)

        chunks, sr = tts_worker._synth_piper("hello", str(explicit_onnx), models_dir)
        assert chunks == [b"\x01\x00\x02\x00"]
        assert sr == 22_050

        piper_lines = tts_worker._synthesize_request_lines(
            {
                "text": "hello piper",
                "backend": "piper",
                "voice": str(explicit_onnx),
                "models_dir": str(models_dir),
            }
        )
        assert len(piper_lines) == 1
        assert piper_lines[0]["ok"] is True
        assert piper_lines[0]["sample_rate"] == 22_050

        kokoro_lines = tts_worker._synthesize_request_lines(
            {
                "text": "hello kokoro",
                "backend": "kokoro",
                "voice": "af_heart",
                "models_dir": str(models_dir),
            }
        )
        assert len(kokoro_lines) == 1
        assert kokoro_lines[0]["ok"] is True
        assert kokoro_lines[0]["sample_rate"] == 24_000

        mp.setattr(
            tts_worker.sys,
            "stdin",
            io.StringIO("\n   \n" + json.dumps({"text": "   "}) + "\n"),
        )
        out_buf = io.StringIO()
        mp.setattr(tts_worker.sys, "stdout", out_buf)
        assert tts_worker.main() == 0
        parsed = [json.loads(ln) for ln in out_buf.getvalue().strip().splitlines()]
        assert parsed == [{"ok": True, "done": True}]


async def test_wispr_bridge_fallback_errors_pill_lifecycle_and_local_whisper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers WisprBridge fallback chains, error paths, pill lifecycle, and local_whisper mode."""
    from types import SimpleNamespace

    import psutil

    import sushi.voice.stt_engine as stt_mod
    import sushi.voice.wispr_bridge as wispr_mod
    from sushi.voice.stt_engine import SpeechWorkerError
    from sushi.voice.wispr_bridge import (
        EmptyDictationError,
        VoiceBackendError,
        WisprBridge,
        send_hotkey,
        transcribe_groq_wav,
    )

    # 1. send_hotkey swallows modifier-release errors; _default_is_wispr_running skips dead procs
    def _fail_mod_up(vk: int, key_up: bool) -> None:
        if vk == 0x11 and key_up:
            raise RuntimeError("modifier up boom")

    send_hotkey("ctrl+a", key_event_fn=_fail_mod_up)

    class _AccessDeniedProc:
        @property
        def info(self) -> dict[str, Any]:
            raise psutil.AccessDenied(pid=1)

    monkeypatch.setattr(wispr_mod.psutil, "process_iter", lambda **_kw: [_AccessDeniedProc()])
    assert wispr_mod._default_is_wispr_running() is False

    # 2. _EphemeralTkCapturePill missing tkinter + auto-settle + destroy error + default factories
    orig_import = __import__

    def _no_tk_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "tkinter":
            raise ImportError("no tk")
        return orig_import(name, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr("builtins.__import__", _no_tk_import)
        with pytest.raises(VoiceBackendError, match="Tkinter unavailable"):
            wispr_mod._EphemeralTkCapturePill()

    class _SettleWidget:
        def title(self, *_a: Any) -> None:
            return None

        def attributes(self, *_a: Any) -> None:
            return None

        def geometry(self, *_a: Any) -> None:
            return None

        def update_idletasks(self) -> None:
            return None

        def update(self) -> None:
            return None

        def pack(self, **_kw: Any) -> None:
            return None

        def bind(self, *_a: Any) -> None:
            return None

        def destroy(self) -> None:
            raise RuntimeError("already destroyed")

    class _SettleVar:
        def get(self) -> str:
            return "settled text"

    monkeypatch.setitem(
        sys.modules,
        "tkinter",
        SimpleNamespace(
            Tk=lambda: _SettleWidget(),
            Entry=lambda *_a, **_kw: _SettleWidget(),
            StringVar=lambda: _SettleVar(),
        ),
    )
    tk_pill = wispr_mod._EphemeralTkCapturePill()
    assert tk_pill.await_text(0.8) == "settled text"
    tk_pill.destroy()

    cfg_default = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
    default_pill = wispr_mod._default_presence_pill_factory(cfg_default)
    default_pill.destroy()
    async with wispr_mod._default_http_client_factory() as default_client:
        assert default_client.timeout.connect == 30.0

    # 3. transcribe_groq_wav direct http_client and httpx.HTTPError wrapping
    cfg_groq = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        voice_backend="groq",
        groq_api_key="gsk-test-key",
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"text": "ok direct"}))
    ) as direct_client:
        assert await transcribe_groq_wav(b"wav", cfg_groq, http_client=direct_client) == "ok direct"

    def _raise_http_err(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("network down", request=_r)

    with pytest.raises(VoiceBackendError, match="Groq Whisper request failed"):
        await transcribe_groq_wav(
            b"wav",
            cfg_groq,
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(_raise_http_err)
            ),
        )

    # 4. WisprBridge fallback chains, close(), local_whisper, handy OSError, and invalid backend
    mem = _make_memory(tmp_path)
    try:
        fp = FastPathRouter(safety_gate=SafetyGate(mem))

        class _ClosablePill:
            def __init__(self) -> None:
                self.closed = False

            def focus(self) -> None:
                return None

            def await_text(self, _t: float) -> str:
                return ""

            def close(self) -> None:
                self.closed = True

            def destroy(self) -> None:
                return None

        closable = _ClosablePill()
        bridge_wispr_empty = WisprBridge(
            config=SushiConfig(
                data_dir=tmp_path / "data",
                config_dir=tmp_path / "config",
                voice_backend="wispr",
                groq_api_key="gsk-test-key",
            ),
            fast_path=fp,
            is_wispr_running_fn=lambda: True,
            pill_factory=lambda: closable,
            hotkey_fn=lambda _hk: None,
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"text": "   "}))
            ),
            focus_settle_s=0.0,
        )
        res_empty_wav = await bridge_wispr_empty.capture_and_route(
            wav_supplier=lambda: b"wav-data"
        )
        assert res_empty_wav.silent_noop is True
        assert closable.closed is True

        # PresencePill _reset_pill_idle invokes hide_input and show_state(IDLE)
        pill_states: list[Any] = []

        class _ResettablePill:
            def focus(self) -> None:
                return None

            def await_text(self, _t: float) -> str:
                return ""

            def hide_input(self) -> None:
                pill_states.append("hidden")

            def show_state(self, state: Any, status_text: str = "") -> None:
                pill_states.append((state.value, status_text))

            def destroy(self) -> None:
                return None

        bridge_reset = WisprBridge(
            config=cfg_default,
            fast_path=fp,
            presence_pill=_ResettablePill(),  # type: ignore[arg-type]
            is_wispr_running_fn=lambda: True,
            hotkey_fn=lambda _hk: None,
            focus_settle_s=0.0,
        )
        assert (await bridge_reset.capture_and_route()).silent_noop is True
        assert pill_states == ["hidden", ("idle", "Ready")]

        # PresencePill with focus_settle_s > 0 & _await_pill_dictation signature fallback
        class _BadSigPill:
            def focus(self) -> None:
                return None

            @property
            def await_text(self) -> Any:
                return lambda _t: "time now"

            def destroy(self) -> None:
                return None

        bridge_pres = WisprBridge(
            config=cfg_default,
            fast_path=fp,
            presence_pill=_BadSigPill(),  # type: ignore[arg-type]
            is_wispr_running_fn=lambda: True,
            hotkey_fn=lambda _hk: None,
            focus_settle_s=0.005,
        )
        res_pres = await bridge_pres.capture_and_route()
        assert res_pres.text == "time now"

        # Wispr absent: wav_supplier returning None -> silent_noop; no audio -> VoiceBackendError
        bridge_absent = WisprBridge(
            config=SushiConfig(
                data_dir=tmp_path / "data",
                config_dir=tmp_path / "config",
                voice_backend="wispr",
                groq_api_key="gsk-test-key",
            ),
            fast_path=fp,
            is_wispr_running_fn=lambda: False,
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"text": "   "}))
            ),
        )
        empty_sup = await bridge_absent.capture_and_route(wav_supplier=lambda: None)
        assert empty_sup.silent_noop is True
        with pytest.raises(VoiceBackendError, match="no VAD WAV audio provided"):
            await bridge_absent.capture_and_route()
        assert (await bridge_absent.capture_and_route(wav_bytes=b"wav-data")).silent_noop is True

        # Groq fails (500) + local_stt raises EmptyDictationError vs SpeechWorkerError
        class _EmptyOfflineStt:
            async def transcribe(self, _wav: bytes, *, language: str = "en") -> str:
                del language
                return "   "

            async def unload(self) -> None:
                return None

        bridge_both_empty = WisprBridge(
            config=cfg_groq,
            fast_path=fp,
            offline_stt_engine=_EmptyOfflineStt(),
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(500, text="err"))
            ),
        )
        with pytest.raises(EmptyDictationError):
            await bridge_both_empty.capture_and_route(wav_bytes=b"wav-data")

        class _ErrOfflineStt:
            async def transcribe(self, _wav: bytes, *, language: str = "en") -> str:
                del language
                raise SpeechWorkerError("worker crashed")

            async def unload(self) -> None:
                return None

        bridge_both_err = WisprBridge(
            config=cfg_groq,
            fast_path=fp,
            offline_stt_engine=_ErrOfflineStt(),
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(500, text="err"))
            ),
        )
        with pytest.raises(VoiceBackendError, match="offline fallback failed"):
            await bridge_both_err.capture_and_route(wav_bytes=b"wav-data")

        # VOICE_BACKEND=groq missing wav_bytes; VOICE_BACKEND=local_whisper missing & lazy init
        with pytest.raises(VoiceBackendError, match="requires captured WAV bytes"):
            await bridge_both_empty.capture_and_route()

        class _StubLazyOfflineStt:
            def __init__(self, **_kw: Any) -> None:
                pass

            async def transcribe(self, _wav: bytes, *, language: str = "en") -> str:
                del language
                return "what is the current time"

        monkeypatch.setattr(stt_mod, "OfflineSttEngine", _StubLazyOfflineStt)
        bridge_local = WisprBridge(
            config=SushiConfig(
                data_dir=tmp_path / "data",
                config_dir=tmp_path / "config",
                voice_backend="local_whisper",
            ),
            fast_path=fp,
        )
        with pytest.raises(VoiceBackendError, match="local_whisper requires captured WAV bytes"):
            await bridge_local.capture_and_route()
        res_local = await bridge_local.capture_and_route(wav_bytes=b"wav-data")
        assert res_local.backend == "local_whisper"

        # Handy OSError and unsupported backend
        monkeypatch.setattr(
            wispr_mod.subprocess,
            "run",
            lambda *_a, **_kw: (_ for _ in ()).throw(OSError("spawn denied")),
        )
        bridge_handy_oserr = WisprBridge(
            config=SushiConfig(
                data_dir=tmp_path / "data",
                config_dir=tmp_path / "config",
                voice_backend="handy",
                handy_path="handy.exe",
            ),
            fast_path=fp,
        )
        with pytest.raises(VoiceBackendError, match="Failed to execute Handy"):
            await bridge_handy_oserr.capture_and_route()

        bridge_bad_mode = WisprBridge(
            config=SushiConfig(
                data_dir=tmp_path / "data",
                config_dir=tmp_path / "config",
                voice_backend="unknown_mode",
            ),
            fast_path=fp,
        )
        with pytest.raises(VoiceBackendError, match="Unsupported VOICE_BACKEND"):
            await bridge_bad_mode.capture_and_route()
    finally:
        mem.close()

