"""Red-first TDD tests for Issue 5 (Skydive desktop control, smooth cursor, Coach check)."""

from __future__ import annotations

import asyncio
import contextlib
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image, ImageDraw
from starlette.testclient import TestClient

from sushi.body.cua_mcp import CuaMcpBridge
from sushi.body.desktop_tools import DesktopToolDispatcher
from sushi.body.fast_path import OSHandlers
from sushi.body.os_primitives import (
    OSPrimitiveError,
    get_action_speed,
    get_action_speed_profile,
    move_mouse_win32,
    set_action_speed,
)
from sushi.body.safety import SafetyGate
from sushi.body.user_control import UserControlMonitor
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.server.app import create_app
from sushi.voice.audio_bus import AudioBus, _HeadlessOutputBackend
from sushi.voice.live_session import LiveVoiceError
from sushi.voice.reaper import IdleModelReaper
from sushi.voice.skydive_session import (
    SkydiveSession,
    SkydiveSessionConfig,
    SkydiveState,
    _skydive_tool_schemas,
)


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


def test_skydive_declares_required_desktop_tools_as_non_blocking() -> None:
    """Skydive tool schemas expose click, double_click, move_mouse, type, hotkey, scroll, etc."""
    schemas = {item["name"]: item for item in _skydive_tool_schemas()}
    required = {
        "click",
        "double_click",
        "move_mouse",
        "type",
        "hotkey",
        "scroll",
        "launch_app",
        "focus_window",
        "coach_highlight",
    }
    assert required.issubset(schemas.keys())
    for name in required:
        assert schemas[name]["behavior"] == "NON_BLOCKING"


def test_action_speed_supports_balanced_and_fast_aliases() -> None:
    """Deliberate / Balanced / Fast aliases map cleanly to the canonical glide profiles."""
    prev = get_action_speed()
    try:
        assert set_action_speed("balanced") == "normal"
        assert get_action_speed_profile().glide_ms == 90
        assert set_action_speed("fast") == "instant"
        assert get_action_speed_profile("fast").glide_ms == 0
        with pytest.raises(OSPrimitiveError):
            set_action_speed("ludicrous")
    finally:
        set_action_speed(prev)


