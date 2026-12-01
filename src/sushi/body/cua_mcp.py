"""Unified Cua Driver + Windows-MCP Tier 2 adapter routed through SafetyGate."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from mcp import ClientSession, StdioServerParameters, stdio_client

from sushi.body.os_primitives import (
    OSPrimitiveError,
    list_windows,
    resolve_safe_executable,
)
from sushi.body.safety import (
    DEFAULT_DESKTOP_APPROVAL_TTL_S,
    ExecutionRequest,
    ExecutionResult,
    SafetyGate,
)
from sushi.core.config import SushiConfig

logger = logging.getLogger(__name__)

DEFAULT_AMBER_COUNTDOWN_S = 3.0
PRIMARY_DRIVER = "windows-mcp"
FALLBACK_DRIVER = "cua-driver"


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
        self._params = StdioServerParameters(command=command, args=args or [])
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
        session_factory: Callable[[str, str], Awaitable[McpSessionProtocol]] | None = None,
        clock: Callable[[], float] | None = None,
        amber_countdown_s: float = DEFAULT_AMBER_COUNTDOWN_S,
    ) -> None:
        self._config = config
        self._safety_gate = safety_gate
        self._which = which_fn
        self._enum_windows = enum_windows_fn
        self._session_factory = session_factory or _default_session_factory
        self._clock = clock or time.monotonic
        self._idle_ttl_s = float(config.bridge_idle_ttl_s)
        self._amber_countdown_s = amber_countdown_s
        self._bridges: dict[str, _ActiveBridge] = {}
        self._lock = asyncio.Lock()

    @property
    def active_drivers(self) -> tuple[str, ...]:
        """Return currently spawned Tier 2 driver names."""
        return tuple(self._bridges.keys())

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

    async def _dispatch_to_driver(self, action: UiaAction) -> Any:
        self._assert_interactive_session()
        errors: dict[str, str] = {}
        async with self._lock:
            for driver in self._driver_order(action.prefer_driver):
                try:
                    bridge = await self._get_or_spawn(driver)
                    result = await bridge.session.call_tool(action.tool_name, action.args)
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
        return await self.execute(
            UiaAction(tool_name="click", args=args, session_id=session_id),
            abort_event=abort_event,
        )

    async def type_text(
        self,
        text: str,
        *,
        target: str = "",
        session_id: str = "default",
        abort_event: asyncio.Event | None = None,
    ) -> ExecutionResult:
        """Type text into a desktop control (Yellow, or Red if terminal/destructive)."""
        args: dict[str, Any] = {"text": text}
        if target:
            args["target"] = target
        return await self.execute(
            UiaAction(tool_name="type", args=args, session_id=session_id),
            abort_event=abort_event,
        )

    async def scroll(
        self,
        *,
        direction: str = "down",
        amount: int = 3,
        session_id: str = "default",
    ) -> ExecutionResult:
        """Scroll the active desktop control (Yellow)."""
        return await self.execute(
            UiaAction(
                tool_name="scroll",
                args={"direction": direction, "amount": amount},
                session_id=session_id,
            )
        )

    async def hotkey(
        self,
        keys: str,
        *,
        session_id: str = "default",
        abort_event: asyncio.Event | None = None,
    ) -> ExecutionResult:
        """Send a desktop hotkey combination (Yellow, or Red if destructive)."""
        return await self.execute(
            UiaAction(tool_name="hotkey", args={"keys": keys}, session_id=session_id),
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
