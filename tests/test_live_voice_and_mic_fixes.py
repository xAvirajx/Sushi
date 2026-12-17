"""Regression and live-contract tests for Issue 1 (Gemini Live) and Issue 6 (Mic Contention)."""

from __future__ import annotations

import asyncio
import contextlib
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from starlette.testclient import TestClient

from sushi.body.cua_mcp import CuaMcpBridge
from sushi.body.desktop_tools import DesktopToolDispatcher
from sushi.body.fast_path import OSHandlers
from sushi.body.safety import SafetyGate
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.privacy_guard import PrivacyRouterGuard
from sushi.server.app import create_app
from sushi.voice import clap_vad
from sushi.voice.audio_bus import AudioBus, AudioBusMode
from sushi.voice.clap_vad import BLOCK_SAMPLES, select_input_stream_params_ex
from sushi.voice.live_session import (
    DEFAULT_VAD_HANGOVER_BLOCKS,
    LiveSessionConfig,
    LiveVoiceSession,
    _default_genai_connect,
    _GenaiSessionAdapter,
)
from sushi.voice.reaper import IdleModelReaper
from sushi.voice.tts_engine import BargeInEvent


class _FakeOutputBackend:
    def __init__(self) -> None:
        self.flushed = 0

    def start(self, _sr: int) -> None:
        return None

    def write(self, _pcm: bytes) -> None:
        return None

    def flush(self) -> float:
        self.flushed += 1
        return 12.0

    def close(self) -> None:
        return None


def _make_dispatcher(tmp_path: Path) -> tuple[SafetyGate, DesktopToolDispatcher]:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)
    gate = SafetyGate(mem)
    cua = CuaMcpBridge(config=SushiConfig(gemini_api_key="test-key"), safety_gate=gate)
    return gate, DesktopToolDispatcher(
        safety_gate=gate,
        handlers=OSHandlers(workspace_dir=tmp_path / "ws"),
        cua_bridge=cua,
    )


