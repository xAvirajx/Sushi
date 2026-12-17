"""TDD tests for Stage 17 Slice 4: Pill, Desktop /, and Mobile /m Mode Controls, STOP & Log."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.presence.pill import WS_EX_NOACTIVATE, PresencePill, PresenceState
from sushi.server.app import create_app

STATIC_DIR = Path(__file__).resolve().parent.parent / "src" / "sushi" / "server" / "static"


def test_presence_pill_exposes_mode_switcher_private_toggle_and_stop() -> None:
    """PresencePill supports 4-mode switcher, Private Mode toggle, and emergency STOP."""
    modes_seen: list[str] = []
    priv_seen: list[bool] = []
    stopped: list[bool] = []

    pill = PresencePill(
        headless=True,
        on_mode_change=lambda m: modes_seen.append(m),
        on_private_toggle=lambda p: priv_seen.append(p),
        on_stop=lambda: stopped.append(True),
    )
    try:
        pill.show_state(PresenceState.IDLE, "Ready")
        assert pill._backend.noactivate is True  # type: ignore[attr-defined]
        assert bool(WS_EX_NOACTIVATE)

        pill.set_execution_mode("guide")
        assert pill.execution_mode == "guide"
        pill.cycle_execution_mode()
        assert pill.execution_mode == "dry_run"
        assert modes_seen == ["dry_run"]

        pill.set_private_mode(True, hwnd=1234)
        assert pill.private_mode is True
        pill.toggle_private_mode()
        assert pill.private_mode is False
        assert priv_seen == [False]

        pill.trigger_stop()
        assert stopped == [True]
    finally:
        pill.close()


def test_desktop_and_mobile_routes_expose_stage17_controls_with_zero_banned_gpu_or_csp(
    tmp_path: Path,
) -> None:
    """/, /m, and /api/outbound-log return 200 OK with Stage 17 controls and zero GPU/CSP issues."""
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    cfg = SushiConfig(app_secret="stage17-ui-secret", data_dir=data_dir, config_dir=cfg_dir)
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    app = create_app(cfg, memory=mem)
    client = TestClient(app)

    try:
        with client:
            login_res = client.post("/api/auth/login", json={"secret": "stage17-ui-secret"})
            assert login_res.status_code == 200

            r_root = client.get("/")
            assert r_root.status_code == 200
            r_mob = client.get("/m")
            assert r_mob.status_code == 200
            r_log = client.get("/api/outbound-log")
            assert r_log.status_code == 200

            desk_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
            desk_css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
            desk_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")

            mob_html = (STATIC_DIR / "mobile.html").read_text(encoding="utf-8")
            mob_css = (STATIC_DIR / "mobile.css").read_text(encoding="utf-8")
            mob_js = (STATIC_DIR / "mobile.js").read_text(encoding="utf-8")

            # Desktop controls
            for dom_id in (
                "exec-mode-switch",
                "exec-mode-bg-btn",
                "exec-mode-guide-btn",
                "exec-mode-dryrun-btn",
                "exec-mode-drive-btn",
                "private-mode-btn",
                "emergency-stop-btn",
                "outbound-log-panel",
                "outbound-log-list",
                "outbound-log-refresh-btn",
            ):
                assert f'id="{dom_id}"' in desk_html, f"Missing desktop id #{dom_id}"

            assert "/api/outbound-log" in desk_js
            assert "/api/emergency-stop" in desk_js

            # Mobile controls (always-visible STOP, 4-mode switcher, Private Mode)
            for dom_id in ("m-stop-btn", "m-priv-btn", "m-exec-modes"):
                assert f'id="{dom_id}"' in mob_html, f"Missing mobile id #{dom_id}"
            assert 'id="m-stop-btn" type="button" class="m-btn m-btn-stop hidden"' not in mob_html
            assert "/api/emergency-stop" in mob_js

            # Mobile payload budget < 25 KB
            mob_total = (
                len(mob_html.encode("utf-8"))
                + len(mob_css.encode("utf-8"))
                + len(mob_js.encode("utf-8"))
            )
            assert mob_total < 25 * 1024, f"Mobile payload {mob_total} bytes >= 25 KB"

            # Zero WebGL, Electron, WebView2, backdrop-filter, external URLs, or CSP violations
            for asset_name, text in (
                ("index.html", desk_html),
                ("styles.css", desk_css),
                ("app.js", desk_js),
                ("mobile.html", mob_html),
                ("mobile.css", mob_css),
                ("mobile.js", mob_js),
            ):
                low = text.lower()
                assert "webgl" not in low, f"webgl in {asset_name}"
                assert "electron" not in low, f"electron in {asset_name}"
                assert "webview2" not in low, f"webview2 in {asset_name}"
                assert not re.search(r"https?://", text), f"External URL in {asset_name}"
            assert "backdrop-filter" in desk_css.lower()
            assert "backdrop-filter" in mob_css.lower()
            assert '[data-reduce-transparency="true"]' in desk_css
            assert '[data-reduce-transparency="true"]' in mob_css

            for js_name, js_text in (("app.js", desk_js), ("mobile.js", mob_js)):
                for forbidden in (
                    "innerHTML",
                    "outerHTML",
                    "insertAdjacentHTML",
                    "document.write",
                    "eval(",
                    "new Function",
                    ".style.",
                ):
                    assert forbidden not in js_text, f"CSP forbidden {forbidden} in {js_name}"
    finally:
        mem.close()
