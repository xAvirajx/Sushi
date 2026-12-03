"""Local Windows Session 1 Body: Safety Gate, OS primitives, fast-path, and watchdog."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sushi.body.consent_overlay import (
        ConsentOverlay,
        ConsentOverlayProtocol,
        Win32ConsentOverlay,
    )
    from sushi.body.cua_mcp import CuaCursorProbeResult
    from sushi.body.fast_path import (
        FastPathError,
        FastPathResult,
        FastPathRouter,
        OSHandlers,
        TimerManager,
        try_fast_path,
    )
    from sushi.body.night_watch import (
        NightWatchController,
        NightWatchError,
        NightWatchState,
    )
    from sushi.body.os_primitives import (
        APP_ALLOWLIST,
        OSPrimitiveError,
        create_workspace_item,
        delete_workspace_item,
        focus_window_by_title,
        get_master_volume,
        launch_allowlisted_app,
        list_windows,
        lock_workstation,
        read_clipboard,
        resolve_safe_executable,
        run_shell_command,
        set_master_volume,
        set_mute,
        write_clipboard,
    )
    from sushi.body.proactive_monitor import (
        ClipboardTracebackEvent,
        DiskUsageStatus,
        ProactiveMonitor,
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
    from sushi.body.user_control import (
        UserControlEvent,
        UserControlInterruptError,
        UserControlMonitor,
    )
    from sushi.body.vision_grounding import (
        VisionGroundingEngine,
        VisionGroundingError,
        VisionGroundingResult,
        VisionPrivacyBlockedError,
        VisionStepLimitError,
        VisionTarget,
    )
    from sushi.body.watchdog import (
        WatchdogCapExceededError,
        WatchdogSnapshot,
        WatchdogState,
        WatchdogSupervisor,
        kill_proc_tree,
        process_tree_rss_mb,
    )
    from sushi.body.windows_mcp import WindowsMcpAdapter

_EXPORT_MAP: dict[str, tuple[str, str]] = {
    "APP_ALLOWLIST": ("sushi.body.os_primitives", "APP_ALLOWLIST"),
    "ApprovalDeniedError": ("sushi.body.safety", "ApprovalDeniedError"),
    "ApprovalRequiredError": ("sushi.body.safety", "ApprovalRequiredError"),
    "ApprovalTimeoutError": ("sushi.body.safety", "ApprovalTimeoutError"),
    "ClipboardTracebackEvent": ("sushi.body.proactive_monitor", "ClipboardTracebackEvent"),
    "ConsentOverlay": ("sushi.body.consent_overlay", "ConsentOverlay"),
    "ConsentOverlayProtocol": ("sushi.body.consent_overlay", "ConsentOverlayProtocol"),
    "CuaCursorProbeResult": ("sushi.body.cua_mcp", "CuaCursorProbeResult"),
    "DiskUsageStatus": ("sushi.body.proactive_monitor", "DiskUsageStatus"),
    "ExecutionRequest": ("sushi.body.safety", "ExecutionRequest"),
    "ExecutionResult": ("sushi.body.safety", "ExecutionResult"),
    "FastPathError": ("sushi.body.fast_path", "FastPathError"),
    "FastPathResult": ("sushi.body.fast_path", "FastPathResult"),
    "FastPathRouter": ("sushi.body.fast_path", "FastPathRouter"),
    "NightWatchController": ("sushi.body.night_watch", "NightWatchController"),
    "NightWatchError": ("sushi.body.night_watch", "NightWatchError"),
    "NightWatchState": ("sushi.body.night_watch", "NightWatchState"),
    "OSHandlers": ("sushi.body.fast_path", "OSHandlers"),
    "OSPrimitiveError": ("sushi.body.os_primitives", "OSPrimitiveError"),
    "ProactiveMonitor": ("sushi.body.proactive_monitor", "ProactiveMonitor"),
    "SafetyError": ("sushi.body.safety", "SafetyError"),
    "SafetyGate": ("sushi.body.safety", "SafetyGate"),
    "SafetyTier": ("sushi.body.safety", "SafetyTier"),
    "TimerManager": ("sushi.body.fast_path", "TimerManager"),
    "UserControlEvent": ("sushi.body.user_control", "UserControlEvent"),
    "UserControlInterruptError": ("sushi.body.user_control", "UserControlInterruptError"),
    "UserControlMonitor": ("sushi.body.user_control", "UserControlMonitor"),
    "VisionGroundingEngine": ("sushi.body.vision_grounding", "VisionGroundingEngine"),
    "VisionGroundingError": ("sushi.body.vision_grounding", "VisionGroundingError"),
    "VisionGroundingResult": ("sushi.body.vision_grounding", "VisionGroundingResult"),
    "VisionPrivacyBlockedError": ("sushi.body.vision_grounding", "VisionPrivacyBlockedError"),
    "VisionStepLimitError": ("sushi.body.vision_grounding", "VisionStepLimitError"),
    "VisionTarget": ("sushi.body.vision_grounding", "VisionTarget"),
    "WatchdogCapExceededError": ("sushi.body.watchdog", "WatchdogCapExceededError"),
    "WatchdogSnapshot": ("sushi.body.watchdog", "WatchdogSnapshot"),
    "WatchdogState": ("sushi.body.watchdog", "WatchdogState"),
    "WatchdogSupervisor": ("sushi.body.watchdog", "WatchdogSupervisor"),
    "Win32ConsentOverlay": ("sushi.body.consent_overlay", "Win32ConsentOverlay"),
    "WindowsMcpAdapter": ("sushi.body.windows_mcp", "WindowsMcpAdapter"),
    "create_workspace_item": ("sushi.body.os_primitives", "create_workspace_item"),
    "delete_workspace_item": ("sushi.body.os_primitives", "delete_workspace_item"),
    "focus_window_by_title": ("sushi.body.os_primitives", "focus_window_by_title"),
    "get_master_volume": ("sushi.body.os_primitives", "get_master_volume"),
    "kill_proc_tree": ("sushi.body.watchdog", "kill_proc_tree"),
    "launch_allowlisted_app": ("sushi.body.os_primitives", "launch_allowlisted_app"),
    "list_windows": ("sushi.body.os_primitives", "list_windows"),
    "lock_workstation": ("sushi.body.os_primitives", "lock_workstation"),
    "process_tree_rss_mb": ("sushi.body.watchdog", "process_tree_rss_mb"),
    "read_clipboard": ("sushi.body.os_primitives", "read_clipboard"),
    "resolve_safe_executable": ("sushi.body.os_primitives", "resolve_safe_executable"),
    "run_shell_command": ("sushi.body.os_primitives", "run_shell_command"),
    "set_master_volume": ("sushi.body.os_primitives", "set_master_volume"),
    "set_mute": ("sushi.body.os_primitives", "set_mute"),
    "try_fast_path": ("sushi.body.fast_path", "try_fast_path"),
    "write_clipboard": ("sushi.body.os_primitives", "write_clipboard"),
}


def __getattr__(name: str) -> Any:
    target = _EXPORT_MAP.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    mod = importlib.import_module(module_name)
    value = getattr(mod, attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(__all__)


__all__ = [
    "APP_ALLOWLIST",
    "ApprovalDeniedError",
    "ApprovalRequiredError",
    "ApprovalTimeoutError",
    "ClipboardTracebackEvent",
    "ConsentOverlay",
    "ConsentOverlayProtocol",
    "CuaCursorProbeResult",
    "DiskUsageStatus",
    "ExecutionRequest",
    "ExecutionResult",
    "FastPathError",
    "FastPathResult",
    "FastPathRouter",
    "NightWatchController",
    "NightWatchError",
    "NightWatchState",
    "OSHandlers",
    "OSPrimitiveError",
    "ProactiveMonitor",
    "SafetyError",
    "SafetyGate",
    "SafetyTier",
    "TimerManager",
    "UserControlEvent",
    "UserControlInterruptError",
    "UserControlMonitor",
    "VisionGroundingEngine",
    "VisionGroundingError",
    "VisionGroundingResult",
    "VisionPrivacyBlockedError",
    "VisionStepLimitError",
    "VisionTarget",
    "WatchdogCapExceededError",
    "WatchdogSnapshot",
    "WatchdogState",
    "WatchdogSupervisor",
    "Win32ConsentOverlay",
    "WindowsMcpAdapter",
    "create_workspace_item",
    "delete_workspace_item",
    "focus_window_by_title",
    "get_master_volume",
    "kill_proc_tree",
    "launch_allowlisted_app",
    "list_windows",
    "lock_workstation",
    "process_tree_rss_mb",
    "read_clipboard",
    "resolve_safe_executable",
    "run_shell_command",
    "set_master_volume",
    "set_mute",
    "try_fast_path",
    "write_clipboard",
]
