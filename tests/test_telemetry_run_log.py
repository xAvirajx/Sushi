"""Tests for structured local run telemetry recorder (`sushi.telemetry.run_log`)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from sushi.telemetry.run_log import (
    DEFAULT_MAX_RUNS,
    REQUIRED_STEP_FIELDS,
    RunLogRecorder,
    RunStepRecord,
    load_run_records,
    resolve_run_file,
    scrub_command_raw,
)


def test_scrub_command_raw_redacts_passwords_and_tokens() -> None:
    raw = 'type_text "password=my_super_secret_123" token=AIzaSyDummyKey1234567890123456'
    scrubbed = scrub_command_raw(raw)
    assert "my_super_secret_123" not in scrubbed
    assert "AIzaSyDummyKey" not in scrubbed
    assert "[REDACTED]" in scrubbed

    pw_masked = scrub_command_raw("hunter2", is_password=True)
    assert pw_masked == "[REDACTED]"


def test_run_log_recorder_writes_all_required_fields(tmp_path: Path) -> None:
    recorder = RunLogRecorder(runs_dir=tmp_path, run_id="stage19test")
    step = RunStepRecord(
        run_id="stage19test",
        step_index=0,
        mode="Background",
        planner_provider="gemini",
        planner_model="gemini-2.5-flash",
        decision_provider="demo",
        decision_model="demo-fast",
        command_raw="type_text #12 password=topsecretpass",
        target_control_id="#12",
        target_app="notepad.exe",
        uia_ms=12.5,
        capture_ms=4.0,
        som_ms=3.2,
        llm_first_line_ms=110.0,
        decision_ms=180.4,
        exec_ms=22.1,
        total_step_ms=332.2,
        safety_verdict="allow",
        verified_bool=True,
        retries=0,
        plan_stale_flushed=False,
        aborted_by="none",
        rss_mib=142.5,
    )
    recorder.record_step(step)

    files = list(tmp_path.glob("*.jsonl"))
    assert len(files) == 1
    assert files[0].name.endswith("_stage19test.jsonl")

    lines = files[0].read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    for field in REQUIRED_STEP_FIELDS:
        assert field in payload, f"Missing required field: {field}"
    assert "topsecretpass" not in payload["command_raw"]
    assert payload["safety_verdict"] == "allow"
    assert payload["aborted_by"] == "none"
    assert payload["verified_bool"] is True


def test_run_step_record_validates_verdict_and_aborted_by() -> None:
    with pytest.raises(ValueError, match="safety_verdict"):
        RunStepRecord(
            run_id="r1",
            step_index=0,
            mode="Takeover",
            safety_verdict="invalid_verdict",
        )
    with pytest.raises(ValueError, match="aborted_by"):
        RunStepRecord(
            run_id="r1",
            step_index=0,
            mode="Takeover",
            aborted_by="invalid_reason",
        )


def test_run_log_rotation_keeps_latest_n_runs(tmp_path: Path) -> None:
    assert DEFAULT_MAX_RUNS == 100
    for idx in range(5):
        p = tmp_path / f"20261216_12000{idx}_run{idx}.jsonl"
        p.write_text('{"run_id":"run"}\n', encoding="utf-8")
        # Ensure deterministic mtimes
        os.utime(p, (time.time() - (10 - idx), time.time() - (10 - idx)))

    recorder = RunLogRecorder(runs_dir=tmp_path, run_id="newest", max_runs=3)
    recorder.record_step(
        RunStepRecord(
            run_id="newest",
            step_index=0,
            mode="Background",
        )
    )
    remaining = sorted(p.name for p in tmp_path.glob("*.jsonl"))
    assert len(remaining) == 3
    assert any(name.endswith("_newest.jsonl") for name in remaining)
    assert "20261216_120000_run0.jsonl" not in remaining
    assert "20261216_120001_run1.jsonl" not in remaining


def test_resolve_and_load_run_records(tmp_path: Path) -> None:
    p1 = tmp_path / "20261216_100000_alpha.jsonl"
    p1.write_text(
        json.dumps({"run_id": "alpha", "step_index": 0, "mode": "Background"}) + "\n",
        encoding="utf-8",
    )
    p2 = tmp_path / "20261216_110000_beta.jsonl"
    p2.write_text(
        json.dumps({"run_id": "beta", "step_index": 0, "mode": "Guide"}) + "\n",
        encoding="utf-8",
    )
    os.utime(p1, (1000, 1000))
    os.utime(p2, (2000, 2000))

    assert resolve_run_file(tmp_path, latest=True) == p2
    assert resolve_run_file(tmp_path, run_id="alpha") == p1
    records = load_run_records(p1)
    assert len(records) == 1
    assert records[0]["run_id"] == "alpha"
