"""TDD tests for Stage 9: Sushi Skydive Mode (Continuous Live Vision+Audio & Mid-Task Steering)."""

from __future__ import annotations

import asyncio
import contextlib
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from PIL import Image

from sushi.body.cua_mcp import CuaMcpBridge
from sushi.body.desktop_tools import DesktopToolDispatcher
from sushi.body.fast_path import OSHandlers
from sushi.body.safety import SafetyGate, SafetyTier
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.presence.red_modal import NativeRedModal
from sushi.voice.audio_bus import AudioBus
from sushi.voice.clap_vad import BLOCK_SAMPLES, SAMPLE_RATE, SileroVadGate
from sushi.voice.reaper import IdleModelReaper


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
    def __init__(self, incoming_events: list[Any] | None = None) -> None:
        self.incoming: asyncio.Queue[Any] = asyncio.Queue()
        for ev in incoming_events or []:
            self.incoming.put_nowait(ev)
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

    async def receive(self) -> Any:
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


def _make_jpeg_bytes(width: int, height: int, color: tuple[int, int, int]) -> bytes:
    img = Image.new("RGB", (width, height), color)
    try:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
        return buf.getvalue()
    finally:
        img.close()


def _make_patterned_jpeg(
    width: int, height: int, *, stripe_x: int, bg: tuple[int, int, int]
) -> bytes:
    img = Image.new("RGB", (width, height), bg)
    try:
        for x in range(max(0, stripe_x), min(width, stripe_x + 40)):
            for y in range(height):
                img.putpixel((x, y), (255, 255, 255))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
        return buf.getvalue()
    finally:
        img.close()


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

    return SileroVadGate(session=_FakeVadSession(), threshold=0.5)


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


def _make_config(tmp_path: Path, **overrides: Any) -> SushiConfig:
    base = dict(
        gemini_api_key="AIzaFakeSkydiveKey123456",
        app_secret="test-secret",
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
    )
    base.update(overrides)
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "workspace").mkdir(parents=True, exist_ok=True)
    return SushiConfig(**base)


@pytest.mark.asyncio
async def test_skydive_smart_diff_skips_identical_frames_and_bounds_to_960x540_at_1fps(
    tmp_path: Path,
) -> None:
    from sushi.voice.skydive_session import SkydiveSession, SkydiveSessionConfig

    cfg = _make_config(tmp_path)
    bus = AudioBus(output_backend=_FakeOutputBackend(), vad_gate=_fake_vad())
    gate = SafetyGate(_make_memory(tmp_path))
    handlers = OSHandlers(workspace_dir=tmp_path / "workspace")
    dispatcher = DesktopToolDispatcher(
        safety_gate=gate,
        handlers=handlers,
        cua_bridge=CuaMcpBridge(config=cfg, safety_gate=gate),
    )

    frame_a = _make_patterned_jpeg(1920, 1080, stripe_x=100, bg=(20, 30, 40))
    frame_b = _make_patterned_jpeg(1920, 1080, stripe_x=500, bg=(20, 30, 40))
    frames = [
        (frame_a, "Notepad"),
        (frame_a, "Notepad"),
        (frame_b, "Notepad"),
        (frame_b, "Notepad"),
    ]
    frame_idx = 0

    def _capture() -> tuple[bytes, str]:
        nonlocal frame_idx
        item = frames[min(frame_idx, len(frames) - 1)]
        frame_idx += 1
        return item

    now_box = [100.0]
    transport = _FakeLiveTransport()

    @contextlib.asynccontextmanager
    async def _connect(_model: str, _cfg: dict[str, Any]):
        yield transport

    session = SkydiveSession(
        config=cfg,
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        connect_factory=_connect,
        screen_capture_fn=_capture,
        clock=lambda: now_box[0],
    )

    try:
        await session.start(SkydiveSessionConfig.from_sushi_config(cfg))
        assert session.screen_share_enabled is True

        # Frame 0 (new) -> sent
        assert await session.send_screen_frame_once() is True
        # Within 1s window -> rate limited (<= 1 FPS)
        now_box[0] = 100.4
        assert await session.send_screen_frame_once() is False
        # Frame 1 (identical to Frame 0) after 1s -> skipped (0 redundant JPEG sends)
        now_box[0] = 101.1
        assert await session.send_screen_frame_once() is False
        # Frame 2 (changed) after 1s -> sent
        now_box[0] = 102.2
        assert await session.send_screen_frame_once() is True
        # Frame 3 (identical to Frame 2) after 1s -> skipped
        now_box[0] = 103.3
        assert await session.send_screen_frame_once() is False

        video_frames = [m["video"] for m in transport.sent_realtime if "video" in m]
        assert len(video_frames) == 2
        for vf in video_frames:
            assert vf["mime_type"] == "image/jpeg"
            with Image.open(io.BytesIO(vf["data"])) as img:
                assert img.width <= 960
                assert img.height <= 540
        # Zero disk retention check
        assert list((tmp_path / "data").glob("*.jpg")) == []
        assert list((tmp_path / "data").glob("*.pcm")) == []
    finally:
        await session.stop()


