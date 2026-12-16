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
    assert 0.0 < rss_mb <= 1024.0


def test_download_silero_vad_enforces_expected_sha256(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """download_silero_vad rejects hash mismatches and deletes invalid payload."""
    import hashlib

    import httpx

    import scripts.download_silero_vad as dl_mod

    good_bytes = b"valid-onnx-model-" * 10_000
    good_sha = hashlib.sha256(good_bytes).hexdigest()

    class _FakeClient:
        def __init__(self, **_kw: object) -> None:
            pass

        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

        def get(self, _url: str) -> httpx.Response:
            return httpx.Response(200, content=good_bytes, request=httpx.Request("GET", _url))

    monkeypatch.setattr(dl_mod.httpx, "Client", _FakeClient)

    dest_bad = tmp_path / "bad.onnx"
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        dl_mod.download_silero_vad(dest_bad, expected_sha256="0" * 64)
    assert not dest_bad.exists()

    dest_ok = tmp_path / "ok.onnx"
    dl_mod.download_silero_vad(dest_ok, expected_sha256=good_sha)
    assert dest_ok.is_file()
