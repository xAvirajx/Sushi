"""Red-first TDD tests for Stage 14: Rust Windows UIA Tree (`sushi_native.uia_tree`)."""

from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes
from typing import Any

import pytest


def _spawn_win32_uia_test_window(
    *, activate: bool = True
) -> tuple[int, threading.Event, threading.Thread]:
    """Create a real Win32 window with Button, normal Edit, and ES_PASSWORD Edit."""
    u32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32

    ready = threading.Event()
    stop = threading.Event()
    hwnd_box: list[int] = [0]

    def _thread_fn() -> None:
        ws_overlappedwindow = 0x00CF0000
        ws_visible = 0x10000000
        ws_child = 0x40000000
        ws_tabstop = 0x00010000
        ws_ex_noactivate = 0x08000000
        es_password = 0x0020
        sw_shownoactivate = 4
        swp_nosize = 0x0001
        swp_nomove = 0x0002
        swp_noactivate = 0x0010
        hwnd_bottom = 1
        qs_allinput = 0x04FF
        wm_close = 0x0010
        wm_destroy = 0x0002

        wndproc_t = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )

        class WndClassExW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", wndproc_t),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == wm_close:
                u32.DestroyWindow(hwnd)
                return 0
            if msg == wm_destroy:
                u32.PostQuitMessage(0)
                return 0
            return int(u32.DefWindowProcW(hwnd, msg, wparam, lparam))

        u32.DefWindowProcW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        u32.DefWindowProcW.restype = ctypes.c_ssize_t
        u32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        u32.CreateWindowExW.restype = wintypes.HWND
        u32.RegisterClassExW.argtypes = [ctypes.c_void_p]
        u32.RegisterClassExW.restype = wintypes.ATOM
        u32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        u32.UnregisterClassW.restype = wintypes.BOOL
        u32.DestroyWindow.argtypes = [wintypes.HWND]
        u32.DestroyWindow.restype = wintypes.BOOL
        u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u32.PostMessageW.restype = wintypes.BOOL
        u32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.UINT,
        ]
        u32.PeekMessageW.restype = wintypes.BOOL
        u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.DispatchMessageW.restype = ctypes.c_ssize_t
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.ShowWindow.restype = wintypes.BOOL
        u32.UpdateWindow.argtypes = [wintypes.HWND]
        u32.UpdateWindow.restype = wintypes.BOOL
        u32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        u32.SetWindowPos.restype = wintypes.BOOL
        u32.MsgWaitForMultipleObjects.argtypes = [
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.DWORD,
            wintypes.DWORD,
        ]
        u32.MsgWaitForMultipleObjects.restype = wintypes.DWORD
        k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k32.GetModuleHandleW.restype = wintypes.HMODULE

        hinst = k32.GetModuleHandleW(None)
        cls_name = f"SushiStage14UiaTest_{threading.get_ident()}"
        cb = wndproc_t(_wndproc)
        wc = WndClassExW()
        wc.cbSize = ctypes.sizeof(WndClassExW)
        wc.lpfnWndProc = cb
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        u32.RegisterClassExW(ctypes.byref(wc))

        ex_style = 0 if activate else ws_ex_noactivate
        top_style = ws_overlappedwindow | ws_visible if activate else ws_overlappedwindow
        hwnd = int(
            u32.CreateWindowExW(
                ex_style,
                cls_name,
                "Sushi UIA Test Window",
                top_style,
                40,
                40,
                480,
                320,
                None,
                None,
                hinst,
                None,
            )
            or 0
        )
        if hwnd:
            u32.CreateWindowExW(
                0,
                "BUTTON",
                "Play",
                ws_child | ws_visible | ws_tabstop,
                20,
                20,
                100,
                32,
                hwnd,
                101,
                hinst,
                None,
            )
            u32.CreateWindowExW(
                0,
                "EDIT",
                "SearchValue",
                ws_child | ws_visible | ws_tabstop,
                20,
                70,
                220,
                28,
                hwnd,
                102,
                hinst,
                None,
            )
            u32.CreateWindowExW(
                0,
                "EDIT",
                "SuperSecretPass123!",
                ws_child | ws_visible | ws_tabstop | es_password,
                20,
                110,
                220,
                28,
                hwnd,
                103,
                hinst,
                None,
            )
            if not activate:
                u32.ShowWindow(hwnd, sw_shownoactivate)
                u32.SetWindowPos(
                    hwnd, hwnd_bottom, 0, 0, 0, 0, swp_nomove | swp_nosize | swp_noactivate
                )
            u32.UpdateWindow(hwnd)

        msg = wintypes.MSG()
        while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))

        hwnd_box[0] = hwnd
        ready.set()

        while not stop.is_set():
            while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message == 0x0012:  # WM_QUIT
                    stop.set()
                    break
                u32.TranslateMessage(ctypes.byref(msg))
                u32.DispatchMessageW(ctypes.byref(msg))
            if not stop.is_set():
                u32.MsgWaitForMultipleObjects(0, None, False, 10, qs_allinput)

        if hwnd:
            u32.DestroyWindow(hwnd)
            while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                u32.TranslateMessage(ctypes.byref(msg))
                u32.DispatchMessageW(ctypes.byref(msg))
        u32.UnregisterClassW(cls_name, hinst)

    thread = threading.Thread(target=_thread_fn, name="stage14-uia-test-wnd", daemon=True)
    thread.start()
    assert ready.wait(timeout=3.0)
    assert hwnd_box[0] > 0
    return hwnd_box[0], stop, thread


