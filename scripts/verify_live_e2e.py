"""Automated live End-to-End verification suite (E2E-01 through E2E-11) for Project Sushi."""

from __future__ import annotations

import asyncio
import ctypes
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
SANDBOX_DIR = REPO_ROOT / ".audit-sandbox"
SERVER_LOG = SANDBOX_DIR / "e2e_server.log"
CHAT_SCREENSHOT = SANDBOX_DIR / "e2e_chat_rendered.png"
MOBILE_SCREENSHOT = SANDBOX_DIR / "e2e_mobile_rendered.png"
REPORT_JSON = SANDBOX_DIR / "e2e_report.json"
BASE_URL = "http://127.0.0.1:8090"

if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))


def _get_cursor_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return (int(pt.x), int(pt.y))


def _detect_tailscale_dns() -> str:
    try:
        proc = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True,
            text=True,
            shell=False,
            timeout=5.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            data = json.loads(proc.stdout)
            dns = str((data.get("Self") or {}).get("DNSName") or "").rstrip(".")
            if dns.endswith(".ts.net"):
                return dns
    except Exception as exc:
        print(f"[warn] tailscale status probe failed: {exc}", flush=True)
    return "my-laptop.tailnet.ts.net"


def _find_window_by_proc_or_title(title_hint: str, proc_hint: str = "") -> tuple[int, str] | None:
    from sushi.body.os_primitives import _default_enum_windows_with_pid, _default_process_name

    th = title_hint.casefold()
    ph = proc_hint.casefold()
    for hwnd, title, pid in _default_enum_windows_with_pid():
        t_low = title.casefold()
        p_low = _default_process_name(pid) if ph else ""
        if (ph and ph in p_low) or (th and th in t_low):
            return (hwnd, title)
    return None


def _close_hwnd(hwnd: int) -> None:
    if hwnd > 0:
        wm_close = 0x0010
        ctypes.windll.user32.PostMessageW(wintypes.HWND(hwnd), wm_close, 0, 0)


def _kill_proc_tree(pid: int) -> None:
    if pid <= 0:
        return
    subprocess.run(
        ["taskkill", "/F", "/T", "/PID", str(pid)],
        capture_output=True,
        text=True,
        shell=False,
        check=False,
        timeout=10.0,
    )


def _check_port_8090_free() -> bool:
    proc = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "if (Get-NetTCPConnection -LocalPort 8090 -State Listen -ErrorAction SilentlyContinue) "
            "{ exit 1 } else { exit 0 }",
        ],
        capture_output=True,
        text=True,
        shell=False,
        check=False,
        timeout=10.0,
    )
    return proc.returncode == 0


