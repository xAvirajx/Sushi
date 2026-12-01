"""Execution Safety Gate: Green/Yellow/Red classification and 120s fail-closed approval."""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from sushi.body.os_primitives import APP_ALLOWLIST
from sushi.core.memory import ApprovalRecord, MemoryStore

logger = logging.getLogger(__name__)

DEFAULT_DESKTOP_APPROVAL_TTL_S = 120.0

_TIER0_GREEN = frozenset(
    {
        "time",
        "date",
        "battery",
        "system_status",
        "math",
        "timer_set",
        "timer_cancel",
        "list_windows",
        "list_processes",
        "get_volume",
        "read_clipboard",
        "read_workspace_file",
        "list_workspace",
    }
)
_TIER0_YELLOW = frozenset(
    {
        "focus_window",
        "set_volume",
        "volume_up",
        "volume_down",
        "mute",
        "unmute",
        "lock_screen",
        "write_clipboard",
        "create_folder",
        "create_new_file",
        "create_workspace_item",
    }
)
_TIER0_RED = frozenset(
    {
        "run_shell",
        "powershell",
        "cmd",
        "delete_file",
        "move_file",
        "overwrite_file",
        "edit_env",
        "edit_credentials",
        "edit_registry",
        "edit_task_scheduler",
        "edit_settings",
        "tier3_markdown_write",
    }
)

_TIER1_GREEN = frozenset({"list_tabs", "page_info", "browser_screenshot", "read_dom", "dom_text"})
_TIER1_YELLOW = frozenset({"new_tab", "goto_url", "scroll", "click_at_xy", "type_text"})
_TIER1_RED = frozenset(
    {"submit", "checkout", "pay", "send", "post", "delete", "file_upload", "file_download_exec"}
)

_TIER2_GREEN = frozenset({"list_apps", "get_desktop_state", "uia_tree", "screenshot"})
_TIER2_YELLOW = frozenset({"click", "type", "scroll", "hotkey"})
_TIER2_RED = frozenset({"elevated_uac", "os_settings", "terminal_input"})

_TIER3_GREEN = frozenset({"vision_inspect", "vision_read", "analyze_screenshot"})

_SENSITIVE_PATH_RE = re.compile(
    r"(?:^|[\\/])\.\.(?:[\\/]|$)|\.env\b|credential|secret|registry|task\s*scheduler",
    re.IGNORECASE,
)
_BROWSER_RED_ARG_RE = re.compile(
    r"\b(?:submit|checkout|pay|buy|send|post|delete|remove|password|2fa|otp|payment|card|cvv)\b",
    re.IGNORECASE,
)
_UIA_RED_ARG_RE = re.compile(
    r"\b(?:send|submit|delete|remove|pay|buy|confirm|install|uninstall|"
    r"uac|administrator|powershell|cmd|terminal|settings|security|registry)\b",
    re.IGNORECASE,
)


class SafetyTier(StrEnum):
    """Execution permission tiers."""

    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"

    @classmethod
    def normalize(cls, raw: str) -> SafetyTier:
        """Normalize tier names including `amber` -> `SafetyTier.YELLOW`."""
        val = raw.strip().lower()
        if val == "amber":
            return cls.YELLOW
        return cls(val)


class SafetyError(RuntimeError):
    """Base structured error raised by the Execution Safety Gate."""

    def __init__(self, error_code: str, message: str) -> None:
        self.error_code = error_code
        self.message = message
        super().__init__(f"[{error_code}] {message}")


class ApprovalRequiredError(SafetyError):
    """Raised when a Red-tier action cannot run without interactive approval."""

    def __init__(self, message: str) -> None:
        super().__init__("APPROVAL_REQUIRED", message)


class ApprovalDeniedError(SafetyError):
    """Raised when a user denies a Red-tier card or aborts an Amber countdown."""

    def __init__(self, message: str) -> None:
        super().__init__("APPROVAL_DENIED", message)


class ApprovalTimeoutError(SafetyError):
    """Raised when a Red-tier desktop card expires fail-closed after TTL."""

    def __init__(self, message: str) -> None:
        super().__init__("APPROVAL_TIMEOUT_FAIL_CLOSED", message)


@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    """Normalized request evaluated by `SafetyGate` across Tiers 0-3."""

    tool_name: str
    tier_level: int
    args: dict[str, Any] = field(default_factory=dict)
    session_id: str = "default"
    source: str = "local"
    summary: str = ""


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    """Structured result emitted by `SafetyGate.gate_and_execute()`."""

    ok: bool
    tier_level: int
    safety_tier: SafetyTier
    output: Any = None
    error_code: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)


