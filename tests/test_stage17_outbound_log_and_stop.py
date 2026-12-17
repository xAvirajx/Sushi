"""Red-first TDD tests for Stage 17 Slice 3: Outbound Payload Log, Modes, & Emergency STOP."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import Any

import pytest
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


@pytest.mark.asyncio
async def test_emergency_stop_flushes_queue_and_explicit_resume_restores_all_modes(
    tmp_path: Path,
) -> None:
    """DEF-02: Emergency STOP flushes queues/blocks stale work, then Resume/Mode/Chat restores."""
    import sushi_native

    from sushi.body.modes import DesktopAction, ExecutionMode
    from sushi.body.user_control import UserControlInterruptError
    from sushi.vision.observer import ActiveWindowMeta, DesktopObservation, UiaControlRecord

    client, mem = _make_test_client(tmp_path)
    executed: list[str] = []

    class _FakeUia:
        def uia_invoke(self, **_kwargs: Any) -> dict[str, Any]:
            executed.append("uia_invoke")
            return {"ok": True, "action": "invoke", "error_code": None, "message": "ok"}

    obs = DesktopObservation(
        timestamp=1.0,
        window=ActiveWindowMeta(
            hwnd=1234,
            pid=99,
            process_name="notepad.exe",
            title="Notes",
            bbox_screen=(0, 0, 800, 600),
            dpi_scale=1.0,
        ),
        frame_hash=1,
        frame_unchanged=False,
        raw_frame=b"",
        som_frame=b"",
        image_format="png",
        width=800,
        height=600,
        source_width=800,
        source_height=600,
        origin_x=0,
        origin_y=0,
        dpi_scale=1.0,
        controls=(
            UiaControlRecord(
                id=1,
                hwnd=1234,
                runtime_id=(1, 2),
                name="Save Draft",
                control_type="Button",
                automation_id="btn_save",
                class_name="Button",
                value=None,
                bbox_screen=(40, 40, 140, 80),
                bbox_normalized=(0.05, 0.06, 0.175, 0.13),
                is_enabled=True,
                is_offscreen=False,
                is_password=False,
                supported_patterns=("Invoke",),
            ),
        ),
        controls_text='#1 [Button] "Save Draft" patterns=[Invoke]',
    )

    gate = client.app.state.safety_gate
    executor = client.app.state.action_executor
    executor._observe_fn = lambda: obs
    executor._uia_backend = _FakeUia()
    executor._mouse_click_fn = lambda x, y, **_kw: executed.append(
        f"click:{x},{y}"
    )
    executor._on_guide_step = lambda ev: executed.append(f"guide:{ev.target_id}")
    executor._on_dry_run_event = lambda ev: executed.append(f"dry_run:{ev.action_type}")

    guard = sushi_native.input_guard.NativeInputGuard(
        deadzone_px=6.0, double_esc_window_ms=500, require_extra_info=True
    )
    guard.arm_for_test(expected_x=0, expected_y=0, execution_active=True)
    executor.attach_guard_for_test(guard, mode=ExecutionMode.BACKGROUND)

    fast_path = client.app.state.fast_path

    sushi_native.input_guard.reset_global_abort_flag()
    try:
        with client:
            # 1. Emergency STOP flushes queued work (0 execute) and keeps latch active
            executor.action_queue.enqueue(DesktopAction(action_type="click", target_id=1))
            executor.action_queue.enqueue(DesktopAction(action_type="click", target_id=1))
            guard.enqueue_action("click_1", x=90, y=60)
            stop_res = client.post("/api/emergency-stop")
            assert stop_res.status_code == 200
            assert stop_res.json()["flushed_count"] >= 2
            assert executed == []
            assert gate.user_control_active is True

            # Stale actions across ALL modes + FastPath remain blocked until explicit resume
            with pytest.raises(UserControlInterruptError):
                await fast_path.handle("system status")
            for mode in (
                ExecutionMode.BACKGROUND,
                ExecutionMode.GUIDE,
                ExecutionMode.DRY_RUN,
                ExecutionMode.DRIVE,
            ):
                with pytest.raises(UserControlInterruptError):
                    await executor.execute(
                        DesktopAction(action_type="click", target_id=1), mode=mode
                    )
            assert executed == []

            # 2. Explicit UI Resume endpoint (/api/presence/resume) clears latch cleanly
            res_resume = client.post("/api/presence/resume")
            assert res_resume.status_code == 200
            assert res_resume.json()["resumed"] is True
            assert gate.user_control_active is False
            assert sushi_native.input_guard.global_abort_flag() is False

            fp_ok = await fast_path.handle("system status")
            assert fp_ok.matched is True
            assert fp_ok.reply

            # Works across Background, Guide, Dry-Run, and Drive after resume
            for mode in (
                ExecutionMode.BACKGROUND,
                ExecutionMode.GUIDE,
                ExecutionMode.DRY_RUN,
                ExecutionMode.DRIVE,
            ):
                if mode == ExecutionMode.DRIVE:
                    guard.arm_for_test(expected_x=0, expected_y=0, execution_active=True)
                    executor.attach_guard_for_test(guard, mode=ExecutionMode.DRIVE)
                res_act = await executor.execute(
                    DesktopAction(action_type="click", target_id=1), mode=mode
                )
                assert res_act.ok is True
            assert "uia_invoke" in executed
            assert "guide:1" in executed
            assert "dry_run:click" in executed
            assert any(e.startswith("click:") for e in executed)

            # 3. Mode switch in UI clears a fresh STOP latch cleanly
            stop2 = client.post("/api/presence/action", json={"action": "emergency_stop"})
            assert stop2.status_code == 200
            assert gate.user_control_active is True
            switch_res = client.post(
                "/api/presence/action",
                json={"action": "set_execution_mode", "text": "guide"},
            )
            assert switch_res.status_code == 200
            assert gate.user_control_active is False
            res_after_mode = await executor.execute(
                DesktopAction(action_type="click", target_id=1), mode=ExecutionMode.GUIDE
            )
            assert res_after_mode.ok is True

            # 4. Physical takeover (>6px / double_esc) cleared by new explicit user chat turn!
            executor.trigger_takeover(reason="cursor_divergence", delta_px=15.0)
            assert gate.user_control_active is True
            with client.stream(
                "POST",
                "/api/chat",
                json={"session_id": "resume-chat", "text": "system status", "profile": "fast"},
            ) as chat_resp:
                assert chat_resp.status_code == 200
                body = "".join(chat_resp.iter_text())
            assert gate.user_control_active is False
            assert "assistant_done" in body or "RSS" in body or "done" in body.lower()
    finally:
        sushi_native.input_guard.reset_global_abort_flag()
        mem.close()


def test_def12_chat_outbound_log_records_real_observation_telemetry(
    tmp_path: Path,
) -> None:
    """DEF-12: Chat turns populate masked_apps, uia_control_count, password count, thumbnail."""
    from collections.abc import AsyncIterator, Sequence

    from sushi.core.router import ChatMessage, StreamChunk, TaskProfile
    from sushi.vision.observer import ActiveWindowMeta

    class _FakeRouter:
        async def stream(
            self,
            messages: Sequence[ChatMessage],
            *,
            profile: TaskProfile = TaskProfile.FAST,
            **_kwargs: Any,
        ) -> AsyncIterator[StreamChunk]:
            _ = (messages, profile)
            yield StreamChunk(
                delta="Screen inspected.", provider="gemini", model="gemini-3.8-flash"
            )

        async def aclose(self) -> None:
            return None

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    cfg = SushiConfig(
        app_secret="stage17-def12-secret",
        data_dir=data_dir,
        config_dir=cfg_dir,
        exclude_apps=("KeePass.exe",),
    )
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    app = create_app(cfg, memory=mem, router=_FakeRouter())  # type: ignore[arg-type]
    client = TestClient(app)

    bgra = b"\x0f\x12\x15\xff" * (160 * 90)
    win_meta = ActiveWindowMeta(
        hwnd=77,
        pid=1,
        process_name="notepad.exe",
        title="Notes",
        bbox_screen=(0, 0, 160, 90),
    )
    controls = [
        {
            "id": 1,
            "hwnd": 77,
            "runtime_id": (1, 1),
            "name": "Save",
            "control_type": "Button",
            "automation_id": "save",
            "class_name": "Button",
            "bbox_screen": (10, 10, 60, 30),
            "is_enabled": True,
            "is_offscreen": False,
            "is_password": False,
            "supported_patterns": ("Invoke",),
        },
        {
            "id": 2,
            "hwnd": 77,
            "runtime_id": (1, 2),
            "name": "Password",
            "control_type": "Edit",
            "automation_id": "pwd",
            "class_name": "Edit",
            "value": "[REDACTED]",
            "bbox_screen": (10, 35, 100, 55),
            "is_enabled": True,
            "is_offscreen": False,
            "is_password": True,
            "supported_patterns": ("Value",),
        },
        {
            "id": 3,
            "hwnd": 77,
            "runtime_id": (1, 3),
            "name": "Editor",
            "control_type": "Edit",
            "automation_id": "ed",
            "class_name": "Edit",
            "value": "hello",
            "bbox_screen": (10, 60, 120, 80),
            "is_enabled": True,
            "is_offscreen": False,
            "is_password": False,
            "supported_patterns": ("Value",),
        },
    ]

    try:
        assert (
            client.post("/api/auth/login", json={"secret": "stage17-def12-secret"}).status_code
            == 200
        )
        # Real DesktopObserver.observe() populates last_observation
        obs_res = app.state.observer.observe(
            bgra_frame=(bgra, 160, 90),
            window_meta=win_meta,
            controls=controls,
        )
        assert len(obs_res.controls) == 3
        with client.stream(
            "POST",
            "/api/chat",
            json={
                "session_id": "def12-chat",
                "text": "Inspect the current window",
                "profile": "fast",
            },
        ) as resp:
            assert resp.status_code == 200
            _ = "".join(resp.iter_text())

        entries = client.get("/api/outbound-log").json()["entries"]
        assert len(entries) >= 1
        latest = entries[0]
        assert latest["uia_control_count"] == 3
        assert latest["redacted_password_count"] == 1
        assert isinstance(latest["thumbnail_data_url"], str)
        assert latest["thumbnail_data_url"].startswith("data:image/")
    finally:
        mem.close()


def test_def17_failed_chat_turn_records_outbound_log_and_concise_error_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """DEF-17: Failed LLM turns record redacted outbound-log audit & concise structured logs."""
    import logging
    from collections.abc import AsyncIterator, Sequence

    from sushi.core.router import (
        ChatMessage,
        ProviderFailure,
        RouterExhaustedError,
        StreamChunk,
        TaskProfile,
    )

    class _FailingRouter:
        async def stream(
            self,
            messages: Sequence[ChatMessage],
            *,
            profile: TaskProfile = TaskProfile.FAST,
            **_kwargs: Any,
        ) -> AsyncIterator[StreamChunk]:
            _ = (messages, profile)
            if False:
                yield StreamChunk(delta="", provider="router", model="")
            raise RouterExhaustedError(
                profile,
                [
                    ProviderFailure(
                        provider="gemini",
                        model="gemini-3.8-flash",
                        status_code=504,
                        reason=("timeout\n" * 15) + "secret=stage17-def17-secret",
                    )
                ],
            )

        async def aclose(self) -> None:
            return None

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    cfg = SushiConfig(app_secret="stage17-def17-secret", data_dir=data_dir, config_dir=cfg_dir)
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    app = create_app(cfg, memory=mem, router=_FailingRouter())  # type: ignore[arg-type]
    client = TestClient(app)

    try:
        assert (
            client.post("/api/auth/login", json={"secret": "stage17-def17-secret"}).status_code
            == 200
        )
        with (
            caplog.at_level(logging.WARNING, logger="sushi.server.app"),
            client.stream(
                "POST",
                "/api/chat",
                json={
                    "session_id": "def17-fail-sess",
                    "text": "Explain local architecture",
                    "profile": "fast",
                },
            ) as resp,
        ):
            assert resp.status_code == 200
            body = "".join(resp.iter_text())
        assert "llm_error" in body

        entries = client.get("/api/outbound-log").json()["entries"]
        assert len(entries) == 1
        entry = entries[0]
        assert entry["role"] == "planner_error"
        assert "RouterExhaustedError" in entry["prompt_summary"]
        assert "stage17-def17-secret" not in entry["prompt_summary"]

        llm_err_logs = [
            rec.getMessage() for rec in caplog.records if "chat.llm_error" in rec.getMessage()
        ]
        assert len(llm_err_logs) == 1
        msg = llm_err_logs[0]
        assert "session_id=def17-fail-sess" in msg
        assert "code=RouterExhaustedError" in msg
        assert "\n" not in msg
        assert len(msg) <= 360
        assert "stage17-def17-secret" not in msg
    finally:
        mem.close()

