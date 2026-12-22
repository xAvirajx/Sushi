"""Red-first tests for Live Recovery Slices 2 & 3: Stopped latch, mode aliases, grounding."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from sushi.body.cua_mcp import CuaMcpBridge, UiaAction
from sushi.body.desktop_tools import DesktopToolDispatcher, build_desktop_context_snapshot
from sushi.body.executor import ActionExecutor
from sushi.body.fast_path import OSHandlers
from sushi.body.modes import DesktopAction, ExecutionMode, normalize_execution_mode
from sushi.body.os_primitives import focus_window_by_title
from sushi.body.safety import SafetyGate
from sushi.body.user_control import UserControlEvent
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.server.app import create_app
from sushi.vision.observer import ActiveWindowMeta, DesktopObservation, UiaControlRecord


def _make_obs() -> DesktopObservation:
    win = ActiveWindowMeta(
        hwnd=4242,
        pid=999,
        process_name="Antigravity.exe",
        title="Antigravity — Workspace",
        bbox_screen=(0, 0, 1366, 768),
        dpi_scale=1.0,
    )
    ctrl_settings = UiaControlRecord(
        id=7,
        hwnd=4242,
        runtime_id=(42, 7),
        name="Settings",
        control_type="Button",
        automation_id="btn-settings",
        class_name="Button",
        value=None,
        bbox_screen=(100, 200, 180, 240),
        bbox_normalized=(0.07, 0.26, 0.13, 0.31),
        is_enabled=True,
        is_offscreen=False,
        is_password=False,
        supported_patterns=("Invoke",),
    )
    return DesktopObservation(
        timestamp=1.0,
        window=win,
        frame_hash=123,
        frame_unchanged=False,
        raw_frame=b"",
        som_frame=b"",
        image_format="png",
        width=1366,
        height=768,
        source_width=1366,
        source_height=768,
        origin_x=0,
        origin_y=0,
        dpi_scale=1.0,
        controls=(ctrl_settings,),
        controls_text="[7] Button 'Settings' (100,200,180,240)",
    )


def test_normalize_execution_mode_aliases() -> None:
    assert normalize_execution_mode("quiet") == ExecutionMode.BACKGROUND
    assert normalize_execution_mode("background") == ExecutionMode.BACKGROUND
    assert normalize_execution_mode("take over") == ExecutionMode.DRIVE
    assert normalize_execution_mode("take_over") == ExecutionMode.DRIVE
    assert normalize_execution_mode("Take-Over") == ExecutionMode.DRIVE
    assert normalize_execution_mode("drive") == ExecutionMode.DRIVE
    assert normalize_execution_mode("preview") == ExecutionMode.DRY_RUN
    assert normalize_execution_mode("dry_run") == ExecutionMode.DRY_RUN
    assert normalize_execution_mode("dry run") == ExecutionMode.DRY_RUN
    assert normalize_execution_mode("guide") == ExecutionMode.GUIDE
    with pytest.raises(ValueError):
        normalize_execution_mode("bogus_mode")


def test_fuzzy_window_focus_matches_punctuation_and_substrings() -> None:
    activated: list[int] = []
    windows = [
        (101, "Antigravity"),
        (202, "Google Chrome - New Tab"),
        (303, "Calculator"),
    ]
    assert (
        focus_window_by_title(
            "Anti-Gravity",
            enum_windows_fn=lambda: windows,
            activate_hwnd_fn=lambda h: (activated.append(h), True)[1],
        )
        == "Antigravity"
    )
    assert (
        focus_window_by_title(
            "Chrome",
            enum_windows_fn=lambda: windows,
            activate_hwnd_fn=lambda h: (activated.append(h), True)[1],
        )
        == "Google Chrome - New Tab"
    )
    assert (
        focus_window_by_title(
            "Calc",
            enum_windows_fn=lambda: windows,
            activate_hwnd_fn=lambda h: (activated.append(h), True)[1],
        )
        == "Calculator"
    )
    assert activated == [101, 202, 303]


@pytest.mark.asyncio
async def test_drive_arm_stays_idle_until_physical_step_runs(tmp_path: Path) -> None:
    class _SpyGuard:
        def __init__(self) -> None:
            self.start_exec_active: list[bool] = []
            self.toggles: list[bool] = []
            self._alive = False
            self.abort_flag = False

        def hooks_alive(self) -> bool:
            return self._alive

        def start(
            self,
            _cb: Any,
            *,
            expected_x: int = 0,
            expected_y: int = 0,
            execution_active: bool = True,
        ) -> bool:
            del expected_x, expected_y
            self.start_exec_active.append(execution_active)
            self._alive = True
            return True

        def set_execution_active(self, active: bool) -> None:
            self.toggles.append(active)

        def set_expected_cursor(self, _x: int, _y: int) -> None:
            return None

        def reset_trigger(self) -> None:
            self.abort_flag = False

        def stop(self) -> None:
            self._alive = False

    mem = MemoryStore(data_dir=tmp_path / "data", config_dir=tmp_path / "config", root_dir=tmp_path)
    try:
        gate = SafetyGate(mem)
        guard = _SpyGuard()
        executor = ActionExecutor(
            safety_gate=gate,
            input_guard_factory=lambda **_kw: guard,
            observe_fn=_make_obs,
            mouse_click_fn=lambda *_a, **_kw: "clicked",
        )
        executor.arm(ExecutionMode.DRIVE)
        # While merely sitting idle in Take over mode, mouse monitoring MUST be OFF
        assert guard.start_exec_active == [False]
        res = await executor.execute(
            DesktopAction(action_type="click", label="Settings"),
            mode=ExecutionMode.DRIVE,
        )
        assert res.ok is True
        # Enabled strictly around the physical action, then returned to False
        assert guard.toggles == [True, False]
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_click_label_resolves_via_uia_without_false_unknown_target(tmp_path: Path) -> None:
    mem = MemoryStore(data_dir=tmp_path / "data", config_dir=tmp_path / "config", root_dir=tmp_path)
    try:
        gate = SafetyGate(mem)
        obs = _make_obs()

        class _Obs:
            last_observation = obs

            def observe(self) -> DesktopObservation:
                return obs

            def resolve_element_at_point(self, _x: int, _y: int) -> dict[str, Any] | None:
                return None

        bridge = CuaMcpBridge(
            config=SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config"),
            safety_gate=gate,
            observer=_Obs(),  # type: ignore[arg-type]
        )
        ctx, enriched = await bridge.resolve_gui_context(
            UiaAction(
                tool_name="click",
                args={
                    "label": "settings",
                    "target_id": None,
                    "x": None,
                    "y": None,
                    "window_title": "Anti-Gravity",
                },
            )
        )
        assert enriched.get("target_id") == 7
        assert enriched.get("x") == 140 and enriched.get("y") == 220
        assert ctx.control_name == "Settings"
        assert ctx.process_name == "Antigravity.exe"
        assessment = gate.classify_gui_action(ctx)
        assert assessment.is_irreversible is False

        # Raw unlabeled click MUST remain Red UNKNOWN_TARGET
        raw_ctx, _ = await bridge.resolve_gui_context(
            UiaAction(tool_name="click", args={"x": 500, "y": 500})
        )
        raw_assessment = gate.classify_gui_action(raw_ctx)
        assert raw_assessment.is_irreversible is True
        assert raw_assessment.category is not None
        assert raw_assessment.category.value == "UNKNOWN_TARGET"
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_build_desktop_context_snapshot_and_get_desktop_state_fallback(
    tmp_path: Path,
) -> None:
    obs = _make_obs()

    class _Obs:
        def observe(self) -> DesktopObservation:
            return obs

    snap = build_desktop_context_snapshot(
        _Obs(),
        enum_windows_fn=lambda: [(4242, "Antigravity — Workspace"), (500, "Notepad")],
    )
    assert "Antigravity" in snap
    assert "Notepad" in snap
    assert "Settings" in snap

    mem = MemoryStore(data_dir=tmp_path / "data", config_dir=tmp_path / "config", root_dir=tmp_path)
    try:
        gate = SafetyGate(mem)
        bridge = CuaMcpBridge(
            config=SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config"),
            safety_gate=gate,
        )
        dispatcher = DesktopToolDispatcher(
            safety_gate=gate,
            handlers=OSHandlers(workspace_dir=tmp_path / "ws"),
            cua_bridge=bridge,
            observer=_Obs(),  # type: ignore[arg-type]
        )
        out = await dispatcher.execute("get_desktop_state", {}, session_id="test")
        assert out.ok is True
        assert "Settings" in out.output
    finally:
        mem.close()


def test_mode_switch_aliases_and_stopped_latch_auto_resume(tmp_path: Path) -> None:
    cfg = SushiConfig(
        app_secret="slice2-secret-1234",
        gemini_api_key="AIza-test",
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
    )
    mem = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    try:
        app = create_app(cfg, memory=mem)
        client = TestClient(app)
        r = client.post("/api/auth/login", json={"secret": "slice2-secret-1234"})
        assert r.status_code == 200
        # Trip stopped latch
        app.state.safety_gate.record_user_control(
            UserControlEvent(
                reason="cursor_divergence",
                delta_px=12.0,
                timestamp="2026-12-22T00:00:00Z",
            )
        )
        assert app.state.safety_gate.user_control_active is True

        # Switch via human alias "take over" -> normalizes to "drive" & clears Stopped latch
        res = client.post(
            "/api/presence/action",
            json={"action": "set_execution_mode", "text": "take over"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["execution_mode"] == "drive"
        assert body["user_control_active"] is False

        # "quiet" -> "background", "preview" -> "dry_run"
        assert (
            client.post(
                "/api/presence/action",
                json={"action": "set_execution_mode", "text": "quiet"},
            ).json()["execution_mode"]
            == "background"
        )
        assert (
            client.post(
                "/api/presence/action",
                json={"action": "set_execution_mode", "text": "preview"},
            ).json()["execution_mode"]
            == "dry_run"
        )
    finally:
        mem.close()
        _ = asyncio