@pytest.mark.asyncio
async def test_genai_adapter_enforces_single_argument_per_sdk_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real google-genai AsyncSession raises ValueError whenever len(kwargs) != 1."""
    sent_calls: list[dict[str, Any]] = []

    class _StrictSdkSession:
        async def send_realtime_input(self, **kw: Any) -> None:
            if len(kw) != 1:
                raise ValueError(f"Only one argument can be set, got {len(kw)}: {list(kw)}")
            sent_calls.append(kw)

        async def receive(self):
            if False:
                yield None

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
            self.aio = SimpleNamespace(live=SimpleNamespace(connect=lambda **_ckw: _ConnCtx()))

    class _ConnCtx:
        async def __aenter__(self) -> _StrictSdkSession:
            return _StrictSdkSession()

        async def __aexit__(self, *_a: Any) -> None:
            return None

    fake_genai_pkg = SimpleNamespace(Client=_FakeClient, types=fake_types)
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "google", SimpleNamespace(genai=fake_genai_pkg))
        mp.setitem(sys.modules, "google.genai", fake_genai_pkg)
        mp.setitem(sys.modules, "google.genai.types", fake_types)
        async with _default_genai_connect(
            "gemini-3.8-live",
            {"api_key": "k", "duplex": False},
        ) as adapted:
            assert isinstance(adapted, _GenaiSessionAdapter)
            await adapted.send_realtime_input(activity_end={}, audio_stream_end=True)
            await adapted.send_realtime_input(
                audio={"data": b"\x01\x02", "mime_type": "audio/pcm;rate=16000"},
                text="hello",
            )

    assert all(len(call) == 1 for call in sent_calls)
    # activity_end should win and suppress redundant audio_stream_end in the same call
    assert sent_calls == [
        {"activity_end": "act_end"},
        {"audio": SimpleNamespace(data=b"\x01\x02", mime_type="audio/pcm;rate=16000")},
        {"text": "hello"},
    ]


@pytest.mark.asyncio
async def test_feed_audio_pcm_end_of_speech_sends_single_activity_end_and_flushes_transcript(
    tmp_path: Path,
) -> None:
    """Manual VAD end-of-speech sends only activity_end={} and flushes chunked outputs."""
    gate, dispatcher = _make_dispatcher(tmp_path)
    sent: list[dict[str, Any]] = []

    class _StrictTransport:
        def __init__(self) -> None:
            self._queue: asyncio.Queue[Any] = asyncio.Queue()
            self._done = False

        async def send_realtime_input(self, **kw: Any) -> None:
            if len(kw) != 1:
                raise ValueError(f"Only one argument can be set, got {len(kw)}: {list(kw)}")
            sent.append(kw)

        async def send_tool_response(self, *, function_responses: Any) -> None:
            return None

        async def send_client_content(self, **kw: Any) -> None:
            return None

        async def receive(self):
            while not self._done:
                item = await self._queue.get()
                if item is None:
                    return
                yield item

    transport = _StrictTransport()

    @contextlib.asynccontextmanager
    async def _connect(_model: str, _cfg: dict[str, Any]):
        yield transport

    vad_gate = SimpleNamespace(
        _threshold=0.5,
        _end_silence_blocks=2,
        _fast_exit_silence_blocks=1,
        _short_command_max_blocks=4,
        step_prob=lambda arr: 0.9 if int(np.max(np.abs(arr))) > 100 else 0.0,
    )
    events: list[dict[str, Any]] = []
    bus = AudioBus(vad_gate=vad_gate, output_backend=_FakeOutputBackend())
    sess = LiveVoiceSession(
        config=SushiConfig(gemini_api_key="test-key", live_duplex=False),
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        privacy_guard=PrivacyRouterGuard(),
        connect_factory=_connect,
        vad_gate=vad_gate,
        on_event=lambda ev: events.append(ev),
    )

    await sess.start(
        LiveSessionConfig(model="gemini-3.8-live", api_key="test-key", duplex=False)
    )
    try:
        speech = np.full(BLOCK_SAMPLES, 4000, dtype=np.int16).tobytes()
        silence = np.zeros(BLOCK_SAMPLES, dtype=np.int16).tobytes()
        await sess.feed_audio_pcm(speech)
        # hangover blocks + 1 trigger block
        for _ in range(DEFAULT_VAD_HANGOVER_BLOCKS + 2):
            await sess.feed_audio_pcm(silence)

        assert all(len(kw) == 1 for kw in sent)
        assert {"activity_start": {}} in sent
        assert {"activity_end": {}} in sent
        assert not any("audio_stream_end" in kw for kw in sent)

        # Simulate streamed output transcription followed by separate turn_complete=True message
        await transport._queue.put(
            SimpleNamespace(
                server_content=SimpleNamespace(
                    output_transcription=SimpleNamespace(text="Hello "),
                    turn_complete=False,
                    interrupted=False,
                    model_turn=None,
                )
            )
        )
        await transport._queue.put(
            SimpleNamespace(
                server_content=SimpleNamespace(
                    output_transcription=SimpleNamespace(text="there!"),
                    turn_complete=False,
                    interrupted=False,
                    model_turn=None,
                )
            )
        )
        await transport._queue.put(
            SimpleNamespace(
                server_content=SimpleNamespace(
                    output_transcription=None,
                    turn_complete=True,
                    interrupted=False,
                    model_turn=None,
                )
            )
        )
        await asyncio.sleep(0.05)
        finals = [
            ev
            for ev in events
            if ev.get("type") == "live_voice_transcript"
            and ev.get("role") == "assistant"
            and ev.get("final") is True
        ]
        assert finals and finals[-1]["text"] == "Hello there!"
    finally:
        transport._done = True
        await transport._queue.put(None)
        await sess.stop()


@pytest.mark.asyncio
async def test_default_genai_connect_retries_without_proactive_video_on_1007(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If proactive_video triggers 1007 during connect, retry automatically without proactivity."""
    seen_cfgs: list[Any] = []

    class _FakeSdkSession:
        async def receive(self):
            if False:
                yield None

    class _ConnCtx:
        def __init__(self, cfg: Any) -> None:
            self._cfg = cfg

        async def __aenter__(self) -> _FakeSdkSession:
            seen_cfgs.append(self._cfg)
            if getattr(self._cfg, "proactivity", None) is not None:
                raise RuntimeError(
                    "received 1007 (invalid frame payload data) proactive_video invalid"
                )
            return _FakeSdkSession()

        async def __aexit__(self, *_a: Any) -> None:
            return None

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
        ProactivityConfig=lambda **kw: SimpleNamespace(**kw),
        LiveConnectConfig=lambda **kw: SimpleNamespace(**kw),
    )

    class _FakeClient:
        def __init__(self, **_kw: Any) -> None:
            self.aio = SimpleNamespace(
                live=SimpleNamespace(connect=lambda **ckw: _ConnCtx(ckw["config"]))
            )

    fake_genai_pkg = SimpleNamespace(Client=_FakeClient, types=fake_types)
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "google", SimpleNamespace(genai=fake_genai_pkg))
        mp.setitem(sys.modules, "google.genai", fake_genai_pkg)
        mp.setitem(sys.modules, "google.genai.types", fake_types)
        async with _default_genai_connect(
            "gemini-4-live",
            {"api_key": "k", "duplex": True, "proactive_video": True},
        ):
            pass

    assert len(seen_cfgs) == 2
    assert getattr(seen_cfgs[0], "proactivity", None) is not None
    assert getattr(seen_cfgs[1], "proactivity", None) is None


