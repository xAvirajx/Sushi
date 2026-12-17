"""Tests for Stage 19 Skydive/Freefall parity benchmark harness."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

import scripts.bench_skydive_parity as bench_mod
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


def test_live_windows_scenarios_do_not_use_offline_demo_sink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEF-15: --live-windows Scenarios 1-3 must execute live paths, never OfflineDemoSink."""
    forbidden_sink = MagicMock(side_effect=AssertionError("OfflineDemoSink used in live mode"))
    monkeypatch.setattr(bench_mod, "OfflineDemoSink", forbidden_sink)

    # Provide lightweight live-windows execution hooks if/when present, or let native run
    assert hasattr(bench_mod, "_execute_live_background_notepad")
    assert hasattr(bench_mod, "_execute_live_drive_navigation")
    assert hasattr(bench_mod, "_execute_live_spotify_gsmtc")

    monkeypatch.setattr(
        bench_mod,
        "_execute_live_background_notepad",
        lambda: (True, "Live Notepad UIA set_value verified", 42.1, 1.8, 3.4, 28.6),
    )
    monkeypatch.setattr(
        bench_mod,
        "_execute_live_drive_navigation",
        lambda: (True, "Live Drive 2-step Notepad verified", 48.0, 21.5, 11.2, 2.4, 19.3, 64.0),
    )
    monkeypatch.setattr(
        bench_mod,
        "_execute_live_spotify_gsmtc",
        lambda: (True, "Live GSMTC probed status=Paused", 0.0, 1.2, 4.5, 17.8),
    )

    run_path, outcomes = run_benchmark(offline=False, runs_dir=tmp_path)
    assert forbidden_sink.call_count == 0
    by_name = {o.name: o for o in outcomes}
    assert by_name["background_notepad_edit"].passed
    assert by_name["background_notepad_edit"].step_record.uia_ms == pytest.approx(42.1)
    assert by_name["background_notepad_edit"].step_record.exec_ms == pytest.approx(28.6)
    assert by_name["drive_multistep_navigation"].passed
    assert by_name["drive_multistep_navigation"].step_record.uia_ms == pytest.approx(48.0)
    assert by_name["drive_multistep_navigation"].step_record.llm_first_line_ms == pytest.approx(2.4)
    assert by_name["spotify_gsmtc_control"].passed
    assert by_name["spotify_gsmtc_control"].step_record.exec_ms == pytest.approx(17.8)
    assert load_run_records(run_path)
