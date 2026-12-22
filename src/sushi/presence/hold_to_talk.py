"""Global Win32 WH_KEYBOARD_LL hold-to-talk hotkey monitor (default `ctrl+space`)."""

from __future__ import annotations

import contextlib
import ctypes
import logging
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes
from typing import Any, Literal

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012

LLKHF_INJECTED = 0x10
LLKHF_LOWER_IL_INJECTED = 0x02

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_SPACE = 0x20
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LMENU = 0xA4
VK_RMENU = 0xA5

_MODIFIER_GROUPS: dict[str, frozenset[int]] = {
    "ctrl": frozenset({VK_CONTROL, VK_LCONTROL, VK_RCONTROL}),
    "control": frozenset({VK_CONTROL, VK_LCONTROL, VK_RCONTROL}),
    "alt": frozenset({VK_MENU, VK_LMENU, VK_RMENU}),
    "shift": frozenset({VK_SHIFT, VK_LSHIFT, VK_RSHIFT}),
    "win": frozenset({VK_LWIN, VK_RWIN}),
    "lwin": frozenset({VK_LWIN}),
    "rwin": frozenset({VK_RWIN}),
}

_PRIMARY_VKS: dict[str, int] = {
    "space": VK_SPACE,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "f1": 0x70,
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f5": 0x74,
    "f6": 0x75,
    "f7": 0x76,
    "f8": 0x77,
    "f9": 0x78,
    "f10": 0x79,
    "f11": 0x7A,
    "f12": 0x7B,
}


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


_HOOKPROC_TYPE = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
)


def parse_shortcut_spec(shortcut: str) -> tuple[str, tuple[frozenset[int], ...], int]:
    """Parse shortcut string (e.g. `ctrl+space`) into `(normalized, mod_groups, primary_vk)`."""
    raw = str(shortcut or "ctrl+space").strip().lower()
    tokens = [tok.strip() for tok in raw.split("+") if tok.strip()]
    if not tokens:
        raise ValueError("Hold-to-talk shortcut cannot be empty.")

    mod_groups: list[frozenset[int]] = []
    primary_vk: int | None = None
    norm_tokens: list[str] = []

    for tok in tokens:
        if tok in _MODIFIER_GROUPS:
            mod_groups.append(_MODIFIER_GROUPS[tok])
            norm_tokens.append("ctrl" if tok == "control" else tok)
            continue
        if tok in _PRIMARY_VKS:
            primary_vk = _PRIMARY_VKS[tok]
            norm_tokens.append(tok)
            continue
        if len(tok) == 1 and tok.isalnum():
            primary_vk = ord(tok.upper())
            norm_tokens.append(tok)
            continue
        raise ValueError(f"Unsupported shortcut token '{tok}' in '{shortcut}'.")

    if primary_vk is None:
        raise ValueError(f"Shortcut '{shortcut}' must include a primary key (e.g. space).")
    return "+".join(norm_tokens), tuple(mod_groups), primary_vk