def _wait_health(client: httpx.Client, timeout_s: float = 45.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_err = ""
    while time.monotonic() < deadline:
        try:
            r = client.get(f"{BASE_URL}/api/health", timeout=3.0)
            if r.status_code == 200:
                return r.json()  # type: ignore[no-any-return]
            last_err = f"HTTP {r.status_code}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.5)
    raise RuntimeError(f"Server did not become healthy on {BASE_URL}: {last_err}")


def _record(
    results: list[dict[str, Any]],
    cid: str,
    ok: bool,
    detail: str,
    metrics: dict[str, Any] | None = None,
) -> None:
    status = "PASS" if ok else "FAIL"
    print(f"[{status}] {cid}: {detail}", flush=True)
    results.append({"id": cid, "status": status, "detail": detail, "metrics": metrics or {}})


def _find_browser_executable() -> str | None:
    for p in (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ):
        if Path(p).is_file():
            return p
    return None


def _run_e2e_05_notepad() -> tuple[bool, str, dict[str, Any]]:
    import sushi_native

    from sushi.body.executor import ActionExecutor
    from sushi.body.modes import DesktopAction, ExecutionMode
    from sushi.body.safety import SafetyGate
    from sushi.core.memory import MemoryStore
    from sushi.vision.observer import ActiveWindowMeta, DesktopObservation, UiaControlRecord

    target_text = "Sushi Background E2E Pass"
    existing_before = _find_window_by_proc_or_title("notepad", "notepad.exe")
    proc = subprocess.Popen(["notepad.exe"], shell=False)
    hwnd = 0
    try:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            found = _find_window_by_proc_or_title("notepad", "notepad.exe")
            if found and (existing_before is None or found[0] != existing_before[0]):
                hwnd, _ = found
                break
            if found and hwnd == 0:
                hwnd, _ = found
            time.sleep(0.25)
        if hwnd <= 0:
            return False, "Notepad window failed to appear", {}

        time.sleep(0.8)
        cursor_before = _get_cursor_pos()

        snap = sushi_native.uia_tree.extract_uia_tree(hwnd, 1500, 120)
        edit_ctrl = None
        for c in snap.controls:
            ct = str(getattr(c, "control_type", "") or "")
            if ct in {"Document", "Edit"}:
                edit_ctrl = c
                break
        if edit_ctrl is None:
            return (
                False,
                f"No Document/Edit UIA control in Notepad (controls={len(snap.controls)})",
                {},
            )

        with tempfile.TemporaryDirectory() as td:
            tp = Path(td)
            mem = MemoryStore(data_dir=tp / "d", config_dir=tp / "c", root_dir=tp)
            try:
                gate = SafetyGate(mem)
                rec = UiaControlRecord(
                    id=1,
                    hwnd=hwnd,
                    runtime_id=tuple(int(x) for x in edit_ctrl.runtime_id),
                    name=str(edit_ctrl.name or "Text editor"),
                    control_type=str(edit_ctrl.control_type),
                    automation_id=str(edit_ctrl.automation_id or ""),
                    class_name=str(getattr(edit_ctrl, "class_name", "") or ""),
                    value=None,
                    bbox_screen=tuple(int(v) for v in edit_ctrl.bbox_screen),
                    bbox_normalized=(0.0, 0.0, 1.0, 1.0),
                    is_enabled=True,
                    is_offscreen=False,
                    is_password=False,
                    supported_patterns=tuple(str(p) for p in edit_ctrl.supported_patterns),
                )
                obs = DesktopObservation(
                    timestamp=time.monotonic(),
                    window=ActiveWindowMeta(
                        hwnd=hwnd,
                        pid=int(snap.pid or proc.pid),
                        process_name=str(snap.process_name or "notepad.exe"),
                        title=str(snap.window_title or "Notepad"),
                    ),
                    frame_hash=1,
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
                    controls=(rec,),
                    controls_text=f"[1] {rec.control_type} '{rec.name}'",
                )
                executor = ActionExecutor(safety_gate=gate, default_mode=ExecutionMode.BACKGROUND)
                exec_res = asyncio.run(
                    executor.execute(
                        DesktopAction(
                            action_type="set_value",
                            target_id=1,
                            hwnd=hwnd,
                            runtime_id=rec.runtime_id,
                            value=target_text,
                            window_title=obs.window.title,
                            process_name="notepad.exe",
                            control_name=rec.name,
                            control_type=rec.control_type,
                        ),
                        mode=ExecutionMode.BACKGROUND,
                        observation=obs,
                    )
                )
                if not exec_res.ok:
                    return (
                        False,
                        f"Background set_value failed: {exec_res.error_code} {exec_res.message}",
                        {},
                    )
            finally:
                mem.close()

        time.sleep(0.4)
        cursor_after = _get_cursor_pos()
        readback_snap = sushi_native.uia_tree.extract_uia_tree(hwnd, 1500, 120)
        readback_vals = [str(getattr(c, "value", "") or "") for c in readback_snap.controls]
        readback_names = [str(getattr(c, "name", "") or "") for c in readback_snap.controls]
        all_text = "\n".join(readback_vals + readback_names)
        found_text = target_text in all_text
        moved_dist = (
            (cursor_after[0] - cursor_before[0]) ** 2 + (cursor_after[1] - cursor_before[1]) ** 2
        ) ** 0.5
        eb = rec.bbox_screen
        jumped_into_edit = (
            eb[0] <= cursor_after[0] <= eb[2]
            and eb[1] <= cursor_after[1] <= eb[3]
            and moved_dist > 25.0
        )
        ok = found_text and not jumped_into_edit
        return (
            ok,
            f"readback_match={found_text} cursor_delta_px={moved_dist:.1f} "
            f"jumped_into_edit={jumped_into_edit} before={cursor_before} after={cursor_after}",
            {
                "readback_match": found_text,
                "cursor_before": cursor_before,
                "cursor_after": cursor_after,
                "cursor_delta_px": round(moved_dist, 1),
                "control_type": str(edit_ctrl.control_type),
            },
        )
    finally:
        if hwnd > 0:
            _close_hwnd(hwnd)
            time.sleep(0.4)
            # Dismiss "Save?" dialog if shown by pressing 'n' / Don't Save via UIA or killing PID
            dlg = _find_window_by_proc_or_title("notepad", "notepad.exe")
            if dlg and dlg[0] == hwnd:
                _kill_proc_tree(proc.pid)
        _kill_proc_tree(proc.pid)


def _run_e2e_06_calculator() -> tuple[bool, str, dict[str, Any]]:
    import sushi_native

    from sushi.body.desktop_tools import find_uia_control_by_label
    from sushi.body.executor import ActionExecutor
    from sushi.body.modes import DesktopAction, ExecutionMode
    from sushi.body.os_primitives import focus_window_by_title, launch_allowlisted_app
    from sushi.body.safety import SafetyGate
    from sushi.core.memory import MemoryStore
    from sushi.vision.observer import ActiveWindowMeta, DesktopObservation, UiaControlRecord

    hwnd = 0
    try:
        launch_allowlisted_app("calculator")
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            found = _find_window_by_proc_or_title("calculator", "calculatorapp.exe")
            if found:
                hwnd, _ = found
                break
            time.sleep(0.25)
        if hwnd <= 0:
            return False, "Calculator window did not appear", {}

        focused = focus_window_by_title("Calc")
        time.sleep(0.7)

        def _snap_obs() -> DesktopObservation:
            sn = sushi_native.uia_tree.extract_uia_tree(hwnd, 1500, 180)
            recs: list[UiaControlRecord] = []
            for idx, c in enumerate(sn.controls, start=1):
                recs.append(
                    UiaControlRecord(
                        id=idx,
                        hwnd=hwnd,
                        runtime_id=tuple(int(x) for x in c.runtime_id),
                        name=str(c.name or ""),
                        control_type=str(c.control_type or ""),
                        automation_id=str(c.automation_id or ""),
                        class_name=str(getattr(c, "class_name", "") or ""),
                        value=str(getattr(c, "value", "") or "") or None,
                        bbox_screen=tuple(int(v) for v in c.bbox_screen),
                        bbox_normalized=(0.0, 0.0, 1.0, 1.0),
                        is_enabled=bool(getattr(c, "is_enabled", True)),
                        is_offscreen=bool(getattr(c, "is_offscreen", False)),
                        is_password=False,
                        supported_patterns=tuple(str(p) for p in c.supported_patterns),
                    )
                )
            return DesktopObservation(
                timestamp=time.monotonic(),
                window=ActiveWindowMeta(
                    hwnd=hwnd,
                    pid=int(sn.pid or 0),
                    process_name=str(sn.process_name or "CalculatorApp.exe"),
                    title=str(sn.window_title or focused),
                ),
                frame_hash=1,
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
                controls=tuple(recs),
                controls_text="",
            )

        with tempfile.TemporaryDirectory() as td:
            tp = Path(td)
            mem = MemoryStore(data_dir=tp / "d", config_dir=tp / "c", root_dir=tp)
            try:
                gate = SafetyGate(mem)
                executor = ActionExecutor(
                    safety_gate=gate,
                    default_mode=ExecutionMode.DRIVE,
                    observe_fn=_snap_obs,
                )
                executor.arm(ExecutionMode.DRIVE)
                obs = _snap_obs()
                poll_end = time.monotonic() + 5.0
                while (
                    find_uia_control_by_label(obs, "Four") is None and time.monotonic() < poll_end
                ):
                    time.sleep(0.3)
                    obs = _snap_obs()
                for lbl in ("Clear", "Four", "Five", "Multiply by", "One", "Eight", "Equals"):
                    ctrl = find_uia_control_by_label(obs, lbl)
                    if ctrl is None:
                        if lbl == "Clear":
                            continue
                        return False, f"Calculator UIA button '{lbl}' not found", {}
                    res = asyncio.run(
                        executor.execute(
                            DesktopAction(
                                action_type="click",
                                label=lbl,
                                window_title=obs.window.title,
                                process_name="CalculatorApp.exe",
                                speed="fast",
                            ),
                            mode=ExecutionMode.DRIVE,
                            observation=obs,
                        )
                    )
                    if not res.ok:
                        return False, f"Click '{lbl}' failed: {res.error_code} {res.message}", {}
                    time.sleep(0.15)
                executor.disarm()
            finally:
                mem.close()

        time.sleep(0.3)
        final_obs = _snap_obs()
        display_texts = [
            f"{c.automation_id}={c.name}"
            for c in final_obs.controls
            if "CalculatorResults" in c.automation_id or "810" in c.name
        ]
        has_810 = any("810" in t for t in display_texts)
        return (
            has_810,
            f"focused='{focused}' display={display_texts[:4]}",
            {"focused_title": focused, "display": display_texts[:4], "has_810": has_810},
        )
    finally:
        if hwnd > 0:
            _close_hwnd(hwnd)
        subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-Process CalculatorApp -ErrorAction SilentlyContinue | Stop-Process -Force",
            ],
            capture_output=True,
            shell=False,
            check=False,
            timeout=5.0,
        )


