"""Red-first TDD tests for Slice 3: Gemini 3.8 Live Voice & 1 FPS Share."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import sys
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
from sushi.core.config import BannedModelError, SushiConfig
from sushi.core.memory import MemoryStore
from sushi.presence.pill import PresencePill
from sushi.presence.red_modal import NativeRedModal
from sushi.presence.tray import PresenceState, TrayController
from sushi.voice.audio_bus import AudioBus, AudioBusMode
from sushi.voice.clap_vad import BLOCK_SAMPLES, SAMPLE_RATE, SileroVadGate
from sushi.voice.reaper import IdleModelReaper


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


class _FakeOutputBackend:
    def __init__(self) -> None:
        self.started_rates: list[int] = []
        self.written: bytearray = bytearray()
        self.flushed = 0
        self.closed = False

    def start(self, sample_rate: int) -> None:
        self.started_rates.append(sample_rate)

    def write(self, pcm_int16: bytes) -> None:
        self.written.extend(pcm_int16)

    def flush(self) -> float:
        self.flushed += 1
        sr = self.started_rates[-1] if self.started_rates else 24_000
        ms = (len(self.written) // 2 / sr) * 1000.0
        self.written.clear()
        return ms

    def close(self) -> None:
        self.closed = True
        self.written.clear()


class _FakeLiveTransport:
    """Deterministic fake Gemini Live WSS transport supporting bidirectional events."""

    def __init__(
        self,
        incoming_events: list[Any] | None = None,
        *,
        fail_on_connect: Exception | None = None,
    ) -> None:
        self.incoming: asyncio.Queue[Any] = asyncio.Queue()
        for ev in incoming_events or []:
            self.incoming.put_nowait(ev)
        self.fail_on_connect = fail_on_connect
        self.sent_realtime: list[dict[str, Any]] = []
        self.sent_tool_responses: list[Any] = []
        self.sent_client_content: list[dict[str, Any]] = []
        self.closed = False

    async def send_realtime_input(self, **kwargs: Any) -> None:
        self.sent_realtime.append(kwargs)

    async def send_tool_response(self, *, function_responses: Any) -> None:
        self.sent_tool_responses.append(function_responses)

    async def send_client_content(self, **kwargs: Any) -> None:
        self.sent_client_content.append(kwargs)

    async def receive(self) -> AsyncIterator[Any]:
        while not self.closed:
            ev = await self.incoming.get()
            if ev is None:
                break
            if isinstance(ev, BaseException):
                raise ev
            yield ev

    async def close(self) -> None:
        self.closed = True
        self.incoming.put_nowait(None)


def _speech_block(amp: float = 0.5) -> np.ndarray:
    t = np.arange(BLOCK_SAMPLES, dtype=np.float32) / SAMPLE_RATE
    return (amp * np.sin(2.0 * np.pi * 220.0 * t) * 32767.0).astype(np.int16)


def _fake_vad(speech_threshold: float = 0.12) -> SileroVadGate:
    class _FakeVadSession:
        def run(self, _names: Any, feed: dict[str, Any]) -> list[np.ndarray]:
            chunk = feed["input"][:, 64:]
            energy = float(np.sqrt(np.mean(chunk**2)))
            prob = 0.92 if energy > speech_threshold else 0.02
            return [np.array([[prob]], dtype=np.float32), feed["state"]]

    return SileroVadGate(session=_FakeVadSession())


async def test_live_voice_session_connect_config_pcm_and_reaper_kill_all(tmp_path: Path) -> None:
    """LiveVoiceSession connects with gemini-3.8-live, kills speech workers, streams 16k->24k."""
    from sushi.voice.live_session import LiveSessionConfig, LiveVoiceSession

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    cua = CuaMcpBridge(config=SushiConfig(gemini_api_key="test-key"), safety_gate=gate)
    dispatcher = DesktopToolDispatcher(
        safety_gate=gate,
        handlers=OSHandlers(workspace_dir=tmp_path / "ws"),
        cua_bridge=cua,
    )
    out_backend = _FakeOutputBackend()
    bus = AudioBus(vad_gate=_fake_vad(), output_backend=out_backend)
    pill = PresencePill(headless=True)
    tray = TrayController(headless=True)
    tray.start()

    # Simulate an active offline STT worker that MUST be reaped on Live start
    class _AliveProc:
        pid = 424242

        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            pass

        def wait(self, timeout: float = 1.0) -> int:
            return 0

    killed_pids: list[int] = []
    reaper = IdleModelReaper(
        process_factory=lambda _kind: _AliveProc(),
        kill_fn=lambda pid: killed_pids.append(pid) or True,
    )
    from sushi.voice.reaper import SpeechWorkerKind

    await reaper.acquire(SpeechWorkerKind.STT)
    assert reaper.active_pid == 424242

    # Server message carrying 24 kHz audio across TWO parts + output transcription
    pcm24_part1 = b"\x01\x00" * 240
    pcm24_part2 = b"\x02\x00" * 240
    server_msg = SimpleNamespace(
        server_content=SimpleNamespace(
            model_turn=SimpleNamespace(
                parts=[
                    SimpleNamespace(
                        inline_data=SimpleNamespace(
                            data=pcm24_part1, mime_type="audio/pcm;rate=24000"
                        )
                    ),
                    SimpleNamespace(
                        inline_data=SimpleNamespace(
                            data=pcm24_part2, mime_type="audio/pcm;rate=24000"
                        )
                    ),
                ]
            ),
            input_transcription=SimpleNamespace(text="hello sushi"),
            output_transcription=SimpleNamespace(text="Hi there!"),
            interrupted=False,
            turn_complete=True,
        ),
        tool_call=None,
        tool_call_cancellation=None,
        go_away=None,
        session_resumption_update=SimpleNamespace(new_handle="resume-tok-1", resumable=True),
    )

    transport = _FakeLiveTransport([server_msg])
    connect_calls: list[tuple[str, dict[str, Any]]] = []

    @contextlib.asynccontextmanager
    async def _fake_connect(
        model: str, live_config: dict[str, Any]
    ) -> AsyncIterator[_FakeLiveTransport]:
        connect_calls.append((model, live_config))
        yield transport

    transcripts: list[dict[str, Any]] = []
    cfg = SushiConfig(gemini_api_key="test-key", live_model="gemini-3.8-live", live_duplex=False)

    # Banned model must be hard-rejected
    with pytest.raises(BannedModelError):
        LiveVoiceSession(
            config=SushiConfig(gemini_api_key="test-key", live_model="gemini-2.0-flash-live-001"),
            audio_bus=bus,
            reaper=reaper,
            dispatcher=dispatcher,
            safety_gate=gate,
        )

    session = LiveVoiceSession(
        config=cfg,
        audio_bus=bus,
        reaper=reaper,
        dispatcher=dispatcher,
        safety_gate=gate,
        presence_pill=pill,
        tray_controller=tray,
        connect_factory=_fake_connect,
        on_event=lambda ev: transcripts.append(ev),
        vad_gate=_fake_vad(),
    )

    try:
        await session.start(LiveSessionConfig.from_sushi_config(cfg))
        assert 424242 in killed_pids
        assert reaper.active_kind == SpeechWorkerKind.NONE
        assert bus.mode == AudioBusMode.GEMINI_LIVE
        assert connect_calls[0][0] == "gemini-3.8-live"
        lc = connect_calls[0][1]
        assert lc["response_modalities"] == ["AUDIO"]
        assert "output_audio_transcription" in lc
        assert lc["sliding_window_trigger_tokens"] == 8000
        assert lc["session_resumption"] is True

        # Feed 16 kHz speech block -> sent with audio/pcm;rate=16000
        await session.feed_audio_pcm(_speech_block().tobytes())
        deadline = asyncio.get_running_loop().time() + 2.0
        while asyncio.get_running_loop().time() < deadline:
            if (
                any(c.get("audio") is not None for c in transport.sent_realtime)
                and len(out_backend.written) == len(pcm24_part1) + len(pcm24_part2)
                and any(
                    ev["type"] == "live_voice_transcript" and "Hi there!" in ev["text"]
                    for ev in transcripts
                )
            ):
                break
            await asyncio.sleep(0.01)

        audio_sends = [c for c in transport.sent_realtime if c.get("audio") is not None]
        assert len(audio_sends) >= 1
        assert out_backend.started_rates and out_backend.started_rates[-1] == 24_000
        assert len(out_backend.written) == len(pcm24_part1) + len(pcm24_part2)
        assert any(
            ev["type"] == "live_voice_transcript"
            and ev["role"] == "assistant"
            and "Hi there!" in ev["text"]
            for ev in transcripts
        )
        assert session.resumption_handle == "resume-tok-1"

        # Bounded output ring buffer test: flood > max buffer bytes and verify cap holds
        big_chunk = b"\x05\x00" * 60_000
        for _ in range(10):
            session._enqueue_output_pcm(big_chunk)
        assert session.output_buffer_bytes <= session.max_output_buffer_bytes
    finally:
        await session.stop()
        assert bus.mode == AudioBusMode.PASSIVE_WAKE
        pill.close()
        tray.stop()
        await cua.reap_idle(force=True)
        gate.close()
        mem.close()


async def test_live_voice_anti_echo_vad_gating_and_barge_in(tmp_path: Path) -> None:
    """Default non-duplex suppresses mic during playback; barge-in flushes audio & syncs Pill."""
    from sushi.voice.live_session import LiveSessionConfig, LiveVoiceSession

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    cua = CuaMcpBridge(config=SushiConfig(gemini_api_key="test-key"), safety_gate=gate)
    dispatcher = DesktopToolDispatcher(
        safety_gate=gate,
        handlers=OSHandlers(workspace_dir=tmp_path / "ws"),
        cua_bridge=cua,
    )
    out_backend = _FakeOutputBackend()
    bus = AudioBus(vad_gate=_fake_vad(), output_backend=out_backend)
    pill = PresencePill(headless=True)
    tray = TrayController(headless=True)
    tray.start()
    transport = _FakeLiveTransport()

    @contextlib.asynccontextmanager
    async def _fake_connect(_model: str, _lc: dict[str, Any]) -> AsyncIterator[_FakeLiveTransport]:
        yield transport

    events: list[dict[str, Any]] = []
    cfg = SushiConfig(gemini_api_key="test-key", live_duplex=False)
    session = LiveVoiceSession(
        config=cfg,
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        presence_pill=pill,
        tray_controller=tray,
        connect_factory=_fake_connect,
        on_event=lambda ev: events.append(ev),
        vad_gate=_fake_vad(),
    )

    try:
        await session.start(LiveSessionConfig.from_sushi_config(cfg))
        # Simulate playback active -> anti-echo suppresses mic forwarding in non-duplex mode
        session._mark_speaking(True)
        before_count = len(transport.sent_realtime)
        await session.feed_audio_pcm(_speech_block().tobytes())
        assert len(transport.sent_realtime) == before_count

        # Server interrupted event while speaking -> flushes & syncs LISTENING
        out_backend.start(24_000)
        out_backend.write(b"\x01\x00" * 1000)
        transport.incoming.put_nowait(
            SimpleNamespace(
                server_content=SimpleNamespace(
                    model_turn=None,
                    input_transcription=None,
                    output_transcription=None,
                    interrupted=True,
                    turn_complete=False,
                ),
                tool_call=None,
                tool_call_cancellation=None,
                go_away=None,
                session_resumption_update=None,
            )
        )
        deadline = asyncio.get_running_loop().time() + 2.0
        while asyncio.get_running_loop().time() < deadline:
            if out_backend.flushed >= 1 and tray.state == PresenceState.LISTENING and any(
                ev["type"] == "barge_in" for ev in events
            ):
                break
            await asyncio.sleep(0.01)
        assert out_backend.flushed >= 1
        assert tray.state == PresenceState.LISTENING
        assert any(ev["type"] == "barge_in" for ev in events)

        # Now test duplex=True VAD barge-in during speaking
        await session.stop()
        duplex_cfg = SushiConfig(gemini_api_key="test-key", live_duplex=True)
        transport2 = _FakeLiveTransport()

        @contextlib.asynccontextmanager
        async def _fake_connect2(
            _model: str, _lc: dict[str, Any]
        ) -> AsyncIterator[_FakeLiveTransport]:
            yield transport2

        events.clear()
        session2 = LiveVoiceSession(
            config=duplex_cfg,
            audio_bus=bus,
            reaper=IdleModelReaper(),
            dispatcher=dispatcher,
            safety_gate=gate,
            presence_pill=pill,
            tray_controller=tray,
            connect_factory=_fake_connect2,
            on_event=lambda ev: events.append(ev),
            vad_gate=_fake_vad(),
        )
        await session2.start(LiveSessionConfig.from_sushi_config(duplex_cfg))
        session2._mark_speaking(True)
        out_backend.write(b"\x02\x00" * 500)
        await session2.feed_audio_pcm(_speech_block().tobytes())
        assert any(ev["type"] == "barge_in" and ev["reason"] == "vad_speech" for ev in events)
        assert tray.state == PresenceState.LISTENING
        await session2.stop()
    finally:
        pill.close()
        tray.stop()
        await cua.reap_idle(force=True)
        gate.close()
        mem.close()


async def test_live_voice_tool_calls_safety_gate_and_red_modal(tmp_path: Path) -> None:
    """Live function_calls route via SafetyGate; Red actions pause behind NativeRedModal."""
    from sushi.voice.live_session import LiveSessionConfig, LiveVoiceSession

    mem = _make_memory(tmp_path)
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir(parents=True, exist_ok=True)
    target_file = ws_dir / "secret_note.txt"
    target_file.write_text("keep me", encoding="utf-8")

    deleted_calls: list[str] = []
    gate = SafetyGate(mem, default_ttl_seconds=0.5)
    cua = CuaMcpBridge(config=SushiConfig(gemini_api_key="test-key"), safety_gate=gate)
    dispatcher = DesktopToolDispatcher(
        safety_gate=gate,
        handlers=OSHandlers(
            workspace_dir=ws_dir,
            get_volume_fn=lambda: 42,
            delete_file_fn=lambda p: deleted_calls.append(p) or f"deleted {p}",
        ),
        cua_bridge=cua,
    )
    bus = AudioBus(vad_gate=_fake_vad(), output_backend=_FakeOutputBackend())
    pill = PresencePill(headless=True)
    tray = TrayController(headless=True)
    tray.start()

    # First call Green tool (`get_volume`), then Red tool (`delete_file`) which denies via modal
    modal_decisions = iter(["deny", "approve"])

    class _ScriptedRedBackend:
        def show_red_modal(
            self, *, request_id: str, action: str, summary: str, timeout_s: float
        ) -> str:
            del request_id, action, summary, timeout_s
            return next(modal_decisions, "deny")

    red_modal = NativeRedModal(backend=_ScriptedRedBackend())

    transport = _FakeLiveTransport(
        [
            SimpleNamespace(
                server_content=None,
                tool_call=SimpleNamespace(
                    function_calls=[SimpleNamespace(id="call-green-1", name="get_volume", args={})]
                ),
                tool_call_cancellation=None,
                go_away=None,
                session_resumption_update=None,
            ),
            SimpleNamespace(
                server_content=None,
                tool_call=SimpleNamespace(
                    function_calls=[
                        SimpleNamespace(
                            id="call-red-1",
                            name="delete_file",
                            args={"path": "secret_note.txt"},
                        )
                    ]
                ),
                tool_call_cancellation=None,
                go_away=None,
                session_resumption_update=None,
            ),
        ]
    )

    @contextlib.asynccontextmanager
    async def _fake_connect(_model: str, _lc: dict[str, Any]) -> AsyncIterator[_FakeLiveTransport]:
        yield transport

    cfg = SushiConfig(gemini_api_key="test-key")
    session = LiveVoiceSession(
        config=cfg,
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        presence_pill=pill,
        tray_controller=tray,
        red_modal=red_modal,
        connect_factory=_fake_connect,
        vad_gate=_fake_vad(),
    )

    try:
        await session.start(LiveSessionConfig.from_sushi_config(cfg))
        deadline = asyncio.get_running_loop().time() + 2.0
        while (
            asyncio.get_running_loop().time() < deadline
            and len(transport.sent_tool_responses) < 2
        ):
            await asyncio.sleep(0.01)
        assert len(transport.sent_tool_responses) == 2
        green_resp = transport.sent_tool_responses[0][0]
        red_resp = transport.sent_tool_responses[1][0]
        assert green_resp["id"] == "call-green-1"
        assert green_resp["response"]["ok"] is True
        assert "42%" in green_resp["response"]["output"]

        # Red tool was DENIED by NativeRedModal -> did NOT execute delete_file!
        assert red_resp["id"] == "call-red-1"
        assert red_resp["response"]["ok"] is False
        assert deleted_calls == []
        assert target_file.exists()

        # Now approve a second Red tool call via NativeRedModal -> executes!
        transport.incoming.put_nowait(
            SimpleNamespace(
                server_content=None,
                tool_call=SimpleNamespace(
                    function_calls=[
                        SimpleNamespace(
                            id="call-red-2",
                            name="delete_file",
                            args={"path": "secret_note.txt"},
                        )
                    ]
                ),
                tool_call_cancellation=None,
                go_away=None,
                session_resumption_update=None,
            )
        )
        deadline = asyncio.get_running_loop().time() + 2.0
        while (
            asyncio.get_running_loop().time() < deadline
            and len(transport.sent_tool_responses) < 3
        ):
            await asyncio.sleep(0.01)
        assert len(transport.sent_tool_responses) == 3
        red_resp2 = transport.sent_tool_responses[2][0]
        assert red_resp2["id"] == "call-red-2"
        assert red_resp2["response"]["ok"] is True
        assert deleted_calls == ["secret_note.txt"]
    finally:
        await session.stop()
        pill.close()
        tray.stop()
        await cua.reap_idle(force=True)
        gate.close()
        mem.close()


async def test_live_voice_screen_share_1fps_dedup_and_privacy_guard(tmp_path: Path) -> None:
    """1 FPS screen share defaults OFF, deduplicates frames, and blocks sensitive windows & PII."""
    from PIL import Image

    from sushi.voice.live_session import LiveSessionConfig, LiveVoiceSession

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    cua = CuaMcpBridge(config=SushiConfig(gemini_api_key="test-key"), safety_gate=gate)
    dispatcher = DesktopToolDispatcher(
        safety_gate=gate,
        handlers=OSHandlers(workspace_dir=tmp_path / "ws"),
        cua_bridge=cua,
    )
    bus = AudioBus(vad_gate=_fake_vad(), output_backend=_FakeOutputBackend())
    transport = _FakeLiveTransport()

    @contextlib.asynccontextmanager
    async def _fake_connect(_model: str, _lc: dict[str, Any]) -> AsyncIterator[_FakeLiveTransport]:
        yield transport

    img = Image.new("RGB", (1920, 1080), color=(24, 34, 56))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    raw_jpeg = buf.getvalue()

    titles = iter(["VS Code — main.py", "VS Code — main.py", "1Password — Vault"])

    def _capture_frame() -> tuple[bytes, str]:
        return raw_jpeg, next(titles, "VS Code — main.py")

    events: list[dict[str, Any]] = []
    clock_now = [100.0]
    cfg = SushiConfig(gemini_api_key="test-key", live_screen_fps=1.0)
    session = LiveVoiceSession(
        config=cfg,
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        connect_factory=_fake_connect,
        screen_capture_fn=_capture_frame,
        on_event=lambda ev: events.append(ev),
        clock=lambda: clock_now[0],
        vad_gate=_fake_vad(),
    )

    try:
        await session.start(LiveSessionConfig.from_sushi_config(cfg))
        assert session.screen_share_enabled is False
        # Sending frame while OFF is a no-op
        assert await session.send_screen_frame_once() is False

        # Enable screen share explicitly
        session.set_screen_share(True)
        assert session.screen_share_enabled is True

        # Frame 1 sent (resized <= 1280px)
        assert await session.send_screen_frame_once() is True
        video_sends = [c for c in transport.sent_realtime if c.get("video") is not None]
        assert len(video_sends) == 1
        sent_jpeg = video_sends[0]["video"]["data"]
        with Image.open(io.BytesIO(sent_jpeg)) as resized:
            assert max(resized.size) <= 1280

        # Frame 2 within <1s is rate-limited, and after 1.1s identical bytes are deduplicated
        assert await session.send_screen_frame_once() is False
        clock_now[0] += 1.1
        assert await session.send_screen_frame_once() is False  # unchanged hash -> deduped

        # Frame 3 with sensitive window ("1Password — Vault") auto-pauses & blocks upload
        clock_now[0] += 1.1
        session._last_frame_sha256 = ""  # force hash check past dedup
        assert await session.send_screen_frame_once() is False
        assert session.screen_share_enabled is False
        assert any(ev.get("code") == "VISION_PRIVACY_BLOCKED" for ev in events)

        # [private] mode refuses screen share and PII text blocks Live transmission
        session.set_private_mode(True)
        with pytest.raises(PermissionError):
            session.set_screen_share(True)
        assert session.screen_share_enabled is False
    finally:
        await session.stop()
        await cua.reap_idle(force=True)
        gate.close()
        mem.close()


async def test_live_voice_resumption_1007_reseed_and_offline_fallback(tmp_path: Path) -> None:
    """LiveVoiceSession resumes on 1007/GoAway & falls back to offline STT+TTS."""
    from sushi.voice.live_session import LiveSessionConfig, LiveVoiceSession

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    cua = CuaMcpBridge(config=SushiConfig(gemini_api_key="test-key"), safety_gate=gate)
    dispatcher = DesktopToolDispatcher(
        safety_gate=gate,
        handlers=OSHandlers(workspace_dir=tmp_path / "ws"),
        cua_bridge=cua,
    )
    bus = AudioBus(vad_gate=_fake_vad(), output_backend=_FakeOutputBackend())

    # 1. Test 1007 reconnect + rolling summary re-seed
    t1 = _FakeLiveTransport(
        [
            SimpleNamespace(
                server_content=SimpleNamespace(
                    model_turn=None,
                    input_transcription=SimpleNamespace(text="remind me about milk"),
                    output_transcription=SimpleNamespace(text="Got it, milk."),
                    interrupted=False,
                    turn_complete=True,
                ),
                tool_call=None,
                tool_call_cancellation=None,
                go_away=None,
                session_resumption_update=None,
            ),
            RuntimeError("WebSocket closed 1007 invalid frame"),
        ]
    )
    t2 = _FakeLiveTransport([])
    transports = iter([t1, t2])

    @contextlib.asynccontextmanager
    async def _reconnecting_connect(
        _model: str, _lc: dict[str, Any]
    ) -> AsyncIterator[_FakeLiveTransport]:
        yield next(transports)

    cfg = SushiConfig(gemini_api_key="test-key")
    session = LiveVoiceSession(
        config=cfg,
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        connect_factory=_reconnecting_connect,
        vad_gate=_fake_vad(),
    )
    await session.start(LiveSessionConfig.from_sushi_config(cfg, max_reconnects=2))
    deadline = asyncio.get_running_loop().time() + 2.0
    while asyncio.get_running_loop().time() < deadline and not t2.sent_client_content:
        await asyncio.sleep(0.01)
    assert len(t2.sent_client_content) >= 1
    assert "milk" in json.dumps(t2.sent_client_content[0])
    await session.stop()

    # 2. Test automatic offline STT + router + LocalTts fallback when GEMINI_API_KEY missing / 429
    offline_calls: list[str] = []

    class _FakeStt:
        async def transcribe(self, wav_bytes: bytes, *, language: str = "en") -> str:
            del language
            offline_calls.append(f"stt:{len(wav_bytes)}")
            return "offline hello"

        async def unload(self) -> None:
            pass

    class _FakeTts:
        async def speak(self, text: str, *, cancel_event: asyncio.Event | None = None) -> None:
            del cancel_event
            offline_calls.append(f"tts:{text}")

        def barge_in(self, **_kw: Any) -> Any:
            return None

        async def unload(self) -> None:
            pass

    async def _fake_offline_reply(text: str) -> str:
        offline_calls.append(f"llm:{text}")
        return f"Local reply to: {text}"

    no_key_cfg = SushiConfig(gemini_api_key="")
    fallback_events: list[dict[str, Any]] = []
    fallback_session = LiveVoiceSession(
        config=no_key_cfg,
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        offline_stt=_FakeStt(),
        offline_tts=_FakeTts(),
        offline_reply_fn=_fake_offline_reply,
        on_event=lambda ev: fallback_events.append(ev),
        vad_gate=_fake_vad(),
    )
    await fallback_session.start(LiveSessionConfig.from_sushi_config(no_key_cfg))
    assert fallback_session.in_offline_fallback is True
    reply = await fallback_session.run_offline_fallback_turn(b"RIFFfakewav")
    assert reply == "Local reply to: offline hello"
    assert offline_calls == ["stt:11", "llm:offline hello", "tts:Local reply to: offline hello"]
    assert any(ev.get("type") == "live_voice_fallback" for ev in fallback_events)
    await fallback_session.stop()
    await cua.reap_idle(force=True)
    gate.close()
    mem.close()


def test_server_live_voice_ws_endpoints_auth_and_lifespan_teardown(tmp_path: Path) -> None:
    """app.py exposes authenticated live-voice WS endpoints with 0 MB idle overhead."""
    from sushi.server.app import create_app

    mem = _make_memory(tmp_path)
    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        app_secret="live-voice-test-secret",
        gemini_api_key="test-key",
        tray_enabled=False,
        wake_enabled=False,
        cron_enabled=False,
    )
    app = create_app(cfg, memory=mem)
    assert app.state.live_session is None  # 0 MB idle overhead when inactive

    with TestClient(app) as client:
        # Unauthenticated /ws/live-voice fails closed with 4401
        with client.websocket_connect("/ws/live-voice") as ws:
            ws.send_json({"type": "auth", "secret": "wrong"})
            err = ws.receive_json()
            assert err["type"] == "error"

        # Authenticated /ws/live-voice accepts auth + ping + barge_in control
        with client.websocket_connect("/ws/live-voice") as ws:
            ws.send_json({"type": "auth", "secret": "live-voice-test-secret"})
            ack = ws.receive_json()
            assert ack["type"] == "live_voice_ready"
            ws.send_json({"type": "ping"})
            assert ws.receive_json() == {"type": "pong"}

        # Existing /ws also accepts live_voice_control frames cleanly
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "auth", "secret": "live-voice-test-secret"})
            ws.send_json({"type": "live_voice_control", "action": "barge_in"})
            ev = ws.receive_json()
            assert ev["type"] == "barge_in"
    mem.close()


async def test_live_voice_genai_adapter_feed_text_goaway_cancellation_and_duration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Exercise _GenaiSessionAdapter, _default_genai_connect, feed_text PII block & GoAway."""
    from sushi.core.privacy_guard import PrivacyBlockedError
    from sushi.voice.live_session import (
        LiveSessionConfig,
        LiveVoiceError,
        LiveVoiceSession,
        _default_genai_connect,
        _GenaiSessionAdapter,
    )

    # 1. _default_genai_connect missing key fails loud
    with pytest.raises(LiveVoiceError):
        async with _default_genai_connect("gemini-3.8-live", {"api_key": ""}):
            pass

    # 2. _GenaiSessionAdapter & _default_genai_connect with stub google.genai
    sent_calls: list[tuple[str, Any]] = []

    class _FakeSdkSession:
        async def send_realtime_input(self, **kw: Any) -> None:
            if len(kw) != 1:
                raise ValueError(f"Only one argument can be set, got {len(kw)}: {list(kw)}")
            sent_calls.append(("realtime", kw))

        async def send_tool_response(self, **kw: Any) -> None:
            sent_calls.append(("tool", kw))

        async def send_client_content(self, **kw: Any) -> None:
            sent_calls.append(("client", kw))

        async def receive(self) -> AsyncIterator[Any]:
            yield SimpleNamespace(go_away=True)

    fake_types = SimpleNamespace(
        Blob=lambda **kw: SimpleNamespace(**kw),
        ActivityStart=lambda: "act_start",
        ActivityEnd=lambda: "act_end",
        FunctionResponse=lambda **kw: SimpleNamespace(**kw),
        FunctionDeclaration=lambda **kw: SimpleNamespace(**kw),
        Content=lambda **kw: SimpleNamespace(**kw),
        Part=lambda **kw: SimpleNamespace(**kw),
        Tool=lambda **kw: SimpleNamespace(**kw),
        Modality=SimpleNamespace(AUDIO="AUDIO"),
        AudioTranscriptionConfig=lambda: {},
        SlidingWindow=lambda **kw: SimpleNamespace(**kw),
        ContextWindowCompressionConfig=lambda **kw: SimpleNamespace(**kw),
        SessionResumptionConfig=lambda **kw: SimpleNamespace(**kw),
        AutomaticActivityDetection=lambda **kw: SimpleNamespace(**kw),
        RealtimeInputConfig=lambda **kw: SimpleNamespace(**kw),
        LiveConnectConfig=lambda **kw: SimpleNamespace(**kw),
    )

    class _FakeClient:
        def __init__(self, **_kw: Any) -> None:
            self.aio = SimpleNamespace(
                live=SimpleNamespace(connect=lambda **_ckw: _ConnCtx())
            )

    class _ConnCtx:
        async def __aenter__(self) -> _FakeSdkSession:
            return _FakeSdkSession()

        async def __aexit__(self, *_a: Any) -> None:
            return None

    fake_genai_pkg = SimpleNamespace(Client=_FakeClient, types=fake_types)
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "google", SimpleNamespace(genai=fake_genai_pkg))
        mp.setitem(sys.modules, "google.genai", fake_genai_pkg)
        mp.setitem(sys.modules, "google.genai.types", fake_types)
        async with _default_genai_connect(
            "gemini-3.8-live",
            {"api_key": "k", "duplex": True, "resumption_handle": "h1"},
        ) as adapted:
            assert isinstance(adapted, _GenaiSessionAdapter)
            await adapted.send_realtime_input(
                audio={"data": b"\x00\x01", "mime_type": "audio/pcm;rate=16000"},
                video={"data": b"\xff\xd8", "mime_type": "image/jpeg"},
                text="hi",
                audio_stream_end=True,
                activity_start=True,
                activity_end=True,
            )
            await adapted.send_tool_response(
                function_responses=[{"id": "1", "name": "get_volume", "response": {"ok": True}}]
            )
            await adapted.send_client_content(turns="resume", turn_complete=False)
    realtime_calls = [kw for typ, kw in sent_calls if typ == "realtime"]
    # duplex=True (automatic VAD) omits activity_start/end and keeps audio_stream_end
    assert len(realtime_calls) == 4
    assert all(len(kw) == 1 for kw in realtime_calls)
    assert not any("activity_start" in kw or "activity_end" in kw for kw in realtime_calls)
    assert len(sent_calls) == 6

    # 3. feed_text PrivacyRouterGuard, tool_call_cancellation, GoAway & max_duration_s
    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    cua = CuaMcpBridge(config=SushiConfig(gemini_api_key="test-key"), safety_gate=gate)
    dispatcher = DesktopToolDispatcher(
        safety_gate=gate,
        handlers=OSHandlers(workspace_dir=tmp_path / "ws"),
        cua_bridge=cua,
    )
    bus = AudioBus(vad_gate=_fake_vad(), output_backend=_FakeOutputBackend())
    t1 = _FakeLiveTransport(
        [
            SimpleNamespace(
                server_content=None,
                tool_call=SimpleNamespace(
                    function_calls=[
                        SimpleNamespace(id="cancel-me", name="wait", args={"seconds": 2.0})
                    ]
                ),
                tool_call_cancellation=SimpleNamespace(ids=["cancel-me"]),
                go_away=SimpleNamespace(time_left="5s"),
                session_resumption_update=None,
            )
        ]
    )
    t2 = _FakeLiveTransport([])
    conns = iter([t1, t2])

    @contextlib.asynccontextmanager
    async def _goaway_connect(_m: str, _lc: dict[str, Any]) -> AsyncIterator[_FakeLiveTransport]:
        yield next(conns)

    cfg = SushiConfig(gemini_api_key="test-key")
    out_audio_chunks: list[bytes] = []
    sess = LiveVoiceSession(
        config=cfg,
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        connect_factory=_goaway_connect,
        vad_gate=_fake_vad(),
        on_output_audio=lambda ch: out_audio_chunks.append(ch),
    )
    try:
        await sess.start(LiveSessionConfig.from_sushi_config(cfg, max_duration_s=1.0))
        await sess.feed_text("Hello live session")
        with pytest.raises(PrivacyBlockedError):
            await sess.feed_text("My PAN is ABCDE1234F")
        sess._enqueue_output_pcm(b"\x01\x00" * 160)
        # Exercise silence overhang -> activity_end
        for _ in range(25):
            await sess.feed_audio_pcm(bytes(BLOCK_SAMPLES * 2))
        deadline = asyncio.get_running_loop().time() + 2.0
        while asyncio.get_running_loop().time() < deadline and (
            not t1.sent_realtime or not out_audio_chunks
        ):
            await asyncio.sleep(0.01)
        assert len(t1.sent_realtime) >= 1
        assert len(out_audio_chunks) == 1
    finally:
        await sess.stop()
        await cua.reap_idle(force=True)
        gate.close()
        mem.close()

    # 4. Exercise _default_screen_capture with stub mss
    from sushi.voice.live_session import _default_screen_capture

    class _FakeGrab:
        size = (32, 32)
        rgb = b"\x20\x40\x60" * (32 * 32)

    class _FakeMssCtx:
        monitors = [{"left": 0, "top": 0, "width": 32, "height": 32}]

        def __enter__(self) -> _FakeMssCtx:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def grab(self, _mon: Any) -> _FakeGrab:
            return _FakeGrab()

    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "mss", SimpleNamespace(mss=lambda: _FakeMssCtx()))
        mp.setattr("sushi.voice.live_session._get_foreground_window_title", lambda: "")
        mp.setattr("sushi.body.os_primitives.list_windows", lambda: [(1, "Test Window")])
        cap_bytes, cap_title = _default_screen_capture()
        assert cap_bytes[:2] == b"\xff\xd8"
        assert cap_title == "Test Window"


