"""Thin FastMCP (`MCPServer`) wrapper exposing `os_primitives.py` behind SafetyGate."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import psutil
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from sushi.body import os_primitives as os_primitives
from sushi.body.path_jail import PathJailViolation, resolve_jailed_relative_path
from sushi.body.safety import ExecutionRequest, SafetyError, SafetyGate, SafetyTier
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.redaction import collect_configured_secrets

logger = logging.getLogger(__name__)


def create_os_mcp_server(
    config: SushiConfig,
    *,
    safety_gate: SafetyGate | None = None,
    workspace_dir: Path | None = None,
) -> MCPServer:
    """Build `sushi-os-mcp` `MCPServer` delegating 100% to `os_primitives.py` + `SafetyGate`."""
    ws_root = (workspace_dir or (Path(config.data_dir) / "workspace")).resolve()
    ws_root.mkdir(parents=True, exist_ok=True)

    active_gate = safety_gate
    if active_gate is None:
        mem = MemoryStore(
            data_dir=config.data_dir,
            config_dir=config.config_dir,
            secrets=collect_configured_secrets(config),
        )
        active_gate = SafetyGate(mem, default_ttl_seconds=config.approval_ttl_s)

    async def _run_gated(
        request: ExecutionRequest,
        executor: Callable[[], Awaitable[Any] | Any],
        *,
        min_tier: SafetyTier | None = None,
    ) -> Any:
        try:
            res = await active_gate.gate_and_execute(request, executor, min_tier=min_tier)
            return res.output
        except (SafetyError, PathJailViolation, os_primitives.OSPrimitiveError) as exc:
            raise ToolError(str(exc)) from exc

    server = MCPServer(
        name="sushi-os-mcp",
        instructions=(
            "Workspace-jailed Windows OS primitives for Project Sushi. "
            "All mutating and destructive actions are gated by SafetyGate."
        ),
    )

    @server.tool(
        name="os_list_windows",
        description="List visible desktop window titles.",
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False),
    )
    async def os_list_windows() -> list[str]:
        out = await _run_gated(
            ExecutionRequest(tool_name="list_windows", tier_level=0, source="sushi-os-mcp"),
            os_primitives.list_windows,
        )
        return list(out or [])

    @server.tool(
        name="os_focus_window",
        description="Focus a visible window matching title_query (Yellow/Amber gated).",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False),
    )
    async def os_focus_window(title_query: str) -> str:
        out = await _run_gated(
            ExecutionRequest(
                tool_name="focus_window",
                tier_level=0,
                args={"title_query": title_query},
                source="sushi-os-mcp",
                summary=f"Focus window '{title_query}'",
            ),
            lambda: os_primitives.focus_window_by_title(title_query),
        )
        return str(out or "")

    @server.tool(
        name="os_get_volume",
        description="Read current system master volume percentage (0-100).",
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False),
    )
    async def os_get_volume() -> int:
        out = await _run_gated(
            ExecutionRequest(tool_name="get_volume", tier_level=0, source="sushi-os-mcp"),
            os_primitives.get_master_volume,
        )
        return int(out or 0)

    @server.tool(
        name="os_set_volume",
        description="Set system master volume percentage 0-100 (Yellow/Amber gated).",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False),
    )
    async def os_set_volume(level: int) -> int:
        out = await _run_gated(
            ExecutionRequest(
                tool_name="set_volume",
                tier_level=0,
                args={"level": level},
                source="sushi-os-mcp",
                summary=f"Set volume to {level}%",
            ),
            lambda: os_primitives.set_master_volume(level),
        )
        return int(out or 0)

    @server.tool(
        name="os_set_mute",
        description="Mute or unmute system master audio (Yellow/Amber gated).",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False),
    )
    async def os_set_mute(muted: bool) -> bool:
        out = await _run_gated(
            ExecutionRequest(
                tool_name="mute" if muted else "unmute",
                tier_level=0,
                args={"muted": muted},
                source="sushi-os-mcp",
                summary="Mute audio" if muted else "Unmute audio",
            ),
            lambda: os_primitives.set_mute(muted),
        )
        return bool(out)

    @server.tool(
        name="os_read_clipboard",
        description="Read UTF-16 text from the clipboard (bounded).",
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False),
    )
    async def os_read_clipboard(max_chars: int = 4000) -> str:
        bounded = max(1, min(int(max_chars), 16_000))
        out = await _run_gated(
            ExecutionRequest(tool_name="read_clipboard", tier_level=0, source="sushi-os-mcp"),
            lambda: os_primitives.read_clipboard(max_chars=bounded),
        )
        return str(out or "")

    @server.tool(
        name="os_write_clipboard",
        description="Write text to the system clipboard (Yellow/Amber gated).",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False),
    )
    async def os_write_clipboard(text: str) -> str:
        await _run_gated(
            ExecutionRequest(
                tool_name="write_clipboard",
                tier_level=0,
                args={"length": len(text)},
                source="sushi-os-mcp",
                summary=f"Write {len(text)} chars to clipboard",
            ),
            lambda: os_primitives.write_clipboard(text),
        )
        return f"Copied {len(text)} characters."

    @server.tool(
        name="os_list_workspace",
        description="List files and directories inside the jailed workspace.",
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False),
    )
    async def os_list_workspace(relative_path: str = ".") -> list[str]:
        def _list() -> list[str]:
            if relative_path.strip() in {"", "."}:
                target = ws_root
            else:
                _root, target, _parts = resolve_jailed_relative_path(ws_root, relative_path)
            if not target.is_dir():
                return []
            return sorted(p.name for p in target.iterdir())

        out = await _run_gated(
            ExecutionRequest(
                tool_name="list_workspace",
                tier_level=0,
                args={"path": relative_path},
                source="sushi-os-mcp",
            ),
            _list,
        )
        return list(out or [])

    @server.tool(
        name="os_read_workspace_file",
        description="Read a UTF-8 file inside the jailed workspace (max 64 KiB).",
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False),
    )
    async def os_read_workspace_file(relative_path: str) -> str:
        def _read() -> str:
            _root, target, _parts = resolve_jailed_relative_path(ws_root, relative_path)
            raw = str(target.read_text(encoding="utf-8", errors="replace"))
            return raw[:65_536]

        out = await _run_gated(
            ExecutionRequest(
                tool_name="read_workspace_file",
                tier_level=0,
                args={"path": relative_path},
                source="sushi-os-mcp",
            ),
            _read,
        )
        return str(out or "")

    @server.tool(
        name="os_create_workspace_item",
        description="Create a non-overwriting file or folder in the jailed workspace (Yellow).",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False),
    )
    async def os_create_workspace_item(
        relative_path: str, kind: str = "file", content: str = ""
    ) -> str:
        out = await _run_gated(
            ExecutionRequest(
                tool_name="create_workspace_item",
                tier_level=0,
                args={"path": relative_path, "kind": kind},
                source="sushi-os-mcp",
                summary=f"Create {kind} '{relative_path}' in workspace",
            ),
            lambda: os_primitives.create_workspace_item(
                relative_path, workspace_dir=ws_root, kind=kind, content=content
            ),
        )
        return str(out or "")

    @server.tool(
        name="os_delete_workspace_item",
        description="Delete a file inside the jailed workspace (Red-tier approval required).",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True),
    )
    async def os_delete_workspace_item(relative_path: str) -> str:
        out = await _run_gated(
            ExecutionRequest(
                tool_name="delete_file",
                tier_level=0,
                args={"path": relative_path},
                source="sushi-os-mcp",
                summary=f"Delete workspace file '{relative_path}'",
            ),
            lambda: os_primitives.delete_workspace_item(relative_path, workspace_dir=ws_root),
            min_tier=SafetyTier.RED,
        )
        return str(out or "")

    @server.tool(
        name="os_launch_app",
        description="Launch a desktop application (Yellow for allowlisted, Red otherwise).",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False),
    )
    async def os_launch_app(app_name: str) -> str:
        out = await _run_gated(
            ExecutionRequest(
                tool_name="launch_app",
                tier_level=0,
                args={"app": app_name},
                source="sushi-os-mcp",
                summary=f"Launch application '{app_name}'",
            ),
            lambda: os_primitives.launch_allowlisted_app(app_name),
        )
        return str(out or "")

    @server.tool(
        name="os_system_status",
        description="Read OS environment tag, CPU%, and RAM%.",
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False),
    )
    async def os_system_status() -> dict[str, Any]:
        def _status() -> dict[str, Any]:
            vm = psutil.virtual_memory()
            return {
                "os": os_primitives.get_system_environment_tag(),
                "cpu_percent": float(psutil.cpu_percent(interval=None)),
                "ram_percent": float(vm.percent),
                "ram_free_mb": round(vm.available / (1024 * 1024), 1),
            }

        out = await _run_gated(
            ExecutionRequest(tool_name="system_status", tier_level=0, source="sushi-os-mcp"),
            _status,
        )
        return dict(out or {})

    return server


async def run_os_mcp_stdio(
    config: SushiConfig,
    *,
    workspace_dir: Path | None = None,
) -> int:
    """Run `sushi-os-mcp` over stdio transport."""
    mem = MemoryStore(
        data_dir=config.data_dir,
        config_dir=config.config_dir,
        secrets=collect_configured_secrets(config),
    )
    gate = SafetyGate(mem, default_ttl_seconds=config.approval_ttl_s)
    try:
        server = create_os_mcp_server(config, safety_gate=gate, workspace_dir=workspace_dir)
        await server.run_stdio_async()
        return 0
    finally:
        gate.close()
        mem.close()
