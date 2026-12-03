"""Red-first tests for scripts/verify_phase7.py gate checks and adversarial suite."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_verify_phase7():
    script_path = REPO_ROOT / "scripts" / "verify_phase7.py"
    assert script_path.is_file(), f"Missing {script_path}"
    spec = importlib.util.spec_from_file_location("verify_phase7", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["verify_phase7"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_verify_phase7_adversarial_and_fts5_benchmark_pass() -> None:
    """Phase 7 adversarial suite (7 vectors), torch/lazy checks, fast-path, and FTS5 recall pass."""
    mod = _load_verify_phase7()
    env = mod._subprocess_env()
    assert env["NO_PROXY"] == "127.0.0.1,localhost"

    mod._check_no_torch_installed()
    mod._check_lazy_heavy_imports()
    p99 = mod._check_fast_path_benchmark()
    assert p99 < 50.0
    fts_ms = mod._check_fts5_recall_benchmark()
    assert fts_ms < 200.0
    mod._check_phase7_adversarial_suite()


def test_verify_phase7_rejects_live_rss_or_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    """verify_phase7 CLI parses --live and --skip-suite and enforces RSS bounds."""
    mod = _load_verify_phase7()
    parser_calls: list[str] = []

    monkeypatch.setattr(mod, "_check_no_torch_installed", lambda: parser_calls.append("torch"))
    monkeypatch.setattr(mod, "_check_lazy_heavy_imports", lambda: parser_calls.append("lazy"))
    monkeypatch.setattr(mod, "_run_cmd", lambda cmd, *, label: parser_calls.append(label))
    monkeypatch.setattr(mod, "_check_fast_path_benchmark", lambda: 1.5)
    monkeypatch.setattr(mod, "_check_fts5_recall_benchmark", lambda: 4.2)
    monkeypatch.setattr(mod, "_check_phase7_adversarial_suite", lambda: parser_calls.append("adv"))
    monkeypatch.setattr(mod, "_check_integrated_live_rss_mb", lambda: 125.0)

    rc = mod.main(["--live", "--skip-suite"])
    assert rc == 0
    assert "torch" in parser_calls
    assert "lazy" in parser_calls
    assert "adv" in parser_calls
    assert "pytest+coverage" not in parser_calls