def test_sushi_native_exposes_uia_tree_submodule() -> None:
    import sushi_native

    assert hasattr(sushi_native, "uia_tree")
    mod = sushi_native.uia_tree
    for name in (
        "UiaControl",
        "UiaSnapshot",
        "ActiveWindowInfo",
        "extract_uia_tree",
        "resolve_element_by_id",
        "refresh_element_bbox",
        "get_active_window_info",
        "format_controls_table",
        "redact_control_fields",
    ):
        assert hasattr(mod, name), f"Missing sushi_native.uia_tree.{name}"


def test_rust_password_redaction_and_dpi_roundtrip() -> None:
    import sushi_native

    mod = sushi_native.uia_tree

    # 1. IsPassword=True strictly forces "[REDACTED]" regardless of input value
    pw_ctrl = mod.redact_control_fields(
        name="Master Key",
        control_type="Edit",
        automation_id="pwd_input",
        class_name="Edit",
        value="TopSecret99!",
        is_password=True,
        window_title="Login Dialog",
    )
    assert pw_ctrl["is_password"] is True
    assert pw_ctrl["value"] == "[REDACTED]"

    # 2. Credential heuristic triggers even if IsPassword flag was omitted by custom widget
    heur_ctrl = mod.redact_control_fields(
        name="Enter API Key",
        control_type="Edit",
        automation_id="secret_token_field",
        class_name="TextBox",
        value="sk-live-secret-value",
        is_password=False,
        window_title="Settings",
    )
    assert heur_ctrl["is_password"] is True
    assert heur_ctrl["value"] == "[REDACTED]"

    # 3. Normal search edit preserves plain text
    plain_ctrl = mod.redact_control_fields(
        name="Search",
        control_type="Edit",
        automation_id="search_box",
        class_name="Edit",
        value="lo-fi beats",
        is_password=False,
        window_title="Spotify",
    )
    assert plain_ctrl["is_password"] is False
    assert plain_ctrl["value"] == "lo-fi beats"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows UIA COM requires Windows")
