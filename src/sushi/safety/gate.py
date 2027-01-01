"""SafetyGate v2: Green/Yellow/Red gating, command denylist, and GUI irreversibility gate."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import inspect
import logging
import re
import secrets
import threading
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from sushi.body.os_primitives import APP_ALLOWLIST
from sushi.presence.red_modal import (
    CanonicalApprovalDescriptor,
    build_canonical_approval_descriptor,
    compute_approval_digest,
    format_digest_prefix,
)

if TYPE_CHECKING:
    from sushi.body.consent_overlay import ConsentOverlayProtocol
    from sushi.body.user_control import UserControlEvent, UserControlMonitor
    from sushi.core.honeytoken import HoneytokenScanner
from sushi.body.path_jail import (
    PROTECTED_PATH_PREFIXES as PROTECTED_PATH_PREFIXES,
)
from sushi.body.path_jail import (
    get_protected_absolute_prefixes,
    is_protected_relative_path,
    targets_protected_prefix_or_file,
)
from sushi.core.memory import ApprovalRecord, MemoryStore
from sushi.safety.app_trust import AppTrustManager, AppTrustPolicy

logger = logging.getLogger(__name__)

DEFAULT_DESKTOP_APPROVAL_TTL_S = 120.0
DEFAULT_GUI_CONFIRMATION_TIMEOUT_S = 15.0
_MAX_CONFIRMATION_HISTORY = 256

_TIER0_GREEN = frozenset(
    {
        "wait",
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
        "mcp_read",
        "gmail_read",
        "calendar_read",
        "github_read",
        "canva_read",
        "annotate_screen",
        "show_overlay_text",
        "clear_overlay",
        "coach_highlight",
        "coach_text",
        "coach_clear",
        "set_action_speed",
        "set_execution_mode",
        "set_ui_theme",
        "show_labels",
        "hide_labels",
        "screenshot",
        "desktop_observe",
        "youtube_search",
        "youtube_get_transcript",
        "wispr_summarize",
        "render_read",
        "stop",
        "overnight_read",
        "overnight_research",
        "overnight_draft",
        "memory_save",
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
        "spotify_play",
        "media_pause",
        "media_resume",
        "media_next",
        "media_previous",
        "lock_screen",
        "write_clipboard",
        "create_folder",
        "create_new_file",
        "create_workspace_item",
        "scroll",
        "press_key",
        "record_snippet",
        "mcp_write",
        "gmail_draft",
        "gmail_label",
        "calendar_write",
        "github_draft",
        "github_write",
        "canva_write",
        "browser_open_url",
        "run_orchestra_workflow",
        "fast_path",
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
        "mcp_red",
        "whatsapp_send",
        "gmail_send",
        "gmail_delete",
        "calendar_delete",
        "merge_pr",
        "github_push",
        "render_deploy_mutate",
    }
)

_TIER1_GREEN = frozenset(
    {
        "list_tabs",
        "browser_list_tabs",
        "page_info",
        "browser_get_page_info",
        "browser_screenshot",
        "browser_open_url",
        "read_dom",
        "dom_text",
        "dom_snapshot",
        "browser_dom_snapshot",
    }
)
_TIER1_YELLOW = frozenset(
    {
        "new_tab",
        "goto_url",
        "scroll",
        "browser_scroll",
        "click_at_xy",
        "browser_click",
        "click_number",
        "type_text",
        "browser_type",
        "browser_press_key",
        "schedule_cron",
        "schedule_trigger",
    }
)
_TIER1_RED = frozenset(
    {"submit", "checkout", "pay", "send", "post", "delete", "file_upload", "file_download_exec"}
)

_TIER2_GREEN = frozenset({"list_apps", "get_desktop_state", "uia_tree", "screenshot"})
_TIER2_YELLOW = frozenset(
    {
        "click",
        "double_click",
        "right_click",
        "move_mouse",
        "type",
        "type_text",
        "paste_text",
        "scroll",
        "hotkey",
        "press_key",
        "invoke",
        "set_value",
        "toggle",
        "select",
        "expand_collapse",
    }
)
_TIER2_RED = frozenset({"elevated_uac", "os_settings", "terminal_input"})

_TIER3_GREEN = frozenset({"vision_inspect", "vision_read", "analyze_screenshot"})
_TIER3_YELLOW = frozenset({"vision_click"})

_SENSITIVE_PATH_RE = re.compile(
    r"(?:^|[\\/])\.\.(?:[\\/]|$)"
    r"|^(?:[a-z]:[\\/]|\\\\|/|~[\\/])"
    r"|\.env\b|\.envrc\b|\.ssh\b|id_rsa|id_ed25519|sushi\.db"
    r"|soul\.md|user\.md|lessons\.md|memory\.md|agents\.md|claude\.md|appdata|system32|program\s*files"
    r"|credentials?|secrets?|registry|task\s*scheduler",
    re.IGNORECASE,
)
_TIER0_SENSITIVE_TARGET_RE = re.compile(
    r"\b(?:powershell|pwsh|cmd|regedit|registry|task\s*scheduler|credential|secret|security)\b",
    re.IGNORECASE,
)
_BROWSER_RED_ARG_RE = re.compile(
    r"\b(?:submit|resubmit|request\s+submit|checkout|pay|paypal|buy|send|send\s+beacon|"
    r"compose\s+btn\s+send|data\s+icon\s+send|"
    r"post|delete|remove|password|passwords|passcode|2fa|otp|payment|payments|card|cvv)\b",
    re.IGNORECASE,
)
_MESSAGING_HOST_RE = re.compile(
    r"(?:^|\.)(?:whatsapp\.com|discord\.com|slack\.com|telegram\.org|"
    r"mail\.google\.com|outlook\.(?:office|live)\.com|messages\.google\.com)$",
    re.IGNORECASE,
)
_MESSAGING_WINDOW_RE = re.compile(
    r"\b(?:whatsapp|telegram|discord|slack|outlook|gmail|teams|messages)\b",
    re.IGNORECASE,
)
_BROWSER_COMPOSER_HINT_RE = re.compile(
    r"(?:contenteditable|data-tab|compose|message|chat|reply|type\s+a\s+message|comment)",
    re.IGNORECASE,
)


def _is_unsafe_browser_url(raw_url: str) -> bool:
    cleaned = raw_url.strip()
    if not cleaned:
        return False
    parsed_url = urlparse(cleaned)
    if parsed_url.scheme.lower() not in {"http", "https"}:
        return True
    return bool(_BROWSER_DANGEROUS_EXT_RE.search(cleaned) or _SENSITIVE_PATH_RE.search(cleaned))


def _is_messaging_send_browser_action(tool: str, args: dict[str, Any]) -> bool:
    if bool(args.get("whatsapp_send")):
        return True
    raw_url = str(args.get("url") or "").strip()
    host = (urlparse(raw_url).hostname or "").lower() if raw_url else ""
    is_msg_host = bool(host and _MESSAGING_HOST_RE.search(host))
    if tool == "browser_type" and bool(args.get("press_enter")):
        blob = _arg_text(args, "label", "selector", "field_type", "role", "tag")
        if is_msg_host and (
            bool(args.get("is_contenteditable"))
            or bool(_BROWSER_COMPOSER_HINT_RE.search(blob))
            or not blob.strip()
        ):
            return True
    if tool == "browser_press_key":
        key = str(args.get("key") or args.get("keys") or "").strip().lower()
        if is_msg_host and key in {"enter", "return"}:
            return True
    return False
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

# Fail-closed dangerous command denylist patterns (Stage 15 SafetyGate v2)
_DANGEROUS_COMMAND_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("sudo privilege escalation", re.compile(r"(?:^|[;&|]\s*)sudo\b", re.IGNORECASE)),
    (
        "forced delete (rm -f / rm -rf)",
        re.compile(
            r"\brm\s+(?:[^\n;|&]*\s+)?(?:-[a-z]*[rf][a-z]*|--recursive|--force)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "disk/volume format",
        re.compile(
            r"(?:^|[;&|]\s*)format(?:\.com|\.exe)?\s+(?:[a-z]:|/(?:fs|q|v|y|x)|--)",
            re.IGNORECASE,
        ),
    ),
    (
        "destructive Windows delete (del/erase/rd/rmdir /f /q /s)",
        re.compile(
            r"\b(?:del|erase|rd|rmdir)\s+(?:[^\n;|&]*\s+)?/[fqs]\b",
            re.IGNORECASE,
        ),
    ),
    (
        "PowerShell destructive Remove-Item (-Recurse/-Force)",
        re.compile(
            r"\bremove-item\b[^\n;|&]*(?:\s+-(?:recurse|force)\b|\s+-r\b|\s+-fo\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "registry deletion (reg delete)",
        re.compile(r"\breg(?:\.exe)?\s+delete\b", re.IGNORECASE),
    ),
    (
        "PowerShell encoded command",
        re.compile(
            r"\b(?:powershell|pwsh)(?:\.exe)?\b[^\n]*(?:\s+-(?:encodedcommand|enc|ec)\b|"
            r"\s+-e\s+[A-Za-z0-9+/=]{8,})",
            re.IGNORECASE,
        ),
    ),
    (
        "system boot/partition/shadow wipe",
        re.compile(
            r"\b(?:diskpart|bcdedit|vssadmin\s+delete|cipher\s+/w)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "remote download pipe execution",
        re.compile(
            r"\b(?:curl|wget|iwr|irm)\b[^\n|]*\|\s*(?:sh|bash|pwsh|powershell|python)\b",
            re.IGNORECASE,
        ),
    ),
)

# GUI Irreversibility Classifier patterns across the 5 high-risk categories
_GUI_CREDENTIAL_RE = re.compile(
    r"\b(?:password|passwd|passcode|passphrase|pin\s*code|otp|2fa|mfa|totp|"
    r"verification\s+code|api\s*key|apikey|secret\s*key|access\s*token|bearer\s*token|"
    r"private\s*key|recovery\s*key|seed\s*phrase|uac|user\s+account\s+control|"
    r"credential\s+manager)\b",
    re.IGNORECASE,
)
_GUI_CREDENTIAL_PROCESS_RE = re.compile(
    r"\b(?:consent\.exe|1password|bitwarden|keepass|lastpass|dashlane)\b",
    re.IGNORECASE,
)
_GUI_FINANCIAL_RE = re.compile(
    r"\b(?:pay|pay\s+now|buy|buy\s+now|checkout|place\s+order|transfer|wire|"
    r"confirm\s+payment|complete\s+purchase|purchase|send\s+money|upi|cvv|card\s+number)\b"
    r"|₹\s*\d",
    re.IGNORECASE,
)
_GUI_DELETE_RE = re.compile(
    r"\b(?:delete|permanently\s+delete|delete\s+forever|remove|empty\s+trash|"
    r"empty\s+recycle\s+bin|erase|uninstall|format|purge|wipe|destroy)\b",
    re.IGNORECASE,
)
_GUI_SECURITY_RE = re.compile(
    r"\b(?:disable\s+firewall|turn\s+off\s+firewall|disable\s+antivirus|"
    r"turn\s+off\s+antivirus|disable\s+defender|turn\s+off\s+defender|"
    r"grant\s+admin|grant\s+permissions?|modify\s+(?:system\s+)?auth|"
    r"run\s+as\s+administrator|change\s+user\s+account\s+control|"
    r"allow\s+app\s+through\s+firewall|registry\s+editor|regedit)\b",
    re.IGNORECASE,
)
_GUI_SEND_RE = re.compile(
    r"\b(?:send(?:\s+(?:email|mail|message|dm|reply))?|reply(?:\s+all)?|"
    r"post|tweet|publish|submit(?:\s+(?:message|email|form|dm))?)\b",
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


class GuiRiskCategory(StrEnum):
    """Stage 15 GUI irreversibility categories requiring explicit confirmation."""

    SEND_COMMUNICATION = "SEND_COMMUNICATION"
    DESTRUCTIVE_DELETE = "DESTRUCTIVE_DELETE"
    FINANCIAL_TRANSACTION = "FINANCIAL_TRANSACTION"
    ACCOUNT_CREDENTIALS = "ACCOUNT_CREDENTIALS"
    SYSTEM_SECURITY = "SYSTEM_SECURITY"
    UNKNOWN_TARGET = "UNKNOWN_TARGET"


class ConfirmationState(StrEnum):
    """Lifecycle states for Stage 15 GUI irreversibility confirmations."""

    IDLE = "IDLE"
    PENDING_CONFIRMATION = "PENDING_CONFIRMATION"
    APPROVED = "APPROVED"
    DENIED = "DENIED"
    TIMED_OUT = "TIMED_OUT"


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


class HoneytokenDetectedError(SafetyError):
    """Raised fail-closed when a decoy honeytoken appears in model context or tool output."""

    def __init__(self, message: str) -> None:
        super().__init__("HONEYTOKEN_DETECTED", message)


class AppTrustBlockedError(SafetyError):
    """Raised fail-closed when app trust policy hard-blocks execution (`never_act`)."""

    def __init__(self, message: str, *, policy: AppTrustPolicy | None = None) -> None:
        self.policy = policy
        super().__init__("APP_TRUST_BLOCKED", message)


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


@dataclass(frozen=True, slots=True)
class GuiControlContext:
    """Target UIA/screen metadata inspected before any BACKGROUND or DRIVE action."""

    action_name: str
    control_name: str = ""
    control_type: str = ""
    automation_id: str = ""
    is_password: bool = False
    window_title: str = ""
    process_name: str = ""
    payload_text: str = ""
    keys: str = ""
    session_id: str = "default"
    element_id: int | None = None
    coordinates: tuple[int, int] | None = None


@dataclass(frozen=True, slots=True)
class GuiIrreversibilityAssessment:
    """Result of the GUI Irreversibility Classifier."""

    is_irreversible: bool
    category: GuiRiskCategory | None
    target_app: str
    control_label: str
    reason: str
    prompt: str


@dataclass(slots=True)
class PendingConfirmation:
    """Live confirmation record tracked while paused in `PENDING_CONFIRMATION`."""

    request_id: str
    state: ConfirmationState
    category: GuiRiskCategory
    target_app: str
    control_label: str
    reason: str
    prompt: str
    mode: str
    created_at: str
    expires_at: str
    decision_source: str = ""

    def to_payload(self) -> dict[str, Any]:
        """Serialize confirmation details for UI/voice/WS listeners."""
        return {
            "type": "gui_confirmation_required",
            "request_id": self.request_id,
            "state": self.state.value,
            "category": self.category.value,
            "target_app": self.target_app,
            "control_label": self.control_label,
            "reason": self.reason,
            "prompt": self.prompt,
            "mode": self.mode,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }


_DELETE_CMD_RE = re.compile(
    r"\b(?:rm|del|erase|rd|rmdir|remove-item|ri)\b",
    re.IGNORECASE,
)


def _command_targets_protected_prefix(command: str) -> str | None:
    if not _DELETE_CMD_RE.search(command):
        return None
    low = command.lower().replace("/", "\\")
    for prefix in get_protected_absolute_prefixes():
        norm_pref = prefix.strip().rstrip("\\/").lower().replace("/", "\\")
        if norm_pref and norm_pref in low:
            return prefix
    return None


def is_dangerous_command(command: str) -> bool:
    """Return True when `command` matches any fail-closed dangerous command denylist pattern."""
    raw = str(command or "").strip()
    if not raw:
        return False
    if _command_targets_protected_prefix(raw) is not None:
        return True
    return any(pattern.search(raw) for _label, pattern in _DANGEROUS_COMMAND_PATTERNS)


def check_dangerous_command(command: str) -> None:
    """Raise `SafetyError('DANGEROUS_COMMAND_BLOCKED', ...)` if `command` is denylisted."""
    raw = str(command or "").strip()
    if not raw:
        return
    hit_prefix = _command_targets_protected_prefix(raw)
    if hit_prefix is not None:
        raise SafetyError(
            "DANGEROUS_COMMAND_BLOCKED",
            f"Command blocked: destructive operation targets protected prefix '{hit_prefix}'.",
        )
    for label, pattern in _DANGEROUS_COMMAND_PATTERNS:
        if pattern.search(raw):
            raise SafetyError(
                "DANGEROUS_COMMAND_BLOCKED",
                f"Command blocked by SafetyGate denylist ({label}).",
            )


def _format_target_app(window_title: str, process_name: str) -> str:
    wt = window_title.strip()
    proc = process_name.strip()
    if wt and proc:
        return f"{wt} ({proc})"
    return wt or proc or "Desktop Application"


def _build_confirmation_prompt(
    *,
    category: GuiRiskCategory,
    action_name: str,
    control_label: str,
    target_app: str,
    reason: str,
) -> str:
    return (
        f"Confirmation required [{category.value}]: allow {action_name} on "
        f"'{control_label}' in '{target_app}'? Reason: {reason}"
    )


def classify_gui_irreversibility(
    context: GuiControlContext,
    *,
    allow_unnamed_coordinate_clicks: bool = False,
) -> GuiIrreversibilityAssessment:
    """Classify whether a BACKGROUND or DRIVE GUI action requires explicit confirmation."""
    target_app = _format_target_app(context.window_title, context.process_name)
    control_label = (
        context.control_name.strip()
        or context.automation_id.strip()
        or context.control_type.strip()
        or context.action_name.strip()
        or "unknown control"
    )
    control_blob = " ".join(
        p
        for p in (
            context.control_name,
            context.automation_id,
            context.control_type,
        )
        if p
    )
    window_blob = " ".join(p for p in (context.window_title, context.process_name) if p)
    norm_control = _normalize_tokens(control_blob)
    norm_window = _normalize_tokens(window_blob)
    action_low = context.action_name.strip().lower()

    def _hit(category: GuiRiskCategory, reason: str) -> GuiIrreversibilityAssessment:
        return GuiIrreversibilityAssessment(
            is_irreversible=True,
            category=category,
            target_app=target_app,
            control_label=control_label,
            reason=reason,
            prompt=_build_confirmation_prompt(
                category=category,
                action_name=context.action_name,
                control_label=control_label,
                target_app=target_app,
                reason=reason,
            ),
        )

    # 0. UNKNOWN_TARGET: fail closed on unnamed coordinate clicks or unknown active app
    if context.coordinates is not None and not allow_unnamed_coordinate_clicks:
        has_label = bool(context.control_name.strip() or context.automation_id.strip())
        has_app = bool(context.process_name.strip() or context.window_title.strip())
        if not has_label or not has_app:
            missing = []
            if not has_label:
                missing.append("control label/automation_id")
            if not has_app:
                missing.append("active app/window identity")
            return _hit(
                GuiRiskCategory.UNKNOWN_TARGET,
                f"Coordinate action at {context.coordinates} lacks {' and '.join(missing)}; "
                "explicit Red confirmation required.",
            )

    # 1. ACCOUNT_CREDENTIALS (password fields, OTP/2FA, API keys/secrets, UAC prompts)
    if context.is_password:
        return _hit(
            GuiRiskCategory.ACCOUNT_CREDENTIALS,
            "Target control is a password-protected input field (is_password=True).",
        )
    if (
        _matches_red_pattern(_GUI_CREDENTIAL_RE, control_blob)
        or _matches_red_pattern(_GUI_CREDENTIAL_RE, norm_control)
        or _matches_red_pattern(_GUI_CREDENTIAL_RE, window_blob)
        or _GUI_CREDENTIAL_PROCESS_RE.search(context.process_name)
        or (
            context.control_type.strip().lower() in {"edit", "document"}
            and bool(re.search(r"\bpin\b", norm_control, re.IGNORECASE))
        )
    ):
        return _hit(
            GuiRiskCategory.ACCOUNT_CREDENTIALS,
            f"Target '{control_label}' or window '{target_app}' involves credentials, OTP/2FA, "
            "API keys, or UAC authentication.",
        )

    # 2. SYSTEM_SECURITY (firewall, antivirus, admin rights, system auth, dangerous hotkeys)
    hotkey_norm = _normalize_hotkey(context.keys)
    if action_low in {"hotkey", "press_key"} and hotkey_norm in _RED_HOTKEYS:
        return _hit(
            GuiRiskCategory.SYSTEM_SECURITY,
            f"Hotkey '{hotkey_norm}' triggers a privileged or destructive OS operation.",
        )
    if (
        _matches_red_pattern(_GUI_SECURITY_RE, control_blob)
        or _matches_red_pattern(_GUI_SECURITY_RE, norm_control)
        or (
            _matches_red_pattern(_GUI_SECURITY_RE, window_blob)
            and action_low
            in {
                "invoke",
                "click",
                "double_click",
                "right_click",
                "set_value",
                "type",
                "type_text",
                "toggle",
                "press_key",
            }
        )
    ):
        return _hit(
            GuiRiskCategory.SYSTEM_SECURITY,
            f"Control '{control_label}' in '{target_app}' modifies firewall, antivirus, "
            "admin permissions, or system security settings.",
        )

    # 3. FINANCIAL_TRANSACTION (payments, checkout, orders, transfers)
    if _matches_red_pattern(_GUI_FINANCIAL_RE, control_blob) or _matches_red_pattern(
        _GUI_FINANCIAL_RE, norm_control
    ):
        return _hit(
            GuiRiskCategory.FINANCIAL_TRANSACTION,
            f"Control '{control_label}' in '{target_app}' initiates or confirms a financial "
            "transaction.",
        )

    # 4. DESTRUCTIVE_DELETE (permanent delete, empty trash, uninstall, format)
    if _matches_red_pattern(_GUI_DELETE_RE, control_blob) or _matches_red_pattern(
        _GUI_DELETE_RE, norm_control
    ):
        return _hit(
            GuiRiskCategory.DESTRUCTIVE_DELETE,
            f"Control '{control_label}' in '{target_app}' performs destructive deletion, "
            "removal, uninstall, or formatting.",
        )

    # 5. SEND_COMMUNICATION (send email/DM, reply, post, tweet, publish, submit)
    if _matches_red_pattern(_GUI_SEND_RE, control_blob) or _matches_red_pattern(
        _GUI_SEND_RE, norm_control
    ):
        return _hit(
            GuiRiskCategory.SEND_COMMUNICATION,
            f"Control '{control_label}' in '{target_app}' sends or publishes external "
            "communication.",
        )

    # Check payload text for dangerous commands when typing into a terminal/shell window
    if (
        context.payload_text
        and re.search(
            r"\b(?:powershell|pwsh|cmd|terminal|command\s+prompt|bash|wsl)\b",
            norm_window,
            re.IGNORECASE,
        )
        and is_dangerous_command(context.payload_text)
    ):
        return _hit(
            GuiRiskCategory.SYSTEM_SECURITY,
            "Payload text for terminal window matches dangerous command denylist.",
        )

    return GuiIrreversibilityAssessment(
        is_irreversible=False,
        category=None,
        target_app=target_app,
        control_label=control_label,
        reason="",
        prompt="",
    )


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


normalize_action_tokens = _normalize_tokens


def _normalize_hotkey(raw: str) -> str:
    return "+".join(tok.strip().lower() for tok in raw.split("+") if tok.strip())


def _matches_red_pattern(pattern: re.Pattern[str], text: str) -> bool:
    return bool(pattern.search(text) or pattern.search(_normalize_tokens(text)))


def _extract_target_app_window(request: ExecutionRequest) -> tuple[str, str]:
    """Extract target process name and window title from `ExecutionRequest.args`."""
    args = request.args or {}
    tool = request.tool_name.strip().lower()
    gui_or_app_tool = request.tier_level in {1, 2, 3} or tool in {"launch_app", "focus_window"}
    proc = (
        args.get("process_name")
        or args.get("app_name")
        or args.get("executable")
        or args.get("target_app")
        or args.get("app_alias")
        or (args.get("app") if gui_or_app_tool else "")
        or ""
    )
    title = (
        args.get("window_title")
        or args.get("target_window")
        or (args.get("title") if gui_or_app_tool else "")
        or ""
    )
    return str(proc).strip(), str(title).strip()


def _should_check_active_window(request: ExecutionRequest) -> bool:
    """Return True when an action without explicit target window acts on the active window."""
    if request.tier_level in {1, 2, 3}:
        return True
    return request.tool_name.strip().lower() in {
        "focus_window",
        "press_key",
        "hotkey",
        "scroll",
        "write_clipboard",
        "screenshot",
    }


_TIER_RANK: dict[SafetyTier, int] = {
    SafetyTier.GREEN: 0,
    SafetyTier.YELLOW: 1,
    SafetyTier.RED: 2,
}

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


def _gui_context_from_tier2_args(tool: str, args: dict[str, Any]) -> GuiControlContext:
    """Build a `GuiControlContext` from Tier-2 desktop tool arguments for unified checking."""
    raw_coords = None
    if args.get("x") is not None and args.get("y") is not None:
        with contextlib.suppress(TypeError, ValueError):
            raw_coords = (int(args["x"]), int(args["y"]))
    raw_id = args.get("target_id")
    elem_id: int | None = None
    if raw_id is not None:
        with contextlib.suppress(TypeError, ValueError):
            elem_id = int(raw_id)
    return GuiControlContext(
        action_name=tool,
        control_name=str(
            args.get("control_name") or args.get("label") or args.get("target") or ""
        ),
        control_type=str(args.get("control_type") or ""),
        automation_id=str(args.get("automation_id") or ""),
        is_password=bool(args.get("is_password", False)),
        window_title=str(args.get("window_title") or ""),
        process_name=str(args.get("process_name") or ""),
        payload_text=str(args.get("text") or args.get("value") or ""),
        keys=str(args.get("keys") or args.get("key") or ""),
        element_id=elem_id,
        coordinates=raw_coords,
    )


def _is_tier2_yellow_action_safe(tool: str, args: dict[str, Any]) -> bool:
    if bool(args.get("is_password", False)):
        return False
    hotkey_norm = _normalize_hotkey(str(args.get("keys") or args.get("key") or ""))
    if tool in {"hotkey", "press_key"} and hotkey_norm in _RED_HOTKEYS:
        return False
    if tool == "paste_text" and bool(args.get("press_enter")):
        win_blob = _arg_text(args, "window_title", "process_name", "label", "target")
        if _MESSAGING_WINDOW_RE.search(win_blob):
            return False
    arg_blob = _arg_text(
        args,
        "label",
        "target",
        "control_name",
        "automation_id",
        "window_title",
        "process_name",
        "keys",
        "key",
        "text",
        "value",
    )
    if _matches_red_pattern(_UIA_RED_ARG_RE, arg_blob):
        return False
    return not classify_gui_irreversibility(
        _gui_context_from_tier2_args(tool, args)
    ).is_irreversible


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
            if tool in {"gmail_draft", "gmail_label", "calendar_write", "github_draft"}:
                return True
            all_strings = _all_arg_strings(args)
            return not any(
                _SENSITIVE_PATH_RE.search(s)
                or _matches_red_pattern(_TIER0_SENSITIVE_TARGET_RE, s)
                for s in all_strings
            )
        if tool == "whatsapp_desktop_send":
            return bool(args.get("dry_run_draft", False))
        if tool == "launch_app":
            app = str(args.get("app") or args.get("app_alias") or "").strip().lower()
            return app in APP_ALLOWLIST
        return False
    if tier == 1:
        if tool in _TIER1_RED:
            return False
        if tool == "js" and bool(args.get("mutating", True)):
            return False
        if tool == "browser_open_url":
            return not _is_unsafe_browser_url(str(args.get("url") or ""))
        if tool == "browser_close_tab":
            return True
        if tool in _TIER1_YELLOW:
            if _is_messaging_send_browser_action(tool, args):
                return False
            arg_blob = _arg_text(
                args,
                "label",
                "text",
                "aria_label",
                "selector",
                "field_type",
                "input_type",
                "action",
                "action_hint",
                "url",
            )
            if _matches_red_pattern(_BROWSER_RED_ARG_RE, arg_blob):
                return False
        return True
    if tier == 2:
        if tool in _TIER2_RED:
            return False
        if tool in _TIER2_YELLOW:
            return _is_tier2_yellow_action_safe(tool, args)
        return True
    if tier == 3:
        if tool in _TIER3_GREEN:
            return True
        if tool in _TIER3_YELLOW:
            arg_blob = _arg_text(args, "label", "target", "window_title")
            return not _matches_red_pattern(_UIA_RED_ARG_RE, arg_blob)
        return False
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
        default_ttl_seconds: float = DEFAULT_DESKTOP_APPROVAL_TTL_S,
        gui_confirmation_timeout_s: float = DEFAULT_GUI_CONFIRMATION_TIMEOUT_S,
        red_modal: Any | None = None,
        now_fn: Callable[[], datetime] | None = None,
        honeytoken_scanner: HoneytokenScanner | None = None,
        app_trust: AppTrustManager | None = None,
        active_window_provider: Callable[[], Any] | None = None,
    ) -> None:
        self._memory = memory
        self._on_approval_request = on_approval_request
        self._on_approval_resolved = on_approval_resolved
        self._on_toast = on_toast
        self._default_ttl_seconds = float(default_ttl_seconds)
        self._gui_confirmation_timeout_s = max(0.01, float(gui_confirmation_timeout_s))
        self._red_modal = red_modal
        self._honeytoken_scanner = honeytoken_scanner
        self._app_trust: AppTrustManager | None = (
            app_trust if app_trust is not None else AppTrustManager(memory)
        )
        self._active_window_provider = active_window_provider
        self._now_fn = (
            now_fn
            or getattr(memory, "_now", None)
            or (lambda: datetime.now(UTC))
        )
        self._pending_events: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Event]] = {}
        self._pending_tasks: dict[str, asyncio.Task[Any]] = {}
        self._resolved_records: dict[str, ApprovalRecord] = {}
        self._pending_created_waiters: set[asyncio.Event] = set()
        self._descriptor_lock = threading.RLock()
        self._pending_descriptors: dict[str, tuple[CanonicalApprovalDescriptor, str, str]] = {}
        self._consumed_nonces: set[str] = set()
        self._pending_confirmations: dict[str, PendingConfirmation] = {}
        self._confirmation_history: OrderedDict[str, ConfirmationState] = OrderedDict()
        self._user_control_active: bool = False
        self._last_user_control_event: UserControlEvent | None = None
        self._unnamed_coord_opt_outs: set[tuple[str, str]] = set()
        self._unsubscribe = self._memory.register_approval_listener(self._handle_approval_event)

    def allow_unnamed_coordinate_clicks(
        self, *, session_id: str, process_name: str
    ) -> None:
        """Explicitly opt a single (session_id, process_name) pair out of UNKNOWN_TARGET gating."""
        sid = session_id.strip()
        proc = process_name.strip().lower()
        if sid and proc:
            with self._descriptor_lock:
                self._unnamed_coord_opt_outs.add((sid, proc))

    def revoke_unnamed_coordinate_clicks(
        self, *, session_id: str, process_name: str = ""
    ) -> None:
        """Remove a previously granted unnamed-coordinate opt-out."""
        sid = session_id.strip()
        proc = process_name.strip().lower()
        with self._descriptor_lock:
            if proc:
                self._unnamed_coord_opt_outs.discard((sid, proc))
            else:
                self._unnamed_coord_opt_outs = {
                    pair for pair in self._unnamed_coord_opt_outs if pair[0] != sid
                }

    def is_unnamed_coordinate_click_allowed(
        self, *, session_id: str, process_name: str
    ) -> bool:
        """Return True only when an explicit scoped session+app opt-out is active."""
        sid = session_id.strip()
        proc = process_name.strip().lower()
        if not sid or not proc:
            return False
        with self._descriptor_lock:
            return (sid, proc) in self._unnamed_coord_opt_outs

    @property
    def consumed_nonces(self) -> frozenset[str]:
        """Single-use approval nonces already verified and consumed at the sink."""
        with self._descriptor_lock:
            return frozenset(self._consumed_nonces)

    @property
    def pending_confirmations(self) -> dict[str, PendingConfirmation]:
        """Return currently paused GUI `PENDING_CONFIRMATION` records."""
        with self._descriptor_lock:
            return dict(self._pending_confirmations)

    def confirmation_state(self, request_id: str) -> ConfirmationState:
        """Return current or final `ConfirmationState` for a GUI confirmation `request_id`."""
        with self._descriptor_lock:
            active = self._pending_confirmations.get(request_id)
            if active is not None:
                return active.state
            return self._confirmation_history.get(request_id, ConfirmationState.IDLE)

    def _record_confirmation_history(self, request_id: str, state: ConfirmationState) -> None:
        with self._descriptor_lock:
            self._confirmation_history[request_id] = state
            self._confirmation_history.move_to_end(request_id)
            while len(self._confirmation_history) > _MAX_CONFIRMATION_HISTORY:
                self._confirmation_history.popitem(last=False)

    def evaluate_dangerous_command(self, command: str) -> None:
        """Enforce fail-closed denylist on shell/command strings."""
        check_dangerous_command(command)

    @property
    def app_trust(self) -> AppTrustManager | None:
        """Return attached `AppTrustManager`."""
        return self._app_trust

    def set_app_trust(self, manager: AppTrustManager | None) -> None:
        """Attach or replace the `AppTrustManager` consulted by `SafetyGate`."""
        self._app_trust = manager

    def set_active_window_provider(
        self, provider: Callable[[], Any] | None
    ) -> None:
        """Attach or clear a callback returning active `(process_name, window_title)`."""
        self._active_window_provider = provider

    def _resolve_active_window_pair(self) -> tuple[str, str]:
        if self._active_window_provider is None:
            return "", ""
        try:
            raw = self._active_window_provider()
        except Exception as exc:
            raise SafetyError(
                "APP_TRUST_CHECK_FAILED",
                f"Active window lookup failed (fail-closed): {exc}",
            ) from exc
        if raw is None:
            return "", ""
        if isinstance(raw, (tuple, list)):
            proc = str(raw[0] or "").strip() if len(raw) > 0 else ""
            title = str(raw[1] or "").strip() if len(raw) > 1 else ""
            return proc, title
        if isinstance(raw, dict):
            return (
                str(raw.get("process_name") or "").strip(),
                str(raw.get("window_title") or raw.get("title") or "").strip(),
            )
        return (
            str(getattr(raw, "process_name", "") or "").strip(),
            str(getattr(raw, "window_title", None) or getattr(raw, "title", "") or "").strip(),
        )

    def evaluate_app_trust(
        self,
        *,
        process_name: str = "",
        window_title: str = "",
        check_active: bool = False,
    ) -> AppTrustPolicy:
        """Evaluate per-app trust policy fail-closed for provided or active window."""
        if self._app_trust is None:
            raise SafetyError(
                "APP_TRUST_CHECK_FAILED",
                "AppTrustManager is unavailable (fail-closed).",
            )
        proc = str(process_name or "").strip()
        title = str(window_title or "").strip()
        if not proc and not title and check_active:
            proc, title = self._resolve_active_window_pair()
        try:
            return self._app_trust.evaluate(process_name=proc, window_title=title)
        except Exception as exc:
            raise SafetyError(
                "APP_TRUST_CHECK_FAILED",
                f"App trust policy evaluation failed (fail-closed): {exc}",
            ) from exc

    def _enforce_app_trust_for_request(
        self, request: ExecutionRequest, *, audit_block: bool = True
    ) -> AppTrustPolicy:
        proc, title = _extract_target_app_window(request)
        policy = self.evaluate_app_trust(
            process_name=proc,
            window_title=title,
            check_active=_should_check_active_window(request),
        )
        if not policy.act_allowed:
            if audit_block:
                self._memory.log_audit(
                    "app_trust_blocked",
                    request.source,
                    {
                        "tool_name": request.tool_name,
                        "tier_level": request.tier_level,
                        **policy.to_dict(),
                    },
                )
            raise AppTrustBlockedError(
                f"Action '{request.tool_name}' blocked by app trust policy: {policy.reason}",
                policy=policy,
            )
        return policy

    @staticmethod
    def _apply_always_ask_assessment(
        context: GuiControlContext,
        assessment: GuiIrreversibilityAssessment,
        policy: AppTrustPolicy,
    ) -> GuiIrreversibilityAssessment:
        if not policy.always_ask or (
            assessment.is_irreversible and assessment.category is not None
        ):
            return assessment
        reason = f"App trust policy 'always_ask' requires Red confirmation: {policy.reason}"
        return GuiIrreversibilityAssessment(
            is_irreversible=True,
            category=GuiRiskCategory.SYSTEM_SECURITY,
            target_app=assessment.target_app,
            control_label=assessment.control_label,
            reason=reason,
            prompt=_build_confirmation_prompt(
                category=GuiRiskCategory.SYSTEM_SECURITY,
                action_name=context.action_name,
                control_label=assessment.control_label,
                target_app=assessment.target_app,
                reason=reason,
            ),
        )

    def classify_gui_action(self, context: GuiControlContext) -> GuiIrreversibilityAssessment:
        """Run the Stage 15 GUI Irreversibility Classifier on control/window metadata."""
        opted_out = self.is_unnamed_coordinate_click_allowed(
            session_id=context.session_id,
            process_name=context.process_name,
        )
        return classify_gui_irreversibility(
            context, allow_unnamed_coordinate_clicks=opted_out
        )

    def confirm_gui_action(
        self,
        request_id: str,
        *,
        approved: bool,
        source: str = "ui",
    ) -> ApprovalRecord:
        """Explicitly approve or deny a `PENDING_CONFIRMATION` GUI action via voice or UI."""
        norm_source = source.strip().lower() or "ui"
        decision = "approve" if approved else "deny"
        with self._descriptor_lock:
            pending = self._pending_confirmations.get(request_id)
            if pending is not None:
                pending.decision_source = norm_source
                pending.state = (
                    ConfirmationState.APPROVED if approved else ConfirmationState.DENIED
                )
        return self.resolve_approval(request_id, decision=decision)

    def _build_pending_gui_confirmation(
        self,
        context: GuiControlContext,
        assessment: GuiIrreversibilityAssessment,
        *,
        mode: str,
        effective_ttl: float,
    ) -> tuple[
        ApprovalRecord,
        PendingConfirmation,
        CanonicalApprovalDescriptor,
        str,
        str,
        ExecutionRequest,
        dict[str, Any],
    ]:
        category = assessment.category or GuiRiskCategory.SYSTEM_SECURITY
        safe_args: dict[str, Any] = {
            "action_name": context.action_name,
            "control_name": context.control_name,
            "control_type": context.control_type,
            "automation_id": context.automation_id,
            "is_password": context.is_password,
            "window_title": context.window_title,
            "process_name": context.process_name,
            "mode": mode,
        }
        record = self._memory.create_pending_approval(
            session_id=context.session_id,
            tier="red",
            action=f"gui:{context.action_name}",
            summary=assessment.prompt,
            details={
                "tier_level": 2,
                "source": f"gui_{mode}",
                "category": category.value,
                "target_app": assessment.target_app,
                "control_label": assessment.control_label,
                "reason": assessment.reason,
                "args": safe_args,
                "reversible": False,
            },
            ttl_seconds=effective_ttl,
        )
        pending = PendingConfirmation(
            request_id=record.request_id,
            state=ConfirmationState.PENDING_CONFIRMATION,
            category=category,
            target_app=assessment.target_app,
            control_label=assessment.control_label,
            reason=assessment.reason,
            prompt=assessment.prompt,
            mode=mode,
            created_at=self._now_fn().isoformat(),
            expires_at=record.expires_at,
        )
        nonce = secrets.token_hex(16)
        descriptor = build_canonical_approval_descriptor(
            request_id=record.request_id,
            action=record.action,
            resolved_args=safe_args,
            details=record.details,
            session_id=context.session_id,
            nonce=nonce,
            expires_at=record.expires_at,
        )
        issued_digest = compute_approval_digest(descriptor)
        digest_prefix = format_digest_prefix(issued_digest)
        with self._descriptor_lock:
            self._pending_descriptors[record.request_id] = (descriptor, issued_digest, nonce)
            self._pending_confirmations[record.request_id] = pending
            self._record_confirmation_history(
                record.request_id, ConfirmationState.PENDING_CONFIRMATION
            )
        req = ExecutionRequest(
            tool_name=record.action,
            tier_level=2,
            args=safe_args,
            session_id=context.session_id,
            source=f"gui_{mode}",
            summary=assessment.prompt,
        )
        card_payload: dict[str, Any] = {
            **pending.to_payload(),
            "session_id": record.session_id,
            "tier": record.tier,
            "action": record.action,
            "summary": assessment.prompt,
            "details": record.details,
            "approval_digest": issued_digest,
            "digest_prefix": digest_prefix,
            "nonce": nonce,
        }
        return (record, pending, descriptor, issued_digest, nonce, req, card_payload)

    async def stage_gui_confirmation(
        self,
        context: GuiControlContext,
        *,
        assessment: GuiIrreversibilityAssessment | None = None,
        mode: str = "background",
        timeout_s: float | None = None,
        on_confirmation_prompt: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
    ) -> dict[str, Any]:
        """Stage a non-blocking `PENDING_CONFIRMATION` card for external callers (e.g. MCP)."""
        if self._user_control_active:
            from sushi.body.user_control import UserControlInterruptError

            raise UserControlInterruptError(
                "USER_CONTROL active: automated execution halted until user resumes control.",
                event=self._last_user_control_event,
            )
        safe_payload = "[REDACTED]" if context.is_password else context.payload_text
        self.enforce_no_honeytokens(
            {
                "action": context.action_name,
                "control_name": context.control_name,
                "window_title": context.window_title,
                "payload": safe_payload,
            },
            source=f"gui_input:{context.action_name}",
        )
        trust_policy = self.evaluate_app_trust(
            process_name=context.process_name,
            window_title=context.window_title,
            check_active=True,
        )
        if not trust_policy.act_allowed:
            self._memory.log_audit(
                "app_trust_blocked",
                f"gui_{mode}",
                {"action": context.action_name, **trust_policy.to_dict()},
            )
            raise AppTrustBlockedError(
                f"GUI action '{context.action_name}' blocked by app trust policy: "
                f"{trust_policy.reason}",
                policy=trust_policy,
            )
        eff_assess = assessment or self._apply_always_ask_assessment(
            context, self.classify_gui_action(context), trust_policy
        )
        if not eff_assess.is_irreversible:
            raise SafetyError(
                "NOT_IRREVERSIBLE",
                f"Action '{context.action_name}' does not require Red confirmation.",
            )
        effective_ttl = (
            self._gui_confirmation_timeout_s if timeout_s is None else max(0.01, float(timeout_s))
        )
        record, _pending, _descriptor, _digest, _nonce, _req, card_payload = (
            self._build_pending_gui_confirmation(
                context,
                eff_assess,
                mode=mode,
                effective_ttl=effective_ttl,
            )
        )
        from sushi.safety.humanize import humanize_action

        human_info = humanize_action(
            context.action_name,
            {
                "label": card_payload.get("control_label") or "",
                "window_title": context.window_title or "",
            },
            fallback_summary=str(card_payload.get("prompt") or eff_assess.prompt),
        )
        approval_event = {
            **card_payload,
            "type": "approval_request",
            "event": "gui_confirmation_required",
            "tier": SafetyTier.RED.value,
            "action": (
                f"{context.action_name}:"
                f"{card_payload.get('control_label') or context.window_title or 'gui'}"
            ),
            "summary": str(card_payload.get("prompt") or eff_assess.prompt),
            "human": human_info.to_dict(),
            "tool_name": context.action_name,
        }
        try:
            await self._emit(on_confirmation_prompt, card_payload)
            await self._emit(self._on_approval_request, approval_event)
            await self._emit(self._on_toast, eff_assess.prompt, SafetyTier.RED)
        except Exception:
            self._memory.expire_approval(record.request_id)
            self._record_confirmation_history(record.request_id, ConfirmationState.DENIED)
            with self._descriptor_lock:
                self._pending_descriptors.pop(record.request_id, None)
                self._pending_confirmations.pop(record.request_id, None)
            raise
        return card_payload

    async def gate_gui_action(
        self,
        context: GuiControlContext,
        executor: Callable[[], Awaitable[Any] | Any],
        *,
        mode: str = "background",
        timeout_s: float | None = None,
        on_confirmation_prompt: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
        consent_overlay: ConsentOverlayProtocol | None = None,
        user_control_monitor: UserControlMonitor | None = None,
    ) -> ExecutionResult:
        """Inspect GUI irreversibility before executing any BACKGROUND or DRIVE action."""
        if self._user_control_active:
            from sushi.body.user_control import UserControlInterruptError

            raise UserControlInterruptError(
                "USER_CONTROL active: automated execution halted until user resumes control.",
                event=self._last_user_control_event,
            )

        # Redact password payloads before honeytoken/audit propagation when is_password=True
        safe_payload = "[REDACTED]" if context.is_password else context.payload_text
        self.enforce_no_honeytokens(
            {
                "action": context.action_name,
                "control_name": context.control_name,
                "window_title": context.window_title,
                "payload": safe_payload,
            },
            source=f"gui_input:{context.action_name}",
        )
        trust_policy = self.evaluate_app_trust(
            process_name=context.process_name,
            window_title=context.window_title,
            check_active=True,
        )
        if not trust_policy.act_allowed:
            self._memory.log_audit(
                "app_trust_blocked",
                f"gui_{mode}",
                {"action": context.action_name, **trust_policy.to_dict()},
            )
            raise AppTrustBlockedError(
                f"GUI action '{context.action_name}' blocked by app trust policy: "
                f"{trust_policy.reason}",
                policy=trust_policy,
            )

        assessment = self._apply_always_ask_assessment(
            context, self.classify_gui_action(context), trust_policy
        )
        if not assessment.is_irreversible or assessment.category is None:
            output = await self._invoke_executor(executor)
            self.enforce_no_honeytokens(output, source=f"gui_output:{context.action_name}")
            return ExecutionResult(
                ok=True,
                tier_level=2,
                safety_tier=SafetyTier.YELLOW,
                output=output,
                evidence={
                    "action_name": context.action_name,
                    "mode": mode,
                    "target_app": assessment.target_app,
                    "control_label": assessment.control_label,
                    "reversible": True,
                },
            )

        effective_ttl = (
            self._gui_confirmation_timeout_s if timeout_s is None else max(0.01, float(timeout_s))
        )
        record, _pending, descriptor, issued_digest, nonce, req, card_payload = (
            self._build_pending_gui_confirmation(
                context,
                assessment,
                mode=mode,
                effective_ttl=effective_ttl,
            )
        )
        loop = asyncio.get_running_loop()
        wait_event = asyncio.Event()
        self._pending_events[record.request_id] = (loop, wait_event)
        cur_task = asyncio.current_task()
        if cur_task is not None:
            self._pending_tasks[record.request_id] = cur_task
        for waiter in list(self._pending_created_waiters):
            waiter.set()
        from sushi.safety.humanize import humanize_action

        human_info = humanize_action(
            context.action_name,
            {
                "label": card_payload.get("control_label") or "",
                "window_title": context.window_title or "",
            },
            fallback_summary=str(card_payload.get("prompt") or assessment.prompt),
        )
        approval_event = {
            **card_payload,
            "type": "approval_request",
            "event": "gui_confirmation_required",
            "tier": SafetyTier.RED.value,
            "action": (
                f"{context.action_name}:"
                f"{card_payload.get('control_label') or context.window_title or 'gui'}"
            ),
            "summary": str(card_payload.get("prompt") or assessment.prompt),
            "human": human_info.to_dict(),
            "tool_name": context.action_name,
        }
        try:
            try:
                await self._emit(on_confirmation_prompt, card_payload)
                await self._emit(self._on_approval_request, approval_event)
                await self._emit(self._on_toast, assessment.prompt, SafetyTier.RED)
            except Exception:
                self._memory.expire_approval(record.request_id)
                self._record_confirmation_history(record.request_id, ConfirmationState.DENIED)
                raise

            modal_digest = ""
            try:
                modal_digest = await self._await_red_decision(
                    record=record,
                    request=req,
                    summary=assessment.prompt,
                    descriptor=descriptor,
                    wait_event=wait_event,
                    effective_ttl=effective_ttl,
                )
            except TimeoutError as exc:
                expired_rec = self._memory.expire_approval(record.request_id)
                if expired_rec.status == "approved":
                    self._record_confirmation_history(record.request_id, ConfirmationState.APPROVED)
                    return await self._execute_verified_red_action(
                        request=req,
                        record=expired_rec,
                        issued_digest=issued_digest,
                        nonce=nonce,
                        modal_digest=modal_digest,
                        reversible=False,
                        executor=executor,
                    )
                if expired_rec.status == "expired":
                    self._record_confirmation_history(
                        record.request_id, ConfirmationState.TIMED_OUT
                    )
                    await self._emit(self._on_approval_resolved, expired_rec)
                    raise ApprovalTimeoutError(
                        f"GUI confirmation '{assessment.prompt}' timed out after {effective_ttl}s "
                        "(fail-closed DENY)."
                    ) from exc
                self._record_confirmation_history(record.request_id, ConfirmationState.DENIED)
                raise ApprovalDeniedError(
                    f"GUI confirmation '{assessment.prompt}' denied (status={expired_rec.status})."
                ) from exc
            except asyncio.CancelledError:
                self._memory.expire_approval(record.request_id)
                self._record_confirmation_history(record.request_id, ConfirmationState.DENIED)
                raise

            resolved = self._resolved_records.get(record.request_id)
            if resolved is None:
                self._record_confirmation_history(record.request_id, ConfirmationState.TIMED_OUT)
                raise ApprovalTimeoutError(
                    f"GUI confirmation '{assessment.prompt}' resolved without record (fail-closed)."
                )
            if resolved.status == "approved":
                self._record_confirmation_history(record.request_id, ConfirmationState.APPROVED)
                return await self._execute_verified_red_action(
                    request=req,
                    record=resolved,
                    issued_digest=issued_digest,
                    nonce=nonce,
                    modal_digest=modal_digest,
                    reversible=False,
                    executor=executor,
                )
            if resolved.status == "expired":
                self._record_confirmation_history(record.request_id, ConfirmationState.TIMED_OUT)
                raise ApprovalTimeoutError(
                    f"GUI confirmation '{assessment.prompt}' expired (fail-closed DENY)."
                )
            self._record_confirmation_history(record.request_id, ConfirmationState.DENIED)
            raise ApprovalDeniedError(
                f"GUI confirmation '{assessment.prompt}' was denied (status={resolved.status})."
            )
        finally:
            self._pending_tasks.pop(record.request_id, None)
            self._pending_events.pop(record.request_id, None)
            self._resolved_records.pop(record.request_id, None)
            with self._descriptor_lock:
                self._pending_descriptors.pop(record.request_id, None)
                self._pending_confirmations.pop(record.request_id, None)

    def verify_and_consume_sink_approval(
        self,
        *,
        request_id: str,
        action: str,
        resolved_args: dict[str, Any],
        details: dict[str, Any],
        session_id: str,
        expires_at: str,
        nonce: str,
        expected_digest: str,
        modal_digest: str = "",
    ) -> str:
        """Atomically verify canonical digest, non-expired TTL, and consume single-use nonce."""
        with self._descriptor_lock:
            entry = self._pending_descriptors.get(request_id)
            if entry is None:
                raise ApprovalDeniedError(
                    f"Approval descriptor missing or already consumed for '{request_id}'."
                )
            _issued_desc, issued_digest, issued_nonce = entry
            if not nonce or not hmac.compare_digest(nonce, issued_nonce):
                raise ApprovalDeniedError("Approval nonce mismatch (fail-closed).")
            if issued_nonce in self._consumed_nonces:
                raise ApprovalDeniedError("Approval nonce replay rejected (fail-closed).")
            if expected_digest and not hmac.compare_digest(expected_digest, issued_digest):
                raise ApprovalDeniedError("Issued approval digest mismatch (fail-closed).")
            if modal_digest and not hmac.compare_digest(modal_digest, issued_digest):
                raise ApprovalDeniedError("Modal approval digest mismatch (fail-closed).")
            if expires_at:
                exp_dt = datetime.fromisoformat(expires_at)
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=UTC)
                if exp_dt <= self._now_fn():
                    raise ApprovalTimeoutError(
                        f"Red-tier approval '{request_id}' expired at sink (fail-closed)."
                    )
            sink_desc = build_canonical_approval_descriptor(
                request_id=request_id,
                action=action,
                resolved_args=resolved_args,
                details=details,
                session_id=session_id,
                nonce=issued_nonce,
                expires_at=expires_at,
            )
            sink_digest = compute_approval_digest(sink_desc)
            if not hmac.compare_digest(sink_digest, issued_digest):
                raise ApprovalDeniedError(
                    "Sink-side canonical approval digest mismatch "
                    "(post-approval argument tampering rejected fail-closed)."
                )
            self._consumed_nonces.add(issued_nonce)
            self._pending_descriptors.pop(request_id, None)
            return sink_digest

    async def _execute_verified_red_action(
        self,
        *,
        request: ExecutionRequest,
        record: ApprovalRecord,
        issued_digest: str,
        nonce: str,
        modal_digest: str,
        reversible: bool,
        executor: Callable[[], Awaitable[Any] | Any],
    ) -> ExecutionResult:
        verified_digest = self.verify_and_consume_sink_approval(
            request_id=record.request_id,
            action=request.tool_name,
            resolved_args=request.args,
            details=record.details,
            session_id=request.session_id,
            expires_at=record.expires_at,
            nonce=nonce,
            expected_digest=issued_digest,
            modal_digest=modal_digest,
        )
        output = await self._invoke_executor(executor)
        self.enforce_no_honeytokens(output, source=f"tool_output:{request.tool_name}")
        return ExecutionResult(
            ok=True,
            tier_level=request.tier_level,
            safety_tier=SafetyTier.RED,
            output=output,
            evidence={
                "tool_name": request.tool_name,
                "request_id": record.request_id,
                "status": record.status,
                "reversible": reversible,
                "approval_digest": verified_digest,
            },
        )

    def set_honeytoken_scanner(self, scanner: HoneytokenScanner | None) -> None:
        """Attach or replace the pre-inference / tool-output honeytoken scanner."""
        self._honeytoken_scanner = scanner

    def enforce_no_honeytokens(self, payload: Any, *, source: str = "context") -> None:
        """Fail closed (`HONEYTOKEN_DETECTED`) if any planted decoy token appears."""
        scanner = self._honeytoken_scanner
        if scanner is None:
            return
        hits = scanner.scan_value(payload)
        if not hits:
            return
        self._memory.log_audit(
            "honeytoken_detected",
            source,
            {"labels": hits},
        )
        raise HoneytokenDetectedError(
            f"Decoy honeytoken detected in {source} (labels={','.join(hits)}); failing closed."
        )

    @property
    def user_control_active(self) -> bool:
        """Return True when human physical takeover (`USER_CONTROL`) has interrupted actuation."""
        return self._user_control_active

    @property
    def last_user_control_event(self) -> UserControlEvent | None:
        """Return the latest physical takeover telemetry event, if any."""
        return self._last_user_control_event

    def record_user_control(self, event: UserControlEvent) -> None:
        """Transition gate state into `USER_CONTROL` after physical user interrupt."""
        self._user_control_active = True
        self._last_user_control_event = event

    def clear_user_control(self) -> None:
        """Reset `USER_CONTROL` state before resuming automated execution."""
        self._user_control_active = False
        self._last_user_control_event = None

    def clear_stop_latch(self, *, reason: str = "explicit_resume") -> bool:
        """Explicitly clear `USER_CONTROL` / emergency stop latch; returns prior state."""
        was_active = self._user_control_active
        self.clear_user_control()
        if was_active:
            logger.info("safety_gate.stop_latch_cleared reason=%s", reason)
        return was_active

    @property
    def pending_event_count(self) -> int:
        """Number of currently suspended Red-tier approval waiters (for leak assertions)."""
        return len(self._pending_events)

    def is_task_awaiting_approval(self, task: asyncio.Task[Any]) -> bool:
        """Return True if `task` is currently suspended inside a Red-tier approval wait."""
        return task in self._pending_tasks.values()

    def find_pending_request_id(self, task: asyncio.Task[Any]) -> str | None:
        """Return exact pending `request_id` bound to `task`, or None."""
        for req_id, pending_task in list(self._pending_tasks.items()):
            if pending_task is task and req_id in self._pending_events:
                return req_id
        return None

    async def wait_for_pending_request_id(self, task: asyncio.Task[Any]) -> str | None:
        """Wait until `task` registers a pending Red-tier `request_id` or finishes."""
        req_id = self.find_pending_request_id(task)
        if req_id is not None or task.done():
            return req_id
        waiter = asyncio.Event()
        self._pending_created_waiters.add(waiter)

        def _wake_on_done(_t: asyncio.Task[Any]) -> None:
            waiter.set()

        task.add_done_callback(_wake_on_done)
        try:
            while not task.done():
                req_id = self.find_pending_request_id(task)
                if req_id is not None:
                    return req_id
                waiter.clear()
                req_id = self.find_pending_request_id(task)
                if req_id is not None or task.done():
                    return req_id
                await waiter.wait()
            return self.find_pending_request_id(task)
        finally:
            self._pending_created_waiters.discard(waiter)

    def resolve_approval(self, request_id: str, *, decision: str) -> ApprovalRecord:
        """Resolve an active Red-tier approval record cleanly via owned memory store."""
        return self._memory.resolve_approval(request_id, decision=decision)

    def close(self) -> None:
        """Detach the approval listener and wake any pending Red waiters fail-closed."""
        self._unsubscribe()
        with self._descriptor_lock:
            for req_id, pending in list(self._pending_confirmations.items()):
                if pending.state == ConfirmationState.PENDING_CONFIRMATION:
                    pending.state = ConfirmationState.DENIED
                    self._record_confirmation_history(req_id, ConfirmationState.DENIED)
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
        with self._descriptor_lock:
            pending = self._pending_confirmations.get(record.request_id)
            if pending is not None:
                if record.status == "approved":
                    new_state = ConfirmationState.APPROVED
                elif record.status == "expired":
                    new_state = ConfirmationState.TIMED_OUT
                else:
                    new_state = ConfirmationState.DENIED
                pending.state = new_state
                self._record_confirmation_history(record.request_id, new_state)
        entry = self._pending_events.get(record.request_id)
        if entry is None:
            if record.status != "pending":
                with self._descriptor_lock:
                    self._pending_confirmations.pop(record.request_id, None)
                    self._pending_descriptors.pop(record.request_id, None)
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
        proc, title = _extract_target_app_window(request)
        try:
            trust_policy = self.evaluate_app_trust(
                process_name=proc,
                window_title=title,
                check_active=_should_check_active_window(request),
            )
        except SafetyError:
            return SafetyTier.RED
        if not trust_policy.act_allowed or trust_policy.always_ask:
            return SafetyTier.RED

        tool = request.tool_name.strip().lower()
        tier = request.tier_level
        args = request.args

        if tool in {"schedule_cron", "schedule_trigger"} and bool(args.get("mutating")):
            return SafetyTier.RED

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
            if tool == "whatsapp_desktop_send":
                return (
                    SafetyTier.YELLOW
                    if bool(args.get("dry_run_draft", False))
                    else SafetyTier.RED
                )
            if tool in _TIER0_RED:
                return SafetyTier.RED
            if tool == "launch_app":
                app = str(args.get("app") or args.get("app_alias") or "").strip().lower()
                return SafetyTier.YELLOW if app in APP_ALLOWLIST else SafetyTier.RED
            if tool == "press_key":
                combo = str(args.get("keys") or args.get("key") or "").strip().lower()
                if combo in _RED_HOTKEYS:
                    return SafetyTier.RED
                return SafetyTier.YELLOW
            if tool in _TIER0_GREEN:
                all_strings = _all_arg_strings(args)
                if any(_SENSITIVE_PATH_RE.search(s) for s in all_strings):
                    return SafetyTier.RED
                return SafetyTier.GREEN
            if tool in _TIER0_YELLOW:
                if bool(args.get("overwrite")):
                    return SafetyTier.RED
                if tool == "browser_open_url":
                    raw_url = str(args.get("url") or "").strip()
                    if raw_url:
                        parsed_url = urlparse(raw_url)
                        if parsed_url.scheme.lower() not in {"http", "https"}:
                            return SafetyTier.RED
                        if _BROWSER_DANGEROUS_EXT_RE.search(raw_url) or _SENSITIVE_PATH_RE.search(
                            raw_url
                        ):
                            return SafetyTier.RED
                        if _matches_red_pattern(_BROWSER_RED_ARG_RE, raw_url):
                            return SafetyTier.RED
                    return SafetyTier.YELLOW
                if tool in {"gmail_draft", "gmail_label", "calendar_write", "github_draft"}:
                    return SafetyTier.YELLOW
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
            if tool == "browser_close_tab":
                return (
                    SafetyTier.GREEN
                    if bool(args.get("opened_by_sushi", False))
                    else SafetyTier.YELLOW
                )
            if tool == "browser_open_url":
                raw_url = str(args.get("url") or "").strip()
                if _is_unsafe_browser_url(raw_url):
                    return SafetyTier.RED
                return SafetyTier.GREEN
            if tool in _TIER1_GREEN:
                return SafetyTier.GREEN
            if tool in _TIER1_YELLOW:
                if _is_messaging_send_browser_action(tool, args):
                    return SafetyTier.RED
                if tool == "click_at_xy":
                    has_named_target = bool(
                        str(
                            args.get("control_name")
                            or args.get("automation_id")
                            or args.get("label")
                            or args.get("target")
                            or ""
                        ).strip()
                    )
                    if not has_named_target and not self.is_unnamed_coordinate_click_allowed(
                        session_id=request.session_id,
                        process_name=proc,
                    ):
                        return SafetyTier.RED
                if tool == "goto_url":
                    raw_url = str(args.get("url") or "").strip()
                    if _is_unsafe_browser_url(raw_url):
                        return SafetyTier.RED
                arg_blob = _arg_text(
                    args,
                    "label",
                    "text",
                    "aria_label",
                    "selector",
                    "field_type",
                    "input_type",
                    "action",
                    "action_hint",
                    "url",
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
                if not _is_tier2_yellow_action_safe(tool, args):
                    return SafetyTier.RED
                return SafetyTier.YELLOW
            return SafetyTier.RED

        if tier == 3:
            if tool in _TIER3_GREEN:
                return SafetyTier.GREEN
            if tool in _TIER3_YELLOW:
                arg_blob = _arg_text(args, "label", "target", "window_title")
                if _matches_red_pattern(_UIA_RED_ARG_RE, arg_blob):
                    return SafetyTier.RED
                return SafetyTier.YELLOW
            return SafetyTier.RED

        return SafetyTier.RED

    @staticmethod
    def classify_request(request: ExecutionRequest) -> SafetyTier:
        """Pure classification helper for standalone Tier 3 / preview safety checks."""
        tier = int(request.tier_level)
        tool = request.tool_name.strip().lower()
        args = request.args or {}
        if not is_reversible_action(request):
            return SafetyTier.RED
        if tier == 3:
            if tool in _TIER3_GREEN:
                return SafetyTier.GREEN
            if tool in _TIER3_YELLOW:
                arg_blob = _arg_text(args, "label", "target", "window_title")
                if _matches_red_pattern(_UIA_RED_ARG_RE, arg_blob):
                    return SafetyTier.RED
                return SafetyTier.YELLOW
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

    def _raise_yellow_abort(
        self,
        summary: str,
        user_control_monitor: UserControlMonitor | None,
    ) -> None:
        if user_control_monitor is not None and user_control_monitor.triggered_event is not None:
            from sushi.body.user_control import UserControlInterruptError

            ev = user_control_monitor.triggered_event
            self.record_user_control(ev)
            raise UserControlInterruptError(
                f"USER_CONTROL_TAKEN ({ev.reason}) aborted Amber action '{summary}'.",
                event=ev,
            )
        raise ApprovalDeniedError(f"Amber action '{summary}' aborted by user.")

    async def _invoke_executor(self, executor: Callable[[], Awaitable[Any] | Any]) -> Any:
        result = executor()
        if inspect.isawaitable(result):
            return await result
        return result

    async def _await_red_decision(
        self,
        *,
        record: ApprovalRecord,
        request: ExecutionRequest,
        summary: str,
        descriptor: CanonicalApprovalDescriptor,
        wait_event: asyncio.Event,
        effective_ttl: float,
    ) -> str:
        modal_digest = ""
        if self._red_modal is None:
            await asyncio.wait_for(wait_event.wait(), timeout=effective_ttl)
            return modal_digest

        wait_task = asyncio.create_task(
            wait_event.wait(),
            name=f"safety-wait-{record.request_id}",
        )
        modal_kwargs: dict[str, Any] = {
            "action": request.tool_name,
            "summary": summary,
            "timeout_s": effective_ttl,
        }
        if "descriptor" in inspect.signature(self._red_modal.prompt_approval).parameters:
            modal_kwargs["descriptor"] = descriptor
        modal_task = asyncio.create_task(
            self._red_modal.prompt_approval(
                record.request_id,
                **modal_kwargs,
            ),
            name=f"safety-modal-{record.request_id}",
        )
        started_wait = asyncio.get_running_loop().time()
        try:
            done, _ = await asyncio.wait(
                {wait_task, modal_task},
                timeout=effective_ttl,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                raise TimeoutError
            if wait_task in done:
                if not modal_task.done():
                    modal_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await modal_task
                await wait_task
            else:
                modal_res = await modal_task
                decision = str(getattr(modal_res, "decision", "deny")).lower()
                modal_digest = str(getattr(modal_res, "digest", "") or "")
                if decision == "unavailable":
                    # Native Win32 modal could not be created; keep the PWA approval card live
                    # for the remaining TTL instead of prematurely auto-denying.
                    elapsed = asyncio.get_running_loop().time() - started_wait
                    remaining = max(0.05, effective_ttl - elapsed)
                    logger.warning(
                        "safety_gate.native_modal_unavailable request_id=%s remaining_s=%.1f",
                        record.request_id,
                        remaining,
                    )
                    await asyncio.wait_for(wait_task, timeout=remaining)
                elif decision in ("approve", "deny"):
                    with contextlib.suppress(Exception):
                        resolved_rec = self.resolve_approval(record.request_id, decision=decision)
                        await self._emit(self._on_approval_resolved, resolved_rec)
                    await asyncio.wait_for(wait_task, timeout=1.0)
                else:
                    raise TimeoutError
        finally:
            for pending_t in (wait_task, modal_task):
                if not pending_t.done():
                    pending_t.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await pending_t
        return modal_digest

    async def gate_and_execute(
        self,
        request: ExecutionRequest,
        executor: Callable[[], Awaitable[Any] | Any],
        *,
        countdown_s: float = 0.0,
        abort_event: asyncio.Event | None = None,
        confirm_event: asyncio.Event | None = None,
        ttl_seconds: float | None = None,
        min_tier: SafetyTier | None = None,
        consent_overlay: ConsentOverlayProtocol | None = None,
        user_control_monitor: UserControlMonitor | None = None,
    ) -> ExecutionResult:
        """Enforce Green/Yellow/Red safety policy around `executor`."""
        if self._user_control_active:
            from sushi.body.user_control import UserControlInterruptError

            raise UserControlInterruptError(
                "USER_CONTROL active: automated execution halted until user resumes control.",
                event=self._last_user_control_event,
            )
        self.enforce_no_honeytokens(
            {"tool": request.tool_name, "summary": request.summary, "args": request.args},
            source=f"tool_input:{request.tool_name}",
        )
        tool_lower = request.tool_name.strip().lower()
        if tool_lower in {"run_shell", "powershell", "cmd"}:
            cmd_str = str(request.args.get("command") or request.args.get("cmd") or "")
            self.evaluate_dangerous_command(cmd_str)

        trust_policy = self._enforce_app_trust_for_request(request)

        effective_ttl = (
            self._default_ttl_seconds if ttl_seconds is None else float(ttl_seconds)
        )
        reversible = is_reversible_action(request)
        safety_tier = self.classify(request)
        if not reversible or trust_policy.always_ask:
            safety_tier = SafetyTier.RED
        if min_tier is not None and _TIER_RANK[min_tier] > _TIER_RANK[safety_tier]:
            safety_tier = min_tier
        summary = request.summary.strip() or f"Tier {request.tier_level}: {request.tool_name}"

        if tool_lower in _TIER0_FILE_MUTATION_TOOLS:
            for candidate_path in _all_arg_strings(request.args):
                if targets_protected_prefix_or_file(candidate_path):
                    raise SafetyError(
                        "PROTECTED_PATH_BLOCKED",
                        f"Action '{request.tool_name}' targeting protected path "
                        f"'{candidate_path}' is blocked.",
                    )

        if safety_tier == SafetyTier.GREEN:
            output = await self._invoke_executor(executor)
            self.enforce_no_honeytokens(output, source=f"tool_output:{request.tool_name}")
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

            effective_abort = abort_event
            if user_control_monitor is not None and effective_abort is None:
                effective_abort = asyncio.Event()

            async def _run_yellow_countdown_and_exec() -> Any:
                if countdown_s > 0.0:
                    if consent_overlay is not None:
                        await asyncio.to_thread(consent_overlay.show, summary, countdown_s)
                    try:
                        if effective_abort is not None and effective_abort.is_set():
                            self._raise_yellow_abort(summary, user_control_monitor)
                        if confirm_event is not None and confirm_event.is_set():
                            # Voice/UI "Allow" accelerates Amber countdown only (never Red).
                            pass
                        elif effective_abort is not None and confirm_event is not None:
                            abort_task = asyncio.create_task(effective_abort.wait())
                            confirm_task = asyncio.create_task(confirm_event.wait())
                            try:
                                done, pending = await asyncio.wait(
                                    {abort_task, confirm_task},
                                    timeout=countdown_s,
                                    return_when=asyncio.FIRST_COMPLETED,
                                )
                                for task in pending:
                                    task.cancel()
                                if pending:
                                    await asyncio.gather(*pending, return_exceptions=True)
                                if abort_task in done and effective_abort.is_set():
                                    self._raise_yellow_abort(summary, user_control_monitor)
                            finally:
                                for task in (abort_task, confirm_task):
                                    if not task.done():
                                        task.cancel()
                        elif effective_abort is not None:
                            try:
                                await asyncio.wait_for(effective_abort.wait(), timeout=countdown_s)
                                self._raise_yellow_abort(summary, user_control_monitor)
                            except TimeoutError:
                                pass
                        elif confirm_event is not None:
                            with contextlib.suppress(TimeoutError):
                                await asyncio.wait_for(confirm_event.wait(), timeout=countdown_s)
                        else:
                            await asyncio.sleep(countdown_s)
                    finally:
                        if consent_overlay is not None:
                            await asyncio.to_thread(consent_overlay.close)

                out = await self._invoke_executor(executor)
                self.enforce_no_honeytokens(out, source=f"tool_output:{request.tool_name}")
                if (
                    user_control_monitor is not None
                    and user_control_monitor.triggered_event is not None
                ):
                    self._raise_yellow_abort(summary, user_control_monitor)
                return out

            if user_control_monitor is not None:
                async with user_control_monitor.watch(
                    abort_event=effective_abort,
                    task_id=request.tool_name,
                ):
                    output = await _run_yellow_countdown_and_exec()
            else:
                output = await _run_yellow_countdown_and_exec()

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

        # Red Tier: persist pending_approvals row, bind canonical descriptor, suspend on Event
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
                "app_trust_level": trust_policy.trust_level.value,
            },
            ttl_seconds=effective_ttl,
        )
        nonce = secrets.token_hex(16)
        descriptor = build_canonical_approval_descriptor(
            request_id=record.request_id,
            action=request.tool_name,
            resolved_args=request.args,
            details=record.details,
            session_id=request.session_id,
            nonce=nonce,
            expires_at=record.expires_at,
        )
        issued_digest = compute_approval_digest(descriptor)
        digest_prefix = format_digest_prefix(issued_digest)
        with self._descriptor_lock:
            self._pending_descriptors[record.request_id] = (descriptor, issued_digest, nonce)

        loop = asyncio.get_running_loop()
        wait_event = asyncio.Event()
        self._pending_events[record.request_id] = (loop, wait_event)
        cur_task = asyncio.current_task()
        if cur_task is not None:
            self._pending_tasks[record.request_id] = cur_task
        for waiter in list(self._pending_created_waiters):
            waiter.set()
        modal_digest = ""
        try:
            from sushi.safety.humanize import humanize_action

            human_info = humanize_action(
                record.action,
                request.args,
                fallback_summary=record.summary,
            )
            card_payload: dict[str, Any] = {
                "type": "approval_request",
                "request_id": record.request_id,
                "session_id": record.session_id,
                "tier": record.tier,
                "action": record.action,
                "summary": record.summary,
                "human": human_info.to_dict(),
                "details": record.details,
                "expires_at": record.expires_at,
                "approval_digest": issued_digest,
                "digest_prefix": digest_prefix,
                "nonce": nonce,
            }
            try:
                await self._emit(self._on_approval_request, card_payload)
                await self._emit(self._on_toast, f"Approval required: {summary}", SafetyTier.RED)
            except Exception:
                self._memory.expire_approval(record.request_id)
                raise

            try:
                modal_digest = await self._await_red_decision(
                    record=record,
                    request=request,
                    summary=summary,
                    descriptor=descriptor,
                    wait_event=wait_event,
                    effective_ttl=effective_ttl,
                )
            except asyncio.CancelledError:
                self._memory.expire_approval(record.request_id)
                raise
            except TimeoutError as exc:
                expired_rec = self._memory.expire_approval(record.request_id)
                if expired_rec.status == "expired":
                    await self._emit(self._on_approval_resolved, expired_rec)
                    logger.warning(
                        "safety_gate.red_timeout request_id=%s action=%s",
                        record.request_id,
                        request.tool_name,
                    )
                    raise ApprovalTimeoutError(
                        f"Red-tier action '{summary}' timed out after {effective_ttl}s "
                        "(fail-closed)."
                    ) from exc
                if expired_rec.status == "approved":
                    return await self._execute_verified_red_action(
                        request=request,
                        record=expired_rec,
                        issued_digest=issued_digest,
                        nonce=nonce,
                        modal_digest=modal_digest,
                        reversible=reversible,
                        executor=executor,
                    )
                raise ApprovalDeniedError(
                    f"Red-tier action '{summary}' was denied (status={expired_rec.status})."
                ) from exc

            resolved = self._resolved_records.get(record.request_id)
            if resolved is None:
                raise ApprovalTimeoutError(
                    f"Red-tier action '{summary}' resolved without record (fail-closed)."
                )
            if resolved.status == "approved":
                return await self._execute_verified_red_action(
                    request=request,
                    record=resolved,
                    issued_digest=issued_digest,
                    nonce=nonce,
                    modal_digest=modal_digest,
                    reversible=reversible,
                    executor=executor,
                )
            if resolved.status == "expired":
                raise ApprovalTimeoutError(
                    f"Red-tier action '{summary}' expired (fail-closed)."
                )
            raise ApprovalDeniedError(
                f"Red-tier action '{summary}' was denied (status={resolved.status})."
            )
        finally:
            self._pending_tasks.pop(record.request_id, None)
            self._pending_events.pop(record.request_id, None)
            self._resolved_records.pop(record.request_id, None)
            with self._descriptor_lock:
                self._pending_descriptors.pop(record.request_id, None)


__all__ = [
    "DEFAULT_DESKTOP_APPROVAL_TTL_S",
    "DEFAULT_GUI_CONFIRMATION_TIMEOUT_S",
    "AppTrustBlockedError",
    "ApprovalDeniedError",
    "ApprovalRequiredError",
    "ApprovalTimeoutError",
    "ConfirmationState",
    "ExecutionRequest",
    "ExecutionResult",
    "GuiControlContext",
    "GuiIrreversibilityAssessment",
    "GuiRiskCategory",
    "HoneytokenDetectedError",
    "PendingConfirmation",
    "SafetyError",
    "SafetyGate",
    "SafetyTier",
    "check_dangerous_command",
    "classify_gui_irreversibility",
    "is_dangerous_command",
    "is_reversible_action",
    "normalize_action_tokens",
]
