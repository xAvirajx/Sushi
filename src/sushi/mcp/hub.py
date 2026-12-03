"""Lazy General MCP Client Hub with idle reaping, SafetyGate, and untrusted wrapping."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from mcp import ClientSession

from sushi.body.safety import ExecutionRequest, SafetyGate, SafetyTier, normalize_action_tokens
from sushi.body.watchdog import kill_proc_tree
from sushi.body.windows_mcp import StdioMcpSession
from sushi.core.config import SushiConfig
from sushi.core.redaction import redact_secrets, scrub_child_env
from sushi.mcp.registry import (
    DEFAULT_MAX_SCHEMA_TOKENS,
    McpConfigError,
    McpServerSpec,
    McpToolDescriptor,
    McpToolRegistry,
    is_allowed_mcp_env_key,
    load_mcp_registry_file,
    verify_mcp_url_runtime,
)
from sushi.verification.evidence import (
    sanitize_untrusted_text,
    sanitize_untrusted_value,
    wrap_untrusted_block,
)

logger = logging.getLogger(__name__)

_READONLY_TOOL_PREFIXES = frozenset(
    {
        "get",
        "list",
        "search",
        "read",
        "fetch",
        "query",
        "inspect",
        "view",
        "describe",
        "find",
        "count",
        "check",
    }
)
_MUTATING_TOOL_RE = re.compile(
    r"\b(?:create|update|edit|write|draft|label|tag|modify|set|add|append|upload)\b",
    re.IGNORECASE,
)
_RED_TOOL_RE = re.compile(
    r"\b(?:delete|remove|erase|rm|send|post|publish|pay|purchase|checkout|"
    r"exec|execute|shell|powershell|cmd|bash|run_command|merge|push|credential|secret|"
    r"purge|destroy|drop)\b",
    re.IGNORECASE,
)


def _tokenized_tool_text(tool_name: str) -> str:
    return normalize_action_tokens(tool_name.strip()).lower()


def _descriptor_from_mcp_item(spec: McpServerSpec, item: Any) -> McpToolDescriptor:
    name = sanitize_untrusted_text(str(getattr(item, "name", "")))
    desc = sanitize_untrusted_text(str(getattr(item, "description", "") or ""))
    raw_schema = getattr(item, "inputSchema", None) or getattr(item, "input_schema", None) or {}
    safe_schema = (
        sanitize_untrusted_value(dict(raw_schema)) if isinstance(raw_schema, dict) else {}
    )
    ann = getattr(item, "annotations", None)
    ro_hint = getattr(ann, "readOnlyHint", None) if ann is not None else None
    destr_hint = getattr(ann, "destructiveHint", None) if ann is not None else None
    tokenized = _tokenized_tool_text(name)

    if destr_hint or _RED_TOOL_RE.search(tokenized):
        read_only = False
        tier = SafetyTier.RED
    elif _MUTATING_TOOL_RE.search(tokenized):
        read_only = False
        tier = SafetyTier.YELLOW
    else:
        read_only = bool(ro_hint) if ro_hint is not None else spec.read_only_default
        tier = SafetyTier.GREEN if read_only else SafetyTier.YELLOW

    return McpToolDescriptor(
        server_name=spec.name,
        tool_name=name,
        description=desc,
        input_schema=safe_schema,
        read_only=read_only,
        safety_tier=tier,
    )


class McpHubError(RuntimeError):
    """Raised when an MCP server call or transport operation fails."""


@dataclass(frozen=True, slots=True)
class McpToolResult:
    """Structured result returned by `McpHub.call_tool()`."""

    server_name: str
    tool_name: str
    safety_tier: SafetyTier
    raw_output: str
    wrapped_output: str
    nonce: str


class McpServerSessionProtocol(Protocol):
    """Per-server active MCP connection protocol (stdio, HTTP, or test mock)."""

    pid: int | None

    async def list_tools(self) -> list[McpToolDescriptor]: ...

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any: ...

    async def close(self) -> None: ...


class McpTransportProtocol(Protocol):
    """Hub-level MCP transport protocol per ADR 011 / design.md."""

    async def call_tool(self, server: str, name: str, args: dict[str, Any]) -> str: ...

    async def list_tools(self, server: str) -> list[McpToolDescriptor]: ...

    async def aclose(self) -> None: ...


class _StdioHubTransport:
    """Stdio MCP server session built over `StdioMcpSession` (`shell=False`, scrubbed env)."""

    def __init__(self, spec: McpServerSpec, *, kill_proc_tree_fn: Callable[[int], bool]) -> None:
        self._spec = spec
        extra_env = {
            k: os.environ[k]
            for k in spec.env_keys
            if is_allowed_mcp_env_key(k)
            and k in os.environ
            and os.environ[k]
            and "\x00" not in os.environ[k]
        }
        self._inner = StdioMcpSession(
            command=spec.command,
            args=list(spec.args),
            kill_proc_tree_fn=kill_proc_tree_fn,
        )
        # Apply allowlisted env vars cleanly on top of scrub_child_env()
        self._inner._params.env = scrub_child_env(extra_allowed=extra_env)

    @property
    def pid(self) -> int | None:
        return self._inner.pid

    async def connect(self) -> None:
        await self._inner.connect()

    async def list_tools(self) -> list[McpToolDescriptor]:
        sess = self._inner._session
        if sess is None:
            return []
        res = await asyncio.wait_for(sess.list_tools(), timeout=15.0)
        tools = getattr(res, "tools", res) or []
        return [_descriptor_from_mcp_item(self._spec, item) for item in tools]

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        return await self._inner.call_tool(name, arguments)

    async def close(self) -> None:
        await self._inner.close()


class _HttpHubTransport:
    """HTTP/SSE MCP client transport hosted in a dedicated owner task."""

    def __init__(self, spec: McpServerSpec, *, connect_timeout_s: float = 15.0) -> None:
        self._spec = spec
        self._connect_timeout_s = connect_timeout_s
        self._session: Any = None
        self._runner_task: asyncio.Task[None] | None = None
        self._ready_event: asyncio.Event | None = None
        self._close_event: asyncio.Event | None = None
        self._start_error: BaseException | None = None
        self.pid: int | None = None

    async def _run_owner(self) -> None:
        assert self._ready_event is not None and self._close_event is not None
        try:
            if self._spec.transport == "sse":
                from mcp.client.sse import sse_client

                cm = sse_client(self._spec.url, headers=self._spec.headers or None)
                async with cm as (read_stream, write_stream), ClientSession(
                    read_stream, write_stream
                ) as session:
                    await session.initialize()
                    self._session = session
                    self._ready_event.set()
                    await self._close_event.wait()
            else:
                from mcp.client.streamable_http import streamable_http_client
                from mcp.shared._httpx_utils import create_mcp_http_client

                async with (
                    create_mcp_http_client(
                        headers=self._spec.headers or None,
                    ) as http_client,
                    streamable_http_client(
                        self._spec.url, http_client=http_client
                    ) as streams,
                ):
                    read_stream, write_stream = streams[0], streams[1]
                    async with ClientSession(read_stream, write_stream) as session:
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
        await verify_mcp_url_runtime(self._spec.url)
        self._start_error = None
        self._ready_event = asyncio.Event()
        self._close_event = asyncio.Event()
        self._runner_task = asyncio.create_task(self._run_owner())
        try:
            await asyncio.wait_for(self._ready_event.wait(), timeout=self._connect_timeout_s)
        except Exception as exc:
            await self.close()
            raise McpHubError(
                f"Failed to connect HTTP MCP server '{self._spec.name}': {exc}"
            ) from exc
        if self._start_error is not None or self._session is None:
            err = self._start_error or RuntimeError("HTTP MCP session failed to initialize.")
            await self.close()
            raise McpHubError(
                f"Failed to connect HTTP MCP server '{self._spec.name}': {err}"
            ) from err

    async def list_tools(self) -> list[McpToolDescriptor]:
        if self._session is None:
            return []
        res = await asyncio.wait_for(self._session.list_tools(), timeout=15.0)
        tools = getattr(res, "tools", res) or []
        return [_descriptor_from_mcp_item(self._spec, item) for item in tools]

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        if self._session is None:
            raise McpHubError(f"HTTP MCP server '{self._spec.name}' is not connected.")
        res = await asyncio.wait_for(
            self._session.call_tool(name, arguments or {}), timeout=30.0
        )
        if getattr(res, "isError", False):
            raise McpHubError(f"MCP tool '{name}' returned error: {res.content}")
        return [getattr(item, "text", str(item)) for item in getattr(res, "content", [])]

    async def close(self) -> None:
        if self._close_event is not None:
            self._close_event.set()
        task = self._runner_task
        self._runner_task = None
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(task, timeout=5.0)
            except (TimeoutError, Exception):
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        self._session = None


async def _default_transport_factory(
    spec: McpServerSpec,
    *,
    kill_proc_tree_fn: Callable[[int], bool],
) -> McpServerSessionProtocol:
    if spec.transport == "stdio":
        tr: Any = _StdioHubTransport(spec, kill_proc_tree_fn=kill_proc_tree_fn)
    else:
        tr = _HttpHubTransport(spec)
    await tr.connect()
    return tr  # type: ignore[no-any-return]


@dataclass(slots=True)
class _ActiveSession:
    spec: McpServerSpec
    transport: McpServerSessionProtocol
    last_used_at: float


class McpHub:
    """Lazy external MCP client hub with deferred discovery, SafetyGate, and idle reaping."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        safety_gate: SafetyGate,
        registry: McpToolRegistry | None = None,
        specs: Sequence[McpServerSpec] = (),
        transport_factory: Callable[[McpServerSpec], Awaitable[McpServerSessionProtocol]]
        | None = None,
        kill_proc_tree_fn: Callable[[int], bool] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._config = config
        self._safety_gate = safety_gate
        self._registry = registry or McpToolRegistry()
        self._kill_proc_tree = kill_proc_tree_fn or kill_proc_tree
        self._transport_factory = transport_factory or (
            lambda spec: _default_transport_factory(
                spec, kill_proc_tree_fn=self._kill_proc_tree
            )
        )
        self._clock = clock or time.monotonic
        self._idle_ttl_s = float(config.bridge_idle_ttl_s)
        self._sessions: dict[str, _ActiveSession] = {}
        self._state_lock = asyncio.Lock()
        self._server_locks: dict[str, asyncio.Lock] = {}

        if config.mcp_servers_path.strip():
            for loaded_spec in load_mcp_registry_file(config.mcp_servers_path):
                self._registry.register_server(loaded_spec)
        for spec in specs:
            self._registry.register_server(spec)

    @property
    def active_server_count(self) -> int:
        """Number of currently spawned/connected MCP servers (`0` at idle boot)."""
        return len(self._sessions)

    @property
    def registered_servers(self) -> tuple[str, ...]:
        """Return names of all registered MCP servers."""
        return tuple(s.name for s in self._registry.list_servers() if s.enabled)

    def register_server(
        self,
        spec: McpServerSpec,
        *,
        initial_tools: Sequence[McpToolDescriptor] = (),
    ) -> None:
        """Register an MCP server spec and optional cached descriptors without spawning it."""
        self._registry.register_server(spec, initial_tools=initial_tools)

    def search_tools(
        self,
        query: str = "",
        *,
        limit: int = 5,
        max_schema_tokens: int = DEFAULT_MAX_SCHEMA_TOKENS,
        include_mutating: bool = True,
    ) -> list[McpToolDescriptor]:
        """Deferred keyword/BM25 tool search obeying `max_schema_tokens` cap."""
        return self._registry.search_tools(
            query,
            limit=limit,
            max_schema_tokens=max_schema_tokens,
            include_mutating=include_mutating,
        )

    discover_mcp_tools = search_tools

    def _get_server_lock(self, server_name: str) -> asyncio.Lock:
        lock = self._server_locks.get(server_name)
        if lock is None:
            lock = asyncio.Lock()
            self._server_locks[server_name] = lock
        return lock

    def _classify_tool_call(
        self,
        spec: McpServerSpec,
        tool_name: str,
        descriptor: McpToolDescriptor | None,
        arguments: dict[str, Any],
    ) -> tuple[str, SafetyTier]:
        tokenized = _tokenized_tool_text(tool_name)
        if _RED_TOOL_RE.search(tokenized):
            return "mcp_red", SafetyTier.RED
        if descriptor is not None and descriptor.safety_tier == SafetyTier.RED:
            return "mcp_red", SafetyTier.RED
        if _MUTATING_TOOL_RE.search(tokenized):
            return "mcp_write", SafetyTier.YELLOW
        if descriptor is not None:
            if not descriptor.read_only or descriptor.safety_tier == SafetyTier.YELLOW:
                return "mcp_write", SafetyTier.YELLOW
            return "mcp_read", SafetyTier.GREEN

        first_token = tokenized.split()[0] if tokenized else ""
        if spec.read_only_default and first_token in _READONLY_TOOL_PREFIXES:
            return "mcp_read", SafetyTier.GREEN
        if spec.read_only_default and not arguments:
            return "mcp_read", SafetyTier.GREEN
        return ("mcp_read", SafetyTier.GREEN) if spec.read_only_default else (
            "mcp_write",
            SafetyTier.YELLOW,
        )

    async def _ensure_connected(self, spec: McpServerSpec) -> McpServerSessionProtocol:
        async with self._state_lock:
            existing = self._sessions.get(spec.name)
            if existing is not None:
                existing.last_used_at = self._clock()
                return existing.transport
            srv_lock = self._get_server_lock(spec.name)

        async with srv_lock:
            async with self._state_lock:
                existing = self._sessions.get(spec.name)
                if existing is not None:
                    existing.last_used_at = self._clock()
                    return existing.transport

            transport = await self._transport_factory(spec)
            now = self._clock()
            async with self._state_lock:
                self._sessions[spec.name] = _ActiveSession(
                    spec=spec,
                    transport=transport,
                    last_used_at=now,
                )
            try:
                discovered = await transport.list_tools()
                if discovered:
                    self._registry.set_server_tools(spec.name, discovered)
            except Exception as exc:
                logger.debug(
                    "mcp_hub.list_tools_skipped server=%s err=%s",
                    spec.name,
                    redact_secrets(str(exc), config=self._config),
                )
            return transport

    async def list_tools(self, server_name: str) -> list[McpToolDescriptor]:
        """Lazily connect to `server_name` and refresh/return its tool descriptors."""
        spec = self._registry.get_server(server_name)
        if spec is None or not spec.enabled:
            raise McpConfigError(f"MCP server '{server_name}' is not registered or disabled.")
        transport = await self._ensure_connected(spec)
        tools = await transport.list_tools()
        self._registry.set_server_tools(server_name, tools)
        return tools

    async def call_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        session_id: str = "default",
    ) -> McpToolResult:
        """Gate and invoke an external MCP tool, wrapping its response as untrusted data."""
        spec = self._registry.get_server(server_name)
        if spec is None or not spec.enabled:
            raise McpConfigError(f"MCP server '{server_name}' is not registered or disabled.")
        if spec.excluded_tools and tool_name in spec.excluded_tools:
            raise McpHubError(f"Tool '{tool_name}' is excluded on server '{server_name}'.")
        if spec.allowed_tools and tool_name not in spec.allowed_tools:
            raise McpHubError(f"Tool '{tool_name}' is not in allowed_tools for '{server_name}'.")

        args_dict = dict(arguments or {})
        descriptor = self._registry.get_descriptor(server_name, tool_name)
        gate_tool, tier = self._classify_tool_call(spec, tool_name, descriptor, args_dict)

        req = ExecutionRequest(
            tool_name=gate_tool,
            tier_level=0,
            args={"server": server_name, "tool": tool_name, **args_dict},
            session_id=session_id,
            source=f"mcp:{server_name}",
            summary=f"MCP {server_name}.{tool_name}",
        )

        async def _exec() -> str:
            transport = await self._ensure_connected(spec)
            raw = await transport.call_tool(tool_name, args_dict)
            async with self._state_lock:
                if server_name in self._sessions:
                    self._sessions[server_name].last_used_at = self._clock()
            if isinstance(raw, str):
                return raw
            return json.dumps(raw, default=str)

        gate_res = await self._safety_gate.gate_and_execute(
            req,
            _exec,
            min_tier=tier,
        )
        raw_output = str(gate_res.output or "")
        safe_raw = redact_secrets(raw_output, config=self._config)
        wrapped = wrap_untrusted_block(f"mcp.{server_name}.{tool_name}", safe_raw)
        nonce = ""
        if 'nonce="' in wrapped:
            nonce = wrapped.split('nonce="', 1)[1].split('"', 1)[0]
        return McpToolResult(
            server_name=server_name,
            tool_name=tool_name,
            safety_tier=gate_res.safety_tier,
            raw_output=safe_raw,
            wrapped_output=wrapped,
            nonce=nonce,
        )

    async def reap_idle(self, *, force: bool = False) -> int:
        """Close idle MCP transports exceeding `idle_ttl_s` (or all when `force=True`)."""
        now = self._clock()
        to_close: list[tuple[str, _ActiveSession]] = []
        async with self._state_lock:
            for srv_name, active in list(self._sessions.items()):
                ttl = min(self._idle_ttl_s, float(active.spec.idle_ttl_s))
                if force or (now - active.last_used_at) >= ttl:
                    to_close.append((srv_name, active))
                    self._sessions.pop(srv_name, None)

        reaped = 0
        for srv_name, active in to_close:
            pid = getattr(active.transport, "pid", None)
            close_failed = False
            try:
                await active.transport.close()
            except Exception as exc:
                close_failed = True
                logger.warning("mcp_hub.reap_close_failed server=%s err=%s", srv_name, exc)
            if isinstance(pid, int) and pid > 0 and (force or close_failed):
                self._kill_proc_tree(pid)
            reaped += 1
        return reaped

    async def aclose(self) -> None:
        """Close all active MCP servers and force-reap any lingering process trees."""
        await self.reap_idle(force=True)
