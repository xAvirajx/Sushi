"""Red-first TDD tests for Phase 6A #9: Focus, Call & Presentation Guard."""

from __future__ import annotations

import asyncio
import ctypes
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sushi.core.config import SushiConfig

_FakeDiskUsage = namedtuple("_FakeDiskUsage", ["total", "used", "free"])


def _make_config(**overrides: object) -> SushiConfig:
    defaults: dict[str, object] = {
        "gemini_api_key": "test-gemini-key",
        "groq_api_key": "test-groq-key",
        "app_secret": "test-app-secret-xyz",
        "ntfy_server": "https://ntfy.example.com",
        "ntfy_topic": "",
        "disk_low_mb": 1024,
        "clipboard_watch_enabled": True,
    }
    defaults.update(overrides)
    return SushiConfig(**defaults)  # type: ignore[arg-type]


def test_quns_constants_and_notification_state_detection() -> None:
    """FocusGuard maps Windows SDK QUNS_* values accurately and fails open on errors."""
    from sushi.body.focus_guard import (
        QUNS_ACCEPTS_NOTIFICATIONS,
        QUNS_APP,
        QUNS_BUSY,
        QUNS_NOT_PRESENT,
        QUNS_PRESENTATION_MODE,
        QUNS_QUIET_TIME,
        QUNS_RUNNING_D3D_FULL_SCREEN,
        FocusGuard,
        FocusGuardProtocol,
        FocusReason,
        query_user_notification_state,
    )

    assert QUNS_NOT_PRESENT == 1
    assert QUNS_BUSY == 2
    assert QUNS_RUNNING_D3D_FULL_SCREEN == 3
    assert QUNS_PRESENTATION_MODE == 4
    assert QUNS_ACCEPTS_NOTIFICATIONS == 5
    assert QUNS_QUIET_TIME == 6
    assert QUNS_APP == 7

    state_box = [QUNS_ACCEPTS_NOTIFICATIONS]
    guard = FocusGuard(
        notification_state_fn=lambda: state_box[0],
        window_list_fn=lambda: [(1, "Visual Studio Code"), (2, "Program Manager")],
        process_names_fn=lambda: ["Code.exe", "explorer.exe"],
        media_active_fn=lambda: (False, None),
    )
    assert isinstance(guard, FocusGuardProtocol)

    assert guard.is_quiet is False
    assert guard.reason is None
    assert guard.should_suppress_popups() is False
    assert guard.should_suppress_tts() is False
    assert guard.should_suppress_overlays() is False

    for quns_val, expected_reason in (
        (QUNS_BUSY, FocusReason.FULLSCREEN),
        (QUNS_RUNNING_D3D_FULL_SCREEN, FocusReason.FULLSCREEN),
        (QUNS_PRESENTATION_MODE, FocusReason.PRESENTATION),
        (QUNS_QUIET_TIME, FocusReason.QUIET_TIME),
    ):
        state_box[0] = quns_val
        snap = guard.refresh()
        assert snap.is_quiet is True
        assert snap.reason == expected_reason
        assert guard.is_quiet is True
        assert guard.reason == expected_reason
        assert guard.should_suppress_popups() is True
        assert guard.should_suppress_tts() is True
        assert guard.should_suppress_overlays() is True

    for non_quiet_quns in (QUNS_NOT_PRESENT, QUNS_ACCEPTS_NOTIFICATIONS, QUNS_APP):
        state_box[0] = non_quiet_quns
        assert guard.is_quiet is False
        assert guard.reason is None

    # Verify ctypes SHQueryUserNotificationState wrapper handles S_OK and non-zero HRESULT
    class _FnWrapper:
        def __init__(self, hr: int, val: int) -> None:
            self.argtypes: Any = None
            self.restype: Any = None
            self._hr = hr
            self._val = val

        def __call__(self, ptr: Any) -> int:
            assert self.argtypes is not None
            assert self.restype is ctypes.c_long
            if self._hr == 0:
                ptr._obj.value = self._val
            return self._hr

    assert (
        query_user_notification_state(
            shell32=SimpleNamespace(
                SHQueryUserNotificationState=_FnWrapper(0, QUNS_RUNNING_D3D_FULL_SCREEN)
            ),
            is_windows=True,
        )
        == QUNS_RUNNING_D3D_FULL_SCREEN
    )
    assert (
        query_user_notification_state(
            shell32=SimpleNamespace(SHQueryUserNotificationState=_FnWrapper(-2147467259, 0)),
            is_windows=True,
        )
        == QUNS_ACCEPTS_NOTIFICATIONS
    )
    assert query_user_notification_state(is_windows=False) == QUNS_ACCEPTS_NOTIFICATIONS


