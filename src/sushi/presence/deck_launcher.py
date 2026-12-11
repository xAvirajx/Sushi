"""Conditional Hybrid Chrome `--app=` Launcher with Win32 Job Object isolation."""

from __future__ import annotations

import contextlib
import ctypes
import logging
import os
import shutil
import subprocess
import sys
import threading
import webbrowser
from collections.abc import Callable, MutableMapping
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlparse

import psutil

from sushi.core.redaction import scrub_child_env

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"

LOW_MEMORY_THRESHOLD_MB = 450
CREATE_SUSPENDED = 0x00000004
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
STILL_ACTIVE = 259
SW_RESTORE = 9

PATH_A_EXCLUDED_PROCESSES: tuple[str, ...] = (
    "chrome.exe",
    "msedge.exe",
    "sushi_pill.exe",
)


class MEMORYSTATUSEX(ctypes.Structure):
    """Win32 `GlobalMemoryStatusEx` physical & virtual memory status struct."""

    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


class STARTUPINFOW(ctypes.Structure):
    """Win32 `STARTUPINFOW` struct (104 bytes on Win64)."""

    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(wintypes.BYTE)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class PROCESS_INFORMATION(ctypes.Structure):
    """Win32 `PROCESS_INFORMATION` struct (24 bytes on Win64)."""

    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    """Win32 `JOBOBJECT_BASIC_LIMIT_INFORMATION` struct (64 bytes on Win64)."""

    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class IO_COUNTERS(ctypes.Structure):
    """Win32 `IO_COUNTERS` struct (48 bytes)."""

    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    """Win32 `JOBOBJECT_EXTENDED_LIMIT_INFORMATION` struct (144 bytes on Win64)."""

    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


@dataclass(frozen=True, slots=True)
class DeckLaunchResult:
    """Outcome emitted by `DeckLauncher.launch_or_focus()`."""

    mode: Literal["path_b_isolated", "path_a_shared", "fallback_browser", "focused_existing"]
    url: str
    free_ram_mb: float
    executable: str | None = None
    args: tuple[str, ...] = ()
    pid: int = 0
    job_handle: int = 0
    excluded_processes: tuple[str, ...] = ()
    cdp_only_policy: bool = False


class DeckLauncherProtocol(Protocol):
    """Lifecycle protocol for the conditional Zone 2 Deck `--app=` launcher."""

    def launch_or_focus(self, url: str) -> DeckLaunchResult: ...

    def close_deck(self) -> None: ...


def _bind_kernel32_types(k32: Any) -> None:
    if hasattr(k32, "GlobalMemoryStatusEx"):
        k32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(MEMORYSTATUSEX)]
        k32.GlobalMemoryStatusEx.restype = wintypes.BOOL
    if hasattr(k32, "CreateProcessW"):
        k32.CreateProcessW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPWSTR,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            ctypes.POINTER(STARTUPINFOW),
            ctypes.POINTER(PROCESS_INFORMATION),
        ]
        k32.CreateProcessW.restype = wintypes.BOOL
    if hasattr(k32, "CreateJobObjectW"):
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.CreateJobObjectW.restype = wintypes.HANDLE
    if hasattr(k32, "SetInformationJobObject"):
        k32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        k32.SetInformationJobObject.restype = wintypes.BOOL
    if hasattr(k32, "AssignProcessToJobObject"):
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
    if hasattr(k32, "ResumeThread"):
        k32.ResumeThread.argtypes = [wintypes.HANDLE]
        k32.ResumeThread.restype = wintypes.DWORD
    if hasattr(k32, "TerminateProcess"):
        k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.TerminateProcess.restype = wintypes.BOOL
    if hasattr(k32, "GetExitCodeProcess"):
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
    if hasattr(k32, "CloseHandle"):
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL


def query_free_ram_mb(kernel32: Any | None = None) -> float:
    """Query live available physical RAM in MiB via `GlobalMemoryStatusEx`."""
    k32 = kernel32 or (getattr(ctypes, "windll", None) and ctypes.windll.kernel32)
    if k32 is not None and hasattr(k32, "GlobalMemoryStatusEx"):
        _bind_kernel32_types(k32)
        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if bool(k32.GlobalMemoryStatusEx(ctypes.byref(stat))):
            return float(stat.ullAvailPhys) / (1024.0 * 1024.0)
        logger.warning("deck_launcher.global_memory_status_ex_failed")
    return float(psutil.virtual_memory().available) / (1024.0 * 1024.0)


