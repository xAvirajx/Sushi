"""Red-first TDD tests for Stage 17 Slice 1: Rust Private Mode & App Masking."""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest
from PIL import Image

from sushi import _build_parser
from sushi.core.config import load_config
from sushi.vision.observer import ActiveWindowMeta, DesktopObserver


def test_config_exclude_apps_defaults_and_env_override(tmp_path: Path) -> None:
    """SushiConfig includes default password managers plus SUSHI_EXCLUDE_APPS."""
    missing = tmp_path / "missing.env"
    cfg_default = load_config(env_file=missing, environ={})
    low_default = [a.lower() for a in cfg_default.exclude_apps]
    assert "keepass.exe" in low_default
    assert "bitwarden.exe" in low_default
    assert "1password.exe" in low_default

    cfg_custom = load_config(
        env_file=missing,
        environ={"SUSHI_EXCLUDE_APPS": "MyVault.exe, Signal.exe"},
    )
    low_custom = [a.lower() for a in cfg_custom.exclude_apps]
    assert "keepass.exe" in low_custom
    assert "myvault.exe" in low_custom
    assert "signal.exe" in low_custom

    parser = _build_parser()
    args = parser.parse_args(["start", "--exclude-app", "BankApp.exe", "--exclude-app", "Tax.exe"])
    assert args.exclude_app == ["BankApp.exe", "Tax.exe"]


def test_rust_exclusion_masking_paints_solid_mask_with_z_order_occlusion() -> None:
    """Rust screen_streamer masks excluded window rects before encoding and respects z-order."""
    import sushi_native

    ss = sushi_native.screen_streamer
    w, h = 200, 160
    # Paint frame green (B=0, G=255, R=0, A=255),
    # excluded KeePass rect (20, 20, 120, 120) red (B=0, G=0, R=255, A=255),
    # and foreground Notepad rect (80, 40, 160, 100) blue (B=255, G=0, R=0, A=255).
    bgra = bytearray(w * h * 4)
    for y in range(h):
        for x in range(w):
            idx = (y * w + x) * 4
            if 80 <= x < 160 and 40 <= y < 100:
                bgra[idx : idx + 4] = b"\xff\x00\x00\xff"  # Foreground Notepad (blue)
            elif 20 <= x < 120 and 20 <= y < 120:
                bgra[idx : idx + 4] = b"\x00\x00\xff\xff"  # Background KeePass (red)
            else:
                bgra[idx : idx + 4] = b"\x00\xff\x00\xff"  # Desktop (green)

    # Top-to-bottom z-order: Notepad (hwnd=101) is ABOVE KeePass (hwnd=102)
    privacy_windows = [
        (101, "notepad.exe", "Notes", (80, 40, 160, 100)),
        (102, "KeePass.exe", "Vault - KeePass", (20, 20, 120, 120)),
    ]
    res = ss.process_bgra_with_som(
        bytes(bgra),
        w,
        h,
        controls=[],
        image_format="png",
        exclude_apps=["KeePass.exe"],
        privacy_windows=privacy_windows,
    )
    assert res.privacy_redacted is True
    assert "KeePass.exe" in res.masked_apps

    img = Image.open(io.BytesIO(res.raw_frame_bytes)).convert("RGB")
    px = img.load()
    assert px is not None

    # 1. Zero red pixels from KeePass may survive anywhere in the image.
    for y in range(20, 120):
        for x in range(20, 120):
            if 80 <= x < 160 and 40 <= y < 100:
                # Occluded by Notepad -> must remain Notepad blue!
                assert px[x, y] == (0, 0, 255), f"Foreground Notepad pixel ({x},{y}) was masked"
            else:
                r, g, b = px[x, y]
                assert not (r > 200 and g < 50 and b < 50), f"Unmasked KeePass pixel at ({x},{y})"

    # 2. Desktop pixel outside both windows remains green.
    assert px[5, 5] == (0, 255, 0)


def test_rust_private_mode_masks_outside_window_and_blocks_foreign_uia_hwnd() -> None:
    """Single-App Private Mode masks everything outside private_app_hwnd and rejects other HWNDs."""
    import sushi_native

    ss = sushi_native.screen_streamer
    uia = sushi_native.uia_tree
    w, h = 200, 160
    bgra = bytearray(w * h * 4)
    for y in range(h):
        for x in range(w):
            idx = (y * w + x) * 4
            if 40 <= x < 140 and 30 <= y < 110:
                bgra[idx : idx + 4] = b"\xff\xff\xff\xff"  # Locked app (white)
            else:
                bgra[idx : idx + 4] = b"\x00\x00\xff\xff"  # Outside desktop/other apps (red)

    privacy_windows = [
        (555, "calc.exe", "Calculator", (40, 30, 140, 110)),
        (777, "chrome.exe", "Private Tab", (0, 0, 200, 160)),
    ]
    res = ss.process_bgra_with_som(
        bytes(bgra),
        w,
        h,
        controls=[],
        image_format="png",
        private_app_hwnd=555,
        privacy_windows=privacy_windows,
    )
    assert res.privacy_redacted is True
    assert res.masked_apps  # Tracks outside / other masked windows

    img = Image.open(io.BytesIO(res.raw_frame_bytes)).convert("RGB")
    px = img.load()
    assert px is not None
    # Inside locked window remains white
    assert px[80, 70] == (255, 255, 255)
    # Outside locked window has zero original red pixels
    for y in range(h):
        for x in range(w):
            if not (40 <= x < 140 and 30 <= y < 110):
                r, g, b = px[x, y]
                assert not (r > 200 and g < 50 and b < 50), f"Outside pixel leaked at ({x},{y})"

    # UIA Private Mode enforcement: refuse any HWND != locked private_app_hwnd
    try:
        uia.set_private_app_hwnd(555)
        with pytest.raises(PermissionError, match="PRIVATE_MODE_HWND_MISMATCH"):
            uia.extract_uia_tree(hwnd=777, timeout_ms=50)
    finally:
        uia.set_private_app_hwnd(None)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows UIA test")