def test_active_call_mic_camera_and_window_process_detection() -> None:
    """FocusGuard detects Zoom, Teams, Google Meet, Discord voice, OBS, and media devices."""
    from sushi.body.focus_guard import QUNS_ACCEPTS_NOTIFICATIONS, FocusGuard, FocusReason

    windows_box: list[list[tuple[int, str]]] = [[]]
    procs_box: list[list[str]] = [[]]
    media_box: list[tuple[bool, str | None]] = [(False, None)]

    guard = FocusGuard(
        notification_state_fn=lambda: QUNS_ACCEPTS_NOTIFICATIONS,
        window_list_fn=lambda: windows_box[0],
        process_names_fn=lambda: procs_box[0],
        media_active_fn=lambda: media_box[0],
    )

    # Normal apps & idle Teams tabs do NOT trigger active call
    windows_box[0] = [
        (10, "Notepad"),
        (11, "Google Chrome - Python Documentation"),
        (12, "Chat | Microsoft Teams"),
        (13, "Microsoft Teams"),
    ]
    procs_box[0] = ["notepad.exe", "chrome.exe", "Discord.exe"]
    assert guard.is_quiet is False

    # Call window titles trigger ACTIVE_CALL
    for call_title in (
        "Zoom Meeting",
        "Weekly Architecture Sync | Microsoft Teams",
        "Meet - abc-defg-hij",
        "Discord | Voice Connected",
        "OBS 30.1.2 - Profile: Recording",
    ):
        windows_box[0] = [(20, call_title)]
        snap = guard.refresh()
        assert snap.is_quiet is True, f"Expected quiet for window title: {call_title}"
        assert snap.reason == FocusReason.ACTIVE_CALL
        assert snap.active_call_match is not None

    windows_box[0] = []
    assert guard.is_quiet is False

    # Active meeting/recording processes (Zoom CptHost, OBS) trigger ACTIVE_CALL
    for proc_name in ("CptHost.exe", "obs64.exe"):
        procs_box[0] = ["explorer.exe", proc_name]
        snap = guard.refresh()
        assert snap.is_quiet is True
        assert snap.reason == FocusReason.ACTIVE_CALL

    procs_box[0] = ["explorer.exe"]
    assert guard.is_quiet is False

    # Active webcam / non-Sushi microphone triggers ACTIVE_CALL
    media_box[0] = (True, "webcam:teams.exe")
    snap = guard.refresh()
    assert snap.is_quiet is True
    assert snap.reason == FocusReason.ACTIVE_CALL
    assert "webcam" in snap.detail


def test_manual_override_urgent_bypass_and_notification_queue() -> None:
    """Manual override toggles quiet state, urgent bypasses, and queue drains when quiet ends."""
    from sushi.body.focus_guard import (
        QUNS_ACCEPTS_NOTIFICATIONS,
        QUNS_RUNNING_D3D_FULL_SCREEN,
        FocusGuard,
        FocusReason,
        get_focus_guard,
        reset_focus_guard,
        set_focus_guard,
    )

    state_box = [QUNS_ACCEPTS_NOTIFICATIONS]
    clock_box = [100.0]
    guard = FocusGuard(
        notification_state_fn=lambda: state_box[0],
        window_list_fn=lambda: [],
        process_names_fn=lambda: [],
        media_active_fn=lambda: (False, None),
        clock=lambda: clock_box[0],
        max_queue_size=3,
    )

    # Manual quiet ON
    snap = guard.set_manual_override(True)
    assert snap.is_quiet is True
    assert snap.reason == FocusReason.MANUAL
    assert guard.should_suppress_popups() is True
    assert guard.should_suppress_tts() is True
    assert guard.should_suppress_overlays() is True

    # Urgent bypasses all suppressions
    assert guard.should_suppress_popups(urgent=True) is False
    assert guard.should_suppress_tts(urgent=True) is False
    assert guard.should_suppress_overlays(urgent=True) is False

    # Queue bounds to max_queue_size (FIFO drop oldest) and refuses drain while quiet
    for idx in range(4):
        clock_box[0] += 1.0
        cat = "tray_alert" if idx % 2 == 0 else "proactive_disk_warning"
        guard.enqueue_notification(f"Title {idx}", f"Body {idx}", category=cat)

    assert guard.queued_count == 3
    assert guard.drain_queued_notifications() == []

    # Manual override OFF overrides even fullscreen
    state_box[0] = QUNS_RUNNING_D3D_FULL_SCREEN
    snap_bypass = guard.set_manual_override(False)
    assert snap_bypass.is_quiet is False
    assert snap_bypass.reason is None

    # Selective category drain
    tray_items = guard.drain_queued_notifications(category="tray_alert")
    assert [n.title for n in tray_items] == ["Title 2"]
    remaining = guard.drain_queued_notifications()
    assert [n.title for n in remaining] == ["Title 1", "Title 3"]
    assert guard.queued_count == 0

    # Clear manual override restores automatic fullscreen detection
    snap_auto = guard.clear_manual_override()
    assert snap_auto.is_quiet is True
    assert snap_auto.reason == FocusReason.FULLSCREEN

    # Toggle while auto-quiet -> forces allow (False); toggle again -> back to auto
    guard.toggle_manual_override()
    assert guard.is_quiet is False
    guard.toggle_manual_override()
    assert guard.is_quiet is True

    # Singleton helpers
    set_focus_guard(guard)
    assert get_focus_guard() is guard
    reset_focus_guard()
    assert get_focus_guard() is not guard


