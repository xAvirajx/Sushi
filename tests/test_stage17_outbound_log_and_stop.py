"""Red-first TDD tests for Stage 17 Slice 3: Outbound Payload Log, Modes, & Emergency STOP."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from sushi.body.executor import ActionExecutor
from sushi.body.modes import DesktopAction, ExecutionMode
from sushi.body.safety import SafetyGate
from sushi.brain.decision import DecisionBrain
from sushi.brain.orchestrator import BrainOrchestrator
from sushi.brain.providers.demo import DemoProvider
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.server.app import create_app
from sushi.ui.guide_hud import GuideHud
from sushi.vision.observer import ActiveWindowMeta, DesktopObservation, UiaControlRecord


def _make_png_bytes(w: int = 320, h: int = 180) -> bytes:
    img = Image.new("RGB", (w, h), (21, 18, 15))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_test_client(tmp_path: Path) -> tuple[TestClient, MemoryStore]:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    cfg = SushiConfig(
        app_secret="stage17-test-secret",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    app = create_app(cfg, memory=mem)
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"secret": "stage17-test-secret"}).status_code == 200
    return client, mem


def test_outbound_payload_log_ring_buffer_and_redacted_thumbnail() -> None:
    """OutboundPayloadLog keeps last 50 calls, scrubs secrets, and downscales thumbnails."""
    from sushi.core.outbound_log import OutboundPayloadLog

    log = OutboundPayloadLog(max_entries=50, secrets=("super-secret-token-999",))
    png = _make_png_bytes(640, 360)
    for i in range(65):
        log.record(
            provider="gemini",
            model="gemini-4-hydrogen",
            role="planner",
            execution_mode="guide",
            private_mode=True,
            private_app_hwnd=1234,
            masked_apps=("KeePass.exe",),
            uia_control_count=8,
            redacted_password_count=2,
            prompt_summary=f"Step {i} with super-secret-token-999",
            image_bytes=png if i == 64 else None,
            image_format="png",
        )
    entries = log.list_entries()
    assert len(entries) == 50
    newest = entries[0]
    assert newest["provider"] == "gemini"
    assert newest["model"] == "gemini-4-hydrogen"
    assert newest["role"] == "planner"
    assert newest["execution_mode"] == "guide"
    assert newest["private_mode"] is True
    assert newest["private_app_hwnd"] == 1234
    assert newest["masked_apps"] == ["KeePass.exe"]
    assert newest["uia_control_count"] == 8
    assert newest["redacted_password_count"] == 2
    assert "super-secret-token-999" not in newest["prompt_summary"]
    assert newest["thumbnail_data_url"].startswith("data:image/")


def test_orchestrator_records_outbound_log_with_masked_observation(tmp_path: Path) -> None:
    """BrainOrchestrator logs outbound planner calls including masked_apps and password counts."""
    from sushi.core.outbound_log import OutboundPayloadLog

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir()
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    gate = SafetyGate(mem, default_ttl_seconds=10.0)
    out_log = OutboundPayloadLog()

    png = _make_png_bytes(320, 180)
    obs = DesktopObservation(
        timestamp=1.0,
        window=ActiveWindowMeta(hwnd=42, pid=1, process_name="app.exe", title="App"),
        frame_hash=111,
        frame_unchanged=False,
        raw_frame=png,
        som_frame=png,
        image_format="png",
        width=320,
        height=180,
        source_width=320,
        source_height=180,
        origin_x=0,
        origin_y=0,
        dpi_scale=1.0,
        controls=(
            UiaControlRecord(
                id=1,
                hwnd=42,
                runtime_id=(1, 1),
                name="Password",
                control_type="Edit",
                automation_id="pw",
                class_name="Edit",
                value="[REDACTED]",
                bbox_screen=(10, 10, 100, 30),
                bbox_normalized=(0.0, 0.0, 0.3, 0.2),
                is_enabled=True,
                is_offscreen=False,
                is_password=True,
                supported_patterns=("Value",),
            ),
        ),
        controls_text='#1 [Edit] "Password" value="[REDACTED]"',
        masked_apps=("Bitwarden.exe",),
        redacted_password_count=1,
    )

    class _StaticObs:
        def observe(self) -> DesktopObservation:
            return obs

    async def _run() -> None:
        orch = BrainOrchestrator(
            planner=DemoProvider(scripts=['done "All set."\n']),
            decision=DecisionBrain(safety_gate=gate),
            observer=_StaticObs(),
            executor=ActionExecutor(safety_gate=gate, default_mode=ExecutionMode.GUIDE),
            safety_gate=gate,
            mode=ExecutionMode.GUIDE,
            outbound_log=out_log,
        )
        res = await orch.run("Inspect app")
        assert res.status == "done"

    try:
        asyncio.run(_run())
        entries = out_log.list_entries()
        assert len(entries) >= 1
        assert entries[0]["role"] == "planner"
        assert entries[0]["masked_apps"] == ["Bitwarden.exe"]
        assert entries[0]["uia_control_count"] == 1
        assert entries[0]["redacted_password_count"] == 1
        assert entries[0]["thumbnail_data_url"].startswith("data:image/")
    finally:
        mem.close()


def test_server_outbound_log_mode_controls_and_emergency_stop_trips_rust_abort(
    tmp_path: Path,
) -> None:
    """/api/outbound-log, mode switch, private mode, and /api/emergency-stop work end-to-end."""
    import sushi_native

    client, mem = _make_test_client(tmp_path)
    guard = sushi_native.input_guard.NativeInputGuard()
    sushi_native.input_guard.reset_global_abort_flag()
    try:
        with client:
            # Record outbound log entry via app.state.outbound_log and verify GET /api/outbound-log
            out_log = client.app.state.outbound_log
            out_log.record(
                provider="gemini",
                model="gemini-4-hydrogen",
                role="planner",
                execution_mode="dry_run",
                private_mode=False,
                private_app_hwnd=None,
                masked_apps=("KeePass.exe",),
                uia_control_count=4,
                redacted_password_count=1,
                prompt_summary="Test summary",
                image_bytes=_make_png_bytes(160, 90),
                image_format="png",
            )
            res_log = client.get("/api/outbound-log")
            assert res_log.status_code == 200
            body = res_log.json()
            assert body["max_entries"] == 50
            assert body["count"] == 1
            assert body["entries"][0]["masked_apps"] == ["KeePass.exe"]

            # Mode switching via /api/presence/action
            for mode_name in ("guide", "dry_run", "drive", "background"):
                r = client.post(
                    "/api/presence/action",
                    json={"action": "set_execution_mode", "text": mode_name},
                )
                assert r.status_code == 200
                assert r.json()["execution_mode"] == mode_name

            # Private Mode toggle locks & unlocks private_app_hwnd in Rust
            r_priv = client.post(
                "/api/presence/action",
                json={"action": "set_private_mode", "text": "8888"},
            )
            assert r_priv.status_code == 200
            assert r_priv.json()["private_mode"] is True
            assert r_priv.json()["private_app_hwnd"] == 8888
            assert sushi_native.uia_tree.get_private_app_hwnd() == 8888

            r_unpriv = client.post(
                "/api/presence/action",
                json={"action": "toggle_private_mode"},
            )
            assert r_unpriv.status_code == 200
            assert r_unpriv.json()["private_mode"] is False
            assert sushi_native.uia_tree.get_private_app_hwnd() is None

            # Emergency STOP trips Rust ABORT_FLAG, flushes queued actions, and clears HUD
            assert guard.enqueue_action("click_1", 10, 20) is True
            assert guard.enqueue_action("click_2", 30, 40) is True
            executor = client.app.state.action_executor
            executor.action_queue.enqueue(
                DesktopAction(action_type="click", vision_coords=(10, 20))
            )
            hud = client.app.state.guide_hud
            assert isinstance(hud, GuideHud)
            hud.show_drive_indicator(True)
            assert hud.is_visible is True

            res_stop = client.post("/api/emergency-stop")
            assert res_stop.status_code == 200
            stop_data = res_stop.json()
            assert stop_data["ok"] is True
            assert stop_data["aborted"] is True
            assert stop_data["flushed_count"] >= 3
            assert sushi_native.input_guard.global_abort_flag() is True
            assert guard.queued_len == 0
            assert executor.action_queue.qsize() == 0
            assert hud.is_visible is False
    finally:
        sushi_native.input_guard.reset_global_abort_flag()
        sushi_native.uia_tree.set_private_app_hwnd(None)
        mem.close()
