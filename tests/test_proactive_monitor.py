"""Red-first TDD tests for Phase 6 Slice 4: Proactive Disk & Clipboard Monitor."""

from __future__ import annotations

from collections import namedtuple
from pathlib import Path
from typing import Any

from sushi.body.proactive_monitor import ProactiveMonitor
from sushi.core.config import SushiConfig

_FakeDiskUsage = namedtuple("_FakeDiskUsage", ["total", "used", "free"])


def _make_config(**overrides: object) -> SushiConfig:
    defaults: dict[str, object] = {
        "gemini_api_key": "test-gemini-key",
        "groq_api_key": "test-groq-key",
        "app_secret": "super-secret-app-token-xyz",
        "ntfy_server": "https://ntfy.example.com",
        "ntfy_topic": "",
        "disk_low_mb": 1024,
        "clipboard_watch_enabled": False,
    }
    defaults.update(overrides)
    return SushiConfig(**defaults)  # type: ignore[arg-type]


async def test_proactive_disk_monitor_alerts_and_dedups_within_cooldown(tmp_path: Path) -> None:
    """Disk monitor alerts when below MB or % threshold and deduplicates until cooldown/recovery."""
    now_box = [1000.0]
    alerts: list[tuple[str, str]] = []
    pwa_events: list[dict[str, Any]] = []
    free_bytes_box = [500 * 1024 * 1024]  # 500 MB (< 1024 MB threshold)
    total_bytes = 100 * 1024 * 1024 * 1024  # 100 GB

    def _disk_usage(_path: str | Path) -> Any:
        free = free_bytes_box[0]
        return _FakeDiskUsage(total=total_bytes, used=total_bytes - free, free=free)

    async def _alert(title: str, message: str) -> None:
        alerts.append((title, message))

    async def _pwa_emit(event: dict[str, Any]) -> None:
        pwa_events.append(event)

    cfg = _make_config(disk_low_mb=1024)
    mon = ProactiveMonitor(
        cfg,
        watch_path=tmp_path,
        disk_low_pct=5.0,
        disk_cooldown_s=3600.0,
        disk_usage_fn=_disk_usage,
        alert_fn=_alert,
        pwa_emit_fn=_pwa_emit,
        clock=lambda: now_box[0],
    )

    # 1) First low-disk reading -> alert + PWA notification
    s1 = await mon.check_disk_space()
    assert s1.low_space is True
    assert s1.alerted is True
    assert len(alerts) == 1
    assert pwa_events[-1]["type"] == "proactive_disk_warning"

    # 2) Repeated poll 60s later -> deduplicated by 3600s cooldown
    now_box[0] += 60.0
    s2 = await mon.check_disk_space()
    assert s2.low_space is True
    assert s2.alerted is False
    assert len(alerts) == 1

    # 3) Cooldown expires -> alerts again
    now_box[0] += 3600.0
    s3 = await mon.check_disk_space()
    assert s3.alerted is True
    assert len(alerts) == 2

    # 4) Recovers above threshold (10 GB / 10%), then drops below % threshold (3 GB < 5%)
    free_bytes_box[0] = 10 * 1024 * 1024 * 1024
    s4 = await mon.check_disk_space()
    assert s4.low_space is False
    now_box[0] += 10.0
    free_bytes_box[0] = 3 * 1024 * 1024 * 1024  # > 1024 MB, but 3% < 5%
    s5 = await mon.check_disk_space()
    assert s5.low_space is True
    assert s5.alerted is True
    assert len(alerts) == 3


