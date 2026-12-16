"""TDD tests for Slice 6: `scripts/verify_phase3.py` end-to-end verification gate."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_verify_phase3_offline_checks_pass() -> None:
    """verify_phase3.py passes fast-path p99, adversarial verification, bridge safety & RSS."""
    verify_script = REPO_ROOT / "scripts" / "verify_phase3.py"
    assert verify_script.is_file(), "scripts/verify_phase3.py does not exist"

    spec = importlib.util.spec_from_file_location("verify_phase3", verify_script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["verify_phase3"] = mod
    spec.loader.exec_module(mod)

    mod._check_no_torch_installed()
    p99_ms = mod._check_fast_path_benchmark_with_verification()
    assert p99_ms < 50.0

    mod._check_adversarial_verification_suite()
    mod._check_antigravity_bridge_safety_and_cleanup()

    rss_mb = mod._check_integrated_live_rss_mb()
    assert 0.0 < rss_mb <= 1024.0
