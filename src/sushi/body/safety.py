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
from urllib.parse import urlparse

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

_TIER1_GREEN = frozenset(
    {"list_tabs", "page_info", "browser_screenshot", "read_dom", "dom_text", "dom_snapshot"}
)
_TIER1_YELLOW = frozenset({"new_tab", "goto_url", "scroll", "click_at_xy", "type_text"})
_TIER1_RED = frozenset(
    {"submit", "checkout", "pay", "send", "post", "delete", "file_upload", "file_download_exec"}
)

_TIER2_GREEN = frozenset({"list_apps", "get_desktop_state", "uia_tree", "screenshot"})
_TIER2_YELLOW = frozenset({"click", "type", "scroll", "hotkey"})
_TIER2_RED = frozenset({"elevated_uac", "os_settings", "terminal_input"})

_TIER3_GREEN = frozenset({"vision_inspect", "vision_read", "analyze_screenshot"})

_SENSITIVE_PATH_RE = re.compile(
    r"(?:^|[\\/])\.\.(?:[\\/]|$)"
    r"|^(?:[a-z]:[\\/]|\\\\|/|~[\\/])"
    r"|\.env\b|\.envrc\b|\.ssh\b|id_rsa|id_ed25519|sushi\.db"
    r"|soul\.md|user\.md|lessons\.md|appdata|system32|program\s*files"
    r"|credentials?|secrets?|registry|task\s*scheduler",
    re.IGNORECASE,
)
_TIER0_SENSITIVE_TARGET_RE = re.compile(
    r"\b(?:powershell|pwsh|cmd|regedit|registry|task\s*scheduler|credential|secret|security)\b",
    re.IGNORECASE,
)
_BROWSER_RED_ARG_RE = re.compile(
    r"\b(?:submit|resubmit|request\s+submit|checkout|pay|paypal|buy|send|send\s+beacon|"
    r"post|delete|remove|password|passwords|passcode|2fa|otp|payment|payments|card|cvv)\b",
    re.IGNORECASE,
)
_BROWSER_DANGEROUS_EXT_RE = re.compile(
    r"\.(?:exe|msi|bat|cmd|ps1|vbs|scr)(?:$|[?#])",
    re.IGNORECASE,
)
_UIA_RED_ARG_RE = re.compile(
    r"\b(?:send|submit|delete|remove|pay|paypal|buy|confirm|install|uninstall|"
    r"uac|administrator|admin|powershell|pwsh|cmd|terminal|settings|security|"
    r"registry|reg|regedit|schtasks|mshta|rundll32|wscript|cscript|certutil|"
    r"bitsadmin|wsl|bash|python)\b",
    re.IGNORECASE,
)
_RED_HOTKEYS = frozenset(
    {"win+r", "lwin+r", "rwin+r", "ctrl+shift+esc", "ctrl+alt+del", "ctrl+alt+delete", "alt+f4"}
)
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z])([A-Z])|([A-Z]+)([A-Z][a-z])")
_TOKEN_SEP_RE = re.compile(r"[_.\-/\\#\[\]=:'\"(),;!?]+")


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


