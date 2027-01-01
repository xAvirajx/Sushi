"""Tests for Slice 5: humanize, plain-English UX, top-center pill, and live cursor overlay."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


def test_humanize_whatsapp_strips_contact_info_and_sets_send_button() -> None:
    """whatsapp_desktop_send produces clean title, cleaned recipient, message, and Send button."""
    from sushi.safety.humanize import humanize_action

    res = humanize_action(
        "whatsapp_desktop_send",
        {
            "recipients": ["Contact info UP KATTAA"],
            "message_preview": "Quick summary of the video",
        },
    )
    assert res.title == "Send WhatsApp message?"
    assert res.primary_label == "Send"
    assert res.cancel_label == "Cancel"
    fields = {f.label: f.value for f in res.fields}
    assert fields["To"] == "UP KATTAA"
    assert "Contact info" not in fields["To"]
    assert "Quick summary of the video" in fields["Message"]
    assert "{" not in res.summary
    assert "whatsapp_desktop_send" not in res.summary


def test_humanize_delete_shell_email_github_render_and_generic() -> None:
    """All core Red-tier tools render everyday consumer English with zero raw JSON."""
    from sushi.safety.humanize import humanize_action

    d = humanize_action("delete_file", {"path": "docs/notes/old_draft.txt"})
    assert d.title == "Delete file?"
    assert d.primary_label == "Delete"
    d_fields = {f.label: f.value for f in d.fields}
    assert d_fields["File"] == "old_draft.txt"
    assert d_fields["Location"] == "docs/notes"

    s = humanize_action("run_shell", {"engine": "powershell", "command": "Get-Process"})
    assert s.title == "Run system command?"
    assert s.primary_label == "Run"
    assert {f.label: f.value for f in s.fields}["Command"] == "Get-Process"

    g = humanize_action(
        "gmail_send",
        {"to": "alex@example.com", "subject": "Hello", "body": "Checking in"},
    )
    assert g.title == "Send email?"
    assert g.primary_label == "Send"
    g_fields = {f.label: f.value for f in g.fields}
    assert g_fields["To"] == "alex@example.com"
    assert g_fields["Subject"] == "Hello"
    assert "Checking in" in g_fields["Message"]

    gh = humanize_action(
        "github_action", {"action": "push", "repo": "acme/sushi", "branch": "main"}
    )
    assert gh.title == "Publish changes?"
    assert gh.primary_label == "Publish"
    assert {f.label: f.value for f in gh.fields}["Repository"] == "acme/sushi"

    rd = humanize_action("render_deploy", {"action": "deploy", "service_name": "sushi-web"})
    assert rd.title == "Deploy app live?"
    assert rd.primary_label == "Deploy"
    assert {f.label: f.value for f in rd.fields}["Service"] == "sushi-web"

    gen = humanize_action("custom_backup_sync", {"target_folder": "Backups", "keep_days": 7})
    assert "_" not in gen.title
    assert "{" not in gen.summary
    assert "}" not in gen.summary
    assert gen.primary_label == "Allow"


def test_humanize_tool_status_and_error_translation() -> None:
    """Plain-English tool status pills and friendly error translation hide dev jargon."""
    from sushi.safety.humanize import humanize_error, humanize_tool_status

    assert (
        humanize_tool_status("browser_open_url", {"url": "https://www.youtube.com/watch?v=1"})
        == "Opening YouTube…"
    )
    assert humanize_tool_status("youtube_search", {"query": "python"}) == "Reading video summary…"
    assert humanize_tool_status("youtube_get_transcript", {"url_or_id": "abc"}) == (
        "Reading video summary…"
    )
    assert humanize_tool_status("browser_close_tab", {}) == "Closing temporary tab…"
    assert (
        humanize_tool_status(
            "whatsapp_desktop_send", {"recipients": ["Contact info UP KATTAA"]}
        )
        == "Opening WhatsApp for UP KATTAA…"
    )
    assert humanize_tool_status("desktop_observe", {}) == "Looking at your screen…"

    err_429 = humanize_error("429 ITPM rate limit exceeded on openai/gpt-oss-120b")
    assert "429" not in err_429
    assert "ITPM" not in err_429
    err_bg = humanize_error("BackgroundUnsupported: control lacks InvokePattern")
    assert "BackgroundUnsupported" not in err_bg
    err_router = humanize_error("RouterExhaustedError: all providers failed")
    assert "RouterExhaustedError" not in err_router
    err_budget = humanize_error("TOOL_BUDGET_EXCEEDED: max mutations")
    assert "TOOL_BUDGET_EXCEEDED" not in err_budget


def test_red_modal_single_click_guard_and_modern_default_paint() -> None:
    """Native Red modal keeps digest/injection security, adds 300ms click guard, drops hazards."""
    from sushi.presence import red_modal
    from sushi.presence.red_modal import (
        LLKHF_INJECTED,
        LLMHF_INJECTED,
        QuarantineDecisionController,
        _Win32RedModalBackend,
        build_canonical_approval_descriptor,
        compute_approval_digest,
    )

    now = [10.0]
    desc = build_canonical_approval_descriptor(
        request_id="req-ux-1",
        action="whatsapp_desktop_send",
        resolved_args={
            "recipients": ["Contact info UP KATTAA"],
            "message_preview": "Dinner at 8?",
        },
        details={"tier_level": 0},
        session_id="sess-secret-1",
        nonce="nonce-secret-1",
        expires_at="",
    )
    ctrl = QuarantineDecisionController(
        descriptor=desc,
        expected_digest=compute_approval_digest(desc),
        ttl_s=110.0,
        clock=lambda: now[0],
    )
    # Injected mouse/keyboard clicks MUST be rejected
    assert ctrl.approve_single_click(flags=LLMHF_INJECTED) == "pending"
    assert ctrl.approve_single_click(flags=LLKHF_INJECTED) == "pending"
    assert ctrl.injected_events_rejected == 2
    # Accidental click within first 300ms is guarded
    now[0] += 0.1
    assert ctrl.approve_single_click(flags=0) == "pending"
    # After 300ms, single click approves with descriptor verification intact
    now[0] += 0.25
    assert ctrl.approve_single_click(flags=0) == "approve"
    assert ctrl.approval_mode == "single_click"

    # Paint inspection: default view has human title + recipient + message, zero hazard jargon
    drawn: list[str] = []
    from types import SimpleNamespace

    fake_u32 = SimpleNamespace(
        BeginPaint=lambda _h, _ps: 1,
        EndPaint=lambda _h, _ps: 1,
        GetClientRect=lambda _h, rc: setattr(rc._obj, "right", 520)
        or setattr(rc._obj, "bottom", 428 if backend._details_expanded else 268)
        or 1,
        FillRect=lambda _hdc, _rc, _br: 1,
        DrawTextW=lambda _hdc, txt, _n, _rc, _f: drawn.append(str(txt)) or 1,
    )
    fake_g32 = SimpleNamespace(
        CreateSolidBrush=lambda _c: 1,
        CreatePen=lambda _s, _w, _c: 2,
        CreateFontW=lambda *_a: 3,
        SelectObject=lambda _hdc, _o: 4,
        DeleteObject=lambda _o: 1,
        MoveToEx=lambda _hdc, _x, _y, _p: 1,
        LineTo=lambda _hdc, _x, _y: 1,
        RoundRect=lambda *_a: 1,
        Ellipse=lambda *_a: 1,
        SetTextColor=lambda _hdc, _c: 0,
        SetBkMode=lambda _hdc, _m: 1,
    )
    backend = object.__new__(_Win32RedModalBackend)
    backend._u32 = fake_u32
    backend._g32 = fake_g32
    backend._details_expanded = False
    from sushi.ui.themes import get_theme_palette

    backend._accent_hex = get_theme_palette("cobalt", "dark").accent_hex

    ctrl2 = QuarantineDecisionController(
        descriptor=desc,
        expected_digest=compute_approval_digest(desc),
        ttl_s=110.0,
        clock=lambda: now[0],
    )
    backend._paint_quarantine_ui(0x100, desc, ctrl2)
    joined = "\n".join(drawn)
    assert "Send WhatsApp message?" in joined
    assert "UP KATTAA" in joined
    assert "Dinner at 8?" in joined
    assert "Expires in 1m 50s" in joined
    assert "TIER-3 QUARANTINE" not in joined
    assert "FAIL-CLOSED" not in joined
    assert "HOLD Ctrl+Alt+Enter" not in joined
    assert "nonce-secret-1" not in joined
    assert "sess-secret-1" not in joined
    assert ctrl2.expected_digest not in joined

    # When Technical details is toggled open, digest/id/raw args become visible
    drawn.clear()
    backend._details_expanded = True
    backend._paint_quarantine_ui(0x100, desc, ctrl2)
    expanded_joined = "\n".join(drawn)
    assert ctrl2.expected_digest in expanded_joined.replace("\n", "")
    assert "req-ux-1" in expanded_joined
    assert "nonce-secret-1" in expanded_joined
    assert "Contact info UP KATTAA" in expanded_joined

    # Source must NOT use Consolas as default body font or draw hazard stripes
    src = Path(red_modal.__file__).read_text(encoding="utf-8")
    assert "TIER-3 QUARANTINE" not in src
    assert "pen_hazard" not in src


def test_pill_top_center_default_bounds_validation_and_headless_flag(tmp_path: Path) -> None:
    """Pill defaults to top-center y=14, resets corrupt/off-screen JSON, supports --headless."""
    from types import SimpleNamespace

    from sushi import _build_parser
    from sushi.presence.pill import _MODE_CHIP_LABELS, PresencePill, _Win32PillBackend

    # Friendly plain-English mode labels on pill
    assert _MODE_CHIP_LABELS["background"] == "Quiet"
    assert _MODE_CHIP_LABELS["drive"] == "Active Control"
    assert _MODE_CHIP_LABELS["guide"] == "Guide Me"
    assert _MODE_CHIP_LABELS["dry_run"] == "Preview Only"

    # --headless flag exists on `sushi start` and `sushi serve`
    parser = _build_parser()
    parsed = parser.parse_args(["start", "--headless"])
    assert parsed.tray_override is False

    # Position validation against virtual screen bounds
    pos_file = tmp_path / "pill_position.json"
    backend = object.__new__(_Win32PillBackend)
    backend._position_path = pos_file
    metrics = {0: 1920, 1: 1080, 76: 0, 77: 0, 78: 1920, 79: 1080}
    backend._u32 = SimpleNamespace(GetSystemMetrics=lambda idx: metrics.get(int(idx), 0))

    # Missing file -> top-center y=14
    assert backend._load_saved_position(1920, 160) == (880, 14)

    # Corrupt JSON -> auto-reset to top-center y=14
    pos_file.write_text("{not valid json", encoding="utf-8")
    assert backend._load_saved_position(1920, 160) == (880, 14)

    # Off-screen right (unplugged secondary monitor) -> auto-reset to top-center y=14
    pos_file.write_text(json.dumps({"x": 2400, "y": 20}), encoding="utf-8")
    assert backend._load_saved_position(1920, 160) == (880, 14)

    # Valid inside virtual bounds -> honored
    pos_file.write_text(json.dumps({"x": 640, "y": 32}), encoding="utf-8")
    assert backend._load_saved_position(1920, 160) == (640, 32)

    # Default compact idle pill dimensions ~160x38
    pill = PresencePill(headless=True)
    try:
        assert pill._width == 160
        assert pill._height == 38
    finally:
        pill.close()


def test_cursor_overlay_glide_ripple_highlight_and_hide() -> None:
    """Branded cursor overlay glides smoothly, emits click ripple/highlight, and hides cleanly."""
    from sushi.presence.cursor_overlay import (
        CURSOR_OVERLAY_EX_STYLE,
        WDA_EXCLUDEFROMCAPTURE,
        WS_EX_LAYERED,
        WS_EX_NOACTIVATE,
        WS_EX_TOOLWINDOW,
        WS_EX_TOPMOST,
        WS_EX_TRANSPARENT,
        CursorOverlay,
        ease_out_cubic,
    )

    assert CURSOR_OVERLAY_EX_STYLE == (
        WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
    )
    assert ease_out_cubic(0.0) == 0.0
    assert ease_out_cubic(1.0) == 1.0
    assert ease_out_cubic(0.5) > 0.5  # ease-out decelerates

    frames: list[tuple[int, int, int, int]] = []
    vis_events: list[bool] = []
    wda_calls: list[int] = []

    class _SpyBackend:
        def get_monitor_metrics(self) -> tuple[int, int, int, int, float]:
            return (0, 0, 1920, 1080, 1.0)

        def create_overlay_window(self, ex_style: int, x: int, y: int, w: int, h: int) -> int:
            assert ex_style == CURSOR_OVERLAY_EX_STYLE
            return 0xC001

        def set_window_display_affinity(self, hwnd: int, affinity: int) -> bool:
            assert hwnd == 0xC001
            wda_calls.append(affinity)
            return True

        def update_layered_bitmap(
            self, hwnd: int, x: int, y: int, width: int, height: int, premul_bgra: bytes
        ) -> bool:
            assert len(premul_bgra) == width * height * 4
            frames.append((x, y, width, height))
            return True

        def set_visible(self, hwnd: int, visible: bool) -> None:
            vis_events.append(visible)

        def destroy_window(self, hwnd: int) -> None:
            return None

    ov = CursorOverlay(backend=_SpyBackend(), accent_hex="#00F0FF", hide_after_ms=150)
    try:
        ov.move_to(500, 300, duration_ms=40)
        assert ov.position == (500, 300)
        assert wda_calls == [WDA_EXCLUDEFROMCAPTURE]
        assert len(frames) >= 2
        assert vis_events[-1] is True

        ov.highlight_rect(420, 260, 160, 80, label="Search")
        assert ov.active_highlight == (420, 260, 160, 80, "Search")

        ov.pulse_click(500, 300, duration_ms=30)
        assert ov.click_ripple_count == 1

        ov.hide()
        assert ov.visible is False
        assert vis_events[-1] is False

        # Auto-hide timer fires cleanly without blocking
        ov.move_to(200, 200, duration_ms=0)
        assert ov.visible is True
        time.sleep(0.25)
        assert ov.visible is False
    finally:
        ov.close()


def test_cursor_overlay_zero_direct3d_imports() -> None:
    """cursor_overlay.py must be pure Win32 GDI layered window (zero D3D11/DXGI/DirectComp)."""
    import sushi.presence.cursor_overlay as co_mod

    src = Path(co_mod.__file__).read_text(encoding="utf-8")
    for banned in ("d3d11", "dxgi", "dcomp", "DirectComposition", "webview2"):
        assert banned.lower() not in src.lower()


def test_cursor_overlay_wired_into_whatsapp_and_executor() -> None:
    """whatsapp_desktop emits real UIA boxes and ActionExecutor calls cursor_overlay on DRIVE."""
    import asyncio
    from types import SimpleNamespace

    from sushi.body.executor import ActionExecutor
    from sushi.body.modes import DesktopAction, ExecutionMode
    from sushi.body.whatsapp_desktop import send_whatsapp_desktop_messages
    from sushi.core.memory import MemoryStore
    from sushi.safety.gate import SafetyGate

    events: list[tuple[str, Any]] = []

    class _MockCursor:
        def move_to(self, x: int, y: int, *, duration_ms: int = 260) -> None:
            events.append(("move", (x, y)))

        def pulse_click(self, x: int, y: int, *, duration_ms: int = 320) -> None:
            events.append(("click", (x, y)))

        def highlight_rect(self, x: int, y: int, w: int, h: int, label: str = "") -> None:
            events.append(("highlight", (x, y, w, h, label)))

        def hide(self) -> None:
            events.append(("hide", None))

    cur = _MockCursor()

    # 1. WhatsApp Desktop emits UIA bounding boxes to cursor_overlay
    search_ctrl = SimpleNamespace(
        control_type="Edit",
        name="Search",
        automation_id="search",
        value="",
        bbox_screen=(20, 80, 280, 120),
    )
    row_ctrl = SimpleNamespace(
        control_type="ListItem",
        name="UP KATTAA",
        automation_id="row1",
        value="",
        bbox_screen=(20, 140, 280, 190),
    )
    header_ctrl = SimpleNamespace(
        control_type="Button",
        name="Contact info UP KATTAA",
        automation_id="hdr",
        value="",
        bbox_screen=(320, 50, 720, 100),
    )
    composer_ctrl = SimpleNamespace(
        control_type="Edit",
        name="Type a message",
        automation_id="comp",
        value="",
        bbox_screen=(320, 620, 820, 660),
    )
    snaps = [
        SimpleNamespace(controls=[search_ctrl]),
        SimpleNamespace(controls=[search_ctrl, row_ctrl]),
        SimpleNamespace(controls=[search_ctrl, header_ctrl, composer_ctrl]),
    ]
    snap_idx = [0]

    def _next_snap(_hwnd: int) -> Any:
        i = min(snap_idx[0], len(snaps) - 1)
        snap_idx[0] += 1
        return snaps[i]

    res = send_whatsapp_desktop_messages(
        ["UP KATTAA"],
        "Hello!",
        dry_run_draft=True,
        resolve_app_fn=lambda _a: "WhatsApp",
        launch_fn=lambda _a: "ok",
        focus_fn=lambda _t: "ok",
        find_window_fn=lambda _t: (101, "WhatsApp"),
        uia_snapshot_fn=_next_snap,
        hotkey_fn=lambda _k: "ok",
        click_fn=lambda _x, _y: "ok",
        read_clip_fn=lambda: "",
        write_clip_fn=lambda _t: None,
        sleep_fn=lambda _s: None,
        clock_fn=lambda: 0.0,
        cursor_overlay=cur,
    )
    assert res["ok"] is True
    assert any(k == "highlight" and v[4] == "Search" for k, v in events)
    assert any(k == "highlight" and "UP KATTAA" in v[4] for k, v in events)
    assert any(k == "click" for k, _ in events)

    # 2. ActionExecutor emits move + click ripple + hide on takeover
    events.clear()
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        (tp / "config").mkdir()
        (tp / "config" / "SOUL.md").write_text("Sushi", encoding="utf-8")
        (tp / "config" / "USER.md.template").write_text("User", encoding="utf-8")
        mem = MemoryStore(data_dir=tp / "data", config_dir=tp / "config")
        gate = SafetyGate(mem)
        try:
            class _FakeGuard:
                abort_flag = False
                def hooks_alive(self) -> bool: return True
                def start(self, *_a: Any, **_kw: Any) -> bool: return True
                def stop(self) -> None: return None
                def reset_trigger(self) -> None: return None
                def set_expected_cursor(self, *_a: Any) -> None: return None
                def set_execution_active(self, *_a: Any) -> None: return None
                def trigger_abort(self) -> int: return 0

            ex = ActionExecutor(
                safety_gate=gate,
                mouse_click_fn=lambda *_a, **_kw: {"clicked": True},
                mouse_move_fn=lambda *_a, **_kw: {"moved": True},
                input_guard_factory=lambda **_kw: _FakeGuard(),
                cursor_overlay=cur,
            )
            ex.arm(ExecutionMode.DRIVE, expected_cursor=(10, 10))
            asyncio.run(
                ex.execute(
                    DesktopAction(
                        action_type="click",
                        vision_coords=(400, 300),
                        control_name="Search box",
                        process_name="notepad.exe",
                        window_title="Notepad",
                    )
                )
            )
            assert ("move", (400, 300)) in events
            assert ("click", (400, 300)) in events
            ex.trigger_takeover(reason="escape_key")
            assert ("hide", None) in events
        finally:
            gate.close()
            mem.close()

