"""Local Windows Session 1 Body: Safety Gate, OS primitives, fast-path, and watchdog."""

from __future__ import annotations

from sushi.body.os_primitives import (
    APP_ALLOWLIST,
    OSPrimitiveError,
    create_workspace_item,
    focus_window_by_title,
    get_master_volume,
    list_windows,
    lock_workstation,
    read_clipboard,
    set_master_volume,
    set_mute,
    write_clipboard,
)
from sushi.body.safety import (
    ApprovalDeniedError,
    ApprovalRequiredError,
    ApprovalTimeoutError,
    ExecutionRequest,
    ExecutionResult,
    SafetyError,
    SafetyGate,
    SafetyTier,
)

__all__ = [
    "APP_ALLOWLIST",
    "ApprovalDeniedError",
    "ApprovalRequiredError",
    "ApprovalTimeoutError",
    "ExecutionRequest",
    "ExecutionResult",
    "OSPrimitiveError",
    "SafetyError",
    "SafetyGate",
    "SafetyTier",
    "create_workspace_item",
    "focus_window_by_title",
    "get_master_volume",
    "list_windows",
    "lock_workstation",
    "read_clipboard",
    "set_master_volume",
    "set_mute",
    "write_clipboard",
]
