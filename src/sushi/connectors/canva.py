"""Scoped Canva MCP adapter registered lazily in McpHub (0 MB when unconfigured)."""

from __future__ import annotations

from collections.abc import Sequence

from sushi.body.safety import SafetyTier
from sushi.core.config import SushiConfig
from sushi.mcp.hub import McpHub
from sushi.mcp.registry import McpServerSpec, McpToolDescriptor, validate_mcp_server_url

DEFAULT_CANVA_TOOLS: tuple[McpToolDescriptor, ...] = (
    McpToolDescriptor(
        server_name="canva",
        tool_name="search_designs",
        description="Search Canva designs by title or keyword.",
        input_schema={"type": "object", "properties": {"query": {"type": "string"}}},
        keywords=("canva", "design", "search", "template"),
        read_only=True,
        safety_tier=SafetyTier.GREEN,
    ),
    McpToolDescriptor(
        server_name="canva",
        tool_name="get_design",
        description="Read metadata and pages of a Canva design.",
        input_schema={"type": "object", "properties": {"design_id": {"type": "string"}}},
        keywords=("canva", "design", "read", "metadata"),
        read_only=True,
        safety_tier=SafetyTier.GREEN,
    ),
)


def register_canva_connector(
    hub: McpHub,
    config: SushiConfig,
    *,
    headers: dict[str, str] | None = None,
    initial_tools: Sequence[McpToolDescriptor] = DEFAULT_CANVA_TOOLS,
) -> bool:
    """Register Canva HTTP MCP server on `hub` when `CANVA_MCP_URL` is configured."""
    url = config.canva_mcp_url.strip()
    if not url:
        return False
    safe_url = validate_mcp_server_url(url)
    spec = McpServerSpec(
        name="canva",
        transport="http",
        url=safe_url,
        headers=dict(headers or {}),
        read_only_default=True,
        enabled=True,
        idle_ttl_s=float(config.bridge_idle_ttl_s),
    )
    hub.register_server(spec, initial_tools=initial_tools)
    return True
