"""TDD tests for Pass B (AUD-03): Sushi Pill native UIA Accessibility & keyboard navigation."""

from __future__ import annotations

import sys
import threading
import time

import pytest

from sushi.presence import pill as pill_mod
from sushi.presence.pill import PresencePill, PresenceState


def test_pill_exposes_uia_constants_and_single_source_chip_specs() -> None:
    """_Win32PillBackend exposes WM_GETOBJECT/CMD_PILL_TYPE and builds chip specs from rects."""
    assert getattr(pill_mod, "WM_GETOBJECT", None) == 0x003D
    assert getattr(pill_mod, "CMD_PILL_TYPE", None) == 1008
    assert getattr(pill_mod, "UIA_ROOT_OBJECT_ID", None) == -25

    backend = pill_mod._Win32PillBackend()
    hwnd = 424242
    backend.set_on_focus_toggle(lambda: None)
    backend.set_on_undo(lambda: None)
    backend.set_on_mode_cycle(lambda: None)
    backend.set_on_private_toggle(lambda: None)
    backend.set_on_stop(lambda: None)
    backend._on_click = lambda: None
    backend._focus_rects[hwnd] = (10, 5, 60, 31)
    backend._undo_rects[hwnd] = (65, 5, 113, 31)
    backend._ask_rects[hwnd] = (118, 5, 162, 31)
    backend._mode_rects[hwnd] = (167, 5, 255, 31)
    backend._private_rects[hwnd] = (260, 5, 320, 31)
    backend._stop_rects[hwnd] = (325, 5, 375, 31)
    backend.set_execution_mode_display("guide")
    backend.set_private_mode_display(True)
    backend.set_focus_guard_display(True)

    specs = backend._build_uia_chip_specs(hwnd)  # type: ignore[attr-defined]
    by_id = {s.chip_id: s for s in specs}
    assert set(by_id) >= {"focus", "undo", "type", "mode", "private", "stop"}
    assert [s.chip_id for s in specs] == ["focus", "undo", "type", "mode", "private", "stop"]

    assert by_id["mode"].automation_id == "sushi.pill.mode"
    assert by_id["mode"].name == "Mode"
    assert "Guide" in by_id["mode"].help_text
    assert by_id["mode"].command_id == pill_mod.CMD_PILL_MODE
    assert by_id["mode"].is_toggle is False

    assert by_id["private"].automation_id == "sushi.pill.private"
    assert by_id["private"].is_toggle is True
    assert by_id["private"].toggle_state is True
    assert "On" in by_id["private"].help_text

    assert by_id["focus"].is_toggle is True
    assert by_id["focus"].toggle_state is True
    assert "Quiet" in by_id["focus"].help_text

    assert by_id["stop"].rect_client == (325, 5, 375, 31)
    assert by_id["stop"].command_id == pill_mod.CMD_PILL_STOP
    assert by_id["type"].command_id == 1008


