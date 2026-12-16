"""CLI runner and ASGI/stdio server wiring for Stage 18 `sushi mcp`."""

from __future__ import annotations

import logging
import sys
from collections.abc import Sequence
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from sushi.body.executor import ActionExecutor
from sushi.body.modes import ExecutionMode
from sushi.brain.decision import DecisionBrain
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.outbound_log import OutboundPayloadLog
from sushi.core.redaction import collect_configured_secrets
from sushi.mcp_server.security import (
    McpSecurityMiddleware,
    resolve_or_create_mcp_token,
    validate_bind_host,
)
from sushi.mcp_server.tools import (
    SushiMcpRuntime,
    WindowListFn,
    register_sushi_mcp_tools_and_resources,
)
from sushi.safety.gate import SafetyGate
from sushi.ui.guide_hud import GuideHud
from sushi.vision.observer import DesktopObserver

logger = logging.getLogger(__name__)


def create_sushi_mcp_server(
    config: SushiConfig,
    *,
    memory: MemoryStore | None = None,
    safety_gate: SafetyGate | None = None,
    observer: DesktopObserver | None = None,
    executor: ActionExecutor | None = None,
    decision: DecisionBrain | None = None,
    guide_hud: GuideHud | None = None,
    outbound_log: OutboundPayloadLog | None = None,
    allow_drive: bool | None = None,
    headless: bool = False,
    window_list_fn: WindowListFn | None = None,
) -> tuple[MCPServer, SushiMcpRuntime]:
    """Build the Stage 18 `sushi-desktop-mcp` `MCPServer` and bound `SushiMcpRuntime`."""
    owned_closers: list[Any] = []
    if memory is None:
        eff_mem = MemoryStore(
            data_dir=config.data_dir,
            config_dir=config.config_dir,
            secrets=collect_configured_secrets(config),
        )
        owned_closers.append(eff_mem.close)
    else:
        eff_mem = memory

    if safety_gate is None:
        eff_gate = SafetyGate(eff_mem, default_ttl_seconds=config.approval_ttl_s)
        owned_closers.append(eff_gate.close)
    else:
        eff_gate = safety_gate

    eff_observer = observer or DesktopObserver(exclude_apps=config.exclude_apps)
    eff_observer.set_exclude_apps(config.exclude_apps)

    if guide_hud is None:
        eff_hud = GuideHud(headless=headless)
        owned_closers.append(eff_hud.shutdown)
    else:
        eff_hud = guide_hud

    eff_executor = executor or ActionExecutor(
        safety_gate=eff_gate,
        observer=eff_observer,
        guide_hud=eff_hud,
        default_mode=ExecutionMode.BACKGROUND,
    )
    eff_decision = decision or DecisionBrain(safety_gate=eff_gate)
    eff_outbound = outbound_log or OutboundPayloadLog(
        secrets=collect_configured_secrets(config)
    )
    eff_allow_drive = config.mcp_allow_drive if allow_drive is None else bool(allow_drive)

    runtime = SushiMcpRuntime(
        config=config,
        memory=eff_mem,
        safety_gate=eff_gate,
        observer=eff_observer,
        executor=eff_executor,
        decision=eff_decision,
        guide_hud=eff_hud,
        outbound_log=eff_outbound,
        mode=eff_executor.mode,
        allow_drive=eff_allow_drive,
        window_list_fn=window_list_fn,
        _owned_closers=owned_closers,
    )

    server = MCPServer(
        name="sushi-desktop-mcp",
        instructions=(
            "Project Sushi Desktop Control MCP Server. All observations and actions route "
            "through DesktopObserver, Private Mode, SafetyGate, and Rust input_guard."
        ),
    )
    register_sushi_mcp_tools_and_resources(server, runtime)
    return server, runtime


def create_mcp_http_app(
    server: MCPServer,
    *,
    bearer_token: str,
    bind_host: str = "127.0.0.1",
    allow_non_loopback: bool = False,
    allowed_origins: Sequence[str] = (),
    streamable_http_path: str = "/mcp",
) -> McpSecurityMiddleware:
    """Wrap `MCPServer.streamable_http_app` with strict Bearer + Origin/Host enforcement."""
    validate_bind_host(bind_host, allow_non_loopback=allow_non_loopback)
    if allow_non_loopback:
        sec_settings = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    else:
        sec_settings = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[
                "127.0.0.1:*",
                "localhost:*",
                "[::1]:*",
                "testserver",
                "testserver:*",
            ],
            allowed_origins=[
                "http://127.0.0.1:*",
                "http://localhost:*",
                "http://[::1]:*",
                "https://127.0.0.1:*",
                "https://localhost:*",
                *allowed_origins,
            ],
        )
    starlette_app = server.streamable_http_app(
        streamable_http_path=streamable_http_path,
        transport_security=sec_settings,
        host=bind_host,
    )
    return McpSecurityMiddleware(
        starlette_app,
        bearer_token=bearer_token,
        bind_host=bind_host,
        allow_non_loopback=allow_non_loopback,
        allowed_origins=allowed_origins,
    )


async def run_mcp_cli(
    config: SushiConfig,
    *,
    transport: str = "stdio",
    host: str = "127.0.0.1",
    port: int = 8766,
    allow_non_loopback: bool = False,
    allow_drive: bool | None = None,
    headless: bool = False,
) -> int:
    """Entry point invoked by `uv run sushi mcp`."""
    norm_transport = transport.strip().lower()
    if norm_transport not in {"stdio", "http"}:
        raise ValueError(f"Unsupported MCP transport '{transport}'. Expected 'stdio' or 'http'.")

    if norm_transport == "http":
        validate_bind_host(host, allow_non_loopback=allow_non_loopback)

    server, runtime = create_sushi_mcp_server(
        config,
        allow_drive=allow_drive,
        headless=headless,
    )
    try:
        if norm_transport == "stdio":
            await server.run_stdio_async()
            return 0

        import uvicorn

        token, token_source = resolve_or_create_mcp_token(
            data_dir=config.data_dir,
            configured_token=config.mcp_token,
        )
        app = create_mcp_http_app(
            server,
            bearer_token=token,
            bind_host=host,
            allow_non_loopback=allow_non_loopback,
        )
        print(
            f"sushi mcp listening on http://{host}:{port}/mcp "
            f"(auth=Bearer:{token_source}, allow_drive={runtime.allow_drive})",
            file=sys.stderr,
        )
        uv_cfg = uvicorn.Config(
            app,
            host=host,
            port=int(port),
            log_level=config.log_level.lower(),
        )
        uv_server = uvicorn.Server(uv_cfg)
        await uv_server.serve()
        return 0
    finally:
        runtime.close()


__all__ = [
    "create_mcp_http_app",
    "create_sushi_mcp_server",
    "run_mcp_cli",
]