@pytest.mark.asyncio
async def test_skydive_goaway_reconnects_seamlessly_with_resumption_token_and_compression(
    tmp_path: Path,
) -> None:
    from sushi.voice.skydive_session import (
        SkydiveSession,
        SkydiveSessionConfig,
        SkydiveState,
    )

    cfg = _make_config(tmp_path)
    bus = AudioBus(output_backend=_FakeOutputBackend(), vad_gate=_fake_vad())
    gate = SafetyGate(_make_memory(tmp_path))
    handlers = OSHandlers(workspace_dir=tmp_path / "workspace")
    dispatcher = DesktopToolDispatcher(
        safety_gate=gate,
        handlers=handlers,
        cua_bridge=CuaMcpBridge(config=cfg, safety_gate=gate),
    )

    connect_configs: list[dict[str, Any]] = []
    t1 = _FakeLiveTransport(
        incoming_events=[
            SimpleNamespace(
                session_resumption_update=SimpleNamespace(
                    new_handle="resume-tok-2h-001", resumable=True
                ),
                server_content=None,
                tool_call=None,
                tool_call_cancellation=None,
                go_away=None,
            ),
            SimpleNamespace(
                session_resumption_update=None,
                server_content=None,
                tool_call=None,
                tool_call_cancellation=None,
                go_away=SimpleNamespace(time_left="10s"),
            ),
        ]
    )
    t2 = _FakeLiveTransport()
    transports = [t1, t2]

    @contextlib.asynccontextmanager
    async def _connect(_model: str, live_cfg: dict[str, Any]):
        connect_configs.append(live_cfg)
        yield transports[len(connect_configs) - 1]

    events: list[dict[str, Any]] = []
    session = SkydiveSession(
        config=cfg,
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        connect_factory=_connect,
        screen_capture_fn=lambda: (_make_jpeg_bytes(640, 360, (10, 10, 10)), "Desktop"),
        on_event=lambda ev: events.append(ev),
    )

    try:
        await session.start(SkydiveSessionConfig.from_sushi_config(cfg))
        for _ in range(40):
            if len(connect_configs) >= 2 and session.skydive_state == SkydiveState.SKYDIVE_WATCHING:
                break
            await asyncio.sleep(0.02)

        assert len(connect_configs) == 2
        assert connect_configs[0]["sliding_window_trigger_tokens"] > 0
        assert connect_configs[0]["session_resumption"] is True
        assert connect_configs[1]["resumption_handle"] == "resume-tok-2h-001"
        assert session.resumption_handle == "resume-tok-2h-001"
        assert session.is_running is True
        states = [ev["state"] for ev in events if ev.get("type") == "skydive_state"]
        assert SkydiveState.SKYDIVE_RESUMING.value in states
        assert states[-1] == SkydiveState.SKYDIVE_WATCHING.value
    finally:
        await session.stop()