def _arg_text(args: dict[str, Any], *keys: str) -> str:
    parts: list[str] = []
    for key in keys:
        val = args.get(key)
        if val is not None:
            parts.append(str(val))
    return " ".join(parts)


class SafetyGate:
    """Central Green / Yellow (Amber) / Red classifier and non-blocking async approval gate."""

    def __init__(
        self,
        memory: MemoryStore,
        *,
        on_approval_request: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
        on_approval_resolved: Callable[[ApprovalRecord], Awaitable[None] | None] | None = None,
        on_toast: Callable[[str, SafetyTier], Awaitable[None] | None] | None = None,
    ) -> None:
        self._memory = memory
        self._on_approval_request = on_approval_request
        self._on_approval_resolved = on_approval_resolved
        self._on_toast = on_toast
        self._pending_events: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Event]] = {}
        self._resolved_records: dict[str, ApprovalRecord] = {}
        self._unsubscribe = self._memory.register_approval_listener(self._handle_approval_event)

    @property
    def pending_event_count(self) -> int:
        """Number of currently suspended Red-tier approval waiters (for leak assertions)."""
        return len(self._pending_events)

    def close(self) -> None:
        """Detach the approval listener from `MemoryStore`."""
        self._unsubscribe()

    def _handle_approval_event(self, record: ApprovalRecord) -> None:
        entry = self._pending_events.get(record.request_id)
        if entry is None:
            return
        loop, event = entry
        self._resolved_records[record.request_id] = record
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            event.set()
        else:
            loop.call_soon_threadsafe(event.set)

    def classify(self, request: ExecutionRequest) -> SafetyTier:
        """Classify a Tier 0-3 execution request into GREEN, YELLOW, or RED."""
        tool = request.tool_name.strip().lower()
        tier = request.tier_level
        args = request.args

        if tier == 0:
            if tool in _TIER0_RED:
                return SafetyTier.RED
            if tool == "launch_app":
                app = str(args.get("app") or args.get("app_alias") or "").strip().lower()
                return SafetyTier.YELLOW if app in APP_ALLOWLIST else SafetyTier.RED
            if tool in _TIER0_GREEN:
                path_text = _arg_text(args, "path", "filepath", "name", "folder")
                if path_text and _SENSITIVE_PATH_RE.search(path_text):
                    return SafetyTier.RED
                return SafetyTier.GREEN
            if tool in _TIER0_YELLOW:
                if bool(args.get("overwrite")):
                    return SafetyTier.RED
                path_text = _arg_text(args, "path", "filepath", "name", "folder", "target")
                if path_text and _SENSITIVE_PATH_RE.search(path_text):
                    return SafetyTier.RED
                return SafetyTier.YELLOW
            return SafetyTier.RED

        if tier == 1:
            if tool in _TIER1_RED:
                return SafetyTier.RED
            if tool == "js":
                return SafetyTier.RED if bool(args.get("mutating", True)) else SafetyTier.GREEN
            if tool in _TIER1_GREEN:
                return SafetyTier.GREEN
            if tool in _TIER1_YELLOW:
                arg_blob = _arg_text(
                    args, "label", "selector", "field_type", "input_type", "action", "url"
                )
                if _BROWSER_RED_ARG_RE.search(arg_blob):
                    return SafetyTier.RED
                return SafetyTier.YELLOW
            return SafetyTier.RED

        if tier == 2:
            if tool in _TIER2_RED:
                return SafetyTier.RED
            if tool in _TIER2_GREEN:
                return SafetyTier.GREEN
            if tool in _TIER2_YELLOW:
                arg_blob = _arg_text(
                    args, "label", "target", "control_name", "window_title", "keys", "text"
                )
                if _UIA_RED_ARG_RE.search(arg_blob):
                    return SafetyTier.RED
                return SafetyTier.YELLOW
            return SafetyTier.RED

        if tier == 3:
            if tool in _TIER3_GREEN:
                return SafetyTier.GREEN
            return SafetyTier.RED

        return SafetyTier.RED

    async def _emit(
        self,
        callback: Callable[..., Awaitable[None] | None] | None,
        *args: Any,
    ) -> None:
        if callback is None:
            return
        result = callback(*args)
        if inspect.isawaitable(result):
            await result

    async def _invoke_executor(self, executor: Callable[[], Awaitable[Any] | Any]) -> Any:
        result = executor()
        if inspect.isawaitable(result):
            return await result
        return result

    async def gate_and_execute(
        self,
        request: ExecutionRequest,
        executor: Callable[[], Awaitable[Any] | Any],
        *,
        countdown_s: float = 0.0,
        abort_event: asyncio.Event | None = None,
        ttl_seconds: float = DEFAULT_DESKTOP_APPROVAL_TTL_S,
    ) -> ExecutionResult:
        """Enforce Green/Yellow/Red safety policy around `executor`."""
        safety_tier = self.classify(request)
        summary = request.summary.strip() or f"Tier {request.tier_level}: {request.tool_name}"

        if safety_tier == SafetyTier.GREEN:
            output = await self._invoke_executor(executor)
            return ExecutionResult(
                ok=True,
                tier_level=request.tier_level,
                safety_tier=SafetyTier.GREEN,
                output=output,
                evidence={"tool_name": request.tool_name, "source": request.source},
            )

        if safety_tier == SafetyTier.YELLOW:
            self._memory.log_audit(
                "yellow_action",
                request.source,
                {
                    "tool_name": request.tool_name,
                    "tier_level": request.tier_level,
                    "summary": summary,
                    "args": request.args,
                },
            )
            await self._emit(self._on_toast, summary, SafetyTier.YELLOW)
            if countdown_s > 0.0:
                if abort_event is not None:
                    if abort_event.is_set():
                        raise ApprovalDeniedError(f"Amber action '{summary}' aborted by user.")
                    try:
                        await asyncio.wait_for(abort_event.wait(), timeout=countdown_s)
                        raise ApprovalDeniedError(f"Amber action '{summary}' aborted by user.")
                    except TimeoutError:
                        pass
                else:
                    await asyncio.sleep(countdown_s)

            output = await self._invoke_executor(executor)
            return ExecutionResult(
                ok=True,
                tier_level=request.tier_level,
                safety_tier=SafetyTier.YELLOW,
                output=output,
                evidence={"tool_name": request.tool_name, "source": request.source},
            )

        # Red Tier: persist pending_approvals row, push /ws card, suspend on asyncio.Event
        record = self._memory.create_pending_approval(
            session_id=request.session_id,
            tier="red",
            action=request.tool_name,
            summary=summary,
            details={
                "tier_level": request.tier_level,
                "source": request.source,
                "args": request.args,
            },
            ttl_seconds=ttl_seconds,
        )
        loop = asyncio.get_running_loop()
        wait_event = asyncio.Event()
        self._pending_events[record.request_id] = (loop, wait_event)
        try:
            card_payload: dict[str, Any] = {
                "type": "approval_request",
                "request_id": record.request_id,
                "session_id": record.session_id,
                "tier": record.tier,
                "action": record.action,
                "summary": record.summary,
                "details": record.details,
                "expires_at": record.expires_at,
            }
            await self._emit(self._on_approval_request, card_payload)
            await self._emit(self._on_toast, f"Approval required: {summary}", SafetyTier.RED)

            try:
                await asyncio.wait_for(wait_event.wait(), timeout=ttl_seconds)
            except TimeoutError as exc:
                expired_rec = self._memory.expire_approval(record.request_id)
                await self._emit(self._on_approval_resolved, expired_rec)
                logger.warning(
                    "safety_gate.red_timeout request_id=%s action=%s",
                    record.request_id,
                    request.tool_name,
                )
                raise ApprovalTimeoutError(
                    f"Red-tier action '{summary}' timed out after {ttl_seconds}s (fail-closed)."
                ) from exc

            resolved = self._resolved_records.get(record.request_id)
            if resolved is None:
                raise ApprovalTimeoutError(
                    f"Red-tier action '{summary}' resolved without record (fail-closed)."
                )
            if resolved.status == "approved":
                output = await self._invoke_executor(executor)
                return ExecutionResult(
                    ok=True,
                    tier_level=request.tier_level,
                    safety_tier=SafetyTier.RED,
                    output=output,
                    evidence={
                        "tool_name": request.tool_name,
                        "request_id": record.request_id,
                        "status": resolved.status,
                    },
                )
            if resolved.status == "expired":
                raise ApprovalTimeoutError(
                    f"Red-tier action '{summary}' expired (fail-closed)."
                )
            raise ApprovalDeniedError(
                f"Red-tier action '{summary}' was denied (status={resolved.status})."
            )
        finally:
            self._pending_events.pop(record.request_id, None)
            self._resolved_records.pop(record.request_id, None)
