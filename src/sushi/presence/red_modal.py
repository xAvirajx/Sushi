"""Native Windows 11 Session 1 SafetyTier.RED topmost modal (unreachable from browser DOM)."""

from __future__ import annotations

import asyncio
import ctypes
import logging
import sys
from ctypes import wintypes
from dataclasses import dataclass
from typing import Literal, Protocol

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"

MB_YESNO = 0x00000004
MB_ICONWARNING = 0x00000030
MB_DEFBUTTON2 = 0x00000100
MB_SYSTEMMODAL = 0x00001000
MB_SETFOREGROUND = 0x00010000
MB_TOPMOST = 0x00040000
IDYES = 6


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
    """Pure Win32 `ctypes` topmost `MessageBoxW` modal with default-Deny (`MB_DEFBUTTON2`)."""

    def __init__(self) -> None:
        if not _IS_WIN:
            raise RuntimeError("Win32 Red modal requires Windows.")
        self._u32 = ctypes.windll.user32
        self._u32.MessageBoxW.argtypes = [
            wintypes.HWND,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.UINT,
        ]
        self._u32.MessageBoxW.restype = ctypes.c_int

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
        res = int(self._u32.MessageBoxW(None, body, title, flags))
        return "approve" if res == IDYES else "deny"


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
        except TimeoutError:
            logger.warning("red_modal.timeout_fail_closed request_id=%s", request_id)
            return RedModalResult(decision="timeout", request_id=request_id)
        except Exception as exc:
            logger.error("red_modal.error_fail_closed request_id=%s err=%s", request_id, exc)
            return RedModalResult(decision="deny", request_id=request_id)

        norm = str(raw).strip().lower()
        decision: Literal["approve", "deny", "timeout"] = (
            "approve" if norm == "approve" else "deny"
        )
        return RedModalResult(decision=decision, request_id=request_id)