async def test_tts_engine_respects_focus_guard_and_urgent_override(tmp_path: Path) -> None:
    """LocalTtsEngine suppresses non-urgent TTS during FocusGuard quiet mode."""
    from sushi.body.focus_guard import QUNS_ACCEPTS_NOTIFICATIONS, FocusGuard
    from sushi.voice.tts_engine import LocalTtsEngine, PcmChunk

    guard = FocusGuard(
        notification_state_fn=lambda: QUNS_ACCEPTS_NOTIFICATIONS,
        window_list_fn=lambda: [],
        process_names_fn=lambda: [],
        media_active_fn=lambda: (False, None),
    )
    spoken: list[str] = []

    async def _fake_stream(text: str, cancel_ev: asyncio.Event) -> Any:
        del cancel_ev
        spoken.append(text)
        yield PcmChunk(pcm_int16=b"\x01\x00" * 160, sample_rate=16_000)

    tts = LocalTtsEngine(
        config=SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config"),
        stream_fn=_fake_stream,
        focus_guard=guard,
    )

    guard.set_manual_override(True)
    await tts.speak("Non urgent reply")
    await tts.enqueue_speak("Queued non urgent reply")
    await asyncio.sleep(0.02)
    assert spoken == []

    # Urgent TTS bypasses FocusGuard
    await tts.speak("Urgent safety alert", urgent=True)
    assert spoken == ["Urgent safety alert"]

    await tts.enqueue_speak("Urgent queued alert", urgent=True)
    await asyncio.sleep(0.05)
    assert spoken == ["Urgent safety alert", "Urgent queued alert"]

    # Clearing manual override resumes normal TTS
    guard.clear_manual_override()
    await tts.speak("Normal reply after focus")
    assert spoken[-1] == "Normal reply after focus"
    await tts.unload()


async def test_proactive_monitor_suppresses_and_queues_during_focus_guard(tmp_path: Path) -> None:
    """ProactiveMonitor suppresses clipboard/disk nudges during FocusGuard and queues alerts."""
    from sushi.body.focus_guard import QUNS_ACCEPTS_NOTIFICATIONS, FocusGuard
    from sushi.body.proactive_monitor import ProactiveMonitor

    guard = FocusGuard(
        notification_state_fn=lambda: QUNS_ACCEPTS_NOTIFICATIONS,
        window_list_fn=lambda: [],
        process_names_fn=lambda: [],
        media_active_fn=lambda: (False, None),
    )
    alerts: list[tuple[str, str]] = []
    pwa_events: list[dict[str, Any]] = []
    clip_reads = [0]

    def _read_clip() -> str:
        clip_reads[0] += 1
        return "Traceback (most recent call last):\nRuntimeError: boom"

    async def _alert(title: str, msg: str) -> None:
        alerts.append((title, msg))

    async def _pwa_emit(ev: dict[str, Any]) -> None:
        pwa_events.append(ev)

    mon = ProactiveMonitor(
        _make_config(),
        watch_path=tmp_path,
        disk_low_mb=1024,
        disk_usage_fn=lambda _p: _FakeDiskUsage(
            total=100 * 1024**3,
            used=99 * 1024**3,
            free=500 * 1024**2,
        ),
        clipboard_reader_fn=_read_clip,
        alert_fn=_alert,
        pwa_emit_fn=_pwa_emit,
        focus_guard=guard,
    )

    guard.set_manual_override(True)
    # Clipboard polling is suppressed without touching clipboard
    assert await mon.check_clipboard_once() is None
    assert clip_reads[0] == 0
    assert pwa_events == []

    # Disk warning is suppressed and queued instead of firing immediately
    status = await mon.check_disk_space()
    assert status.low_space is True
    assert status.alerted is False
    assert alerts == []
    assert pwa_events == []
    assert guard.queued_count == 1

    # Proactive nudge helper also queues while quiet
    delivered = await mon.emit_proactive_nudge("Reminder", "Stand up and stretch")
    assert delivered is False
    assert guard.queued_count == 2

    # End quiet mode -> flush delivers queued notifications
    guard.clear_manual_override()
    flushed = await mon.flush_queued_notifications()
    assert flushed == 2
    assert len(alerts) == 2
    assert len(pwa_events) == 2
    assert guard.queued_count == 0


