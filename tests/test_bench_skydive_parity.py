"""Tests for Stage 19 Skydive/Freefall parity benchmark harness."""

from __future__ import annotations

from pathlib import Path

from scripts.bench_skydive_parity import SCENARIO_NAMES, run_benchmark
from sushi.telemetry.run_log import load_run_records


def test_offline_parity_benchmark_passes_all_six_scenarios(tmp_path: Path) -> None:
    run_path, outcomes = run_benchmark(offline=True, runs_dir=tmp_path)
    assert run_path.exists()
    assert [o.name for o in outcomes] == list(SCENARIO_NAMES)
    assert all(o.passed for o in outcomes)

    records = load_run_records(run_path)
    assert len(records) == 6
    assert "my_secret_pw_99" not in run_path.read_text(encoding="utf-8")
