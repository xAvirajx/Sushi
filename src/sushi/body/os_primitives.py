"""Clean, deterministic Windows OS primitives (`shell=False`, zero silent catches)."""

from __future__ import annotations

import ctypes
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import psutil

from sushi.body.path_jail import (
    PathJailViolation,
    resolve_jailed_relative_path,
    validate_workspace_segment,
)
from sushi.core.redaction import scrub_child_env

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"
_CREATE_NO_WINDOW = 0x08000000 if _IS_WIN else 0
_SW_SHOW = 5
_SW_RESTORE = 9
_VK_MENU = 0x12
_INPUT_KEYBOARD = 1
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
SUSHI_SYNTHETIC_EXTRA_INFO = 0x5355_5348
_IGNORED_WINDOW_TITLES = frozenset({"Default IME", "MSCTFIME UI", "Program Manager"})

_EXTENDED_VKS = frozenset({0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C})
_MODIFIER_VKS: dict[str, int] = {
    "ctrl": 0x11,
    "control": 0x11,
    "win": 0x5B,
    "lwin": 0x5B,
    "rwin": 0x5C,
    "alt": 0x12,
    "shift": 0x10,
}
_KEY_VKS: dict[str, int] = {
    **_MODIFIER_VKS,
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "media_next": 0xB0,
    "media_prev": 0xB1,
    "media_previous": 0xB1,
    "media_stop": 0xB2,
    "media_play_pause": 0xB3,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}

_APP_TITLE_HINTS: dict[str, tuple[str, ...]] = {
    "notepad": ("notepad",),
    "calc": ("calculator",),
    "calculator": ("calculator",),
    "explorer": ("file explorer", "explorer"),
    "file explorer": ("file explorer", "explorer"),
    "paint": ("paint",),
    "mspaint": ("paint",),
    "edge": ("microsoft edge", "edge"),
    "msedge": ("microsoft edge", "edge"),
    "chrome": ("google chrome", "chrome"),
    "firefox": ("mozilla firefox", "firefox"),
    "brave": ("brave",),
    "code": ("visual studio code",),
    "vscode": ("visual studio code",),
    "cursor": ("cursor",),
    "antigravity": ("antigravity",),
    "agy": ("antigravity",),
    "terminal": ("terminal", "powershell", "command prompt"),
    "wt": ("terminal", "powershell", "command prompt"),
    "spotify": ("spotify",),
    "whatsapp": ("whatsapp",),
    "whatsapp desktop": ("whatsapp",),
    "wispr": ("wispr flow", "wispr"),
    "wispr flow": ("wispr flow", "wispr"),
    "open wispr": ("wispr flow", "wispr"),
    "discord": ("discord",),
    "slack": ("slack",),
    "telegram": ("telegram",),
    "obsidian": ("obsidian",),
    "notion": ("notion",),
    "vlc": ("vlc",),
    "excel": ("excel",),
    "word": ("word",),
    "powerpoint": ("powerpoint",),
    "taskmgr": ("task manager",),
    "task manager": ("task manager",),
}


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


_WIN32_BOUND = False


def _configure_win32_apis() -> tuple[Any, Any]:
    """Bind explicit 64-bit ctypes argtypes/restype on user32 & kernel32 once."""
    global _WIN32_BOUND
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    if not _WIN32_BOUND:
        wnd_enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [wnd_enum_proc, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.BringWindowToTop.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        user32.AttachThreadInput.restype = wintypes.BOOL
        user32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]
        user32.SendInput.restype = wintypes.UINT
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = wintypes.BOOL
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HGLOBAL
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HGLOBAL]
        user32.SetClipboardData.restype = wintypes.HGLOBAL
        user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterClipboardFormatW.restype = wintypes.UINT
        user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int
        if hasattr(user32, "LockWorkStation"):
            user32.LockWorkStation.argtypes = []
            user32.LockWorkStation.restype = wintypes.BOOL
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalFree.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalUnlock.restype = wintypes.BOOL
        kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalSize.restype = ctypes.c_size_t
        _WIN32_BOUND = True
    return user32, kernel32

# Static allowlist for fast, safe app launch across PATH, Registry App Paths, install dirs & UWP
APP_ALLOWLIST: dict[str, str] = {
    "notepad": "notepad.exe",
    "calc": "calc.exe",
    "calculator": "calc.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "paint": "mspaint.exe",
    "mspaint": "mspaint.exe",
    "edge": "msedge.exe",
    "msedge": "msedge.exe",
    "chrome": "chrome.exe",
    "firefox": "firefox.exe",
    "brave": "brave.exe",
    "code": "code.exe",
    "vscode": "code.exe",
    "cursor": "cursor.exe",
    "antigravity": "antigravity.exe",
    "agy": "agy.exe",
    "terminal": "wt.exe",
    "wt": "wt.exe",
    "spotify": "spotify.exe",
    "whatsapp": "whatsapp.exe",
    "whatsapp desktop": "whatsapp.exe",
    "wispr": "wispr flow.exe",
    "wispr flow": "wispr flow.exe",
    "open wispr": "wispr flow.exe",
    "discord": "discord.exe",
    "slack": "slack.exe",
    "telegram": "telegram.exe",
    "obsidian": "obsidian.exe",
    "notion": "notion.exe",
    "vlc": "vlc.exe",
    "excel": "excel.exe",
    "word": "winword.exe",
    "powerpoint": "powerpnt.exe",
    "taskmgr": "taskmgr.exe",
    "task manager": "taskmgr.exe",
}

_AUMID_RE = re.compile(r"^[A-Za-z0-9._!\-]+$")
_APPS_FOLDER_PREFIX = "shell:AppsFolder\\"
_START_APPS_CACHE_TTL_S = 300.0
_START_APPS_CACHE_LOCK = threading.Lock()
_START_APPS_CACHE: tuple[float, list[tuple[str, str]]] = (0.0, [])

# Relative candidate paths checked beneath %ProgramFiles%, %ProgramFiles(x86)%,
# %LOCALAPPDATA%\Programs, and %LOCALAPPDATA% (when not found on PATH / App Paths).
_KNOWN_SAFE_INSTALL_RELPATHS: dict[str, tuple[tuple[str, str], ...]] = {
    "chrome.exe": (
        ("ProgramFiles", r"Google\Chrome\Application\chrome.exe"),
        ("ProgramFiles(x86)", r"Google\Chrome\Application\chrome.exe"),
        ("LOCALAPPDATA", r"Google\Chrome\Application\chrome.exe"),
    ),
    "msedge.exe": (
        ("ProgramFiles(x86)", r"Microsoft\Edge\Application\msedge.exe"),
        ("ProgramFiles", r"Microsoft\Edge\Application\msedge.exe"),
    ),
    "firefox.exe": (
        ("ProgramFiles", r"Mozilla Firefox\firefox.exe"),
        ("ProgramFiles(x86)", r"Mozilla Firefox\firefox.exe"),
    ),
    "brave.exe": (
        ("ProgramFiles", r"BraveSoftware\Brave-Browser\Application\brave.exe"),
        ("ProgramFiles(x86)", r"BraveSoftware\Brave-Browser\Application\brave.exe"),
        ("LOCALAPPDATA", r"BraveSoftware\Brave-Browser\Application\brave.exe"),
    ),
    "code.exe": (
        ("LOCALAPPDATA", r"Programs\Microsoft VS Code\Code.exe"),
        ("ProgramFiles", r"Microsoft VS Code\Code.exe"),
    ),
    "cursor.exe": (
        ("LOCALAPPDATA", r"Programs\cursor\Cursor.exe"),
        ("ProgramFiles", r"Cursor\Cursor.exe"),
    ),
    "antigravity.exe": (
        ("LOCALAPPDATA", r"Programs\Antigravity\Antigravity.exe"),
        ("LOCALAPPDATA", r"Antigravity\Antigravity.exe"),
        ("ProgramFiles", r"Antigravity\Antigravity.exe"),
    ),
    "agy.exe": (
        ("LOCALAPPDATA", r"agy\bin\agy.exe"),
        ("LOCALAPPDATA", r"Programs\agy\agy.exe"),
    ),
    "spotify.exe": (
        ("APPDATA", r"Spotify\Spotify.exe"),
        ("LOCALAPPDATA", r"Microsoft\WindowsApps\Spotify.exe"),
    ),
    "wispr flow.exe": (
        ("LOCALAPPDATA", r"WisprFlow\Wispr Flow.exe"),
        ("LOCALAPPDATA", r"Programs\Wispr Flow\Wispr Flow.exe"),
        ("LOCALAPPDATA", r"Programs\WisprFlow\Wispr Flow.exe"),
        ("ProgramFiles", r"Wispr Flow\Wispr Flow.exe"),
    ),
    "discord.exe": (
        ("LOCALAPPDATA", r"Discord\Update.exe"),
        ("LOCALAPPDATA", r"Programs\Discord\Discord.exe"),
    ),
    "slack.exe": (
        ("LOCALAPPDATA", r"slack\slack.exe"),
        ("ProgramFiles", r"Slack\slack.exe"),
    ),
    "telegram.exe": (
        ("APPDATA", r"Telegram Desktop\Telegram.exe"),
        ("LOCALAPPDATA", r"Programs\Telegram Desktop\Telegram.exe"),
        ("ProgramFiles", r"Telegram Desktop\Telegram.exe"),
    ),
    "obsidian.exe": (
        ("LOCALAPPDATA", r"Programs\Obsidian\Obsidian.exe"),
        ("LOCALAPPDATA", r"Obsidian\Obsidian.exe"),
        ("ProgramFiles", r"Obsidian\Obsidian.exe"),
    ),
    "notion.exe": (
        ("LOCALAPPDATA", r"Programs\Notion\Notion.exe"),
        ("ProgramFiles", r"Notion\Notion.exe"),
    ),
    "vlc.exe": (
        ("ProgramFiles", r"VideoLAN\VLC\vlc.exe"),
        ("ProgramFiles(x86)", r"VideoLAN\VLC\vlc.exe"),
    ),
    "excel.exe": (
        ("ProgramFiles", r"Microsoft Office\root\Office16\EXCEL.EXE"),
        ("ProgramFiles(x86)", r"Microsoft Office\root\Office16\EXCEL.EXE"),
    ),
    "winword.exe": (
        ("ProgramFiles", r"Microsoft Office\root\Office16\WINWORD.EXE"),
        ("ProgramFiles(x86)", r"Microsoft Office\root\Office16\WINWORD.EXE"),
    ),
    "powerpnt.exe": (
        ("ProgramFiles", r"Microsoft Office\root\Office16\POWERPNT.EXE"),
        ("ProgramFiles(x86)", r"Microsoft Office\root\Office16\POWERPNT.EXE"),
    ),
}