def test_server_live_voice_ws_control_and_presence_actions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise /ws/live-voice control, text privacy block, and /api/presence/action paths."""
    from sushi.body import os_primitives
    from sushi.server.app import create_app

    class _FakeAudioEndpoint:
        def __init__(self) -> None:
            self.level = 0.5

        def GetMasterVolumeLevelScalar(self) -> float:
            return self.level

        def SetMasterVolumeLevelScalar(self, val: float, _ctx: object) -> None:
            self.level = float(val)

    fake_endpoint = _FakeAudioEndpoint()
    monkeypatch.setattr(
        os_primitives, "_default_pycaw_endpoint", lambda: (fake_endpoint, lambda: None)
    )

    mem = _make_memory(tmp_path)
    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        app_secret="lv-ctrl-secret-123",
        gemini_api_key="test-key",
        tray_enabled=False,
        wake_enabled=False,
        cron_enabled=False,
    )
    app = create_app(cfg, memory=mem)
    hdrs = {"Authorization": "Bearer lv-ctrl-secret-123"}

    try:
        with TestClient(app) as client:
            for act in (
                "toggle_wake",
                "toggle_screen_share",
                "mute_tts",
                "stop_speaking",
                "show_pairing_code",
            ):
                r = client.post("/api/presence/action", headers=hdrs, json={"action": act})
                assert r.status_code == 200

            pill_r = client.post(
                "/api/presence/action",
                headers=hdrs,
                json={"action": "pill_command", "text": "set volume to 50%"},
            )
            assert pill_r.status_code == 200
            assert pill_r.json()["fast_path_matched"] is True

            bad_r = client.post(
                "/api/presence/action", headers=hdrs, json={"action": "unknown_act"}
            )
            assert bad_r.status_code == 400

            with client.websocket_connect("/ws/live-voice") as ws:
                ws.send_json({"type": "auth", "secret": "lv-ctrl-secret-123"})
                assert ws.receive_json()["type"] == "live_voice_ready"
                ws.send_json({"type": "live_voice_control", "action": "screen_share_on"})
                assert ws.receive_json()["screen_share"] is True
                ws.send_json({"type": "live_voice_control", "action": "screen_share_off"})
                assert ws.receive_json()["screen_share"] is False
                ws.send_json({"type": "live_voice_control", "action": "invalid_act"})
                assert ws.receive_json()["type"] == "error"
    finally:
        mem.close()


async def test_live_voice_tool_allowlist_wait_classification_and_privacy_redaction(
    tmp_path: Path,
) -> None:
    """LiveVoiceSession rejects unknown tools, classifies wait, and redacts secrets."""
    import io
    from types import SimpleNamespace

    from PIL import Image

    from sushi.body.cua_mcp import CuaMcpBridge
    from sushi.body.desktop_tools import DesktopToolDispatcher
    from sushi.body.fast_path import OSHandlers
    from sushi.body.safety import ExecutionRequest, SafetyGate, SafetyTier
    from sushi.presence.red_modal import NativeRedModal
    from sushi.voice.audio_bus import AudioBus, _HeadlessOutputBackend
    from sushi.voice.live_session import LiveSessionConfig, LiveVoiceSession
    from sushi.voice.reaper import IdleModelReaper

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    cua = CuaMcpBridge(config=SushiConfig(gemini_api_key="test-key"), safety_gate=gate)
    try:
        # 1. 'wait' passes SafetyGate classification cleanly as Tier-0 GREEN
        assert (
            gate.classify(ExecutionRequest("wait", 0, {"seconds": 0.1}, source="live_voice"))
            == SafetyTier.GREEN
        )

        modal_summaries: list[str] = []
        sent_responses: list[Any] = []
        events: list[dict[str, Any]] = []

        class _SpyModalBackend:
            def show_red_modal(
                self, *, request_id: str, action: str, summary: str, timeout_s: float
            ) -> str:
                del request_id, action, timeout_s
                modal_summaries.append(summary)
                return "deny"

        class _SpyTransport:
            async def send_tool_response(self, *, function_responses: list[dict[str, Any]]) -> None:
                sent_responses.extend(function_responses)

        buf = io.BytesIO()
        Image.new("RGB", (64, 64), color="blue").save(buf, format="JPEG")
        png_bytes = buf.getvalue()

        cfg = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            gemini_api_key="AIzaSyLiveVoiceSecretValue1234567890",
        )
        ws_dir = tmp_path / "ws"
        ws_dir.mkdir()
        dispatcher = DesktopToolDispatcher(
            safety_gate=gate,
            handlers=OSHandlers(workspace_dir=ws_dir),
            cua_bridge=cua,
        )
        session = LiveVoiceSession(
            config=cfg,
            audio_bus=AudioBus(
                output_backend=_HeadlessOutputBackend(),
                block_source=lambda: iter(()),
            ),
            reaper=IdleModelReaper(),
            dispatcher=dispatcher,
            safety_gate=gate,
            red_modal=NativeRedModal(backend=_SpyModalBackend()),  # type: ignore[arg-type]
            screen_capture_fn=lambda: (
                png_bytes,
                "1Password - Token gsk_secretLeakValue9876543210987654321",
            ),
            on_event=lambda ev: events.append(ev),
        )
        session._session_cfg = LiveSessionConfig.from_sushi_config(cfg)
        session._transport = _SpyTransport()
        session._running = True

        # 2. Unknown hallucinated tool rejected fail-closed BEFORE NativeRedModal
        await session._execute_tool_call(
            SimpleNamespace(id="c-unk", name="eval_python_backdoor", args={"code": "1+1"})
        )
        assert modal_summaries == []
        assert sent_responses[-1]["response"]["error_code"] == "UNKNOWN_TOOL"

        # 3. Redacted secret inside Red tool args in NativeRedModal summary
        await session._execute_tool_call(
            SimpleNamespace(
                id="c-del",
                name="delete_file",
                args={"path": "note.txt", "note": "AIzaSyArgSecretToken999999999999999"},
            )
        )
        assert len(modal_summaries) == 1
        assert "AIzaSyArgSecretToken" not in modal_summaries[0]

        # 4. VISION_PRIVACY_BLOCKED redacts raw window_title before emitting event
        session._screen_share_enabled = True
        assert await session.send_screen_frame_once() is False
        priv_events = [e for e in events if e.get("code") == "VISION_PRIVACY_BLOCKED"]
        assert len(priv_events) == 1
        assert "gsk_secretLeakValue" not in str(priv_events[0])
    finally:
        await cua.reap_idle(force=True)
        gate.close()
        mem.close()

