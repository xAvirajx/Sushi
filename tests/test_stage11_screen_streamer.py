"""TDD tests for Stage 11: Rust Smart-Diff Screen Capture Accelerator (`screen_streamer`)."""

from __future__ import annotations

import contextlib
import io
import struct
import time
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from sushi.body.cua_mcp import CuaMcpBridge
from sushi.body.desktop_tools import DesktopToolDispatcher
from sushi.body.fast_path import OSHandlers
from sushi.body.safety import SafetyGate
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.voice.audio_bus import AudioBus
from sushi.voice.reaper import IdleModelReaper


def _make_bgra(
    width: int, height: int, *, bg: tuple[int, int, int] = (20, 30, 40), stripe_x: int | None = None
) -> bytes:
    b, g, r = bg[2], bg[1], bg[0]
    px = bytes((b, g, r, 255))
    row = bytearray(px * width)
    if stripe_x is not None:
        sx = max(0, min(width - 40, stripe_x))
        for x in range(sx, sx + 40):
            off = x * 4
            row[off : off + 4] = b"\xff\xff\xff\xff"
    return bytes(row) * height


def test_sushi_native_exposes_screen_streamer_submodule() -> None:
    import sushi_native

    assert hasattr(sushi_native, "screen_streamer")
    assert hasattr(sushi_native.screen_streamer, "NativeScreenStreamer")
    assert hasattr(sushi_native, "compute_tile_block_hash_bgra")
    assert hasattr(sushi_native, "downscale_bgra_to_rgb_bytes")


def test_native_core_tile_hash_and_downscale_parity_with_rust() -> None:
    import sushi_native

    from sushi import native_core

    w, h = 1366, 768
    frame_a = _make_bgra(w, h, bg=(25, 35, 45), stripe_x=80)
    frame_b = _make_bgra(w, h, bg=(25, 35, 45), stripe_x=640)

    py_hash_a = native_core.compute_tile_block_hash_bgra(frame_a, w, h)
    rs_hash_a = sushi_native.compute_tile_block_hash_bgra(frame_a, w, h)
    assert len(py_hash_a) == 8
    assert py_hash_a == rs_hash_a

    py_hash_b = native_core.compute_tile_block_hash_bgra(frame_b, w, h)
    rs_hash_b = sushi_native.compute_tile_block_hash_bgra(frame_b, w, h)
    assert py_hash_b == rs_hash_b
    assert py_hash_a != py_hash_b

    # Edge cases: empty / invalid dimensions match identically
    assert native_core.compute_tile_block_hash_bgra(b"", 0, 0) == (
        sushi_native.compute_tile_block_hash_bgra(b"", 0, 0)
    )

    # Pure integer downscale parity (1366x768 -> 960x540)
    py_rgb = native_core.downscale_bgra_to_rgb_bytes(frame_a, w, h, 960, 540)
    rs_rgb = sushi_native.downscale_bgra_to_rgb_bytes(frame_a, w, h, 960, 540)
    assert len(py_rgb) == 960 * 540 * 3
    assert py_rgb == rs_rgb


def test_native_screen_streamer_skips_identical_and_bounds_jpeg_under_60kb() -> None:
    import sushi_native

    streamer = sushi_native.screen_streamer.NativeScreenStreamer(
        max_width=960, max_height=540, quality=72, max_jpeg_bytes=60 * 1024
    )
    try:
        frame_a = _make_bgra(1920, 1080, bg=(20, 30, 40), stripe_x=100)
        frame_b = _make_bgra(1920, 1080, bg=(20, 30, 40), stripe_x=700)

        out1 = streamer.process_bgra_if_changed(frame_a, 1920, 1080)
        assert isinstance(out1, bytes)
        assert 0 < len(out1) <= 60 * 1024
        assert out1[:2] == b"\xff\xd8"
        with Image.open(io.BytesIO(out1)) as img:
            assert img.width == 960
            assert img.height == 540

        # Identical frame -> None (zero Python bytes allocated!)
        t0 = time.perf_counter()
        out2 = streamer.process_bgra_if_changed(frame_a, 1920, 1080)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        assert out2 is None
        assert dt_ms < 5.0

        # Changed frame -> compact JPEG bytes
        out3 = streamer.process_bgra_if_changed(frame_b, 1920, 1080)
        assert isinstance(out3, bytes)
        assert 0 < len(out3) <= 60 * 1024

        # Reset forces re-send on next identical frame
        streamer.reset()
        out4 = streamer.process_bgra_if_changed(frame_b, 1920, 1080)
        assert isinstance(out4, bytes)
    finally:
        streamer.close()


def test_native_screen_streamer_live_win32_gdi_capture() -> None:
    import sushi_native

    streamer = sushi_native.screen_streamer.NativeScreenStreamer(
        max_width=960, max_height=540, quality=72, max_jpeg_bytes=60 * 1024
    )
    try:
        first = streamer.capture_if_changed()
        assert isinstance(first, bytes)
        assert 0 < len(first) <= 60 * 1024
        assert first[:2] == b"\xff\xd8"
        with Image.open(io.BytesIO(first)) as img:
            assert img.width <= 960
            assert img.height <= 540
    finally:
        streamer.close()


