"""Per-Monitor v2 DPI initialization and Windows 11 25H2 onnxruntime.dll shadowing guard."""

from __future__ import annotations

import contextlib
import ctypes
import logging
import os
import sys
from collections.abc import Callable, Sequence
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"
_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
_DEFAULT_DLL_HANDLES: list[Any] = []


class OrtShadowingError(RuntimeError):
    """Raised when Windows System32 inbox onnxruntime.dll shadows the venv PyPI DLL."""

    error_code = "WIN11_ORT_DLL_SHADOWED"

    def __init__(self, message: str, *, dll_path: Path | None = None) -> None:
        self.message = message
        self.dll_path = dll_path
        super().__init__(f"[{self.error_code}] {message}")


@dataclass(frozen=True, slots=True)
class DpiAndDllReport:
    """Preflight outcome from `init_dpi_and_ort_dll_guard`."""

    dpi_aware: bool
    registered_dirs: tuple[Path, ...]
    ort_dll_path: Path | None


def init_per_monitor_dpi_v2(
    *,
    is_windows: bool | None = None,
    set_dpi_fn: Callable[[int], bool] | None = None,
) -> bool:
    """Enable Per-Monitor v2 DPI awareness (`-4`) on Windows without failing on CI."""
    win = _IS_WIN if is_windows is None else is_windows
    if not win:
        return False

    if set_dpi_fn is not None:
        return bool(set_dpi_fn(_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))

    try:
        u32 = ctypes.windll.user32
        u32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_ssize_t]
        u32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        ok = bool(u32.SetProcessDpiAwarenessContext(_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
        if not ok:
            logger.debug("presence.dpi_awareness_already_set_or_denied")
        return ok
    except (AttributeError, OSError) as exc:
        logger.warning("presence.dpi_init_failed err=%s", exc)
        return False


def _candidate_ort_dll_dirs(prefix_dir: Path | None = None) -> list[Path]:
    root = prefix_dir or Path(sys.prefix)
    candidates = [
        root / "Scripts",
        Path(sys.executable).resolve().parent,
        root / "Lib" / "site-packages" / "onnxruntime" / "capi",
    ]
    unique: list[Path] = []
    seen: set[Path] = set()
    for path in candidates:
        resolved = path.resolve() if path.exists() else path
        if resolved.is_dir() and resolved not in seen:
            seen.add(resolved)
            unique.append(resolved)
    return unique


def register_ort_dll_directories(
    *,
    is_windows: bool | None = None,
    prefix_dir: Path | None = None,
    add_dll_dir_fn: Callable[[str], Any] | None = None,
) -> list[Path]:
    """Register venv Scripts and `onnxruntime/capi` via `os.add_dll_directory()`."""
    win = _IS_WIN if is_windows is None else is_windows
    if not win:
        return []

    add_fn = add_dll_dir_fn or getattr(os, "add_dll_directory", None)
    if not callable(add_fn):
        return []

    registered: list[Path] = []
    for directory in _candidate_ort_dll_dirs(prefix_dir=prefix_dir):
        try:
            handle = add_fn(str(directory))
            if add_dll_dir_fn is None and handle is not None:
                _DEFAULT_DLL_HANDLES.append(handle)
            registered.append(directory)
        except OSError as exc:
            logger.warning("presence.add_dll_directory_failed dir=%s err=%s", directory, exc)
    return registered


def _discover_loaded_dlls() -> list[str]:
    paths: list[str] = []
    try:
        proc = psutil.Process()
        for mmap in proc.memory_maps():
            p = getattr(mmap, "path", "")
            if p:
                paths.append(str(p))
    except (psutil.Error, OSError) as exc:
        logger.debug("presence.memory_maps_unavailable err=%s", exc)

    if _IS_WIN:
        try:
            k32 = ctypes.windll.kernel32
            k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            k32.GetModuleHandleW.restype = wintypes.HMODULE
            k32.GetModuleFileNameW.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
            k32.GetModuleFileNameW.restype = wintypes.DWORD
            hmod = k32.GetModuleHandleW("onnxruntime.dll")
            if hmod:
                buf = ctypes.create_unicode_buffer(1024)
                n = int(k32.GetModuleFileNameW(hmod, buf, len(buf)))
                if n > 0:
                    paths.append(buf.value)
        except (AttributeError, OSError) as exc:
            logger.debug("presence.get_module_filename_note err=%s", exc)
    return paths


def validate_ort_dll_path(
    loaded_dll_paths: Sequence[str] | None = None,
) -> Path | None:
    """Verify any loaded `onnxruntime.dll` is not shadowed by `Windows\\System32`."""
    candidates = list(loaded_dll_paths) if loaded_dll_paths is not None else _discover_loaded_dlls()
    resolved_ort: Path | None = None
    for raw_path in candidates:
        norm = raw_path.replace("/", "\\").lower()
        if not norm.endswith("\\onnxruntime.dll") and norm != "onnxruntime.dll":
            continue
        candidate = Path(raw_path)
        if (
            "\\windows\\system32\\onnxruntime.dll" in norm
            or "\\windows\\syswow64\\onnxruntime.dll" in norm
        ):
            raise OrtShadowingError(
                f"Detected Windows inbox onnxruntime.dll shadowing at '{raw_path}'. "
                "Register venv Scripts and onnxruntime\\capi via os.add_dll_directory() "
                "before importing onnxruntime.",
                dll_path=candidate,
            )
        if resolved_ort is None:
            resolved_ort = candidate
    return resolved_ort


def init_dpi_and_ort_dll_guard(
    *,
    is_windows: bool | None = None,
    prefix_dir: Path | None = None,
    set_dpi_fn: Callable[[int], bool] | None = None,
    add_dll_dir_fn: Callable[[str], Any] | None = None,
    loaded_dll_paths: Sequence[str] | None = None,
) -> DpiAndDllReport:
    """Run startup DPI awareness init, ORT DLL directory registration, and shadowing check."""
    dpi_ok = init_per_monitor_dpi_v2(is_windows=is_windows, set_dpi_fn=set_dpi_fn)
    dirs = register_ort_dll_directories(
        is_windows=is_windows,
        prefix_dir=prefix_dir,
        add_dll_dir_fn=add_dll_dir_fn,
    )
    ort_path = validate_ort_dll_path(loaded_dll_paths=loaded_dll_paths)
    with contextlib.suppress(Exception):
        logger.debug(
            "presence.preflight dpi=%s dirs=%d ort=%s",
            dpi_ok,
            len(dirs),
            str(ort_path) if ort_path else "not_loaded",
        )
    return DpiAndDllReport(
        dpi_aware=dpi_ok,
        registered_dirs=tuple(dirs),
        ort_dll_path=ort_path,
    )