class OSPrimitiveError(RuntimeError):
    """Structured exception raised by Tier 0 OS primitives."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"[{code}] {message}")


def create_workspace_item(
    name: str,
    *,
    kind: str,
    workspace_dir: Path,
    folder: str = "",
    content: str = "",
) -> str:
    """Create a folder or non-overwriting file strictly inside `workspace_dir`."""
    normalized_kind = kind.strip().lower()
    if normalized_kind not in {"folder", "file"}:
        raise OSPrimitiveError("INVALID_KIND", f"Unsupported workspace item kind '{kind}'.")

    try:
        segment = validate_workspace_segment(name, f"{normalized_kind} name")
        if folder:
            folder_seg = validate_workspace_segment(folder, "folder name")
            rel_input = f"{folder_seg}/{segment}"
        else:
            rel_input = segment
        _root, target, _parts = resolve_jailed_relative_path(
            workspace_dir,
            rel_input,
            block_protected=True,
        )
    except PathJailViolation as exc:
        raise OSPrimitiveError(exc.code, exc.message) from exc

    try:
        if normalized_kind == "folder":
            existed = target.is_dir()
            target.mkdir(parents=True, exist_ok=True)
            if existed:
                return f"Folder '{segment}' already exists in workspace."
            return f"Created folder '{segment}' in workspace."

        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if target.is_dir():
                raise OSPrimitiveError(
                    "PATH_IS_DIR", f"Cannot create file '{segment}'; path is a directory."
                )
            raise OSPrimitiveError(
                "FILE_ALREADY_EXISTS",
                f"File '{segment}' already exists; refusing to overwrite.",
            )
        with target.open("x", encoding="utf-8") as handle:
            if content:
                handle.write(content)
    except OSPrimitiveError:
        raise
    except OSError as exc:
        logger.warning("os_primitives.workspace_write_failed path=%s err=%s", target, exc)
        raise OSPrimitiveError(
            "WORKSPACE_IO_ERROR",
            f"Could not create {normalized_kind} '{segment}': {exc}",
        ) from exc

    return f"Created file '{segment}' in workspace."


def delete_workspace_item(path_str: str, *, workspace_dir: Path) -> str:
    """Delete a regular file strictly inside `workspace_dir` (blocks traversal, dirs, symlinks)."""
    try:
        _root, target, parts = resolve_jailed_relative_path(
            workspace_dir,
            path_str,
            block_protected=True,
        )
    except PathJailViolation as exc:
        raise OSPrimitiveError(exc.code, exc.message) from exc

    if not target.exists():
        raise OSPrimitiveError(
            "FILE_NOT_FOUND",
            f"File '{'/'.join(parts)}' not found in workspace.",
        )
    if target.is_dir():
        raise OSPrimitiveError(
            "PATH_IS_DIR",
            f"Refusing to delete directory '{'/'.join(parts)}'; only regular files can be deleted.",
        )

    try:
        target.unlink()
    except OSError as exc:
        logger.warning("os_primitives.workspace_delete_failed path=%s err=%s", target, exc)
        raise OSPrimitiveError(
            "WORKSPACE_IO_ERROR",
            f"Could not delete file '{'/'.join(parts)}': {exc}",
        ) from exc
    return f"Deleted file '{'/'.join(parts)}' from workspace."


def run_shell_command(
    engine: str,
    command: str,
    *,
    workspace_dir: Path,
    timeout_s: float = 15.0,
) -> str:
    """Execute a Red-approved shell/PowerShell/cmd command via `shell=False` in `workspace_dir`."""
    cleaned_cmd = command.strip()
    if not cleaned_cmd:
        raise OSPrimitiveError("INVALID_COMMAND", "Shell command cannot be empty.")

    norm_engine = engine.strip().lower()
    if norm_engine in {"powershell", "pwsh", "shell"}:
        if _IS_WIN:
            exe = resolve_safe_executable("pwsh.exe" if norm_engine == "pwsh" else "powershell.exe")
            if not exe and norm_engine == "shell":
                exe = resolve_safe_executable("cmd.exe")
            if not exe:
                raise OSPrimitiveError(
                    "EXECUTABLE_NOT_FOUND", f"Shell executable for '{engine}' not found on PATH."
                )
            argv = (
                [exe, "/c", cleaned_cmd]
                if exe.lower().endswith("cmd.exe")
                else [exe, "-NoProfile", "-Command", cleaned_cmd]
            )
        else:
            argv = ["/bin/sh", "-c", cleaned_cmd]
    elif norm_engine == "cmd":
        if not _IS_WIN:
            raise OSPrimitiveError("UNSUPPORTED_PLATFORM", "cmd.exe is only available on Windows.")
        exe = resolve_safe_executable("cmd.exe")
        if not exe:
            raise OSPrimitiveError("EXECUTABLE_NOT_FOUND", "cmd.exe not found on safe PATH.")
        argv = [exe, "/c", cleaned_cmd]
    else:
        raise OSPrimitiveError("INVALID_COMMAND", f"Unsupported shell engine '{engine}'.")

    cwd_path = workspace_dir.expanduser().resolve()
    cwd_path.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            argv,
            shell=False,
            cwd=str(cwd_path),
            env=scrub_child_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise OSPrimitiveError("SHELL_TIMEOUT", f"Command timed out after {timeout_s}s.") from exc
    except OSError as exc:
        raise OSPrimitiveError("SHELL_EXEC_FAILED", f"Failed to execute command: {exc}") from exc

    output = (proc.stdout or "").strip() or (proc.stderr or "").strip() or "(no output)"
    if len(output) > 2000:
        output = output[:2000] + "\n...[truncated]"
    return f"Command exited with code {proc.returncode}:\n{output}"


def _is_not_in_cwd(candidate: Path, cwd: Path | None) -> bool:
    if cwd is None:
        return True
    try:
        return candidate.resolve().parent != cwd
    except OSError:
        return False


def _lookup_registry_app_path(exe_name: str, *, cwd: Path | None) -> str | None:
    """Query HKCU/HKLM `App Paths\\<exe_name>` on Windows (zero subprocess)."""
    if not _IS_WIN:
        return None
    try:
        import winreg
    except ImportError:
        return None
    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                raw_val, _reg_type = winreg.QueryValueEx(key, "")
        except OSError:
            continue
        if not isinstance(raw_val, str):
            continue
        cleaned = raw_val.strip().strip('"')
        if not cleaned:
            continue
        cand = Path(os.path.expandvars(cleaned))
        if cand.is_absolute() and cand.is_file() and _is_not_in_cwd(cand, cwd):
            return str(cand)
    return None


def _lookup_known_install_dir(
    exe_name: str,
    *,
    env: Mapping[str, str],
    cwd: Path | None,
) -> str | None:
    """Probe explicit safe Windows install roots for known executables."""
    norm = exe_name.strip().lower()
    if norm == "discord.exe":
        local_app = env.get("LOCALAPPDATA", "")
        if local_app:
            discord_root = Path(local_app) / "Discord"
            if discord_root.is_dir():
                matches = sorted(
                    discord_root.glob("app-*/Discord.exe"),
                    reverse=True,
                )
                for match in matches:
                    if match.is_file() and _is_not_in_cwd(match, cwd):
                        return str(match)
    if norm == "wispr flow.exe":
        local_app = env.get("LOCALAPPDATA", "")
        if local_app:
            for root_name in ("WisprFlow", "Wispr Flow"):
                root = Path(local_app) / root_name
                if root.is_dir():
                    matches = sorted(
                        root.glob("app-*/Wispr Flow.exe"),
                        reverse=True,
                    )
                    for match in matches:
                        if match.is_file() and _is_not_in_cwd(match, cwd):
                            return str(match)
    for env_key, rel_path in _KNOWN_SAFE_INSTALL_RELPATHS.get(norm, ()):
        base = env.get(env_key, "")
        if not base:
            continue
        cand = Path(base) / rel_path
        if cand.is_absolute() and cand.is_file() and _is_not_in_cwd(cand, cwd):
            return str(cand)
    return None


def _load_start_apps_cached(*, force_refresh: bool = False) -> list[tuple[str, str]]:
    """Fetch `(Name, AppID)` pairs from `Get-StartApps` with a 5-minute in-memory TTL cache."""
    global _START_APPS_CACHE
    if not _IS_WIN:
        return []
    now = time.monotonic()
    with _START_APPS_CACHE_LOCK:
        cached_at, cached_items = _START_APPS_CACHE
        if not force_refresh and cached_items and (now - cached_at) < _START_APPS_CACHE_TTL_S:
            return list(cached_items)
    ps_exe = resolve_safe_executable("powershell.exe")
    if not ps_exe:
        return []
    try:
        proc = subprocess.run(
            [ps_exe, "-NoProfile", "-Command", "Get-StartApps | ConvertTo-Json -Compress"],
            shell=False,
            env=scrub_child_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.warning("os_primitives.get_start_apps_failed err=%s", exc)
        return []
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        return []
    try:
        import json as _json

        parsed = _json.loads(proc.stdout)
    except ValueError as exc:
        logger.warning("os_primitives.get_start_apps_invalid_json err=%s", exc)
        return []
    rows = [parsed] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
    items: list[tuple[str, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("Name") or "").strip()
        app_id = str(row.get("AppID") or "").strip()
        if name and app_id and _AUMID_RE.fullmatch(app_id):
            items.append((name, app_id))
    with _START_APPS_CACHE_LOCK:
        _START_APPS_CACHE = (time.monotonic(), items)
    return list(items)


def _match_start_app_aumid(app_alias: str, entries: list[tuple[str, str]]) -> str | None:
    """Match an app alias against Start Apps `(Name, AppID)` entries safely."""
    raw = app_alias.strip().casefold()
    if raw.startswith("open "):
        raw = raw[5:].strip()
    norm = re.sub(r"[^a-z0-9]+", "", raw)
    if not norm:
        return None
    # 1. Exact normalized match
    for name, app_id in entries:
        n_norm = re.sub(r"[^a-z0-9]+", "", name.casefold())
        if n_norm == norm and _AUMID_RE.fullmatch(app_id):
            return app_id
    # 2. Word-boundary / prefix / substring match (preferring shortest matching name)
    hits: list[tuple[int, str]] = []
    for name, app_id in entries:
        n_low = name.casefold()
        n_norm = re.sub(r"[^a-z0-9]+", "", n_low)
        if not _AUMID_RE.fullmatch(app_id):
            continue
        if norm in n_norm or (raw and raw in n_low):
            hits.append((len(n_norm), app_id))
    if hits:
        hits.sort(key=lambda item: item[0])
        return hits[0][1]
    return None


def resolve_safe_executable(
    exe_name: str,
    *,
    which_fn: Callable[[str], str | None] | None = None,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve an executable via safe PATH, Windows Registry App Paths, and known install dirs."""
    if which_fn is not None:
        return which_fn(exe_name)

    try:
        cwd = Path.cwd().resolve()
    except OSError:
        cwd = None

    env = os.environ if environ is None else environ
    # Step 1: Safe PATH scan (prevents Windows CWD binary hijacking)
    raw_path = env.get("PATH", "")
    for entry in raw_path.split(os.pathsep):
        cleaned = entry.strip()
        if not cleaned or cleaned == ".":
            continue
        dir_path = Path(cleaned)
        if not dir_path.is_absolute():
            continue
        try:
            resolved_dir = dir_path.resolve()
        except OSError:
            continue
        if cwd is not None and resolved_dir == cwd:
            continue
        hit = shutil.which(str(resolved_dir / exe_name))
        if hit and _is_not_in_cwd(Path(hit), cwd):
            return hit

    # Steps 2 & 3 only probe host registry/install dirs when not using an isolated fake environ
    if environ is None:
        # Step 2: Windows Registry App Paths (HKCU + HKLM)
        reg_hit = _lookup_registry_app_path(exe_name, cwd=cwd)
        if reg_hit:
            return reg_hit
        # Step 3: Known safe install directories
        dir_hit = _lookup_known_install_dir(exe_name, env=env, cwd=cwd)
        if dir_hit:
            return dir_hit
    return None