@pytest.mark.asyncio
async def test_skydive_mid_task_steering_cancels_queued_actions_flushes_audio_and_feeds_text(
    tmp_path: Path,
) -> None:
    from sushi.voice.skydive_session import SkydiveSession, SkydiveSessionConfig

    cfg = _make_config(tmp_path)
    out_backend = _FakeOutputBackend()
    bus = AudioBus(output_backend=out_backend, vad_gate=_fake_vad())
    gate = SafetyGate(_make_memory(tmp_path))
    handlers = OSHandlers(workspace_dir=tmp_path / "workspace")

    action_started = asyncio.Event()
    release_first_action = asyncio.Event()
    executed_calls: list[str] = []

    class _SlowCua(CuaMcpBridge):
        async def execute(self, action: Any) -> Any:
            executed_calls.append(f"{action.tool_name}:{action.args}")
            if action.tool_name == "click" and action.args.get("label") == "First":
                action_started.set()
                await release_first_action.wait()
            return SimpleNamespace(ok=True, output="ok", safety_tier=SafetyTier.GREEN)

    dispatcher = DesktopToolDispatcher(
        safety_gate=gate,
        handlers=handlers,
        cua_bridge=_SlowCua(config=cfg, safety_gate=gate),
    )

    t = _FakeLiveTransport()

    @contextlib.asynccontextmanager
    async def _connect(_model: str, live_cfg: dict[str, Any]):
        # Verify NON_BLOCKING tool declarations are registered
        decls = live_cfg.get("tools", [])
        names = {d["name"] for d in decls}
        expected_tools = {
            "click",
            "type",
            "hotkey",
            "scroll",
            "launch_app",
            "annotate_screen",
            "show_overlay_text",
            "clear_overlay",
        }
        assert expected_tools.issubset(names)
        assert all(d.get("behavior") == "NON_BLOCKING" for d in decls)
        yield t

    events: list[dict[str, Any]] = []
    session = SkydiveSession(
        config=cfg,
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        connect_factory=_connect,
        screen_capture_fn=lambda: (_make_jpeg_bytes(640, 360, (10, 10, 10)), "Editor"),
        on_event=lambda ev: events.append(ev),
    )

    try:
        await session.start(SkydiveSessionConfig.from_sushi_config(cfg))
        # Queue 3 non-blocking actions + enqueue output PCM audio
        t.incoming.put_nowait(
            SimpleNamespace(
                session_resumption_update=None,
                go_away=None,
                tool_call_cancellation=None,
                server_content=SimpleNamespace(
                    interrupted=False,
                    turn_complete=False,
                    model_turn=SimpleNamespace(
                        parts=[
                            SimpleNamespace(
                                inline_data=SimpleNamespace(data=b"\x01\x02" * 4800)
                            )
                        ]
                    ),
                    input_transcription=None,
                    output_transcription=None,
                ),
                tool_call=SimpleNamespace(
                    function_calls=[
                        SimpleNamespace(id="c1", name="click", args={"label": "First"}),
                        SimpleNamespace(id="c2", name="click", args={"label": "Second"}),
                        SimpleNamespace(id="c3", name="type", args={"text": "wrong"}),
                    ]
                ),
            )
        )

        await asyncio.wait_for(action_started.wait(), timeout=2.0)
        # Wait briefly so c2 and c3 are queued behind c1
        await asyncio.sleep(0.05)

        # User steers mid-task: "No, click the second one"
        await session.steer("No, click the second one", reason="hotkey")
        release_first_action.set()
        await asyncio.sleep(0.08)

        # c2 and c3 (queued non-started actions) must be cancelled before executing!
        assert executed_calls == ["click:{'label': 'First'}"]
        assert out_backend.flushed >= 1
        assert session.output_buffer_bytes == 0
        assert any(m.get("text") == "No, click the second one" for m in t.sent_realtime)

        flat_responses = [
            fr
            for batch in t.sent_tool_responses
            for fr in batch
        ]
        cancelled_ids = {
            fr["id"]
            for fr in flat_responses
            if fr["response"].get("cancelled") is True
            or fr["response"].get("error_code") == "STEERING_CANCELLED"
        }
        assert {"c2", "c3"}.issubset(cancelled_ids)
    finally:
        release_first_action.set()
        await session.stop()