def test_tray_controller_focus_guard_menu_toggle_and_balloon_suppression() -> None:
    """TrayController exposes FocusGuard menu/status, toggles override, and suppresses balloons."""
    from sushi.body.focus_guard import QUNS_ACCEPTS_NOTIFICATIONS, FocusGuard
    from sushi.presence.tray import DEFAULT_TRAY_MENU, PresenceState, TrayController

    actions = [item.action for item in DEFAULT_TRAY_MENU]
    assert "toggle_focus_guard" in actions

    guard = FocusGuard(
        notification_state_fn=lambda: QUNS_ACCEPTS_NOTIFICATIONS,
        window_list_fn=lambda: [],
        process_names_fn=lambda: [],
        media_active_fn=lambda: (False, None),
    )
    balloons: list[tuple[str, str]] = []
    updates: list[tuple[PresenceState, str]] = []
    on_actions: list[str] = []

    class _SpyTrayBackend:
        def __init__(self) -> None:
            self.on_cmd: Any = None
            self.on_taskbar: Any = None
            self.created_menus: list[Any] = []

        def create_tray_icon(
            self,
            tooltip: str,
            state: PresenceState,
            menu_items: Any,
            on_command: Any,
            on_taskbar_created: Any,
            on_click: Any,
        ) -> int:
            del tooltip, state, on_click
            self.created_menus.append(list(menu_items))
            self.on_cmd = on_command
            self.on_taskbar = on_taskbar_created
            return 77

        def update_tray_icon(self, handle: int, state: PresenceState, tooltip: str) -> None:
            del handle
            updates.append((state, tooltip))

        def show_balloon(self, handle: int, title: str, message: str) -> None:
            del handle
            balloons.append((title, message))

        def pump_messages(self, handle: int, stop_event: Any) -> None:
            del handle
            stop_event.wait(timeout=2.0)

        def delete_tray_icon(self, handle: int) -> None:
            del handle

    backend = _SpyTrayBackend()
    tray = TrayController(
        backend=backend,
        on_action=lambda act: on_actions.append(act),
        focus_guard=guard,
    )
    tray.start()
    try:
        assert tray.focus_guard is guard
        assert tray.focus_status()["is_quiet"] is False

        # Toggle FocusGuard via tray menu action
        backend.on_cmd("toggle_focus_guard")
        assert guard.is_quiet is True
        assert tray.focus_status()["is_quiet"] is True
        assert tray.focus_status()["reason"] == "manual"
        assert any("Quiet" in tip for _, tip in updates)
        fg_item = next(m for m in tray.effective_menu_items() if m.action == "toggle_focus_guard")
        assert "On" in fg_item.label or "Quiet" in fg_item.label

        # TaskbarCreated recovery passes effective_menu_items() with live FocusGuard state
        assert backend.on_taskbar is not None
        backend.on_taskbar()
        recovered_fg = next(
            m for m in backend.created_menus[-1] if m.action == "toggle_focus_guard"
        )
        assert recovered_fg.label == fg_item.label

        # Non-urgent balloon is suppressed and queued
        tray.show_alert("Build Done", "Tests passed")
        assert balloons == []
        assert guard.queued_count == 1

        # Urgent balloon and pairing code bypass suppression
        tray.show_alert("Critical Error", "Watchdog triggered", urgent=True)
        assert ("Critical Error", "Watchdog triggered") in balloons

        # Toggle off -> flush delivers queued non-urgent balloon
        backend.on_cmd("toggle_focus_guard")
        assert guard.is_quiet is False
        flushed = tray.flush_queued_alerts()
        assert flushed == 1
        assert ("Build Done", "Tests passed") in balloons
    finally:
        tray.stop()