def _all_arg_strings(obj: Any) -> list[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        out: list[str] = []
        for v in obj.values():
            out.extend(_all_arg_strings(v))
        return out
    if isinstance(obj, (list, tuple)):
        out = []
        for item in obj:
            out.extend(_all_arg_strings(item))
        return out
    return []


def _normalize_tokens(text: str) -> str:
    split_camel = _CAMEL_BOUNDARY_RE.sub(
        lambda m: f"{m.group(1) or m.group(3)} {m.group(2) or m.group(4)}",
        text,
    )
    return _TOKEN_SEP_RE.sub(" ", split_camel)


def _normalize_hotkey(raw: str) -> str:
    return "+".join(tok.strip().lower() for tok in raw.split("+") if tok.strip())


def _matches_red_pattern(pattern: re.Pattern[str], text: str) -> bool:
    return bool(pattern.search(text) or pattern.search(_normalize_tokens(text)))


_TIER_RANK: dict[SafetyTier, int] = {
    SafetyTier.GREEN: 0,
    SafetyTier.YELLOW: 1,
    SafetyTier.RED: 2,
}

PROTECTED_PATH_PREFIXES: tuple[str, ...] = ("skills", "config", "data", ".git", ".ssh")
_PROTECTED_PREFIX_SEGMENTS = frozenset(PROTECTED_PATH_PREFIXES)
_PROTECTED_ANY_SEGMENTS = frozenset({".git", ".ssh", "skills"})
_TIER0_FILE_MUTATION_TOOLS = frozenset(
    {
        "delete_file",
        "overwrite_file",
        "move_file",
        "create_workspace_item",
        "create_folder",
        "create_new_file",
        "edit_env",
        "edit_credentials",
        "edit_settings",
        "tier3_markdown_write",
    }
)
_TIER0_IRREVERSIBLE_TOOLS = frozenset(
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
_PROTECTED_FILENAMES_NORM = frozenset(
    {
        "soul.md",
        "user.md",
        "user.md.template",
        "lessons.md",
        "sushi.db",
        "sushi.db-wal",
        "sushi.db-shm",
        "id_rsa",
        "id_ed25519",
    }
)


def _normalize_win_segment(segment: str) -> str:
    """Strip NTFS ADS streams and trailing dots/spaces before case-insensitive checks."""
    base = segment.split(":", 1)[0]
    return base.rstrip(". ").lower()


def _check_protected_parts(raw_parts: list[str]) -> bool:
    if not raw_parts:
        return False
    parts = [_normalize_win_segment(p) for p in raw_parts]
    if any(not p for p in parts):
        return True
    if parts[0] in _PROTECTED_PREFIX_SEGMENTS:
        return True
    for part in parts:
        if part in _PROTECTED_ANY_SEGMENTS or part.startswith(".env"):
            return True
    return parts[-1] in _PROTECTED_FILENAMES_NORM


def is_protected_relative_path(raw_path: str) -> bool:
    """Return True if a workspace-relative path hits protected secrets/skills/config/data."""
    normalized = raw_path.strip().replace("\\", "/")
    if not normalized:
        return False
    raw_parts = [p for p in normalized.split("/") if p and p != "."]
    return _check_protected_parts(raw_parts)


def _collapse_posix_segments(normalized: str) -> tuple[bool, list[str]]:
    is_abs = normalized.startswith(("/", "~")) or (
        len(normalized) >= 2 and normalized[1] == ":" and normalized[0].isalpha()
    )
    body = normalized
    if len(body) >= 2 and body[1] == ":" and body[0].isalpha():
        body = body[2:]
    resolved: list[str] = []
    for part in body.split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            if resolved and resolved[-1] != "..":
                resolved.pop()
            elif not is_abs:
                resolved.append("..")
        else:
            resolved.append(part)
    return is_abs, resolved


def _targets_protected_prefix_or_file(raw_path: str) -> bool:
    """Check `PROTECTED_PATH_PREFIXES` and protected filenames after normalizing `.`/`..`."""
    normalized = raw_path.strip().replace("\\", "/")
    if not normalized:
        return False
    is_abs, collapsed = _collapse_posix_segments(normalized)
    if not collapsed:
        return is_abs
    if is_abs:
        norm_parts = [_normalize_win_segment(p) for p in collapsed]
        if any(p in _PROTECTED_PREFIX_SEGMENTS for p in norm_parts):
            return True
        return _check_protected_parts(collapsed)

    while collapsed and collapsed[0] == "..":
        collapsed.pop(0)
    return _check_protected_parts(collapsed)


def is_reversible_action(request: ExecutionRequest) -> bool:
    """Return False when an execution request is destructive or irreversible."""
    tool = request.tool_name.strip().lower()
    tier = request.tier_level
    args = request.args

    if tier == 0:
        if tool in _TIER0_GREEN:
            return True
        if tool == "antigravity_plan":
            return not (
                bool(args.get("protected_path"))
                or bool(args.get("force_red"))
                or any(
                    _SENSITIVE_PATH_RE.search(s) or is_protected_relative_path(s)
                    for s in _all_arg_strings(args.get("target_paths", []))
                )
            )
        if tool == "antigravity_accept_edits":
            return not (
                bool(args.get("protected_path"))
                or bool(args.get("dirty_git"))
                or bool(args.get("force_red"))
                or any(
                    _SENSITIVE_PATH_RE.search(s) or is_protected_relative_path(s)
                    for s in _all_arg_strings(args.get("target_paths", []))
                )
            )
        if tool in _TIER0_YELLOW:
            if bool(args.get("overwrite")):
                return False
            all_strings = _all_arg_strings(args)
            return not any(
                _SENSITIVE_PATH_RE.search(s)
                or _matches_red_pattern(_TIER0_SENSITIVE_TARGET_RE, s)
                for s in all_strings
            )
        if tool == "launch_app":
            app = str(args.get("app") or args.get("app_alias") or "").strip().lower()
            return app in APP_ALLOWLIST
        return False
    if tier == 1:
        if tool in _TIER1_RED:
            return False
        if tool == "js" and bool(args.get("mutating", True)):
            return False
        if tool in _TIER1_YELLOW:
            arg_blob = _arg_text(
                args, "label", "selector", "field_type", "input_type", "action", "url"
            )
            if _matches_red_pattern(_BROWSER_RED_ARG_RE, arg_blob):
                return False
        return True
    if tier == 2:
        if tool in _TIER2_RED:
            return False
        if tool in _TIER2_YELLOW:
            hotkey_norm = _normalize_hotkey(str(args.get("keys") or ""))
            if tool == "hotkey" and hotkey_norm in _RED_HOTKEYS:
                return False
            arg_blob = _arg_text(
                args, "label", "target", "control_name", "window_title", "keys", "text"
            )
            if _matches_red_pattern(_UIA_RED_ARG_RE, arg_blob):
                return False
        return True
    if tier == 3:
        return tool in _TIER3_GREEN
    return False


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
        """Detach the approval listener and wake any pending Red waiters fail-closed."""
        self._unsubscribe()
        for _request_id, (loop, event) in list(self._pending_events.items()):
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            try:
                if running is loop:
                    event.set()
                else:
                    loop.call_soon_threadsafe(event.set)
            except RuntimeError as exc:
                logger.debug("safety_gate.close_wake_skipped err=%s", exc)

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
            if tool == "antigravity_plan":
                if bool(args.get("protected_path")) or bool(args.get("force_red")):
                    return SafetyTier.RED
                all_strings = _all_arg_strings(args.get("target_paths", []))
                if any(
                    _SENSITIVE_PATH_RE.search(s) or is_protected_relative_path(s)
                    for s in all_strings
                ):
                    return SafetyTier.RED
                return SafetyTier.GREEN
            if tool == "antigravity_accept_edits":
                if (
                    bool(args.get("protected_path"))
                    or bool(args.get("dirty_git"))
                    or bool(args.get("force_red"))
                ):
                    return SafetyTier.RED
                all_strings = _all_arg_strings(args.get("target_paths", []))
                if any(
                    _SENSITIVE_PATH_RE.search(s) or is_protected_relative_path(s)
                    for s in all_strings
                ):
                    return SafetyTier.RED
                return SafetyTier.YELLOW
            if tool in _TIER0_RED:
                return SafetyTier.RED
            if tool == "launch_app":
                app = str(args.get("app") or args.get("app_alias") or "").strip().lower()
                return SafetyTier.YELLOW if app in APP_ALLOWLIST else SafetyTier.RED
            if tool in _TIER0_GREEN:
                all_strings = _all_arg_strings(args)
                if any(_SENSITIVE_PATH_RE.search(s) for s in all_strings):
                    return SafetyTier.RED
                return SafetyTier.GREEN
            if tool in _TIER0_YELLOW:
                if bool(args.get("overwrite")):
                    return SafetyTier.RED
                all_strings = _all_arg_strings(args)
                if any(
                    _SENSITIVE_PATH_RE.search(s)
                    or _matches_red_pattern(_TIER0_SENSITIVE_TARGET_RE, s)
                    for s in all_strings
                ):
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
                if tool == "goto_url":
                    raw_url = str(args.get("url") or "").strip()
                    if raw_url:
                        parsed_url = urlparse(raw_url)
                        if parsed_url.scheme.lower() not in {"http", "https"}:
                            return SafetyTier.RED
                        if _BROWSER_DANGEROUS_EXT_RE.search(raw_url) or _SENSITIVE_PATH_RE.search(
                            raw_url
                        ):
                            return SafetyTier.RED
                arg_blob = _arg_text(
                    args, "label", "selector", "field_type", "input_type", "action", "url"
                )
                if _matches_red_pattern(_BROWSER_RED_ARG_RE, arg_blob):
                    return SafetyTier.RED
                return SafetyTier.YELLOW
            return SafetyTier.RED

        if tier == 2:
            if tool in _TIER2_RED:
                return SafetyTier.RED
            if tool in _TIER2_GREEN:
                return SafetyTier.GREEN
            if tool in _TIER2_YELLOW:
                hotkey_norm = _normalize_hotkey(str(args.get("keys") or ""))
                if tool == "hotkey" and hotkey_norm in _RED_HOTKEYS:
                    return SafetyTier.RED
                arg_blob = _arg_text(
                    args, "label", "target", "control_name", "window_title", "keys", "text"
                )
                if _matches_red_pattern(_UIA_RED_ARG_RE, arg_blob):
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
        min_tier: SafetyTier | None = None,
    ) -> ExecutionResult:
        """Enforce Green/Yellow/Red safety policy around `executor`."""
        reversible = is_reversible_action(request)
        safety_tier = self.classify(request)
        if not reversible:
            safety_tier = SafetyTier.RED
        if min_tier is not None and _TIER_RANK[min_tier] > _TIER_RANK[safety_tier]:
            safety_tier = min_tier
        summary = request.summary.strip() or f"Tier {request.tier_level}: {request.tool_name}"

        if (
            request.tier_level == 0
            and request.tool_name.strip().lower() in _TIER0_FILE_MUTATION_TOOLS
        ):
            for candidate_path in _all_arg_strings(request.args):
                if _targets_protected_prefix_or_file(candidate_path):
                    raise SafetyError(
                        "PROTECTED_PATH_BLOCKED",
                        f"Action '{request.tool_name}' targeting protected path "
                        f"'{candidate_path}' is blocked.",
                    )

        if safety_tier == SafetyTier.GREEN:
            output = await self._invoke_executor(executor)
            return ExecutionResult(
                ok=True,
                tier_level=request.tier_level,
                safety_tier=SafetyTier.GREEN,
                output=output,
                evidence={
                    "tool_name": request.tool_name,
                    "source": request.source,
                    "reversible": reversible,
                },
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
                    "reversible": reversible,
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
                evidence={
                    "tool_name": request.tool_name,
                    "source": request.source,
                    "reversible": reversible,
                },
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
                "reversible": reversible,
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
            try:
                await self._emit(self._on_approval_request, card_payload)
                await self._emit(self._on_toast, f"Approval required: {summary}", SafetyTier.RED)
            except Exception:
                self._memory.expire_approval(record.request_id)
                raise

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
                        "reversible": reversible,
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