def resolve_windows_app(
    app_alias: str,
    *,
    which_fn: Callable[[str], str | None] | None = None,
    environ: Mapping[str, str] | None = None,
    start_apps_fn: Callable[[], list[tuple[str, str]]] | None = None,
) -> str | None:
    """Resolve a Windows app via safe PATH, Registry App Paths, install dirs, or UWP AUMID."""
    key = app_alias.strip().lower()
    if not key:
        return None
    exe_name = APP_ALLOWLIST.get(key)
    if exe_name is None:
        # Accept explicit .exe name only if it matches an allowlisted target
        norm_key = re.sub(r"[^a-z0-9]+", "", key)
        for alias, target_exe in APP_ALLOWLIST.items():
            if re.sub(r"[^a-z0-9]+", "", alias) == norm_key:
                exe_name = target_exe
                key = alias
                break
    lookup_exe = exe_name or (key if key.endswith(".exe") else f"{key}.exe")

    if which_fn is not None and start_apps_fn is None:
        return which_fn(lookup_exe)

    # Steps 1-3: Safe PATH -> Registry App Paths -> Known safe install dirs
    exe_hit = resolve_safe_executable(lookup_exe, which_fn=which_fn, environ=environ)
    if exe_hit:
        return exe_hit

    # Step 4: UWP / MSIX Store Apps via shell:AppsFolder\<AUMID>
    if environ is not None and start_apps_fn is None:
        return None
    entries = start_apps_fn() if start_apps_fn is not None else _load_start_apps_cached()
    if entries:
        aumid = _match_start_app_aumid(key, entries)
        if aumid:
            return f"{_APPS_FOLDER_PREFIX}{aumid}"
    return None