@pytest.mark.skipif(sys.platform != "win32", reason="Live Win32 UIA test requires Windows")
def test_live_sushi_pill_uia_tree_invoke_wda_and_noactivate() -> None:
    """Live Win32 Sushi Pill exposes >=5 named Button nodes via UIA with WDA=0x11 and NOACTIVATE."""
    import ctypes

    import sushi_native

    stop_ev = threading.Event()
    private_toggled: list[bool] = []
    mode_changes: list[str] = []
    undo_calls: list[int] = []
    focus_toggles: list[bool] = []

    pill = PresencePill(
        headless=False,
        on_stop=stop_ev.set,
        on_mode_change=mode_changes.append,
        on_private_toggle=private_toggled.append,
        on_undo=lambda: undo_calls.append(1),
        on_focus_toggle=focus_toggles.append,
    )
    baseline_hosts = sushi_native.pill_uia.active_provider_count()
    try:
        pill.show_state(PresenceState.IDLE, "Ready", urgent=True)
        # Wait briefly for UI thread to process WM_APP_PILL_RENDER and sync chips
        deadline = time.monotonic() + 2.0
        hwnd = 0
        while time.monotonic() < deadline:
            hwnd = pill._hwnd or 0
            if hwnd and pill._backend._mode_rects.get(hwnd):  # type: ignore[attr-defined]
                break
            time.sleep(0.02)
        assert hwnd > 0

        # Capture exclusion & extended styles preserved
        assert sushi_native.pill_uia.get_window_display_affinity(hwnd) == 0x00000011
        ex_style = int(ctypes.windll.user32.GetWindowLongPtrW(hwnd, pill_mod.GWL_EXSTYLE))
        assert ex_style & pill_mod.WS_EX_TOPMOST
        assert ex_style & pill_mod.WS_EX_LAYERED
        assert ex_style & pill_mod.WS_EX_TOOLWINDOW
        assert ex_style & pill_mod.WS_EX_NOACTIVATE

        # Extract live UIA tree using sushi_native.uia_tree
        snap = sushi_native.uia_tree.extract_uia_tree(hwnd, 500, 100, 6)
        assert snap.window_title == "Sushi Pill"
        buttons = [c for c in snap.controls if c.control_type == "Button"]
        names = [b.name for b in buttons]
        for expected in ("Mode", "Private", "Undo", "Focus", "Stop"):
            assert expected in names, f"Missing UIA Button '{expected}' in {names}"

        # Every chip lies inside Pill window rect with non-zero area and Invoke pattern
        pill_info = sushi_native.uia_tree.get_active_window_info(hwnd)
        pl, pt, pr, pb = pill_info.bbox_screen
        for btn in buttons:
            bl, bt, br, bb = btn.bbox_screen
            assert br > bl and bb > bt
            assert bl >= pl and br <= pr and bt >= pt and bb <= pb
            assert btn.automation_id.startswith("sushi.pill.")
            assert "Invoke" in btn.supported_patterns

        # Verify Toggle pattern only on Private/Focus and invoke Stop triggers callback
        by_name = {b.name: b for b in buttons}
        assert "Toggle" in by_name["Private"].supported_patterns
        assert "Toggle" in by_name["Focus"].supported_patterns
        assert "Toggle" not in by_name["Stop"].supported_patterns
        assert "Toggle" not in by_name["Undo"].supported_patterns

        # Invoke Stop via real Windows UIA InvokePattern
        stop_ctrl = by_name["Stop"]
        inv_res = sushi_native.uia_actions.uia_invoke(
            runtime_id=list(stop_ctrl.runtime_id), hwnd=hwnd, timeout_ms=500
        )
        assert inv_res.ok, f"uia_invoke failed: {inv_res}"
        assert stop_ev.wait(timeout=2.0), "Invoking UIA Stop button did not trigger on_stop"

        # Repeated queries keep WDA intact and NOACTIVATE set
        for _ in range(5):
            _ = sushi_native.uia_tree.extract_uia_tree(hwnd, 500, 100, 6)
        assert sushi_native.pill_uia.get_window_display_affinity(hwnd) == 0x00000011
        ex_after = int(ctypes.windll.user32.GetWindowLongPtrW(hwnd, pill_mod.GWL_EXSTYLE))
        assert ex_after & pill_mod.WS_EX_NOACTIVATE
    finally:
        pill.close()

    assert sushi_native.pill_uia.active_provider_count() == baseline_hosts


