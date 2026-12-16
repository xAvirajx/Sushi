"""Tests for `sushi doctor` preflight diagnostic CLI (`sushi.cli.doctor`)."""

from __future__ import annotations

import json
from pathlib import Path

from sushi import main as sushi_main
from sushi.cli.doctor import DoctorCheckResult, format_doctor_table, run_doctor_checks


def test_doctor_checks_return_all_ten_categories(tmp_path: Path) -> None:
    results = run_doctor_checks(env_file=".env", repo_root=Path("."))
    names = [r.name for r in results]
    assert len(results) == 10
    expected = [
        "runtime_packages",
        "rust_sushi_native",
        "uia_com_probe",
        "input_guard_hooks",
        "audio_and_clap_vad",
        "process_memory",
        "tailscale_privacy",
        "providers_and_accounts",
        "agentshield_ast01_skills",
        "mcp_readiness",
    ]
    assert names == expected
    assert all(isinstance(r, DoctorCheckResult) for r in results)


def test_format_doctor_table_contains_status_and_details() -> None:
    sample = [
        DoctorCheckResult(
            name="runtime_packages",
            status="PASS",
            required=True,
            detail="Python 3.14; google-genai=3.7.0",
            duration_ms=4.2,
        )
    ]
    rendered = format_doctor_table(sample, use_color=False)
    assert "runtime_packages" in rendered
    assert "PASS" in rendered
    assert "google-genai=3.7.0" in rendered


def test_sushi_doctor_cli_json_output(capsys: object) -> None:
    rc = sushi_main(["doctor", "--json"])
    assert rc == 0
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    payload = json.loads(captured.out)
    assert payload["ok"] is True
    assert len(payload["checks"]) == 10
