"""TDD tests for Slice 7: `scripts/verify_phase2.py` and `scripts/install_session1_task.ps1`."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_install_session1_task_ps1_dry_run() -> None:
    """Session 1 Task Scheduler script supports -DryRun and -Uninstall without touching live OS."""
    script_path = REPO_ROOT / "scripts" / "install_session1_task.ps1"
    assert script_path.is_file(), "scripts/install_session1_task.ps1 does not exist"

    proc = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script_path),
            "-DryRun",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "Interactive" in out
    assert "watchdog" in out
    assert "DRY-RUN" in out

    proc_uninst = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script_path),
            "-Uninstall",
            "-DryRun",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_uninst.returncode == 0, proc_uninst.stderr
    assert "Unregister-ScheduledTask" in proc_uninst.stdout


def test_verify_phase2_offline_checks_pass() -> None:
    """verify_phase2.py passes fast-path p99, Red gate, watchdog, voice, and RSS gates."""
    verify_script = REPO_ROOT / "scripts" / "verify_phase2.py"
    assert verify_script.is_file(), "scripts/verify_phase2.py does not exist"

    spec = importlib.util.spec_from_file_location("verify_phase2", verify_script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["verify_phase2"] = mod
    spec.loader.exec_module(mod)

    p99_ms = mod._check_fast_path_benchmark()
    assert p99_ms < 50.0

    mod._check_red_tier_fail_closed()
    mod._check_watchdog_caps_and_circuit()
    mod._check_voice_wake_pipeline()
    mod._check_no_torch_installed()

    rss_mb = mod._check_integrated_live_rss_mb()
    assert 0.0 < rss_mb <= 384.0
    assert pytest.approx(rss_mb) == rss_mb