@pytest.mark.asyncio
async def test_offline_duplex_loop_replies_without_unhandled_task_exception(
    tmp_path: Path,
) -> None:
    """Offline fallback speaks and emits assistant transcript safely even if TTS errors."""
    gate, dispatcher = _make_dispatcher(tmp_path)
    events: list[dict[str, Any]] = []
    vad_gate = SimpleNamespace(
        _threshold=0.5,
        _end_silence_blocks=2,
        _fast_exit_silence_blocks=1,
        _short_command_max_blocks=4,
        step_prob=lambda arr: 0.9 if int(np.max(np.abs(arr))) > 100 else 0.0,
    )
    bus = AudioBus(vad_gate=vad_gate, output_backend=_FakeOutputBackend())
    offline_stt = SimpleNamespace(
        transcribe=lambda _wav, language="en": asyncio.sleep(0, result="Hey Sushi")
    )

    class _FailingTts:
        def barge_in(self, *, reason: str = "vad_speech", cancel_event: Any = None) -> BargeInEvent:
            return BargeInEvent(reason=reason, timestamp=0.0, flushed_ms=0.0)

        async def speak(self, _text: str, cancel_event: Any = None) -> None:
            raise RuntimeError("simulated piper hiccup")

    @contextlib.asynccontextmanager
    async def _fail_connect(_m: str, _c: dict[str, Any]):
        raise RuntimeError("offline")
        yield  # pragma: no cover

    sess = LiveVoiceSession(
        config=SushiConfig(gemini_api_key="test-key"),
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        privacy_guard=PrivacyRouterGuard(),
        connect_factory=_fail_connect,
        vad_gate=vad_gate,
        offline_stt=offline_stt,
        offline_tts=_FailingTts(),
        offline_reply_fn=lambda txt: asyncio.sleep(0, result=f"Offline reply for {txt}"),
        on_event=lambda ev: events.append(ev),
    )
    loop = asyncio.get_running_loop()
    loop_exceptions: list[dict[str, Any]] = []
    prev_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _l, ctx: loop_exceptions.append(ctx))
    try:
        await sess.start(LiveSessionConfig(model="gemini-3.8-live", api_key="test-key"))
        assert sess.in_offline_fallback
        bus.set_mode(AudioBusMode.GEMINI_LIVE)
        speech = np.full(BLOCK_SAMPLES, 4000, dtype=np.int16).tobytes()
        silence = np.zeros(BLOCK_SAMPLES, dtype=np.int16).tobytes()
        bus.process_input_block(np.frombuffer(speech, dtype=np.int16))
        for _ in range(3):
            bus.process_input_block(np.frombuffer(silence, dtype=np.int16))
        await asyncio.sleep(0.15)
        assert any(
            ev.get("type") == "live_voice_transcript"
            and ev.get("role") == "assistant"
            and ev.get("text") == "Offline reply for Hey Sushi"
            for ev in events
        )
    finally:
        await sess.stop()
        await asyncio.sleep(0.05)
        loop.set_exception_handler(prev_handler)

    assert not loop_exceptions


