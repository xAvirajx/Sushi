"""Windows-MCP secondary UIA actuator with excluded shell/registry tools & owner-task reap."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol

import psutil
from mcp import ClientSession, StdioServerParameters, stdio_client

from sushi.body.os_primitives import resolve_safe_executable
from sushi.body.safety import SafetyError
from sushi.body.watchdog import kill_proc_tree
from sushi.core.config import SushiConfig
from sushi.core.redaction import scrub_child_env

logger = logging.getLogger(__name__)

EXCLUDED_WINDOWS_MCP_TOOLS: tuple[str, ...] = ("PowerShell", "Registry")
_BLOCKED_TOOL_NAMES = frozenset(
    {
        "powershell",
        "pwsh",
        "registry",
        "regedit",
        "run_shell",
        "shell",
        "cmd",
        "bash",
        "bash_tool",
        "execute_command",
        "run_process",
        "terminal",
    }
)
_BLOCKED_TOOL_SUBSTRINGS: tuple[str, ...] = (
    "powershell",
    "registry",
    "regedit",
    "shell",
    "bash",
    "exec",
    "process",
    "terminal",
    "cmd",
)
_ALLOWED_WINDOWS_MCP_TOOLS = frozenset(
    {
        "get_desktop_state",
        "uia_tree",
        "screenshot",
        "list_apps",
        "click",
        "double_click",
        "type",
        "scroll",
        "hotkey",
        "move",
        "move_mouse",
        "move_cursor",
        "drag",
        "wait",
        "state-tool",
        "click-tool",
        "type-tool",
        "scroll-tool",
        "shortcut-tool",
        "move-tool",
        "drag-tool",
        "wait-tool",
        "screenshot-tool",
        "app-tool",
    }
)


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


def build_windows_mcp_server_params(
    command: str,
    *,
    extra_exclude_tools: Sequence[str] = (),
) -> StdioServerParameters:
    """Build `StdioServerParameters` for `windows-mcp` with shell/registry tools excluded."""
    excluded = list(EXCLUDED_WINDOWS_MCP_TOOLS)
    for item in extra_exclude_tools:
        cleaned = item.strip()
        if cleaned and cleaned not in excluded:
            excluded.append(cleaned)
    excluded_procs = os.environ.get("WINDOWS_MCP_EXCLUDE_PROCESSES", "").strip()
    extra_env = (
        {"WINDOWS_MCP_EXCLUDE_PROCESSES": excluded_procs} if excluded_procs else None
    )
    return StdioServerParameters(
        command=command,
        args=["serve", "--transport", "stdio", "--exclude-tools", ",".join(excluded)],
        env=scrub_child_env(extra_allowed=extra_env),
    )


class StdioMcpSession:
    """Managed `mcp.ClientSession` over `stdio_client` inside a dedicated owner task."""

    def __init__(
        self,
        command: str,
        args: list[str] | None = None,
        *,
        connect_timeout_s: float = 15.0,
        call_timeout_s: float = 30.0,
        stdio_client_fn: Callable[[StdioServerParameters], Any] | None = None,
        client_session_cls: Callable[[Any, Any], Any] | None = None,
        kill_proc_tree_fn: Callable[[int], bool] | None = None,
    ) -> None:
        self._params = StdioServerParameters(
            command=command,
            args=args or [],
            env=scrub_child_env(),
        )
        self._connect_timeout_s = connect_timeout_s
        self._call_timeout_s = call_timeout_s
        self._stdio_client_fn = stdio_client_fn or stdio_client
        self._client_session_cls = client_session_cls or ClientSession
        self._kill_proc_tree_fn = kill_proc_tree_fn or kill_proc_tree
        self._session: Any = None
        self._runner_task: asyncio.Task[None] | None = None
        self._ready_event: asyncio.Event | None = None
        self._close_event: asyncio.Event | None = None
        self._start_error: BaseException | None = None
        self.pid: int | None = None

    async def _run_owner(self) -> None:
        assert self._ready_event is not None and self._close_event is not None
        before_pids: set[int] = set()
        with contextlib.suppress(psutil.Error, OSError):
            before_pids = {p.pid for p in psutil.Process().children(recursive=False)}
        try:
            async with (
                self._stdio_client_fn(self._params) as (read_stream, write_stream),
                self._client_session_cls(read_stream, write_stream) as session,
            ):
                proc_pid: int | None = None
                for obj in (read_stream, write_stream, session):
                    for attr in ("_process", "process"):
                        proc_obj = getattr(obj, attr, None)
                        cand = getattr(proc_obj, "pid", None) if proc_obj is not None else None
                        if isinstance(cand, int) and not isinstance(cand, bool) and cand > 0:
                            proc_pid = cand
                            break
                    if proc_pid is None:
                        cand = getattr(obj, "pid", None)
                        if isinstance(cand, int) and not isinstance(cand, bool) and cand > 0:
                            proc_pid = cand
                    if proc_pid is not None:
                        break
                if proc_pid is None:
                    with contextlib.suppress(psutil.Error, OSError):
                        after_pids = {
                            p.pid for p in psutil.Process().children(recursive=False)
                        }
                        new_pids = sorted(after_pids - before_pids)
                        if new_pids:
                            proc_pid = new_pids[-1]
                self.pid = proc_pid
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
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
                if isinstance(self.pid, int) and self.pid > 0:
                    self._kill_proc_tree_fn(self.pid)
            except asyncio.CancelledError:
                task.cancel()
                if isinstance(self.pid, int) and self.pid > 0:
                    self._kill_proc_tree_fn(self.pid)
                self._session = None
                raise
            except Exception as exc:
                logger.warning(
                    "windows_mcp.owner_task_close_failed cmd=%s err=%s",
                    self._params.command,
                    exc,
                )
        self._session = None


async def _default_windows_mcp_session_factory(
    command: str,
    args: list[str],
) -> McpSessionProtocol:
    session = StdioMcpSession(command=command, args=args)
    await session.connect()
    return session


class WindowsMcpAdapter:
    """Lazy-spawned `windows-mcp` adapter excluding PowerShell/Registry with idle reaping."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        which_fn: Callable[[str], str | None] | None = None,
        session_factory: Callable[[str, list[str]], Awaitable[McpSessionProtocol]] | None = None,
        kill_proc_tree_fn: Callable[[int], bool] | None = None,
        clock: Callable[[], float] | None = None,
        extra_exclude_tools: Sequence[str] = (),
    ) -> None:
        self._config = config
        self._which = which_fn
        self._session_factory = session_factory or _default_windows_mcp_session_factory
        self._kill_proc_tree = kill_proc_tree_fn or kill_proc_tree
        self._clock = clock or time.monotonic
        self._idle_ttl_s = float(config.bridge_idle_ttl_s)
        self._extra_exclude = tuple(extra_exclude_tools)
        self._session: McpSessionProtocol | None = None
        self._command: str | None = None
        self._last_used_at: float = 0.0
        self._lock = asyncio.Lock()

    @property
    def is_active(self) -> bool:
        """Return True when the `windows-mcp` stdio session is currently running."""
        return self._session is not None

    @property
    def active_pid(self) -> int | None:
        """Return child PID if exposed by the active session, else None."""
        if self._session is None:
            return None
        raw_pid = getattr(self._session, "pid", None)
        return raw_pid if isinstance(raw_pid, int) and raw_pid > 0 else None

    def build_command_args(self, command: str) -> list[str]:
        """Return sanitized `windows-mcp` CLI args excluding shell and registry tools."""
        params = build_windows_mcp_server_params(
            command, extra_exclude_tools=self._extra_exclude
        )
        return [params.command, *params.args]

    @staticmethod
    def assert_tool_allowed(tool_name: str) -> None:
        """Fail closed on non-allowlisted or excluded shell/registry tools."""
        norm = tool_name.strip().lower()
        if (
            not norm
            or norm in _BLOCKED_TOOL_NAMES
            or any(sub in norm for sub in _BLOCKED_TOOL_SUBSTRINGS)
            or norm not in _ALLOWED_WINDOWS_MCP_TOOLS
        ):
            raise SafetyError(
                "PROTECTED_TOOL_BLOCKED",
                f"Windows-MCP tool '{tool_name}' is excluded; use SafetyGate Tier 0 Red gate.",
            )

    async def _ensure_connected(self) -> McpSessionProtocol:
        if self._session is not None:
            self._last_used_at = self._clock()
            return self._session
        command = resolve_safe_executable("windows-mcp", which_fn=self._which)
        if not command:
            raise BridgeUnavailableError(
                "Required Tier 2 executable 'windows-mcp' not found on PATH.",
                details={"driver": "windows-mcp"},
            )
        params = build_windows_mcp_server_params(
            command, extra_exclude_tools=self._extra_exclude
        )
        session = await self._session_factory(params.command, list(params.args))
        self._session = session
        self._command = params.command
        self._last_used_at = self._clock()
        return session

    async def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> Any:
        """Invoke a non-excluded `windows-mcp` tool lazily (`shell=False`)."""
        self.assert_tool_allowed(name)
        async with self._lock:
            session = await self._ensure_connected()
            try:
                out = await session.call_tool(name, arguments or {})
                self._last_used_at = self._clock()
                return out
            except Exception:
                await self._close_unlocked()
                raise

    async def _close_unlocked(self) -> int:
        session = self._session
        if session is None:
            return 0
        pid = self.active_pid
        self._session = None
        self._command = None
        try:
            await session.close()
        except Exception as exc:
            logger.warning("windows_mcp.close_failed err=%s", exc)
        if pid is not None:
            try:
                self._kill_proc_tree(pid)
            except Exception as exc:
                logger.warning("windows_mcp.kill_proc_tree_failed pid=%s err=%s", pid, exc)
        return 1

    async def reap_idle(self, *, force: bool = False) -> int:
        """Close the `windows-mcp` session if idle >= TTL (or immediately when `force=True`)."""
        async with self._lock:
            if self._session is None:
                return 0
            now = self._clock()
            if not force and (now - self._last_used_at) < self._idle_ttl_s:
                return 0
            return await self._close_unlocked()
