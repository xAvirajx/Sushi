"""Red-First tests for Phase 4 Slice 6: `scripts/verify_phase4.py` verification gate."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import WebSocket

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_verify_phase4() -> object:
    script = REPO_ROOT / "scripts" / "verify_phase4.py"
    assert script.is_file(), "scripts/verify_phase4.py does not exist"
    spec = importlib.util.spec_from_file_location("verify_phase4", script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["verify_phase4"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_verify_phase4_cli_flags_env_and_coverage_failure_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """verify_phase4 parses Phase 4 flags, sets NO_PROXY, and catches pytest-cov fail strings."""
    mod = _load_verify_phase4()

    args_default = mod.parse_args([])
    assert args_default.live is False
    assert args_default.live_soak == 0.0
    assert args_default.browser_e2e is False
    assert args_default.skip_suite is False

    args_all = mod.parse_args(["--live", "--live-soak", "2.5", "--browser-e2e", "--skip-suite"])
    assert args_all.live is True
    assert args_all.live_soak == 2.5
    assert args_all.browser_e2e is True
    assert args_all.skip_suite is True

    monkeypatch.setenv("NO_PROXY", "10.0.0.1")
    env = mod._subprocess_env()
    assert "127.0.0.1" in env["NO_PROXY"]
    assert "localhost" in env["NO_PROXY"]
    assert "10.0.0.1" in env["NO_PROXY"]
    assert env["no_proxy"] == env["NO_PROXY"]

    # Must fail even if pytest returns 0 when pytest-cov prints coverage failure
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(
            returncode=0,
            stdout="FAIL Required test coverage of 85% not reached. Total coverage: 81.2%\n",
            stderr="",
        ),
    )
    with pytest.raises(RuntimeError, match="coverage|failed"):
        mod._run_cmd(["pytest"], label="cov-check")


def test_verify_phase4_threshold_guards_and_offline_gates() -> None:
    """verify_phase4 enforces <50ms/1024MB bounds and passes security, soak, and RSS checks."""
    mod = _load_verify_phase4()

    # Source must enforce trust_env=False for loopback HTTP checks
    src_text = (REPO_ROOT / "scripts" / "verify_phase4.py").read_text(encoding="utf-8")
    assert "trust_env=False" in src_text
    assert "--cov-fail-under=85" in src_text

    # Threshold guard helpers reject violations
    with pytest.raises(RuntimeError, match="50.0 ms"):
        mod._assert_fast_path_p99(50.1)
    with pytest.raises(RuntimeError, match="1024"):
        mod._assert_rss_bounds(1025.0)
    with pytest.raises(RuntimeError, match="1536"):
        mod._assert_rss_bounds(1537.0)

    # Real offline behavioral checks
    mod._check_no_torch_installed()
    p99_ms = mod._check_fast_path_benchmark()
    assert 0.0 <= p99_ms < 50.0
    mod._check_adversarial_security_suite()
    mod._check_accelerated_soak()
    rss_mb = mod._check_integrated_live_rss_mb()
    assert 0.0 < rss_mb <= 1024.0


def test_verify_phase4_cswsh_check_fails_when_empty_origin_cookie_ws_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """verify_phase4 CSWSH check must raise RuntimeError if cookie /ws accepts empty Origin."""
    mod = _load_verify_phase4()
    real_create_app = mod.create_app

    def _vulnerable_create_app(*args: object, **kwargs: object) -> object:
        app = real_create_app(*args, **kwargs)
        app.router.routes = [r for r in app.router.routes if getattr(r, "path", None) != "/ws"]

        @app.websocket("/ws")
        async def _vulnerable_ws(websocket: WebSocket) -> None:
            # Deliberately vulnerable: accepts cookie-authenticated /ws with empty Origin!
            await websocket.accept()
            await websocket.close()

        return app

    monkeypatch.setattr(mod, "create_app", _vulnerable_create_app)
    with pytest.raises(RuntimeError, match="Origin"):
        mod._check_adversarial_security_suite()
