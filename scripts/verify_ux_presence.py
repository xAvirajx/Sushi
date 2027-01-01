"""Live Windows visual verification for Slice 5 UX, floating pill, cursor & modal."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

from PIL import Image, ImageGrab

from sushi.presence.cursor_overlay import CursorOverlay
from sushi.presence.pill import PresencePill
from sushi.presence.red_modal import (
    _ID_BTN_DENY,
    _ID_BTN_DETAILS,
    WM_CLOSE,
    WM_COMMAND,
    _Win32RedModalBackend,
    build_canonical_approval_descriptor,
)
from sushi.presence.tray import PresenceState

OUT_DIR = Path("data/ux_verify_slice5")
WDA_NONE = 0x00000000


def _capture_bbox(bbox: tuple[int, int, int, int], out_path: Path) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    img = ImageGrab.grab(bbox=bbox, all_screens=True)
    img.save(out_path)
    img.close()
    return out_path


def _force_capturable(hwnd: int) -> None:
    """Temporarily set WDA_NONE inside this verification script only so screenshots see overlays."""
    if sys.platform != "win32" or not hwnd:
        return
    u32 = ctypes.windll.user32
    u32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    u32.SetWindowDisplayAffinity.restype = wintypes.BOOL
    u32.SetWindowDisplayAffinity(hwnd, WDA_NONE)


def verify_pill() -> dict[str, Any]:
    pill = PresencePill(
        headless=False,
        on_mic=lambda: None,
        on_open=lambda: None,
        on_stop=lambda: None,
        on_orb_click=lambda: None,
        compact_skydive=True,
    )
    try:
        pill.show_state(PresenceState.IDLE, "Ready")
        time.sleep(0.25)
        hwnd = pill._hwnd or 0
        assert hwnd, "PresencePill failed to create Win32 HWND"
        _force_capturable(hwnd)
        u32 = ctypes.windll.user32
        rc = wintypes.RECT()
        u32.GetWindowRect(hwnd, ctypes.byref(rc))
        screen_w = int(u32.GetSystemMetrics(0) or 1920)
        pill_center_x = (rc.left + rc.right) // 2
        print(
            f"PILL_IDLE rect=({rc.left},{rc.top},{rc.right},{rc.bottom}) "
            f"w={rc.right - rc.left} h={rc.bottom - rc.top} "
            f"center={pill_center_x} screen_w={screen_w}"
        )
        idle_path = _capture_bbox(
            (max(0, rc.left - 24), max(0, rc.top - 10), rc.right + 24, rc.bottom + 20),
            OUT_DIR / "1_pill_idle.png",
        )

        # Active state with plain-English status
        pill.show_state(PresenceState.THINKING, "Opening YouTube…")
        time.sleep(0.25)
        _force_capturable(hwnd)
        u32.GetWindowRect(hwnd, ctypes.byref(rc))
        print(
            f"PILL_ACTIVE rect=({rc.left},{rc.top},{rc.right},{rc.bottom}) "
            f"w={rc.right - rc.left} h={rc.bottom - rc.top} "
            f"center={(rc.left + rc.right) // 2} screen_w={screen_w}"
        )
        active_path = _capture_bbox(
            (max(0, rc.left - 24), max(0, rc.top - 10), rc.right + 24, rc.bottom + 20),
            OUT_DIR / "2_pill_active.png",
        )
        assert abs(pill_center_x - screen_w // 2) < 80, (
            f"Pill not top-center: center={pill_center_x}, screen_w={screen_w}"
        )
        assert 0 <= rc.top <= 40, f"Pill y={rc.top} not near top edge"
        return {
            "ok": True,
            "idle_rect": (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)),
            "idle_png": str(idle_path),
            "active_png": str(active_path),
        }
    finally:
        pill.close()


def verify_cursor_overlay() -> dict[str, Any]:
    u32 = ctypes.windll.user32
    fg_before = int(u32.GetForegroundWindow() or 0)

    # 1. Confirm production default enforces WDA_EXCLUDEFROMCAPTURE (17)
    prod_ov = CursorOverlay(headless=False, accent_hex="#00F0FF", hide_after_ms=5000)
    try:
        prod_ov.move_to(470, 291, duration_ms=0)
        aff = ctypes.c_uint32(0)
        u32.GetWindowDisplayAffinity(prod_ov._hwnd, ctypes.byref(aff))
        assert aff.value == 17, f"Expected WDA_EXCLUDEFROMCAPTURE (17), got {aff.value}"
    finally:
        prod_ov.close()

    # 2. Test-only capturable subclass so ImageGrab sees the real rendered Win32 HWND
    from sushi.presence.cursor_overlay import _Win32CursorOverlayBackend

    class _CapturableWin32CursorBackend(_Win32CursorOverlayBackend):
        def set_window_display_affinity(self, hwnd: int, affinity: int) -> bool:
            del hwnd, affinity
            return True

        def create_overlay_window(self, ex_style: int, x: int, y: int, w: int, h: int) -> int:
            import sushi.presence.cursor_overlay as co_mod

            orig = co_mod.WDA_EXCLUDEFROMCAPTURE
            co_mod.WDA_EXCLUDEFROMCAPTURE = 0
            try:
                return super().create_overlay_window(ex_style, x, y, w, h)
            finally:
                co_mod.WDA_EXCLUDEFROMCAPTURE = orig

    ov = CursorOverlay(
        backend=_CapturableWin32CursorBackend(), accent_hex="#00F0FF", hide_after_ms=5000
    )
    try:
        ov.highlight_rect(360, 260, 220, 62, label="UP KATTAA")
        ov.move_to(470, 291, duration_ms=180)
        with ov._lock:
            ov._render_scene_locked(cx=470, cy=291, ripple_progress=0.35)
        time.sleep(0.15)
        fg_after = int(u32.GetForegroundWindow() or 0)
        shot = _capture_bbox((310, 200, 640, 390), OUT_DIR / "3_cursor_ripple_highlight.png")
        assert fg_after == fg_before or fg_before == 0, "Cursor overlay stole foreground focus!"
        ov.hide()
        return {
            "ok": True,
            "wda_default_verified": True,
            "focus_preserved": fg_after == fg_before,
            "cursor_png": str(shot),
        }
    finally:
        ov.close()


def verify_red_modal() -> dict[str, Any]:
    backend = _Win32RedModalBackend()
    backend.set_theme("cobalt", "dark")
    desc = build_canonical_approval_descriptor(
        request_id="req-live-ux-001",
        action="whatsapp_desktop_send",
        resolved_args={
            "recipients": ["Contact info UP KATTAA"],
            "message_preview": "Hey! Here is the quick summary of the video you sent.",
        },
        details={"tier_level": 0},
        session_id="live-ux",
        nonce="ux-nonce-1",
        expires_at="",
    )
    result_box: list[str] = []

    def _run() -> None:
        result_box.append(
            backend.show_red_modal(
                request_id="req-live-ux-001",
                action="whatsapp_desktop_send",
                summary="Send WhatsApp message",
                timeout_s=15.0,
                descriptor=desc,
            )
        )

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    hwnd = 0
    for _ in range(40):
        hwnd = backend._active_hwnds.get("req-live-ux-001", 0)
        if hwnd:
            break
        time.sleep(0.05)
    assert hwnd, "Native confirmation modal failed to spawn"
    time.sleep(0.25)
    _force_capturable(hwnd)
    u32 = ctypes.windll.user32
    rc = wintypes.RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(rc))
    collapsed_png = _capture_bbox(
        (max(0, rc.left - 8), max(0, rc.top - 8), rc.right + 8, rc.bottom + 8),
        OUT_DIR / "4_modal_collapsed.png",
    )

    # Toggle Technical details open
    u32.PostMessageW(hwnd, WM_COMMAND, _ID_BTN_DETAILS, 0)
    time.sleep(0.25)
    _force_capturable(hwnd)
    u32.GetWindowRect(hwnd, ctypes.byref(rc))
    expanded_png = _capture_bbox(
        (max(0, rc.left - 8), max(0, rc.top - 8), rc.right + 8, rc.bottom + 8),
        OUT_DIR / "5_modal_expanded.png",
    )

    # Cancel cleanly via WM_COMMAND (_ID_BTN_DENY)
    u32.PostMessageW(hwnd, WM_COMMAND, _ID_BTN_DENY, 0)
    t.join(timeout=3.0)
    if t.is_alive():
        u32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        t.join(timeout=2.0)

    assert result_box == ["deny"], f"Expected deny on Cancel click, got {result_box}"
    return {
        "ok": True,
        "result": result_box[0],
        "collapsed_png": str(collapsed_png),
        "expanded_png": str(expanded_png),
    }


def main() -> int:
    if sys.platform != "win32":
        print("Skipped: live desktop presence verification requires Windows Session 1.")
        return 0
    pill_res = verify_pill()
    print("PILL:", pill_res)
    cur_res = verify_cursor_overlay()
    print("CURSOR:", cur_res)
    modal_res = verify_red_modal()
    print("MODAL:", modal_res)
    for png in sorted(OUT_DIR.glob("*.png")):
        with Image.open(png) as im:
            print(f"CAPTURED {png} size={im.size}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