@pytest.mark.asyncio
async def test_skydive_sensitive_window_pauses_and_resumes_screen_streaming(
    tmp_path: Path,
) -> None:
    from sushi.voice.skydive_session import SkydiveSession, SkydiveSessionConfig

    cfg = _make_config(tmp_path)
    bus = AudioBus(output_backend=_FakeOutputBackend(), vad_gate=_fake_vad())
    gate = SafetyGate(_make_memory(tmp_path))
    handlers = OSHandlers(workspace_dir=tmp_path / "workspace")
    dispatcher = DesktopToolDispatcher(
        safety_gate=gate,
        handlers=handlers,
        cua_bridge=CuaMcpBridge(config=cfg, safety_gate=gate),
    )

    f1 = _make_patterned_jpeg(640, 360, stripe_x=40, bg=(10, 20, 30))
    f2 = _make_patterned_jpeg(640, 360, stripe_x=200, bg=(10, 20, 30))
    f3 = _make_patterned_jpeg(640, 360, stripe_x=360, bg=(10, 20, 30))
    captures = [
        (f1, "Visual Studio Code"),
        (f2, "1Password - Vault"),
        (f2, ".env - Notepad"),
        (f3, "Visual Studio Code"),
    ]
    idx = 0

    def _capture() -> tuple[bytes, str]:
        nonlocal idx
        val = captures[min(idx, len(captures) - 1)]
        idx += 1
        return val

    now_box = [10.0]
    t = _FakeLiveTransport()

    @contextlib.asynccontextmanager
    async def _connect(_model: str, _cfg: dict[str, Any]):
        yield t

    events: list[dict[str, Any]] = []
    session = SkydiveSession(
        config=cfg,
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        connect_factory=_connect,
        screen_capture_fn=_capture,
        on_event=lambda ev: events.append(ev),
        clock=lambda: now_box[0],
    )

    try:
        await session.start(SkydiveSessionConfig.from_sushi_config(cfg))
        assert await session.send_screen_frame_once() is True
        now_box[0] = 11.2
        assert await session.send_screen_frame_once() is False
        assert session.privacy_paused is True
        now_box[0] = 12.4
        assert await session.send_screen_frame_once() is False
        assert session.privacy_paused is True
        # Switching back to a non-sensitive window resumes streaming automatically
        now_box[0] = 13.6
        assert await session.send_screen_frame_once() is True
        assert session.privacy_paused is False

        video_frames = [m["video"] for m in t.sent_realtime if "video" in m]
        assert len(video_frames) == 2
        assert any(ev.get("code") == "VISION_PRIVACY_BLOCKED" for ev in events)
    finally:
        await session.stop()


