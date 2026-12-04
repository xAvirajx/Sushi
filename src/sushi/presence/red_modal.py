"""Native Windows 11 Session 1 SafetyTier.RED topmost modal (unreachable from browser DOM)."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import logging
import sys
import threading
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Literal, Protocol

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"

MB_YESNO = 0x00000004
MB_ICONWARNING = 0x00000030
MB_DEFBUTTON2 = 0x00000100
MB_SYSTEMMODAL = 0x00001000
MB_SETFOREGROUND = 0x00010000
MB_TOPMOST = 0x00040000
IDYES = 6
IDNO = 7
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111


@dataclass(frozen=True, slots=True)
class RedModalResult:
    """Outcome of a hardware-confirmed native Windows SafetyTier.RED approval prompt."""

    decision: Literal["approve", "deny", "timeout"]
    request_id: str
    source: str = "native_modal"


class RedModalBackendProtocol(Protocol):
    """Testable Win32/headless backend interface for native Red approval modals."""

    def show_red_modal(
        self,
        *,
        request_id: str,
        action: str,
        summary: str,
        timeout_s: float,
    ) -> str: ...


class _HeadlessRedModalBackend:
    """Fail-closed CI/non-Windows backend returning `deny` by default."""

    def show_red_modal(
        self,
        *,
        request_id: str,
        action: str,
        summary: str,
        timeout_s: float,
    ) -> str:
        del request_id, action, summary, timeout_s
        return "deny"


class _Win32RedModalBackend:
    """Pure Win32 `ctypes` topmost `MessageBoxW` modal with default-Deny and cancel support."""

    def __init__(self) -> None:
        if not _IS_WIN:
            raise RuntimeError("Win32 Red modal requires Windows.")
        self._u32 = ctypes.windll.user32
        self._k32 = ctypes.windll.kernel32
        self._u32.MessageBoxW.argtypes = [
            wintypes.HWND,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.UINT,
        ]
        self._u32.MessageBoxW.restype = ctypes.c_int
        if hasattr(self._k32, "GetCurrentThreadId"):
            self._k32.GetCurrentThreadId.argtypes = []
            self._k32.GetCurrentThreadId.restype = wintypes.DWORD
        if hasattr(self._u32, "PostMessageW"):
            self._u32.PostMessageW.argtypes = [
                wintypes.HWND,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            ]
            self._u32.PostMessageW.restype = wintypes.BOOL
        if hasattr(self._u32, "EnumThreadWindows"):
            self._enum_proc_type: Any = ctypes.WINFUNCTYPE(
                wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
            )
            self._u32.EnumThreadWindows.argtypes = [
                wintypes.DWORD,
                self._enum_proc_type,
                wintypes.LPARAM,
            ]
            self._u32.EnumThreadWindows.restype = wintypes.BOOL
        if hasattr(self._u32, "GetClassNameW"):
            self._u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            self._u32.GetClassNameW.restype = ctypes.c_int
        self._lock = threading.Lock()
        self._active_tids: dict[str, int] = {}

    def show_red_modal(
        self,
        *,
        request_id: str,
        action: str,
        summary: str,
        timeout_s: float,
    ) -> str:
        title = "Sushi SafetyGate — RED Approval Required"
        body = (
            f"Action: {action}\n"
            f"Summary: {summary}\n"
            f"Request ID: {request_id}\n"
            f"Expires in {int(timeout_s)}s (fail-closed).\n\n"
            "Click YES to APPROVE, or NO to DENY."
        )
        flags = (
            MB_YESNO
            | MB_ICONWARNING
            | MB_DEFBUTTON2
            | MB_SYSTEMMODAL
            | MB_SETFOREGROUND
            | MB_TOPMOST
        )
        tid = (
            int(self._k32.GetCurrentThreadId())
            if hasattr(self._k32, "GetCurrentThreadId")
            else 0
        )
        if tid:
            with self._lock:
                self._active_tids[request_id] = tid
        try:
            res = int(self._u32.MessageBoxW(None, body, title, flags))
        finally:
            with self._lock:
                self._active_tids.pop(request_id, None)
        return "approve" if res == IDYES else "deny"

    def cancel_modal(self, request_id: str) -> None:
        """Dismiss an active Win32 `MessageBoxW` owned by `request_id`'s thread fail-closed."""
        with self._lock:
            tid = self._active_tids.pop(request_id, None)
        if not tid or not hasattr(self._u32, "EnumThreadWindows"):
            return

        def _close_dlg(hwnd: int, _lparam: int) -> bool:
            if hasattr(self._u32, "GetClassNameW"):
                buf = ctypes.create_unicode_buffer(32)
                self._u32.GetClassNameW(hwnd, buf, 32)
                if buf.value != "#32770":
                    return True
            if hasattr(self._u32, "PostMessageW"):
                self._u32.PostMessageW(hwnd, WM_COMMAND, IDNO, 0)
                self._u32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            return True

        with contextlib.suppress(Exception):
            cb = self._enum_proc_type(_close_dlg)
            self._u32.EnumThreadWindows(tid, cb, 0)


class NativeRedModal:
    """Async fail-closed coordinator for Windows 11 Session 1 Red-tier confirmations."""

    def __init__(
        self,
        *,
        headless: bool = False,
        backend: RedModalBackendProtocol | None = None,
    ) -> None:
        self._headless = headless or (not _IS_WIN and backend is None)
        self._backend: RedModalBackendProtocol = backend or (
            _HeadlessRedModalBackend() if self._headless else _Win32RedModalBackend()
        )

    def _cancel_backend_modal(self, request_id: str) -> None:
        cancel_fn = getattr(self._backend, "cancel_modal", None)
        if callable(cancel_fn):
            with contextlib.suppress(Exception):
                cancel_fn(request_id)

    async def prompt_approval(
        self,
        request_id: str,
        *,
        action: str,
        summary: str,
        timeout_s: float = 120.0,
    ) -> RedModalResult:
        """Display native Red modal and fail closed (`timeout` / `deny`) on expiry or error."""
        bounded_timeout = max(0.01, float(timeout_s))
        try:
            raw = await asyncio.wait_for(
                asyncio.to_thread(
                    self._backend.show_red_modal,
                    request_id=request_id,
                    action=action,
                    summary=summary,
                    timeout_s=bounded_timeout,
                ),
                timeout=bounded_timeout,
            )
        except asyncio.CancelledError:
            self._cancel_backend_modal(request_id)
            raise
        except TimeoutError:
            self._cancel_backend_modal(request_id)
            logger.warning("red_modal.timeout_fail_closed request_id=%s", request_id)
            return RedModalResult(decision="timeout", request_id=request_id)
        except Exception as exc:
            self._cancel_backend_modal(request_id)
            logger.error("red_modal.error_fail_closed request_id=%s err=%s", request_id, exc)
            return RedModalResult(decision="deny", request_id=request_id)

        norm = str(raw).strip().lower()
        decision: Literal["approve", "deny", "timeout"] = (
            "approve" if norm == "approve" else "deny"
        )
        return RedModalResult(decision=decision, request_id=request_id)