def test_pill_focus_hotkey_config_and_keyboard_navigation_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ctrl+Alt+Shift+P activates chip kbd nav, Tab/Arrows cycle, Enter invokes, Esc restores fg."""
    from types import SimpleNamespace

    from sushi.core.config import ConfigError, SushiConfig, load_config
    from tests.test_presence_gate5_hardening import _make_pill_windll_mock, _Win32SpyFn

    # 1. Config default + env override + empty validation
    monkeypatch.delenv("SUSHI_PILL_FOCUS_HOTKEY", raising=False)
    cfg_default = load_config(env_file=None)
    assert cfg_default.pill_focus_hotkey == "ctrl+alt+shift+p"

    monkeypatch.setenv("SUSHI_PILL_FOCUS_HOTKEY", "ctrl+alt+shift+f")
    cfg_override = load_config(env_file=None)
    assert cfg_override.pill_focus_hotkey == "ctrl+alt+shift+f"

    with pytest.raises(ConfigError, match="SUSHI_PILL_FOCUS_HOTKEY"):
        SushiConfig(pill_focus_hotkey="   ").validate()

    # 2. Keyboard navigation through _Win32PillBackend._wndproc
    windll, st = _make_pill_windll_mock()
    prev_fg = 0xCAFE
    fg_history: list[int] = [prev_fg]
    focus_calls: list[int] = []
    shift_down = [False]
    registered_hotkeys: list[tuple[int, int, int, int]] = []
    unregistered_hotkeys: list[tuple[int, int]] = []

    windll.user32.GetForegroundWindow = _Win32SpyFn(
        "GetForegroundWindow", lambda _a: fg_history[-1]
    )
    windll.user32.SetForegroundWindow = _Win32SpyFn(
        "SetForegroundWindow", lambda a: (fg_history.append(int(a[0])), 1)[1]
    )
    windll.user32.SetFocus = _Win32SpyFn(
        "SetFocus", lambda a: (focus_calls.append(int(a[0])), 0)[1]
    )
    windll.user32.RegisterHotKey = _Win32SpyFn(
        "RegisterHotKey",
        lambda a: (registered_hotkeys.append((int(a[0]), int(a[1]), int(a[2]), int(a[3]))), 1)[1],
    )
    windll.user32.UnregisterHotKey = _Win32SpyFn(
        "UnregisterHotKey",
        lambda a: (unregistered_hotkeys.append((int(a[0]), int(a[1]))), 1)[1],
    )
    windll.user32.GetKeyState = _Win32SpyFn(
        "GetKeyState", lambda a: 0x8000 if (int(a[0]) == 0x10 and shift_down[0]) else 0
    )

    events: list[str] = []
    with monkeypatch.context() as mp:
        mp.setattr(pill_mod, "_IS_WIN", True)
        mp.setattr(pill_mod.ctypes, "windll", windll, raising=False)
        backend = pill_mod._Win32PillBackend()
        backend.set_focus_hotkey("ctrl+alt+shift+p")
        backend.set_on_focus_toggle(lambda: events.append("focus"))
        backend.set_on_undo(lambda: events.append("undo"))
        backend.set_on_mode_cycle(lambda: events.append("mode"))
        backend.set_on_private_toggle(lambda: events.append("private"))
        backend.set_on_stop(lambda: events.append("stop"))
        fake_uia = SimpleNamespace(
            PillChipSpec=pill_mod._load_native_pill_uia().PillChipSpec,
            register_pill=lambda _h, _n: True,
            sync_chips=lambda _h, _c, _v: True,
            handle_wm_getobject=lambda _h, _w, _l: None,
            set_focused_chip=lambda _h, cid: (events.append(f"uia_focus:{cid}"), True)[1],
            unregister_pill=lambda _h: True,
        )
        backend._pill_uia = fake_uia

        hwnd = backend.create_pill_window(
            pill_mod.PILL_EX_STYLE_IDLE,
            260,
            36,
            lambda _t: None,
            lambda: events.append("type"),
            lambda: None,
            lambda: None,
            "ctrl+alt+s",
        )
        expected_mods = pill_mod.MOD_CONTROL | pill_mod.MOD_ALT | pill_mod.MOD_SHIFT
        assert (hwnd, backend._FOCUS_HOTKEY_ID, expected_mods, ord("P")) in registered_hotkeys

        # Idle state stays NOACTIVATE
        backend.render_pill(hwnd, PresenceState.IDLE, "Ready", False, 1.0)
        unfocused_px = bytes(st["dib_pixels"])
        assert st["ex_style"] & pill_mod.WS_EX_NOACTIVATE

        wndproc = st["wndproc"]
        assert wndproc is not None

        # Hotkey activates kbd nav on first chip ("focus"), clearing NOACTIVATE & drawing ring
        assert wndproc(hwnd, pill_mod.WM_HOTKEY, backend._FOCUS_HOTKEY_ID, 0) == 0
        focused_px = bytes(st["dib_pixels"])
        assert focused_px != unfocused_px
        assert (st["ex_style"] & pill_mod.WS_EX_NOACTIVATE) == 0
        assert backend._focused_chip_id[hwnd] == "focus"
        assert hwnd in focus_calls
        assert "uia_focus:focus" in events

        # Tab -> "undo", Right -> "type", Shift+Tab -> "undo"
        assert wndproc(hwnd, pill_mod.WM_KEYDOWN, pill_mod.VK_TAB, 0) == 0
        assert backend._focused_chip_id[hwnd] == "undo"
        assert wndproc(hwnd, pill_mod.WM_KEYDOWN, pill_mod.VK_RIGHT, 0) == 0
        assert backend._focused_chip_id[hwnd] == "type"
        shift_down[0] = True
        assert wndproc(hwnd, pill_mod.WM_KEYDOWN, pill_mod.VK_TAB, 0) == 0
        shift_down[0] = False
        assert backend._focused_chip_id[hwnd] == "undo"

        # Enter invokes focused chip ("undo")
        assert wndproc(hwnd, pill_mod.WM_KEYDOWN, pill_mod.VK_RETURN, 0) == 0
        assert "undo" in events

        # Left wraps back to "focus", Space invokes toggle
        assert wndproc(hwnd, pill_mod.WM_KEYDOWN, pill_mod.VK_LEFT, 0) == 0
        assert backend._focused_chip_id[hwnd] == "focus"
        assert wndproc(hwnd, pill_mod.WM_KEYDOWN, pill_mod.VK_SPACE, 0) == 0
        assert "focus" in events

        # Esc exits kbd nav, restores NOACTIVATE, clears UIA focus, returns fg to prior HWND
        assert wndproc(hwnd, pill_mod.WM_KEYDOWN, pill_mod.VK_ESCAPE, 0) == 0
        assert st["ex_style"] & pill_mod.WS_EX_NOACTIVATE
        assert backend._focused_chip_id.get(hwnd) is None
        assert fg_history[-1] == prev_fg
        assert events[-1] == "uia_focus:None"

        backend.destroy_pill_window(hwnd)
        assert (hwnd, backend._FOCUS_HOTKEY_ID) in unregistered_hotkeys

