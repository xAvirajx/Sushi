"""Unified Cua Driver + Windows-MCP Tier 2 adapter routed through SafetyGate."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from mcp import ClientSession, StdioServerParameters, stdio_client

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
from sushi.core.config import SushiConfig
from sushi.core.redaction import scrub_child_env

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


class BridgeUnavailableError(RuntimeError):
    """Raised when Tier 2 UIA/Cua drivers cannot run (missing binary or Session 0)."""

    error_code = "BRIDGE_UNAVAILABLE"

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        self.message = message
        self.details = details or {}
        super().__init__(f"[{self.error_code}] {message}")


class McpSessionProtocol(Protocol):
    """Minimal async MCP session interface for stdio and mock test transports."""

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any: ...

    async def close(self) -> None: ...


class _StdioMcpSession:
    """Managed `mcp.ClientSession` over `stdio_client` inside a dedicated owner task."""

    def __init__(
        self,
        command: str,
        args: list[str] | None = None,
        *,
        connect_timeout_s: float = 15.0,
        call_timeout_s: float = 30.0,
    ) -> None:
        self._params = StdioServerParameters(
            command=command,
            args=args or [],
            env=scrub_child_env(),
        )
        self._connect_timeout_s = connect_timeout_s
        self._call_timeout_s = call_timeout_s
        self._session: ClientSession | None = None
        self._runner_task: asyncio.Task[None] | None = None
        self._ready_event: asyncio.Event | None = None
        self._close_event: asyncio.Event | None = None
        self._start_error: BaseException | None = None

    async def _run_owner(self) -> None:
        assert self._ready_event is not None and self._close_event is not None
        try:
            async with (
                stdio_client(self._params) as (read_stream, write_stream),
                ClientSession(read_stream, write_stream) as session,
            ):
                await session.initialize()
                self._session = session
                self._ready_event.set()
                await self._close_event.wait()
        except BaseException as exc:
            self._start_error = exc
            self._ready_event.set()
        finally:
            self._session = None

    async def connect(self) -> None:
        if self._runner_task is not None and not self._runner_task.done():
            return
        self._start_error = None
        self._ready_event = asyncio.Event()
        self._close_event = asyncio.Event()
        self._runner_task = asyncio.create_task(self._run_owner())
        try:
            await asyncio.wait_for(self._ready_event.wait(), timeout=self._connect_timeout_s)
        except Exception as exc:
            await self.close()
            raise BridgeUnavailableError(
                f"Failed to initialize MCP stdio bridge '{self._params.command}': {exc}",
                details={"command": self._params.command},
            ) from exc

        if self._start_error is not None or self._session is None:
            err = self._start_error or RuntimeError("MCP owner task exited during initialization")
            await self.close()
            raise BridgeUnavailableError(
                f"Failed to initialize MCP stdio bridge '{self._params.command}': {err}",
                details={"command": self._params.command},
            ) from err

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        if self._session is None:
            raise BridgeUnavailableError(
                "MCP session is not connected.",
                details={"command": self._params.command, "tool": name},
            )
        result = await asyncio.wait_for(
            self._session.call_tool(name, arguments or {}),
            timeout=self._call_timeout_s,
        )
        if getattr(result, "isError", False):
            raise RuntimeError(f"MCP tool '{name}' returned error: {result.content}")
        content = [
            getattr(item, "text", str(item)) for item in getattr(result, "content", [])
        ]
        return {"driver": self._params.command, "tool": name, "content": content}

    async def close(self) -> None:
        if self._close_event is not None:
            self._close_event.set()
        task = self._runner_task
        self._runner_task = None
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(task, timeout=5.0)
            except TimeoutError:
                task.cancel()
                with contextlib.suppress(BaseException):
                    await task
            except Exception as exc:
                logger.warning(
                    "cua_mcp.owner_task_close_failed cmd=%s err=%s",
                    self._params.command,
                    exc,
                )
        self._session = None


async def _default_session_factory(_driver: str, command: str) -> McpSessionProtocol:
    session = _StdioMcpSession(command=command)
    await session.connect()
    return session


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
        self._bridges: dict[str, _ActiveBridge] = {}
        self._lock = asyncio.Lock()

    @property
    def active_drivers(self) -> tuple[str, ...]:
        """Return currently spawned Tier 2 driver names."""
        return tuple(self._bridges.keys())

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
        """Focus requested target window/HWND before sending Tier 2 GUI input."""
        if action.tool_name not in {"click", "type", "scroll", "hotkey"}:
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
        self._ensure_foreground_target(action)
        driver_args = {
            k: v
            for k, v in action.args.items()
            if k not in {"window_title", "target_window", "hwnd"}
        }
        errors: dict[str, str] = {}
        async with self._lock:
            for driver in self._driver_order(action.prefer_driver):
                try:
                    bridge = await self._get_or_spawn(driver)
                    result = await bridge.session.call_tool(action.tool_name, driver_args)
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

        if self._win32_keyboard_fallback and action.tool_name in {"hotkey", "type"}:
            if action.tool_name == "hotkey":
                keys = str(driver_args.get("keys") or "")
                msg = await asyncio.to_thread(send_win32_hotkey, keys)
                return {"driver": "win32-sendinput", "tool": "hotkey", "content": [msg], "ok": True}
            text = str(driver_args.get("text") or "")
            msg = await asyncio.to_thread(send_win32_text, text)
            return {"driver": "win32-sendinput", "tool": "type", "content": [msg], "ok": True}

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
        """Route a Tier 2 UIA/Cua action through `SafetyGate` and execute lazily."""
        req = ExecutionRequest(
            tool_name=action.tool_name,
            tier_level=2,
            args=dict(action.args),
            session_id=action.session_id,
            source=action.source,
            summary=action.summary or f"Tier 2 UIA: {action.tool_name}",
        )
        return await self._safety_gate.gate_and_execute(
            req,
            lambda: self._dispatch_to_driver(action),
            countdown_s=self._amber_countdown_s,
            abort_event=abort_event,
            ttl_seconds=ttl_seconds,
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
            return reaped


async def reap_idle(bridge: CuaMcpBridge, *, force: bool = False) -> int:
    """Module-level helper to reap idle Tier 2 bridge subprocesses."""
    return await bridge.reap_idle(force=force)
