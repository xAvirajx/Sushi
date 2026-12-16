"""Tests for `sushi replay` timing & accuracy replay CLI (`sushi.cli.replay`)."""

from __future__ import annotations

from pathlib import Path

from sushi import main as sushi_main
from sushi.cli.replay import (
    DECISION_P50_TARGET_MS,
    compute_run_summary,
    format_comparison_report,
    format_replay_report,
)
from sushi.telemetry.run_log import RunLogRecorder, RunStepRecord


def _write_sample_run(
    runs_dir: Path,
    run_id: str,
    decision_ms_values: list[float],
    verified_values: list[bool],
    retries_values: list[int] | None = None,
) -> Path:
    rec = RunLogRecorder(runs_dir=runs_dir, run_id=run_id)
    retries_list = retries_values or [0] * len(decision_ms_values)
    for idx, (dec_ms, ok, ret) in enumerate(
        zip(decision_ms_values, verified_values, retries_list, strict=True)
    ):
        rec.record_step(
            RunStepRecord(
                run_id=run_id,
                step_index=idx,
                mode="Background",
                planner_provider="demo",
                planner_model="demo-v1",
                decision_provider="local",
                decision_model="heuristic",
                command_raw=f"click #{idx + 1}",
                target_control_id=f"#{idx + 1}",
                target_app="notepad.exe",
                uia_ms=10.0 + idx,
                capture_ms=2.0,
                som_ms=3.0,
                llm_first_line_ms=80.0 + idx * 5,
                decision_ms=dec_ms,
                exec_ms=15.0 + idx,
                total_step_ms=120.0 + dec_ms,
                safety_verdict="allow",
                verified_bool=ok,
                retries=ret,
                plan_stale_flushed=False,
                aborted_by="none",
                rss_mib=120.0,
            )
        )
    return rec.path


def test_compute_run_summary_and_format_report(tmp_path: Path) -> None:
    run_path = _write_sample_run(
        tmp_path,
        "demo_ok",
        decision_ms_values=[100.0, 200.0, 300.0, 400.0],
        verified_values=[True, True, True, True],
        retries_values=[0, 1, 0, 0],
    )
    from sushi.telemetry.run_log import load_run_records

    records = load_run_records(run_path)
    summary = compute_run_summary(records)
    assert summary["steps"] == 4
    assert summary["success_rate_pct"] == 100.0
    assert summary["recovery_rate_pct"] == 100.0
    assert summary["decision_ms"]["p50"] <= DECISION_P50_TARGET_MS
    assert summary["decision_p50_pass"] is True

    rendered = format_replay_report(run_path, records)
    expected_headers = (
        "Step",
        "Mode",
        "Command",
        "UIA ms",
        "1st-Line ms",
        "Decide ms",
        "Exec ms",
        "Verified",
        "Retries",
        "Safety",
        "RSS",
    )
    for header in expected_headers:
        assert header in rendered
    assert "< 750" in rendered


def test_compare_runs_detects_latency_and_accuracy_regression(tmp_path: Path) -> None:
    path_a = _write_sample_run(
        tmp_path,
        "run_a",
        decision_ms_values=[150.0, 160.0],
        verified_values=[True, True],
    )
    path_b = _write_sample_run(
        tmp_path,
        "run_b",
        decision_ms_values=[800.0, 900.0],
        verified_values=[True, False],
    )
    from sushi.telemetry.run_log import load_run_records

    diff_text = format_comparison_report(
        path_a,
        load_run_records(path_a),
        path_b,
        load_run_records(path_b),
    )
    assert "run_a" in diff_text
    assert "run_b" in diff_text
    assert "REGRESSION" in diff_text


def test_sushi_replay_cli_latest_and_compare(tmp_path: Path, capsys: object) -> None:
    _write_sample_run(tmp_path, "first", [120.0], [True])
    _write_sample_run(tmp_path, "second", [140.0], [True])

    rc_latest = sushi_main(["replay", "--latest", "--runs-dir", str(tmp_path)])
    assert rc_latest == 0
    out_latest = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "second" in out_latest

    rc_cmp = sushi_main(["replay", "--compare", "first", "second", "--runs-dir", str(tmp_path)])
    assert rc_cmp == 0
    out_cmp = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "first" in out_cmp and "second" in out_cmp