@pytest.mark.asyncio
async def test_skydive_red_tier_tool_still_blocked_by_safety_gate_and_quarantine_modal(
    tmp_path: Path,
) -> None:
    from sushi.voice.skydive_session import SkydiveSession, SkydiveSessionConfig

    cfg = _make_config(tmp_path)
    target = tmp_path / "workspace" / "secret_notes.txt"
    target.write_text("do not delete", encoding="utf-8")

    bus = AudioBus(output_backend=_FakeOutputBackend(), vad_gate=_fake_vad())
    gate = SafetyGate(_make_memory(tmp_path))
    handlers = OSHandlers(workspace_dir=tmp_path / "workspace")
    dispatcher = DesktopToolDispatcher(
        safety_gate=gate,
        handlers=handlers,
        cua_bridge=CuaMcpBridge(config=cfg, safety_gate=gate),
    )

    modal_prompts: list[str] = []

    class _FakeQuarantineModal(NativeRedModal):
        def __init__(self) -> None:
            super().__init__(headless=True)

        async def prompt_approval(self, request_id: str, **kwargs: Any) -> Any:
            modal_prompts.append(request_id)
            return SimpleNamespace(decision="deny")

    t = _FakeLiveTransport()

    @contextlib.asynccontextmanager
    async def _connect(_model: str, _cfg: dict[str, Any]):
        yield t

    session = SkydiveSession(
        config=cfg,
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        red_modal=_FakeQuarantineModal(),
        connect_factory=_connect,
        screen_capture_fn=lambda: (_make_jpeg_bytes(640, 360, (10, 10, 10)), "Explorer"),
    )

    try:
        await session.start(SkydiveSessionConfig.from_sushi_config(cfg))
        t.incoming.put_nowait(
            SimpleNamespace(
                session_resumption_update=None,
                go_away=None,
                tool_call_cancellation=None,
                server_content=None,
                tool_call=SimpleNamespace(
                    function_calls=[
                        SimpleNamespace(
                            id="red-1",
                            name="delete_file",
                            args={"path": "secret_notes.txt"},
                        )
                    ]
                ),
            )
        )
        for _ in range(50):
            if t.sent_tool_responses:
                break
            await asyncio.sleep(0.02)

        assert len(modal_prompts) == 1
        assert target.exists()
        resp = t.sent_tool_responses[0][0]["response"]
        assert resp["ok"] is False
    finally:
        await session.stop()


@pytest.mark.asyncio
async def test_skydive_voice_text_switching_and_silent_overlay_reply_in_same_session(
    tmp_path: Path,
) -> None:
    from sushi.voice.skydive_session import (
        SkydiveInputMode,
        SkydiveSession,
        SkydiveSessionConfig,
        SkydiveState,
    )

    cfg = _make_config(tmp_path)
    out_backend = _FakeOutputBackend()
    bus = AudioBus(output_backend=out_backend, vad_gate=_fake_vad())
    gate = SafetyGate(_make_memory(tmp_path))
    handlers = OSHandlers(workspace_dir=tmp_path / "workspace")
    dispatcher = DesktopToolDispatcher(
        safety_gate=gate,
        handlers=handlers,
        cua_bridge=CuaMcpBridge(config=cfg, safety_gate=gate),
    )

    t = _FakeLiveTransport()
    connect_count = 0

    @contextlib.asynccontextmanager
    async def _connect(_model: str, _cfg: dict[str, Any]):
        nonlocal connect_count
        connect_count += 1
        yield t

    events: list[dict[str, Any]] = []
    overlay_calls: list[tuple[str, dict[str, Any]]] = []

    async def _overlay_handler(action: str, args: dict[str, Any]) -> str:
        overlay_calls.append((action, args))
        return f"overlay:{action}"

    session = SkydiveSession(
        config=cfg,
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        connect_factory=_connect,
        screen_capture_fn=lambda: (_make_jpeg_bytes(640, 360, (10, 10, 10)), "Docs"),
        overlay_handler=_overlay_handler,
        on_event=lambda ev: events.append(ev),
    )

    try:
        await session.start(SkydiveSessionConfig.from_sushi_config(cfg))
        assert session.input_mode == SkydiveInputMode.VOICE

        # Switch to TEXT mode in same session (no reconnect)
        session.set_input_mode(SkydiveInputMode.TEXT)
        await session.feed_audio_pcm(_speech_block().tobytes())
        assert not any("audio" in m for m in t.sent_realtime)

        await session.feed_text("Summarize this page silently")
        assert connect_count == 1
        assert any(m.get("text") == "Summarize this page silently" for m in t.sent_realtime)

        # Enable Silent Text-Overlay Reply mode
        session.set_silent_overlay_reply(True)
        t.incoming.put_nowait(
            SimpleNamespace(
                session_resumption_update=None,
                go_away=None,
                tool_call_cancellation=None,
                tool_call=SimpleNamespace(
                    function_calls=[
                        SimpleNamespace(
                            id="ov-1",
                            name="annotate_screen",
                            args={"kind": "circle", "x": 500, "y": 300, "label": "Click here"},
                        )
                    ]
                ),
                server_content=SimpleNamespace(
                    interrupted=False,
                    turn_complete=True,
                    model_turn=SimpleNamespace(
                        parts=[
                            SimpleNamespace(
                                inline_data=SimpleNamespace(data=b"\x01\x02" * 2400)
                            )
                        ]
                    ),
                    input_transcription=None,
                    output_transcription=SimpleNamespace(
                        text="Click the highlighted Settings icon."
                    ),
                ),
            )
        )
        await asyncio.sleep(0.1)

        # Audio playback was suppressed while overlay text reply was emitted!
        assert len(out_backend.written) == 0
        assert any(
            ev.get("type") == "skydive_overlay"
            and ev.get("action") == "show_overlay_text"
            and "Click the highlighted Settings icon." in str(ev.get("text", ""))
            for ev in events
        )
        assert any(call[0] == "annotate_screen" for call in overlay_calls)
        assert any(
            ev.get("type") == "skydive_state"
            and ev.get("state") == SkydiveState.SKYDIVE_COACHING.value
            for ev in events
        )

        # Switch back to VOICE mode in same session -> audio streams again
        session.set_input_mode(SkydiveInputMode.VOICE)
        await session.feed_audio_pcm(_speech_block().tobytes())
        assert any("audio" in m for m in t.sent_realtime)
        assert connect_count == 1
    finally:
        await session.stop()