def test_desktop_observer_propagates_masked_apps_and_redacted_count() -> None:
    """DesktopObserver surfaces masked_apps and redacted_password_count on DesktopObservation."""
    w, h = 160, 120
    bgra = b"\x00\xff\x00\xff" * (w * h)
    obs_service = DesktopObserver(
        image_format="png",
        exclude_apps=["KeePass.exe"],
    )
    obs = obs_service.observe(
        bgra_frame=(bgra, w, h),
        controls=[
            {
                "id": 1,
                "hwnd": 10,
                "name": "Password",
                "control_type": "Edit",
                "automation_id": "pw",
                "class_name": "Edit",
                "value": "hunter2",
                "bbox_screen": (10, 10, 80, 30),
                "is_password": True,
                "supported_patterns": ["Value"],
            }
        ],
    )
    assert obs.redacted_password_count == 1
    assert obs.privacy_redacted is True
    assert hasattr(obs, "masked_apps")


def test_transparent_overlay_does_not_unmask_excluded_app_or_leak_uia() -> None:
    """DEF-03: Transparent overlays never unmask excluded apps, and excluded UIA drops."""
    import sushi_native

    ss = sushi_native.screen_streamer
    w, h = 160, 120
    bgra = bytearray(w * h * 4)
    for y in range(h):
        for x in range(w):
            idx = (y * w + x) * 4
            if 10 <= x < 150 and 10 <= y < 110:
                bgra[idx : idx + 4] = b"\x00\x00\xff\xff"  # Chrome excluded content (red in RGB)
            else:
                bgra[idx : idx + 4] = b"\x00\xff\x00\xff"  # Desktop

    # Z-order top-to-bottom: transparent/non-opaque Wispr Flow HUD above excluded Chrome.exe
    privacy_windows = [
        (901, "Wispr Flow.exe", "Status", (60, 10, 140, 110), False),
        (902, "chrome.exe", "Inbox - Google Chrome", (10, 10, 150, 110), True),
    ]
    chrome_controls = [
        {
            "id": 1,
            "hwnd": 902,
            "name": "Chrome Address Bar",
            "control_type": "Edit",
            "automation_id": "omnibox",
            "class_name": "Chrome_OmniboxView",
            "value": "https://mail.google.com",
            "bbox_screen": (20, 20, 130, 45),
            "is_password": False,
            "supported_patterns": ["Value"],
        },
        {
            "id": 2,
            "hwnd": 903,
            "name": "Desktop Start",
            "control_type": "Button",
            "automation_id": "start",
            "class_name": "Start",
            "value": "",
            "bbox_screen": (0, 0, 8, 8),
            "is_password": False,
            "supported_patterns": ["Invoke"],
        },
    ]

    res = ss.process_bgra_with_som(
        bytes(bgra),
        w,
        h,
        controls=chrome_controls,
        image_format="png",
        exclude_apps=["chrome.exe"],
        privacy_windows=privacy_windows,
    )
    assert res.privacy_redacted is True
    assert "chrome.exe" in res.masked_apps
    # Even underneath Wispr Flow.exe overlay (x=100, y=50), Chrome stays 100% masked!
    img = Image.open(io.BytesIO(res.raw_frame_bytes)).convert("RGB")
    px = img.load()
    assert px is not None
    r, g, b = px[100, 50]
    assert not (r > 200 and g < 50 and b < 50), (
        "Transparent overlay unmasked excluded Chrome pixels"
    )
    # Excluded Chrome UIA control dropped; only non-excluded Start remains
    assert all(c.hwnd != 902 for c in res.controls)
    assert [c.name for c in res.controls] == ["Desktop Start"]


def test_excluded_foreground_app_leaks_zero_uia_controls_and_flags_redacted() -> None:
    """DEF-03: Excluded foreground app in DesktopObserver yields 0 controls & redacted=True."""
    w, h = 160, 120
    bgra = b"\x00\x00\xff\xff" * (w * h)
    obs_service = DesktopObserver(
        image_format="png",
        exclude_apps=["chrome.exe"],
    )
    obs = obs_service.observe(
        bgra_frame=(bgra, w, h),
        window_meta=ActiveWindowMeta(
            hwnd=902,
            pid=4242,
            process_name="chrome.exe",
            title="Account Settings - Google Chrome",
            bbox_screen=(0, 0, w, h),
            dpi_scale=1.0,
        ),
        controls=[
            {
                "id": 1,
                "hwnd": 902,
                "name": "Secret Token",
                "control_type": "Text",
                "automation_id": "tok",
                "class_name": "",
                "value": "secret-val",
                "bbox_screen": (10, 10, 80, 30),
                "is_password": False,
                "supported_patterns": [],
            }
        ],
    )
    assert obs.privacy_redacted is True
    assert obs.controls == ()
    assert "chrome.exe" in obs.masked_apps or obs.controls_text == ""