@pytest.mark.asyncio
async def test_skydive_executes_move_mouse_and_double_click_smoothly_without_self_abort(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Skydive glide updates UserControlMonitor expected cursor on every step cleanly."""
    import sushi.body.cua_mcp as cua_mod

    mem = _make_memory(tmp_path)
    gate = SafetyGate(mem)
    moved_points: list[tuple[int, int]] = []
    clicks: list[str] = []

    cursor_xy = [100, 100]

    def _fake_move(x: int, y: int) -> None:
        cursor_xy[0], cursor_xy[1] = x, y
        moved_points.append((x, y))

    def _fake_btn(btn: str = "left") -> None:
        clicks.append(btn)

    import sushi.body.os_primitives as osp_mod

    monkeypatch.setattr(osp_mod, "_default_get_cursor_pos", lambda: tuple(cursor_xy))
    monkeypatch.setattr(osp_mod, "_default_win32_move_cursor", _fake_move)
    monkeypatch.setattr(osp_mod, "_default_win32_mouse_button", _fake_btn)
    monkeypatch.setattr(cua_mod, "_IS_WIN", True)

    monitor = UserControlMonitor(
        memory=mem,
        get_cursor_pos_fn=lambda: tuple(cursor_xy),
        get_last_input_ms_fn=lambda: 1000,
        get_async_key_state_fn=lambda _vk: 0,
        enable_ll_hooks=False,
    )
    cua = CuaMcpBridge(
        config=SushiConfig(gemini_api_key="test-key"),
        safety_gate=gate,
        which_fn=lambda _c: None,
        amber_countdown_s=0.0,
        win32_keyboard_fallback=True,
        auto_probe_cua=False,
        user_control_monitor=monitor,
    )
    disp = DesktopToolDispatcher(
        safety_gate=gate,
        handlers=OSHandlers(workspace_dir=tmp_path / "ws"),
        cua_bridge=cua,
    )

    class _FakeTransport:
        def __init__(self) -> None:
            self.incoming: asyncio.Queue[Any] = asyncio.Queue()
            self.tool_responses: list[Any] = []

        async def send_realtime_input(self, **_kw: Any) -> None:
            return None

        async def send_tool_response(self, *, function_responses: Any) -> None:
            self.tool_responses.extend(function_responses)

        async def send_client_content(self, **_kw: Any) -> None:
            return None

        async def receive(self):
            while True:
                item = await self.incoming.get()
                if item is None:
                    return
                yield item

    transport = _FakeTransport()

    @contextlib.asynccontextmanager
    async def _connect(_m: str, _c: dict[str, Any]):
        yield transport

    sample_img = Image.new("RGB", (32, 32), (10, 10, 10))
    sample_buf = io.BytesIO()
    sample_img.save(sample_buf, format="JPEG")
    sample_img.close()
    sample_jpeg = sample_buf.getvalue()

    bus = AudioBus(output_backend=_HeadlessOutputBackend())
    sess = SkydiveSession(
        config=SushiConfig(gemini_api_key="test-key"),
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=disp,
        safety_gate=gate,
        connect_factory=_connect,
        screen_capture_fn=lambda: (sample_jpeg, "Desktop"),
    )

    prev = get_action_speed()
    set_action_speed("deliberate")
    ev = monitor.start(task_id="sky-glide-test")
    try:
        # Ensure glide interpolates cleanly across intermediate coordinates with no self-abort
        move_mouse_win32(
            500,
            400,
            speed="deliberate",
            start_pos=(100, 100),
            move_fn=_fake_move,
            sleep_fn=lambda _s: None,
            on_expected_cursor=monitor.set_expected_cursor,
        )
        assert len(moved_points) == 18
        assert moved_points[-1] == (500, 400)
        assert ev.is_set() is False

        moved_points.clear()
        clicks.clear()
        await sess.start(
            SkydiveSessionConfig(model="gemini-3.8-live", api_key="test-key")
        )
        assert sess.skydive_state == SkydiveState.SKYDIVE_WATCHING

        transport.incoming.put_nowait(
            SimpleNamespace(
                server_content=None,
                go_away=None,
                tool_call_cancellation=None,
                session_resumption_update=None,
                tool_call=SimpleNamespace(
                    function_calls=[
                        SimpleNamespace(
                            id="mm-1",
                            name="move_mouse",
                            args={
                                "x": 620,
                                "y": 310,
                                "speed": "normal",
                                "label": "Canvas",
                                "process_name": "notepad.exe",
                            },
                        ),
                        SimpleNamespace(
                            id="dc-1",
                            name="double_click",
                            args={
                                "x": 620,
                                "y": 310,
                                "label": "Canvas",
                                "process_name": "notepad.exe",
                            },
                        ),
                    ]
                ),
            )
        )
        for _ in range(80):
            if len(transport.tool_responses) >= 2:
                break
            await asyncio.sleep(0.02)

        assert len(transport.tool_responses) == 2
        assert all(r["response"]["ok"] is True for r in transport.tool_responses)
        assert len(clicks) == 2
        assert ev.is_set() is False
    finally:
        await transport.incoming.put(None)
        await sess.stop()
        await monitor.stop()
        set_action_speed(prev)
        mem.close()


def test_ws_skydive_control_surfaces_unexpected_start_error_cleanly(tmp_path: Path) -> None:
    """/ws skydive_control emits structured skydive_error instead of crashing the socket."""
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER", encoding="utf-8")
    cfg = SushiConfig(
        gemini_api_key="",
        app_secret="sky-ws-secret",
        wake_enabled=False,
        tray_enabled=False,
        cron_enabled=False,
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    app = create_app(config=cfg)
    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"secret": "sky-ws-secret"}).status_code == 200
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            async def _boom(_self: Any, _cfg: Any = None) -> None:
                raise LiveVoiceError("simulated skydive connect boom")

            with pytest.MonkeyPatch.context() as mp:
                from sushi.voice.skydive_session import SkydiveSession as _SkyCls

                mp.setattr(_SkyCls, "start", _boom)
                ws.send_json({"type": "skydive_control", "action": "start"})
                msg = ws.receive_json()
                assert msg["type"] == "error"
                assert msg["code"] == "skydive_error"
                assert "simulated skydive connect boom" in msg["message"]


def test_stage11_coach_pixel_exclusion() -> None:
    """Coach pixel verifier tolerates unrelated pixels while catching #EAB143 leaks in bbox."""
    from scripts.verify_stage11_skydive import _overlay_bbox_contains_amber_circle

    # 1. Clean 960x540 desktop frame with cursor blink elsewhere -> must be False
    img_clean = Image.new("RGB", (960, 540), (24, 24, 24))
    draw = ImageDraw.Draw(img_clean)
    draw.rectangle((450, 200, 456, 218), fill=(255, 255, 255))
    buf_clean = io.BytesIO()
    img_clean.save(buf_clean, format="JPEG", quality=92)
    assert (
        _overlay_bbox_contains_amber_circle(
            buf_clean.getvalue(),
            cx=180,
            cy=975,
            radius=32,
            screen_w=1920,
            screen_h=1080,
        )
        is False
    )

    # 2. Frame where #EAB143 circle leaked at normalized (180, 975) on 960x540 -> True
    img_leaked = Image.new("RGB", (960, 540), (24, 24, 24))
    draw2 = ImageDraw.Draw(img_leaked)
    draw2.ellipse((157, 510, 189, 540), outline=(234, 177, 67), width=4)
    buf_leaked = io.BytesIO()
    img_leaked.save(buf_leaked, format="JPEG", quality=92)
    assert (
        _overlay_bbox_contains_amber_circle(
            buf_leaked.getvalue(),
            cx=180,
            cy=975,
            radius=32,
            screen_w=1920,
            screen_h=1080,
        )
        is True
    )


@pytest.mark.asyncio
async def test_skydive_yields_immediately_on_physical_user_control_takeover(
    tmp_path: Path,
) -> None:
    """Human mouse movement / UserControlMonitor immediately aborts Skydive pending actions."""
    from sushi.body.user_control import UserControlEvent

    cfg = SushiConfig(
        gemini_api_key="",
        app_secret="uc-secret",
        wake_enabled=False,
        tray_enabled=False,
        cron_enabled=False,
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
    )
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config" / "SOUL.md").write_text("# SOUL", encoding="utf-8")
    (tmp_path / "config" / "USER.md.template").write_text("# USER", encoding="utf-8")
    app = create_app(config=cfg)
    steered: list[str] = []

    async def _fake_steer(*, reason: str = "user_control") -> int:
        steered.append(reason)
        return 1

    async def _fake_stop() -> None:
        return None

    app.state.skydive_session = SimpleNamespace(
        is_running=True, steer=_fake_steer, stop=_fake_stop
    )
    with TestClient(app):
        mon = app.state.cua_bridge._user_control_monitor
        assert mon is not None
        await mon._on_takeover(
            UserControlEvent(
                reason="mouse_move",
                delta_px=42.0,
                timestamp="2026-12-16T00:00:00Z",
            )
        )
    assert steered == ["user_control"]
    assert app.state.safety_gate.user_control_active is True