def launch_allowlisted_app(
    app_alias: str,
    *,
    popen_fn: Callable[..., Any] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
    focus_fn: Callable[..., str | None] | None = None,
    focus_timeout_s: float = 4.0,
) -> str:
    """Launch a static-allowlisted application using `shell=False` and bring it to front."""
    key = app_alias.strip().lower()
    exe_name = APP_ALLOWLIST.get(key)
    if exe_name is None:
        raise OSPrimitiveError(
            "APP_NOT_ALLOWLISTED",
            f"Application '{app_alias}' is not in allowlist.",
        )

    resolved = resolve_windows_app(key, which_fn=which_fn)
    if not resolved:
        raise OSPrimitiveError(
            "EXECUTABLE_NOT_FOUND",
            f"Executable '{exe_name}' not found via PATH, App Paths, install dirs, or Start Apps.",
        )
    spawner = popen_fn or subprocess.Popen
    if resolved.startswith(_APPS_FOLDER_PREFIX):
        aumid = resolved[len(_APPS_FOLDER_PREFIX) :]
        if not _AUMID_RE.fullmatch(aumid):
            raise OSPrimitiveError(
                "INVALID_AUMID",
                f"Rejected invalid AppUserModelID for '{app_alias}'.",
            )
        explorer_exe = resolve_safe_executable("explorer.exe") or "explorer.exe"
        argv = [explorer_exe, f"{_APPS_FOLDER_PREFIX}{aumid}"]
    else:
        argv = [resolved]
    try:
        proc = spawner(
            argv,
            shell=False,
            env=scrub_child_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW,
        )
    except OSError as exc:
        logger.warning("os_primitives.launch_failed app=%s err=%s", resolved, exc)
        raise OSPrimitiveError(
            "LAUNCH_FAILED", f"Failed to launch '{app_alias}' ({resolved}): {exc}"
        ) from exc

    raw_pid = getattr(proc, "pid", None)
    pid = raw_pid if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) else None

    focused_title: str | None = None
    if focus_fn is not None:
        focused_title = focus_fn(
            pid=pid,
            app_alias=key,
            exe_name=exe_name,
            timeout_s=focus_timeout_s,
        )
    elif popen_fn is None:
        focused_title = focus_launched_app(
            pid=pid,
            app_alias=key,
            exe_name=exe_name,
            timeout_s=focus_timeout_s,
        )

    if focused_title:
        return f"Launched {app_alias} ({exe_name}) and focused window '{focused_title}'."
    return f"Launched {app_alias} ({exe_name})."


def _default_enum_windows_with_pid() -> list[tuple[int, str, int]]:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Window enumeration is only available on Windows."
        )
    user32, _kernel32 = _configure_win32_apis()
    windows: list[tuple[int, str, int]] = []
    wnd_enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = int(user32.GetWindowTextLengthW(hwnd))
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if title and title not in _IGNORED_WINDOW_TITLES:
            pid_dword = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_dword))
            windows.append((int(hwnd), title, int(pid_dword.value)))
        return True

    if not user32.EnumWindows(wnd_enum_proc(_callback), 0):
        raise OSPrimitiveError("ENUM_WINDOWS_FAILED", "Win32 EnumWindows failed.")
    return windows


def _default_enum_windows() -> list[tuple[int, str]]:
    return [(hwnd, title) for hwnd, title, _pid in _default_enum_windows_with_pid()]


def _force_hwnd_foreground(
    hwnd: int,
    *,
    user32: Any | None = None,
    kernel32: Any | None = None,
) -> bool:
    """Restore minimized HWND and elevate to foreground past Windows focus-stealing locks."""
    if not _IS_WIN and user32 is None:
        return False
    if hwnd <= 0:
        return False

    if user32 is None or kernel32 is None:
        win_u32, win_k32 = _configure_win32_apis()
        u32 = user32 or win_u32
        k32 = kernel32 or win_k32
    else:
        u32 = user32
        k32 = kernel32

    if u32.IsIconic(hwnd):
        u32.ShowWindow(hwnd, _SW_RESTORE)
    else:
        u32.ShowWindow(hwnd, _SW_SHOW)
    u32.BringWindowToTop(hwnd)
    if u32.SetForegroundWindow(hwnd):
        return True

    # Background-process foreground lock fallback: harmless VK_MENU keyup + AttachThreadInput
    alt_release = _INPUT(
        type=_INPUT_KEYBOARD,
        union=_INPUT_UNION(
            ki=_KEYBDINPUT(
                wVk=_VK_MENU,
                wScan=0,
                dwFlags=_KEYEVENTF_KEYUP,
                time=0,
                dwExtraInfo=SUSHI_SYNTHETIC_EXTRA_INFO,
            )
        ),
    )
    u32.SendInput(1, ctypes.byref(alt_release), ctypes.sizeof(_INPUT))

    fg_hwnd = int(u32.GetForegroundWindow() or 0)
    fg_tid = int(u32.GetWindowThreadProcessId(fg_hwnd, None) or 0) if fg_hwnd else 0
    cur_tid = int(k32.GetCurrentThreadId() or 0)

    attached = False
    try:
        if fg_tid and cur_tid and fg_tid != cur_tid:
            attached = bool(u32.AttachThreadInput(cur_tid, fg_tid, 1))
        if u32.IsIconic(hwnd):
            u32.ShowWindow(hwnd, _SW_RESTORE)
        u32.BringWindowToTop(hwnd)
        return bool(u32.SetForegroundWindow(hwnd))
    finally:
        if attached:
            u32.AttachThreadInput(cur_tid, fg_tid, 0)


def _default_process_name(pid: int) -> str:
    if pid <= 0:
        return ""
    try:
        return str(psutil.Process(pid).name()).strip().lower()
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
        return ""


def focus_launched_app(
    *,
    pid: int | None = None,
    app_alias: str = "",
    exe_name: str = "",
    title_hint: str = "",
    timeout_s: float = 4.0,
    poll_interval_s: float = 0.1,
    enum_windows_with_pid_fn: Callable[[], list[tuple[int, str, int]]] | None = None,
    activate_hwnd_fn: Callable[[int], bool] | None = None,
    proc_name_fn: Callable[[int], str] | None = None,
    clock: Callable[[], float] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> str | None:
    """Poll briefly for a newly launched or existing app window and force it to foreground."""
    if not _IS_WIN and enum_windows_with_pid_fn is None and activate_hwnd_fn is None:
        return None

    bounded_timeout = max(0.0, min(float(timeout_s), 10.0))
    step = max(0.02, min(float(poll_interval_s), 0.5))
    enumerator = enum_windows_with_pid_fn or _default_enum_windows_with_pid
    activator = activate_hwnd_fn or _force_hwnd_foreground
    get_proc_name = proc_name_fn or _default_process_name
    now_fn = clock or time.monotonic
    sleeper = sleep_fn or time.sleep

    alias_low = app_alias.strip().casefold()
    exe_low = exe_name.strip().casefold()
    hints = list(_APP_TITLE_HINTS.get(alias_low, ()))
    if title_hint.strip():
        hints.insert(0, title_hint.strip().casefold())
    if alias_low and alias_low not in hints:
        hints.append(alias_low)
    if exe_low.endswith(".exe") and exe_low[:-4] not in hints:
        hints.append(exe_low[:-4])

    deadline = now_fn() + bounded_timeout
    while True:
        try:
            windows = enumerator()
        except OSPrimitiveError:
            windows = []

        matched: tuple[int, str] | None = None
        if pid is not None and pid > 0:
            for hwnd, title, win_pid in windows:
                if win_pid == pid:
                    matched = (hwnd, title)
                    break

        if matched is None and exe_low:
            for hwnd, title, win_pid in windows:
                if get_proc_name(win_pid) == exe_low:
                    matched = (hwnd, title)
                    break

        if matched is None and hints:
            for hwnd, title, _win_pid in windows:
                title_low = title.casefold()
                if any(h in title_low for h in hints):
                    matched = (hwnd, title)
                    break

        if matched is not None:
            hwnd, title = matched
            if activator(hwnd):
                return title

        if now_fn() >= deadline:
            return None
        sleeper(step)


def _default_activate_hwnd(hwnd: int) -> bool:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Window activation is only available on Windows."
        )
    return _force_hwnd_foreground(hwnd)


def list_windows(
    *, enum_windows_fn: Callable[[], list[tuple[int, str]]] | None = None
) -> list[tuple[int, str]]:
    """Return visible `(hwnd, title)` pairs."""
    enumerator = enum_windows_fn or _default_enum_windows
    try:
        return enumerator()
    except OSPrimitiveError:
        raise
    except Exception as exc:
        logger.warning("os_primitives.list_windows_failed err=%s", exc)
        raise OSPrimitiveError("LIST_WINDOWS_FAILED", f"Failed to list windows: {exc}") from exc


def _normalize_window_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.casefold())


