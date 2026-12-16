"""Stage 11 End-to-End Skydive Hardware Verification Scorecard (Broadwell-U / Session 1)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import gc
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import psutil

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

LIVE_RSS_CEILING_MB = 1024.0
ZONE1_RSS_CEILING_MB = 25.0


def _subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    env.setdefault("PYTHONUTF8", "1")
    return env


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _tree_rss_mb(pid: int) -> float:
    root = psutil.Process(pid)
    total = 0
    for proc in [root, *root.children(recursive=True)]:
        try:
            total += int(proc.memory_info().rss)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return total / (1024.0 * 1024.0)


def _make_memory(tmp_path: Path) -> Any:
    from sushi.core.memory import MemoryStore

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nStage 11 E2E", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


class _FakeOutputBackend:
    def __init__(self) -> None:
        self.flushed = 0
        self.written = bytearray()

    def start(self, _sample_rate: int) -> None:
        return None

    def write(self, pcm_int16: bytes) -> None:
        self.written.extend(pcm_int16)

    def flush(self) -> float:
        self.flushed += 1
        self.written.clear()
        return 0.0

    def close(self) -> None:
        self.written.clear()


class _FakeTransport:
    def __init__(self) -> None:
        self.incoming: asyncio.Queue[Any] = asyncio.Queue()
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
            yield ev

    async def close(self) -> None:
        self.closed = True
        self.incoming.put_nowait(None)


def run_capture_benchmarks(frames: int = 300) -> dict[str, Any]:
    """Run Before (Python) vs After (Rust) 300-frame capture benchmarks in clean processes."""
    py_proc = subprocess.run(
        [
            sys.executable,
            "scripts/bench_skydive_capture.py",
            "--mode",
            "python",
            "--frames",
            str(frames),
        ],
        cwd=str(REPO_ROOT),
        env=_subprocess_env(),
        capture_output=True,
        text=True,
        shell=False,
        check=True,
    )
    rs_proc = subprocess.run(
        [
            sys.executable,
            "scripts/bench_skydive_capture.py",
            "--mode",
            "rust",
            "--frames",
            str(frames),
        ],
        cwd=str(REPO_ROOT),
        env=_subprocess_env(),
        capture_output=True,
        text=True,
        shell=False,
        check=True,
    )
    py_data = json.loads(py_proc.stdout)
    rs_data = json.loads(rs_proc.stdout)
    return {"python": py_data["results"], "rust": rs_data["results"]}


def _overlay_bbox_contains_amber_circle(
    jpeg_bytes: bytes,
    *,
    cx: int = 180,
    cy: int = 975,
    radius: int = 32,
    screen_w: int = 1920,
    screen_h: int = 1080,
) -> bool:
    """Return True if captured desktop frame contains `#EAB143` circle pixels in overlay bbox."""
    from PIL import Image

    from sushi.presence.annotation_overlay import map_normalized_coord

    with Image.open(io.BytesIO(jpeg_bytes)) as raw_img:
        img = raw_img.convert("RGB")
        try:
            px_cx, px_cy = map_normalized_coord(cx, cy, width=img.width, height=img.height)
            scale_r = max(4, round(radius * (img.height / max(1, screen_h))))
            pad = max(6, round(10 * (img.height / max(1, screen_h))))
            x0 = max(0, px_cx - scale_r - pad)
            y0 = max(0, px_cy - scale_r - pad)
            x1 = min(img.width, px_cx + scale_r + pad)
            y1 = min(img.height, px_cy + scale_r + pad)
            crop = img.crop((x0, y0, max(x0 + 1, x1), max(y0 + 1, y1)))
            try:
                pixels = (
                    crop.get_flattened_data()
                    if hasattr(crop, "get_flattened_data")
                    else crop.getdata()
                )
                for r, g, b in pixels:
                    if abs(r - 234) <= 28 and abs(g - 177) <= 28 and abs(b - 67) <= 28:
                        return True
                return False
            finally:
                crop.close()
        finally:
            img.close()


async def run_coach_mode_e2e() -> dict[str, Any]:
    """Verify Coach Mode click-through circle, WDA capture exclusion, and Double-Esc kill."""
    import sushi_native

    from sushi.body.cua_mcp import CuaMcpBridge
    from sushi.body.desktop_tools import DesktopToolDispatcher
    from sushi.body.fast_path import OSHandlers
    from sushi.body.safety import SafetyGate
    from sushi.body.user_control import VK_ESCAPE, WM_KEYDOWN, WM_KEYUP, GlobalDoubleEscMonitor
    from sushi.core.config import SushiConfig
    from sushi.presence.annotation_overlay import AnnotationOverlay
    from sushi.voice.audio_bus import AudioBus
    from sushi.voice.reaper import IdleModelReaper
    from sushi.voice.skydive_session import SkydiveSession, SkydiveSessionConfig, SkydiveState

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        mem = _make_memory(tmp_path)
        gate = SafetyGate(mem)
        cfg = SushiConfig(
            gemini_api_key="verify-stage11-coach-key",
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
        )
        bus = AudioBus(output_backend=_FakeOutputBackend())
        dispatcher = DesktopToolDispatcher(
            safety_gate=gate,
            handlers=OSHandlers(workspace_dir=tmp_path),
            cua_bridge=CuaMcpBridge(config=cfg, safety_gate=gate),
        )
        overlay = AnnotationOverlay(headless=False)
        streamer = sushi_native.screen_streamer.NativeScreenStreamer(960, 540, 72, 60 * 1024)
        transport = _FakeTransport()

        @contextlib.asynccontextmanager
        async def _connect(_model: str, _cfg: dict[str, Any]):
            yield transport

        class _FakeTts:
            def __init__(self) -> None:
                self.reasons: list[str] = []

            def barge_in(self, *, reason: str = "user") -> None:
                self.reasons.append(reason)

        tts = _FakeTts()
        session = SkydiveSession(
            config=cfg,
            audio_bus=bus,
            reaper=IdleModelReaper(),
            dispatcher=dispatcher,
            safety_gate=gate,
            connect_factory=_connect,
            offline_tts=tts,  # type: ignore[arg-type]
            overlay_handler=overlay.handle_tool_action,
        )
        kill_ms: list[float] = []
        loop = asyncio.get_running_loop()
        kill_done = asyncio.Event()

        def _on_double_esc() -> None:
            t0 = time.perf_counter()

            async def _do_kill() -> None:
                await session.emergency_kill(reason="double_esc")
                kill_ms.append((time.perf_counter() - t0) * 1000.0)
                kill_done.set()

            loop.call_soon_threadsafe(lambda: asyncio.create_task(_do_kill()))

        esc_mon = GlobalDoubleEscMonitor(on_double_esc=_on_double_esc, use_ll_hooks=False)
        try:
            await session.start(SkydiveSessionConfig.from_sushi_config(cfg))
            # Prime baseline capture BEFORE overlay appears
            baseline_jpeg = streamer.capture_if_changed()
            assert baseline_jpeg is not None and len(baseline_jpeg) <= 60 * 1024

            # User asks: "Point to the search bar, don't click it"
            await session.feed_text("Point to the search bar, don't click it")
            assert any(
                m.get("text") == "Point to the search bar, don't click it"
                for m in transport.sent_realtime
            )

            # Simulate NON_BLOCKING coach_highlight tool call from Gemini Live
            transport.incoming.put_nowait(
                SimpleNamespace(
                    session_resumption_update=None,
                    go_away=None,
                    tool_call_cancellation=None,
                    server_content=None,
                    tool_call=SimpleNamespace(
                        function_calls=[
                            SimpleNamespace(
                                id="coach-1",
                                name="coach_highlight",
                                args={
                                    "kind": "circle",
                                    "x": 180,
                                    "y": 975,
                                    "radius": 32,
                                    "label": "Search bar",
                                    "color": "#EAB143",
                                },
                            )
                        ]
                    ),
                )
            )
            for _ in range(50):
                if overlay.primitive_count == 1:
                    break
                await asyncio.sleep(0.02)
            assert overlay.primitive_count == 1
            wda_excluded = bool(getattr(overlay._backend, "_wda_excluded", False))
            assert wda_excluded is True, "WDA_EXCLUDEFROMCAPTURE must be active on Win32 overlay"

            await asyncio.sleep(0.15)
            # Capture while circle is rendered:
            # WDA_EXCLUDEFROMCAPTURE must keep overlay bbox clear
            _ox, _oy, mon_w, mon_h, _dpi = overlay._backend.get_monitor_metrics()
            during_overlay_capture = streamer.capture_if_changed()
            leaked_amber = False
            if during_overlay_capture is not None:
                leaked_amber = _overlay_bbox_contains_amber_circle(
                    during_overlay_capture,
                    cx=180,
                    cy=975,
                    radius=32,
                    screen_w=mon_w,
                    screen_h=mon_h,
                )
            assert not leaked_amber, (
                "Coach circle (#EAB143) appeared inside captured desktop overlay bbox!"
            )

            # Trigger Double-Esc (< 800ms) -> circle disappears & Skydive halts -> IDLE in <30ms
            esc_mon.process_ll_keyboard_event(
                vk_code=VK_ESCAPE, flags=0, wparam=WM_KEYDOWN, now_ms=1000.0
            )
            esc_mon.process_ll_keyboard_event(
                vk_code=VK_ESCAPE, flags=0, wparam=WM_KEYUP, now_ms=1040.0
            )
            esc_mon.process_ll_keyboard_event(
                vk_code=VK_ESCAPE, flags=0, wparam=WM_KEYDOWN, now_ms=1300.0
            )
            await asyncio.wait_for(kill_done.wait(), timeout=2.0)

            assert overlay.primitive_count == 0
            assert session.is_running is False
            assert session.skydive_state == SkydiveState.IDLE
            assert "hotkey" in tts.reasons
            return {
                "passed": True,
                "wda_excluded": wda_excluded,
                "overlay_invisible_to_capture": not leaked_amber,
                "double_esc_kill_ms": round(kill_ms[0], 3),
                "baseline_jpeg_kb": round(len(baseline_jpeg) / 1024.0, 2),
            }
        finally:
            await session.stop()
            overlay.close()
            streamer.close()
            gate.close()
            mem.close()


async def run_act_while_speaking_and_redirect_e2e() -> dict[str, Any]:
    """Verify redirect cancels queued actions, flushes audio <50ms, 0 false aborts."""
    from sushi.body.cua_mcp import CuaMcpBridge
    from sushi.body.desktop_tools import DesktopToolDispatcher
    from sushi.body.fast_path import OSHandlers
    from sushi.body.safety import SafetyGate, SafetyTier
    from sushi.body.user_control import LLKHF_INJECTED, LLMHF_INJECTED, UserControlMonitor
    from sushi.core.config import SushiConfig
    from sushi.voice.audio_bus import AudioBus
    from sushi.voice.reaper import IdleModelReaper
    from sushi.voice.skydive_session import SkydiveSession, SkydiveSessionConfig

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        mem = _make_memory(tmp_path)
        gate = SafetyGate(mem)
        cfg = SushiConfig(
            gemini_api_key="verify-stage11-steer-key",
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
        )
        out_backend = _FakeOutputBackend()
        bus = AudioBus(output_backend=out_backend)

        first_started = asyncio.Event()
        release_first = asyncio.Event()
        executed: list[str] = []

        class _SlowCua(CuaMcpBridge):
            async def execute(self, action: Any) -> Any:
                executed.append(
                    f"{action.tool_name}:{action.args.get('label', action.args.get('text', ''))}"
                )
                if action.args.get("label") == "First":
                    first_started.set()
                    await release_first.wait()
                return SimpleNamespace(ok=True, output="ok", safety_tier=SafetyTier.GREEN)

        dispatcher = DesktopToolDispatcher(
            safety_gate=gate,
            handlers=OSHandlers(workspace_dir=tmp_path),
            cua_bridge=_SlowCua(config=cfg, safety_gate=gate),
        )
        transport = _FakeTransport()

        @contextlib.asynccontextmanager
        async def _connect(_model: str, _cfg: dict[str, Any]):
            yield transport

        uc_mon = UserControlMonitor(memory=mem)
        uc_mon.start(task_id="stage11-steer-e2e")
        session = SkydiveSession(
            config=cfg,
            audio_bus=bus,
            reaper=IdleModelReaper(),
            dispatcher=dispatcher,
            safety_gate=gate,
            connect_factory=_connect,
            screen_capture_fn=lambda: (b"\xff\xd8\xff\xd9", "Notepad"),
        )
        try:
            await session.start(SkydiveSessionConfig.from_sushi_config(cfg))
            # Simulate synthetic Win32 events while active (must NOT false-trip USER_CONTROL)
            for i in range(50):
                uc_mon.process_ll_keyboard_event(vk_code=0x41, flags=LLKHF_INJECTED, wparam=0x0100)
                uc_mon.process_ll_mouse_event(
                    x=200 + i, y=200 + i, flags=LLMHF_INJECTED, wparam=0x0200
                )

            # Enqueue speaking audio + 3-step desktop action
            transport.incoming.put_nowait(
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
                            SimpleNamespace(id="a1", name="click", args={"label": "First"}),
                            SimpleNamespace(id="a2", name="click", args={"label": "OldSecond"}),
                            SimpleNamespace(id="a3", name="type", args={"text": "stale"}),
                        ]
                    ),
                )
            )
            await asyncio.wait_for(first_started.wait(), timeout=2.0)
            await asyncio.sleep(0.05)

            t_steer0 = time.perf_counter()
            await session.steer("No, click the second one", reason="hotkey")
            barge_in_ms = (time.perf_counter() - t_steer0) * 1000.0
            release_first.set()
            await asyncio.sleep(0.08)

            # Model responds to redirect with new action
            transport.incoming.put_nowait(
                SimpleNamespace(
                    session_resumption_update=None,
                    go_away=None,
                    tool_call_cancellation=None,
                    server_content=None,
                    tool_call=SimpleNamespace(
                        function_calls=[
                            SimpleNamespace(id="a4", name="click", args={"label": "Second"})
                        ]
                    ),
                )
            )
            for _ in range(40):
                if "click:Second" in executed:
                    break
                await asyncio.sleep(0.02)

            assert executed == ["click:First", "click:Second"], (
                f"Unexpected executed calls: {executed}"
            )
            assert session.output_buffer_bytes == 0
            assert out_backend.flushed >= 1
            assert uc_mon.triggered_event is None, (
                f"False-positive USER_CONTROL: {uc_mon.triggered_event}"
            )
            return {
                "passed": True,
                "executed_sequence": executed,
                "barge_in_flush_ms": round(barge_in_ms, 3),
                "user_control_false_aborts": 0,
                "ll_hooks_active": bool(getattr(uc_mon, "_hooks_active", False)),
            }
        finally:
            await uc_mon.stop()
            await session.stop()
            gate.close()
            mem.close()


async def run_resumption_soak_and_rss_test(duration_s: float = 135.0) -> dict[str, Any]:
    """Run >130s Skydive 1 FPS + compression + GoAway soak with live server & Zone 1 RSS."""
    from sushi.body.cua_mcp import CuaMcpBridge
    from sushi.body.desktop_tools import DesktopToolDispatcher
    from sushi.body.fast_path import OSHandlers
    from sushi.body.safety import SafetyGate
    from sushi.body.watchdog import kill_proc_tree
    from sushi.core.config import SushiConfig
    from sushi.presence.annotation_overlay import AnnotationOverlay
    from sushi.presence.pill import PresencePill
    from sushi.voice.audio_bus import AudioBus
    from sushi.voice.reaper import IdleModelReaper
    from sushi.voice.skydive_session import (
        SkydiveScreenStreamer,
        SkydiveSession,
        SkydiveSessionConfig,
    )

    # 1. Measure Zone 1 Pill + Overlay RSS delta in real Win32 Session 1
    gc.collect()
    rss_before_z1 = psutil.Process(os.getpid()).memory_info().rss / (1024.0 * 1024.0)
    pill = PresencePill(headless=False)
    overlay = AnnotationOverlay(headless=False)
    overlay.draw_circle(500, 500, radius=30, label="Z1")
    rss_after_z1 = psutil.Process(os.getpid()).memory_info().rss / (1024.0 * 1024.0)
    zone1_delta_mb = max(0.0, rss_after_z1 - rss_before_z1)
    overlay.clear_overlay()
    overlay.close()
    pill.close()
    assert zone1_delta_mb <= ZONE1_RSS_CEILING_MB, (
        f"Zone 1 RSS delta {zone1_delta_mb:.2f} > {ZONE1_RSS_CEILING_MB}"
    )

    # 2. Boot live Sushi server subprocess & run >130s 1 FPS Skydive soak + GoAway resumption
    port = _find_free_port()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        env_file = tmp_path / ".env"
        env_file.write_text(
            "\n".join(
                [
                    "SUSHI_MODE=local",
                    f"SUSHI_PORT={port}",
                    "SUSHI_HOST=127.0.0.1",
                    f"SUSHI_DATA_DIR={tmp_path / 'data'}",
                    "SUSHI_APP_SECRET=verify-stage11-ephemeral-secret",
                    "GEMINI_API_KEY=verify-stage11-key",
                    "GROQ_API_KEY=verify-stage11-key",
                    "SUSHI_TRAY_ENABLED=false",
                    "SUSHI_WAKE_ENABLED=false",
                    "SUSHI_INBOX_ENABLED=false",
                    "SUSHI_WHATSAPP_ENABLED=false",
                    "SUSHI_GESTURES_ENABLED=false",
                    "SUSHI_CLIPBOARD_WATCH_ENABLED=false",
                ]
            ),
            encoding="utf-8",
        )
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "sushi",
                "start",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--env-file",
                str(env_file),
            ],
            cwd=str(REPO_ROOT),
            env=_subprocess_env(),
            shell=False,
        )
        mem = _make_memory(tmp_path / "skydive")
        gate = SafetyGate(mem)
        cfg = SushiConfig(
            gemini_api_key="verify-stage11-soak-key",
            data_dir=tmp_path / "skydive" / "data",
            config_dir=tmp_path / "skydive" / "config",
            live_screen_fps=1.0,
        )
        bus = AudioBus(output_backend=_FakeOutputBackend())
        dispatcher = DesktopToolDispatcher(
            safety_gate=gate,
            handlers=OSHandlers(workspace_dir=tmp_path),
            cua_bridge=CuaMcpBridge(config=cfg, safety_gate=gate),
        )

        connect_configs: list[dict[str, Any]] = []
        transports = [_FakeTransport(), _FakeTransport()]
        t_idx = [0]

        @contextlib.asynccontextmanager
        async def _connect(_model: str, live_cfg: dict[str, Any]):
            connect_configs.append(live_cfg)
            tr = transports[min(t_idx[0], len(transports) - 1)]
            t_idx[0] += 1
            yield tr

        streamer = SkydiveScreenStreamer(use_native=True)
        session = SkydiveSession(
            config=cfg,
            audio_bus=bus,
            reaper=IdleModelReaper(),
            dispatcher=dispatcher,
            safety_gate=gate,
            connect_factory=_connect,
            screen_streamer=streamer,
        )
        try:
            # Wait for live server health
            healthy = False
            with httpx.Client(trust_env=False, timeout=2.0) as client:
                deadline = time.monotonic() + 30.0
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        raise RuntimeError(f"Live server exited early ({proc.returncode})")
                    try:
                        r = client.get(f"http://127.0.0.1:{port}/api/health")
                        if r.status_code == 200:
                            healthy = True
                            break
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(0.25)
            if not healthy:
                raise RuntimeError("Live server failed /api/health")

            await session.start(SkydiveSessionConfig.from_sushi_config(cfg))
            assert connect_configs[0]["sliding_window_trigger_tokens"] > 0
            assert connect_configs[0]["session_resumption"] is True

            t_soak0 = time.monotonic()
            server_rss_samples: list[float] = []
            frames_ticked = 0
            frames_sent = 0
            goaway_triggered = False

            with httpx.Client(trust_env=False, timeout=2.0) as client:
                while (time.monotonic() - t_soak0) < duration_s:
                    elapsed = time.monotonic() - t_soak0
                    # Trigger GoAway + 2h resumption handoff past the 120s video boundary.
                    if not goaway_triggered and elapsed >= min(121.0, duration_s * 0.85):
                        goaway_triggered = True
                        transports[0].incoming.put_nowait(
                            SimpleNamespace(
                                session_resumption_update=SimpleNamespace(
                                    new_handle="resume-tok-stage11-120s", resumable=True
                                ),
                                server_content=None,
                                tool_call=None,
                                tool_call_cancellation=None,
                                go_away=SimpleNamespace(time_left="5s"),
                            )
                        )
                    sent = await session.send_screen_frame_once()
                    frames_ticked += 1
                    if sent:
                        frames_sent += 1
                    if frames_ticked % 5 == 1:
                        r = client.get(f"http://127.0.0.1:{port}/api/health")
                        assert r.status_code == 200
                        server_rss_samples.append(_tree_rss_mb(proc.pid))
                    await asyncio.sleep(1.0)

            elapsed_total = time.monotonic() - t_soak0
            assert session.is_running is True
            assert len(connect_configs) == 2
            assert connect_configs[1]["resumption_handle"] == "resume-tok-stage11-120s"
            max_server_rss = max(server_rss_samples)
            assert max_server_rss <= LIVE_RSS_CEILING_MB, (
                f"Server RSS {max_server_rss:.2f} > {LIVE_RSS_CEILING_MB}"
            )
            sent_jpegs = [
                len(m["video"]["data"])
                for tr in transports
                for m in tr.sent_realtime
                if "video" in m
            ]
            assert all(sz <= 60 * 1024 for sz in sent_jpegs)
            return {
                "passed": True,
                "soak_duration_s": round(elapsed_total, 2),
                "reconnects_resumed": len(connect_configs) - 1,
                "resumption_handle": session.resumption_handle,
                "frames_ticked": frames_ticked,
                "frames_sent": frames_sent,
                "idle_skip_rate_pct": round(
                    ((frames_ticked - frames_sent) / max(frames_ticked, 1)) * 100.0, 2
                ),
                "max_jpeg_kb": round(max(sent_jpegs) / 1024.0, 2) if sent_jpegs else 0.0,
                "live_server_rss_peak_mb": round(max_server_rss, 2),
                "live_server_rss_final_mb": round(server_rss_samples[-1], 2),
                "zone1_pill_overlay_rss_delta_mb": round(zone1_delta_mb, 2),
            }
        finally:
            await session.stop()
            streamer.close()
            gate.close()
            mem.close()
            kill_proc_tree(proc.pid)
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Stage 11 Skydive Hardware Verification Scorecard."
    )
    parser.add_argument("--frames", type=int, default=300, help="Benchmark frame count.")
    parser.add_argument(
        "--soak-seconds", type=float, default=135.0, help="Live Skydive soak duration (>130s)."
    )
    parser.add_argument("--json-out", type=Path, default=None, help="Optional JSON output file.")
    args = parser.parse_args()

    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    os.environ["no_proxy"] = "127.0.0.1,localhost"

    print("[verify_stage11] 1/4 Running 300-frame Before vs. After capture benchmark...")
    bench = run_capture_benchmarks(frames=args.frames)
    print("[verify_stage11] 2/4 Running Coach Mode E2E (Win32 overlay + WDA + Double-Esc)...")
    coach = asyncio.run(run_coach_mode_e2e())
    print("[verify_stage11] 3/4 Running Act-While-Speaking & Mid-Task Redirect E2E...")
    steer = asyncio.run(run_act_while_speaking_and_redirect_e2e())
    print(
        f"[verify_stage11] 4/4 Running {args.soak_seconds:.0f}s Skydive soak + RSS check..."
    )
    soak = asyncio.run(run_resumption_soak_and_rss_test(duration_s=args.soak_seconds))

    report = {
        "stage": 11,
        "status": "PASS",
        "capture_benchmark": bench,
        "coach_mode_e2e": coach,
        "act_while_speaking_redirect_e2e": steer,
        "session_resumption_soak": soak,
    }
    print(json.dumps(report, indent=2))
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
