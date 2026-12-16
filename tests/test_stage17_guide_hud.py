"""Red-first TDD tests for Stage 17 Slice 2: Native Click-Through Guide & Dry-Run HUD."""

from __future__ import annotations

import asyncio
from pathlib import Path

from sushi.body.executor import ActionExecutor
from sushi.body.modes import DesktopAction, DryRunActionEvent, ExecutionMode, GuideStep
from sushi.body.safety import SafetyGate
from sushi.core.memory import MemoryStore
from sushi.safety.gate import SafetyTier


def test_hud_window_flags_enforce_click_through_noactivate_topmost() -> None:
    """HUD ex_style must include LAYERED, TRANSPARENT, TOPMOST, NOACTIVATE, and TOOLWINDOW."""
    import sushi_native

    hud_mod = sushi_native.hud_overlay
    ex_style = int(hud_mod.hud_ex_style())
    WS_EX_LAYERED = 0x00080000
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_TOPMOST = 0x00000008
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_NOACTIVATE = 0x08000000

    required = (
        WS_EX_LAYERED
        | WS_EX_TRANSPARENT
        | WS_EX_TOPMOST
        | WS_EX_NOACTIVATE
        | WS_EX_TOOLWINDOW
    )
    assert (ex_style & required) == required
    assert int(hud_mod.HTTRANSPARENT) == -1


def test_hud_label_coordinates_clamp_inside_multi_monitor_bounds() -> None:
    """Callout pill rects clamp cleanly inside negative/secondary and primary monitor bounds."""
    import sushi_native

    hud_mod = sushi_native.hud_overlay
    # Primary monitor 1920x1080: label near bottom-right corner must stay inside
    left, top, right, bottom = hud_mod.clamp_label_rect(
        1860, 1055, 220, 34, 0, 0, 1920, 1080, 8
    )
    assert left >= 8 and top >= 8 and right <= 1912 and bottom <= 1072
    assert (right - left) == 220 and (bottom - top) == 34

    # Secondary left monitor (-1920, 0, 1920, 1080): label past left/top edge must clamp inside
    l2, t2, r2, b2 = hud_mod.clamp_label_rect(
        -1950, -10, 180, 32, -1920, 0, 1920, 1080, 8
    )
    assert l2 >= -1912 and t2 >= 8 and r2 <= -8 and b2 <= 1072


def test_hud_vector_renderer_emits_premultiplied_bgra_for_guide_dry_run_and_drive() -> None:
    """Pure-Rust HUD renderer paints GUIDE, DRY_RUN, and DRIVE overlays with valid alpha."""
    import sushi_native

    hud_mod = sushi_native.hud_overlay
    w, h = 400, 300

    guide_bgra, guide_rects = hud_mod.render_guide_bgra(
        w,
        h,
        0,
        0,
        1.0,
        [(100, 80, 200, 130, 70, 50, 150, 105, 1, "Click Play")],
    )
    assert len(guide_bgra) == w * h * 4
    assert any(b != 0 for b in guide_bgra)
    assert len(guide_rects) == 1
    gl, gt, gr, gb = guide_rects[0]
    assert gl >= 0 and gt >= 0 and gr <= w and gb <= h

    dry_bgra, dry_rects = hud_mod.render_dry_run_bgra(
        w,
        h,
        0,
        0,
        1.0,
        (120, 90, 220, 140),
        (170, 115),
        '[DRY-RUN] click_id #12 "Play"',
        False,
    )
    assert len(dry_bgra) == w * h * 4
    assert any(b != 0 for b in dry_bgra)
    assert dry_rects[0] >= 0 and dry_rects[2] <= w

    drive_bgra, _ = hud_mod.render_drive_bgra(
        w,
        h,
        0,
        0,
        1.0,
        "DRIVE ACTIVE",
    )
    assert len(drive_bgra) == w * h * 4
    assert any(b != 0 for b in drive_bgra)


def test_guide_hud_api_and_executor_lifecycle(tmp_path: Path) -> None:
    """GuideHud exposes show_guide_steps/show_dry_run_marker/clear/shutdown and clears on abort."""
    import sushi_native

    from sushi.ui.guide_hud import GuideHud

    sushi_native.input_guard.reset_global_abort_flag()

    hud = GuideHud(headless=True, monitor_bounds=(0, 0, 1366, 768), dpi_scale=1.25)
    try:
        hud.show_guide_steps(
            [
                GuideStep(
                    target_id=12,
                    bbox_screen=(1320, 730, 1360, 760),
                    arrow_from=(1200, 660),
                    arrow_to=(1340, 745),
                    label="Click Play",
                    step_index=0,
                )
            ]
        )
        assert hud.is_visible is True
        assert hud.current_mode == "guide"
        assert hud.last_clamped_labels
        lx1, ly1, lx2, ly2 = hud.last_clamped_labels[0]
        assert lx1 >= 0 and ly1 >= 0 and lx2 <= 1366 and ly2 <= 768

        hud.show_dry_run_marker(
            DryRunActionEvent(
                action_type="click",
                target_id=12,
                target_coords=(428, 696),
                bbox_screen=(412, 680, 444, 712),
                resolution_source="uia_id",
                safety_tier=SafetyTier.YELLOW,
                irreversible_category=None,
                confirmation_required=False,
            )
        )
        assert hud.current_mode == "dry_run"

        hud.show_drive_indicator(True, label="DRIVE ACTIVE")
        assert hud.current_mode == "drive"

        hud.clear()
        assert hud.is_visible is False
        assert hud.current_mode == "idle"
    finally:
        hud.shutdown()

    # Verify ActionExecutor clears GuideHud immediately on trigger_takeover()
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir()
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    gate = SafetyGate(mem, default_ttl_seconds=10.0)
    hud2 = GuideHud(headless=True)

    async def _run() -> None:
        executor = ActionExecutor(
            safety_gate=gate,
            guide_hud=hud2,
            default_mode=ExecutionMode.DRY_RUN,
        )
        await executor.execute(
            DesktopAction(action_type="click", vision_coords=(200, 150), label="Play")
        )
        assert hud2.is_visible is True
        assert hud2.current_mode == "dry_run"
        executor.trigger_takeover(reason="manual_abort")
        assert hud2.is_visible is False
        assert hud2.current_mode == "idle"

    try:
        asyncio.run(_run())
    finally:
        hud2.shutdown()
        mem.close()