def find_matching_window(
    title_query: str,
    *,
    enum_windows_fn: Callable[[], list[tuple[int, str]]] | None = None,
    enum_windows_with_pid_fn: Callable[[], list[tuple[int, str, int]]] | None = None,
    proc_name_fn: Callable[[int], str] | None = None,
) -> tuple[int, str] | None:
    """Find best visible window matching title/alias/process name with punctuation normalization."""
    needle_raw = title_query.strip().casefold()
    needle_norm = _normalize_window_key(title_query)
    if not needle_raw and not needle_norm:
        return None

    windows_with_pid: list[tuple[int, str, int]] = []
    windows: list[tuple[int, str]]
    if enum_windows_fn is not None:
        windows = list_windows(enum_windows_fn=enum_windows_fn)
    elif enum_windows_with_pid_fn is not None:
        windows_with_pid = enum_windows_with_pid_fn()
        windows = [(h, t) for h, t, _p in windows_with_pid]
    elif _IS_WIN:
        try:
            windows_with_pid = _default_enum_windows_with_pid()
            windows = [(h, t) for h, t, _p in windows_with_pid]
        except OSPrimitiveError:
            windows = []
    else:
        windows = list_windows()

    # 0. Exact case-insensitive title match (prevents IDE/editor titles shadowing real apps)
    for hwnd, title in windows:
        if title.strip().casefold() == needle_raw:
            return (hwnd, title)

    # 1. Exact case-insensitive substring match on window title
    for hwnd, title in windows:
        if needle_raw in title.casefold():
            return (hwnd, title)

    # 2. Punctuation/hyphen/space-normalized substring match (e.g. Anti-Gravity -> Antigravity)
    if needle_norm:
        for hwnd, title in windows:
            if needle_norm in _normalize_window_key(title):
                return (hwnd, title)

    # 3. Known app alias hints (e.g. calc -> calculator, chrome -> google chrome)
    hint_terms: list[str] = []
    for alias, hints in _APP_TITLE_HINTS.items():
        alias_norm = _normalize_window_key(alias)
        if alias_norm == needle_norm or (
            len(needle_norm) >= 3 and alias_norm.startswith(needle_norm)
        ):
            hint_terms.extend(hints)
            hint_terms.append(alias)
    for hint in hint_terms:
        h_norm = _normalize_window_key(hint)
        if not h_norm:
            continue
        for hwnd, title in windows:
            if h_norm in _normalize_window_key(title):
                return (hwnd, title)

    # 4. Process name match when PIDs are available
    if windows_with_pid and needle_norm:
        get_proc = proc_name_fn or _default_process_name
        for hwnd, title, pid in windows_with_pid:
            pname = get_proc(pid)
            pbase = pname[:-4] if pname.endswith(".exe") else pname
            p_norm = _normalize_window_key(pbase)
            if p_norm and (needle_norm == p_norm or needle_norm in p_norm):
                return (hwnd, title)

    # 5. Fuzzy similarity fallback for minor spelling differences
    if needle_norm and len(needle_norm) >= 4:
        import difflib

        best: tuple[float, int, str] | None = None
        for hwnd, title in windows:
            t_norm = _normalize_window_key(title)
            if not t_norm:
                continue
            ratio = difflib.SequenceMatcher(None, needle_norm, t_norm).ratio()
            token_ratios = [
                difflib.SequenceMatcher(None, needle_norm, _normalize_window_key(tok)).ratio()
                for tok in title.split()
                if _normalize_window_key(tok)
            ]
            score = max([ratio, *token_ratios])
            if score >= 0.72 and (best is None or score > best[0]):
                best = (score, hwnd, title)
        if best is not None:
            return (best[1], best[2])
    return None


def focus_window_by_title(
    title_query: str,
    *,
    enum_windows_fn: Callable[[], list[tuple[int, str]]] | None = None,
    activate_hwnd_fn: Callable[[int], bool] | None = None,
) -> str:
    """Focus the first visible window matching `title_query` (fuzzy, normalized, process-aware)."""
    needle = title_query.strip()
    if not needle:
        raise OSPrimitiveError("INVALID_WINDOW_QUERY", "Window title query cannot be empty.")

    match = find_matching_window(needle, enum_windows_fn=enum_windows_fn)
    if match is None:
        raise OSPrimitiveError(
            "WINDOW_NOT_FOUND", f"No visible window matching '{title_query}'."
        )

    hwnd, matched_title = match
    activator = activate_hwnd_fn or _default_activate_hwnd
    try:
        ok = bool(activator(hwnd))
    except OSPrimitiveError:
        raise
    except Exception as exc:
        logger.warning("os_primitives.focus_failed hwnd=%s err=%s", hwnd, exc)
        raise OSPrimitiveError(
            "WINDOW_FOCUS_FAILED", f"Could not focus '{matched_title}': {exc}"
        ) from exc

    if not ok:
        raise OSPrimitiveError(
            "WINDOW_FOCUS_FAILED", f"SetForegroundWindow rejected '{matched_title}'."
        )
    return matched_title


def lock_workstation(*, lock_fn: Callable[[], int] | None = None) -> bool:
    """Lock the active Windows workstation via `LockWorkStation`."""
    if lock_fn is None:
        if not _IS_WIN:
            raise OSPrimitiveError(
                "UNSUPPORTED_PLATFORM", "Workstation lock is only available on Windows."
            )
        user32, _k32 = _configure_win32_apis()
        lock_fn = user32.LockWorkStation

    try:
        result = int(lock_fn())
    except OSError as exc:
        logger.warning("os_primitives.lock_workstation_failed err=%s", exc)
        raise OSPrimitiveError("LOCK_FAILED", f"LockWorkStation raised OSError: {exc}") from exc

    if result == 0:
        raise OSPrimitiveError("LOCK_FAILED", "LockWorkStation returned 0.")
    return True


def _default_pycaw_endpoint() -> tuple[Any, Callable[[], None]]:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Audio endpoint control is only available on Windows."
        )
    try:
        import comtypes
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    except ImportError as exc:
        raise OSPrimitiveError(
            "AUDIO_DEPENDENCY_MISSING",
            f"pycaw/comtypes not available: {exc}",
        ) from exc

    co_init: Callable[[], Any] = comtypes.CoInitialize
    co_uninit: Callable[[], Any] = comtypes.CoUninitialize
    need_uninit = True
    try:
        co_init()
    except OSError as exc:
        # RPC_E_CHANGED_MODE (-2147417850): COM already initialized on this thread as MTA
        if getattr(exc, "hresult", None) != -2147417850:
            raise
        need_uninit = False

    def _noop() -> None:
        return None

    try:
        device = AudioUtilities.GetSpeakers()
        endpoint = getattr(device, "EndpointVolume", None)
        if endpoint is None and hasattr(device, "_dev") and hasattr(device._dev, "Activate"):
            iface = device._dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            endpoint = ctypes.cast(iface, ctypes.POINTER(IAudioEndpointVolume))
        if endpoint is None and hasattr(device, "Activate"):
            iface = device.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            endpoint = ctypes.cast(iface, ctypes.POINTER(IAudioEndpointVolume))
        if endpoint is None:
            raise OSPrimitiveError(
                "AUDIO_ENDPOINT_UNAVAILABLE", "No pycaw IAudioEndpointVolume interface found."
            )
        return endpoint, (co_uninit if need_uninit else _noop)
    except Exception:
        if need_uninit:
            co_uninit()
        raise


def _run_with_endpoint(
    fn: Callable[[Any], Any],
    endpoint_factory: Callable[[], Any] | None,
) -> Any:
    endpoint: Any = None
    cleanup: Callable[[], None] | None = None
    try:
        if endpoint_factory is not None:
            endpoint = endpoint_factory()
        else:
            endpoint, cleanup = _default_pycaw_endpoint()
        return fn(endpoint)
    except OSPrimitiveError:
        raise
    except Exception as exc:
        logger.warning("os_primitives.audio_error err=%s", exc)
        raise OSPrimitiveError("AUDIO_ERROR", f"Master audio operation failed: {exc}") from exc
    finally:
        # Release COM pointer references BEFORE calling CoUninitialize()
        endpoint = None
        if cleanup is not None:
            cleanup()


def get_master_volume(*, endpoint_factory: Callable[[], Any] | None = None) -> int:
    """Read system master volume percentage (0-100)."""
    scalar = float(
        _run_with_endpoint(
            lambda ep: float(ep.GetMasterVolumeLevelScalar()),
            endpoint_factory,
        )
    )
    return int(max(0, min(100, round(scalar * 100.0))))


