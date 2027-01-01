"""Red-first TDD tests for Slice 3: Live Voice silent-drop fixes & tool unification."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import wave
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from sushi.body.cua_mcp import CuaMcpBridge
from sushi.body.desktop_tools import DesktopToolDispatcher
from sushi.body.fast_path import OSHandlers
from sushi.body.safety import SafetyGate
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import RouterResponse
from sushi.server.app import create_app
from sushi.voice.audio_bus import AudioBus, _HeadlessOutputBackend
from sushi.voice.clap_vad import BLOCK_SAMPLES, SAMPLE_RATE, SileroVadGate
from sushi.voice.live_session import (
    LiveSessionConfig,
    LiveVoiceSession,
    _live_tool_schemas,
)
from sushi.voice.reaper import IdleModelReaper
from sushi.voice.tts_engine import PcmChunk


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


def _make_wav_bytes(samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.astype(np.int16).tobytes())
    return buf.getvalue()


def _make_prob_vad(
    prob_fn: Any, *, vad_mode: str = "cut_at_pauses", end_silence_ms: float = 250.0
) -> SileroVadGate:
    class _FakeSess:
        def run(self, _names: Any, feed: dict[str, Any]) -> list[np.ndarray]:
            chunk = feed["input"][:, 64:]
            p = float(prob_fn(chunk))
            return [np.array([[p]], dtype=np.float32), feed["state"]]

    return SileroVadGate(
        session=_FakeSess(),
        vad_mode=vad_mode,
        end_silence_ms=end_silence_ms,
        fast_exit_silence_ms=160.0,
        short_command_max_s=1.0,
    )


class _FakeStt:
    def __init__(self, text: str = "what windows are open") -> None:
        self.text = text
        self.calls: list[bytes] = []

    async def transcribe(self, wav_bytes: bytes, *, language: str = "en") -> str:
        _ = language
        self.calls.append(wav_bytes)
        return self.text

    async def unload(self) -> None:
        return None


class _StreamingFakeTts:
    def __init__(self, pcm: bytes = b"\x11\x00" * 320, sample_rate: int = 22050) -> None:
        self.pcm = pcm
        self.sample_rate = sample_rate
        self.spoken: list[str] = []
        self.stream_calls: list[str] = []
        self.urgent_flags: list[bool] = []

    async def synthesize_stream(
        self, text: str, *, cancel_event: asyncio.Event, urgent: bool = False
    ) -> AsyncIterator[PcmChunk]:
        self.urgent_flags.append(bool(urgent))
        self.stream_calls.append(text)
        if not cancel_event.is_set():
            yield PcmChunk(pcm_int16=self.pcm, sample_rate=self.sample_rate)

    async def speak(
        self, text: str, *, cancel_event: asyncio.Event | None = None
    ) -> None:
        _ = cancel_event
        self.spoken.append(text)

    def barge_in(self, **_kw: Any) -> None:
        return None

    async def unload(self) -> None:
        return None


@pytest.mark.asyncio
async def test_offline_fallback_browser_pcm_and_text_route_with_audio_output(
    tmp_path: Path,
) -> None:
    """Offline fallback accepts browser PCM + text, transcribes, replies, and streams TTS PCM."""
    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    cfg = SushiConfig(gemini_api_key="", data_dir=tmp_path / "data", config_dir=tmp_path / "config")
    cua = CuaMcpBridge(config=cfg, safety_gate=gate)
    dispatcher = DesktopToolDispatcher(safety_gate=gate, handlers=OSHandlers(), cua_bridge=cua)
    out_backend = _HeadlessOutputBackend()
    bus = AudioBus(output_backend=out_backend)
    stt = _FakeStt("switch theme to cyber")
    tts = _StreamingFakeTts(pcm=b"\x22\x00" * 400, sample_rate=22050)
    vad = _make_prob_vad(lambda chunk: 0.40 if float(np.max(np.abs(chunk))) > 0.05 else 0.02)

    events: list[dict[str, Any]] = []
    audio_out: list[bytes] = []
    replies_seen: list[str] = []

    async def _reply(txt: str) -> str:
        replies_seen.append(txt)
        return f"Done: {txt}"

    sess = LiveVoiceSession(
        config=cfg,
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        vad_gate=vad,
        offline_stt=stt,
        offline_tts=tts,
        offline_reply_fn=_reply,
        on_event=lambda ev: events.append(ev),
        on_output_audio=lambda chunk: audio_out.append(chunk),
    )
    try:
        assert sess.is_accepting_audio is False
        await sess.start(LiveSessionConfig.from_sushi_config(cfg))
        assert sess.in_offline_fallback is True
        assert sess.is_running is False
        assert sess.is_offline_duplex_active is True
        assert sess.is_accepting_audio is True

        # Acquire browser_mic lease to simulate /ws/live-voice pausing hardware mic capture
        bus.acquire_mic_lease("browser_mic", wait_release_timeout_s=0.1)
        bus.note_browser_mic_frame()

        # Send arbitrary-sized PCM chunk (not exact 512-sample multiples)
        speech_samples = np.full(BLOCK_SAMPLES * 6 + 137, 4000, dtype=np.int16)
        silence_samples = np.zeros(BLOCK_SAMPLES * 12, dtype=np.int16)
        raw_stream = np.concatenate([speech_samples, silence_samples]).tobytes()
        for off in range(0, len(raw_stream), 2048):
            await sess.feed_audio_pcm(raw_stream[off : off + 2048])

        deadline = asyncio.get_running_loop().time() + 2.0
        while asyncio.get_running_loop().time() < deadline:
            if (
                any(
                    ev.get("type") == "live_voice_transcript" and ev.get("role") == "assistant"
                    for ev in events
                )
                and audio_out
            ):
                break
            await asyncio.sleep(0.02)

        assert replies_seen == ["switch theme to cyber"]
        assert any(
            ev.get("type") == "live_voice_transcript"
            and ev.get("role") == "user"
            and ev.get("text") == "switch theme to cyber"
            for ev in events
        )
        assert any(
            ev.get("type") == "live_voice_transcript"
            and ev.get("role") == "assistant"
            and ev.get("text") == "Done: switch theme to cyber"
            for ev in events
        )
        assert audio_out == [tts.pcm]
        assert tts.urgent_flags and all(tts.urgent_flags)
        assert any(
            ev.get("type") == "live_voice_audio_meta" and ev.get("sample_rate") == 22050
            for ev in events
        )

        # feed_text() during offline fallback must NOT silently drop
        audio_out.clear()
        await sess.feed_text("check battery")
        assert "check battery" in replies_seen
        assert any(
            ev.get("type") == "live_voice_transcript"
            and ev.get("role") == "assistant"
            and ev.get("text") == "Done: check battery"
            for ev in events
        )
        assert audio_out == [tts.pcm]
    finally:
        bus.clear_browser_mic()
        bus.release_mic_lease("browser_mic")
        await sess.stop()
        await cua.reap_idle(force=True)
        gate.close()
        mem.close()


@pytest.mark.asyncio
async def test_feed_audio_pcm_uses_vad_gate_threshold_not_hardcoded_0_5(
    tmp_path: Path,
) -> None:
    """In cut_at_pauses mode (threshold=0.30), prob=0.35 triggers speech upload to Gemini Live."""
    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    cfg = SushiConfig(gemini_api_key="test-key", live_duplex=False)
    cua = CuaMcpBridge(config=cfg, safety_gate=gate)
    dispatcher = DesktopToolDispatcher(safety_gate=gate, handlers=OSHandlers(), cua_bridge=cua)
    vad = _make_prob_vad(lambda _chunk: 0.35, vad_mode="cut_at_pauses")
    assert vad.threshold == pytest.approx(0.30)

    sent: list[dict[str, Any]] = []

    class _FakeTransport:
        async def send_realtime_input(self, **kwargs: Any) -> None:
            sent.append(kwargs)

        async def send_tool_response(self, *, function_responses: Any) -> None:
            _ = function_responses

        async def send_client_content(self, **_kwargs: Any) -> None:
            return None

        async def receive(self) -> AsyncIterator[Any]:
            await asyncio.sleep(10.0)
            if False:
                yield None

    @contextlib.asynccontextmanager
    async def _connect(_model: str, _cfg: dict[str, Any]) -> AsyncIterator[_FakeTransport]:
        yield _FakeTransport()

    sess = LiveVoiceSession(
        config=cfg,
        audio_bus=AudioBus(output_backend=_HeadlessOutputBackend(), block_source=lambda: iter(())),
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        vad_gate=vad,
        connect_factory=_connect,
    )
    try:
        await sess.start(LiveSessionConfig.from_sushi_config(cfg))
        await sess.feed_audio_pcm(np.full(BLOCK_SAMPLES, 1200, dtype=np.int16).tobytes())
        assert any("activity_start" in item for item in sent)
        assert any("audio" in item for item in sent)
    finally:
        await sess.stop()
        await cua.reap_idle(force=True)
        gate.close()
        mem.close()


def test_live_tool_schemas_include_all_slice1_and_slice2_tools() -> None:
    """LiveVoiceSession exposes all Slice 1 + Slice 2 tools to Gemini Live."""
    names = {schema["name"] for schema in _live_tool_schemas()}
    expected = {
        "browser_open_url",
        "browser_dom_snapshot",
        "browser_click",
        "browser_type",
        "desktop_observe",
        "paste_text",
        "youtube_search",
        "youtube_get_transcript",
        "set_ui_theme",
        "set_execution_mode",
        "github_action",
        "antigravity_build",
        "render_deploy",
        "run_orchestra_workflow",
    }
    missing = expected - names
    assert not missing, f"Missing Live Voice tool declarations: {sorted(missing)}"


def test_ws_live_voice_offline_fallback_streams_audio_releases_lease_and_aligns_flags(
    tmp_path: Path,
) -> None:
    """/ws/live-voice routes PCM+text in offline fallback, streams binary audio, clears lease."""
    mem = _make_memory(tmp_path)
    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        app_secret="slice3-secret-123",
        gemini_api_key="",
        groq_api_key="",
        tray_enabled=False,
        wake_enabled=False,
        cron_enabled=False,
        wakeword_model=str(tmp_path / "data" / "models" / "missing_hey_sushi.onnx"),
    )

    class _FakeRouter:
        async def stream(self, _msgs: Any, **_kw: Any) -> AsyncIterator[Any]:
            yield SimpleNamespace(delta="Local reply ok.", provider="fake", model="fake-1")

        async def complete(self, _msgs: Any, **_kw: Any) -> RouterResponse:
            return RouterResponse(text="Local reply ok.", provider="fake", model="fake-1")

    fake_tts = _StreamingFakeTts(pcm=b"\x33\x00" * 256, sample_rate=16000)
    app = create_app(cfg, memory=mem, router=_FakeRouter(), tts_engine=fake_tts)
    try:
        with TestClient(app) as client:
            assert (
                client.post("/api/auth/login", json={"secret": cfg.app_secret}).status_code == 200
            )
            with client.websocket_connect(
                "/ws/live-voice", headers={"origin": "http://testserver"}
            ) as ws:
                ready = ws.receive_json()
                assert ready["type"] == "live_voice_ready"

                ws.send_json(
                    {
                        "type": "live_voice_control",
                        "action": "start",
                        "client_playback": True,
                    }
                )
                seen_json: list[dict[str, Any]] = []
                seen_bytes: list[bytes] = []

                for _ in range(8):
                    pkt = ws.receive()
                    if pkt.get("text"):
                        msg = json.loads(pkt["text"])
                        seen_json.append(msg)
                        if msg.get("type") == "live_voice_fallback":
                            break
                    elif pkt.get("bytes"):
                        seen_bytes.append(bytes(pkt["bytes"]))

                status = client.get("/api/presence/status").json()
                assert status["live_voice_mode"] == "offline_duplex"
                assert status["live_voice_active"] is True
                assert status["hey_sushi_loaded"] is False
                assert status["hey_sushi_status"] == "MISSING"

                # Send text turn while in offline fallback -> transcript + binary PCM come back
                ws.send_json({"type": "text", "text": "hello offline live"})
                for _ in range(12):
                    pkt = ws.receive()
                    if pkt.get("text"):
                        seen_json.append(json.loads(pkt["text"]))
                    elif pkt.get("bytes"):
                        seen_bytes.append(bytes(pkt["bytes"]))
                    if (
                        any(
                            m.get("type") == "live_voice_transcript"
                            and m.get("role") == "assistant"
                            for m in seen_json
                        )
                        and seen_bytes
                    ):
                        break

                assert any(
                    m.get("type") == "live_voice_transcript" and m.get("role") == "user"
                    for m in seen_json
                )
                assert any(
                    m.get("type") == "live_voice_transcript"
                    and m.get("role") == "assistant"
                    and "Local reply ok" in str(m.get("text"))
                    for m in seen_json
                )
                assert any(b == fake_tts.pcm for b in seen_bytes)

                # Acquire lease via PCM frame, then disconnect -> lease must be released immediately
                ws.send_bytes(b"\x01\x00" * BLOCK_SAMPLES)
                ws.send_json({"type": "ping"})
                for _ in range(4):
                    pkt = ws.receive()
                    if pkt.get("text") and json.loads(pkt["text"]).get("type") == "pong":
                        break
                assert "browser_mic" in app.state.audio_bus.mic_lease_owners

            assert "browser_mic" not in app.state.audio_bus.mic_lease_owners
            assert app.state.audio_bus.is_browser_mic_active() is False
    finally:
        mem.close()


def test_post_api_voice_falls_back_to_local_faster_whisper_when_groq_key_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /api/voice uses local faster-whisper instead of HTTP 503 when GROQ_API_KEY is unset."""
    mem = _make_memory(tmp_path)
    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        app_secret="voice-fb-secret",
        groq_api_key="",
        tray_enabled=False,
        wake_enabled=False,
        cron_enabled=False,
    )
    app = create_app(cfg, memory=mem)

    async def _fake_transcribe(wav_bytes: bytes, *, language: str = "en") -> str:
        assert wav_bytes.startswith(b"RIFF")
        assert language == "en"
        return "switch theme to cyber"

    monkeypatch.setattr(app.state.offline_stt, "transcribe", _fake_transcribe)
    wav = _make_wav_bytes(np.zeros(1600, dtype=np.int16))
    try:
        with TestClient(app) as client:
            assert (
                client.post("/api/auth/login", json={"secret": cfg.app_secret}).status_code == 200
            )
            res = client.post(
                "/api/voice",
                files={"file": ("cmd.wav", wav, "audio/wav")},
            )
            assert res.status_code == 200, res.text
            body = res.json()
            assert body["text"] == "switch theme to cyber"
            assert body["backend"] == "local_faster_whisper"
    finally:
        mem.close()


