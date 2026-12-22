"""Fallback visual inspection, Win32 window capture, accessibility metadata,
and RAM/CPU telemetry harness for Project Sushi auditing on Windows.

Works with mss / Pillow / psutil when installed, and degrades cleanly to pure
ctypes Win32 calls with zero third-party dependencies.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import datetime as dt
import json
import os
import re
import struct
import sys
import zlib
from collections import deque
from pathlib import Path
from typing import Any

# Optional third-party backends
try:
    import mss  # type: ignore[import-not-found]
except ImportError:
    mss = None

try:
    from PIL import ImageGrab  # type: ignore[import-not-found]
except ImportError:
    ImageGrab = None

try:
    import psutil  # type: ignore[import-not-found]
except ImportError:
    psutil = None


# Win32 constants
GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WS_TABSTOP = 0x00010000
DWMWA_EXTENDED_FRAME_BOUNDS = 9

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
DIB_RGB_COLORS = 0
BI_RGB = 0

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
except OSError:
    dwmapi = None
try:
    shcore = ctypes.WinDLL("shcore", use_last_error=True)
except OSError:
    shcore = None
try:
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
except OSError:
    psapi = None


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wt.LONG),
        ("top", wt.LONG),
        ("right", wt.LONG),
        ("bottom", wt.LONG),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", wt.LONG),
        ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wt.DWORD * 3),
    ]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", wt.LONG),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("PageFaultCount", wt.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wt.DWORD), ("dwHighDateTime", wt.DWORD)]


def enable_dpi_awareness() -> str:
    try:
        fn = user32.SetProcessDpiAwarenessContext
        fn.argtypes = [ctypes.c_void_p]
        fn.restype = wt.BOOL
        if fn(ctypes.c_void_p(-4)):
            return "PerMonitorAwareV2"
    except (AttributeError, OSError):
        pass

    if shcore is not None:
        try:
            hr = shcore.SetProcessDpiAwareness(2)
            if hr == 0:
                return "PerMonitorAware"
            if (hr & 0xFFFFFFFF) == 0x80070005:
                return "AlreadySetByHost"
        except (AttributeError, OSError):
            pass

    try:
        if user32.SetProcessDPIAware():
            return "SystemAware"
    except (AttributeError, OSError):
        pass

    return "DefaultOrAlreadySet"


def get_window_long_compat(hwnd: int, index: int) -> int:
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        fn = user32.GetWindowLongPtrW
        fn.argtypes = [wt.HWND, ctypes.c_int]
        fn.restype = ctypes.c_ssize_t
        return int(fn(hwnd, index))
    fn = user32.GetWindowLongW
    fn.argtypes = [wt.HWND, ctypes.c_int]
    fn.restype = ctypes.c_long
    return int(fn(hwnd, index))


def get_window_text(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(length + 2, 2))
    user32.GetWindowTextW(hwnd, buf, len(buf))
    return buf.value


def get_class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, len(buf))
    return buf.value


def get_window_rect(hwnd: int) -> dict[str, int]:
    r = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return {
        "left": int(r.left),
        "top": int(r.top),
        "width": int(r.right - r.left),
        "height": int(r.bottom - r.top),
    }


def get_extended_frame_bounds(hwnd: int) -> dict[str, int] | None:
    if dwmapi is None:
        return None
    r = RECT()
    hr = dwmapi.DwmGetWindowAttribute(
        wt.HWND(hwnd),
        DWMWA_EXTENDED_FRAME_BOUNDS,
        ctypes.byref(r),
        ctypes.sizeof(r),
    )
    if hr != 0:
        return None
    return {
        "left": int(r.left),
        "top": int(r.top),
        "width": int(r.right - r.left),
        "height": int(r.bottom - r.top),
    }


def get_virtual_screen() -> dict[str, int]:
    return {
        "left": int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN)),
        "top": int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN)),
        "width": int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)),
        "height": int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)),
    }


def _write_png_rgb(path: Path, width: int, height: int, rgb_bytes: bytes) -> None:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    stride = width * 3
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        start = y * stride
        raw.extend(rgb_bytes[start : start + stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), level=6))
        + chunk(b"IEND", b"")
    )
    path.write_bytes(png)


def _capture_region_ctypes(left: int, top: int, width: int, height: int, out_path: Path) -> str:
    hdc_screen = user32.GetDC(None)
    if not hdc_screen:
        raise RuntimeError("GetDC(NULL) failed")
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, width, height)
    old_obj = gdi32.SelectObject(hdc_mem, hbmp)
    try:
        ok = gdi32.BitBlt(hdc_mem, 0, 0, width, height, hdc_screen, left, top, SRCCOPY | CAPTUREBLT)
        if not ok:
            raise RuntimeError(f"BitBlt failed with error {ctypes.get_last_error()}")

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        buf_size = width * height * 4
        bgra = ctypes.create_string_buffer(buf_size)
        lines = gdi32.GetDIBits(hdc_mem, hbmp, 0, height, bgra, ctypes.byref(bmi), DIB_RGB_COLORS)
        if lines == 0:
            raise RuntimeError(f"GetDIBits failed with error {ctypes.get_last_error()}")

        raw = bgra.raw
        rgb = bytearray(width * height * 3)
        rgb[0::3] = raw[2::4]
        rgb[1::3] = raw[1::4]
        rgb[2::3] = raw[0::4]
        _write_png_rgb(out_path, width, height, bytes(rgb))
        return "ctypes_win32_bitblt"
    finally:
        gdi32.SelectObject(hdc_mem, old_obj)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(None, hdc_screen)


def capture_region(left: int, top: int, width: int, height: int, out_path: str) -> tuple[str, str]:
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid capture dimensions: {width}x{height}")

    dest = Path(out_path).resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)

    if mss is not None:
        with mss.mss() as sct:
            mon = {"left": left, "top": top, "width": width, "height": height}
            shot = sct.grab(mon)
            mss.tools.to_png(shot.rgb, shot.size, output=str(dest))
        return str(dest), "mss"

    if ImageGrab is not None:
        bbox = (left, top, left + width, top + height)
        img = ImageGrab.grab(bbox=bbox, all_screens=True)
        img.save(str(dest), format="PNG")
        return str(dest), "PIL.ImageGrab"

    backend = _capture_region_ctypes(left, top, width, height, dest)
    return str(dest), backend


def get_process_name_map() -> dict[int, str]:
    if psutil is not None:
        mapping: dict[int, str] = {}
        for p in psutil.process_iter(["pid", "name"]):
            try:
                mapping[int(p.info["pid"])] = str(p.info["name"] or "")
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return mapping

    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == ctypes.c_void_p(-1).value:
        return {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        mapping = {}
        if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                mapping[int(entry.th32ProcessID)] = entry.szExeFile
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
        return mapping
    finally:
        kernel32.CloseHandle(snap)


def find_matching_windows(title_pattern: str) -> list[dict[str, Any]]:
    regex = re.compile(title_pattern, re.IGNORECASE)
    proc_names = get_process_name_map()
    found: list[dict[str, Any]] = []

    enum_proc_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        bounds = get_window_rect(hwnd)
        if bounds["width"] <= 0 or bounds["height"] <= 0:
            return True
        title = get_window_text(hwnd)
        if not regex.search(title):
            return True

        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        ex_style = get_window_long_compat(hwnd, GWL_EXSTYLE)
        style = get_window_long_compat(hwnd, GWL_STYLE)
        raw_name = proc_names.get(int(pid.value), "unknown")
        found.append(
            {
                "hwnd": f"0x{hwnd:X}",
                "hwnd_decimal": int(hwnd),
                "title": title,
                "class_name": get_class_name(hwnd),
                "process_id": int(pid.value),
                "process_name": Path(raw_name).stem if raw_name else "unknown",
                "bounds": bounds,
                "extended_frame_bounds": get_extended_frame_bounds(hwnd),
                "ex_style_hex": f"0x{ex_style & 0xFFFFFFFF:08X}",
                "style_hex": f"0x{style & 0xFFFFFFFF:08X}",
                "top_most": bool(ex_style & WS_EX_TOPMOST),
                "ws_ex_topmost": bool(ex_style & WS_EX_TOPMOST),
                "ws_ex_transparent": bool(ex_style & WS_EX_TRANSPARENT),
                "ws_ex_layered": bool(ex_style & WS_EX_LAYERED),
                "ws_ex_toolwindow": bool(ex_style & WS_EX_TOOLWINDOW),
                "ws_ex_noactivate": bool(ex_style & WS_EX_NOACTIVATE),
            }
        )
        return True

    user32.EnumWindows(enum_proc_type(callback), 0)
    return found


def enum_child_windows_tree(parent_hwnd: int, max_nodes: int) -> tuple[list[dict[str, Any]], bool]:
    children: list[dict[str, Any]] = []
    truncated = False
    enum_proc_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def callback(hwnd: int, _lparam: int) -> bool:
        nonlocal truncated
        if len(children) >= max_nodes:
            truncated = True
            return False
        style = get_window_long_compat(hwnd, GWL_STYLE)
        children.append(
            {
                "control_type": get_class_name(hwnd),
                "name": get_window_text(hwnd),
                "automation_id": f"hwnd:0x{hwnd:X}",
                "is_keyboard_focusable": bool(style & WS_TABSTOP),
                "is_offscreen": not bool(user32.IsWindowVisible(hwnd)),
                "bounding_rectangle": get_window_rect(hwnd),
            }
        )
        return True

    user32.EnumChildWindows(wt.HWND(parent_hwnd), enum_proc_type(callback), 0)
    return children, truncated


def _filetime_to_seconds(ft: FILETIME) -> float:
    raw = (ft.dwHighDateTime << 32) | ft.dwLowDateTime
    return raw / 10_000_000.0


def collect_telemetry_ctypes(process_pattern: str, budget_mb: float) -> dict[str, Any]:
    regex = re.compile(process_pattern, re.IGNORECASE)
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == ctypes.c_void_p(-1).value:
        raise RuntimeError(f"CreateToolhelp32Snapshot failed: {ctypes.get_last_error()}")

    procs: dict[int, dict[str, Any]] = {}
    children_map: dict[int, list[int]] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                pid = int(entry.th32ProcessID)
                ppid = int(entry.th32ParentProcessID)
                exe = str(entry.szExeFile)
                procs[pid] = {
                    "pid": pid,
                    "ppid": ppid,
                    "exe": exe,
                    "name": Path(exe).stem,
                    "threads": int(entry.cntThreads),
                }
                children_map.setdefault(ppid, []).append(pid)
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snap)

    root_pids = {
        pid
        for pid, info in procs.items()
        if regex.search(info["exe"]) or regex.search(info["name"])
    }
    tree_pids: set[int] = set(root_pids)
    q: deque[int] = deque(root_pids)
    while q:
        cur = q.popleft()
        for child_pid in children_map.get(cur, []):
            if child_pid in procs and child_pid not in tree_pids:
                tree_pids.add(child_pid)
                q.append(child_pid)

    rows: list[dict[str, Any]] = []
    totals = {"ws": 0.0, "priv": 0.0, "cpu": 0.0, "threads": 0, "handles": 0}
    root_totals = {"ws": 0.0, "priv": 0.0, "cpu": 0.0, "threads": 0, "handles": 0}

    for pid in sorted(tree_pids):
        info = procs[pid]
        is_root = pid in root_pids
        ws_mb = priv_mb = cpu_sec = 0.0
        handles = 0
        stat_error = None

        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if handle:
            try:
                if psapi is not None:
                    pmc = PROCESS_MEMORY_COUNTERS_EX()
                    pmc.cb = ctypes.sizeof(pmc)
                    if psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
                        ws_mb = round(pmc.WorkingSetSize / (1024 * 1024), 2)
                        priv_mb = round(pmc.PrivateUsage / (1024 * 1024), 2)
                ft_c, ft_e, ft_k, ft_u = FILETIME(), FILETIME(), FILETIME(), FILETIME()
                if kernel32.GetProcessTimes(
                    handle,
                    ctypes.byref(ft_c),
                    ctypes.byref(ft_e),
                    ctypes.byref(ft_k),
                    ctypes.byref(ft_u),
                ):
                    cpu_sec = round(_filetime_to_seconds(ft_k) + _filetime_to_seconds(ft_u), 3)
                hc = wt.DWORD(0)
                if kernel32.GetProcessHandleCount(handle, ctypes.byref(hc)):
                    handles = int(hc.value)
            finally:
                kernel32.CloseHandle(handle)
        else:
            stat_error = f"OpenProcess failed ({ctypes.get_last_error()})"

        threads = info["threads"]
        totals["ws"] += ws_mb
        totals["priv"] += priv_mb
        totals["cpu"] += cpu_sec
        totals["threads"] += threads
        totals["handles"] += handles
        if is_root:
            root_totals["ws"] += ws_mb
            root_totals["priv"] += priv_mb
            root_totals["cpu"] += cpu_sec
            root_totals["threads"] += threads
            root_totals["handles"] += handles

        row: dict[str, Any] = {
            "pid": pid,
            "parent_pid": info["ppid"],
            "name": info["name"],
            "exe": info["exe"],
            "is_root_match": is_root,
            "is_child_descendant": not is_root,
            "working_set_mb": ws_mb,
            "private_memory_mb": priv_mb,
            "cpu_time_seconds": cpu_sec,
            "thread_count": threads,
            "handle_count": handles,
        }
        if stat_error:
            row["stat_error"] = stat_error
        rows.append(row)

    total_ws = round(totals["ws"], 2)
    return {
        "mode": "Telemetry",
        "backend": "ctypes_win32",
        "process_pattern": process_pattern,
        "budget_mb": budget_mb,
        "within_budget": total_ws <= budget_mb,
        "headroom_mb": round(budget_mb - total_ws, 2),
        "matched_root_count": len(root_pids),
        "tree_process_count": len(rows),
        "matched_roots_totals": {
            "working_set_mb": round(root_totals["ws"], 2),
            "private_memory_mb": round(root_totals["priv"], 2),
            "cpu_time_seconds": round(root_totals["cpu"], 3),
            "thread_count": root_totals["threads"],
            "handle_count": root_totals["handles"],
        },
        "tree_totals": {
            "working_set_mb": total_ws,
            "private_memory_mb": round(totals["priv"], 2),
            "cpu_time_seconds": round(totals["cpu"], 3),
            "thread_count": totals["threads"],
            "handle_count": totals["handles"],
        },
        "processes": rows,
    }


def collect_telemetry_psutil(process_pattern: str, budget_mb: float) -> dict[str, Any]:
    regex = re.compile(process_pattern, re.IGNORECASE)
    procs_by_pid: dict[int, Any] = {}
    children_map: dict[int, list[int]] = {}
    for p in psutil.process_iter(["pid", "ppid", "name"]):
        try:
            pid = int(p.info["pid"])
            ppid = int(p.info["ppid"] or 0)
            procs_by_pid[pid] = p
            children_map.setdefault(ppid, []).append(pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    root_pids: set[int] = set()
    for pid, p in procs_by_pid.items():
        exe_name = str(p.info.get("name") or "")
        stem = Path(exe_name).stem
        if regex.search(exe_name) or regex.search(stem):
            root_pids.add(pid)

    tree_pids: set[int] = set(root_pids)
    q: deque[int] = deque(root_pids)
    while q:
        cur = q.popleft()
        for child_pid in children_map.get(cur, []):
            if child_pid in procs_by_pid and child_pid not in tree_pids:
                tree_pids.add(child_pid)
                q.append(child_pid)

    rows: list[dict[str, Any]] = []
    totals = {"ws": 0.0, "priv": 0.0, "cpu": 0.0, "threads": 0, "handles": 0}
    root_totals = {"ws": 0.0, "priv": 0.0, "cpu": 0.0, "threads": 0, "handles": 0}

    for pid in sorted(tree_pids):
        p = procs_by_pid[pid]
        is_root = pid in root_pids
        exe_name = str(p.info.get("name") or "")
        ws_mb = priv_mb = cpu_sec = 0.0
        threads = handles = 0
        stat_error = None
        try:
            mem = p.memory_info()
            ws_mb = round(mem.rss / (1024 * 1024), 2)
            priv_raw = getattr(mem, "private", getattr(mem, "vms", 0))
            priv_mb = round(priv_raw / (1024 * 1024), 2)
            cpu = p.cpu_times()
            cpu_sec = round(cpu.user + cpu.system, 3)
            threads = int(p.num_threads())
            handles = int(p.num_handles()) if hasattr(p, "num_handles") else 0
        except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
            stat_error = str(exc)

        totals["ws"] += ws_mb
        totals["priv"] += priv_mb
        totals["cpu"] += cpu_sec
        totals["threads"] += threads
        totals["handles"] += handles
        if is_root:
            root_totals["ws"] += ws_mb
            root_totals["priv"] += priv_mb
            root_totals["cpu"] += cpu_sec
            root_totals["threads"] += threads
            root_totals["handles"] += handles

        row: dict[str, Any] = {
            "pid": pid,
            "parent_pid": int(p.info.get("ppid") or 0),
            "name": Path(exe_name).stem,
            "exe": exe_name,
            "is_root_match": is_root,
            "is_child_descendant": not is_root,
            "working_set_mb": ws_mb,
            "private_memory_mb": priv_mb,
            "cpu_time_seconds": cpu_sec,
            "thread_count": threads,
            "handle_count": handles,
        }
        if stat_error:
            row["stat_error"] = stat_error
        rows.append(row)

    total_ws = round(totals["ws"], 2)
    return {
        "mode": "Telemetry",
        "backend": "psutil",
        "process_pattern": process_pattern,
        "budget_mb": budget_mb,
        "within_budget": total_ws <= budget_mb,
        "headroom_mb": round(budget_mb - total_ws, 2),
        "matched_root_count": len(root_pids),
        "tree_process_count": len(rows),
        "matched_roots_totals": {
            "working_set_mb": round(root_totals["ws"], 2),
            "private_memory_mb": round(root_totals["priv"], 2),
            "cpu_time_seconds": round(root_totals["cpu"], 3),
            "thread_count": root_totals["threads"],
            "handle_count": root_totals["handles"],
        },
        "tree_totals": {
            "working_set_mb": total_ws,
            "private_memory_mb": round(totals["priv"], 2),
            "cpu_time_seconds": round(totals["cpu"], 3),
            "thread_count": totals["threads"],
            "handle_count": totals["handles"],
        },
        "processes": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Sushi visual/UIA/telemetry Python fallback")
    parser.add_argument(
        "--mode",
        required=True,
        choices=["FullScreen", "Window", "UIATree", "Telemetry"],
    )
    parser.add_argument("--out-path", default="")
    parser.add_argument("--title-pattern", default="")
    parser.add_argument("--process-pattern", default="")
    parser.add_argument("--max-nodes", type=int, default=500)
    parser.add_argument("--budget-mb", type=float, default=800.0)
    args = parser.parse_args()

    dpi_mode = enable_dpi_awareness()
    timestamp = dt.datetime.now(dt.UTC).isoformat()

    if args.mode == "FullScreen":
        if not args.out_path:
            parser.error("--out-path is required for FullScreen")
        vs = get_virtual_screen()
        saved, backend = capture_region(
            vs["left"], vs["top"], vs["width"], vs["height"], args.out_path
        )
        result = {
            "mode": "FullScreen",
            "backend": backend,
            "timestamp_utc": timestamp,
            "dpi_awareness": dpi_mode,
            "out_path": saved,
            "bytes": os.path.getsize(saved),
            "virtual_screen": vs,
        }
    elif args.mode == "Window":
        if not args.title_pattern or not args.out_path:
            parser.error("--title-pattern and --out-path are required for Window")
        vs = get_virtual_screen()
        matched = find_matching_windows(args.title_pattern)
        base = Path(args.out_path).resolve()
        ext = base.suffix or ".png"
        windows_out: list[dict[str, Any]] = []
        for idx, win in enumerate(matched, start=1):
            dest = base if idx == 1 else base.with_name(f"{base.stem}_{idx}{ext}")
            b = win["bounds"]
            x1 = max(b["left"], vs["left"])
            y1 = max(b["top"], vs["top"])
            x2 = min(b["left"] + b["width"], vs["left"] + vs["width"])
            y2 = min(b["top"] + b["height"], vs["top"] + vs["height"])
            entry = dict(win)
            if x2 > x1 and y2 > y1:
                saved, backend = capture_region(x1, y1, x2 - x1, y2 - y1, str(dest))
                entry["out_path"] = saved
                entry["backend"] = backend
                entry["captured_region"] = {
                    "left": x1,
                    "top": y1,
                    "width": x2 - x1,
                    "height": y2 - y1,
                }
                entry["bytes"] = os.path.getsize(saved)
            else:
                entry["out_path"] = None
                entry["capture_error"] = "Window bounds lie completely outside virtual screen"
            windows_out.append(entry)
        result = {
            "mode": "Window",
            "timestamp_utc": timestamp,
            "dpi_awareness": dpi_mode,
            "title_pattern": args.title_pattern,
            "match_count": len(windows_out),
            "windows": windows_out,
        }
    elif args.mode == "UIATree":
        if not args.title_pattern:
            parser.error("--title-pattern is required for UIATree")
        matched = find_matching_windows(args.title_pattern)
        windows_out = []
        for win in matched:
            children, truncated = enum_child_windows_tree(win["hwnd_decimal"], args.max_nodes)
            windows_out.append(
                {
                    "window": win,
                    "node_count": len(children),
                    "truncated": truncated,
                    "children": children,
                }
            )
        result = {
            "mode": "UIATree",
            "backend": "win32_child_enum_fallback",
            "note": (
                "Full UIAutomationClient ControlType/AutomationId tree is provided by "
                ".opencode/tools/capture-sushi-eyes.ps1 -Mode UIATree."
            ),
            "timestamp_utc": timestamp,
            "dpi_awareness": dpi_mode,
            "title_pattern": args.title_pattern,
            "match_count": len(windows_out),
            "windows": windows_out,
        }
    else:
        if not args.process_pattern:
            parser.error("--process-pattern is required for Telemetry")
        if psutil is not None:
            result = collect_telemetry_psutil(args.process_pattern, args.budget_mb)
        else:
            result = collect_telemetry_ctypes(args.process_pattern, args.budget_mb)
        result["timestamp_utc"] = timestamp

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