def test_live_win32_uia_extraction_password_redaction_and_refresh() -> None:
    import sushi_native

    mod = sushi_native.uia_tree
    hwnd, stop, thread = _spawn_win32_uia_test_window()
    try:
        snap = mod.extract_uia_tree(
            hwnd=hwnd,
            timeout_ms=1500,
            max_controls=250,
            frame_width=1920,
            frame_height=1080,
            origin_x=0,
            origin_y=0,
        )
        assert snap.hwnd == hwnd
        assert len(snap.controls) >= 3
        ids = [c.id for c in snap.controls]
        assert ids == list(range(1, len(snap.controls) + 1))

        play_btn: Any = next(
            (c for c in snap.controls if c.control_type == "Button" and c.name == "Play"),
            None,
        )
        assert play_btn is not None
        assert "Invoke" in play_btn.supported_patterns
        assert len(play_btn.runtime_id) >= 1

        left, top, right, bottom = play_btn.bbox_screen
        nl, nt, nr, nb = play_btn.bbox_normalized
        assert right > left and bottom > top
        assert 0.0 <= nl <= nr <= 1.0
        assert 0.0 <= nt <= nb <= 1.0
        # DPI normalized <-> screen round-trip within <= 2px
        assert abs(round(nl * 1920) - left) <= 2
        assert abs(round(nt * 1080) - top) <= 2
        assert abs(round(nr * 1920) - right) <= 2
        assert abs(round(nb * 1080) - bottom) <= 2

        # Normal Edit keeps value; Password Edit strictly returns "[REDACTED]" from Rust
        edits = [c for c in snap.controls if c.control_type == "Edit"]
        assert len(edits) >= 2
        pw_edits = [c for c in edits if c.is_password]
        assert len(pw_edits) >= 1
        for pw in pw_edits:
            assert pw.value == "[REDACTED]"

        table = mod.format_controls_table(snap.controls)
        assert "SuperSecretPass123!" not in table
        assert f"#{play_btn.id} [Button]" in table

        resolved = mod.resolve_element_by_id(snap, play_btn.id)
        assert resolved is not None
        assert resolved.id == play_btn.id
        assert resolved.name == "Play"
        assert mod.resolve_element_by_id(snap, 999_999) is None

        refreshed = mod.refresh_element_bbox(play_btn.runtime_id, hwnd=hwnd, timeout_ms=1000)
        assert refreshed is not None
        assert all(abs(a - b_) <= 2 for a, b_ in zip(refreshed, play_btn.bbox_screen, strict=True))
    finally:
        stop.set()
        thread.join(timeout=2.0)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows UIA COM requires Windows")
def test_live_win32_uia_extraction_background_non_foreground_window() -> None:
    """Ensure extract_uia_tree enumerates child controls on non-foreground Win32 windows."""
    import sushi_native

    u32 = ctypes.windll.user32
    u32.GetForegroundWindow.restype = wintypes.HWND
    mod = sushi_native.uia_tree
    hwnd, stop, thread = _spawn_win32_uia_test_window(activate=False)
    try:
        fg_hwnd = int(u32.GetForegroundWindow() or 0)
        assert fg_hwnd != hwnd
        snap = mod.extract_uia_tree(
            hwnd=hwnd,
            timeout_ms=1500,
            max_controls=250,
            frame_width=1920,
            frame_height=1080,
            origin_x=0,
            origin_y=0,
        )
        assert snap.hwnd == hwnd
        assert snap.timed_out is False
        assert len(snap.controls) >= 3
        play_btn: Any = next(
            (c for c in snap.controls if c.control_type == "Button" and c.name == "Play"),
            None,
        )
        assert play_btn is not None
        edits = [c for c in snap.controls if c.control_type == "Edit"]
        assert len(edits) >= 2
        assert any(c.is_password and c.value == "[REDACTED]" for c in edits)
    finally:
        stop.set()
        thread.join(timeout=2.0)


def _rects_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    al, at, ar, ab = a
    bl, bt, br, bb = b
    return al < br and ar > bl and at < bb and ab > bt