def test_live_voice_ws_catches_feed_audio_pcm_exception_cleanly(tmp_path: Path) -> None:
    """If feed_audio_pcm raises, /ws/live-voice returns an error JSON frame instead of crashing."""
    cfg = SushiConfig(
        gemini_api_key="",
        app_secret="test-secret",
        wake_enabled=False,
        tray_enabled=False,
        data_dir=tmp_path,
    )
    app = create_app(config=cfg)
    with (
        TestClient(app) as client,
        client.websocket_connect("/ws/live-voice") as ws,
    ):
            ws.send_json({"type": "auth", "secret": "test-secret"})
            ready = ws.receive_json()
            assert ready["type"] == "live_voice_ready"

            async def _boom(_pcm: bytes) -> None:
                raise ValueError("Only one argument can be set")

            app.state.live_session = SimpleNamespace(is_running=True, feed_audio_pcm=_boom)
            ws.send_bytes(b"\x01\x02" * 512)
            err = ws.receive_json()
            assert err["type"] == "error"
            assert err["code"] == "live_voice_error"
            assert "Only one argument" in err["message"]


def test_select_input_stream_params_prefers_wasapi_when_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Auto-device selection prefers shared-mode Windows WASAPI over MME to prevent MME error 6."""
    fake_hostapis = [
        {"name": "MME", "default_input_device": 1},
        {"name": "Windows WASAPI", "default_input_device": 9},
    ]
    fake_devices = {
        1: {
            "index": 1,
            "name": "Microphone (Realtek High Defini",
            "hostapi": 0,
            "default_samplerate": 44100.0,
        },
        9: {
            "index": 9,
            "name": "Microphone (Realtek High Definition Audio)",
            "hostapi": 1,
            "default_samplerate": 48000.0,
        },
    }

    def _fake_query_devices(dev: Any = None, kind: str | None = None) -> Any:
        if dev is None and kind == "input":
            return fake_devices[1]
        if isinstance(dev, int):
            return fake_devices[dev]
        return list(fake_devices.values())

    fake_sd = SimpleNamespace(
        query_hostapis=lambda: fake_hostapis,
        query_devices=_fake_query_devices,
        check_input_settings=lambda **_kw: None,
    )
    monkeypatch.setattr(clap_vad, "sd", fake_sd)
    rate, dev_idx, name, _def_sr, _ch = select_input_stream_params_ex(16_000, device=None)
    assert dev_idx == 9
    assert rate == 48_000
    assert "Realtek" in name


def test_mic_probe_uses_running_audio_bus_without_opening_second_stream(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """mic_test reads live AudioBus blocks instead of opening a conflicting InputStream."""
    def _forbid_second_stream(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("Should not open second sounddevice InputStream during mic_test")

    monkeypatch.setattr(clap_vad, "iter_microphone_blocks", _forbid_second_stream)
    monkeypatch.setattr(
        clap_vad,
        "sd",
        SimpleNamespace(InputStream=_forbid_second_stream),
    )
    cfg = SushiConfig(
        gemini_api_key="",
        app_secret="test-secret",
        wake_enabled=False,
        tray_enabled=False,
        data_dir=tmp_path,
    )
    def _stream_blocks():
        for _ in range(40):
            yield np.full(BLOCK_SAMPLES, 500, dtype=np.int16)
            time.sleep(0.01)

    bus = AudioBus(
        block_source=_stream_blocks,
        output_backend=_FakeOutputBackend(),
    )
    app = create_app(config=cfg, audio_bus=bus)
    with TestClient(app) as client:
        bus.start()
        try:
            resp = client.post(
                "/api/voice/mic-test",
                headers={"Authorization": "Bearer test-secret"},
                json={},
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["ok"] is True
            assert data["source"] == "audio_bus_shared"
        finally:
            asyncio.run(bus.stop())


@pytest.mark.asyncio
async def test_genai_adapter_enforces_vad_mode_exclusivity_and_v1beta_for_38_live(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Automatic VAD sends only audio_stream_end; manual VAD sends only ActivityStart/End."""
    client_init_kwargs: list[dict[str, Any]] = []
    connect_configs: list[Any] = []
    sent_calls: list[dict[str, Any]] = []

    class _StrictSdkSession:
        async def send_realtime_input(self, **kw: Any) -> None:
            if len(kw) != 1:
                raise ValueError(f"Only one argument can be set, got {len(kw)}: {list(kw)}")
            sent_calls.append(kw)

        async def receive(self):
            if False:
                yield None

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
        ProactivityConfig=lambda **kw: SimpleNamespace(**kw),
        LiveConnectConfig=lambda **kw: SimpleNamespace(**kw),
    )

    class _ConnCtx:
        def __init__(self, cfg: Any) -> None:
            connect_configs.append(cfg)

        async def __aenter__(self) -> _StrictSdkSession:
            return _StrictSdkSession()

        async def __aexit__(self, *_a: Any) -> None:
            return None

    class _FakeClient:
        def __init__(self, **kw: Any) -> None:
            client_init_kwargs.append(kw)
            self.aio = SimpleNamespace(
                live=SimpleNamespace(connect=lambda **ckw: _ConnCtx(ckw["config"]))
            )

    fake_genai_pkg = SimpleNamespace(Client=_FakeClient, types=fake_types)
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "google", SimpleNamespace(genai=fake_genai_pkg))
        mp.setitem(sys.modules, "google.genai", fake_genai_pkg)
        mp.setitem(sys.modules, "google.genai.types", fake_types)

        # 1. Automatic VAD (duplex=True -> disabled=False): never activity_start/end
        async with _default_genai_connect(
            "gemini-3.8-live",
            {"api_key": "k", "duplex": True, "proactive_video": True},
        ) as adapted_auto:
            await adapted_auto.send_realtime_input(
                activity_start={},
                activity_end={},
                audio_stream_end=True,
            )

        # 2. Manual VAD (duplex=False -> disabled=True): never audio_stream_end
        async with _default_genai_connect(
            "gemini-3.8-live",
            {"api_key": "k", "duplex": False},
        ) as adapted_manual:
            await adapted_manual.send_realtime_input(
                activity_start={},
                activity_end={},
                audio_stream_end=True,
            )

    assert all(kw.get("http_options") == {"api_version": "v1beta"} for kw in client_init_kwargs)
    assert getattr(connect_configs[0], "proactivity", None) is None
    assert connect_configs[0].realtime_input_config.automatic_activity_detection.disabled is False
    assert connect_configs[1].realtime_input_config.automatic_activity_detection.disabled is True
    assert all(len(c) == 1 and next(iter(c.values())) is not None for c in sent_calls)
    assert sent_calls == [
        {"audio_stream_end": True},
        {"activity_start": "act_start"},
        {"activity_end": "act_end"},
    ]


