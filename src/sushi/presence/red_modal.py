"""Native Windows 11 Session 1 Tier-3 Quarantine HWND & Canonical Approval Descriptor."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import hashlib
import hmac
import inspect
import json
import logging
import sys
import threading
import time
from collections.abc import Callable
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

WM_CREATE = 0x0001
WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_CLOSE = 0x0010
WM_KILLFOCUS = 0x0008
WM_SETCURSOR = 0x0020
WM_NCHITTEST = 0x0084
_HTCLIENT = 1
_IDC_ARROW = 32512
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_COMMAND = 0x0111
WM_TIMER = 0x0113

WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_BORDER = 0x00800000
WS_CHILD = 0x40000000
WS_TABSTOP = 0x00010000
ES_AUTOHSCROLL = 0x0080
BS_PUSHBUTTON = 0x00000000
BS_DEFPUSHBUTTON = 0x00000001
SW_SHOW = 5

WDA_MONITOR = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
LLKHF_INJECTED = 0x10
LLKHF_LOWER_IL_INJECTED = 0x02
LLMHF_INJECTED = 0x01
LLMHF_LOWER_IL_INJECTED = 0x02

VK_RETURN = 0x0D
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_ESCAPE = 0x1B

GA_ROOT = 2
PS_SOLID = 0
TRANSPARENT = 1
DT_LEFT = 0x0000
DT_CENTER = 0x0001
DT_VCENTER = 0x0004
DT_WORDBREAK = 0x0010
DT_SINGLELINE = 0x0020

_ID_EDIT_VERIFY = 2001
_ID_BTN_APPROVE = 2002
_ID_BTN_DENY = 2003
_HOLD_REQUIRED_MS = 800.0

# Espresso Cockpit / NASA-STD-3001 GDI COLORREFs (0x00BBGGRR)
_CR_ESPRESSO_BG = 0x000F1215    # #15120F Deep Espresso
_CR_DECK_BG = 0x00171B1F        # #1F1B17 Roasted Umber
_CR_PANEL_BG = 0x001F252A       # #2A251F Warm Charcoal
_CR_BORDER_TAUPE = 0x00727E88   # #887E72 Warm Taupe
_CR_AMBER_OCHRE = 0x0043B1EA    # #EAB143 Amber Ochre
_CR_WARM_BONE = 0x00DDE9F0      # #F0E9DD Warm Bone
_CR_VERMILION = 0x008CA3FF      # #FFA38C Signal Vermilion
_CR_SAGE_OXIDE = 0x008EC97A     # #7AC98E Sage Oxide


def _canonical_json_value(value: Any) -> Any:
    """Normalize arbitrary Python values into deterministic JSON-serializable objects."""
    return json.loads(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str))


@dataclass(frozen=True, slots=True)
class CanonicalApprovalDescriptor:
    """Immutable canonical descriptor binding all Tier-3 execution fields (arXiv:2609.21081)."""

    request_id: str
    action: str
    resolved_args: dict[str, Any]
    details: dict[str, Any]
    session_id: str
    nonce: str
    expires_at: str

    def to_payload(self) -> dict[str, Any]:
        """Return deterministic canonical mapping of all bound descriptor fields."""
        return {
            "request_id": str(self.request_id),
            "action": str(self.action),
            "resolved_args": _canonical_json_value(self.resolved_args),
            "details": _canonical_json_value(self.details),
            "session_id": str(self.session_id),
            "nonce": str(self.nonce),
            "expires_at": str(self.expires_at),
        }

    def to_canonical_json(self) -> str:
        """Serialize descriptor deterministically using sorted keys and compact separators."""
        return json.dumps(
            self.to_payload(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )

    @property
    def digest(self) -> str:
        """Full 64-char lowercase hex SHA-256 digest of the canonical descriptor."""
        return compute_approval_digest(self)

    @property
    def digest_prefix(self) -> str:
        """4-char uppercase SHA-256 verification prefix."""
        return format_digest_prefix(self.digest)


def build_canonical_approval_descriptor(
    *,
    request_id: str,
    action: str,
    resolved_args: dict[str, Any] | None = None,
    details: dict[str, Any] | None = None,
    session_id: str = "default",
    nonce: str = "",
    expires_at: str = "",
) -> CanonicalApprovalDescriptor:
    """Build a deterministic `CanonicalApprovalDescriptor` from normalized fields."""
    norm_args = _canonical_json_value(dict(resolved_args or {}))
    norm_details = _canonical_json_value(dict(details or {}))
    return CanonicalApprovalDescriptor(
        request_id=str(request_id),
        action=str(action),
        resolved_args=norm_args if isinstance(norm_args, dict) else {},
        details=norm_details if isinstance(norm_details, dict) else {},
        session_id=str(session_id),
        nonce=str(nonce),
        expires_at=str(expires_at),
    )


def compute_approval_digest(descriptor: CanonicalApprovalDescriptor) -> str:
    """Compute the 64-char SHA-256 hex digest over a `CanonicalApprovalDescriptor`."""
    return hashlib.sha256(descriptor.to_canonical_json().encode("utf-8")).hexdigest()


def format_digest_prefix(digest: str) -> str:
    """Return the 4-char uppercase hex prefix of a SHA-256 approval digest."""
    return str(digest).strip()[:4].upper()


def is_injected_keyboard_event(flags: int) -> bool:
    """Return True when `KBDLLHOOKSTRUCT.flags` indicates synthetic/injected keyboard input."""
    return bool(int(flags) & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED))


def is_injected_mouse_event(flags: int) -> bool:
    """Return True when `MSLLHOOKSTRUCT.flags` indicates synthetic/injected mouse input."""
    return bool(int(flags) & (LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED))


class KBDLLHOOKSTRUCT(ctypes.Structure):
    """Win32 low-level keyboard hook payload (`WH_KEYBOARD_LL`)."""

    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    """Win32 low-level mouse hook payload (`WH_MOUSE_LL`)."""

    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wintypes.HDC),
        ("fErase", wintypes.BOOL),
        ("rcPaint", wintypes.RECT),
        ("fRestore", wintypes.BOOL),
        ("fIncUpdate", wintypes.BOOL),
        ("rgbReserved", wintypes.BYTE * 32),
    ]


_WNDPROC_TYPE = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)
_HOOKPROC_TYPE = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC_TYPE),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HMODULE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class QuarantineDecisionController:
    """Deterministic Dual-Friction I-HITL state machine for Tier-3 Quarantine."""

    def __init__(
        self,
        *,
        descriptor: CanonicalApprovalDescriptor,
        expected_digest: str,
        ttl_s: float,
        hold_required_ms: float = _HOLD_REQUIRED_MS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._descriptor = descriptor
        self._expected_digest = str(expected_digest).strip().lower()
        self._prefix4 = format_digest_prefix(self._expected_digest)
        self._clock = clock or time.monotonic
        self._hold_required_ms = max(100.0, float(hold_required_ms))
        self._deadline = self._clock() + max(0.01, float(ttl_s))
        self._status: Literal["pending", "approve", "deny", "expired"] = "pending"
        self._approval_mode: str = ""
        self._hold_started_at: float | None = None
        self.injected_events_rejected: int = 0
        self.failed_verifications: int = 0

    @property
    def status(self) -> Literal["pending", "approve", "deny", "expired"]:
        """Current decision state (`pending`, `approve`, `deny`, or `expired`)."""
        return self._status

    @property
    def approval_mode(self) -> str:
        """How approval was granted (`hold_800ms` or `verb_prefix`), if approved."""
        return self._approval_mode

    @property
    def expected_digest(self) -> str:
        """Expected 64-char SHA-256 hex digest bound to this Quarantine prompt."""
        return self._expected_digest

    @property
    def prefix4(self) -> str:
        """4-char uppercase SHA-256 verification prefix."""
        return self._prefix4

    def remaining_seconds(self) -> float:
        """Remaining TTL seconds before fail-closed expiry."""
        return max(0.0, self._deadline - self._clock())

    def hold_progress(self) -> float:
        """Continuous Mode A hold progress in `[0.0, 1.0]`."""
        if self._hold_started_at is None:
            return 0.0
        elapsed_ms = max(0.0, (self._clock() - self._hold_started_at) * 1000.0)
        return min(1.0, elapsed_ms / self._hold_required_ms)

    def _verify_descriptor_integrity(self) -> bool:
        actual = compute_approval_digest(self._descriptor)
        return hmac.compare_digest(actual, self._expected_digest)

    def check_ttl(self) -> bool:
        """Transition to `expired` fail-closed if TTL has elapsed."""
        if self._status == "pending" and self._clock() >= self._deadline:
            self._hold_started_at = None
            self._status = "expired"
            return True
        return self._status == "expired"

    def record_injected_rejection(self, kind: str) -> None:
        """Reject synthetic injected input and reset any in-progress hold."""
        self.injected_events_rejected += 1
        self._hold_started_at = None
        logger.warning(
            "red_modal.synthetic_input_rejected kind=%s request_id=%s count=%d",
            kind,
            self._descriptor.request_id,
            self.injected_events_rejected,
        )

    def on_physical_key_state(
        self,
        *,
        ctrl_down: bool,
        alt_down: bool,
        enter_down: bool,
        esc_down: bool = False,
        flags: int = 0,
    ) -> str:
        """Process physical keyboard state for `Ctrl+Alt+Enter` 800ms hold or `Esc` deny."""
        if is_injected_keyboard_event(flags):
            self.record_injected_rejection("keyboard")
            return self._status
        if self.check_ttl():
            return self._status
        if self._status != "pending":
            return self._status
        if esc_down:
            return self.deny()
        if ctrl_down and alt_down and enter_down:
            if self._hold_started_at is None:
                self._hold_started_at = self._clock()
            return self.poll_hold()
        self._hold_started_at = None
        return self._status

    def poll_hold(self) -> str:
        """Evaluate active `Ctrl+Alt+Enter` hold duration and TTL deadline."""
        if self.check_ttl():
            return self._status
        if self._status != "pending" or self._hold_started_at is None:
            return self._status
        elapsed_ms = (self._clock() - self._hold_started_at) * 1000.0
        if elapsed_ms >= self._hold_required_ms:
            if not self._verify_descriptor_integrity():
                logger.error(
                    "red_modal.descriptor_tampered_reject request_id=%s",
                    self._descriptor.request_id,
                )
                self._status = "deny"
                return self._status
            self._status = "approve"
            self._approval_mode = "hold_800ms"
        return self._status

    def submit_verb_prefix(self, text: str, *, flags: int = 0) -> str:
        """Mode B: approve only on exact `<ACTION_VERB> <4-CHAR-SHA256-PREFIX>`."""
        if is_injected_keyboard_event(flags) or is_injected_mouse_event(flags):
            self.record_injected_rejection("submit")
            return self._status
        if self.check_ttl():
            return self._status
        if self._status != "pending":
            return self._status
        if not self._verify_descriptor_integrity():
            logger.error(
                "red_modal.descriptor_tampered_reject request_id=%s",
                self._descriptor.request_id,
            )
            self._status = "deny"
            return self._status

        raw = text.strip()
        parts = raw.rsplit(None, 1)
        expected_verb = self._descriptor.action.strip().upper()
        if len(parts) == 2:
            verb_part = parts[0].strip().upper()
            prefix_part = parts[1].strip().upper()
            if (
                verb_part == expected_verb
                and len(prefix_part) == 4
                and hmac.compare_digest(prefix_part, self._prefix4)
            ):
                self._status = "approve"
                self._approval_mode = "verb_prefix"
                return self._status

        self.failed_verifications += 1
        return self._status

    def deny(self) -> str:
        """Immediately fail closed as `deny`."""
        self._hold_started_at = None
        if self._status == "pending":
            self._status = "deny"
        return self._status


@dataclass(frozen=True, slots=True)
class RedModalResult:
    """Outcome of a hardware-confirmed native Windows SafetyTier.RED approval prompt."""

    decision: Literal["approve", "deny", "timeout"]
    request_id: str
    source: str = "native_modal"
    digest: str = ""
    approval_mode: str = ""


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
    """Out-of-band Win32 Quarantine HWND with WDA exclusion, GDI hazard UI & LL hooks."""

    _CLASS_NAME = "SushiQuarantineWindow"

    def __init__(self) -> None:
        if not _IS_WIN:
            raise RuntimeError("Win32 Red modal requires Windows.")
        self._u32 = ctypes.windll.user32
        self._g32 = getattr(ctypes.windll, "gdi32", None)
        self._k32 = ctypes.windll.kernel32
        self._bind_types()
        self._lock = threading.Lock()
        self._active_tids: dict[str, int] = {}
        self._active_hwnds: dict[str, int] = {}
        self._active_controllers: dict[str, QuarantineDecisionController] = {}
        self._wndproc_ref: Any = None
        self._kbd_hook_ref: Any = None
        self._mouse_hook_ref: Any = None

    def _bind_types(self) -> None:
        u32 = self._u32
        g32 = self._g32
        k32 = self._k32
        if hasattr(u32, "RegisterClassExW"):
            u32.RegisterClassExW.argtypes = [ctypes.c_void_p]
            u32.RegisterClassExW.restype = wintypes.ATOM
        if hasattr(u32, "UnregisterClassW"):
            u32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HMODULE]
            u32.UnregisterClassW.restype = wintypes.BOOL
        if hasattr(u32, "CreateWindowExW"):
            u32.CreateWindowExW.argtypes = [
                wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wintypes.HWND, wintypes.HMENU, wintypes.HMODULE, wintypes.LPVOID,
            ]
            u32.CreateWindowExW.restype = wintypes.HWND
        if hasattr(u32, "DefWindowProcW"):
            u32.DefWindowProcW.argtypes = [
                wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
            ]
            u32.DefWindowProcW.restype = ctypes.c_ssize_t
        if hasattr(u32, "ShowWindow"):
            u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            u32.ShowWindow.restype = wintypes.BOOL
        if hasattr(u32, "SetForegroundWindow"):
            u32.SetForegroundWindow.argtypes = [wintypes.HWND]
            u32.SetForegroundWindow.restype = wintypes.BOOL
        if hasattr(u32, "GetForegroundWindow"):
            u32.GetForegroundWindow.argtypes = []
            u32.GetForegroundWindow.restype = wintypes.HWND
        if hasattr(u32, "GetAncestor"):
            u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            u32.GetAncestor.restype = wintypes.HWND
        if hasattr(u32, "WindowFromPoint"):
            u32.WindowFromPoint.argtypes = [wintypes.POINT]
            u32.WindowFromPoint.restype = wintypes.HWND
        if hasattr(u32, "IsChild"):
            u32.IsChild.argtypes = [wintypes.HWND, wintypes.HWND]
            u32.IsChild.restype = wintypes.BOOL
        if hasattr(u32, "SetWindowDisplayAffinity"):
            u32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
            u32.SetWindowDisplayAffinity.restype = wintypes.BOOL
        if hasattr(u32, "SetWindowsHookExW"):
            u32.SetWindowsHookExW.argtypes = [
                ctypes.c_int, _HOOKPROC_TYPE, wintypes.HINSTANCE, wintypes.DWORD
            ]
            u32.SetWindowsHookExW.restype = wintypes.HANDLE
        if hasattr(u32, "UnhookWindowsHookEx"):
            u32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
            u32.UnhookWindowsHookEx.restype = wintypes.BOOL
        if hasattr(u32, "CallNextHookEx"):
            u32.CallNextHookEx.argtypes = [
                wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
            ]
            u32.CallNextHookEx.restype = ctypes.c_ssize_t
        if hasattr(u32, "SetTimer"):
            u32.SetTimer.argtypes = [
                wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p
            ]
            u32.SetTimer.restype = ctypes.c_size_t
        if hasattr(u32, "KillTimer"):
            u32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
            u32.KillTimer.restype = wintypes.BOOL
        if hasattr(u32, "GetMessageW"):
            u32.GetMessageW.argtypes = [
                ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT
            ]
            u32.GetMessageW.restype = ctypes.c_int
        if hasattr(u32, "TranslateMessage"):
            u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
            u32.TranslateMessage.restype = wintypes.BOOL
        if hasattr(u32, "DispatchMessageW"):
            u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
            u32.DispatchMessageW.restype = ctypes.c_ssize_t
        if hasattr(u32, "PostQuitMessage"):
            u32.PostQuitMessage.argtypes = [ctypes.c_int]
            u32.PostQuitMessage.restype = None
        if hasattr(u32, "DestroyWindow"):
            u32.DestroyWindow.argtypes = [wintypes.HWND]
            u32.DestroyWindow.restype = wintypes.BOOL
        if hasattr(u32, "InvalidateRect"):
            u32.InvalidateRect.argtypes = [
                wintypes.HWND, ctypes.POINTER(wintypes.RECT), wintypes.BOOL
            ]
            u32.InvalidateRect.restype = wintypes.BOOL
        if hasattr(u32, "GetAsyncKeyState"):
            u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
            u32.GetAsyncKeyState.restype = ctypes.c_short
        if hasattr(u32, "GetWindowTextLengthW"):
            u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
            u32.GetWindowTextLengthW.restype = ctypes.c_int
        if hasattr(u32, "GetWindowTextW"):
            u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            u32.GetWindowTextW.restype = ctypes.c_int
        if hasattr(u32, "BeginPaint"):
            u32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
            u32.BeginPaint.restype = wintypes.HDC
        if hasattr(u32, "EndPaint"):
            u32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
            u32.EndPaint.restype = wintypes.BOOL
        if hasattr(u32, "FillRect"):
            u32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
            u32.FillRect.restype = ctypes.c_int
        if hasattr(u32, "DrawTextW"):
            u32.DrawTextW.argtypes = [
                wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int,
                ctypes.POINTER(wintypes.RECT), wintypes.UINT,
            ]
            u32.DrawTextW.restype = ctypes.c_int
        if hasattr(u32, "GetClientRect"):
            u32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            u32.GetClientRect.restype = wintypes.BOOL
        if hasattr(u32, "GetSystemMetrics"):
            u32.GetSystemMetrics.argtypes = [ctypes.c_int]
            u32.GetSystemMetrics.restype = ctypes.c_int
        if hasattr(u32, "MessageBoxW"):
            u32.MessageBoxW.argtypes = [
                wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT
            ]
            u32.MessageBoxW.restype = ctypes.c_int
        if hasattr(u32, "LoadCursorW"):
            u32.LoadCursorW.argtypes = [wintypes.HMODULE, ctypes.c_void_p]
            u32.LoadCursorW.restype = wintypes.HANDLE
        if hasattr(u32, "SetCursor"):
            u32.SetCursor.argtypes = [wintypes.HANDLE]
            u32.SetCursor.restype = wintypes.HANDLE
        if hasattr(k32, "GetModuleHandleW"):
            k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            k32.GetModuleHandleW.restype = wintypes.HMODULE
        if hasattr(k32, "GetCurrentThreadId"):
            k32.GetCurrentThreadId.argtypes = []
            k32.GetCurrentThreadId.restype = wintypes.DWORD
        if hasattr(u32, "PostMessageW"):
            u32.PostMessageW.argtypes = [
                wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
            ]
            u32.PostMessageW.restype = wintypes.BOOL
        if hasattr(u32, "EnumThreadWindows"):
            self._enum_proc_type: Any = ctypes.WINFUNCTYPE(
                wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
            )
            u32.EnumThreadWindows.argtypes = [
                wintypes.DWORD, self._enum_proc_type, wintypes.LPARAM
            ]
            u32.EnumThreadWindows.restype = wintypes.BOOL
        if hasattr(u32, "GetClassNameW"):
            u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            u32.GetClassNameW.restype = ctypes.c_int
        if g32 is not None:
            if hasattr(g32, "CreateSolidBrush"):
                g32.CreateSolidBrush.argtypes = [wintypes.DWORD]
                g32.CreateSolidBrush.restype = wintypes.HBRUSH
            if hasattr(g32, "CreatePen"):
                g32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.DWORD]
                g32.CreatePen.restype = wintypes.HPEN
            if hasattr(g32, "CreateFontW"):
                g32.CreateFontW.argtypes = [
                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                    wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                    wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                    wintypes.LPCWSTR,
                ]
                g32.CreateFontW.restype = wintypes.HFONT
            if hasattr(g32, "SelectObject"):
                g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
                g32.SelectObject.restype = wintypes.HGDIOBJ
            if hasattr(g32, "DeleteObject"):
                g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
                g32.DeleteObject.restype = wintypes.BOOL
            if hasattr(g32, "MoveToEx"):
                g32.MoveToEx.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
                g32.MoveToEx.restype = wintypes.BOOL
            if hasattr(g32, "LineTo"):
                g32.LineTo.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
                g32.LineTo.restype = wintypes.BOOL
            if hasattr(g32, "SetTextColor"):
                g32.SetTextColor.argtypes = [wintypes.HDC, wintypes.DWORD]
                g32.SetTextColor.restype = wintypes.DWORD
            if hasattr(g32, "SetBkMode"):
                g32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
                g32.SetBkMode.restype = ctypes.c_int

    def _supports_quarantine_hwnd(self) -> bool:
        req_u32 = (
            "RegisterClassExW", "CreateWindowExW", "SetWindowDisplayAffinity",
            "SetWindowsHookExW", "UnhookWindowsHookEx", "CallNextHookEx",
            "BeginPaint", "EndPaint", "FillRect", "DrawTextW", "GetClientRect",
        )
        req_g32 = ("CreateSolidBrush", "CreatePen", "CreateFontW", "SelectObject", "DeleteObject")
        return self._g32 is not None and all(
            hasattr(self._u32, fn) for fn in req_u32
        ) and all(hasattr(self._g32, fn) for fn in req_g32)

    def _apply_wda(self, hwnd: int) -> int:
        if bool(self._u32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)):
            return WDA_EXCLUDEFROMCAPTURE
        logger.warning(
            "red_modal.wda_exclude_from_capture_failed hwnd=%s fallback=WDA_MONITOR",
            hwnd,
        )
        if bool(self._u32.SetWindowDisplayAffinity(hwnd, WDA_MONITOR)):
            return WDA_MONITOR
        logger.warning("red_modal.wda_monitor_fallback_failed hwnd=%s", hwnd)
        return 0

    def _paint_quarantine_ui(
        self,
        hwnd: int,
        descriptor: CanonicalApprovalDescriptor,
        controller: QuarantineDecisionController,
    ) -> None:
        u32, g32 = self._u32, self._g32
        assert g32 is not None
        ps = _PAINTSTRUCT()
        hdc = u32.BeginPaint(hwnd, ctypes.byref(ps))
        if not hdc:
            return
        created_objs: list[Any] = []
        old_font: Any = None
        old_pen: Any = None
        try:
            rc = wintypes.RECT()
            u32.GetClientRect(hwnd, ctypes.byref(rc))
            w = max(560, int(rc.right - rc.left))
            h = max(420, int(rc.bottom - rc.top))

            br_bg = g32.CreateSolidBrush(_CR_ESPRESSO_BG)
            br_header = g32.CreateSolidBrush(_CR_AMBER_OCHRE)
            br_panel = g32.CreateSolidBrush(_CR_PANEL_BG)
            br_track = g32.CreateSolidBrush(_CR_DECK_BG)
            br_fill = g32.CreateSolidBrush(_CR_SAGE_OXIDE)
            pen_hazard = g32.CreatePen(PS_SOLID, 6, _CR_AMBER_OCHRE)
            pen_border = g32.CreatePen(PS_SOLID, 3, _CR_AMBER_OCHRE)
            font_body = g32.CreateFontW(
                16, 0, 0, 0, 600, 0, 0, 0, 1, 0, 0, 0, 0, "Consolas"
            )
            created_objs.extend(
                [br_bg, br_header, br_panel, br_track, br_fill, pen_hazard, pen_border, font_body]
            )

            full_rc = wintypes.RECT(0, 0, w, h)
            u32.FillRect(hdc, ctypes.byref(full_rc), br_bg)

            # Top & bottom NASA-STD-3001 diagonal hazard stripes
            old_pen = g32.SelectObject(hdc, pen_hazard)
            for sx in range(-24, w + 24, 18):
                g32.MoveToEx(hdc, sx, 22, None)
                g32.LineTo(hdc, sx + 22, 0)
                g32.MoveToEx(hdc, sx, h, None)
                g32.LineTo(hdc, sx + 22, h - 22)

            # Reverse-video header strip
            hdr_rc = wintypes.RECT(12, 26, w - 12, 56)
            u32.FillRect(hdc, ctypes.byref(hdr_rc), br_header)
            g32.SetBkMode(hdc, TRANSPARENT)
            old_font = g32.SelectObject(hdc, font_body)
            g32.SetTextColor(hdc, _CR_ESPRESSO_BG)
            u32.DrawTextW(
                hdc,
                "TIER-3 QUARANTINE — IRREVERSIBLE ACTION",
                -1,
                ctypes.byref(hdr_rc),
                DT_CENTER | DT_VCENTER | DT_SINGLELINE,
            )

            # Verbatim canonical descriptor panel
            desc_rc = wintypes.RECT(14, 66, w - 14, 240)
            u32.FillRect(hdc, ctypes.byref(desc_rc), br_panel)
            g32.SetTextColor(hdc, _CR_WARM_BONE)
            args_json = json.dumps(descriptor.resolved_args, sort_keys=True, ensure_ascii=False)
            details_json = json.dumps(descriptor.details, sort_keys=True, ensure_ascii=False)
            verbatim_text = (
                f"ACTION: {descriptor.action}   |   REQ: {descriptor.request_id}\n"
                f"SESSION: {descriptor.session_id}   |   NONCE: {descriptor.nonce}\n"
                f"ARGS: {args_json}\n"
                f"DETAILS: {details_json}\n"
                f"EXPIRES AT: {descriptor.expires_at}"
            )
            pad_rc = wintypes.RECT(22, 74, w - 22, 232)
            u32.DrawTextW(hdc, verbatim_text, -1, ctypes.byref(pad_rc), DT_LEFT | DT_WORDBREAK)

            # Full SHA-256 + 4-char highlighted prefix
            dig_rc = wintypes.RECT(14, 248, w - 14, 286)
            u32.FillRect(hdc, ctypes.byref(dig_rc), br_track)
            g32.SetTextColor(hdc, _CR_AMBER_OCHRE)
            dig_txt = f"PREFIX: [{controller.prefix4}]   SHA-256: {controller.expected_digest}"
            dig_pad = wintypes.RECT(22, 254, w - 22, 282)
            u32.DrawTextW(hdc, dig_txt, -1, ctypes.byref(dig_pad), DT_LEFT | DT_WORDBREAK)

            # Dual friction instructions + live TTL countdown
            g32.SetTextColor(hdc, _CR_VERMILION)
            ttl_rem = controller.remaining_seconds()
            instr_txt = (
                f"HOLD Ctrl+Alt+Enter (800 ms) OR TYPE '{descriptor.action.upper()} "
                f"{controller.prefix4}'  |  EXPIRES IN {ttl_rem:.1f}s (FAIL-CLOSED)"
            )
            instr_rc = wintypes.RECT(16, 292, w - 16, 326)
            u32.DrawTextW(hdc, instr_txt, -1, ctypes.byref(instr_rc), DT_LEFT | DT_WORDBREAK)

            # 800 ms hold progress bar
            bar_bg = wintypes.RECT(16, 330, w - 16, 344)
            u32.FillRect(hdc, ctypes.byref(bar_bg), br_track)
            prog = controller.hold_progress()
            if prog > 0.0:
                fill_w = max(4, int((w - 32) * prog))
                bar_fg = wintypes.RECT(16, 330, 16 + fill_w, 344)
                u32.FillRect(hdc, ctypes.byref(bar_fg), br_fill)
        finally:
            if old_font:
                g32.SelectObject(hdc, old_font)
            if old_pen:
                g32.SelectObject(hdc, old_pen)
            for obj in created_objs:
                if obj:
                    g32.DeleteObject(obj)
            u32.EndPaint(hwnd, ctypes.byref(ps))

    def _read_edit_text(self, edit_hwnd: int) -> str:
        if not edit_hwnd:
            return ""
        length = int(self._u32.GetWindowTextLengthW(edit_hwnd))
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        self._u32.GetWindowTextW(edit_hwnd, buf, length + 1)
        return buf.value

    def show_red_modal(
        self,
        *,
        request_id: str,
        action: str,
        summary: str,
        timeout_s: float,
        descriptor: CanonicalApprovalDescriptor | None = None,
    ) -> str:
        if not self._supports_quarantine_hwnd():
            return self._show_legacy_messagebox(
                request_id=request_id, action=action, summary=summary, timeout_s=timeout_s
            )

        active_desc = descriptor or build_canonical_approval_descriptor(
            request_id=request_id,
            action=action,
            resolved_args={"summary": summary},
            details={"summary": summary},
            session_id="default",
            nonce=request_id,
            expires_at="",
        )
        expected_digest = compute_approval_digest(active_desc)
        controller = QuarantineDecisionController(
            descriptor=active_desc,
            expected_digest=expected_digest,
            ttl_s=timeout_s,
        )

        u32 = self._u32
        k32 = self._k32
        hinst = k32.GetModuleHandleW(None)
        tid = int(k32.GetCurrentThreadId()) if hasattr(k32, "GetCurrentThreadId") else 0
        cls_name = f"{self._CLASS_NAME}_{tid}_{threading.get_ident()}"
        hwnd_box: list[int] = [0]
        edit_hwnd_box: list[int] = [0]

        def _is_target(target_hwnd: int) -> bool:
            q_hwnd = hwnd_box[0]
            if not q_hwnd or not target_hwnd:
                return False
            if target_hwnd == q_hwnd:
                return True
            is_child_fn = getattr(u32, "IsChild", None)
            if callable(is_child_fn) and bool(is_child_fn(q_hwnd, target_hwnd)):
                return True
            anc_fn = getattr(u32, "GetAncestor", None)
            return bool(callable(anc_fn) and int(anc_fn(target_hwnd, GA_ROOT) or 0) == q_hwnd)

        def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if (
                msg == 0x0020  # WM_SETCURSOR
                and (lparam & 0xFFFF) == 1  # HTCLIENT
                and arrow_cursor
                and callable(getattr(u32, "SetCursor", None))
            ):
                u32.SetCursor(arrow_cursor)
                return 1
            if msg == WM_PAINT:
                self._paint_quarantine_ui(hwnd, active_desc, controller)
                return 0
            if msg == WM_COMMAND:
                ctrl_id = wparam & 0xFFFF
                if ctrl_id == _ID_BTN_DENY:
                    controller.deny()
                    u32.DestroyWindow(hwnd)
                    return 0
                if ctrl_id == _ID_BTN_APPROVE:
                    txt = self._read_edit_text(edit_hwnd_box[0])
                    if controller.submit_verb_prefix(txt) == "approve":
                        u32.DestroyWindow(hwnd)
                    else:
                        u32.InvalidateRect(hwnd, None, True)
                    return 0
            if msg in (WM_KEYDOWN, WM_SYSKEYDOWN) and int(wparam) == VK_ESCAPE:
                controller.deny()
                u32.DestroyWindow(hwnd)
                return 0
            if msg == WM_TIMER:
                get_key = getattr(u32, "GetAsyncKeyState", None)
                if callable(get_key):
                    ctrl_down = bool(int(get_key(VK_CONTROL)) & 0x8000)
                    alt_down = bool(int(get_key(VK_MENU)) & 0x8000)
                    enter_down = bool(int(get_key(VK_RETURN)) & 0x8000)
                    esc_down = bool(int(get_key(VK_ESCAPE)) & 0x8000)
                    status = controller.on_physical_key_state(
                        ctrl_down=ctrl_down,
                        alt_down=alt_down,
                        enter_down=enter_down,
                        esc_down=esc_down,
                    )
                else:
                    status = controller.poll_hold()
                if status in ("approve", "deny", "expired"):
                    u32.DestroyWindow(hwnd)
                else:
                    u32.InvalidateRect(hwnd, None, False)
                return 0
            if msg == WM_KILLFOCUS:
                controller.on_physical_key_state(
                    ctrl_down=False, alt_down=False, enter_down=False
                )
                return 0
            if msg == WM_CLOSE:
                controller.deny()
                u32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                u32.PostQuitMessage(0)
                return 0
            return int(u32.DefWindowProcW(hwnd, msg, wparam, lparam))

        load_cur = getattr(u32, "LoadCursorW", None)
        arrow_cursor = (
            int(load_cur(None, ctypes.c_void_p(_IDC_ARROW)) or 0) if callable(load_cur) else 0
        )
        self._wndproc_ref = _WNDPROC_TYPE(_wndproc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = arrow_cursor
        wc.lpszClassName = cls_name
        u32.RegisterClassExW(ctypes.byref(wc))

        hhk_kbd: Any = None
        hhk_mouse: Any = None
        hwnd = 0
        try:
            screen_w = int(u32.GetSystemMetrics(0) or 1920)
            screen_h = int(u32.GetSystemMetrics(1) or 1080)
            win_w, win_h = 580, 430
            x = max(20, (screen_w - win_w) // 2)
            y = max(20, (screen_h - win_h) // 2)
            hwnd = int(
                u32.CreateWindowExW(
                    WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
                    cls_name,
                    "Sushi Tier-3 Quarantine",
                    WS_POPUP | WS_VISIBLE | WS_BORDER,
                    x,
                    y,
                    win_w,
                    win_h,
                    None,
                    None,
                    hinst,
                    None,
                )
                or 0
            )
            if not hwnd:
                return "deny"
            hwnd_box[0] = hwnd
            with self._lock:
                self._active_hwnds[request_id] = hwnd
                self._active_controllers[request_id] = controller
            self._apply_wda(hwnd)

            edit_hwnd = int(
                u32.CreateWindowExW(
                    0,
                    "EDIT",
                    "",
                    WS_CHILD | WS_VISIBLE | WS_BORDER | WS_TABSTOP | ES_AUTOHSCROLL,
                    16,
                    354,
                    290,
                    28,
                    hwnd,
                    wintypes.HMENU(_ID_EDIT_VERIFY),
                    hinst,
                    None,
                )
                or 0
            )
            edit_hwnd_box[0] = edit_hwnd
            u32.CreateWindowExW(
                0,
                "BUTTON",
                "VERIFY & APPROVE",
                WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON,
                314,
                354,
                142,
                28,
                hwnd,
                wintypes.HMENU(_ID_BTN_APPROVE),
                hinst,
                None,
            )
            u32.CreateWindowExW(
                0,
                "BUTTON",
                "DENY (ESC)",
                WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_DEFPUSHBUTTON,
                464,
                354,
                100,
                28,
                hwnd,
                wintypes.HMENU(_ID_BTN_DENY),
                hinst,
                None,
            )

            def _kbd_hook(ncode: int, wparam: int, lparam: int) -> int:
                if ncode >= 0 and lparam:
                    kbd = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    if is_injected_keyboard_event(kbd.flags):
                        fg = int(u32.GetForegroundWindow() or 0)
                        if _is_target(fg):
                            controller.record_injected_rejection("keyboard")
                            return 1
                return int(u32.CallNextHookEx(hhk_kbd, ncode, wparam, lparam))

            def _mouse_hook(ncode: int, wparam: int, lparam: int) -> int:
                if ncode >= 0 and lparam:
                    ms = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    if is_injected_mouse_event(ms.flags):
                        win_from_pt = getattr(u32, "WindowFromPoint", None)
                        hit = int(win_from_pt(ms.pt) or 0) if callable(win_from_pt) else 0
                        fg = int(u32.GetForegroundWindow() or 0)
                        if _is_target(hit) or _is_target(fg):
                            controller.record_injected_rejection("mouse")
                            return 1
                return int(u32.CallNextHookEx(hhk_mouse, ncode, wparam, lparam))

            self._kbd_hook_ref = _HOOKPROC_TYPE(_kbd_hook)
            self._mouse_hook_ref = _HOOKPROC_TYPE(_mouse_hook)
            hhk_kbd = u32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kbd_hook_ref, hinst, 0)
            hhk_mouse = u32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_hook_ref, hinst, 0)

            u32.ShowWindow(hwnd, SW_SHOW)
            u32.SetForegroundWindow(hwnd)
            if hasattr(u32, "SetTimer"):
                u32.SetTimer(hwnd, 1, 50, None)

            msg = wintypes.MSG()
            while controller.status == "pending":
                res = int(u32.GetMessageW(ctypes.byref(msg), None, 0, 0))
                if res <= 0:
                    break
                if msg.message in (WM_KEYDOWN, WM_SYSKEYDOWN) and msg.hwnd == edit_hwnd:
                    if int(msg.wParam) == VK_RETURN:
                        txt = self._read_edit_text(edit_hwnd)
                        if controller.submit_verb_prefix(txt) == "approve":
                            u32.DestroyWindow(hwnd)
                        else:
                            u32.InvalidateRect(hwnd, None, True)
                        continue
                    if int(msg.wParam) == VK_ESCAPE:
                        controller.deny()
                        u32.DestroyWindow(hwnd)
                        continue
                u32.TranslateMessage(ctypes.byref(msg))
                u32.DispatchMessageW(ctypes.byref(msg))
                if controller.check_ttl():
                    break
        finally:
            if hhk_kbd:
                with contextlib.suppress(Exception):
                    u32.UnhookWindowsHookEx(hhk_kbd)
            if hhk_mouse:
                with contextlib.suppress(Exception):
                    u32.UnhookWindowsHookEx(hhk_mouse)
            if hwnd and hasattr(u32, "KillTimer"):
                with contextlib.suppress(Exception):
                    u32.KillTimer(hwnd, 1)
            if hwnd:
                with contextlib.suppress(Exception):
                    u32.DestroyWindow(hwnd)
            with contextlib.suppress(Exception):
                u32.UnregisterClassW(cls_name, hinst)
            with self._lock:
                self._active_hwnds.pop(request_id, None)
                self._active_controllers.pop(request_id, None)

        if controller.status == "approve":
            return "approve"
        if controller.status == "expired":
            return "expired"
        return "deny"

    def _show_legacy_messagebox(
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
        """Dismiss an active Win32 Quarantine HWND or dialog owned by `request_id` fail-closed."""
        with self._lock:
            hwnd = self._active_hwnds.pop(request_id, None)
            ctrl = self._active_controllers.pop(request_id, None)
            tid = self._active_tids.pop(request_id, None)
        if ctrl is not None:
            ctrl.deny()
        if hwnd and hasattr(self._u32, "PostMessageW"):
            with contextlib.suppress(Exception):
                self._u32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        if not tid or not hasattr(self._u32, "EnumThreadWindows"):
            return

        def _close_dlg(dlg_hwnd: int, _lparam: int) -> bool:
            if hasattr(self._u32, "GetClassNameW"):
                buf = ctypes.create_unicode_buffer(32)
                self._u32.GetClassNameW(dlg_hwnd, buf, 32)
                if buf.value != "#32770":
                    return True
            if hasattr(self._u32, "PostMessageW"):
                self._u32.PostMessageW(dlg_hwnd, WM_COMMAND, IDNO, 0)
                self._u32.PostMessageW(dlg_hwnd, WM_CLOSE, 0, 0)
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
        self._accepts_descriptor = (
            "descriptor" in inspect.signature(self._backend.show_red_modal).parameters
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
        descriptor: CanonicalApprovalDescriptor | None = None,
    ) -> RedModalResult:
        """Display native Quarantine modal and fail closed (`timeout` / `deny`) on expiry."""
        bounded_timeout = max(0.01, float(timeout_s))
        kwargs: dict[str, Any] = {
            "request_id": request_id,
            "action": action,
            "summary": summary,
            "timeout_s": bounded_timeout,
        }
        if self._accepts_descriptor and descriptor is not None:
            kwargs["descriptor"] = descriptor
        try:
            raw = await asyncio.wait_for(
                asyncio.to_thread(self._backend.show_red_modal, **kwargs),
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
        if norm == "approve":
            decision: Literal["approve", "deny", "timeout"] = "approve"
        elif norm in ("timeout", "expired"):
            decision = "timeout"
        else:
            decision = "deny"
        digest_val = descriptor.digest if (decision == "approve" and descriptor is not None) else ""
        return RedModalResult(decision=decision, request_id=request_id, digest=digest_val)
