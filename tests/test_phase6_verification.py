"""Red-first TDD tests for Phase 6 Slice 4: verify_phase6.py gates & lifespan wiring."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.server.app import create_app


def _make_config(tmp_path: Path, **overrides: object) -> SushiConfig:
    defaults: dict[str, object] = {
        "gemini_api_key": "test-gemini-key",
        "groq_api_key": "test-groq-key",
        "app_secret": "test-secret-phase6-1234",
        "data_dir": tmp_path,
        "clipboard_watch_enabled": False,
    }
    defaults.update(overrides)
    return SushiConfig(**defaults)  # type: ignore[arg-type]


def test_server_lifespan_wires_proactive_monitor_opt_in_and_cleans_up(tmp_path: Path) -> None:
    """Default boot leaves clipboard watcher idle; opt-in starts and stops cleanly."""
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    d1 = tmp_path / "d1"
    cfg = _make_config(d1, config_dir=cfg_dir, clipboard_watch_enabled=False)
    mem = MemoryStore(data_dir=d1, config_dir=cfg_dir)
    app = create_app(cfg, memory=mem, router=LLMRouter(cfg))
    try:
        with TestClient(app) as client:
            assert client.app.state.proactive_monitor is not None
            assert client.app.state.proactive_monitor.is_running is False
    finally:
        mem.close()

    d2 = tmp_path / "d2"
    cfg_on = _make_config(d2, config_dir=cfg_dir, clipboard_watch_enabled=True)
    mem_on = MemoryStore(data_dir=d2, config_dir=cfg_dir)
    app_on = create_app(cfg_on, memory=mem_on, router=LLMRouter(cfg_on))
    try:
        with (
            patch(
                "sushi.body.proactive_monitor.read_clipboard_if_allowed",
                return_value=None,
            ),
            TestClient(app_on) as client_on,
        ):
            assert client_on.app.state.proactive_monitor.is_running is True
        assert app_on.state.proactive_monitor.is_running is False
    finally:
        mem_on.close()


def test_verify_phase6_helpers_env_lazy_imports_and_adversarial_suite() -> None:
    """verify_phase6 injects NO_PROXY, verifies lazy heavy imports, and passes adversarial suite."""
    from scripts.verify_phase6 import (
        REQUIRED_TEST_COVERAGE_PCT,
        _check_lazy_heavy_imports,
        _check_no_torch_installed,
        _check_phase6_adversarial_suite,
        _subprocess_env,
    )

    assert REQUIRED_TEST_COVERAGE_PCT == 85.0

    with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:9"}, clear=False):
        env = _subprocess_env()
    assert env["NO_PROXY"] == "127.0.0.1,localhost"
    assert env["no_proxy"] == "127.0.0.1,localhost"

    _check_no_torch_installed()
    _check_lazy_heavy_imports()
    _check_phase6_adversarial_suite()
