"""Phase 4 UI TDD tests: Settings -> 'Your AI' DOM IDs, CSP, and API wiring."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "src" / "sushi" / "server" / "static"

LEGACY_15_IDS = (
    "login-view",
    "app-view",
    "login-form",
    "secret-input",
    "login-error",
    "logout-btn",
    "ws-status",
    "offline-banner",
    "sleep-banner",
    "chat-feed",
    "approvals-tray",
    "composer-form",
    "message-input",
    "profile-select",
    "mic-btn",
)


def test_your_ai_settings_dom_csp_and_endpoints() -> None:
    """Verify 'Your AI' section IDs, 5 modes, lock toggle, test button, and STRICT_LOCAL_CSP."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")

    for legacy_id in LEGACY_15_IDS:
        assert f'id="{legacy_id}"' in html, f"Missing legacy DOM id #{legacy_id}"

    for required_id in (
        "your-ai-settings",
        "ai-active-badge",
        "ai-mode-group",
        "ai-mode-free-btn",
        "ai-mode-apikey-btn",
        "ai-mode-oauth-btn",
        "ai-mode-local-btn",
        "ai-mode-own-btn",
        "ai-apikey-panel",
        "ai-provider-select",
        "ai-model-input",
        "ai-apikey-input",
        "ai-oauth-panel",
        "ai-oauth-token-input",
        "ai-oauth-status",
        "ai-oauth-disconnect-btn",
        "ai-local-panel",
        "ai-local-backend-select",
        "ai-local-url-input",
        "ai-local-detect-btn",
        "ai-local-model-select",
        "ai-local-model-input",
        "ai-own-panel",
        "ai-own-url-input",
        "ai-own-model-input",
        "ai-own-key-input",
        "ai-private-lock-toggle",
        "ai-save-btn",
        "ai-test-model-btn",
        "ai-health-status",
        "ai-settings-error",
    ):
        assert f'id="{required_id}"' in html, f"Missing Phase 4 DOM id #{required_id}"

    section_start = html.index('id="your-ai-settings"')
    section_slice = html[section_start : section_start + 7500]
    for label in (
        "Your AI",
        "Free Sushi Router",
        "API Key",
        "ChatGPT Sign-In",
        "Local Model",
        "Own Server",
        "Test this model",
        "never fall back to cloud",
    ):
        assert label.lower() in section_slice.lower(), f"Missing label '{label}' in Your AI section"

    for endpoint in (
        "/api/settings/ai",
        "/api/settings/ai/health",
        "/api/settings/ai/local-models",
        "/api/settings/ai/oauth/disconnect",
    ):
        assert endpoint in js, f"Missing endpoint '{endpoint}' in app.js"

    # STRICT_LOCAL_CSP compliance across HTML, JS, CSS
    assert 'style="' not in html
    assert "<style" not in html.lower()
    assert not re.search(r"<script(?![^>]*\bsrc=)", html, re.IGNORECASE)
    for forbidden in (
        ".style.",
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
    ):
        assert forbidden not in js, f"CSP violation '{forbidden}' found in app.js"
    for asset_name, text in (("index.html", html), ("app.js", js), ("styles.css", css)):
        assert not re.search(r"https?://", text), f"External URL in {asset_name}"
    assert "#000000" not in html.lower()
    assert "#000000" not in css.lower()

    assert ".your-ai-settings" in css
    assert ".ai-mode-grid" in css
    assert ".ai-health-status" in css