def test_screen_streamer_som_collision_avoidance_and_png_encoding() -> None:
    import io

    import sushi_native
    from PIL import Image

    ss = sushi_native.screen_streamer
    assert hasattr(ss, "process_bgra_with_som")
    assert hasattr(ss, "capture_with_som")

    w, h = 1920, 1080
    bgra = bytearray([30, 30, 30, 255] * (w * h))

    # Paint 4 adjacent tiny 20x20 toolbar buttons spaced 4px apart + 1 Play button.
    controls = [
        {
            "id": 1,
            "hwnd": 100,
            "runtime_id": [1],
            "name": "Cut",
            "control_type": "Button",
            "automation_id": "cut_btn",
            "class_name": "Button",
            "value": None,
            "bbox_screen": (100, 100, 120, 120),
            "is_enabled": True,
            "is_offscreen": False,
            "is_password": False,
            "supported_patterns": ["Invoke"],
        },
        {
            "id": 2,
            "hwnd": 100,
            "runtime_id": [2],
            "name": "Copy",
            "control_type": "Button",
            "automation_id": "copy_btn",
            "class_name": "Button",
            "value": None,
            "bbox_screen": (124, 100, 144, 120),
            "is_enabled": True,
            "is_offscreen": False,
            "is_password": False,
            "supported_patterns": ["Invoke"],
        },
        {
            "id": 3,
            "hwnd": 100,
            "runtime_id": [3],
            "name": "Paste",
            "control_type": "Button",
            "automation_id": "paste_btn",
            "class_name": "Button",
            "value": None,
            "bbox_screen": (148, 100, 168, 120),
            "is_enabled": True,
            "is_offscreen": False,
            "is_password": False,
            "supported_patterns": ["Invoke"],
        },
        {
            "id": 4,
            "hwnd": 100,
            "runtime_id": [4],
            "name": "Undo",
            "control_type": "Button",
            "automation_id": "undo_btn",
            "class_name": "Button",
            "value": None,
            "bbox_screen": (172, 100, 192, 120),
            "is_enabled": True,
            "is_offscreen": False,
            "is_password": False,
            "supported_patterns": ["Invoke"],
        },
        {
            "id": 12,
            "hwnd": 100,
            "runtime_id": [12],
            "name": "Play",
            "control_type": "Button",
            "automation_id": "play_btn",
            "class_name": "Button",
            "value": None,
            "bbox_screen": (412, 680, 444, 712),
            "is_enabled": True,
            "is_offscreen": False,
            "is_password": False,
            "supported_patterns": ["Invoke"],
        },
    ]

    streamer = ss.NativeScreenStreamer.high_res(
        max_width=1920,
        max_height=1080,
        image_format="png",
        quality=90,
    )
    res1 = streamer.process_bgra_with_som(bytes(bgra), w, h, controls=controls)
    assert res1.width == 1920
    assert res1.height == 1080
    assert res1.image_format == "png"
    assert res1.frame_unchanged is False
    assert res1.frame_hash > 0
    assert res1.raw_frame_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert res1.som_frame_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert res1.raw_frame_bytes != res1.som_frame_bytes

    raw_img = Image.open(io.BytesIO(res1.raw_frame_bytes))
    som_img = Image.open(io.BytesIO(res1.som_frame_bytes))
    assert raw_img.size == (1920, 1080)
    assert som_img.size == (1920, 1080)
    # Clean raw frame remains untouched grey (30, 30, 30); SoM frame drew crisp stroke/badge.
    assert raw_img.getpixel((100, 100)) == (30, 30, 30)
    assert som_img.getpixel((100, 100)) != (30, 30, 30)

    # Collision-aware badge placement: 5 distinct non-overlapping badges.
    assert len(res1.badge_rects) == 5
    placed = [(l_, t_, r_, b_) for (_id, l_, t_, r_, b_) in res1.badge_rects]
    for i in range(len(placed)):
        assert placed[i][0] >= 0 and placed[i][1] >= 0
        assert placed[i][2] <= w and placed[i][3] <= h
        for j in range(i + 1, len(placed)):
            assert not _rects_overlap(placed[i], placed[j]), (
                f"Badges {res1.badge_rects[i]} and {res1.badge_rects[j]} overlapped"
            )

    assert '#12 [Button] "Play" patterns=[Invoke] bbox=(412,680,444,712)' in res1.controls_text

    # Identical frame -> identical frame_hash and frame_unchanged=True.
    res2 = streamer.process_bgra_with_som(bytes(bgra), w, h, controls=controls)
    assert res2.frame_hash == res1.frame_hash
    assert res2.frame_unchanged is True

    # Modifying a pixel invalidates frame_hash and marks frame_unchanged=False.
    bgra[0] = 250
    bgra[1] = 250
    bgra[2] = 250
    res3 = streamer.process_bgra_with_som(bytes(bgra), w, h, controls=controls)
    assert res3.frame_hash != res1.frame_hash
    assert res3.frame_unchanged is False


def test_screen_streamer_high_res_presets_and_live_capture_with_som() -> None:
    import io

    import sushi_native
    from PIL import Image

    ss = sushi_native.screen_streamer
    bgra = bytes([64, 128, 192, 255] * (1366 * 768))

    # Native 1366x768 preserved without aggressive 960x540 downscaling, JPEG quality=90 works too.
    res_jpeg = ss.process_bgra_with_som(
        bgra,
        1366,
        768,
        controls=[],
        image_format="jpeg",
        quality=90,
        max_width=1366,
        max_height=768,
    )
    assert res_jpeg.width == 1366
    assert res_jpeg.height == 768
    assert res_jpeg.raw_frame_bytes.startswith(b"\xff\xd8")
    assert Image.open(io.BytesIO(res_jpeg.raw_frame_bytes)).size == (1366, 768)

    # Live Win32 desktop capture with SoM does not mutate user desktop and returns valid PNG.
    live = ss.capture_with_som(timeout_ms=250, max_controls=30, image_format="png")
    assert live.width > 0 and live.height > 0
    assert live.raw_frame_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert live.som_frame_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert live.frame_hash > 0