def set_master_volume(
    level: int, *, endpoint_factory: Callable[[], Any] | None = None
) -> int:
    """Set system master volume percentage (0-100)."""
    if isinstance(level, bool) or not 0 <= level <= 100:
        raise OSPrimitiveError(
            "INVALID_VOLUME", f"Volume level must be between 0 and 100, got {level}."
        )
    scalar = level / 100.0
    _run_with_endpoint(
        lambda ep: ep.SetMasterVolumeLevelScalar(scalar, None),
        endpoint_factory,
    )
    return level


def set_mute(muted: bool, *, endpoint_factory: Callable[[], Any] | None = None) -> bool:
    """Mute or unmute system master audio."""
    _run_with_endpoint(
        lambda ep: ep.SetMute(1 if muted else 0, None),
        endpoint_factory,
    )
    return muted


def _default_read_clipboard(
    *,
    max_chars: int | None = None,
    blocked_formats: tuple[str, ...] = (),
) -> str:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Win32 clipboard is only available on Windows."
        )
    cf_unicode_text = 13
    user32, kernel32 = _configure_win32_apis()
    if not user32.OpenClipboard(None):
        raise OSPrimitiveError("CLIPBOARD_OPEN_FAILED", "Could not open Windows clipboard.")
    try:
        # Atomically verify privacy exclusion formats under the clipboard lock (no TOCTOU).
        for fmt_name in blocked_formats:
            fmt_id = int(user32.RegisterClipboardFormatW(fmt_name) or 0)
            if fmt_id and int(user32.IsClipboardFormatAvailable(fmt_id)):
                return ""
        handle = user32.GetClipboardData(cf_unicode_text)
        if not handle:
            return ""
        raw_bytes = int(kernel32.GlobalSize(handle) or 0)
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            raise OSPrimitiveError("CLIPBOARD_LOCK_FAILED", "Could not lock clipboard memory.")
        try:
            if max_chars is not None and max_chars > 0 and raw_bytes > 0:
                byte_cap = min(raw_bytes, (max_chars + 1) * 2)
                raw = ctypes.string_at(ptr, byte_cap)
                if len(raw) % 2:
                    raw = raw[:-1]
                return raw.decode("utf-16-le", errors="ignore").split("\0", 1)[0][:max_chars]
            text = str(ctypes.wstring_at(ptr))
            return text[:max_chars] if (max_chars is not None and max_chars > 0) else text
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _default_write_clipboard(text: str) -> None:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Win32 clipboard is only available on Windows."
        )
    cf_unicode_text = 13
    gmem_moveable = 0x0002
    user32, kernel32 = _configure_win32_apis()
    encoded = (text + "\0").encode("utf-16-le")
    if not user32.OpenClipboard(None):
        raise OSPrimitiveError("CLIPBOARD_OPEN_FAILED", "Could not open Windows clipboard.")
    try:
        user32.EmptyClipboard()
        h_global = kernel32.GlobalAlloc(gmem_moveable, len(encoded))
        if not h_global:
            raise OSPrimitiveError("CLIPBOARD_ALLOC_FAILED", "GlobalAlloc failed for clipboard.")
        ptr = kernel32.GlobalLock(h_global)
        if not ptr:
            kernel32.GlobalFree(h_global)
            raise OSPrimitiveError("CLIPBOARD_LOCK_FAILED", "GlobalLock failed for clipboard.")
        try:
            ctypes.memmove(ptr, encoded, len(encoded))
        finally:
            kernel32.GlobalUnlock(h_global)
        if not user32.SetClipboardData(cf_unicode_text, h_global):
            kernel32.GlobalFree(h_global)
            raise OSPrimitiveError("CLIPBOARD_SET_FAILED", "SetClipboardData failed.")
    finally:
        user32.CloseClipboard()


def read_clipboard(
    *,
    reader_fn: Callable[[], str] | None = None,
    max_chars: int | None = None,
    blocked_formats: tuple[str, ...] = (),
) -> str:
    """Read UTF-16 text from the system clipboard (optionally capped at `max_chars`)."""
    try:
        if reader_fn is not None:
            raw = reader_fn()
            return raw[:max_chars] if (max_chars is not None and max_chars > 0) else raw
        return _default_read_clipboard(max_chars=max_chars, blocked_formats=blocked_formats)
    except OSPrimitiveError:
        raise
    except Exception as exc:
        logger.warning("os_primitives.clipboard_read_failed err=%s", exc)
        raise OSPrimitiveError("CLIPBOARD_READ_ERROR", f"Clipboard read failed: {exc}") from exc


def write_clipboard(
    text: str, *, writer_fn: Callable[[str], None] | None = None
) -> None:
    """Write text to the system clipboard."""
    writer = writer_fn or _default_write_clipboard
    try:
        writer(text)
    except OSPrimitiveError:
        raise
    except Exception as exc:
        logger.warning("os_primitives.clipboard_write_failed err=%s", exc)
        raise OSPrimitiveError("CLIPBOARD_WRITE_ERROR", f"Clipboard write failed: {exc}") from exc


def paste_text_win32(
    text: str,
    *,
    x: int | None = None,
    y: int | None = None,
    window_title: str = "",
    press_enter: bool = False,
    speed: str | None = None,
    read_clip_fn: Callable[[], str] | None = None,
    write_clip_fn: Callable[[str], None] | None = None,
    focus_fn: Callable[[str], str] | None = None,
    click_fn: Callable[..., Any] | None = None,
    hotkey_fn: Callable[[str], str] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> str:
    """Fast Skydive-style clipboard paste: save clipboard -> write -> click -> Ctrl+V -> restore."""
    if text is None:
        raise OSPrimitiveError("INVALID_TEXT", "Text to paste cannot be None.")
    sleeper = sleep_fn or time.sleep
    reader = read_clip_fn or read_clipboard
    writer = write_clip_fn or write_clipboard
    hotkeys = hotkey_fn or send_win32_hotkey
    focuser = focus_fn or focus_window_by_title
    clicker = click_fn or click_mouse_win32

    prior_clipboard: str | None = None
    try:
        prior_clipboard = reader()
    except OSPrimitiveError:
        prior_clipboard = None
    except Exception as exc:
        logger.debug("os_primitives.paste_backup_clipboard_failed err=%s", exc)
        prior_clipboard = None

    writer(text)
    try:
        if window_title.strip():
            focuser(window_title.strip())
            sleeper(0.05)
        if x is not None and y is not None:
            clicker(int(x), int(y), button="left", speed=speed)
            sleeper(0.04)
        hotkeys("ctrl+v")
        if press_enter:
            sleeper(0.05)
            hotkeys("enter")
    finally:
        sleeper(0.05)
        if prior_clipboard is not None:
            try:
                writer(prior_clipboard)
            except Exception as exc:
                logger.warning("os_primitives.paste_restore_clipboard_failed err=%s", exc)
    suffix = " + Enter" if press_enter else ""
    return f"Pasted {len(text)} character(s) via clipboard{suffix}."


def get_system_environment_tag() -> str:
    """Return active OS label for diagnostic metadata."""
    return f"{sys.platform}:{os.name}"


def _resolve_vk(token: str) -> int:
    clean = token.strip().lower()
    if clean in _KEY_VKS:
        return _KEY_VKS[clean]
    if len(clean) == 1 and clean.isalnum():
        return ord(clean.upper())
    raise OSPrimitiveError("INVALID_HOTKEY", f"Unsupported hotkey token '{token}'.")


def _default_win32_send_vk(vk: int, key_up: bool) -> None:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Win32 SendInput is only available on Windows."
        )
    user32, _k32 = _configure_win32_apis()
    flags = _KEYEVENTF_KEYUP if key_up else 0
    if vk in _EXTENDED_VKS:
        flags |= _KEYEVENTF_EXTENDEDKEY
    inp = _INPUT(
        type=_INPUT_KEYBOARD,
        union=_INPUT_UNION(
            ki=_KEYBDINPUT(
                wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=SUSHI_SYNTHETIC_EXTRA_INFO
            )
        ),
    )
    sent = int(user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)))
    if sent != 1:
        raise OSPrimitiveError("SENDINPUT_FAILED", f"SendInput failed for vk=0x{vk:02X}.")