def test_app_js_wires_binary_audio_playback_and_client_playback_flag() -> None:
    """app.js handles binary PCM frames, audio_meta, client_playback, and stays CSP-clean."""
    js_path = Path(__file__).resolve().parents[1] / "src" / "sushi" / "server" / "static" / "app.js"
    js = js_path.read_text(encoding="utf-8")
    assert 'binaryType = "arraybuffer"' in js
    assert "client_playback: true" in js
    assert "live_voice_audio_meta" in js
    assert "playLiveOutputPcm" in js
    assert "stopLiveOutputPlayback" in js
    # CSP safety checks on added audio playback code
    assert "innerHTML" not in js
    assert "eval(" not in js
    assert "new Function" not in js


@pytest.mark.asyncio
async def test_live_execute_desktop_task_delegates_without_double_speak(
    tmp_path: Path,
) -> None:
    """_live_execute_desktop_task delegates straight to _stream_chat_turn and reports errors."""
    mem = _make_memory(tmp_path)
    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        app_secret="delegate-secret-123",
        gemini_api_key="",
        groq_api_key="",
        tray_enabled=False,
        wake_enabled=False,
        cron_enabled=False,
        speak_text_replies=True,
    )

    class _FakeRouter:
        async def stream(self, _msgs: Any, **_kw: Any) -> AsyncIterator[Any]:
            yield SimpleNamespace(delta="Switched cleanly.", provider="fake", model="fake-1")

        async def complete(self, _msgs: Any, **_kw: Any) -> RouterResponse:
            return RouterResponse(text="Switched cleanly.", provider="fake", model="fake-1")

    tts = _StreamingFakeTts()
    app = create_app(cfg, memory=mem, router=_FakeRouter(), tts_engine=tts)
    try:
        with TestClient(app) as client:
            assert (
                client.post("/api/auth/login", json={"secret": cfg.app_secret}).status_code == 200
            )
            with client.websocket_connect(
                "/ws/live-voice", headers={"origin": "http://testserver"}
            ) as ws:
                assert ws.receive_json()["type"] == "live_voice_ready"
                ws.send_json({"type": "live_voice_control", "action": "start"})
                for _ in range(8):
                    pkt = ws.receive()
                    if (
                        pkt.get("text")
                        and json.loads(pkt["text"]).get("type") == "live_voice_fallback"
                    ):
                        break
                sess = app.state.live_session
                assert sess is not None
                res = await sess._execute_desktop_task_fn("switch theme to cyber", None)
                assert res["ok"] is True
                assert "cyber" in str(res.get("summary", "")).lower()
                # Check _live_voice_agent_fallback did NOT double-speak via tts_chunker
                reply = await sess._offline_reply_fn("hello there")
                assert "Switched cleanly." in reply
                assert tts.spoken == []
    finally:
        mem.close()
