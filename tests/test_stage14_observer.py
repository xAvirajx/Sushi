"""Stage 14 tests for Python vision observation layer (`sushi.vision.observer`)."""

from __future__ import annotations

import io
import sys
from pathlib import Path
from typing import Any

import pytest


def _make_control(
    cid: int,
    name: str,
    *,
    control_type: str = "Button",
    automation_id: str = "",
    value: str | None = None,
    bbox: tuple[int, int, int, int] = (100, 100, 200, 130),
    runtime_id: tuple[int, ...] | None = None,
    is_password: bool = False,
    has_focus: bool = False,
) -> dict[str, Any]:
    return {
        "id": cid,
        "hwnd": 4242,
        "runtime_id": list(runtime_id if runtime_id is not None else (42, cid)),
        "name": name,
        "control_type": control_type,
        "automation_id": automation_id or f"aid_{cid}",
        "class_name": control_type,
        "value": value,
        "bbox_screen": bbox,
        "is_enabled": True,
        "is_offscreen": False,
        "is_password": is_password,
        "supported_patterns": ["Invoke"] if control_type == "Button" else ["Value"],
        "has_keyboard_focus": has_focus,
    }


def test_vision_observer_lazy_imports_without_heavy_imaging() -> None:
    # Fresh check via clean import tracking (verify_phase6 invariant: zero eager PIL/cv2/mss/torch).
    import subprocess

    probe = (
        "import sys; import sushi.vision.observer; "
        "banned = [m for m in ('PIL', 'mss', 'cv2', 'torch') if m in sys.modules]; "
        "assert not banned, f'Eager imports: {banned}'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_desktop_observer_high_res_png_and_webp_presets_with_redaction() -> None:
    from PIL import Image

    from sushi.vision.observer import ActiveWindowMeta, DesktopObserver

    w, h = 1366, 768
    bgra = bytes([40, 80, 120, 255] * (w * h))
    controls = [
        _make_control(1, "Submit", bbox=(50, 50, 140, 80)),
        _make_control(
            2,
            "Account Password",
            control_type="Edit",
            automation_id="password_box",
            value="TopSecret99!",
            bbox=(50, 100, 250, 130),
            is_password=True,
        ),
    ]
    win = ActiveWindowMeta(
        hwnd=4242,
        pid=1234,
        process_name="notepad.exe",
        title="Untitled - Notepad",
        bbox_screen=(0, 0, w, h),
        dpi_scale=1.25,
    )

    obs_png = DesktopObserver(preset="png", max_width=1366, max_height=768).observe(
        bgra_frame=(bgra, w, h),
        controls=controls,
        window_meta=win,
    )
    assert obs_png.image_format == "png"
    assert obs_png.width == 1366
    assert obs_png.height == 768
    assert obs_png.dpi_scale == pytest.approx(1.25)
    assert obs_png.window.process_name == "notepad.exe"
    assert obs_png.raw_frame.startswith(b"\x89PNG\r\n\x1a\n")
    assert obs_png.som_frame.startswith(b"\x89PNG\r\n\x1a\n")
    assert obs_png.raw_frame != obs_png.som_frame
    assert obs_png.frame_hash > 0
    assert obs_png.controls[1].value == "[REDACTED]"
    assert obs_png.controls[1].is_password is True
    assert "TopSecret99!" not in obs_png.controls_text

    # WebP quality=90 high-res preset.
    obs_webp = DesktopObserver(preset="webp", quality=90, max_width=1366, max_height=768).observe(
        bgra_frame=(bgra, w, h),
        controls=controls,
        window_meta=win,
    )
    assert obs_webp.image_format == "webp"
    assert obs_webp.raw_frame.startswith(b"RIFF")
    assert b"WEBP" in obs_webp.raw_frame[:16]
    decoded = Image.open(io.BytesIO(obs_webp.som_frame))
    assert decoded.size == (1366, 768)


def test_desktop_observer_zoom_region_and_coordinate_mapping() -> None:
    from PIL import Image

    from sushi.vision.observer import DesktopObserver

    w, h = 1920, 1080
    bgra = bytearray([15, 25, 35, 255] * (w * h))
    # Distinct pixel at (1010, 520): B=5, G=150, R=250 -> RGB (250, 150, 5).
    idx = (520 * w + 1010) * 4
    bgra[idx : idx + 4] = bytes([5, 150, 250, 255])

    controls = [
        _make_control(5, "TinyMenu", bbox=(1000, 510, 1040, 534)),
        _make_control(6, "FarAway", bbox=(10, 10, 60, 40)),
    ]

    observer = DesktopObserver(preset="png", max_width=1280, max_height=720)
    zoom = observer.zoom_region(
        980,
        500,
        100,
        60,
        include_som=True,
        bgra_frame=(bytes(bgra), w, h),
        controls=controls,
    )
    assert zoom.width == 100
    assert zoom.height == 60
    assert zoom.crop_x == 980
    assert zoom.crop_y == 500
    assert [c.id for c in zoom.controls] == [5]
    assert zoom.map_local_to_screen(30, 20) == (1010, 520)

    raw_crop = Image.open(io.BytesIO(zoom.raw_crop_bytes))
    assert raw_crop.size == (100, 60)
    assert raw_crop.getpixel((30, 20)) == (250, 150, 5)

    c5 = zoom.controls[0]
    nx = (c5.bbox_normalized[0] + c5.bbox_normalized[2]) / 2.0
    ny = (c5.bbox_normalized[1] + c5.bbox_normalized[3]) / 2.0
    sx, sy = zoom.map_normalized_to_screen(nx, ny)
    assert abs(sx - 1020) <= 1 and abs(sy - 522) <= 1


def test_diff_observations_detects_pixels_structure_focus_and_values() -> None:
    from sushi.vision.observer import ActiveWindowMeta, DesktopObserver, diff_observations

    w, h = 640, 360
    bgra_a = bytearray([30, 30, 30, 255] * (w * h))
    win = ActiveWindowMeta(
        hwnd=77,
        pid=900,
        process_name="app.exe",
        title="Editor",
        bbox_screen=(0, 0, w, h),
        dpi_scale=1.0,
    )
    ctrls_a = [
        _make_control(
            1,
            "Search",
            control_type="Edit",
            value="hel",
            has_focus=True,
            runtime_id=(77, 1),
        ),
        _make_control(2, "Cancel", bbox=(220, 100, 300, 130), runtime_id=(77, 2)),
        _make_control(
            3,
            "API Key",
            control_type="Edit",
            value="secret_key_a",
            is_password=True,
            bbox=(50, 200, 200, 230),
            runtime_id=(77, 3),
        ),
    ]

    obs = DesktopObserver(preset="png", max_width=w, max_height=h)
    prev = obs.observe(bgra_frame=(bytes(bgra_a), w, h), controls=ctrls_a, window_meta=win)

    same_diff = diff_observations(prev, prev)
    assert same_diff.frame_diff_pct == 0.0
    assert same_diff.frame_hash_changed is False
    assert same_diff.has_any_change is False
    assert same_diff.controls_added == ()
    assert same_diff.controls_removed == ()
    assert same_diff.focus_changed is False
    assert same_diff.value_changed == ()

    # Modify 10% of pixels, remove #2, add #4, move focus #1 -> #4, edit #1 value.
    bgra_b = bytearray(bgra_a)
    for px in range((w * h) // 10):
        bgra_b[px * 4 + 2] = 220

    ctrls_b = [
        _make_control(
            1,
            "Search",
            control_type="Edit",
            value="hello",
            has_focus=False,
            runtime_id=(77, 1),
        ),
        _make_control(
            2,
            "API Key",
            control_type="Edit",
            value="secret_key_b",
            is_password=True,
            bbox=(50, 200, 200, 230),
            runtime_id=(77, 3),
        ),
        _make_control(3, "Confirm", bbox=(320, 100, 410, 130), has_focus=True, runtime_id=(77, 4)),
    ]
    curr = obs.observe(bgra_frame=(bytes(bgra_b), w, h), controls=ctrls_b, window_meta=win)

    delta = diff_observations(prev, curr)
    assert delta.has_any_change is True
    assert delta.frame_hash_changed is True
    assert delta.frame_diff_pct == pytest.approx(10.0, abs=0.5)
    assert [c.name for c in delta.controls_added] == ["Confirm"]
    assert [c.name for c in delta.controls_removed] == ["Cancel"]
    assert delta.focus_changed is True
    assert delta.prev_focused_control is not None and delta.prev_focused_control.name == "Search"
    assert delta.curr_focused_control is not None and delta.curr_focused_control.name == "Confirm"
    assert len(delta.value_changed) == 1
    vc = delta.value_changed[0]
    assert vc.name == "Search"
    assert vc.old_value == "hel"
    assert vc.new_value == "hello"


def test_desktop_observer_privacy_blocks_sensitive_windows() -> None:
    from sushi.body.vision_grounding import VisionPrivacyBlockedError
    from sushi.vision.observer import ActiveWindowMeta, DesktopObserver

    w, h = 640, 360
    bgra = bytes([10, 20, 30, 255] * (w * h))
    win = ActiveWindowMeta(
        hwnd=999,
        pid=500,
        process_name="1password.exe",
        title="1Password - Personal Vault",
        bbox_screen=(0, 0, w, h),
        dpi_scale=1.0,
    )
    controls = [_make_control(1, "VaultItem", control_type="Edit", value="master-pass")]

    obs_redacted = DesktopObserver(respect_privacy=True, raise_on_sensitive=False).observe(
        bgra_frame=(bgra, w, h),
        controls=controls,
        window_meta=win,
    )
    assert obs_redacted.is_sensitive_window is True
    assert obs_redacted.privacy_redacted is True
    assert obs_redacted.raw_frame == b""
    assert obs_redacted.som_frame == b""
    assert obs_redacted.controls[0].value == "[REDACTED]"

    with pytest.raises(VisionPrivacyBlockedError):
        DesktopObserver(respect_privacy=True, raise_on_sensitive=True).observe(
            bgra_frame=(bgra, w, h),
            controls=controls,
            window_meta=win,
        )


def test_desktop_observer_python_fallback_when_rust_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SUSHI_DISABLE_RUST_NATIVE", "1")
    from sushi.vision.observer import ActiveWindowMeta, DesktopObserver, diff_observations

    w, h = 320, 200
    bgra = bytes([70, 90, 110, 255] * (w * h))
    win = ActiveWindowMeta(
        hwnd=10,
        pid=20,
        process_name="demo.exe",
        title="Demo Window",
        bbox_screen=(0, 0, w, h),
        dpi_scale=1.0,
    )
    ctrls = [_make_control(1, "Password", control_type="Edit", value="pw123", is_password=False)]

    obs = DesktopObserver(preset="png", max_width=w, max_height=h)
    snap = obs.observe(bgra_frame=(bgra, w, h), controls=ctrls, window_meta=win)
    assert snap.raw_frame.startswith(b"\x89PNG\r\n\x1a\n")
    assert snap.som_frame.startswith(b"\x89PNG\r\n\x1a\n")
    assert snap.controls[0].value == "[REDACTED]"

    zoom = obs.zoom_region(20, 30, 80, 50, bgra_frame=(bgra, w, h), controls=ctrls)
    assert zoom.width == 80 and zoom.height == 50
    assert zoom.map_local_to_screen(5, 6) == (25, 36)

    diff = diff_observations(snap, snap)
    assert diff.frame_diff_pct == 0.0


def test_desktop_observer_live_capture_smoke() -> None:
    from sushi.vision.observer import DesktopObserver

    snap = DesktopObserver(preset="png", max_width=1366, max_height=768).observe()
    assert snap.width > 0 and snap.height > 0
    assert snap.dpi_scale >= 1.0
    assert snap.frame_hash > 0
    assert snap.raw_frame.startswith(b"\x89PNG\r\n\x1a\n")
    assert Path("src/sushi/vision/observer.py").is_file()
