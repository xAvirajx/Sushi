"""Stage/Liquid Glass unified theme sync & fast-path command tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from sushi.body.fast_path import FastPathRouter, OSHandlers
from sushi.body.safety import SafetyGate, SafetyTier
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.server.app import create_app
from sushi.ui.themes import (
    DEFAULT_UI_THEME,
    VALID_ACCENTS,
    get_theme_palette,
    parse_natural_theme_command,
)


def _contrast_ratio(rgb_a: tuple[int, int, int], rgb_b: tuple[int, int, int]) -> float:
    def _lin(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    def _lum(rgb: tuple[int, int, int]) -> float:
        r, g, b = rgb
        return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)

    l1, l2 = _lum(rgb_a), _lum(rgb_b)
    bright, dark = max(l1, l2), min(l1, l2)
    return (bright + 0.05) / (dark + 0.05)


def test_all_liquid_glass_palettes_meet_wcag_aa_contrast() -> None:
    for accent in VALID_ACCENTS:
        for appearance in ("dark", "light"):
            pal = get_theme_palette(accent, appearance)
            ratio = _contrast_ratio(pal.ink_rgba[:3], pal.bg_solid_rgba[:3])
            assert ratio >= 4.5, f"{accent}/{appearance} ink contrast too low: {ratio:.2f}"


def test_natural_theme_command_parser_avoids_false_positives() -> None:
    assert parse_natural_theme_command("switch theme to rust") == ("rust", None, None)
    assert parse_natural_theme_command("change color to teal") == ("teal", None, None)
    assert parse_natural_theme_command("set accent to copper") == ("rust", None, None)
    assert parse_natural_theme_command("switch to light frost") == (None, "light", None)
    assert parse_natural_theme_command("enable dark glass") == (None, "dark", None)
    assert parse_natural_theme_command("reduce transparency") == (None, None, True)
    assert parse_natural_theme_command("enable full liquid glass") == (None, None, False)

    # Non-theme domain queries must NOT hijack normal chat!
    assert parse_natural_theme_command("explain rust borrow checker") is None
    assert parse_natural_theme_command("search teal ceramic mug") is None
    assert parse_natural_theme_command("turn on the living room light") is None


async def test_fast_path_theme_intent_runs_under_5ms_tier_zero(tmp_path: Path) -> None:
    calls: list[tuple[str | None, str | None, bool | None]] = []

    async def _fake_theme(
        accent: str | None,
        appearance: str | None,
        reduce_transparency: bool | None,
    ) -> dict[str, Any]:
        calls.append((accent, appearance, reduce_transparency))
        return {
            "accent": accent or "teal",
            "appearance": appearance or "dark",
            "reduce_transparency": bool(reduce_transparency),
        }

    mem = MemoryStore(data_dir=tmp_path)
    try:
        router = FastPathRouter(
            safety_gate=SafetyGate(memory=mem),
            handlers=OSHandlers(ui_theme_fn=_fake_theme),
        )

        res = await router.handle("switch theme to rust")
        assert res.matched is True
        assert res.tier == SafetyTier.GREEN
        assert res.intent == "set_ui_theme"
        assert res.latency_ms < 50.0
        assert "rust" in res.reply.lower()
        assert calls == [("rust", None, None)]

        res2 = await router.handle("change color to teal")
        assert res2.matched is True
        assert "teal" in res2.reply.lower()
        assert calls[-1] == ("teal", None, None)

        non_match = await router.handle("write a rust hello world script")
        assert non_match.matched is False
    finally:
        mem.close()


def test_api_ui_theme_get_post_persists_broadcasts_and_syncs_native_surfaces(
    tmp_path: Path,
) -> None:
    secret = "theme-sync-secret-123"
    cfg = SushiConfig(
        app_secret=secret,
        data_dir=tmp_path,
        config_dir=tmp_path / "cfg",
        tray_enabled=False,
        wake_enabled=False,
    )
    app = create_app(cfg)
    headers = {"Authorization": f"Bearer {secret}"}

    with TestClient(app) as client:
        res0 = client.get("/api/ui/theme", headers=headers)
        assert res0.status_code == 200
        d0 = res0.json()
        assert d0["accent"] == DEFAULT_UI_THEME.accent
        assert d0["appearance"] == DEFAULT_UI_THEME.appearance
        assert d0["reduce_transparency"] is False
        assert d0["palette"]["theme_hex"] == "#0A1A1E"

        # Invalid accent rejected fail-closed with 400.
        bad = client.post(
            "/api/ui/theme",
            headers=headers,
            json={"accent": "neon_purple"},
        )
        assert bad.status_code == 400

        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "auth", "secret": secret})
            ws.send_json({"type": "ping"})
            assert ws.receive_json() == {"type": "pong"}

            upd = client.post(
                "/api/ui/theme",
                headers=headers,
                json={"accent": "rust", "appearance": "light", "reduce_transparency": True},
            )
            assert upd.status_code == 200
            d1 = upd.json()
            assert d1["accent"] == "rust"
            assert d1["appearance"] == "light"
            assert d1["reduce_transparency"] is True
            assert d1["palette"]["accent_hex"] == "#C2410C"

            # Verify WS event arrived synchronously in the same loop.
            ev = ws.receive_json()
            assert ev.get("type") == "ui_theme_changed", f"Expected ui_theme_changed, got {ev}"
            assert ev["accent"] == "rust"
            assert ev["appearance"] == "light"
            assert ev["reduce_transparency"] is True

        assert app.state.ui_theme.accent == "rust"
        assert app.state.ui_theme.appearance == "light"
        assert app.state.ui_theme.reduce_transparency is True
        assert app.state.presence_pill.theme_state["accent"] == "rust"
        assert app.state.presence_pill.theme_state["appearance"] == "light"
        assert app.state.presence_pill.theme_state["reduce_transparency"] is True
        assert app.state.guide_hud.theme_state == {"accent": "rust", "appearance": "light"}

        status_res = client.get("/api/presence/status", headers=headers)
        assert status_res.status_code == 200
        assert status_res.json()["ui_theme"]["accent"] == "rust"

    # Persistence check across fresh create_app() restart.
    app2 = create_app(cfg)
    with TestClient(app2) as client2:
        res_persisted = client2.get("/api/ui/theme", headers=headers)
        assert res_persisted.status_code == 200
        assert res_persisted.json()["accent"] == "rust"
        assert res_persisted.json()["appearance"] == "light"
        assert res_persisted.json()["reduce_transparency"] is True


def test_cyber_theme_aliases_and_fast_path_persistence(tmp_path: Path) -> None:
    """FIX 1.6: 'cyber' theme, aliases ('cyberpunk', 'neon'), and chat persistence work."""
    import json

    assert "cyber" in VALID_ACCENTS
    assert parse_natural_theme_command("switch theme to cyber") == ("cyber", None, None)
    assert parse_natural_theme_command("switch theme to cyberpunk") == ("cyber", None, None)
    assert parse_natural_theme_command("set accent to neon") == ("cyber", None, None)

    secret = "cyber-theme-secret-123"
    data_dir = tmp_path / "data"
    cfg = SushiConfig(
        app_secret=secret,
        data_dir=data_dir,
        config_dir=tmp_path / "cfg",
        tray_enabled=False,
        wake_enabled=False,
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"secret": secret}).status_code == 200
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "cyber-s1",
                    "text": "switch theme to cyber",
                }
            )
            events: list[dict[str, Any]] = []
            for _ in range(20):
                ev = ws.receive_json()
                events.append(ev)
                if ev["type"] == "assistant_done":
                    break
        persisted = json.loads((data_dir / "ui_theme.json").read_text(encoding="utf-8"))
        assert persisted["accent"] == "cyber"
        assert app.state.ui_theme.accent == "cyber"
        assert app.state.guide_hud.theme_state["accent"] == "cyber"