def _run_e2e_07_guide_and_preview() -> tuple[bool, str, dict[str, Any]]:
    from sushi.body.executor import ActionExecutor
    from sushi.body.modes import DesktopAction, DryRunActionEvent, ExecutionMode
    from sushi.body.safety import SafetyGate
    from sushi.core.memory import MemoryStore
    from sushi.ui.guide_hud import GuideHud
    from sushi.vision.observer import ActiveWindowMeta, DesktopObservation, UiaControlRecord

    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        mem = MemoryStore(data_dir=tp / "d", config_dir=tp / "c", root_dir=tp)
        try:
            gate = SafetyGate(mem)
            hud = GuideHud()
            dry_events: list[DryRunActionEvent] = []
            obs = DesktopObservation(
                timestamp=1.0,
                window=ActiveWindowMeta(hwnd=1, pid=1, process_name="notepad.exe", title="Notepad"),
                frame_hash=1,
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
                controls=(
                    UiaControlRecord(
                        id=1,
                        hwnd=1,
                        runtime_id=(1, 1),
                        name="File",
                        control_type="MenuItem",
                        automation_id="FileMenu",
                        class_name="",
                        value=None,
                        bbox_screen=(10, 40, 60, 70),
                        bbox_normalized=(0.0, 0.05, 0.05, 0.1),
                        is_enabled=True,
                        is_offscreen=False,
                        is_password=False,
                        supported_patterns=("Invoke",),
                    ),
                ),
                controls_text="[1] MenuItem 'File'",
            )
            cursor_before = _get_cursor_pos()
            executor = ActionExecutor(
                safety_gate=gate,
                guide_hud=hud,
                on_dry_run_event=dry_events.append,
                observe_fn=lambda: obs,
            )
            guide_res = asyncio.run(
                executor.execute(
                    DesktopAction(action_type="click", label="File"), mode=ExecutionMode.GUIDE
                )
            )
            time.sleep(0.15)
            hud_active = bool(getattr(hud, "active", getattr(hud, "is_visible", True)))
            hud.clear()

            dry_res = asyncio.run(
                executor.execute(
                    DesktopAction(action_type="click", label="File"), mode=ExecutionMode.DRY_RUN
                )
            )
            cursor_after = _get_cursor_pos()
            moved = abs(cursor_after[0] - cursor_before[0]) + abs(
                cursor_after[1] - cursor_before[1]
            )
            ok = (
                guide_res.ok
                and guide_res.guide_step is not None
                and guide_res.guide_step.bbox_screen == (10, 40, 60, 70)
                and dry_res.ok
                and len(dry_events) == 1
                and moved == 0
            )
            return (
                ok,
                "guide_bbox="
                f"{guide_res.guide_step.bbox_screen if guide_res.guide_step else None} "
                f"hud_active={hud_active} dry_events={len(dry_events)} cursor_moved_px={moved}",
                {"hud_active": hud_active, "dry_events": len(dry_events), "cursor_moved_px": moved},
            )
        finally:
            mem.close()