async def test_clipboard_watcher_opt_in_only_bounded_redacted_and_ignores_prose() -> None:
    """Clipboard watcher defaults off, skips normal prose, caps size, and redacts secrets."""
    cfg_off = _make_config(clipboard_watch_enabled=False)
    mon_off = ProactiveMonitor(
        cfg_off,
        clipboard_reader_fn=lambda: "Traceback (most recent call last):",
    )
    assert await mon_off.check_clipboard_once() is None

    await mon_off.start()
    assert mon_off.is_running is False
    await mon_off.stop()

    clipboard_box = ["Just normal shopping list text\nEggs\nMilk"]
    pwa_events: list[dict[str, Any]] = []

    async def _pwa_emit(event: dict[str, Any]) -> None:
        pwa_events.append(event)

    cfg_on = _make_config(
        clipboard_watch_enabled=True,
        gemini_api_key="AIzaSySecretKey1234567890",
    )
    mon_on = ProactiveMonitor(
        cfg_on,
        max_clipboard_chars=512,
        clipboard_reader_fn=lambda: clipboard_box[0],
        pwa_emit_fn=_pwa_emit,
    )

    # Normal text MUST NOT trigger
    assert await mon_on.check_clipboard_once() is None
    assert pwa_events == []

    # Oversized traceback with embedded secrets MUST be capped + redacted
    secret_trace = (
        "Traceback (most recent call last):\n"
        '  File "app.py", line 42, in run\n'
        "    connect(Authorization='Bearer super_secret_token_999', "
        "key='AIzaSySecretKey1234567890')\n"
        "RuntimeError: auth failed\n"
        + ("X" * 2000)
    )
    clipboard_box[0] = secret_trace
    evt = await mon_on.check_clipboard_once()
    assert evt is not None
    assert evt.language == "python"
    assert "AIzaSySecretKey1234567890" not in evt.excerpt
    assert "super_secret_token_999" not in evt.excerpt
    assert "[REDACTED]" in evt.excerpt
    assert len(evt.excerpt) <= 512
    assert len(pwa_events) == 1
    assert pwa_events[0]["type"] == "proactive_debug_offer"

    # Duplicate clipboard content is deduplicated
    assert await mon_on.check_clipboard_once() is None

    # Clipboard containing excluded privacy format flag returns None safely
    mon_priv = ProactiveMonitor(
        cfg_on,
        clipboard_reader_fn=lambda: (None if True else ""),
    )
    assert await mon_priv.check_clipboard_once() is None


async def test_proactive_monitor_js_ps_traceback_loop_privacy_and_ntfy_alerts(
    tmp_path: Path,
) -> None:
    """Covers background loop lifecycle, JS/PS patterns, Win32 privacy flags, and ntfy alerts."""
    import asyncio
    from unittest.mock import MagicMock, patch

    from sushi.body.proactive_monitor import (
        _has_privacy_clipboard_format,
        read_clipboard_if_allowed,
    )

    events: list[dict[str, Any]] = []

    async def _pwa_emit(ev: dict[str, Any]) -> None:
        events.append(ev)

    cfg = _make_config(
        clipboard_watch_enabled=True,
        ntfy_topic="disk-alerts-test",
        disk_low_mb=1024,
    )

    # 1) Background loop picks up JavaScript stack trace, then stops cleanly
    clip_val = ["TypeError: cannot read x\n    at Object.run (index.js:12:4)"]
    mon = ProactiveMonitor(
        cfg,
        watch_path=tmp_path,
        clipboard_poll_s=0.02,
        clipboard_reader_fn=lambda: clip_val[0],
        pwa_emit_fn=_pwa_emit,
    )
    await mon.start()
    await mon.start()  # idempotent when already running
    await asyncio.sleep(0.06)
    await mon.stop()
    assert mon.is_running is False
    assert any(ev.get("language") == "javascript" for ev in events)

    # 2) PowerShell traceback match & alert resilience when alert_fn raises
    clip_val[0] = "Invoke-Item : boom\nAt line:4 char:1\n+ Invoke-Item"
    ps_ev = await mon.check_clipboard_once()
    assert ps_ev is not None
    assert ps_ev.language == "powershell"

    mon_bad_alert = ProactiveMonitor(
        cfg,
        watch_path=tmp_path,
        disk_low_mb=999_999_999,
        disk_usage_fn=lambda _p: _FakeDiskUsage(total=1000, used=900, free=100),
        alert_fn=lambda _t, _m: (_ for _ in ()).throw(RuntimeError("alert down")),
        pwa_emit_fn=lambda _e: (_ for _ in ()).throw(RuntimeError("pwa down")),
    )
    status = await mon_bad_alert.check_disk_space()
    assert status.alerted is True

    # 3) Privacy format check skips clipboard read without calling OS read_clipboard
    fake_user32 = MagicMock()
    fake_user32.RegisterClipboardFormatW.return_value = 49152
    fake_user32.IsClipboardFormatAvailable.return_value = 1
    fake_windll = MagicMock(user32=fake_user32)
    with (
        patch("sushi.body.proactive_monitor.ctypes.windll", fake_windll, create=True),
        patch("sushi.body.proactive_monitor._IS_WIN", True),
    ):
        assert _has_privacy_clipboard_format() is True
        assert read_clipboard_if_allowed() is None

    # 4) ntfy AlertDeliveryError in _dispatch_alert is logged and not raised
    from sushi.channels.urgent_alerts import AlertDeliveryError

    with patch(
        "sushi.body.proactive_monitor.send_urgent_alert",
        side_effect=AlertDeliveryError(status_code=502, reason="bad gateway"),
    ):
        await mon._dispatch_alert("Low disk", "100 MB left")
