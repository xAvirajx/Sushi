"""Exposed Stage 18 MCP tools and read-only resources routed through Sushi safety/privacy."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import uuid
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import psutil
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ImageContent, TextContent, ToolAnnotations

from sushi.body.executor import ActionExecutor
from sushi.body.modes import ExecutionMode
from sushi.body.vision_grounding import is_sensitive_window_title
from sushi.brain.decision import DecisionBrain
from sushi.brain.line_parser import CommandKind, LineParseError, LineParser
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.outbound_log import OutboundPayloadLog
from sushi.safety.gate import (
    GuiControlContext,
    GuiIrreversibilityAssessment,
    GuiRiskCategory,
    SafetyError,
    SafetyGate,
)
from sushi.ui.guide_hud import GuideHud
from sushi.vision.observer import (
    REDACTED_VALUE,
    DesktopObservation,
    DesktopObserver,
    UiaControlRecord,
    ZoomObservation,
)

WindowListFn = Callable[[], Sequence[tuple[int, str, str]]]


@dataclass(slots=True)
class SushiMcpRuntime:
    """Shared runtime state backing `sushi mcp` tools and resources."""

    config: SushiConfig
    memory: MemoryStore
    safety_gate: SafetyGate
    observer: DesktopObserver
    executor: ActionExecutor
    decision: DecisionBrain
    guide_hud: GuideHud
    outbound_log: OutboundPayloadLog
    mode: ExecutionMode = ExecutionMode.BACKGROUND
    private_mode: bool = False
    private_app_hwnd: int | None = None
    private_app_title: str = ""
    allow_drive: bool = False
    window_list_fn: WindowListFn | None = None
    tasks: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=50))
    _owned_closers: list[Callable[[], Any]] = field(default_factory=list)

    def add_task(self, entry: dict[str, Any]) -> None:
        """Append newest-first task summary to bounded runtime history."""
        self.tasks.appendleft(entry)

    def close(self) -> None:
        """Release any owned resources (HUD, SafetyGate, MemoryStore)."""
        for closer in reversed(self._owned_closers):
            with contextlib.suppress(Exception):
                closer()
        self._owned_closers.clear()


def _enumerate_windows(runtime: SushiMcpRuntime) -> list[tuple[int, str, str]]:
    if runtime.window_list_fn is not None:
        return [
            (int(hwnd), str(proc), str(title))
            for hwnd, proc, title in runtime.window_list_fn()
        ]
    windows: list[tuple[int, str, str]] = []
    try:
        import sushi_native

        if hasattr(sushi_native.uia_tree, "list_windows"):
            for item in sushi_native.uia_tree.list_windows():
                hwnd = int(getattr(item, "hwnd", 0) or 0)
                proc = str(getattr(item, "process_name", "") or "")
                title = str(getattr(item, "title", "") or "")
                if hwnd > 0:
                    windows.append((hwnd, proc, title))
            if windows:
                return windows
        info = sushi_native.uia_tree.get_active_window_info(None)
        if getattr(info, "hwnd", 0):
            windows.append(
                (
                    int(info.hwnd),
                    str(getattr(info, "process_name", "") or ""),
                    str(getattr(info, "title", "") or ""),
                )
            )
    except Exception:
        return windows
    return windows


def _resolve_window_by_query(
    runtime: SushiMcpRuntime, query: str
) -> tuple[int, str, str] | None:
    import re

    needle = query.strip().casefold()
    needle_norm = re.sub(r"[^a-z0-9]+", "", needle)
    if not needle and not needle_norm:
        return None
    windows = _enumerate_windows(runtime)
    for hwnd, proc, title in windows:
        if needle in title.casefold() or needle in proc.casefold():
            return (hwnd, proc, title)
    if needle_norm:
        for hwnd, proc, title in windows:
            t_norm = re.sub(r"[^a-z0-9]+", "", title.casefold())
            p_norm = re.sub(r"[^a-z0-9]+", "", proc.casefold())
            if needle_norm in t_norm or needle_norm in p_norm:
                return (hwnd, proc, title)
    return None


def _is_excluded_name(runtime: SushiMcpRuntime, *names: str) -> bool:
    excludes = [e.strip().casefold() for e in runtime.observer.exclude_apps if e.strip()]
    for name in names:
        low = (name or "").strip().casefold()
        if not low:
            continue
        if is_sensitive_window_title(name):
            return True
        if any(ex in low or low in ex for ex in excludes):
            return True
    return False


def _serialize_controls(controls: Sequence[UiaControlRecord]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for ctrl in controls:
        val = REDACTED_VALUE if ctrl.is_password else ctrl.value
        items.append(
            {
                "id": ctrl.id,
                "hwnd": ctrl.hwnd,
                "name": ctrl.name,
                "control_type": ctrl.control_type,
                "automation_id": ctrl.automation_id,
                "value": val,
                "bbox_screen": list(ctrl.bbox_screen),
                "is_enabled": ctrl.is_enabled,
                "is_password": ctrl.is_password,
                "supported_patterns": list(ctrl.supported_patterns),
                "has_keyboard_focus": ctrl.has_keyboard_focus,
            }
        )
    return items


def _redacted_observe_payload(
    runtime: SushiMcpRuntime,
    *,
    reason: str,
    window_title: str = "",
    hwnd: int = 0,
    process_name: str = "",
    include_som: bool = True,
    include_image: bool = True,
    masked_apps: Sequence[str] = (),
) -> list[TextContent]:
    payload: dict[str, Any] = {
        "window": {
            "hwnd": hwnd,
            "pid": 0,
            "process_name": process_name,
            "title": window_title,
            "bbox_screen": [0, 0, 0, 0],
            "dpi_scale": 1.0,
        },
        "mode": runtime.mode.value,
        "private_mode": runtime.private_mode,
        "private_app_hwnd": runtime.private_app_hwnd,
        "privacy_redacted": True,
        "is_sensitive_window": True,
        "masked_apps": list(masked_apps) or ["privacy_redacted"],
        "redacted_password_count": 0,
        "reason": reason,
        "width": 0,
        "height": 0,
        "source_width": 0,
        "source_height": 0,
        "dpi_scale": 1.0,
        "frame_hash": 0,
        "frame_unchanged": False,
        "controls": [],
        "controls_text": "",
        "include_image": include_image,
        "include_som": include_som,
    }
    runtime.outbound_log.record(
        provider="mcp",
        model="mcp-client",
        role="observer",
        execution_mode=runtime.mode.value,
        private_mode=runtime.private_mode,
        private_app_hwnd=runtime.private_app_hwnd,
        masked_apps=payload["masked_apps"],
        uia_control_count=0,
        redacted_password_count=0,
        prompt_summary=f"sushi_observe(redacted: {reason})",
        image_bytes=None,
    )
    return [TextContent(type="text", text=json.dumps(payload))]


def _sync_private_mode_native(hwnd: int | None) -> None:
    with contextlib.suppress(Exception):
        import sushi_native

        if hasattr(sushi_native.uia_tree, "set_private_app_hwnd"):
            sushi_native.uia_tree.set_private_app_hwnd(hwnd)
        if hasattr(sushi_native.screen_streamer, "set_private_app_hwnd"):
            sushi_native.screen_streamer.set_private_app_hwnd(hwnd)


def register_sushi_mcp_tools_and_resources(
    server: MCPServer,
    runtime: SushiMcpRuntime,
) -> None:
    """Register all 6 Stage 18 tools and 2 read-only resources on `server`."""

    @server.tool(
        name="sushi_observe",
        description=(
            "Observe the Windows desktop via DesktopObserver (SoM screenshot + UIA controls), "
            "strictly honoring Private Mode, excluded apps, and password redaction."
        ),
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False),
    )
    async def sushi_observe(
        include_som: bool = True,
        include_image: bool = True,
        window_title: str | None = None,
        zoom_bbox: tuple[int, int, int, int] | None = None,
    ) -> list[TextContent | ImageContent]:
        target_hwnd: int | None = None
        if window_title is not None and window_title.strip():
            if _is_excluded_name(runtime, window_title):
                return list(
                    _redacted_observe_payload(
                        runtime,
                        reason=f"Target window '{window_title}' is excluded by privacy rules.",
                        window_title=window_title,
                        include_som=include_som,
                        include_image=include_image,
                        masked_apps=[window_title],
                    )
                )
            matched = _resolve_window_by_query(runtime, window_title)
            if matched is None:
                raise ToolError(f"WINDOW_NOT_FOUND: No visible window matches '{window_title}'.")
            m_hwnd, m_proc, m_title = matched
            if _is_excluded_name(runtime, m_proc, m_title):
                return list(
                    _redacted_observe_payload(
                        runtime,
                        reason=f"Target window '{m_title}' is excluded by privacy rules.",
                        window_title=m_title,
                        hwnd=m_hwnd,
                        process_name=m_proc,
                        include_som=include_som,
                        include_image=include_image,
                        masked_apps=[m_proc or m_title],
                    )
                )
            target_hwnd = m_hwnd

        if runtime.private_mode and runtime.private_app_hwnd is not None:
            if target_hwnd is not None and target_hwnd != runtime.private_app_hwnd:
                return list(
                    _redacted_observe_payload(
                        runtime,
                        reason="Blocked by Single-App Private Mode lock.",
                        window_title=window_title or "",
                        hwnd=target_hwnd,
                        include_som=include_som,
                        include_image=include_image,
                        masked_apps=["private_mode_locked"],
                    )
                )
            target_hwnd = runtime.private_app_hwnd

        if zoom_bbox is not None:
            if len(zoom_bbox) != 4:
                raise ToolError("zoom_bbox must be a 4-tuple (x, y, width, height).")
            zx, zy, zw, zh = (int(v) for v in zoom_bbox)
            if zw <= 0 or zh <= 0:
                raise ToolError("zoom_bbox width and height must be > 0.")
            base_obs = runtime.observer.observe(hwnd=target_hwnd)
            if base_obs.is_sensitive_window or (
                runtime.private_mode
                and runtime.private_app_hwnd is not None
                and base_obs.window.hwnd != runtime.private_app_hwnd
            ):
                return list(
                    _redacted_observe_payload(
                        runtime,
                        reason="zoom_region blocked by Private Mode or sensitive window policy.",
                        window_title=base_obs.window.title,
                        hwnd=base_obs.window.hwnd,
                        process_name=base_obs.window.process_name,
                        include_som=include_som,
                        include_image=include_image,
                        masked_apps=base_obs.masked_apps or ("private_mode_locked",),
                    )
                )
            z_obs: ZoomObservation = runtime.observer.zoom_region(
                zx,
                zy,
                zw,
                zh,
                include_som=include_som,
                hwnd=target_hwnd,
            )
            frame_bytes = z_obs.frame_bytes if include_som else z_obs.raw_crop_bytes
            controls_list = _serialize_controls(z_obs.controls)
            redacted_pwds = sum(1 for c in z_obs.controls if c.is_password)
            payload: dict[str, Any] = {
                "window": {
                    "hwnd": base_obs.window.hwnd,
                    "pid": base_obs.window.pid,
                    "process_name": base_obs.window.process_name,
                    "title": base_obs.window.title,
                    "bbox_screen": list(base_obs.window.bbox_screen),
                    "dpi_scale": base_obs.window.dpi_scale,
                },
                "zoom_bbox": [z_obs.crop_x, z_obs.crop_y, z_obs.width, z_obs.height],
                "mode": runtime.mode.value,
                "private_mode": runtime.private_mode,
                "private_app_hwnd": runtime.private_app_hwnd,
                "privacy_redacted": base_obs.privacy_redacted,
                "is_sensitive_window": False,
                "masked_apps": list(base_obs.masked_apps),
                "redacted_password_count": redacted_pwds,
                "width": z_obs.width,
                "height": z_obs.height,
                "source_width": z_obs.source_width,
                "source_height": z_obs.source_height,
                "dpi_scale": z_obs.dpi_scale,
                "frame_hash": z_obs.frame_hash,
                "frame_unchanged": False,
                "controls": controls_list,
                "controls_text": z_obs.controls_text,
                "include_image": include_image,
                "include_som": include_som,
            }
            img_fmt = z_obs.image_format
        else:
            obs: DesktopObservation = runtime.observer.observe(hwnd=target_hwnd)
            if runtime.private_mode and runtime.private_app_hwnd is not None and (
                obs.window.hwnd != runtime.private_app_hwnd
            ):
                return list(
                    _redacted_observe_payload(
                        runtime,
                        reason="Active window does not match Single-App Private Mode lock.",
                        window_title=obs.window.title,
                        hwnd=obs.window.hwnd,
                        process_name=obs.window.process_name,
                        include_som=include_som,
                        include_image=include_image,
                        masked_apps=("private_mode_locked",),
                    )
                )
            frame_bytes = (obs.som_frame or obs.raw_frame) if include_som else obs.raw_frame
            if obs.is_sensitive_window:
                frame_bytes = b""
            controls_list = [] if obs.is_sensitive_window else _serialize_controls(obs.controls)
            payload = {
                "window": {
                    "hwnd": obs.window.hwnd,
                    "pid": obs.window.pid,
                    "process_name": obs.window.process_name,
                    "title": obs.window.title,
                    "bbox_screen": list(obs.window.bbox_screen),
                    "dpi_scale": obs.window.dpi_scale,
                },
                "mode": runtime.mode.value,
                "private_mode": runtime.private_mode,
                "private_app_hwnd": runtime.private_app_hwnd,
                "privacy_redacted": obs.privacy_redacted,
                "is_sensitive_window": obs.is_sensitive_window,
                "masked_apps": list(obs.masked_apps),
                "redacted_password_count": obs.redacted_password_count,
                "width": obs.width,
                "height": obs.height,
                "source_width": obs.source_width,
                "source_height": obs.source_height,
                "dpi_scale": obs.dpi_scale,
                "frame_hash": obs.frame_hash,
                "frame_unchanged": obs.frame_unchanged,
                "controls": controls_list,
                "controls_text": "" if obs.is_sensitive_window else obs.controls_text,
                "include_image": include_image,
                "include_som": include_som,
            }
            img_fmt = obs.image_format

        emit_image = bool(include_image and frame_bytes)
        runtime.outbound_log.record(
            provider="mcp",
            model="mcp-client",
            role="observer",
            execution_mode=runtime.mode.value,
            private_mode=runtime.private_mode,
            private_app_hwnd=runtime.private_app_hwnd,
            masked_apps=payload["masked_apps"],
            uia_control_count=len(controls_list),
            redacted_password_count=int(payload["redacted_password_count"]),
            prompt_summary=f"sushi_observe(window_title={window_title!r}, zoom={zoom_bbox!r})",
            image_bytes=frame_bytes if emit_image else None,
            image_format=img_fmt,
        )
        blocks: list[TextContent | ImageContent] = [
            TextContent(type="text", text=json.dumps(payload))
        ]
        if emit_image:
            mime = f"image/{'jpeg' if img_fmt == 'jpeg' else img_fmt}"
            blocks.append(
                ImageContent(
                    type="image",
                    data=base64.b64encode(frame_bytes).decode("ascii"),
                    mime_type=mime,
                )
            )
        return blocks

    @server.tool(
        name="sushi_act",
        description=(
            "Parse and execute Action DSL lines via LineParser, DecisionBrain, SafetyGate, "
            "and ActionExecutor without bypassing irreversibility checks or DRIVE policy."
        ),
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True),
    )
    async def sushi_act(
        commands: str,
        mode: str | None = None,
    ) -> dict[str, Any]:
        if mode is None:
            eff_mode = runtime.mode
        else:
            norm = mode.strip().lower().replace("-", "_")
            try:
                eff_mode = ExecutionMode(norm)
            except ValueError as exc:
                raise ToolError(
                    f"Invalid execution mode '{mode}'. "
                    "Expected background, dry_run, guide, drive, or demo."
                ) from exc

        if (
            eff_mode == ExecutionMode.DRIVE
            and runtime.mode != ExecutionMode.DRIVE
            and not runtime.allow_drive
        ):
            raise ToolError(
                "DRIVE_ESCALATION_DENIED: Cannot escalate to 'drive' mode from MCP when "
                "SUSHI_MCP_ALLOW_DRIVE=false and Sushi is not already in DRIVE mode."
            )

        parser = LineParser()
        normalized_src = commands if commands.endswith("\n") else f"{commands}\n"
        try:
            parsed_cmds = parser.feed(normalized_src)
            parsed_cmds.extend(parser.flush())
        except LineParseError as exc:
            raise ToolError(f"DSL_PARSE_ERROR: {exc}") from exc

        if not parsed_cmds:
            raise ToolError("No valid Action DSL commands provided.")

        pre_obs = runtime.observer.observe(
            hwnd=runtime.private_app_hwnd if runtime.private_mode else None
        )
        if runtime.private_mode and runtime.private_app_hwnd is not None and (
            pre_obs.window.hwnd != runtime.private_app_hwnd
            or pre_obs.is_sensitive_window
            or (not pre_obs.raw_frame and not pre_obs.som_frame)
        ):
            raise ToolError("PRIVATE_MODE_BLOCKED: Active window is outside Private Mode lock.")
        if pre_obs.is_sensitive_window or _is_excluded_name(
            runtime, pre_obs.window.process_name, pre_obs.window.title
        ):
            raise ToolError("PRIVACY_BLOCKED: Refusing action on sensitive or excluded window.")

        task_id = f"mcp-act-{uuid.uuid4().hex[:10]}"
        task_record: dict[str, Any] = {
            "task_id": task_id,
            "tool": "sushi_act",
            "mode": eff_mode.value,
            "status": "running",
            "created_at": datetime.now(UTC).isoformat(),
            "commands": [c.raw_line.strip() for c in parsed_cmds],
            "steps": [],
            "pending_confirmation": None,
        }
        runtime.add_task(task_record)

        step_results: list[dict[str, Any]] = []
        final_status = "completed"
        question_text = ""
        summary_text = ""

        for cmd in parsed_cmds:
            if runtime.safety_gate.user_control_active or runtime.executor.action_queue.is_aborted:
                final_status = "aborted"
                break

            if cmd.kind == CommandKind.DONE:
                summary_text = cmd.text
                final_status = "done"
                step_results.append(
                    {
                        "line": cmd.line_number,
                        "command": cmd.raw_line.strip(),
                        "kind": "done",
                        "ok": True,
                    }
                )
                break

            if cmd.kind == CommandKind.ASK:
                question_text = cmd.text
                final_status = "ask"
                step_results.append(
                    {
                        "line": cmd.line_number,
                        "command": cmd.raw_line.strip(),
                        "kind": "ask",
                        "ok": True,
                    }
                )
                break

            if cmd.kind == CommandKind.ZOOM:
                assert (
                    cmd.x is not None
                    and cmd.y is not None
                    and cmd.width is not None
                    and cmd.height is not None
                )
                z_obs = runtime.observer.zoom_region(cmd.x, cmd.y, cmd.width, cmd.height)
                step_results.append(
                    {
                        "line": cmd.line_number,
                        "command": cmd.raw_line.strip(),
                        "kind": "zoom",
                        "ok": True,
                        "crop": [z_obs.crop_x, z_obs.crop_y, z_obs.width, z_obs.height],
                        "control_count": len(z_obs.controls),
                    }
                )
                continue

            if cmd.kind == CommandKind.WAIT_UI:
                wait_s = min(10.0, max(0.01, cmd.timeout_ms / 1000.0))
                deadline = asyncio.get_running_loop().time() + wait_s
                needle = cmd.text.strip().casefold()
                found = False
                curr = pre_obs
                while True:
                    if needle in curr.controls_text.casefold() or any(
                        needle in f"{c.name} {c.value or ''} {c.automation_id}".casefold()
                        for c in curr.controls
                    ):
                        found = True
                        break
                    if asyncio.get_running_loop().time() >= deadline:
                        break
                    await asyncio.sleep(0.05)
                    curr = runtime.observer.observe(
                        hwnd=runtime.private_app_hwnd if runtime.private_mode else None
                    )
                step_v = await runtime.decision.step_succeeded(cmd, pre_obs, curr)
                pre_obs = curr
                step_results.append(
                    {
                        "line": cmd.line_number,
                        "command": cmd.raw_line.strip(),
                        "kind": "wait_ui",
                        "ok": found,
                        "verified": found and step_v.succeeded,
                        "verification_reason": step_v.reason,
                    }
                )
                continue

            action = cmd.to_desktop_action(session_id="mcp")
            if action is None:
                continue

            target_ctrl = (
                pre_obs.resolve_element_by_id(cmd.target_id) if cmd.target_id is not None else None
            )
            gui_ctx = GuiControlContext(
                action_name=action.action_type,
                control_name=target_ctrl.name if target_ctrl else action.label or cmd.text,
                control_type=target_ctrl.control_type if target_ctrl else "",
                automation_id=target_ctrl.automation_id if target_ctrl else "",
                is_password=bool(target_ctrl.is_password) if target_ctrl else False,
                window_title=pre_obs.window.title,
                process_name=pre_obs.window.process_name,
                payload_text=action.value,
                keys=action.keys,
                session_id="mcp",
                element_id=action.target_id,
                coordinates=action.vision_coords,
            )

            risk_v = await runtime.decision.is_risky(cmd, target_ctrl, pre_obs.window)
            assess = runtime.safety_gate.classify_gui_action(gui_ctx)

            if eff_mode not in {ExecutionMode.DRY_RUN, ExecutionMode.GUIDE} and (
                assess.is_irreversible or risk_v.is_risky
            ):
                eff_assess = assess
                if not eff_assess.is_irreversible:
                    eff_assess = GuiIrreversibilityAssessment(
                        is_irreversible=True,
                        category=GuiRiskCategory.SYSTEM_SECURITY,
                        target_app=assess.target_app,
                        control_label=assess.control_label,
                        reason=risk_v.reason,
                        prompt=(
                            f"Confirm '{assess.control_label}' in "
                            f"{assess.target_app}: {risk_v.reason}"
                        ),
                    )
                card_payload = await runtime.safety_gate.stage_gui_confirmation(
                    gui_ctx,
                    assessment=eff_assess,
                    mode=eff_mode.value,
                    on_confirmation_prompt=runtime.executor._on_confirmation_prompt,
                )
                step_results.append(
                    {
                        "line": cmd.line_number,
                        "command": cmd.raw_line.strip(),
                        "kind": cmd.kind.value,
                        "ok": False,
                        "status": "PENDING_CONFIRMATION",
                        "pending_confirmation": card_payload,
                    }
                )
                task_record["status"] = "PENDING_CONFIRMATION"
                task_record["steps"] = step_results
                task_record["pending_confirmation"] = card_payload
                runtime.outbound_log.record(
                    provider="mcp",
                    model="mcp-client",
                    role="executor",
                    execution_mode=eff_mode.value,
                    private_mode=runtime.private_mode,
                    private_app_hwnd=runtime.private_app_hwnd,
                    masked_apps=pre_obs.masked_apps,
                    uia_control_count=len(pre_obs.controls),
                    redacted_password_count=pre_obs.redacted_password_count,
                    prompt_summary=f"sushi_act PENDING_CONFIRMATION: {cmd.raw_line.strip()}",
                )
                return {
                    "ok": False,
                    "task_id": task_id,
                    "status": "PENDING_CONFIRMATION",
                    "mode": eff_mode.value,
                    "pending_confirmation": card_payload,
                    "steps": step_results,
                }

            step_mode = (
                ExecutionMode.GUIDE
                if cmd.kind in {CommandKind.GUIDE, CommandKind.GUIDE_ID}
                else eff_mode
            )
            try:
                exec_res = await runtime.executor.execute(
                    action, mode=step_mode, observation=pre_obs
                )
            except SafetyError as exc:
                raise ToolError(f"{exc.error_code}: {exc}") from exc

            step_entry: dict[str, Any] = {
                "line": cmd.line_number,
                "command": cmd.raw_line.strip(),
                "kind": cmd.kind.value,
                "ok": exec_res.ok,
                "mode": exec_res.mode.value,
                "error_code": exec_res.error_code,
                "message": exec_res.message,
                "risk": {
                    "is_risky": risk_v.is_risky,
                    "tier": risk_v.tier.value,
                    "reason": risk_v.reason,
                },
            }
            if exec_res.dry_run_event is not None:
                step_entry["dry_run_event"] = exec_res.dry_run_event.to_dict()
            if exec_res.guide_step is not None:
                step_entry["guide_step"] = exec_res.guide_step.to_dict()
            if exec_res.unsupported is not None:
                step_entry["elevation_prompt"] = exec_res.unsupported.offer_elevation()

            if step_mode in {ExecutionMode.DRY_RUN, ExecutionMode.GUIDE}:
                step_entry["verified"] = exec_res.ok
                step_entry["verification_reason"] = (
                    "Dry-run simulation complete."
                    if step_mode == ExecutionMode.DRY_RUN
                    else "Guide HUD overlay rendered."
                )
            else:
                post_obs = runtime.observer.observe(
                    hwnd=runtime.private_app_hwnd if runtime.private_mode else None
                )
                step_v = await runtime.decision.step_succeeded(cmd, pre_obs, post_obs)
                step_entry["verified"] = bool(exec_res.ok and step_v.succeeded)
                step_entry["verification_reason"] = step_v.reason
                pre_obs = post_obs

            step_results.append(step_entry)

        task_record["status"] = final_status
        task_record["steps"] = step_results
        runtime.outbound_log.record(
            provider="mcp",
            model="mcp-client",
            role="executor",
            execution_mode=eff_mode.value,
            private_mode=runtime.private_mode,
            private_app_hwnd=runtime.private_app_hwnd,
            masked_apps=pre_obs.masked_apps,
            uia_control_count=len(pre_obs.controls),
            redacted_password_count=pre_obs.redacted_password_count,
            prompt_summary=f"sushi_act({len(step_results)} steps, status={final_status})",
        )
        return {
            "ok": all(bool(s.get("ok")) for s in step_results) and final_status != "aborted",
            "task_id": task_id,
            "status": final_status,
            "mode": eff_mode.value,
            "summary": summary_text,
            "question": question_text,
            "steps": step_results,
        }

    @server.tool(
        name="sushi_guide",
        description="Render click-through Guide HUD bounding boxes, arrows, and labels on Windows.",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False),
    )
    async def sushi_guide(steps: list[dict[str, Any]]) -> dict[str, Any]:
        if not steps:
            raise ToolError("steps must contain at least one guide step.")
        try:
            runtime.safety_gate.enforce_no_honeytokens(steps, source="mcp:sushi_guide")
        except SafetyError as exc:
            raise ToolError(str(exc)) from exc

        for idx, item in enumerate(steps):
            bbox = item.get("bbox_screen")
            if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                raise ToolError(f"steps[{idx}].bbox_screen must be a 4-element [l, t, r, b] list.")

        clamped = runtime.guide_hud.show_guide_steps(steps)
        task_id = f"mcp-guide-{uuid.uuid4().hex[:10]}"
        runtime.add_task(
            {
                "task_id": task_id,
                "tool": "sushi_guide",
                "mode": "guide",
                "status": "completed",
                "created_at": datetime.now(UTC).isoformat(),
                "step_count": len(steps),
                "clamped_labels": [list(r) for r in clamped],
            }
        )
        return {
            "ok": True,
            "task_id": task_id,
            "mode": "guide",
            "step_count": len(steps),
            "clamped_labels": [list(r) for r in clamped],
        }

    @server.tool(
        name="sushi_tasks",
        description=(
            "List active and recent desktop tasks, verification outcomes, "
            "and pending confirmations."
        ),
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False),
    )
    async def sushi_tasks(limit: int = 10) -> dict[str, Any]:
        bounded = max(1, min(int(limit), 50))
        recent_tasks = list(runtime.tasks)[:bounded]
        pending_gui = [
            p.to_payload() for p in runtime.safety_gate.pending_confirmations.values()
        ]
        pending_db = [
            {
                "request_id": rec.request_id,
                "tier": rec.tier,
                "action": rec.action,
                "summary": rec.summary,
                "status": rec.status,
                "expires_at": rec.expires_at,
            }
            for rec in runtime.memory.list_pending_approvals()
        ]
        return {
            "execution_mode": runtime.mode.value,
            "private_mode": runtime.private_mode,
            "private_app_hwnd": runtime.private_app_hwnd,
            "tasks": recent_tasks,
            "pending_confirmations": pending_gui,
            "pending_approvals": pending_db,
        }

    @server.tool(
        name="sushi_set_mode",
        description=(
            "Switch Sushi execution mode (background / guide / dry_run / drive) and "
            "optionally lock or unlock Single-App Private Mode."
        ),
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False),
    )
    async def sushi_set_mode(
        mode: str,
        private_app: str | None = None,
    ) -> dict[str, Any]:
        norm = mode.strip().lower().replace("-", "_")
        if norm not in {"background", "guide", "dry_run", "drive"}:
            raise ToolError(
                f"Unsupported execution mode '{mode}'. "
                "Expected background, guide, dry_run, or drive."
            )
        mode_enum = ExecutionMode(norm)
        if (
            mode_enum == ExecutionMode.DRIVE
            and runtime.mode != ExecutionMode.DRIVE
            and not runtime.allow_drive
        ):
            raise ToolError(
                "DRIVE_ESCALATION_DENIED: External MCP clients cannot switch to 'drive' when "
                "SUSHI_MCP_ALLOW_DRIVE=false."
            )

        runtime.mode = mode_enum
        was_stopped = runtime.executor.resume(
            mode=mode_enum,
            reason=f"mcp_mode_switch:{mode_enum.value}",
        )
        if mode_enum == ExecutionMode.DRIVE:
            runtime.guide_hud.show_drive_indicator(True)
        elif mode_enum == ExecutionMode.BACKGROUND:
            runtime.guide_hud.clear()

        if private_app is not None:
            raw_priv = private_app.strip()
            low_priv = raw_priv.lower()
            if low_priv in {"", "off", "false", "none", "unlock", "disable"}:
                runtime.private_mode = False
                runtime.private_app_hwnd = None
                runtime.private_app_title = ""
                runtime.observer.set_private_app_hwnd(None)
                _sync_private_mode_native(None)
            elif raw_priv.isdigit():
                hwnd_val = int(raw_priv)
                if hwnd_val <= 0:
                    raise ToolError("private_app HWND must be positive.")
                runtime.private_mode = True
                runtime.private_app_hwnd = hwnd_val
                runtime.private_app_title = f"hwnd:{hwnd_val}"
                runtime.observer.set_private_app_hwnd(hwnd_val)
                _sync_private_mode_native(hwnd_val)
            elif low_priv in {"on", "true", "active"}:
                windows = _enumerate_windows(runtime)
                if not windows:
                    raise ToolError("PRIVATE_MODE_UNAVAILABLE: No active window found to lock.")
                hwnd_val, _proc, win_title = windows[0]
                runtime.private_mode = True
                runtime.private_app_hwnd = hwnd_val
                runtime.private_app_title = win_title
                runtime.observer.set_private_app_hwnd(hwnd_val)
                _sync_private_mode_native(hwnd_val)
            else:
                matched = _resolve_window_by_query(runtime, raw_priv)
                if matched is None:
                    raise ToolError(
                        f"PRIVATE_APP_NOT_FOUND: No visible window matching '{private_app}'."
                    )
                hwnd_val, _proc, win_title = matched
                runtime.private_mode = True
                runtime.private_app_hwnd = hwnd_val
                runtime.private_app_title = win_title
                runtime.observer.set_private_app_hwnd(hwnd_val)
                _sync_private_mode_native(hwnd_val)

        return {
            "ok": True,
            "execution_mode": runtime.mode.value,
            "allow_drive": runtime.allow_drive,
            "resumed_from_stop": was_stopped,
            "user_control_active": runtime.safety_gate.user_control_active,
            "private_mode": runtime.private_mode,
            "private_app_hwnd": runtime.private_app_hwnd,
            "private_app_title": runtime.private_app_title,
        }

    @server.tool(
        name="sushi_stop",
        description=(
            "Emergency STOP: triggers Rust atomic ABORT, flushes pending action queue, "
            "releases held modifier keys, and clears Guide HUD overlays."
        ),
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False),
    )
    async def sushi_stop() -> dict[str, Any]:
        flushed = 0
        with contextlib.suppress(Exception):
            import sushi_native

            flushed += int(sushi_native.input_guard.trigger_global_abort() or 0)
        flushed += int(runtime.executor.trigger_takeover(reason="mcp_stop") or 0)
        runtime.guide_hud.clear()
        for task in runtime.tasks:
            if task.get("status") == "running":
                task["status"] = "aborted"
        runtime.add_task(
            {
                "task_id": f"mcp-stop-{uuid.uuid4().hex[:8]}",
                "tool": "sushi_stop",
                "status": "aborted",
                "created_at": datetime.now(UTC).isoformat(),
                "flushed_count": flushed,
            }
        )
        return {
            "ok": True,
            "aborted": True,
            "flushed_count": flushed,
            "execution_mode": runtime.mode.value,
            "user_control_active": runtime.safety_gate.user_control_active,
        }

    @server.tool(
        name="sushi_resume",
        description=(
            "Explicitly clear an active sushi_stop / USER_CONTROL latch after an abort "
            "so subsequent authorized commands can execute without restarting."
        ),
    )
    async def sushi_resume() -> dict[str, Any]:
        was_stopped = runtime.executor.resume(reason="mcp_resume")
        return {
            "ok": True,
            "resumed": True,
            "was_stopped": was_stopped,
            "execution_mode": runtime.mode.value,
            "user_control_active": runtime.safety_gate.user_control_active,
        }

    @server.resource(
        "sushi://status",
        name="sushi-status",
        description="Live Sushi MCP health, execution mode, RAM RSS, and Private Mode state.",
        mime_type="application/json",
    )
    async def resource_status() -> str:
        rss_mb = round(psutil.Process().memory_info().rss / (1024 * 1024), 2)
        return json.dumps(
            {
                "status": "ok",
                "execution_mode": runtime.mode.value,
                "allow_drive": runtime.allow_drive,
                "user_control_active": runtime.safety_gate.user_control_active,
                "ram_rss_mb": rss_mb,
                "ram_target_mb": runtime.config.target_ram_mb,
                "ram_cap_mb": runtime.config.max_ram_mb,
                "private_mode": runtime.private_mode,
                "private_app_hwnd": runtime.private_app_hwnd,
                "private_app_title": runtime.private_app_title,
                "exclude_apps": list(runtime.observer.exclude_apps),
                "pending_confirmation_count": len(runtime.safety_gate.pending_confirmations),
            }
        )

    @server.resource(
        "sushi://outbound-log",
        name="sushi-outbound-log",
        description="Recent outbound visual/model audit entries recorded by OutboundPayloadLog.",
        mime_type="application/json",
    )
    async def resource_outbound_log() -> str:
        return json.dumps(
            {
                "entries": runtime.outbound_log.list_entries(limit=50),
                "max_entries": runtime.outbound_log.max_entries,
            }
        )


__all__ = [
    "SushiMcpRuntime",
    "WindowListFn",
    "register_sushi_mcp_tools_and_resources",
]