def test_zoom_region_bgra_and_coordinate_remapping() -> None:
    import io

    import sushi_native
    from PIL import Image

    ss = sushi_native.screen_streamer
    assert hasattr(ss, "zoom_region")
    assert hasattr(ss, "zoom_region_bgra")

    w, h = 1920, 1080
    bgra = bytearray([20, 20, 20, 255] * (w * h))
    # Set distinctive BGR pixel at (820, 415): B=10, G=200, R=240 -> RGB (240, 200, 10).
    idx = (415 * w + 820) * 4
    bgra[idx : idx + 4] = bytes([10, 200, 240, 255])

    controls = [
        {
            "id": 7,
            "hwnd": 100,
            "runtime_id": [7],
            "name": "TargetIcon",
            "control_type": "Button",
            "automation_id": "target_icon",
            "class_name": "Button",
            "value": None,
            "bbox_screen": (810, 405, 836, 431),
            "is_enabled": True,
            "is_offscreen": False,
            "is_password": False,
            "supported_patterns": ["Invoke"],
        },
        {
            "id": 8,
            "hwnd": 100,
            "runtime_id": [8],
            "name": "OutsideBtn",
            "control_type": "Button",
            "automation_id": "outside",
            "class_name": "Button",
            "value": None,
            "bbox_screen": (50, 50, 90, 80),
            "is_enabled": True,
            "is_offscreen": False,
            "is_password": False,
            "supported_patterns": ["Invoke"],
        },
    ]

    zoom = ss.zoom_region_bgra(
        bytes(bgra),
        w,
        h,
        x=800,
        y=400,
        w=120,
        h=80,
        controls=controls,
        include_som=True,
        image_format="png",
    )
    assert zoom.crop_x == 800
    assert zoom.crop_y == 400
    assert zoom.width == 120
    assert zoom.height == 80
    assert zoom.raw_crop_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert zoom.frame_bytes.startswith(b"\x89PNG\r\n\x1a\n")

    raw_crop = Image.open(io.BytesIO(zoom.raw_crop_bytes))
    assert raw_crop.size == (120, 80)
    assert raw_crop.getpixel((20, 15)) == (240, 200, 10)

    # Filtering & normalized coordinates relative to cropped 120x80 region.
    assert [c.id for c in zoom.controls] == [7]
    c7 = zoom.controls[0]
    assert c7.bbox_screen == (810, 405, 836, 431)
    assert zoom.map_local_to_screen(20, 15) == (820, 415)
    assert zoom.map_local_bbox_to_screen(10, 5, 36, 31) == (810, 405, 836, 431)
    cx_n = (c7.bbox_normalized[0] + c7.bbox_normalized[2]) / 2.0
    cy_n = (c7.bbox_normalized[1] + c7.bbox_normalized[3]) / 2.0
    sx, sy = zoom.map_normalized_to_screen(cx_n, cy_n)
    assert abs(sx - 823) <= 1 and abs(sy - 418) <= 1

    # Clamped crop near bottom-right corner does not panic or overflow.
    clamped = ss.zoom_region_bgra(bytes(bgra), w, h, x=1850, y=1020, w=200, h=200)
    assert (clamped.crop_x, clamped.crop_y, clamped.width, clamped.height) == (1850, 1020, 70, 60)


def test_xxhash64_and_frame_diff_pct() -> None:
    import sushi_native

    ss = sushi_native.screen_streamer
    a = bytearray([50, 60, 70, 255] * 100)
    b = bytearray(a)
    assert ss.compute_xxhash64(bytes(a)) == ss.compute_xxhash64(bytes(b))
    assert ss.compute_frame_diff_pct(bytes(a), bytes(b)) == 0.0

    # Flip 25 of 100 pixels -> 25.0%.
    for px in range(25):
        b[px * 4] = 200
    assert ss.compute_xxhash64(bytes(a)) != ss.compute_xxhash64(bytes(b))
    diff = ss.compute_frame_diff_pct(bytes(a), bytes(b))
    assert abs(diff - 25.0) < 0.01