@pytest.mark.asyncio
async def test_live_voice_duplex_automatic_vad_sends_audio_stream_end_on_pause(
    tmp_path: Path,
) -> None:
    """Automatic VAD (duplex=True) emits audio_stream_end=True on pause, never activity markers."""
    gate, dispatcher = _make_dispatcher(tmp_path)
    sent: list[dict[str, Any]] = []

    class _StrictTransport:
        def __init__(self) -> None:
            self._queue: asyncio.Queue[Any] = asyncio.Queue()
            self._done = False

        async def send_realtime_input(self, **kw: Any) -> None:
            if len(kw) != 1:
                raise ValueError(f"Only one argument can be set, got {len(kw)}: {list(kw)}")
            sent.append(kw)

        async def send_tool_response(self, *, function_responses: Any) -> None:
            return None

        async def send_client_content(self, **kw: Any) -> None:
            return None

        async def receive(self):
            while not self._done:
                item = await self._queue.get()
                if item is None:
                    return
                yield item

    transport = _StrictTransport()

    @contextlib.asynccontextmanager
    async def _connect(_model: str, _cfg: dict[str, Any]):
        yield transport

    vad_gate = SimpleNamespace(
        _threshold=0.5,
        _end_silence_blocks=2,
        _fast_exit_silence_blocks=1,
        _short_command_max_blocks=4,
        step_prob=lambda arr: 0.9 if int(np.max(np.abs(arr))) > 100 else 0.0,
    )
    bus = AudioBus(vad_gate=vad_gate, output_backend=_FakeOutputBackend())
    sess = LiveVoiceSession(
        config=SushiConfig(gemini_api_key="test-key", live_duplex=True),
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        privacy_guard=PrivacyRouterGuard(),
        connect_factory=_connect,
        vad_gate=vad_gate,
    )
    await sess.start(
        LiveSessionConfig(model="gemini-3.8-live", api_key="test-key", duplex=True)
    )
    try:
        speech = np.full(BLOCK_SAMPLES, 4000, dtype=np.int16).tobytes()
        silence = np.zeros(BLOCK_SAMPLES, dtype=np.int16).tobytes()
        await sess.feed_audio_pcm(speech)
        for _ in range(DEFAULT_VAD_HANGOVER_BLOCKS + 2):
            await sess.feed_audio_pcm(silence)
        assert all(len(kw) == 1 for kw in sent)
        assert {"audio_stream_end": True} in sent
        assert not any("activity_start" in kw or "activity_end" in kw for kw in sent)
    finally:
        transport._done = True
        await transport._queue.put(None)
        await sess.stop()