def _run_e2e_08_safety_and_privacy(client: httpx.Client) -> tuple[bool, str, dict[str, Any]]:
    from sushi.body.safety import (
        ApprovalDeniedError,
        ExecutionRequest,
        GuiControlContext,
        SafetyError,
        SafetyGate,
    )
    from sushi.core.memory import MemoryStore

    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        mem = MemoryStore(data_dir=tp / "d", config_dir=tp / "c", root_dir=tp)
        try:
            gate = SafetyGate(mem, default_ttl_seconds=5.0)
            archive_blocked = False
            try:
                asyncio.run(
                    gate.gate_and_execute(
                        ExecutionRequest(
                            tool_name="run_shell",
                            tier_level=0,
                            args={
                                "engine": "powershell",
                                "command": (
                                    r"Remove-Item D:\sushi-v1-archive\test.txt -Recurse -Force"
                                ),
                            },
                            session_id="e2e",
                        ),
                        lambda: "should_never_run",
                    )
                )
            except SafetyError:
                archive_blocked = True

            raw_ctx = GuiControlContext(
                action_name="click",
                coordinates=(500, 500),
                session_id="e2e",
            )
            raw_assessment = gate.classify_gui_action(raw_ctx)
            raw_is_red_unknown = (
                raw_assessment.is_irreversible
                and raw_assessment.category is not None
                and raw_assessment.category.value == "UNKNOWN_TARGET"
            )

            async def _test_raw_deny() -> bool:
                task = asyncio.create_task(
                    gate.gate_gui_action(raw_ctx, lambda: "never", mode="drive", timeout_s=5.0)
                )
                req_id = await asyncio.wait_for(gate.wait_for_pending_request_id(task), timeout=2.0)
                if not req_id:
                    task.cancel()
                    return False
                gate.resolve_approval(req_id, decision="deny")
                try:
                    await task
                    return False
                except ApprovalDeniedError:
                    return True

            raw_denied = asyncio.run(_test_raw_deny())

            pw_ctx = GuiControlContext(
                action_name="type",
                control_name="Password",
                control_type="Edit",
                is_password=True,
                window_title="Login",
                process_name="chrome.exe",
            )
            pw_red = gate.classify_gui_action(pw_ctx).is_irreversible
        finally:
            mem.close()

    # Toggle Private Mode & inspect Outbound Log on live server (using authenticated local session)
    auth_headers = {"Origin": BASE_URL}
    client.get(f"{BASE_URL}/api/auth/me", headers=auth_headers)
    r_priv_on = client.post(
        f"{BASE_URL}/api/presence/action",
        json={"action": "set_private_mode", "text": "true"},
        headers=auth_headers,
    )
    r_log = client.get(f"{BASE_URL}/api/outbound-log", headers=auth_headers)
    client.post(
        f"{BASE_URL}/api/presence/action",
        json={"action": "set_private_mode", "text": "false"},
        headers=auth_headers,
    )
    priv_ok = r_priv_on.status_code == 200 and bool(r_priv_on.json().get("private_mode"))
    log_data = r_log.json() if r_log.status_code == 200 else {}
    log_ok = r_log.status_code == 200 and isinstance(log_data.get("entries"), list)
    ok = archive_blocked and raw_is_red_unknown and raw_denied and pw_red and priv_ok and log_ok
    return (
        ok,
        f"archive_blocked={archive_blocked} raw_unknown={raw_is_red_unknown} "
        f"raw_denied={raw_denied} pw_red={pw_red} "
        f"priv_ok={priv_ok} (http={r_priv_on.status_code}) "
        f"log_ok={log_ok} (entries={len(log_data.get('entries', []))})",
        {
            "archive_blocked": archive_blocked,
            "raw_denied": raw_denied,
            "pw_red": pw_red,
            "outbound_status": r_log.status_code,
            "outbound_entries": len(log_data.get("entries", [])),
        },
    )