def _default_win32_send_unicode_char(code_unit: int, key_up: bool) -> None:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Win32 SendInput is only available on Windows."
        )
    user32, _k32 = _configure_win32_apis()
    flags = _KEYEVENTF_UNICODE | (_KEYEVENTF_KEYUP if key_up else 0)
    inp = _INPUT(
        type=_INPUT_KEYBOARD,
        union=_INPUT_UNION(
            ki=_KEYBDINPUT(
                wVk=0,
                wScan=code_unit,
                dwFlags=flags,
                time=0,
                dwExtraInfo=SUSHI_SYNTHETIC_EXTRA_INFO,
            )
        ),
    )
    sent = int(user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)))
    if sent != 1:
        raise OSPrimitiveError(
            "SENDINPUT_FAILED", f"SendInput Unicode failed for code_unit=0x{code_unit:04X}."
        )


def send_win32_hotkey(
    keys: str,
    *,
    key_event_fn: Callable[[int, bool], None] | None = None,
) -> str:
    """Synthesize a Win32 keyboard hotkey chord with guaranteed key-release in `finally:`."""
    emitter = key_event_fn or _default_win32_send_vk
    tokens = [tok.strip().lower() for tok in keys.split("+") if tok.strip()]
    if not tokens:
        raise OSPrimitiveError("INVALID_HOTKEY", f"Empty hotkey specification '{keys}'.")
    vks = [_resolve_vk(tok) for tok in tokens]
    modifiers = [vk for tok, vk in zip(tokens, vks, strict=True) if tok in _MODIFIER_VKS]
    regulars = [vk for tok, vk in zip(tokens, vks, strict=True) if tok not in _MODIFIER_VKS]

    pressed_mods: list[int] = []
    pressed_regulars: list[int] = []
    try:
        for mod_vk in modifiers:
            emitter(mod_vk, False)
            pressed_mods.append(mod_vk)
        for key_vk in regulars:
            emitter(key_vk, False)
            pressed_regulars.append(key_vk)
            emitter(key_vk, True)
            pressed_regulars.pop()
    finally:
        for key_vk in reversed(pressed_regulars):
            try:
                emitter(key_vk, True)
            except Exception as exc:
                logger.warning("os_primitives.key_release_failed vk=0x%02X err=%s", key_vk, exc)
        for mod_vk in reversed(pressed_mods):
            try:
                emitter(mod_vk, True)
            except Exception as exc:
                logger.warning("os_primitives.mod_release_failed vk=0x%02X err=%s", mod_vk, exc)
    return f"Sent hotkey '{keys}'."


def send_win32_text(
    text: str,
    *,
    speed: str | None = None,
    unicode_event_fn: Callable[[int, bool], None] | None = None,
    bulk_text_fn: Callable[[str], None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> str:
    """Type Unicode text into the foreground window via Win32 `KEYEVENTF_UNICODE`."""
    if not text:
        raise OSPrimitiveError("INVALID_TEXT", "Text to type cannot be empty.")
    profile = get_action_speed_profile(speed)
    if profile.key_delay_ms <= 0:
        if bulk_text_fn is not None:
            bulk_text_fn(text)
        elif unicode_event_fn is not None:
            utf16 = text.encode("utf-16-le")
            for idx in range(0, len(utf16), 2):
                code_unit = int.from_bytes(utf16[idx : idx + 2], "little")
                unicode_event_fn(code_unit, False)
                unicode_event_fn(code_unit, True)
        else:
            _default_win32_send_unicode_bulk(text)
        return f"Typed {len(text)} character(s)."

    emitter = unicode_event_fn or _default_win32_send_unicode_char
    sleeper = sleep_fn or time.sleep
    delay_s = profile.key_delay_ms / 1000.0
    utf16 = text.encode("utf-16-le")
    char_count = len(utf16) // 2
    for step, idx in enumerate(range(0, len(utf16), 2)):
        code_unit = int.from_bytes(utf16[idx : idx + 2], "little")
        emitter(code_unit, False)
        emitter(code_unit, True)
        if step < char_count - 1 and delay_s > 0:
            sleeper(delay_s)
    return f"Typed {len(text)} character(s)."


ActionSpeed = Literal["deliberate", "normal", "instant"]


@dataclass(frozen=True, slots=True)
class ActionSpeedProfile:
    """Timing profile for synthetic cursor glide and keystroke cadence."""

    name: ActionSpeed
    glide_ms: int
    glide_steps: int
    key_delay_ms: int


ACTION_SPEED_PROFILES: dict[ActionSpeed, ActionSpeedProfile] = {
    "deliberate": ActionSpeedProfile(
        name="deliberate", glide_ms=280, glide_steps=18, key_delay_ms=25
    ),
    "normal": ActionSpeedProfile(
        name="normal", glide_ms=90, glide_steps=9, key_delay_ms=8
    ),
    "instant": ActionSpeedProfile(
        name="instant", glide_ms=0, glide_steps=1, key_delay_ms=0
    ),
}

_ACTION_SPEED_LOCK = threading.Lock()
_active_action_speed: ActionSpeed = "normal"
_ACTION_SPEED_ALIASES: dict[str, ActionSpeed] = {
    "deliberate": "deliberate",
    "normal": "normal",
    "balanced": "normal",
    "instant": "instant",
    "fast": "instant",
}

_INPUT_MOUSE = 0
_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_MIDDLEDOWN = 0x0020
_MOUSEEVENTF_MIDDLEUP = 0x0040
_MOUSEEVENTF_WHEEL = 0x0800
_MOUSEEVENTF_HWHEEL = 0x1000
_MOUSEEVENTF_VIRTUALDESK = 0x4000
_MOUSEEVENTF_ABSOLUTE = 0x8000
_WHEEL_DELTA = 120
_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79


def get_action_speed() -> ActionSpeed:
    """Return the active global `SUSHI_ACTION_SPEED` profile name."""
    with _ACTION_SPEED_LOCK:
        return _active_action_speed


def _normalize_action_speed(speed: str) -> ActionSpeed:
    norm = speed.strip().lower()
    if norm in _ACTION_SPEED_ALIASES:
        return _ACTION_SPEED_ALIASES[norm]
    raise OSPrimitiveError(
        "INVALID_ACTION_SPEED",
        f"Unsupported action speed '{speed}'. Expected deliberate, normal, or instant.",
    )


def set_action_speed(speed: str) -> ActionSpeed:
    """Live-switch `SUSHI_ACTION_SPEED` (`deliberate`, `normal`/`balanced`, or `instant`/`fast`)."""
    global _active_action_speed
    typed = _normalize_action_speed(speed)
    with _ACTION_SPEED_LOCK:
        _active_action_speed = typed
    return typed


def get_action_speed_profile(speed: str | None = None) -> ActionSpeedProfile:
    """Resolve `ActionSpeedProfile` for an explicit or active global speed."""
    if speed is None:
        return ACTION_SPEED_PROFILES[get_action_speed()]
    return ACTION_SPEED_PROFILES[_normalize_action_speed(speed)]


def _default_win32_send_unicode_bulk(text: str) -> None:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Win32 SendInput is only available on Windows."
        )
    user32, _k32 = _configure_win32_apis()
    utf16 = text.encode("utf-16-le")
    inputs: list[_INPUT] = []
    for idx in range(0, len(utf16), 2):
        code_unit = int.from_bytes(utf16[idx : idx + 2], "little")
        inputs.append(
            _INPUT(
                type=_INPUT_KEYBOARD,
                union=_INPUT_UNION(
                    ki=_KEYBDINPUT(
                        wVk=0,
                        wScan=code_unit,
                        dwFlags=_KEYEVENTF_UNICODE,
                        time=0,
                        dwExtraInfo=SUSHI_SYNTHETIC_EXTRA_INFO,
                    )
                ),
            )
        )
        inputs.append(
            _INPUT(
                type=_INPUT_KEYBOARD,
                union=_INPUT_UNION(
                    ki=_KEYBDINPUT(
                        wVk=0,
                        wScan=code_unit,
                        dwFlags=_KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP,
                        time=0,
                        dwExtraInfo=SUSHI_SYNTHETIC_EXTRA_INFO,
                    )
                ),
            )
        )
    if not inputs:
        return
    arr = (_INPUT * len(inputs))(*inputs)
    sent = int(user32.SendInput(len(inputs), ctypes.byref(arr), ctypes.sizeof(_INPUT)))
    if sent != len(inputs):
        raise OSPrimitiveError(
            "SENDINPUT_FAILED", f"Bulk SendInput failed ({sent}/{len(inputs)} events sent)."
        )


def _default_get_cursor_pos() -> tuple[int, int]:
    if not _IS_WIN:
        return (0, 0)
    u32, _k32 = _configure_win32_apis()
    pt = wintypes.POINT()
    if not u32.GetCursorPos(ctypes.byref(pt)):
        return (0, 0)
    return (int(pt.x), int(pt.y))


def _default_win32_move_cursor(x: int, y: int) -> None:
    """Move cursor via `SendInput` (`MOUSEEVENTF_ABSOLUTE`) so `LLMHF_INJECTED` is set."""
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Win32 mouse move is only available on Windows."
        )
    user32, _k32 = _configure_win32_apis()
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int

    vx = int(user32.GetSystemMetrics(_SM_XVIRTUALSCREEN))
    vy = int(user32.GetSystemMetrics(_SM_YVIRTUALSCREEN))
    vw = max(1, int(user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN)))
    vh = max(1, int(user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN)))

    abs_x = max(0, min(65535, round(((int(x) - vx) * 65535) / max(1, vw - 1))))
    abs_y = max(0, min(65535, round(((int(y) - vy) * 65535) / max(1, vh - 1))))

    inp = _INPUT(
        type=_INPUT_MOUSE,
        union=_INPUT_UNION(
            mi=_MOUSEINPUT(
                dx=abs_x,
                dy=abs_y,
                mouseData=0,
                dwFlags=_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK,
                time=0,
                dwExtraInfo=SUSHI_SYNTHETIC_EXTRA_INFO,
            )
        ),
    )
    sent = int(user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)))
    if sent != 1:
        raise OSPrimitiveError("SENDINPUT_FAILED", f"Win32 mouse move failed to ({x}, {y}).")