def find_deck_browser() -> str | None:
    """Locate `chrome.exe` (primary) or `msedge.exe` (fallback) without CWD hijacking."""
    pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
    pf86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
    local_app = os.environ.get("LOCALAPPDATA", "")

    candidates = [
        Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(pf86) / "Google" / "Chrome" / "Application" / "chrome.exe",
        *(
            [Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe"]
            if local_app
            else []
        ),
        Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(pf86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        *(
            [Path(local_app) / "Microsoft" / "Edge" / "Application" / "msedge.exe"]
            if local_app
            else []
        ),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    for exe_name in ("chrome", "msedge"):
        found = shutil.which(exe_name)
        if found:
            return found
    return None


def is_user_browser_running() -> bool:
    """Return True if a user `chrome.exe` or `msedge.exe` process is currently running."""
    try:
        for proc in psutil.process_iter(["name"]):
            name = str(proc.info.get("name") or "").strip().lower()
            if name in {"chrome.exe", "msedge.exe"}:
                return True
    except (psutil.Error, OSError) as exc:
        logger.debug("deck_launcher.browser_probe_failed err=%s", exc)
    return False


def enforce_660_process_exclusions(
    env: MutableMapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Ensure `#660` interlock populates `WINDOWS_MCP_EXCLUDE_PROCESSES` cleanly."""
    target_env = os.environ if env is None else env
    raw = str(target_env.get("WINDOWS_MCP_EXCLUDE_PROCESSES", "") or "")
    entries: list[str] = [item.strip() for item in raw.split(",") if item.strip()]
    seen_lower = {item.lower() for item in entries}
    for proc_name in PATH_A_EXCLUDED_PROCESSES:
        if proc_name.lower() not in seen_lower:
            entries.append(proc_name)
            seen_lower.add(proc_name.lower())
    target_env["WINDOWS_MCP_EXCLUDE_PROCESSES"] = ",".join(entries)
    return tuple(entries)


def _focus_windows_by_pid(pid: int) -> bool:
    """Best-effort foreground focus of top-level windows belonging to `pid`."""
    if not _IS_WIN or pid <= 0:
        return False
    u32 = ctypes.windll.user32
    enum_cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    u32.EnumWindows.argtypes = [enum_cb_type, wintypes.LPARAM]
    u32.EnumWindows.restype = wintypes.BOOL
    u32.IsWindowVisible.argtypes = [wintypes.HWND]
    u32.IsWindowVisible.restype = wintypes.BOOL
    u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u32.GetWindowThreadProcessId.restype = wintypes.DWORD
    u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    u32.ShowWindow.restype = wintypes.BOOL
    u32.SetForegroundWindow.argtypes = [wintypes.HWND]
    u32.SetForegroundWindow.restype = wintypes.BOOL

    focused = False

    def _on_win(hwnd: int, _lp: int) -> bool:
        nonlocal focused
        if not u32.IsWindowVisible(hwnd):
            return True
        win_pid = wintypes.DWORD(0)
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))
        if int(win_pid.value) == pid:
            u32.ShowWindow(hwnd, SW_RESTORE)
            u32.SetForegroundWindow(hwnd)
            focused = True
            return False
        return True

    u32.EnumWindows(enum_cb_type(_on_win), 0)
    return focused


class DeckLauncher:
    """Conditional Hybrid Zone 2 Chrome `--app=` Launcher with Win32 Job Object."""

    def __init__(
        self,
        *,
        deck_profile_dir: Path | None = None,
        low_memory_threshold_mb: float = float(LOW_MEMORY_THRESHOLD_MB),
        force_isolated: bool = False,
        free_ram_mb_fn: Callable[[], float] | None = None,
        browser_finder_fn: Callable[[], str | None] | None = None,
        is_browser_running_fn: Callable[[], bool] | None = None,
        fallback_open_fn: Callable[[str], bool] | None = None,
        focus_pid_fn: Callable[[int], bool] | None = None,
        kernel32: Any | None = None,
        env: MutableMapping[str, str] | None = None,
    ) -> None:
        default_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Sushi" / "DeckProfile"
        self._deck_profile_dir = deck_profile_dir or default_dir
        self._threshold_mb = float(low_memory_threshold_mb)
        self._force_isolated = bool(force_isolated)
        self._kernel32 = kernel32
        self._free_ram_mb_fn = free_ram_mb_fn or (lambda: query_free_ram_mb(self._active_k32()))
        self._browser_finder_fn = browser_finder_fn or find_deck_browser
        self._is_browser_running_fn = is_browser_running_fn or is_user_browser_running
        self._fallback_open_fn = fallback_open_fn or webbrowser.open
        self._focus_pid_fn = focus_pid_fn or _focus_windows_by_pid
        self._env = os.environ if env is None else env

        self._lock = threading.RLock()
        self._job_handle: int = 0
        self._process_handle: int = 0
        self._thread_handle: int = 0
        self._pid: int = 0

    def _active_k32(self) -> Any:
        if self._kernel32 is not None:
            _bind_kernel32_types(self._kernel32)
            return self._kernel32
        if not _IS_WIN:
            return None
        k32 = ctypes.windll.kernel32
        _bind_kernel32_types(k32)
        return k32

    def build_isolated_args(self, browser_exe: str, url: str) -> list[str]:
        """Build Path B isolated `--app=` Chromium args (zero GPU disable flags)."""
        return [
            browser_exe,
            f"--app={url}",
            f"--user-data-dir={self._deck_profile_dir}",
            "--disable-renderer-accessibility",
        ]

    def build_shared_args(self, browser_exe: str, url: str) -> list[str]:
        """Build Path A shared `--app=` Chromium args."""
        return [browser_exe, f"--app={url}"]

    def is_deck_running(self) -> bool:
        """Return True if an isolated Path B Job Object process is currently alive."""
        with self._lock:
            if not self._process_handle or not self._pid:
                return False
            k32 = self._active_k32()
            if k32 is None or not hasattr(k32, "GetExitCodeProcess"):
                return False
            code = wintypes.DWORD(0)
            if not bool(k32.GetExitCodeProcess(self._process_handle, ctypes.byref(code))):
                return False
            return int(code.value) == STILL_ACTIVE

    def _spawn_path_b_job(self, browser_exe: str, args: list[str]) -> tuple[int, int, int, int]:
        """Spawn suspended Chromium, bind to KILL_ON_JOB_CLOSE Job Object, and resume."""
        k32 = self._active_k32()
        if k32 is None:
            raise RuntimeError("Path B Win32 Job Object requires Windows kernel32.")

        self._deck_profile_dir.mkdir(parents=True, exist_ok=True)
        cmd_buf = ctypes.create_unicode_buffer(subprocess.list2cmdline(args))
        si = STARTUPINFOW()
        si.cb = ctypes.sizeof(STARTUPINFOW)
        pi = PROCESS_INFORMATION()

        h_proc = 0
        h_thread = 0
        h_job = 0
        try:
            ok = bool(
                k32.CreateProcessW(
                    browser_exe,
                    cmd_buf,
                    None,
                    None,
                    False,
                    CREATE_SUSPENDED,
                    None,
                    None,
                    ctypes.byref(si),
                    ctypes.byref(pi),
                )
            )
            if not ok:
                raise OSError("CreateProcessW failed for isolated Deck browser.")
            h_proc = int(pi.hProcess or 0)
            h_thread = int(pi.hThread or 0)
            pid = int(pi.dwProcessId or 0)

            h_job = int(k32.CreateJobObjectW(None, None) or 0)
            if not h_job:
                raise OSError("CreateJobObjectW failed for DeckLauncher.")

            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not bool(
                k32.SetInformationJobObject(
                    h_job,
                    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                    ctypes.byref(info),
                    ctypes.sizeof(info),
                )
            ):
                raise OSError("SetInformationJobObject(KILL_ON_JOB_CLOSE) failed.")

            if not bool(k32.AssignProcessToJobObject(h_job, h_proc)):
                raise OSError("AssignProcessToJobObject failed.")

            prev_suspend = int(k32.ResumeThread(h_thread))
            if prev_suspend == 0xFFFFFFFF:
                raise OSError("ResumeThread failed for isolated Deck browser.")
            return pid, h_job, h_proc, h_thread
        except Exception:
            if h_proc and hasattr(k32, "TerminateProcess"):
                with contextlib.suppress(Exception):
                    k32.TerminateProcess(h_proc, 1)
            for handle in (h_job, h_thread, h_proc):
                if handle and hasattr(k32, "CloseHandle"):
                    with contextlib.suppress(Exception):
                        k32.CloseHandle(handle)
            raise

    def launch_or_focus(self, url: str) -> DeckLaunchResult:
        """Launch or focus Sushi using Path B (>=450 MB / isolated) or chromeless Path A."""
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"Invalid DeckLauncher URL: {url!r}")

        with self._lock:
            if self.is_deck_running():
                pid = self._pid
                self._focus_pid_fn(pid)
                return DeckLaunchResult(
                    mode="focused_existing",
                    url=url,
                    free_ram_mb=float(self._free_ram_mb_fn()),
                    pid=pid,
                    job_handle=self._job_handle,
                )
            if self._job_handle or self._process_handle or self._thread_handle:
                self.close_deck()

            free_ram_mb = float(self._free_ram_mb_fn())
            browser_exe = self._browser_finder_fn()

            if browser_exe is None:
                excluded: tuple[str, ...] = ()
                cdp_only = free_ram_mb < self._threshold_mb
                if cdp_only:
                    excluded = enforce_660_process_exclusions(self._env)
                self._fallback_open_fn(url)
                return DeckLaunchResult(
                    mode="fallback_browser",
                    url=url,
                    free_ram_mb=free_ram_mb,
                    excluded_processes=excluded,
                    cdp_only_policy=cdp_only,
                )

            if self._force_isolated or free_ram_mb >= self._threshold_mb:
                args = self.build_isolated_args(browser_exe, url)
                try:
                    pid, h_job, h_proc, h_thread = self._spawn_path_b_job(browser_exe, args)
                except (OSError, RuntimeError) as exc:
                    logger.warning(
                        "deck_launcher.path_b_spawn_failed fallback=chromeless_app err=%s",
                        exc,
                    )
                    excluded = enforce_660_process_exclusions(self._env)
                    shared_args = self.build_shared_args(browser_exe, url)
                    try:
                        child_env = scrub_child_env(
                            self._env,
                            extra_allowed={
                                "WINDOWS_MCP_EXCLUDE_PROCESSES": self._env.get(
                                    "WINDOWS_MCP_EXCLUDE_PROCESSES", ""
                                )
                            },
                        )
                        proc = subprocess.Popen(shared_args, shell=False, env=child_env)
                        return DeckLaunchResult(
                            mode="path_a_shared",
                            url=url,
                            free_ram_mb=free_ram_mb,
                            executable=browser_exe,
                            args=tuple(shared_args),
                            pid=int(getattr(proc, "pid", 0) or 0),
                            excluded_processes=excluded,
                            cdp_only_policy=True,
                        )
                    except OSError:
                        self._fallback_open_fn(url)
                        return DeckLaunchResult(
                            mode="fallback_browser",
                            url=url,
                            free_ram_mb=free_ram_mb,
                            executable=browser_exe,
                            args=tuple(args),
                            excluded_processes=excluded,
                        )
                self._pid = pid
                self._job_handle = h_job
                self._process_handle = h_proc
                self._thread_handle = h_thread
                return DeckLaunchResult(
                    mode="path_b_isolated",
                    url=url,
                    free_ram_mb=free_ram_mb,
                    executable=browser_exe,
                    args=tuple(args),
                    pid=pid,
                    job_handle=h_job,
                )

            # Low-memory policy (< 450 MB): enforce #660 exclusions & chromeless --app= window
            excluded = enforce_660_process_exclusions(self._env)
            user_running = bool(self._is_browser_running_fn())
            logger.warning(
                "deck_launcher.path_a_low_mem_fallback free_ram_mb=%.1f threshold_mb=%.1f "
                "user_browser_running=%s interlock=660 policy=cdp_only excluded=%s",
                free_ram_mb,
                self._threshold_mb,
                user_running,
                ",".join(excluded),
            )
            shared_args = self.build_shared_args(browser_exe, url)
            child_env = scrub_child_env(
                self._env,
                extra_allowed={
                    "WINDOWS_MCP_EXCLUDE_PROCESSES": self._env.get(
                        "WINDOWS_MCP_EXCLUDE_PROCESSES", ""
                    )
                },
            )
            try:
                proc = subprocess.Popen(
                    shared_args,
                    shell=False,
                    env=child_env,
                )
                return DeckLaunchResult(
                    mode="path_a_shared",
                    url=url,
                    free_ram_mb=free_ram_mb,
                    executable=browser_exe,
                    args=tuple(shared_args),
                    pid=int(getattr(proc, "pid", 0) or 0),
                    excluded_processes=excluded,
                    cdp_only_policy=True,
                )
            except OSError as exc:
                logger.warning("deck_launcher.path_a_spawn_failed err=%s", exc)
                self._fallback_open_fn(url)
                return DeckLaunchResult(
                    mode="fallback_browser",
                    url=url,
                    free_ram_mb=free_ram_mb,
                    executable=browser_exe,
                    excluded_processes=excluded,
                    cdp_only_policy=True,
                )

    def close_deck(self) -> None:
        """Close the Win32 Job Object (terminating Chromium tree) and free handles."""
        with self._lock:
            job_h = self._job_handle
            proc_h = self._process_handle
            thread_h = self._thread_handle
            self._job_handle = 0
            self._process_handle = 0
            self._thread_handle = 0
            self._pid = 0
        k32 = self._active_k32()
        if k32 is None or not hasattr(k32, "CloseHandle"):
            return
        for handle in (job_h, proc_h, thread_h):
            if handle:
                try:
                    k32.CloseHandle(handle)
                except Exception as exc:
                    logger.warning(
                        "deck_launcher.close_handle_failed handle=%s err=%s", handle, exc
                    )
