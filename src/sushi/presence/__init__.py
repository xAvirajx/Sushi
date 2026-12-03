"""Lazy-loaded Native Windows Desktop Presence package (Tray, Pill, DPI/DLL, Modal, IPC)."""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "DpiAndDllReport": ("sushi.presence.dpi_and_dll", "DpiAndDllReport"),
    "LoopbackIpcClient": ("sushi.presence.ipc_client", "LoopbackIpcClient"),
    "NativeRedModal": ("sushi.presence.red_modal", "NativeRedModal"),
    "OrtShadowingError": ("sushi.presence.dpi_and_dll", "OrtShadowingError"),
    "PairingTicket": ("sushi.presence.tray", "PairingTicket"),
    "PresencePill": ("sushi.presence.pill", "PresencePill"),
    "PresencePillProtocol": ("sushi.presence.pill", "PresencePillProtocol"),
    "PresenceState": ("sushi.presence.tray", "PresenceState"),
    "RedModalResult": ("sushi.presence.red_modal", "RedModalResult"),
    "TrayController": ("sushi.presence.tray", "TrayController"),
    "TrayControllerProtocol": ("sushi.presence.tray", "TrayControllerProtocol"),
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