def test_audio_bus_mic_lease_pauses_clap_vad_releases_stream_and_resumes_with_backoff(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """AudioBus mic lease cleanly closes clap_vad capture handle and resumes with backoff."""
    import threading

    from sushi.body.fast_path import FastPathRouter
    from sushi.voice.clap_vad import AudioDeviceUnavailableError, VoiceWakeWorker
    from sushi.voice.wispr_bridge import WisprBridge

    stream_events: list[str] = []
    stream_open_ev = threading.Event()
    stream_closed_ev = threading.Event()
    resumed_after_backoff_ev = threading.Event()
    open_attempts = 0
    sleep_delays: list[float] = []

    class _FakeStream:
        def __init__(self) -> None:
            self._aborted = False

        def abort(self) -> None:
            self._aborted = True
            stream_events.append("abort")

        def close(self) -> None:
            stream_events.append("close")
            stream_closed_ev.set()

    def _fake_iter_blocks(**kwargs: Any):
        nonlocal open_attempts
        on_open = kwargs.get("on_stream_open")
        stop_ev = kwargs.get("stop_event")
        open_attempts += 1
        if open_attempts == 2:
            # Simulate transient MME error 6 while hardware driver settles after release
            raise AudioDeviceUnavailableError("Error opening InputStream: MME error 6")
        st = _FakeStream()
        if callable(on_open):
            on_open(st)
        stream_events.append(f"open:{open_attempts}")
        stream_open_ev.set()
        try:
            while not (stop_ev is not None and stop_ev.is_set()) and not st._aborted:
                if open_attempts >= 3:
                    resumed_after_backoff_ev.set()
                yield np.zeros(BLOCK_SAMPLES, dtype=np.int16)
                time.sleep(0.01)
        finally:
            if callable(on_open):
                on_open(None)
            st.close()

    monkeypatch.setattr(clap_vad, "iter_microphone_blocks", _fake_iter_blocks)

    gate, _dispatcher = _make_dispatcher(tmp_path)
    bus = AudioBus(output_backend=_FakeOutputBackend())
    bridge = WisprBridge(
        config=SushiConfig(voice_backend="groq"),
        fast_path=FastPathRouter(safety_gate=gate),
    )
    worker = VoiceWakeWorker(
        bridge=bridge,
        audio_bus=bus,
        mic_reprobe_base_s=0.05,
        mic_reprobe_max_s=0.4,
    )
    orig_wait = worker._wait_retry_backoff

    def _spy_wait(attempt: int) -> tuple[float, int]:
        d, nxt = orig_wait(attempt)
        sleep_delays.append(d)
        return d, nxt

    monkeypatch.setattr(worker, "_wait_retry_backoff", _spy_wait)

    async def _run() -> None:
        worker.start()
        assert stream_open_ev.wait(timeout=2.0)

        # Acquire lease -> VoiceWakeWorker must abort + close MME capture handle BEFORE returning
        stream_closed_ev.clear()
        acquired = bus.acquire_mic_lease("live_voice", wait_release_timeout_s=2.0)
        assert acquired is True
        assert bus.is_mic_leased is True
        assert "live_voice" in bus.mic_lease_owners
        assert stream_closed_ev.is_set()

        # Releasing lease resumes clap_vad, hits transient MME error 6, and backs off cleanly
        bus.release_mic_lease("live_voice")
        assert bus.is_mic_leased is False
        assert resumed_after_backoff_ev.wait(timeout=2.0)
        assert sleep_delays and sleep_delays[0] == pytest.approx(0.05)
        await worker.stop()

    asyncio.run(_run())


def test_ws_live_voice_mic_lease_and_one_shot_action_manage_bus_lease(tmp_path: Path) -> None:
    """Browser mic_lease frames and start_one_shot/stop_one_shot toggle AudioBus mic lease."""
    bus = AudioBus(output_backend=_FakeOutputBackend())
    cfg = SushiConfig(
        gemini_api_key="",
        app_secret="lease-secret",
        wake_enabled=False,
        tray_enabled=False,
        data_dir=tmp_path,
    )
    app = create_app(config=cfg, audio_bus=bus)
    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"secret": "lease-secret"}).status_code == 200
        assert (
            client.post("/api/presence/action", json={"action": "start_one_shot"}).status_code
            == 200
        )
        assert "browser_one_shot" in bus.mic_lease_owners
        assert (
            client.post("/api/presence/action", json={"action": "stop_one_shot"}).status_code
            == 200
        )
        assert "browser_one_shot" not in bus.mic_lease_owners

        with client.websocket_connect(
            "/ws/live-voice", headers={"Origin": "http://testserver"}
        ) as ws:
            ready = ws.receive_json()
            assert ready["type"] == "live_voice_ready"
            ws.send_json({"type": "mic_lease", "action": "acquire"})
            ack = ws.receive_json()
            assert ack["type"] == "mic_lease"
            assert ack["leased"] is True
            assert "browser_mic" in bus.mic_lease_owners
        assert "browser_mic" not in bus.mic_lease_owners


