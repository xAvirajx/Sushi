"""Unified Cua Driver + Windows-MCP Tier 2 adapter routed through SafetyGate."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import inspect
import logging
import math
import re
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from ctypes import wintypes
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from mcp import ClientSession, stdio_client

from sushi.body.os_primitives import (
    OSPrimitiveError,
    _force_hwnd_foreground,
    focus_window_by_title,
    list_windows,
    resolve_safe_executable,
    send_win32_hotkey,
    send_win32_text,
)
from sushi.body.safety import (
    DEFAULT_DESKTOP_APPROVAL_TTL_S,
    ExecutionRequest,
    ExecutionResult,
    SafetyGate,
    SafetyTier,
)
from sushi.body.windows_mcp import (
    BridgeUnavailableError as BridgeUnavailableError,
)
from sushi.body.windows_mcp import (
    McpSessionProtocol as McpSessionProtocol,
)
from sushi.body.windows_mcp import (
    StdioMcpSession,
    WindowsMcpAdapter,
    build_windows_mcp_server_params,
)
from sushi.core.config import SushiConfig
from sushi.safety.gate import GuiControlContext

if TYPE_CHECKING:
    from sushi.body.consent_overlay import ConsentOverlayProtocol
    from sushi.body.user_control import UserControlMonitor

logger = logging.getLogger(__name__)

DEFAULT_AMBER_COUNTDOWN_S = 3.0
PRIMARY_DRIVER = "windows-mcp"
FALLBACK_DRIVER = "cua-driver"
_QUERY_TOKEN_RE = re.compile(r"[a-z0-9_]+")


@dataclass(frozen=True, slots=True)
class ToolSchema:
    """Compact tool metadata with front-loaded keywords and safety/read-only tier."""

    name: str
    tier_level: int
    safety_tier: SafetyTier
    read_only: bool
    keywords: tuple[str, ...]
    summary: str
    parameters: dict[str, str] = field(default_factory=dict)
    baseline: bool = False


_BUILTIN_TOOL_SCHEMAS: tuple[ToolSchema, ...] = (
    # --- Lean Baseline (Read-Only Core) ---
    ToolSchema(
        name="time",
        tier_level=0,
        safety_tier=SafetyTier.GREEN,
        read_only=True,
        keywords=("time", "clock", "local"),
        summary="time, clock: read current local system time.",
        baseline=True,
    ),
    ToolSchema(
        name="system_status",
        tier_level=0,
        safety_tier=SafetyTier.GREEN,
        read_only=True,
        keywords=("system", "cpu", "ram", "memory", "status"),
        summary="system, cpu, ram: read CPU and memory usage.",
        baseline=True,
    ),
    ToolSchema(
        name="page_info",
        tier_level=1,
        safety_tier=SafetyTier.GREEN,
        read_only=True,
        keywords=("browser", "page", "url", "title", "tab"),
        summary="browser, page, url: read active tab title and URL.",
        baseline=True,
    ),
    ToolSchema(
        name="dom_snapshot",
        tier_level=1,
        safety_tier=SafetyTier.GREEN,
        read_only=True,
        keywords=("dom", "snapshot", "accessibility", "browser", "elements", "page"),
        summary="dom, snapshot, accessibility: capture file-backed page dump + compact summary.",
        baseline=True,
    ),
    ToolSchema(
        name="get_desktop_state",
        tier_level=2,
        safety_tier=SafetyTier.GREEN,
        read_only=True,
        keywords=("desktop", "uia", "windows", "accessibility", "state"),
        summary="desktop, uia, state: inspect visible Windows desktop UIA tree.",
        baseline=True,
    ),
    ToolSchema(
        name="discover_tools",
        tier_level=0,
        safety_tier=SafetyTier.GREEN,
        read_only=True,
        keywords=("discover", "tools", "search", "schema", "capabilities"),
        summary="discover, tools, schema: search deferred body/MCP tools by keyword.",
        parameters={"query": "keyword query", "include_mutating": "optional bool"},
        baseline=True,
    ),
    # --- Deferred Read-Only Tools (Favored in Discovery) ---
    ToolSchema(
        name="list_tabs",
        tier_level=1,
        safety_tier=SafetyTier.GREEN,
        read_only=True,
        keywords=("browser", "tabs", "cdp", "list"),
        summary="browser, tabs: list open CDP page targets.",
    ),
    ToolSchema(
        name="browser_screenshot",
        tier_level=1,
        safety_tier=SafetyTier.GREEN,
        read_only=True,
        keywords=("browser", "screenshot", "capture", "png"),
        summary="browser, screenshot: capture PNG screenshot of active CDP tab.",
    ),
    ToolSchema(
        name="list_windows",
        tier_level=0,
        safety_tier=SafetyTier.GREEN,
        read_only=True,
        keywords=("windows", "desktop", "list", "titles"),
        summary="windows, list: enumerate visible desktop window titles.",
    ),
    ToolSchema(
        name="read_clipboard",
        tier_level=0,
        safety_tier=SafetyTier.GREEN,
        read_only=True,
        keywords=("clipboard", "read", "paste", "text"),
        summary="clipboard, read: inspect current clipboard UTF-16 text.",
    ),
    ToolSchema(
        name="list_workspace",
        tier_level=0,
        safety_tier=SafetyTier.GREEN,
        read_only=True,
        keywords=("workspace", "file", "list", "directory"),
        summary="workspace, file, list: inspect files inside jailed workspace directory.",
    ),
    ToolSchema(
        name="read_workspace_file",
        tier_level=0,
        safety_tier=SafetyTier.GREEN,
        read_only=True,
        keywords=("workspace", "file", "read", "inspect"),
        summary="workspace, file, read: read a workspace-jailed file.",
        parameters={"path": "workspace-relative file path"},
    ),
    ToolSchema(
        name="get_volume",
        tier_level=0,
        safety_tier=SafetyTier.GREEN,
        read_only=True,
        keywords=("volume", "audio", "speaker", "status"),
        summary="volume, audio: read current master volume percentage.",
    ),
    ToolSchema(
        name="vision_inspect",
        tier_level=3,
        safety_tier=SafetyTier.GREEN,
        read_only=True,
        keywords=("vision", "screenshot", "ocr", "inspect"),
        summary="vision, inspect: cloud Gemini Vision read-only screenshot analysis.",
    ),
    # --- Deferred Mutating Tools (Yellow / Red Gated) ---
    ToolSchema(
        name="goto_url",
        tier_level=1,
        safety_tier=SafetyTier.YELLOW,
        read_only=False,
        keywords=("browser", "navigate", "url", "open"),
        summary="browser, navigate: open an http(s) URL in active CDP tab.",
        parameters={"url": "http or https URL"},
    ),
    ToolSchema(
        name="click_at_xy",
        tier_level=1,
        safety_tier=SafetyTier.YELLOW,
        read_only=False,
        keywords=("browser", "click", "mouse", "element"),
        summary="browser, click: click viewport coordinates in active tab.",
        parameters={"x": "int", "y": "int", "label": "optional element label"},
    ),
    ToolSchema(
        name="type_text",
        tier_level=1,
        safety_tier=SafetyTier.YELLOW,
        read_only=False,
        keywords=("browser", "type", "input", "text"),
        summary="browser, type: insert text into focused browser element.",
        parameters={"text": "input text", "selector": "optional selector"},
    ),
    ToolSchema(
        name="click",
        tier_level=2,
        safety_tier=SafetyTier.YELLOW,
        read_only=False,
        keywords=("desktop", "click", "uia", "button"),
        summary="desktop, click, uia: click a desktop control or coordinate.",
        parameters={"label": "control label", "x": "optional int", "y": "optional int"},
    ),
    ToolSchema(
        name="double_click",
        tier_level=2,
        safety_tier=SafetyTier.YELLOW,
        read_only=False,
        keywords=("desktop", "double_click", "click", "mouse"),
        summary="desktop, double_click: glide cursor and double-click coordinate or control.",
        parameters={"label": "control label", "x": "optional int", "y": "optional int"},
    ),
    ToolSchema(
        name="move_mouse",
        tier_level=2,
        safety_tier=SafetyTier.YELLOW,
        read_only=False,
        keywords=("desktop", "move_mouse", "cursor", "hover"),
        summary="desktop, move_mouse: smoothly move cursor to coordinate.",
        parameters={"x": "int", "y": "int", "speed": "optional deliberate|normal|instant"},
    ),
    ToolSchema(
        name="type",
        tier_level=2,
        safety_tier=SafetyTier.YELLOW,
        read_only=False,
        keywords=("desktop", "type", "keyboard", "uia"),
        summary="desktop, type: enter text into a desktop control.",
        parameters={"text": "text", "target": "optional control name"},
    ),
    ToolSchema(
        name="scroll",
        tier_level=2,
        safety_tier=SafetyTier.YELLOW,
        read_only=False,
        keywords=("desktop", "scroll", "uia"),
        summary="desktop, scroll: scroll active desktop control.",
        parameters={"direction": "up or down", "amount": "scroll steps"},
    ),
    ToolSchema(
        name="hotkey",
        tier_level=2,
        safety_tier=SafetyTier.YELLOW,
        read_only=False,
        keywords=("desktop", "hotkey", "shortcut", "keyboard"),
        summary="desktop, hotkey: send desktop key chord.",
        parameters={"keys": "chord like ctrl+c"},
    ),
    ToolSchema(
        name="create_workspace_item",
        tier_level=0,
        safety_tier=SafetyTier.YELLOW,
        read_only=False,
        keywords=("workspace", "file", "create", "folder"),
        summary="workspace, file, create: create non-overwriting file or folder.",
        parameters={"name": "item name", "kind": "file or folder"},
    ),
    ToolSchema(
        name="delete_file",
        tier_level=0,
        safety_tier=SafetyTier.RED,
        read_only=False,
        keywords=("workspace", "file", "delete", "remove"),
        summary="workspace, file, delete: Red-approved regular file deletion.",
        parameters={"path": "workspace-relative file path"},
    ),
    ToolSchema(
        name="run_shell",
        tier_level=0,
        safety_tier=SafetyTier.RED,
        read_only=False,
        keywords=("shell", "powershell", "cmd", "command"),
        summary="shell, command: Red-approved shell execution in workspace.",
        parameters={"engine": "powershell|cmd|shell", "command": "command text"},
    ),
    ToolSchema(
        name="submit",
        tier_level=1,
        safety_tier=SafetyTier.RED,
        read_only=False,
        keywords=("browser", "submit", "form", "checkout"),
        summary="browser, submit: Red-approved browser form submission.",
        parameters={"selector": "form CSS selector"},
    ),
)


def get_baseline_tools() -> tuple[ToolSchema, ...]:
    """Return the lean baseline read-only tool schemas for prompt prefix inclusion."""
    return tuple(t for t in _BUILTIN_TOOL_SCHEMAS if t.baseline)


def discover_tools(
    query: str = "",
    *,
    limit: int = 8,
    include_mutating: bool = True,
    extra_tools: Sequence[ToolSchema] = (),
) -> list[ToolSchema]:
    """Search deferred tool schemas by keyword, favoring read-only tools by default."""
    if limit <= 0:
        return []
    tokens = _QUERY_TOKEN_RE.findall(query.lower())
    catalog = [*_BUILTIN_TOOL_SCHEMAS, *extra_tools]
    candidates = [t for t in catalog if include_mutating or t.read_only]

    scored: list[tuple[int, int, str, ToolSchema]] = []
    for tool in candidates:
        name_low = tool.name.lower()
        kw_list = [k.lower() for k in tool.keywords]
        summary_low = tool.summary.lower()

        match_score = 0
        if tokens:
            for tok in tokens:
                if tok == name_low or tok in name_low:
                    match_score += 20
                if kw_list and kw_list[0] == tok:
                    match_score += 18
                elif any(tok == kw or tok in kw for kw in kw_list):
                    match_score += 12
                if tok in summary_low:
                    match_score += 5
            if match_score == 0:
                continue

        readonly_bonus = 100 if tool.read_only else 0
        tier_bonus = (
            30
            if tool.safety_tier == SafetyTier.GREEN
            else 10
            if tool.safety_tier == SafetyTier.YELLOW
            else 0
        )
        total_score = match_score * 10 + readonly_bonus + tier_bonus
        scored.append((-total_score, tool.tier_level, tool.name, tool))

    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in scored[:limit]]


_IS_WIN = sys.platform == "win32"


class _StdioMcpSession(StdioMcpSession):
    """Module-scoped stdio MCP session preserving `cua_mcp` monkeypatch seams."""

    def __init__(
        self,
        command: str,
        args: list[str] | None = None,
        *,
        connect_timeout_s: float = 15.0,
        call_timeout_s: float = 30.0,
    ) -> None:
        super().__init__(
            command=command,
            args=args,
            connect_timeout_s=connect_timeout_s,
            call_timeout_s=call_timeout_s,
            stdio_client_fn=lambda p: stdio_client(p),
            client_session_cls=lambda r, w: ClientSession(r, w),
        )


async def _default_session_factory(driver: str, command: str) -> McpSessionProtocol:
    args = (
        list(build_windows_mcp_server_params(command).args)
        if driver == PRIMARY_DRIVER
        else []
    )
    session = _StdioMcpSession(command=command, args=args)
    await session.connect()
    return session


def _default_get_cursor_pos() -> tuple[int, int]:
    if not _IS_WIN:
        return (0, 0)
    u32 = ctypes.windll.user32
    u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    u32.GetCursorPos.restype = wintypes.BOOL
    pt = wintypes.POINT()
    if not u32.GetCursorPos(ctypes.byref(pt)):
        return (0, 0)
    return (int(pt.x), int(pt.y))


def _default_win32_mouse_click(
    x: int,
    y: int,
    *,
    button: str = "left",
    on_expected_cursor: Callable[[int, int], None] | None = None,
) -> str:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Win32 mouse click is only available on Windows."
        )
    from sushi.body.os_primitives import click_mouse_win32

    return click_mouse_win32(
        int(x), int(y), button=button, on_expected_cursor=on_expected_cursor
    )


def _default_win32_mouse_double_click(
    x: int,
    y: int,
    *,
    speed: str | None = None,
    on_expected_cursor: Callable[[int, int], None] | None = None,
) -> str:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Win32 mouse double-click is only available on Windows."
        )
    from sushi.body.os_primitives import double_click_mouse_win32

    return double_click_mouse_win32(
        int(x), int(y), speed=speed, on_expected_cursor=on_expected_cursor
    )


def _default_win32_mouse_move(
    x: int,
    y: int,
    *,
    speed: str | None = None,
    on_expected_cursor: Callable[[int, int], None] | None = None,
) -> str:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Win32 mouse move is only available on Windows."
        )
    from sushi.body.os_primitives import move_mouse_win32

    return move_mouse_win32(
        int(x), int(y), speed=speed, on_expected_cursor=on_expected_cursor
    )


@dataclass(frozen=True, slots=True)
class CuaCursorProbeResult:
    """Telemetry from probing `cua-driver` synthetic cursor / overlay (`trycua/cua#8031`)."""

    active: bool
    degraded: bool
    reason: str
    delta_px: float = 0.0
    overlay_active: bool = False


@dataclass(frozen=True, slots=True)
class UiaAction:
    """Normalized Tier 2 UIA / synthetic cursor desktop action."""

    tool_name: str
    args: dict[str, Any] = field(default_factory=dict)
    session_id: str = "default"
    source: str = "local"
    summary: str = ""
    prefer_driver: str | None = None


@dataclass(slots=True)
class _ActiveBridge:
    driver: str
    command: str
    session: McpSessionProtocol
    last_used_at: float


class CuaMcpBridge:
    """Lazy-spawned Tier 2 bridge (`windows-mcp` primary, `cua-driver` fallback)."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        safety_gate: SafetyGate,
        which_fn: Callable[[str], str | None] | None = None,
        enum_windows_fn: Callable[[], list[tuple[int, str]]] | None = None,
        force_foreground_fn: Callable[[int], bool] | None = None,
        session_factory: Callable[[str, str], Awaitable[McpSessionProtocol]] | None = None,
        clock: Callable[[], float] | None = None,
        amber_countdown_s: float = DEFAULT_AMBER_COUNTDOWN_S,
        win32_keyboard_fallback: bool = False,
        cursor_pos_fn: Callable[[], tuple[int, int]] | None = None,
        cursor_probe_fn: Callable[[McpSessionProtocol], Awaitable[CuaCursorProbeResult]]
        | None = None,
        win32_mouse_click_fn: Callable[[int, int], str] | None = None,
        auto_probe_cua: bool | None = None,
        windows_mcp_adapter: WindowsMcpAdapter | None = None,
        consent_overlay: ConsentOverlayProtocol | None = None,
        user_control_monitor: UserControlMonitor | None = None,
        observer: Any | None = None,
        execution_mode_fn: Callable[[], str] | None = None,
        resolve_point_fn: Callable[[int, int], dict[str, Any] | None] | None = None,
    ) -> None:
        self._config = config
        self._safety_gate = safety_gate
        self._which = which_fn
        self._enum_windows = enum_windows_fn
        self._force_foreground = force_foreground_fn
        self._session_factory = session_factory or _default_session_factory
        self._clock = clock or time.monotonic
        self._idle_ttl_s = float(config.bridge_idle_ttl_s)
        self._amber_countdown_s = amber_countdown_s
        self._win32_keyboard_fallback = win32_keyboard_fallback
        self._cursor_pos_fn = cursor_pos_fn or _default_get_cursor_pos
        self._cursor_probe_fn = cursor_probe_fn
        self._has_custom_mouse_click = win32_mouse_click_fn is not None
        self._win32_mouse_click_fn = win32_mouse_click_fn or _default_win32_mouse_click
        self._auto_probe_cua = (
            (
                cursor_pos_fn is not None
                or cursor_probe_fn is not None
                or (win32_keyboard_fallback and _IS_WIN)
            )
            if auto_probe_cua is None
            else auto_probe_cua
        )
        self._windows_mcp_adapter = windows_mcp_adapter
        self._consent_overlay = consent_overlay
        self._user_control_monitor = user_control_monitor
        self._observer = observer
        self._execution_mode_fn = execution_mode_fn
        self._resolve_point_fn = resolve_point_fn
        self._cua_cursor_status: CuaCursorProbeResult | None = None
        self._bridges: dict[str, _ActiveBridge] = {}
        self._lock = asyncio.Lock()

    def attach_execution_runtime(
        self,
        *,
        observer: Any | None = None,
        execution_mode_fn: Callable[[], str] | None = None,
        resolve_point_fn: Callable[[int, int], dict[str, Any] | None] | None = None,
    ) -> None:
        """Wire runtime observer and active execution_mode getter into CuaMcpBridge."""
        if observer is not None:
            self._observer = observer
        if execution_mode_fn is not None:
            self._execution_mode_fn = execution_mode_fn
        if resolve_point_fn is not None:
            self._resolve_point_fn = resolve_point_fn

    def has_configured_driver(self) -> bool:
        """Return True when a Windows-MCP, CUA driver, test session, or Win32 fallback is ready."""
        if (
            self._windows_mcp_adapter is not None
            or self._session_factory is not _default_session_factory
        ):
            return True
        if self._win32_keyboard_fallback and _IS_WIN:
            return True
        for drv in (PRIMARY_DRIVER, FALLBACK_DRIVER):
            with contextlib.suppress(Exception):
                if resolve_safe_executable(drv, which_fn=self._which):
                    return True
        return False

    @staticmethod
    def _normalize_driver_action(action: UiaAction) -> tuple[str, dict[str, Any]]:
        tool = action.tool_name.strip().lower()
        args = {
            k: v
            for k, v in action.args.items()
            if k not in {"window_title", "target_window", "hwnd"}
        }
        if tool == "right_click":
            args.setdefault("button", "right")
            return "click", args
        if tool == "type_text":
            return "type", args
        if tool == "press_key":
            if not args.get("keys") and args.get("key") is not None:
                args["keys"] = str(args["key"])
            return "hotkey", args
        return tool, args

    async def resolve_gui_context(
        self, action: UiaAction
    ) -> tuple[GuiControlContext, dict[str, Any]]:
        """Resolve UIA metadata for raw `(x, y)` or window targets before gating execution."""
        args = dict(action.args)
        raw_x = args.get("x")
        raw_y = args.get("y")
        coords: tuple[int, int] | None = None
        if (
            isinstance(raw_x, int)
            and not isinstance(raw_x, bool)
            and isinstance(raw_y, int)
            and not isinstance(raw_y, bool)
        ):
            coords = (raw_x, raw_y)

        pt_meta: dict[str, Any] | None = None
        if coords is not None:
            resolver = self._resolve_point_fn or (
                getattr(self._observer, "resolve_element_at_point", None)
                if self._observer is not None
                else None
            )
            if callable(resolver):
                try:
                    raw_hit = await asyncio.to_thread(resolver, coords[0], coords[1])
                    if isinstance(raw_hit, dict):
                        pt_meta = raw_hit
                except Exception as exc:
                    logger.debug("cua_mcp.resolve_point failed (%s): %s", coords, exc)

        wtitle = str(
            args.get("window_title")
            or args.get("target_window")
            or (pt_meta.get("window_title") if pt_meta else "")
            or ""
        )
        proc = str(
            args.get("process_name") or (pt_meta.get("process_name") if pt_meta else "") or ""
        )
        cname = str(
            args.get("control_name")
            or args.get("label")
            or args.get("target")
            or (pt_meta.get("control_name") if pt_meta else "")
            or ""
        )
        ctype = str(
            args.get("control_type") or (pt_meta.get("control_type") if pt_meta else "") or ""
        )
        aid = str(
            args.get("automation_id") or (pt_meta.get("automation_id") if pt_meta else "") or ""
        )
        is_pw = bool(args.get("is_password", False)) or bool(
            pt_meta and pt_meta.get("is_password")
        )
        payload_text = str(args.get("text") or args.get("value") or "")
        keys = str(args.get("keys") or args.get("key") or "")

        # Smart UIA label grounding when target_id/(x, y) are absent but label is given
        if (
            coords is None
            and args.get("target_id") is None
            and cname
            and self._observer is not None
        ):
            obs_snap = getattr(self._observer, "last_observation", None)
            if obs_snap is None and hasattr(self._observer, "observe"):
                with contextlib.suppress(Exception):
                    obs_snap = await asyncio.to_thread(self._observer.observe)
            if obs_snap is not None:
                from sushi.body.desktop_tools import find_uia_control_by_label

                matched_ctrl = find_uia_control_by_label(obs_snap, cname)
                if matched_ctrl is not None:
                    cx, cy = matched_ctrl.center()
                    coords = (cx, cy)
                    args["target_id"] = matched_ctrl.id
                    args["x"] = cx
                    args["y"] = cy
                    args["bbox_screen"] = list(matched_ctrl.bbox_screen)
                    cname = matched_ctrl.name or cname
                    ctype = ctype or matched_ctrl.control_type
                    aid = aid or matched_ctrl.automation_id
                    is_pw = bool(is_pw or matched_ctrl.is_password)
                    obs_win = getattr(obs_snap, "window", None)
                    if obs_win is not None:
                        wtitle = obs_win.title or wtitle
                        proc = obs_win.process_name or proc

        if wtitle:
            args.setdefault("window_title", wtitle)
        if proc:
            args.setdefault("process_name", proc)
        if cname:
            args.setdefault("control_name", cname)
        if ctype:
            args.setdefault("control_type", ctype)
        if aid:
            args.setdefault("automation_id", aid)
        if is_pw:
            args["is_password"] = True

        ctx = GuiControlContext(
            action_name=action.tool_name.strip().lower(),
            control_name=cname,
            control_type=ctype,
            automation_id=aid,
            is_password=is_pw,
            window_title=wtitle,
            process_name=proc,
            payload_text=payload_text,
            keys=keys,
            session_id=action.session_id,
            coordinates=coords,
        )
        return ctx, args

    @property
    def active_drivers(self) -> tuple[str, ...]:
        """Return currently spawned Tier 2 driver names."""
        return tuple(self._bridges.keys())

    @property
    def cua_cursor_status(self) -> CuaCursorProbeResult | None:
        """Return latest `cua-driver` synthetic cursor / overlay probe telemetry."""
        return self._cua_cursor_status

    @property
    def cua_degraded(self) -> bool:
        """Return True when `cua-driver` synthetic cursor probe detected a silent no-op."""
        return bool(self._cua_cursor_status and self._cua_cursor_status.degraded)

    def discover_tools(
        self,
        query: str = "",
        *,
        limit: int = 8,
        include_mutating: bool = True,
        extra_tools: Sequence[ToolSchema] = (),
    ) -> list[ToolSchema]:
        """Keyword-search deferred tools without spawning MCP subprocesses."""
        return discover_tools(
            query,
            limit=limit,
            include_mutating=include_mutating,
            extra_tools=extra_tools,
        )

    def _assert_interactive_session(self) -> None:
        try:
            windows = list_windows(enum_windows_fn=self._enum_windows)
        except OSPrimitiveError as exc:
            raise BridgeUnavailableError(
                f"Interactive Session 1 desktop check failed: {exc.message}",
                details={"os_error_code": exc.code},
            ) from exc
        if not windows:
            raise BridgeUnavailableError(
                "No visible desktop windows found (possible Session 0 service isolation).",
                details={"window_count": 0},
            )

    def _driver_order(self, prefer_driver: str | None) -> list[str]:
        if prefer_driver == FALLBACK_DRIVER:
            return [FALLBACK_DRIVER, PRIMARY_DRIVER]
        return [PRIMARY_DRIVER, FALLBACK_DRIVER]

    async def _probe_cua_session(self, session: McpSessionProtocol) -> CuaCursorProbeResult:
        if self._cursor_probe_fn is not None:
            try:
                res = self._cursor_probe_fn(session)
                probe_res = await res if inspect.isawaitable(res) else res
            except Exception as exc:
                probe_res = CuaCursorProbeResult(
                    active=False,
                    degraded=True,
                    reason=f"trycua/cua#8031 synthetic cursor probe failed: {exc}",
                    delta_px=0.0,
                    overlay_active=False,
                )
            self._cua_cursor_status = probe_res
            return probe_res

        with (
            self._user_control_monitor.suppress_synthetic_input()
            if self._user_control_monitor is not None
            else contextlib.nullcontext()
        ):
            before = self._cursor_pos_fn()
            try:
                await session.call_tool("move_cursor", {"dx": 1, "dy": 0})
                after = self._cursor_pos_fn()
                delta_px = math.hypot(after[0] - before[0], after[1] - before[1])
                if delta_px >= 1.0:
                    await session.call_tool("move_cursor", {"dx": -1, "dy": 0})
                    probe_res = CuaCursorProbeResult(
                        active=True,
                        degraded=False,
                        reason="Cua synthetic cursor overlay probe verified.",
                        delta_px=delta_px,
                        overlay_active=True,
                    )
                else:
                    probe_res = CuaCursorProbeResult(
                        active=False,
                        degraded=True,
                        reason="trycua/cua#8031 synthetic cursor silent no-op (0 px delta).",
                        delta_px=delta_px,
                        overlay_active=False,
                    )
            except Exception as exc:
                probe_res = CuaCursorProbeResult(
                    active=False,
                    degraded=True,
                    reason=f"trycua/cua#8031 synthetic cursor probe error: {exc}",
                    delta_px=0.0,
                    overlay_active=False,
                )
        self._cua_cursor_status = probe_res
        if probe_res.degraded:
            logger.warning("cua_mcp.cursor_probe_degraded reason=%s", probe_res.reason)
        return probe_res

    async def probe_cua_cursor(self) -> CuaCursorProbeResult:
        """Explicitly spawn (if needed) and probe `cua-driver` synthetic cursor capability."""
        async with self._lock:
            bridge = await self._get_or_spawn(FALLBACK_DRIVER)
            return await self._probe_cua_session(bridge.session)

    async def _get_or_spawn(self, driver: str) -> _ActiveBridge:
        existing = self._bridges.get(driver)
        if existing is not None:
            existing.last_used_at = self._clock()
            return existing

        command = resolve_safe_executable(driver, which_fn=self._which)
        if not command:
            raise BridgeUnavailableError(
                f"Required Tier 2 executable '{driver}' not found on PATH.",
                details={"driver": driver},
            )

        session = await self._session_factory(driver, command)
        active = _ActiveBridge(
            driver=driver,
            command=command,
            session=session,
            last_used_at=self._clock(),
        )
        self._bridges[driver] = active
        logger.info("cua_mcp.spawned driver=%s command=%s", driver, command)
        if driver == FALLBACK_DRIVER and self._auto_probe_cua:
            await self._probe_cua_session(session)
        return active

    async def _evict_bridge(self, driver: str) -> None:
        broken = self._bridges.pop(driver, None)
        if broken is None:
            return
        try:
            await broken.session.close()
        except Exception as exc:
            logger.warning("cua_mcp.evict_close_failed driver=%s err=%s", driver, exc)

    def _ensure_foreground_target(self, action: UiaAction) -> None:
        """Focus target window ONLY when operating in explicit physical drive mode."""
        if self._execution_mode_fn is not None:
            mode_val = str(self._execution_mode_fn() or "background").strip().lower()
            if mode_val != "drive":
                return
        if action.tool_name.strip().lower() not in {
            "click",
            "double_click",
            "right_click",
            "move_mouse",
            "type",
            "type_text",
            "scroll",
            "hotkey",
            "press_key",
        }:
            return
        activator = self._force_foreground or _force_hwnd_foreground
        window_title = str(
            action.args.get("window_title") or action.args.get("target_window") or ""
        ).strip()
        if window_title:
            focus_window_by_title(
                window_title,
                enum_windows_fn=self._enum_windows,
                activate_hwnd_fn=activator,
            )
            return
        raw_hwnd = action.args.get("hwnd")
        if isinstance(raw_hwnd, int) and raw_hwnd > 0:
            activator(raw_hwnd)

    async def _dispatch_to_driver(self, action: UiaAction) -> Any:
        self._assert_interactive_session()
        driver_tool, driver_args = self._normalize_driver_action(action)
        next_cursor: tuple[int, int] | None = None
        if driver_tool in {"click", "double_click", "move_mouse"}:
            raw_cx = driver_args.get("x")
            raw_cy = driver_args.get("y")
            if (
                isinstance(raw_cx, int)
                and not isinstance(raw_cx, bool)
                and isinstance(raw_cy, int)
                and not isinstance(raw_cy, bool)
            ):
                next_cursor = (raw_cx, raw_cy)

        with (
            self._user_control_monitor.suppress_synthetic_input(next_cursor=next_cursor)
            if self._user_control_monitor is not None
            else contextlib.nullcontext()
        ):
            self._ensure_foreground_target(action)
            errors: dict[str, str] = {}
            async with self._lock:
                for driver in self._driver_order(action.prefer_driver):
                    if driver == PRIMARY_DRIVER:
                        WindowsMcpAdapter.assert_tool_allowed(driver_tool)
                    if (
                        driver == FALLBACK_DRIVER
                        and self.cua_degraded
                        and self._win32_keyboard_fallback
                        and driver_tool in {"click", "hotkey", "type"}
                    ):
                        break
                    try:
                        if driver == PRIMARY_DRIVER and self._windows_mcp_adapter is not None:
                            return await self._windows_mcp_adapter.call_tool(
                                driver_tool, driver_args
                            )
                        bridge = await self._get_or_spawn(driver)
                        if (
                            driver == FALLBACK_DRIVER
                            and self.cua_degraded
                            and self._win32_keyboard_fallback
                            and driver_tool in {"click", "hotkey", "type"}
                        ):
                            break
                        result = await bridge.session.call_tool(driver_tool, driver_args)
                        bridge.last_used_at = self._clock()
                        return result
                    except (
                        BridgeUnavailableError,
                        TimeoutError,
                        OSError,
                        EOFError,
                        ConnectionError,
                    ) as exc:
                        await self._evict_bridge(driver)
                        errors[driver] = str(exc)
                    except Exception as exc:
                        logger.warning(
                            "cua_mcp.driver_call_failed driver=%s tool=%s err=%s",
                            driver,
                            action.tool_name,
                            exc,
                        )
                        if type(exc).__name__ in {"BrokenResourceError", "ClosedResourceError"}:
                            await self._evict_bridge(driver)
                        errors[driver] = str(exc)

            if (
                self._win32_keyboard_fallback
                and driver_tool in {"click", "double_click", "move_mouse", "hotkey", "type"}
            ):
                on_expected = (
                    self._user_control_monitor.set_expected_cursor
                    if self._user_control_monitor is not None
                    else None
                )
                if driver_tool in {"click", "double_click", "move_mouse"}:
                    raw_x = driver_args.get("x")
                    raw_y = driver_args.get("y")
                    if (
                        isinstance(raw_x, int)
                        and not isinstance(raw_x, bool)
                        and isinstance(raw_y, int)
                        and not isinstance(raw_y, bool)
                    ):
                        raw_speed = driver_args.get("speed")
                        speed_arg = (
                            str(raw_speed)
                            if isinstance(raw_speed, str) and raw_speed.strip()
                            else None
                        )
                        button_arg = str(driver_args.get("button") or "left")
                        if driver_tool == "move_mouse":
                            msg = await asyncio.to_thread(
                                _default_win32_mouse_move,
                                raw_x,
                                raw_y,
                                speed=speed_arg,
                                on_expected_cursor=on_expected,
                            )
                        elif driver_tool == "double_click":
                            msg = await asyncio.to_thread(
                                _default_win32_mouse_double_click,
                                raw_x,
                                raw_y,
                                speed=speed_arg,
                                on_expected_cursor=on_expected,
                            )
                        elif not self._has_custom_mouse_click:
                            msg = await asyncio.to_thread(
                                _default_win32_mouse_click,
                                raw_x,
                                raw_y,
                                button=button_arg,
                                on_expected_cursor=on_expected,
                            )
                        else:
                            msg = await asyncio.to_thread(self._win32_mouse_click_fn, raw_x, raw_y)
                        return {
                            "driver": "win32-sendinput",
                            "tool": action.tool_name,
                            "content": [msg],
                            "ok": True,
                        }
                    raise BridgeUnavailableError(
                        f"Invalid Win32 fallback {action.tool_name} coordinates; "
                        "expected non-bool integers.",
                        details={"args": driver_args},
                    )
                if driver_tool == "hotkey":
                    keys = str(driver_args.get("keys") or "")
                    msg = await asyncio.to_thread(send_win32_hotkey, keys)
                    return {
                        "driver": "win32-sendinput",
                        "tool": "hotkey",
                        "content": [msg],
                        "ok": True,
                    }
                if driver_tool == "type":
                    text = str(driver_args.get("text") or "")
                    msg = await asyncio.to_thread(send_win32_text, text)
                    return {
                        "driver": "win32-sendinput",
                        "tool": "type",
                        "content": [msg],
                        "ok": True,
                    }

        raise BridgeUnavailableError(
            f"All Tier 2 drivers failed for '{action.tool_name}' "
            f"({PRIMARY_DRIVER}, {FALLBACK_DRIVER}).",
            details={"tool": action.tool_name, "driver_errors": errors},
        )

    async def execute(
        self,
        action: UiaAction,
        *,
        abort_event: asyncio.Event | None = None,
        ttl_seconds: float = DEFAULT_DESKTOP_APPROVAL_TTL_S,
    ) -> ExecutionResult:
        """Route a Tier 2 action through UIA resolution, execution mode, and `SafetyGate`."""
        if self._execution_mode_fn is not None and action.tool_name != "get_desktop_state":
            mode_val = str(self._execution_mode_fn() or "background").strip().lower()
            if mode_val in {"dry_run", "guide"}:
                return ExecutionResult(
                    ok=True,
                    tier_level=2,
                    safety_tier=SafetyTier.YELLOW,
                    output={
                        "driver": mode_val,
                        "planned": True,
                        "tool": action.tool_name,
                        "args": dict(action.args),
                    },
                )

        gui_ctx, enriched_args = await self.resolve_gui_context(action)
        eff_action = replace(action, args=enriched_args)
        if (
            action.tool_name != "get_desktop_state"
            and self._safety_gate.classify_gui_action(gui_ctx).is_irreversible
        ):
            return await self._safety_gate.gate_gui_action(
                gui_ctx,
                lambda: self._dispatch_to_driver(eff_action),
                mode=str(self._execution_mode_fn() if self._execution_mode_fn else "drive"),
                timeout_s=ttl_seconds,
            )

        req = ExecutionRequest(
            tool_name=action.tool_name,
            tier_level=2,
            args=enriched_args,
            session_id=action.session_id,
            source=action.source,
            summary=action.summary or f"{action.tool_name.replace('_', ' ').capitalize()}",
        )
        return await self._safety_gate.gate_and_execute(
            req,
            lambda: self._dispatch_to_driver(eff_action),
            countdown_s=self._amber_countdown_s,
            abort_event=abort_event,
            ttl_seconds=ttl_seconds,
            consent_overlay=self._consent_overlay,
            user_control_monitor=self._user_control_monitor,
        )

    async def get_desktop_state(self, *, session_id: str = "default") -> ExecutionResult:
        """Read-only Tier 2 desktop UIA state snapshot (Green)."""
        return await self.execute(UiaAction(tool_name="get_desktop_state", session_id=session_id))

    async def click(
        self,
        *,
        label: str = "",
        x: int | None = None,
        y: int | None = None,
        window_title: str = "",
        session_id: str = "default",
        abort_event: asyncio.Event | None = None,
    ) -> ExecutionResult:
        """Click a desktop UI element or coordinate (Yellow, or Red if destructive label)."""
        args: dict[str, Any] = {}
        if label:
            args["label"] = label
        if x is not None:
            args["x"] = x
        if y is not None:
            args["y"] = y
        if window_title:
            args["window_title"] = window_title
        return await self.execute(
            UiaAction(tool_name="click", args=args, session_id=session_id),
            abort_event=abort_event,
        )

    async def type_text(
        self,
        text: str,
        *,
        target: str = "",
        window_title: str = "",
        session_id: str = "default",
        abort_event: asyncio.Event | None = None,
    ) -> ExecutionResult:
        """Type text into a desktop control (Yellow, or Red if terminal/destructive)."""
        args: dict[str, Any] = {"text": text}
        if target:
            args["target"] = target
        if window_title:
            args["window_title"] = window_title
        return await self.execute(
            UiaAction(tool_name="type", args=args, session_id=session_id),
            abort_event=abort_event,
        )

    async def scroll(
        self,
        *,
        direction: str = "down",
        amount: int = 3,
        window_title: str = "",
        session_id: str = "default",
    ) -> ExecutionResult:
        """Scroll the active desktop control (Yellow)."""
        args: dict[str, Any] = {"direction": direction, "amount": amount}
        if window_title:
            args["window_title"] = window_title
        return await self.execute(
            UiaAction(
                tool_name="scroll",
                args=args,
                session_id=session_id,
            )
        )

    async def hotkey(
        self,
        keys: str,
        *,
        window_title: str = "",
        session_id: str = "default",
        abort_event: asyncio.Event | None = None,
    ) -> ExecutionResult:
        """Send a desktop hotkey combination (Yellow, or Red if destructive)."""
        args: dict[str, Any] = {"keys": keys}
        if window_title:
            args["window_title"] = window_title
        return await self.execute(
            UiaAction(tool_name="hotkey", args=args, session_id=session_id),
            abort_event=abort_event,
        )

    async def reap_idle(self, *, force: bool = False) -> int:
        """Close bridges idle >= `SUSHI_BRIDGE_IDLE_TTL_S` (or all if `force=True`)."""
        async with self._lock:
            now = self._clock()
            to_reap = [
                driver
                for driver, bridge in self._bridges.items()
                if force or (now - bridge.last_used_at) >= self._idle_ttl_s
            ]
            reaped = 0
            for driver in to_reap:
                bridge = self._bridges.pop(driver)
                try:
                    await bridge.session.close()
                except Exception as exc:
                    logger.warning("cua_mcp.close_failed driver=%s err=%s", driver, exc)
                else:
                    logger.info("cua_mcp.reaped driver=%s force=%s", driver, force)
                reaped += 1
            if self._windows_mcp_adapter is not None:
                reaped += await self._windows_mcp_adapter.reap_idle(force=force)
            return reaped


async def reap_idle(bridge: CuaMcpBridge, *, force: bool = False) -> int:
    """Module-level helper to reap idle Tier 2 bridge subprocesses."""
    return await bridge.reap_idle(force=force)
