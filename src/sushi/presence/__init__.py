"""Lazy-loaded Native Windows Desktop Presence package (Tray, Pill, DPI/DLL, Modal, IPC)."""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "CanonicalApprovalDescriptor": (
        "sushi.presence.red_modal",
        "CanonicalApprovalDescriptor",
    ),
    "CIRCLE_QUICK_ACTIONS": ("sushi.presence.circle_search", "CIRCLE_QUICK_ACTIONS"),
    "CircleCaptureResult": ("sushi.presence.circle_search", "CircleCaptureResult"),
    "CircleToSearchController": (
        "sushi.presence.circle_search",
        "CircleToSearchController",
    ),
    "check_circle_privacy": ("sushi.presence.circle_search", "check_circle_privacy"),
    "compute_stroke_bbox": ("sushi.presence.circle_search", "compute_stroke_bbox"),
    "crop_screenshot_bytes": ("sushi.presence.circle_search", "crop_screenshot_bytes"),
    "DeckLaunchResult": ("sushi.presence.deck_launcher", "DeckLaunchResult"),
    "DeckLauncher": ("sushi.presence.deck_launcher", "DeckLauncher"),
    "DeckLauncherProtocol": ("sushi.presence.deck_launcher", "DeckLauncherProtocol"),
    "DpiAndDllReport": ("sushi.presence.dpi_and_dll", "DpiAndDllReport"),
    "LoopbackIpcClient": ("sushi.presence.ipc_client", "LoopbackIpcClient"),
    "NativeRedModal": ("sushi.presence.red_modal", "NativeRedModal"),
    "OrtShadowingError": ("sushi.presence.dpi_and_dll", "OrtShadowingError"),
    "PairingTicket": ("sushi.presence.tray", "PairingTicket"),
    "PresencePill": ("sushi.presence.pill", "PresencePill"),
    "PresencePillProtocol": ("sushi.presence.pill", "PresencePillProtocol"),
    "PresenceState": ("sushi.presence.tray", "PresenceState"),
    "QuarantineDecisionController": (
        "sushi.presence.red_modal",
        "QuarantineDecisionController",
    ),
    "RedModalResult": ("sushi.presence.red_modal", "RedModalResult"),
    "TrayController": ("sushi.presence.tray", "TrayController"),
    "TrayControllerProtocol": ("sushi.presence.tray", "TrayControllerProtocol"),
    "build_canonical_approval_descriptor": (
        "sushi.presence.red_modal",
        "build_canonical_approval_descriptor",
    ),
    "compute_approval_digest": ("sushi.presence.red_modal", "compute_approval_digest"),
    "format_digest_prefix": ("sushi.presence.red_modal", "format_digest_prefix"),
    "init_dpi_and_ort_dll_guard": ("sushi.presence.dpi_and_dll", "init_dpi_and_ort_dll_guard"),
    "validate_ort_dll_path": ("sushi.presence.dpi_and_dll", "validate_ort_dll_path"),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    module = importlib.import_module(mod_name)
    val = getattr(module, attr_name)
    globals()[name] = val
    return val