def _default_win32_mouse_button(button: str = "left") -> None:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Win32 mouse click is only available on Windows."
        )
    user32, _k32 = _configure_win32_apis()
    btn = button.strip().lower()
    if btn == "right":
        down_flag, up_flag = _MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP
    elif btn == "middle":
        down_flag, up_flag = _MOUSEEVENTF_MIDDLEDOWN, _MOUSEEVENTF_MIDDLEUP
    else:
        down_flag, up_flag = _MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP
    down = _INPUT(
        type=_INPUT_MOUSE,
        union=_INPUT_UNION(
            mi=_MOUSEINPUT(dwFlags=down_flag, dwExtraInfo=SUSHI_SYNTHETIC_EXTRA_INFO)
        ),
    )
    up = _INPUT(
        type=_INPUT_MOUSE,
        union=_INPUT_UNION(
            mi=_MOUSEINPUT(dwFlags=up_flag, dwExtraInfo=SUSHI_SYNTHETIC_EXTRA_INFO)
        ),
    )
    arr = (_INPUT * 2)(down, up)
    sent = int(user32.SendInput(2, ctypes.byref(arr), ctypes.sizeof(_INPUT)))
    if sent != 2:
        raise OSPrimitiveError("SENDINPUT_FAILED", f"Win32 {btn} mouse click failed.")


def move_mouse_win32(
    x: int,
    y: int,
    *,
    speed: str | None = None,
    start_pos: tuple[int, int] | None = None,
    move_fn: Callable[[int, int], None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    on_expected_cursor: Callable[[int, int], None] | None = None,
) -> str:
    """Move cursor to `(x, y)` using the active `SUSHI_ACTION_SPEED` ease-out profile."""
    profile = get_action_speed_profile(speed)
    mover = move_fn or _default_win32_move_cursor
    sleeper = sleep_fn or time.sleep
    tx, ty = int(x), int(y)

    if profile.glide_ms <= 0 or profile.glide_steps <= 1:
        if on_expected_cursor is not None:
            on_expected_cursor(tx, ty)
        mover(tx, ty)
        return f"Moved cursor to ({tx}, {ty}) [{profile.name}]."

    sx, sy = start_pos if start_pos is not None else _default_get_cursor_pos()
    steps = profile.glide_steps
    step_sleep_s = (profile.glide_ms / 1000.0) / steps
    for step in range(1, steps + 1):
        t = step / steps
        eased = 1.0 - (1.0 - t) ** 2
        ix = round(sx + (tx - sx) * eased)
        iy = round(sy + (ty - sy) * eased)
        if on_expected_cursor is not None:
            on_expected_cursor(ix, iy)
        mover(ix, iy)
        if step_sleep_s > 0:
            sleeper(step_sleep_s)
    return f"Moved cursor to ({tx}, {ty}) [{profile.name}]."


def click_mouse_win32(
    x: int,
    y: int,
    *,
    button: str = "left",
    speed: str | None = None,
    start_pos: tuple[int, int] | None = None,
    move_fn: Callable[[int, int], None] | None = None,
    click_fn: Callable[[str], None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    on_expected_cursor: Callable[[int, int], None] | None = None,
) -> str:
    """Move cursor to `(x, y)` with `SUSHI_ACTION_SPEED` glide and click via `SendInput`."""
    move_mouse_win32(
        x,
        y,
        speed=speed,
        start_pos=start_pos,
        move_fn=move_fn,
        sleep_fn=sleep_fn,
        on_expected_cursor=on_expected_cursor,
    )
    clicker = click_fn or _default_win32_mouse_button
    clicker(button)
    return f"Clicked ({int(x)}, {int(y)}) via Win32 SendInput."


def double_click_mouse_win32(
    x: int,
    y: int,
    *,
    button: str = "left",
    speed: str | None = None,
    start_pos: tuple[int, int] | None = None,
    move_fn: Callable[[int, int], None] | None = None,
    click_fn: Callable[[str], None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    on_expected_cursor: Callable[[int, int], None] | None = None,
) -> str:
    """Glide smoothly to `(x, y)` and double-click via Win32 `SendInput`."""
    move_mouse_win32(
        x,
        y,
        speed=speed,
        start_pos=start_pos,
        move_fn=move_fn,
        sleep_fn=sleep_fn,
        on_expected_cursor=on_expected_cursor,
    )
    clicker = click_fn or _default_win32_mouse_button
    sleeper = sleep_fn or time.sleep
    clicker(button)
    sleeper(0.05)
    clicker(button)
    return f"Double-clicked ({int(x)}, {int(y)}) via Win32 SendInput."


def _default_win32_scroll_wheel(direction: str, amount: int) -> None:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Win32 mouse scroll is only available on Windows."
        )
    user32, _k32 = _configure_win32_apis()
    dir_low = direction.strip().lower()
    notches = max(1, min(100, int(amount)))
    if dir_low == "up":
        flags, delta = _MOUSEEVENTF_WHEEL, notches * _WHEEL_DELTA
    elif dir_low == "down":
        flags, delta = _MOUSEEVENTF_WHEEL, -notches * _WHEEL_DELTA
    elif dir_low == "right":
        flags, delta = _MOUSEEVENTF_HWHEEL, notches * _WHEEL_DELTA
    elif dir_low == "left":
        flags, delta = _MOUSEEVENTF_HWHEEL, -notches * _WHEEL_DELTA
    else:
        raise OSPrimitiveError(
            "INVALID_SCROLL_DIRECTION",
            f"Unsupported scroll direction '{direction}'; expected up, down, left, or right.",
        )
    inp = _INPUT(
        type=_INPUT_MOUSE,
        union=_INPUT_UNION(
            mi=_MOUSEINPUT(
                mouseData=wintypes.DWORD(delta & 0xFFFFFFFF),
                dwFlags=flags,
                dwExtraInfo=SUSHI_SYNTHETIC_EXTRA_INFO,
            )
        ),
    )
    sent = int(user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)))
    if sent != 1:
        raise OSPrimitiveError("SENDINPUT_FAILED", f"Win32 mouse scroll {dir_low} failed.")


def scroll_mouse_win32(
    direction: str,
    amount: int = 3,
    *,
    scroll_fn: Callable[[str, int], None] | None = None,
) -> str:
    """Scroll mouse wheel (`up|down|left|right`) via Win32 `SendInput`."""
    dir_low = direction.strip().lower()
    if dir_low not in {"up", "down", "left", "right"}:
        raise OSPrimitiveError(
            "INVALID_SCROLL_DIRECTION",
            f"Unsupported scroll direction '{direction}'; expected up, down, left, or right.",
        )
    notches = max(1, min(100, int(amount)))
    scroller = scroll_fn or _default_win32_scroll_wheel
    scroller(dir_low, notches)
    return f"Scrolled {dir_low} by {notches} via Win32 SendInput."