class HoldToTalkMonitor:
    """Global hold-to-talk keyboard monitor supporting live shortcut rebinding."""

    def __init__(
        self,
        *,
        shortcut: str = "ctrl+space",
        headless: bool = False,
        on_press: Callable[[], None] | None = None,
        on_release: Callable[[], None] | None = None,
    ) -> None:
        self._headless = headless or (not _IS_WIN)
        self._on_press = on_press
        self._on_release = on_release
        self._lock = threading.RLock()
        norm, mod_groups, primary_vk = parse_shortcut_spec(shortcut)
        self._shortcut = norm
        self._mod_groups = mod_groups
        self._primary_vk = primary_vk
        self._pressed_vks: set[int] = set()
        self._active = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._thread_id: int = 0
        self._hook_ref: Any = None

    @property
    def shortcut(self) -> str:
        """Current normalized hold-to-talk shortcut string."""
        with self._lock:
            return self._shortcut

    @property
    def is_holding(self) -> bool:
        """True while the configured hold-to-talk combo is currently pressed."""
        with self._lock:
            return self._active

    @property
    def is_running(self) -> bool:
        """True while the background keyboard hook thread is active."""
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def update_shortcut(self, shortcut: str) -> str:
        """Reconfigure the monitored hold-to-talk shortcut live."""
        norm, mod_groups, primary_vk = parse_shortcut_spec(shortcut)
        with self._lock:
            self._shortcut = norm
            self._mod_groups = mod_groups
            self._primary_vk = primary_vk
            self._active = False
            self._pressed_vks.clear()
        return norm

    def process_key_event(
        self,
        vk_code: int,
        *,
        is_key_down: bool,
        is_injected: bool,
    ) -> Literal["start", "release"] | None:
        """Process one low-level key event and emit `start`/`release` on transitions."""
        if is_injected:
            return None
        action: Literal["start", "release"] | None = None
        with self._lock:
            if is_key_down:
                self._pressed_vks.add(int(vk_code))
                if not self._active and int(vk_code) == self._primary_vk and all(
                    bool(self._pressed_vks & grp) for grp in self._mod_groups
                ):
                    self._active = True
                    action = "start"
            else:
                self._pressed_vks.discard(int(vk_code))
                if self._active:
                    primary_released = int(vk_code) == self._primary_vk
                    modifier_missing = any(
                        not (self._pressed_vks & grp) for grp in self._mod_groups
                    )
                    if primary_released or modifier_missing:
                        self._active = False
                        action = "release"

        if action == "start" and self._on_press is not None:
            try:
                self._on_press()
            except Exception:
                logger.exception("hold_to_talk.on_press_failed")
        elif action == "release" and self._on_release is not None:
            try:
                self._on_release()
            except Exception:
                logger.exception("hold_to_talk.on_release_failed")
        return action

    def start(self) -> None:
        """Start the Win32 `WH_KEYBOARD_LL` pump thread when not headless."""
        if self._headless:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            ready_ev = threading.Event()

            def _pump() -> None:
                u32 = ctypes.windll.user32
                k32 = ctypes.windll.kernel32
                self._thread_id = int(k32.GetCurrentThreadId())
                u32.SetWindowsHookExW.argtypes = [
                    ctypes.c_int,
                    _HOOKPROC_TYPE,
                    wintypes.HINSTANCE,
                    wintypes.DWORD,
                ]
                u32.SetWindowsHookExW.restype = wintypes.HHOOK
                u32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
                u32.UnhookWindowsHookEx.restype = wintypes.BOOL
                u32.CallNextHookEx.argtypes = [
                    wintypes.HHOOK,
                    ctypes.c_int,
                    wintypes.WPARAM,
                    wintypes.LPARAM,
                ]
                u32.CallNextHookEx.restype = ctypes.c_ssize_t
                u32.GetMessageW.argtypes = [
                    ctypes.POINTER(wintypes.MSG),
                    wintypes.HWND,
                    wintypes.UINT,
                    wintypes.UINT,
                ]
                u32.GetMessageW.restype = ctypes.c_int

                hhk: int = 0

                def _hook(ncode: int, wparam: int, lparam: int) -> int:
                    if ncode >= 0 and lparam:
                        kbd = ctypes.cast(lparam, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                        is_down = wparam in (WM_KEYDOWN, WM_SYSKEYDOWN)
                        is_up = wparam in (WM_KEYUP, WM_SYSKEYUP)
                        if is_down or is_up:
                            injected = bool(
                                int(kbd.flags) & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED)
                            )
                            self.process_key_event(
                                int(kbd.vkCode),
                                is_key_down=is_down,
                                is_injected=injected,
                            )
                    return int(u32.CallNextHookEx(hhk, ncode, wparam, lparam))

                self._hook_ref = _HOOKPROC_TYPE(_hook)
                hinst = k32.GetModuleHandleW(None)
                hhk = int(u32.SetWindowsHookExW(WH_KEYBOARD_LL, self._hook_ref, hinst, 0) or 0)
                ready_ev.set()
                if not hhk:
                    logger.warning("hold_to_talk.hook_install_failed")
                    return
                try:
                    msg = wintypes.MSG()
                    while not self._stop_event.is_set():
                        res = int(u32.GetMessageW(ctypes.byref(msg), None, 0, 0))
                        if res <= 0:
                            break
                        u32.TranslateMessage(ctypes.byref(msg))
                        u32.DispatchMessageW(ctypes.byref(msg))
                finally:
                    with contextlib.suppress(Exception):
                        u32.UnhookWindowsHookEx(hhk)
                    self._thread_id = 0

            self._thread = threading.Thread(
                target=_pump, name="sushi-hold-to-talk", daemon=True
            )
            self._thread.start()
        ready_ev.wait(timeout=1.5)

    def stop(self) -> None:
        """Unhook `WH_KEYBOARD_LL` and stop the background message pump cleanly."""
        with self._lock:
            self._stop_event.set()
            tid = self._thread_id
            thread = self._thread
            self._thread = None
            self._active = False
            self._pressed_vks.clear()
        if tid and _IS_WIN:
            with contextlib.suppress(Exception):
                ctypes.windll.user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