def test_def12_audio_bus_standalone_acquire_mic_lease_closes_stream_without_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DEF-12: AudioBus.start() -> acquire_mic_lease() releases stream without 2s timeout."""
    import threading

    import sushi.voice.audio_bus as audio_bus_mod

    closed_ev = threading.Event()
    opened_ev = threading.Event()

    class _FakeStream:
        def __init__(self) -> None:
            self.aborted = False

        def abort(self) -> None:
            self.aborted = True

        def close(self) -> None:
            closed_ev.set()

    def _fake_iter(**kwargs: Any):
        on_open = kwargs.get("on_stream_open")
        stop_ev = kwargs.get("stop_event")
        st = _FakeStream()
        if callable(on_open):
            on_open(st)
        opened_ev.set()
        try:
            while not (stop_ev is not None and stop_ev.is_set()):
                yield np.zeros(BLOCK_SAMPLES, dtype=np.int16)
                time.sleep(0.01)
        finally:
            if callable(on_open):
                on_open(None)
            st.close()

    monkeypatch.setattr(audio_bus_mod, "iter_microphone_blocks", _fake_iter)
    bus = AudioBus(output_backend=_FakeOutputBackend())
    bus.start()
    try:
        assert opened_ev.wait(timeout=1.0)
        acquired = bus.acquire_mic_lease("live_voice", wait_release_timeout_s=0.4)
        assert acquired is True
        assert closed_ev.is_set()
        bus.release_mic_lease("live_voice")
    finally:
        asyncio.run(bus.stop())