@pytest.mark.asyncio
async def test_skydive_voice_barge_in_cancels_queued_actions_and_streams_audio(
    tmp_path: Path,
) -> None:
    from sushi.voice.skydive_session import SkydiveSession, SkydiveSessionConfig

    cfg = _make_config(tmp_path)
    out_backend = _FakeOutputBackend()
    bus = AudioBus(output_backend=out_backend, vad_gate=_fake_vad())
    gate = SafetyGate(_make_memory(tmp_path))
    handlers = OSHandlers(workspace_dir=tmp_path / "workspace")

    started = asyncio.Event()
    release = asyncio.Event()
    executed: list[str] = []

    class _SlowCua(CuaMcpBridge):
        async def execute(self, action: Any) -> Any:
            executed.append(action.tool_name)
            if action.tool_name == "click":
                started.set()
                await release.wait()
            return SimpleNamespace(ok=True, output="ok", safety_tier=SafetyTier.GREEN)

    dispatcher = DesktopToolDispatcher(
        safety_gate=gate,
        handlers=handlers,
        cua_bridge=_SlowCua(config=cfg, safety_gate=gate),
    )
    t = _FakeLiveTransport()

    @contextlib.asynccontextmanager
    async def _connect(_model: str, _cfg: dict[str, Any]):
        yield t

    session = SkydiveSession(
        config=cfg,
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        connect_factory=_connect,
        screen_capture_fn=lambda: (_make_jpeg_bytes(640, 360, (10, 10, 10)), "App"),
    )

    try:
        await session.start(SkydiveSessionConfig.from_sushi_config(cfg))
        t.incoming.put_nowait(
            SimpleNamespace(
                session_resumption_update=None,
                go_away=None,
                tool_call_cancellation=None,
                server_content=None,
                tool_call=SimpleNamespace(
                    function_calls=[
                        SimpleNamespace(id="v1", name="click", args={"label": "One"}),
                        SimpleNamespace(id="v2", name="hotkey", args={"keys": "ctrl+s"}),
                    ]
                ),
            )
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)
        await asyncio.sleep(0.05)

        # User speaks mid-task -> VAD cancels pending v2 and streams PCM audio
        await session.feed_audio_pcm(_speech_block().tobytes())
        release.set()
        await asyncio.sleep(0.08)

        assert executed == ["click"]
        assert any("audio" in m for m in t.sent_realtime)
        flat = [fr for batch in t.sent_tool_responses for fr in batch]
        assert any(
            fr["id"] == "v2" and fr["response"].get("cancelled") is True
            for fr in flat
        )
    finally:
        release.set()
        await session.stop()
