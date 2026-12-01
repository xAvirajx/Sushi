"""Tests for Phase 1B zero-build PWA sleep/queued UX and sw.js exclusions."""

from __future__ import annotations

from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.server.app import create_app


def test_pwa_sleep_banner_sse_fallback_and_sw_exclusions(tmp_path: Path) -> None:
    """PWA shell includes Laptop Sleeping (Queued) UX, SSE fallback, and sw.js API exclusion."""
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir()
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="pwa-secret-123",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    memory = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    llm_http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={}))
    )
    stt_http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={}))
    )
    router = LLMRouter(cfg, client=llm_http)
    app = create_app(cfg, memory=memory, router=router, stt_client=stt_http)

    with TestClient(app) as client:
        index_html = client.get("/").text
        assert "sleep-banner" in index_html
        assert "Laptop Sleeping (Queued)" in index_html

        app_js = client.get("/static/app.js").text
        assert "Laptop Sleeping (Queued)" in app_js
        assert "/api/chat" in app_js
        assert "/api/health" in app_js
        assert "Queued for laptop wake" in app_js
        assert "relay_status" in app_js

        styles_css = client.get("/static/styles.css").text
        assert ".sleep-banner" in styles_css
        assert ".status-pill.sleeping" in styles_css
        assert ".msg-badge.queued" in styles_css

        sw_js = client.get("/sw.js").text
        assert 'url.pathname.startsWith("/api/")' in sw_js
        assert 'url.pathname.startsWith("/ws")' in sw_js
    memory.close()