def _run_e2e_09_live_voice_wiring() -> tuple[bool, str, dict[str, Any]]:
    from types import SimpleNamespace

    from sushi.body.desktop_tools import DesktopToolDispatcher
    from sushi.body.fast_path import OSHandlers
    from sushi.body.safety import SafetyGate
    from sushi.core.config import SushiConfig
    from sushi.core.memory import MemoryStore
    from sushi.voice.audio_bus import AudioBus, _HeadlessOutputBackend
    from sushi.voice.live_session import LiveSessionConfig, LiveVoiceSession, _live_tool_schemas
    from sushi.voice.reaper import IdleModelReaper

    schemas = {d["name"] for d in _live_tool_schemas()}
    required = {
        "execute_desktop_task",
        "guide_on_screen",
        "set_execution_mode",
        "respond_to_confirmation",
        "emergency_stop",
    }
    has_all = required.issubset(schemas)
    prompt_ok = "execute_desktop_task" in LiveSessionConfig().system_instruction

    responses: list[Any] = []
    estop_called = [False]

    async def _run() -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td)
            mem = MemoryStore(data_dir=tp / "d", config_dir=tp / "c", root_dir=tp)
            try:
                gate = SafetyGate(mem)
                cfg = SushiConfig(
                    gemini_api_key="AIza-test", data_dir=tp / "d", config_dir=tp / "c"
                )
                sess = LiveVoiceSession(
                    config=cfg,
                    audio_bus=AudioBus(output_backend=_HeadlessOutputBackend()),
                    reaper=IdleModelReaper(),
                    dispatcher=DesktopToolDispatcher(
                        safety_gate=gate,
                        handlers=OSHandlers(workspace_dir=tp / "w"),
                        cua_bridge=SimpleNamespace(),
                    ),  # type: ignore[arg-type]
                    safety_gate=gate,
                    execute_desktop_task_fn=lambda inst, mode=None: asyncio.sleep(
                        0, result={"ok": True, "summary": f"ok:{inst}:{mode}"}
                    ),
                    emergency_stop_fn=lambda: (
                        estop_called.__setitem__(0, True),
                        asyncio.sleep(0, result={"ok": True, "aborted": True}),
                    )[1],
                )

                class _T:
                    async def send_realtime_input(self, **_kw: Any) -> None:
                        return None

                    async def send_tool_response(self, *, function_responses: Any) -> None:
                        responses.extend(function_responses)

                    async def send_client_content(self, **_kw: Any) -> None:
                        return None

                    async def receive(self) -> Any:
                        if False:
                            yield None

                sess._transport = _T()
                sess._running = True
                await sess._handle_server_message(
                    SimpleNamespace(
                        session_resumption_update=None,
                        server_content=None,
                        go_away=None,
                        tool_call_cancellation=None,
                        tool_call=SimpleNamespace(
                            function_calls=[
                                SimpleNamespace(
                                    id="1",
                                    name="execute_desktop_task",
                                    args={"instruction": "what time is it"},
                                ),
                                SimpleNamespace(id="2", name="emergency_stop", args={}),
                            ]
                        ),
                    )
                )
                await asyncio.sleep(0.05)
            finally:
                mem.close()

    asyncio.run(_run())
    ok = has_all and prompt_ok and len(responses) == 2 and estop_called[0]
    return (
        ok,
        f"tools={len(schemas)} has_all_5={has_all} "
        f"responses={len(responses)} estop={estop_called[0]}",
        {"tool_count": len(schemas), "responses": len(responses)},
    )


