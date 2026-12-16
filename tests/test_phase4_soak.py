"""Red-First tests for Phase 4 Slice 3: accelerated soak & 72h Windows soak runner."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest


async def test_accelerated_soak_passes_adr008_thresholds(tmp_path: Path) -> None:
    """Accelerated multi-cycle soak exercises zero-quota paths and passes ADR-008 thresholds."""
    from scripts.soak_runner import run_accelerated_soak

    telemetry_path = tmp_path / "soak_telemetry.jsonl"
    analysis = await run_accelerated_soak(
        cycles=12,
        telemetry_path=telemetry_path,
        work_dir=tmp_path / "soak_env",
        wal_churn_writes=40,
    )
    assert analysis.ok is True, f"Accelerated soak failed: {analysis.failures}"
    assert analysis.sample_count >= 4
    assert analysis.steady_rss_mb <= 1024.0
    assert analysis.peak_rss_mb < 1536.0
    assert analysis.rss_delta_mb <= 2.0
    assert analysis.max_wal_mb <= 8.0
    assert analysis.handles_delta <= 2
    assert analysis.tasks_delta <= 2
    assert analysis.max_loop_lag_ms < 250.0
    assert telemetry_path.is_file()


def test_soak_telemetry_analyzer_pass_and_failure_detection(tmp_path: Path) -> None:
    """--analyze detects RSS slope, peak RSS, WAL >8MB, handle/task leaks, and loop lag."""
    from scripts.soak_runner import analyze_telemetry_records, main

    # 1. Healthy 72-hour synthetic telemetry (slope ~0.1 MB/hr <= 0.5, WAL <= 8 MB, lag < 250 ms)
    healthy: list[dict[str, Any]] = []
    for hour in range(0, 73, 6):
        healthy.append(
            {
                "timestamp": f"2026-12-0{(hour // 24) + 1}T{hour % 24:02d}:00:00+00:00",
                "elapsed_s": float(hour * 3600),
                "rss_mb": 110.0 + (0.1 * hour),
                "vms_mb": 220.0,
                "db_mb": 4.0,
                "wal_mb": 1.5,
                "open_handles": 45 + (hour % 2),
                "asyncio_tasks": 4,
                "loop_lag_ms": 8.0,
            }
        )
    ok_res = analyze_telemetry_records(healthy, warmup_s=900.0, accelerated=False)
    assert ok_res.ok is True
    assert ok_res.rss_slope_mb_per_hr <= 0.5

    healthy_file = tmp_path / "healthy.jsonl"
    healthy_file.write_text("\n".join(json.dumps(r) for r in healthy) + "\n", encoding="utf-8")
    assert main(["--analyze", str(healthy_file)]) == 0

    # 2. Failing telemetry: RSS leak slope (> 0.5 MB/hr), WAL > 8 MB, handle leak, loop lag
    leaky = [
        {
            "timestamp": "2026-12-01T00:00:00+00:00",
            "elapsed_s": 0.0,
            "rss_mb": 110.0,
            "vms_mb": 220.0,
            "db_mb": 4.0,
            "wal_mb": 1.0,
            "open_handles": 40,
            "asyncio_tasks": 4,
            "loop_lag_ms": 5.0,
        },
        {
            "timestamp": "2026-12-01T01:00:00+00:00",
            "elapsed_s": 3600.0,
            "rss_mb": 112.0,
            "vms_mb": 220.0,
            "db_mb": 4.0,
            "wal_mb": 1.0,
            "open_handles": 40,
            "asyncio_tasks": 4,
            "loop_lag_ms": 5.0,
        },
        {
            "timestamp": "2026-12-01T10:00:00+00:00",
            "elapsed_s": 36_000.0,
            "rss_mb": 140.0,
            "vms_mb": 260.0,
            "db_mb": 6.0,
            "wal_mb": 10.5,
            "open_handles": 52,
            "asyncio_tasks": 10,
            "loop_lag_ms": 310.0,
        },
    ]
    bad_res = analyze_telemetry_records(leaky, warmup_s=900.0, accelerated=False)
    assert bad_res.ok is False
    joined_failures = " | ".join(bad_res.failures).lower()
    assert "slope" in joined_failures
    assert "wal" in joined_failures
    assert "handle" in joined_failures
    assert "task" in joined_failures
    assert "lag" in joined_failures

    leaky_file = tmp_path / "leaky.jsonl"
    leaky_file.write_text("\n".join(json.dumps(r) for r in leaky) + "\n", encoding="utf-8")
    assert main(["--analyze", str(leaky_file)]) == 1


async def test_soak_chaos_drill_recovers_from_500mb_spike_and_preserves_db_integrity(
    tmp_path: Path,
) -> None:
    """--chaos-drill triggers >=500MB watchdog kill, ntfy P5 alert, recovery & integrity_check."""
    from scripts.soak_runner import run_chaos_drill

    result = await run_chaos_drill(work_dir=tmp_path / "chaos")
    assert result["ok"] is True
    assert int(result["hard_kills"]) >= 1
    assert int(result["alerts_sent"]) >= 1
    assert result["recovered"] is True
    assert result["integrity_ok"] is True


def test_soak_runner_cli_rotates_jsonl_and_runs_chaos_drill(tmp_path: Path) -> None:
    """Rotating JSONL writer bounds log size and CLI --chaos-drill exits 0 cleanly."""
    from scripts.soak_runner import RotatingJsonlWriter, main

    log_path = tmp_path / "telemetry.jsonl"
    writer = RotatingJsonlWriter(log_path, max_bytes=300, backup_count=2)
    try:
        for idx in range(15):
            writer.write_record({"seq": idx, "payload": "x" * 60})
    finally:
        writer.close()

    assert log_path.is_file()
    assert (tmp_path / "telemetry.jsonl.1").is_file()
    assert not (tmp_path / "telemetry.jsonl.3").is_file()

    rc = main(["--chaos-drill", "--telemetry-path", str(tmp_path / "chaos.jsonl")])
    assert rc == 0


def test_soak_runner_rejects_empty_telemetry_file(tmp_path: Path) -> None:
    """Analyzing an empty JSONL file returns FAIL cleanly without crashing."""
    from scripts.soak_runner import main

    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    assert main(["--analyze", str(empty)]) == 1
    with pytest.raises(FileNotFoundError):
        main(["--analyze", str(tmp_path / "missing.jsonl")])


def test_soak_analyzer_respects_live_mode_and_server_exposes_child_tasks(
    tmp_path: Path,
) -> None:
    """Live telemetry (<1h aborted run) uses live slope mode, and /api/health reports tasks."""
    from scripts.soak_runner import analyze_telemetry_records
    from sushi.core.config import SushiConfig
    from sushi.core.memory import MemoryStore
    from sushi.server.app import create_app

    # Aborted short live run (<1h) with 3.0 MB leak (>0.5 MB/hr slope) MUST NOT silently pass
    short_live_leaky = [
        {
            "timestamp": "2026-12-01T00:00:00+00:00",
            "mode": "live",
            "elapsed_s": 0.0,
            "rss_mb": 100.0,
            "vms_mb": 200.0,
            "db_mb": 2.0,
            "wal_mb": 0.5,
            "open_handles": 30,
            "asyncio_tasks": 3,
            "loop_lag_ms": 5.0,
        },
        {
            "timestamp": "2026-12-01T00:30:00+00:00",
            "mode": "live",
            "elapsed_s": 1800.0,
            "rss_mb": 101.8,  # +3.6 MB/hr slope, <= 2.0 MB delta
            "vms_mb": 200.0,
            "db_mb": 2.0,
            "wal_mb": 0.5,
            "open_handles": 30,
            "asyncio_tasks": 3,
            "loop_lag_ms": 5.0,
        },
    ]
    res = analyze_telemetry_records(short_live_leaky, warmup_s=0.0)
    assert res.ok is False
    assert any("slope" in msg.lower() for msg in res.failures)

    # /api/health reports integer asyncio_tasks from the server's own event loop
    from fastapi.testclient import TestClient

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir()
    (cfg_dir / "SOUL.md").write_text("# SOUL\nSushi", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    cfg = SushiConfig(app_secret="soak-health-secret", data_dir=data_dir, config_dir=cfg_dir)
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    app = create_app(cfg, memory=mem)
    try:
        with TestClient(app) as tc:
            body = tc.get("/api/health").json()
            assert isinstance(body.get("asyncio_tasks"), int)
            assert body["asyncio_tasks"] >= 1
    finally:
        mem.close()

    # run_live_soak must run child via WatchdogSupervisor without opening competing MemoryStore
    runner_src = (Path(__file__).resolve().parent.parent / "scripts" / "soak_runner.py").read_text(
        encoding="utf-8"
    )
    live_section = runner_src.split("async def run_live_soak", 1)[1].split(
        "async def run_chaos_drill", 1
    )[0]
    assert "WatchdogSupervisor" in live_section
    assert "observer_mem = MemoryStore" not in live_section
