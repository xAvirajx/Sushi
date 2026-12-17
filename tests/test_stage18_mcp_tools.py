"""Red-first TDD tests for Stage 18 Slice 2: MCP tools, resources, stdio, and Streamable HTTP."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import socket
import sys
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from mcp import Client
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from PIL import Image

from sushi.body.executor import ActionExecutor
from sushi.body.modes import DesktopAction, ExecutionMode
from sushi.brain.decision import DecisionBrain
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.outbound_log import OutboundPayloadLog
from sushi.safety.gate import SafetyGate
from sushi.ui.guide_hud import GuideHud
from sushi.vision.observer import (
    ActiveWindowMeta,
    DesktopObservation,
    DesktopObserver,
    UiaControlRecord,
)


def _png_bytes(w: int = 320, h: int = 180, color: tuple[int, int, int] = (30, 40, 50)) -> bytes:
    img = Image.new("RGB", (w, h), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_demo_observation(
    *,
    hwnd: int = 7001,
    title: str = "Demo Workspace",
    process_name: str = "demo_app.exe",
    privacy_redacted: bool = False,
    is_sensitive_window: bool = False,
    masked_apps: tuple[str, ...] = (),
    redacted_password_count: int = 1,
) -> DesktopObservation:
    png = b"" if is_sensitive_window else _png_bytes()
    controls = (
        ()
        if is_sensitive_window
        else (
            UiaControlRecord(
                id=1,
                hwnd=hwnd,
                runtime_id=(70, 1),
                name="File Menu",
                control_type="MenuItem",
                automation_id="menu_file",
                class_name="MenuItem",
                value=None,
                bbox_screen=(20, 40, 80, 70),
                bbox_normalized=(0.06, 0.22, 0.25, 0.39),
                is_enabled=True,
                is_offscreen=False,
                is_password=False,
                supported_patterns=("ExpandCollapse", "Invoke"),
            ),
            UiaControlRecord(
                id=2,
                hwnd=hwnd,
                runtime_id=(70, 2),
                name="Save Draft",
                control_type="Button",
                automation_id="btn_save_draft",
                class_name="Button",
                value=None,
                bbox_screen=(120, 120, 240, 160),
                bbox_normalized=(0.37, 0.66, 0.75, 0.88),
                is_enabled=True,
                is_offscreen=False,
                is_password=False,
                supported_patterns=("Invoke",),
            ),
            UiaControlRecord(
                id=3,
                hwnd=hwnd,
                runtime_id=(70, 3),
                name="Pay ₹4,999",
                control_type="Button",
                automation_id="btn_pay_now",
                class_name="Button",
                value=None,
                bbox_screen=(240, 120, 310, 160),
                bbox_normalized=(0.75, 0.66, 0.96, 0.88),
                is_enabled=True,
                is_offscreen=False,
                is_password=False,
                supported_patterns=("Invoke",),
            ),
            UiaControlRecord(
                id=4,
                hwnd=hwnd,
                runtime_id=(70, 4),
                name="Account Password",
                control_type="Edit",
                automation_id="pwd_box",
                class_name="Edit",
                value="[REDACTED]",
                bbox_screen=(120, 60, 260, 90),
                bbox_normalized=(0.37, 0.33, 0.81, 0.50),
                is_enabled=True,
                is_offscreen=False,
                is_password=True,
                supported_patterns=("Value",),
            ),
        )
    )
    return DesktopObservation(
        timestamp=1.0,
        window=ActiveWindowMeta(
            hwnd=hwnd,
            pid=7000,
            process_name=process_name,
            title=title,
            bbox_screen=(0, 0, 320, 180),
            dpi_scale=1.0,
        ),
        frame_hash=999111,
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
        controls=controls,
        controls_text=(
            "[1] MenuItem 'File Menu'\n"
            "[2] Button 'Save Draft'\n"
            "[3] Button 'Pay ₹4,999'\n"
            "[4] Edit 'Account Password' val='[REDACTED]'"
        ),
        is_sensitive_window=is_sensitive_window,
        privacy_redacted=privacy_redacted,
        masked_apps=masked_apps,
        redacted_password_count=redacted_password_count,
    )


class _StubObserver(DesktopObserver):
    """Deterministic DesktopObserver test double supporting Private Mode and zoom_region."""

    def __init__(
        self,
        obs: DesktopObservation,
        *,
        windows: list[tuple[int, str, str]] | None = None,
    ) -> None:
        super().__init__(exclude_apps=("KeePass.exe", "Bitwarden.exe"))
        self._obs = obs
        self._windows = windows or [(obs.window.hwnd, obs.window.process_name, obs.window.title)]
        self.observe_calls: list[dict[str, Any]] = []
        self.zoom_calls: list[dict[str, Any]] = []

    def observe(
        self,
        *,
        hwnd: int | None = None,
        controls: Any = None,
        bgra_frame: Any = None,
        window_meta: Any = None,
    ) -> DesktopObservation:
        self.observe_calls.append({"hwnd": hwnd, "private_app_hwnd": self.private_app_hwnd})
        obs = self._obs
        if self.private_app_hwnd is not None and obs.window.hwnd != self.private_app_hwnd:
            return _make_demo_observation(
                hwnd=obs.window.hwnd,
                title=obs.window.title,
                process_name=obs.window.process_name,
                privacy_redacted=True,
                is_sensitive_window=True,
                masked_apps=("private_mode_locked",),
                redacted_password_count=0,
            )
        return obs

    def zoom_region(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        *,
        include_som: bool = True,
        hwnd: int | None = None,
        controls: Any = None,
        bgra_frame: Any = None,
    ) -> Any:
        self.zoom_calls.append({"x": x, "y": y, "w": w, "h": h, "hwnd": hwnd})
        bgra = bytearray(320 * 180 * 4)
        for idx in range(0, len(bgra), 4):
            bgra[idx : idx + 4] = b"\x32\x28\x1e\xff"
        ctrl_dicts = [
            {
                "id": c.id,
                "hwnd": c.hwnd,
                "runtime_id": list(c.runtime_id),
                "name": c.name,
                "control_type": c.control_type,
                "automation_id": c.automation_id,
                "class_name": c.class_name,
                "value": c.value,
                "bbox_screen": c.bbox_screen,
                "is_enabled": c.is_enabled,
                "is_offscreen": c.is_offscreen,
                "is_password": c.is_password,
                "supported_patterns": list(c.supported_patterns),
            }
            for c in self._obs.controls
        ]
        return super().zoom_region(
            x,
            y,
            w,
            h,
            include_som=include_som,
            hwnd=hwnd,
            controls=ctrl_dicts,
            bgra_frame=(bytes(bgra), 320, 180),
        )


def _build_test_runtime(
    tmp_path: Path,
    *,
    allow_drive: bool = False,
    obs: DesktopObservation | None = None,
) -> tuple[Any, MemoryStore, _StubObserver]:
    from sushi.mcp_server.server import create_sushi_mcp_server

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Owner", encoding="utf-8")
    cfg = SushiConfig(
        data_dir=data_dir,
        config_dir=cfg_dir,
        mcp_allow_drive=allow_drive,
    )
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    gate = SafetyGate(mem, default_ttl_seconds=10.0)
    demo_obs = obs or _make_demo_observation()
    stub_obs = _StubObserver(demo_obs)
    hud = GuideHud(headless=True)
    executor = ActionExecutor(
        safety_gate=gate,
        observer=stub_obs,
        observe_fn=stub_obs.observe,
        guide_hud=hud,
        default_mode=ExecutionMode.BACKGROUND,
    )
    decision = DecisionBrain(safety_gate=gate)
    out_log = OutboundPayloadLog()
    server, runtime = create_sushi_mcp_server(
        cfg,
        memory=mem,
        safety_gate=gate,
        observer=stub_obs,
        executor=executor,
        decision=decision,
        guide_hud=hud,
        outbound_log=out_log,
        allow_drive=allow_drive,
        window_list_fn=lambda: [
            (7001, "demo_app.exe", "Demo Workspace"),
            (8002, "notepad.exe", "Other Notes"),
        ],
    )
    return (server, runtime), mem, stub_obs


def _parse_text_json(result: Any) -> dict[str, Any]:
    for block in result.content:
        if getattr(block, "type", None) == "text":
            return dict(json.loads(block.text))
    raise AssertionError(f"No text content block in {result.content!r}")


async def test_mcp_stdio_tools_list_resources_and_tool_calls(tmp_path: Path) -> None:
    """In-memory MCP session exercises initialize, tools/list, resources/read, and all 6 tools."""
    (server, runtime), mem, stub_obs = _build_test_runtime(tmp_path, allow_drive=False)
    try:
        async with Client(server) as session:
            assert session.server_info is not None
            assert session.server_info.name == "sushi-desktop-mcp"

            tools_res = await session.list_tools()
            tool_names = {t.name for t in tools_res.tools}
            assert {
                "sushi_observe",
                "sushi_act",
                "sushi_guide",
                "sushi_tasks",
                "sushi_set_mode",
                "sushi_stop",
            }.issubset(tool_names)

            resources_res = await session.list_resources()
            res_uris = {str(r.uri) for r in resources_res.resources}
            assert "sushi://status" in res_uris
            assert "sushi://outbound-log" in res_uris

            # 1. sushi_observe with SoM + image + password redaction
            obs_res = await session.call_tool(
                "sushi_observe",
                {"include_som": True, "include_image": True},
            )
            assert not obs_res.is_error
            obs_meta = _parse_text_json(obs_res)
            assert obs_meta["window"]["title"] == "Demo Workspace"
            assert obs_meta["mode"] == "background"
            assert obs_meta["redacted_password_count"] >= 1
            pwd_ctrl = next(c for c in obs_meta["controls"] if c["id"] == 4)
            assert pwd_ctrl["is_password"] is True
            assert pwd_ctrl["value"] == "[REDACTED]"
            img_blocks = [b for b in obs_res.content if getattr(b, "type", None) == "image"]
            assert len(img_blocks) == 1
            assert base64.b64decode(img_blocks[0].data)[:4] == b"\x89PNG"

            # 1b. sushi_observe with zoom_bbox and window_title
            zoom_res = await session.call_tool(
                "sushi_observe",
                {
                    "include_som": True,
                    "include_image": True,
                    "window_title": "Demo Workspace",
                    "zoom_bbox": [10, 10, 120, 80],
                },
            )
            assert not zoom_res.is_error
            zoom_meta = _parse_text_json(zoom_res)
            assert zoom_meta["zoom_bbox"] == [10, 10, 120, 80]

            # 1c. sushi_observe on excluded app (KeePass) returns redacted response
            keepass_obs = await session.call_tool(
                "sushi_observe",
                {"window_title": "KeePass", "include_image": True},
            )
            keepass_meta = _parse_text_json(keepass_obs)
            assert keepass_meta["privacy_redacted"] is True
            assert keepass_meta["controls"] == []
            assert [b for b in keepass_obs.content if getattr(b, "type", None) == "image"] == []

            # 2. sushi_act in dry_run and demo modes
            dry_res = await session.call_tool(
                "sushi_act",
                {"commands": "click_id 2\n", "mode": "dry_run"},
            )
            assert not dry_res.is_error
            dry_data = _parse_text_json(dry_res)
            assert dry_data["ok"] is True
            assert dry_data["mode"] == "dry_run"
            assert dry_data["steps"][0]["dry_run_event"]["target_id"] == 2

            demo_res = await session.call_tool(
                "sushi_act",
                {"commands": "click_id 2\ndone \"Saved\"\n", "mode": "demo"},
            )
            assert not demo_res.is_error
            demo_data = _parse_text_json(demo_res)
            assert demo_data["ok"] is True
            assert demo_data["mode"] == "demo"
            assert demo_data["status"] == "done"
            assert runtime.executor.demo_sink.invoked_actions[0][0] == "uia_invoke"

            # 3. sushi_act enforces SafetyGate GUI irreversibility block (Pay ₹4,999)
            pay_res = await session.call_tool(
                "sushi_act",
                {"commands": "click_id 3\n", "mode": "demo"},
            )
            pay_data = _parse_text_json(pay_res)
            assert pay_data["status"] == "PENDING_CONFIRMATION"
            assert pay_data["pending_confirmation"]["state"] == "PENDING_CONFIRMATION"
            assert pay_data["pending_confirmation"]["category"] == "FINANCIAL_TRANSACTION"
            assert len(runtime.executor.demo_sink.invoked_actions) == 1  # Not executed!

            # 4. sushi_act and sushi_set_mode reject unauthorized drive escalation
            bad_drive_act = await session.call_tool(
                "sushi_act",
                {"commands": "click_id 2\n", "mode": "drive"},
            )
            assert bad_drive_act.is_error is True

            bad_drive_mode = await session.call_tool(
                "sushi_set_mode",
                {"mode": "drive"},
            )
            assert bad_drive_mode.is_error is True

            # 5. sushi_guide renders Guide HUD steps
            guide_res = await session.call_tool(
                "sushi_guide",
                {
                    "steps": [
                        {
                            "bbox_screen": [120, 120, 240, 160],
                            "label": "Click Save Draft",
                            "step_index": 0,
                        }
                    ]
                },
            )
            assert not guide_res.is_error
            guide_data = _parse_text_json(guide_res)
            assert guide_data["ok"] is True
            assert runtime.guide_hud.is_visible is True

            # 6. sushi_tasks lists recent tasks and pending confirmations
            tasks_res = await session.call_tool("sushi_tasks", {"limit": 10})
            assert not tasks_res.is_error
            tasks_data = _parse_text_json(tasks_res)
            assert len(tasks_data["tasks"]) >= 3
            assert len(tasks_data["pending_confirmations"]) >= 1

            # 7. sushi_set_mode locks Private Mode & sushi_observe enforces it
            priv_res = await session.call_tool(
                "sushi_set_mode",
                {"mode": "dry_run", "private_app": "Other Notes"},
            )
            assert not priv_res.is_error
            priv_data = _parse_text_json(priv_res)
            assert priv_data["private_mode"] is True
            assert priv_data["private_app_hwnd"] == 8002

            # Demo Workspace (7001) does not match locked Private App (8002) -> redacted!
            blocked_obs = await session.call_tool(
                "sushi_observe",
                {"include_image": True},
            )
            blocked_meta = _parse_text_json(blocked_obs)
            assert blocked_meta["privacy_redacted"] is True
            assert blocked_meta["controls"] == []
            assert [b for b in blocked_obs.content if getattr(b, "type", None) == "image"] == []

            # Unlock Private Mode
            unpriv_res = await session.call_tool(
                "sushi_set_mode",
                {"mode": "background", "private_app": "off"},
            )
            assert _parse_text_json(unpriv_res)["private_mode"] is False

            # 8. sushi_stop flushes queued commands immediately and clears HUD
            runtime.executor.action_queue.reset_abort()
            runtime.executor.action_queue.enqueue(DesktopAction(action_type="click", target_id=2))
            runtime.executor.action_queue.enqueue(DesktopAction(action_type="click", target_id=1))
            assert runtime.executor.action_queue.qsize() == 2

            stop_res = await session.call_tool("sushi_stop", {})
            assert not stop_res.is_error
            stop_data = _parse_text_json(stop_res)
            assert stop_data["aborted"] is True
            assert stop_data["flushed_count"] >= 2
            assert runtime.executor.action_queue.qsize() == 0
            assert runtime.executor.action_queue.is_aborted is True
            assert runtime.guide_hud.is_visible is False

            # 9. Read-only MCP resources
            status_raw = await session.read_resource("sushi://status")
            status_json = json.loads(status_raw.contents[0].text)
            assert status_json["execution_mode"] == "background"
            assert "ram_rss_mb" in status_json

            log_raw = await session.read_resource("sushi://outbound-log")
            log_json = json.loads(log_raw.contents[0].text)
            assert len(log_json["entries"]) >= 1
    finally:
        runtime.close()
        mem.close()


async def test_mcp_observe_rust_private_mode_and_password_redaction(tmp_path: Path) -> None:
    """`sushi_observe` honors Rust Private Mode masking and `is_password` redaction."""
    import sushi_native

    ss = sushi_native.screen_streamer
    uia = sushi_native.uia_tree
    w, h = 200, 160
    bgra = bytearray(w * h * 4)
    for y in range(h):
        for x in range(w):
            idx = (y * w + x) * 4
            if 40 <= x < 140 and 30 <= y < 110:
                bgra[idx : idx + 4] = b"\xff\xff\xff\xff"  # Locked app (white)
            else:
                bgra[idx : idx + 4] = b"\x00\x00\xff\xff"  # Foreign app (red)

    privacy_windows = [
        (555, "calc.exe", "Calculator", (40, 30, 140, 110)),
        (777, "chrome.exe", "Secret Bank", (0, 0, 200, 160)),
    ]
    res = ss.process_bgra_with_som(
        bytes(bgra),
        w,
        h,
        controls=[
            {
                "id": 1,
                "hwnd": 555,
                "runtime_id": [5, 1],
                "name": "PIN Entry",
                "control_type": "Edit",
                "automation_id": "pin_box",
                "class_name": "Edit",
                "value": "9999",
                "bbox_screen": (50, 40, 120, 70),
                "is_enabled": True,
                "is_offscreen": False,
                "is_password": True,
                "supported_patterns": ["Value"],
            }
        ],
        image_format="png",
        private_app_hwnd=555,
        privacy_windows=privacy_windows,
    )
    assert res.privacy_redacted is True
    img = Image.open(io.BytesIO(res.raw_frame_bytes)).convert("RGB")
    px = img.load()
    assert px is not None
    r, g, b = px[5, 5]
    assert not (r > 200 and g < 50 and b < 50)

    # Also verify through DesktopObserver + sushi_observe MCP tool
    obs_service = DesktopObserver(exclude_apps=("KeePass.exe",))
    obs_service.set_private_app_hwnd(555)
    try:
        real_obs = obs_service.observe(
            bgra_frame=(bytes(bgra), w, h),
            window_meta=ActiveWindowMeta(
                hwnd=555,
                pid=500,
                process_name="calc.exe",
                title="Calculator",
                bbox_screen=(40, 30, 140, 110),
            ),
            controls=[
                {
                    "id": 1,
                    "hwnd": 555,
                    "runtime_id": [5, 1],
                    "name": "PIN Entry",
                    "control_type": "Edit",
                    "automation_id": "pin_box",
                    "class_name": "Edit",
                    "value": "9999",
                    "bbox_screen": (50, 40, 120, 70),
                    "is_enabled": True,
                    "is_offscreen": False,
                    "is_password": True,
                    "supported_patterns": ["Value"],
                }
            ],
        )
        assert real_obs.redacted_password_count == 1
        assert real_obs.controls[0].value == "[REDACTED]"

        (server, runtime), mem, _ = _build_test_runtime(tmp_path, obs=real_obs)
        try:
            async with Client(server) as session:
                await session.call_tool("sushi_set_mode", {"mode": "dry_run", "private_app": "555"})
                out = await session.call_tool("sushi_observe", {"include_image": True})
                meta = _parse_text_json(out)
                assert meta["private_mode"] is True
                assert meta["redacted_password_count"] == 1
                assert meta["controls"][0]["value"] == "[REDACTED]"
                assert "9999" not in json.dumps(meta)
        finally:
            runtime.close()
            mem.close()
    finally:
        obs_service.set_private_app_hwnd(None)
        uia.set_private_app_hwnd(None)


async def test_mcp_real_stdio_subprocess_initialize_list_and_stop(tmp_path: Path) -> None:
    """Real `python -m sushi mcp --transport stdio` subprocess serves MCP JSON-RPC cleanly."""
    env_file = tmp_path / ".env"
    data_dir = tmp_path / "data"
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Owner", encoding="utf-8")
    env_file.write_text(
        f"SUSHI_DATA_DIR={data_dir}\nSUSHI_CONFIG_DIR={cfg_dir}\n",
        encoding="utf-8",
    )

    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "sushi",
            "mcp",
            "--transport",
            "stdio",
            "--headless",
            "--env-file",
            str(env_file),
        ],
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        init_res = await session.initialize()
        assert init_res.server_info.name == "sushi-desktop-mcp"
        tools = await session.list_tools()
        assert "sushi_stop" in {t.name for t in tools.tools}
        stop_res = await session.call_tool("sushi_stop", {})
        assert not stop_res.is_error
        assert _parse_text_json(stop_res)["aborted"] is True


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextlib.asynccontextmanager
async def _run_http_server(app: Any, host: str, port: int) -> AsyncIterator[str]:
    cfg = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(cfg)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    try:
        yield f"http://{host}:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


async def test_mcp_streamable_http_auth_origin_and_tool_roundtrip(tmp_path: Path) -> None:
    """Streamable HTTP `/mcp` enforces Bearer 401, Origin 403, and serves MCP with valid token."""
    from sushi.mcp_server.server import create_mcp_http_app

    (server, runtime), mem, _ = _build_test_runtime(tmp_path, allow_drive=False)
    token = "stage18-streamable-http-token-xyz12345"
    app = create_mcp_http_app(
        server,
        bearer_token=token,
        bind_host="127.0.0.1",
        allow_non_loopback=False,
    )
    port = _free_port()
    try:
        async with _run_http_server(app, "127.0.0.1", port) as mcp_url:
            async with httpx.AsyncClient() as http_client:
                # Missing Bearer -> 401
                r1 = await http_client.post(
                    mcp_url,
                    json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                )
                assert r1.status_code == 401

                # Bad Origin -> 403
                r2 = await http_client.post(
                    mcp_url,
                    headers={"Authorization": f"Bearer {token}", "Origin": "https://evil.example"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                )
                assert r2.status_code == 403

            # Valid Bearer via official MCP Streamable HTTP client
            authed_http = httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"})
            async with (
                authed_http,
                streamable_http_client(mcp_url, http_client=authed_http) as (read, write),
                ClientSession(read, write) as session,
            ):
                init = await session.initialize()
                assert init.server_info.name == "sushi-desktop-mcp"
                mode_res = await session.call_tool("sushi_set_mode", {"mode": "dry_run"})
                assert not mode_res.is_error
                assert _parse_text_json(mode_res)["execution_mode"] == "dry_run"
                status_raw = await session.read_resource("sushi://status")
                assert json.loads(status_raw.contents[0].text)["execution_mode"] == "dry_run"
    finally:
        runtime.close()
        mem.close()


async def test_mcp_allow_drive_policy_permits_drive_switch_still_safety_gated(
    tmp_path: Path,
) -> None:
    """SUSHI_MCP_ALLOW_DRIVE=true allows switching to drive while SafetyGate stays active."""
    (server, runtime), mem, _ = _build_test_runtime(tmp_path, allow_drive=True)
    try:
        async with Client(server) as session:
            mode_res = await session.call_tool("sushi_set_mode", {"mode": "drive"})
            assert not mode_res.is_error
            assert _parse_text_json(mode_res)["execution_mode"] == "drive"

            # Even in DRIVE mode, SafetyGate blocks irreversible Pay button
            pay_res = await session.call_tool("sushi_act", {"commands": "click_id 3\n"})
            pay_data = _parse_text_json(pay_res)
            assert pay_data["status"] == "PENDING_CONFIRMATION"
    finally:
        runtime.close()
        mem.close()


async def test_mcp_stop_latches_and_resume_restores_without_restart(tmp_path: Path) -> None:
    """DEF-02: sushi_stop blocks stale actions until explicit sushi_resume or sushi_set_mode."""
    (server, runtime), mem, _ = _build_test_runtime(tmp_path, allow_drive=False)

    class _FakeUiaBackend:
        def uia_invoke(self, **_kw: Any) -> dict[str, Any]:
            return {"ok": True, "action": "invoke", "error_code": None, "message": "invoked"}

    runtime.executor._uia_backend = _FakeUiaBackend()
    try:
        async with Client(server) as session:
            stop_res = await session.call_tool("sushi_stop", {})
            assert not stop_res.is_error
            assert _parse_text_json(stop_res)["aborted"] is True
            assert runtime.safety_gate.user_control_active is True

            # Stale action without explicit resume MUST stay blocked
            stale_res = await session.call_tool("sushi_act", {"commands": "click_id 2\n"})
            stale_data = _parse_text_json(stale_res)
            assert stale_data["status"] == "aborted"
            assert stale_data["steps"] == []

            # Explicit sushi_resume clears latch cleanly
            resume_res = await session.call_tool("sushi_resume", {})
            assert not resume_res.is_error
            resume_data = _parse_text_json(resume_res)
            assert resume_data["resumed"] is True
            assert runtime.safety_gate.user_control_active is False

            act_ok = await session.call_tool("sushi_act", {"commands": "click_id 2\n"})
            assert not act_ok.is_error
            act_ok_data = _parse_text_json(act_ok)
            assert act_ok_data["status"] == "completed"
            assert act_ok_data["steps"][0]["ok"] is True

            # sushi_stop again -> switching mode via sushi_set_mode also clears latch cleanly
            await session.call_tool("sushi_stop", {})
            assert runtime.safety_gate.user_control_active is True
            mode_res = await session.call_tool("sushi_set_mode", {"mode": "dry_run"})
            assert not mode_res.is_error
            assert runtime.safety_gate.user_control_active is False

            act_dry = await session.call_tool("sushi_act", {"commands": "click_id 2\n"})
            assert not act_dry.is_error
            act_dry_data = _parse_text_json(act_dry)
            assert act_dry_data["mode"] == "dry_run"
            assert act_dry_data["steps"][0]["mode"] == "dry_run"
    finally:
        runtime.close()
        mem.close()