def main() -> int:
    from playwright.sync_api import sync_playwright

    SANDBOX_DIR.mkdir(parents=True, exist_ok=True)
    if SERVER_LOG.exists():
        SERVER_LOG.unlink()
    results: list[dict[str, Any]] = []

    # E2E-01: Doctor + Real Server Start + Health + Audio Silence Check
    doc_proc = subprocess.run(
        ["uv", "run", "sushi", "doctor"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        shell=False,
        check=False,
        timeout=30.0,
    )
    doc_ok = doc_proc.returncode == 0 and "0 FAIL" in doc_proc.stdout

    env = os.environ.copy()
    env["NO_PROXY"] = "127.0.0.1,localhost"
    log_fh = SERVER_LOG.open("w", encoding="utf-8")
    server_proc = subprocess.Popen(
        ["uv", "run", "sushi", "start"],
        cwd=str(REPO_ROOT),
        stdout=log_fh,
        stderr=subprocess.STDOUT,
        env=env,
        shell=False,
    )
    try:
        with httpx.Client(trust_env=False, timeout=15.0) as client:
            health = _wait_health(client, timeout_s=45.0)
            time.sleep(15.0)
            log_text = (
                SERVER_LOG.read_text(encoding="utf-8", errors="replace")
                if SERVER_LOG.exists()
                else ""
            )
            silent_hits = re.findall(r"audio_bus\.silent_capture_detected[^\r\n]*", log_text)
            mic_match = (
                re.search(
                    r"device_name=([^,\s]+(?: [^=\r\n]+)*)\s+device_index=(\S+)", silent_hits[0]
                )
                if silent_hits
                else None
            )
            mic_info = (
                f"{mic_match.group(1)} (idx={mic_match.group(2)})"
                if mic_match
                else "no-silence-warning"
            )
            ram_mb = health.get("rss_mb") or health.get("tree_rss_mb") or 0
            e2e01_ok = doc_ok and len(silent_hits) <= 1
            _record(
                results,
                "E2E-01",
                e2e01_ok,
                f"doctor_rc={doc_proc.returncode} health=200 rss_mb={ram_mb} "
                f"silent_warns_15s={len(silent_hits)} mic={mic_info}",
                {
                    "doctor_rc": doc_proc.returncode,
                    "rss_mb": ram_mb,
                    "silent_warns_15s": len(silent_hits),
                    "mic": mic_info,
                },
            )

            browser_exe = _find_browser_executable()
            with sync_playwright() as p:
                launch_kwargs: dict[str, Any] = {"headless": True}
                if browser_exe:
                    launch_kwargs["executable_path"] = browser_exe
                browser = p.chromium.launch(**launch_kwargs)
                try:
                    # E2E-02: Cold Load, Drawer Overlap, Reduce Transparency, Theme
                    ctx = browser.new_context(viewport={"width": 1366, "height": 768})
                    page = ctx.new_page()
                    console_errors: list[str] = []
                    page_errors: list[str] = []
                    page.on(
                        "console",
                        lambda m: console_errors.append(m.text) if m.type == "error" else None,
                    )
                    page.on("pageerror", lambda e: page_errors.append(str(e)))
                    page.goto(f"{BASE_URL}/", wait_until="networkidle", timeout=20000)
                    page.wait_for_selector("#composer-form", state="visible", timeout=10000)
                    page.click("#workspace-drawer-btn")
                    page.wait_for_timeout(350)
                    overlap_info = page.evaluate("""() => {
                      const d = document.getElementById('workspace-drawer').getBoundingClientRect();
                      const hit = (sel) => {
                        const el = sel.startsWith('#')
                          ? document.getElementById(sel.slice(1))
                          : document.querySelector(sel);
                        if (!el) return 0;
                        const r = el.getBoundingClientRect();
                        const x0 = Math.max(d.left, r.left);
                        const x1 = Math.min(d.right, r.right);
                        const y0 = Math.max(d.top, r.top);
                        const y1 = Math.min(d.bottom, r.bottom);
                        return Math.max(0, x1 - x0) * Math.max(0, y1 - y0);
                      };
                      return {
                        desk: hit('.desk-shell'),
                        send: hit('#send-btn'),
                        more: hit('#workspace-drawer-btn'),
                      };
                    }""")
                    rt_toggle = page.locator("#reduce-transparency-toggle")
                    if rt_toggle.count() > 0:
                        rt_toggle.click()
                        page.wait_for_timeout(200)
                    bf_count = page.evaluate("""() => {
                      let n = 0;
                      for (const el of document.querySelectorAll('*')) {
                        const v = getComputedStyle(el).backdropFilter;
                        if (v && v !== 'none') n++;
                      }
                      return n;
                    }""")
                    if rt_toggle.count() > 0:
                        rt_toggle.click()
                        page.wait_for_timeout(150)
                    orig_accent = page.evaluate(
                        "() => document.documentElement.dataset.accent || 'teal'"
                    )
                    target_accent = "cobalt" if orig_accent == "rust" else "rust"
                    page.click("#theme-swatch-btn")
                    page.wait_for_selector("#theme-popover", state="visible", timeout=5000)
                    page.click(f"#accent-{target_accent}-btn")
                    page.wait_for_timeout(250)
                    accent_val = page.evaluate(
                        "() => document.documentElement.dataset.accent || ''"
                    )
                    # Restore user's original accent cleanly (re-open popover if auto-closed)
                    if orig_accent and orig_accent != target_accent:
                        if not page.locator("#theme-popover").is_visible():
                            page.click("#theme-swatch-btn")
                            page.wait_for_selector("#theme-popover", state="visible", timeout=5000)
                        restore_btn = page.locator(f"#accent-{orig_accent}-btn")
                        if restore_btn.count() > 0:
                            restore_btn.click()
                            page.wait_for_timeout(150)
                    if page.locator("#theme-popover").is_visible():
                        page.click("#theme-swatch-btn")
                    page.click("#workspace-drawer-close-btn")
                    page.wait_for_timeout(200)
                    e2e02_ok = (
                        len(console_errors) == 0
                        and len(page_errors) == 0
                        and overlap_info["desk"] == 0
                        and overlap_info["send"] == 0
                        and overlap_info["more"] == 0
                        and bf_count == 0
                        and accent_val == target_accent
                    )
                    _record(
                        results,
                        "E2E-02",
                        e2e02_ok,
                        f"console_err={len(console_errors)} page_err={len(page_errors)} "
                        f"overlap={overlap_info} rt_backdrop_count={bf_count} accent={accent_val}",
                        {
                            "console_errors": console_errors,
                            "page_errors": page_errors,
                            "overlap": overlap_info,
                            "rt_backdrop_count": bf_count,
                            "accent": accent_val,
                        },
                    )

                    # E2E-03: Chat Streaming Width, Chars/Line, Thought Filter, Dock Clearance
                    # Verify clearance above expanded Private|Quiet|Guide|Take over|Preview dock
                    exp_btn = page.locator("#bar-expand-btn")
                    if exp_btn.count() > 0 and exp_btn.get_attribute("aria-expanded") != "true":
                        exp_btn.click()
                        page.wait_for_timeout(200)
                    prompt_text = "Explain in two normal sentences what Windows UI Automation does."
                    page.fill("#message-input", prompt_text)
                    page.click("#send-btn")
                    # Wait for assistant message to appear and finish streaming
                    page.wait_for_function(
                        """() => {
                          const sel = '.msg.assistant:not(.msg-status-pill) .op-block-body';
                          const msgs = document.querySelectorAll(sel);
                          if (!msgs.length) return false;
                          const last = msgs[msgs.length - 1];
                          const txt = (last.textContent || '').trim();
                          const stEl = document.getElementById('active-stage-text');
                          const st = stEl ? stEl.textContent : '';
                          return txt.length > 40 && (st === 'Ready' || st === 'Done');
                        }""",
                        timeout=35000,
                    )
                    page.wait_for_timeout(500)
                    chat_metrics = page.evaluate("""() => {
                      const sel = '.msg.assistant:not(.msg-status-pill) .op-block-body';
                      const msgs = document.querySelectorAll(sel);
                      const el = msgs[msgs.length - 1];
                      const rect = el.getBoundingClientRect();
                      const txt = (el.textContent || '').trim();
                      const range = document.createRange();
                      range.selectNodeContents(el);
                      const rects = Array.from(range.getClientRects())
                        .filter(r => r.width > 2 && r.height > 2);
                      const lineTops = [];
                      for (const r of rects) {
                        if (!lineTops.some(y => Math.abs(y - r.top) < 6)) lineTops.push(r.top);
                      }
                      const lines = Math.max(1, lineTops.length);
                      const dock = document.getElementById('compact-bar-shell')
                        .getBoundingClientRect();
                      return {
                        width: Math.round(rect.width),
                        clientWidth: el.clientWidth,
                        lines,
                        chars: txt.length,
                        avgCharsPerLine: Math.round((txt.length / lines) * 10) / 10,
                        msgBottom: Math.round(rect.bottom),
                        dockTop: Math.round(dock.top),
                        text: txt,
                      };
                    }""")
                    page.screenshot(path=str(CHAT_SCREENSHOT), full_page=False)
                    leaked = any(
                        bad in chat_metrics["text"]
                        for bad in ("get_desktop_state", "We'll try to", "<thought>", "b8874c55")
                    )
                    e2e03_ok = (
                        chat_metrics["clientWidth"] >= 250
                        and chat_metrics["avgCharsPerLine"] >= 25.0
                        and not leaked
                        and chat_metrics["msgBottom"] <= chat_metrics["dockTop"] + 2
                    )
                    _record(
                        results,
                        "E2E-03",
                        e2e03_ok,
                        f"width={chat_metrics['clientWidth']}px lines={chat_metrics['lines']} "
                        f"avg_cpl={chat_metrics['avgCharsPerLine']} leaked={leaked} "
                        f"msgBottom={chat_metrics['msgBottom']} dockTop={chat_metrics['dockTop']}",
                        chat_metrics,
                    )

                    # E2E-04: Clicking inside Sushi UI never trips Stopped;
                    # STOP -> mode switch clears & resumes
                    page.mouse.click(400, 300)
                    page.wait_for_timeout(300)
                    st_before = page.evaluate(
                        "async () => (await fetch('/api/presence/status')).json()"
                    )
                    no_self_stop = st_before.get("user_control_active") is False

                    page.evaluate(
                        "async () => { await fetch('/api/emergency-stop', { method: 'POST' }); }"
                    )
                    page.wait_for_timeout(250)
                    st_stopped = page.evaluate(
                        "async () => (await fetch('/api/presence/status')).json()"
                    )

                    mode_ok = True
                    for label, expected in (
                        ("Quiet", "background"),
                        ("Guide", "guide"),
                        ("Preview", "dry_run"),
                        ("Take over", "drive"),
                    ):
                        r_m = page.evaluate(
                            """async (modeLabel) => {
                              const r = await fetch('/api/presence/action', {
                                method: 'POST',
                                headers: { 'Content-Type': 'application/json' },
                                body: JSON.stringify({
                                  action: 'set_execution_mode',
                                  text: modeLabel,
                                }),
                              });
                              return r.json();
                            }""",
                            label,
                        )
                        if r_m.get("execution_mode") != expected:
                            mode_ok = False
                    st_resumed = page.evaluate(
                        "async () => (await fetch('/api/presence/status')).json()"
                    )
                    e2e04_ok = (
                        no_self_stop
                        and st_stopped.get("user_control_active") is True
                        and st_resumed.get("user_control_active") is False
                        and st_resumed.get("execution_mode") == "drive"
                        and mode_ok
                    )
                    _record(
                        results,
                        "E2E-04",
                        e2e04_ok,
                        f"no_self_stop={no_self_stop} "
                        f"stopped_after_estop={st_stopped.get('user_control_active')} "
                        f"resumed_after_takeover={not st_resumed.get('user_control_active')} "
                        f"aliases_ok={mode_ok}",
                        {"no_self_stop": no_self_stop, "aliases_ok": mode_ok},
                    )
                    ctx.close()

                    # E2E-10 (Playwright mobile viewport part)
                    ts_dns = _detect_tailscale_dns()
                    r_m_ts = client.get(f"{BASE_URL}/m", headers={"Host": ts_dns})
                    r_sw_ts = client.get(f"{BASE_URL}/sw.js", headers={"Host": ts_dns})
                    r_evil = client.get(f"{BASE_URL}/m", headers={"Host": "evil.example:8090"})

                    m_ctx = browser.new_context(viewport={"width": 390, "height": 844})
                    m_page = m_ctx.new_page()
                    m_errors: list[str] = []
                    m_page.on(
                        "console", lambda m: m_errors.append(m.text) if m.type == "error" else None
                    )
                    m_page.goto(f"{BASE_URL}/m", wait_until="domcontentloaded", timeout=15000)
                    m_page.wait_for_timeout(800)
                    mob_metrics = m_page.evaluate("""() => {
                      const overflow = document.documentElement.scrollWidth > window.innerWidth + 1;
                      const btns = Array.from(document.querySelectorAll('button'))
                        .filter(b => b.offsetParent !== null);
                      const heights = btns.map(b => Math.round(b.getBoundingClientRect().height));
                      const minBtnH = heights.length ? Math.min(...heights) : 0;
                      return { overflow, minBtnH, visibleBtns: btns.length };
                    }""")
                    m_page.screenshot(path=str(MOBILE_SCREENSHOT))
                    m_ctx.close()
                finally:
                    browser.close()

            # E2E-05: Real Windows Notepad Background Mode
            ok5, d5, m5 = _run_e2e_05_notepad()
            _record(results, "E2E-05", ok5, d5, m5)

            # E2E-06: Real Windows Calculator Take over (Drive) Mode
            ok6, d6, m6 = _run_e2e_06_calculator()
            _record(results, "E2E-06", ok6, d6, m6)

            # E2E-07: Guide HUD & Preview Mode
            ok7, d7, m7 = _run_e2e_07_guide_and_preview()
            _record(results, "E2E-07", ok7, d7, m7)

            # E2E-08: SafetyGate v2, Private Mode & Outbound Log
            ok8, d8, m8 = _run_e2e_08_safety_and_privacy(client)
            _record(results, "E2E-08", ok8, d8, m8)

            # E2E-09: Live Voice Mode Tool-Call Wiring
            ok9, d9, m9 = _run_e2e_09_live_voice_wiring()
            _record(results, "E2E-09", ok9, d9, m9)

            # E2E-10 Record
            e2e10_ok = (
                r_m_ts.status_code == 200
                and r_sw_ts.status_code == 200
                and r_evil.status_code == 403
                and len(m_errors) == 0
                and not mob_metrics["overflow"]
            )
            _record(
                results,
                "E2E-10",
                e2e10_ok,
                f"ts_host={ts_dns} /m={r_m_ts.status_code} /sw.js={r_sw_ts.status_code} "
                f"evil={r_evil.status_code} mob_err={len(m_errors)} "
                f"overflow={mob_metrics['overflow']} minBtnH={mob_metrics['minBtnH']}px",
                {
                    "ts_dns": ts_dns,
                    "m_status": r_m_ts.status_code,
                    "sw_status": r_sw_ts.status_code,
                    "evil_status": r_evil.status_code,
                    **mob_metrics,
                },
            )
    finally:
        _kill_proc_tree(server_proc.pid)
        log_fh.close()
        time.sleep(0.8)

    # E2E-11: Replay + Zero Orphan Processes
    rep_proc = subprocess.run(
        ["uv", "run", "sushi", "replay", "--latest"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        shell=False,
        check=False,
        timeout=15.0,
    )
    port_free = _check_port_8090_free()
    e2e11_ok = port_free and (
        rep_proc.returncode == 0 or "No run" in (rep_proc.stdout + rep_proc.stderr)
    )
    _record(
        results,
        "E2E-11",
        e2e11_ok,
        f"replay_rc={rep_proc.returncode} port_8090_free={port_free}",
        {
            "replay_rc": rep_proc.returncode,
            "port_8090_free": port_free,
            "replay_tail": (rep_proc.stdout + rep_proc.stderr).strip()[:200],
        },
    )

    REPORT_JSON.write_text(json.dumps(results, indent=2), encoding="utf-8")
    failed = [r for r in results if r["status"] != "PASS"]
    print(f"\n=== SUMMARY: {len(results) - len(failed)} PASS, {len(failed)} FAIL ===")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