def test_skydive_screen_streamer_python_fallback_when_native_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sushi.voice.skydive_session import SkydiveScreenStreamer

    monkeypatch.setenv("SUSHI_DISABLE_RUST_NATIVE", "1")
    streamer = SkydiveScreenStreamer(use_native=False)
    try:
        frame_a = _make_bgra(1366, 768, bg=(30, 40, 50), stripe_x=100)
        frame_b = _make_bgra(1366, 768, bg=(30, 40, 50), stripe_x=500)

        out1 = streamer.process_bgra_if_changed(frame_a, 1366, 768)
        assert isinstance(out1, bytes)
        assert 0 < len(out1) <= 60 * 1024

        out2 = streamer.process_bgra_if_changed(frame_a, 1366, 768)
        assert out2 is None

        out3 = streamer.process_bgra_if_changed(frame_b, 1366, 768)
        assert isinstance(out3, bytes)
        assert 0 < len(out3) <= 60 * 1024
    finally:
        streamer.close()


@pytest.mark.asyncio
async def test_skydive_session_uses_screen_streamer_and_respects_privacy(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from sushi.voice import skydive_session as skydive_mod
    from sushi.voice.skydive_session import SkydiveSession, SkydiveSessionConfig

    class _FakeOutput:
        def start(self, _sr: int) -> None:
            return None

        def write(self, _pcm: bytes) -> None:
            return None

        def flush(self) -> float:
            return 0.0

        def close(self) -> None:
            return None

    class _FakeTransport:
        def __init__(self) -> None:
            self.sent_realtime: list[dict[str, Any]] = []

        async def send_realtime_input(self, **kwargs: Any) -> None:
            self.sent_realtime.append(kwargs)

        async def send_tool_response(self, *, function_responses: Any) -> None:
            return None

        async def send_client_content(self, **_kwargs: Any) -> None:
            return None

        async def receive(self) -> Any:
            import asyncio

            if False:
                yield None
            await asyncio.sleep(0.05)

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)
    gate = SafetyGate(mem)
    cfg = SushiConfig(
        gemini_api_key="AIzaFakeTestKey1234567", data_dir=data_dir, config_dir=cfg_dir
    )
    bus = AudioBus(output_backend=_FakeOutput())
    dispatcher = DesktopToolDispatcher(
        safety_gate=gate,
        handlers=OSHandlers(workspace_dir=tmp_path),
        cua_bridge=CuaMcpBridge(config=cfg, safety_gate=gate),
    )

    transport = _FakeTransport()

    @contextlib.asynccontextmanager
    async def _connect(_model: str, _cfg: dict[str, Any]):
        yield transport

    now_box = [10.0]
    titles = ["Notepad", "Notepad", "1Password - Vault", "Notepad"]
    t_idx = [0]

    def _fake_title() -> str:
        val = titles[min(t_idx[0], len(titles) - 1)]
        t_idx[0] += 1
        return val

    monkeypatch.setattr(skydive_mod, "_select_screen_privacy_title", _fake_title)

    # Stub streamer producing real JPEG bytes on 1st & 4th calls, None on 2nd (idle)
    fake_jpegs = [
        b"\xff\xd8\xff\xe0" + struct.pack(">H", 2) + b"\xff\xd9",
        None,
        b"\xff\xd8\xff\xd9",
    ]
    call_idx = [0]

    class _StubStreamer:
        def capture_if_changed(self) -> bytes | None:
            idx = call_idx[0]
            call_idx[0] += 1
            return fake_jpegs[min(idx, len(fake_jpegs) - 1)]

        def reset(self) -> None:
            return None

        def close(self) -> None:
            return None

    sess = SkydiveSession(
        config=cfg,
        audio_bus=bus,
        reaper=IdleModelReaper(),
        dispatcher=dispatcher,
        safety_gate=gate,
        connect_factory=_connect,
        screen_streamer=_StubStreamer(),
        clock=lambda: now_box[0],
    )
    try:
        await sess.start(SkydiveSessionConfig.from_sushi_config(cfg))
        assert await sess.send_screen_frame_once() is True
        now_box[0] = 11.2
        assert await sess.send_screen_frame_once() is False  # idle skip
        now_box[0] = 12.4
        assert await sess.send_screen_frame_once() is False  # privacy paused on 1Password
        assert sess.privacy_paused is True
        now_box[0] = 13.6
        assert await sess.send_screen_frame_once() is True  # resumed on Notepad
        assert sess.privacy_paused is False
        video_msgs = [m["video"] for m in transport.sent_realtime if "video" in m]
        assert len(video_msgs) == 2
    finally:
        await sess.stop()
        gate.close()
        mem.close()
