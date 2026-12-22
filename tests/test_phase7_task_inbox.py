"""TDD tests for Phase 7 item #11: BackgroundTaskInbox aggregation service."""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.task_inbox import (
    BackgroundTaskInbox,
    TaskCard,
    TaskInboxSnapshot,
)
from sushi.orchestra.models import OrchestraRunState, OrchestraStage
from sushi.roster.locks import DirectoryWriteLockManager
from sushi.scheduler.personal_cron import PersonalCronEngine


def _make_config(tmp_path: Path, **overrides: Any) -> SushiConfig:
    defaults: dict[str, Any] = {
        "data_dir": tmp_path / "data",
        "config_dir": tmp_path / "cfg",
        "gemini_api_key": "AIzaSyTestSecretKey1234567890",
        "cron_enabled": True,
        "inbox_enabled": True,
    }
    defaults.update(overrides)
    cfg = SushiConfig(**defaults)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.config_dir.mkdir(parents=True, exist_ok=True)
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    return cfg


def _make_memory(cfg: SushiConfig) -> MemoryStore:
    return MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir)


def _iso(offset_seconds: float = 0.0) -> str:
    return (datetime.now(UTC) + timedelta(seconds=offset_seconds)).isoformat()


class _FakeOrchestraEngine:
    def __init__(self, runs: list[OrchestraRunState], *, memory: MemoryStore | None = None) -> None:
        self._runs = runs
        self._memory = memory

    def list_runs(
        self, *, session_id: str | None = None, limit: int = 20
    ) -> list[OrchestraRunState]:
        items = self._runs
        if session_id is not None:
            items = [r for r in items if r.session_id == session_id]
        return items[:limit]


class _FakeInboxService:
    def __init__(self, memory: MemoryStore, *, configured: bool = True) -> None:
        self._memory = memory
        self.is_configured = configured


class _FakeRosterRunner:
    def __init__(
        self,
        memory: MemoryStore,
        lock_manager: DirectoryWriteLockManager | None = None,
    ) -> None:
        self._memory = memory
        self._lock_manager = lock_manager
        self._lock_managers: dict[Path, DirectoryWriteLockManager] = {}


@pytest.mark.asyncio
async def test_empty_inbox_returns_all_quiet() -> None:
    inbox = BackgroundTaskInbox()
    snap = await inbox.snapshot()

    assert isinstance(snap, TaskInboxSnapshot)
    assert snap.cards == []
    assert snap.active_count == 0
    assert snap.summary_text == "All quiet"
    assert snap.degraded_sources == []
    assert snap.generated_at

    serialized = snap.to_dict()
    json.dumps(serialized)
    assert serialized["summary_text"] == "All quiet"
    assert serialized["active_count"] == 0
    assert serialized["cards"] == []
    assert serialized["degraded_sources"] == []


@pytest.mark.asyncio
async def test_orchestra_runs_map_stages_progress_and_redact(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    secret = cfg.gemini_api_key
    runs = [
        OrchestraRunState(
            run_id="run-build",
            session_id="s1",
            goal=f"Build dashboard using Bearer supersecrettoken123 and {secret}",
            workspace_root=str(tmp_path / "ws"),
            stage=OrchestraStage.BUILD,
            status="running",
            attempt=1,
            max_attempts=3,
            updated_at=_iso(-10),
        ),
        OrchestraRunState(
            run_id="run-grill",
            session_id="s1",
            goal="Clarify coffee tracker scope",
            workspace_root=str(tmp_path / "ws"),
            stage=OrchestraStage.AWAITING_GRILL,
            status="paused",
            attempt=1,
            max_attempts=3,
            updated_at=_iso(-20),
        ),
        OrchestraRunState(
            run_id="run-done",
            session_id="s1",
            goal="Finished landing page",
            workspace_root=str(tmp_path / "ws"),
            stage=OrchestraStage.COMPLETED,
            status="completed",
            attempt=2,
            max_attempts=3,
            updated_at=_iso(-5),
        ),
        OrchestraRunState(
            run_id="run-open",
            session_id="s1",
            goal="Blocked UI diff",
            workspace_root=str(tmp_path / "ws"),
            stage=OrchestraStage.CIRCUIT_OPEN,
            status="circuit_open",
            attempt=3,
            max_attempts=3,
            error_code="ORCHESTRA_CIRCUIT_OPEN",
            updated_at=_iso(-30),
        ),
        OrchestraRunState(
            run_id="run-fail",
            session_id="s1",
            goal="Broken pipeline",
            workspace_root=str(tmp_path / "ws"),
            stage=OrchestraStage.FAILED,
            status="failed",
            attempt=1,
            max_attempts=3,
            error_code="ORCHESTRA_RESEARCH_FAILED",
            updated_at=_iso(-40),
        ),
    ]
    inbox = BackgroundTaskInbox(
        orchestra_engine=_FakeOrchestraEngine(runs),
        config=cfg,
    )

    snap = await inbox.snapshot(include_completed=False)
    by_id = {c.card_id: c for c in snap.cards}
    assert "orchestra:run-done" not in by_id
    assert by_id["orchestra:run-build"].status == "running"
    assert by_id["orchestra:run-build"].progress == pytest.approx(0.8)
    assert secret not in by_id["orchestra:run-build"].title
    assert "supersecrettoken123" not in by_id["orchestra:run-build"].title
    assert "[REDACTED]" in by_id["orchestra:run-build"].title
    assert by_id["orchestra:run-grill"].status == "waiting"
    assert by_id["orchestra:run-grill"].action_label == "Answer"
    assert by_id["orchestra:run-open"].status == "paused"
    assert by_id["orchestra:run-fail"].status == "failed"

    snap_all = await inbox.snapshot(include_completed=True)
    assert any(c.card_id == "orchestra:run-done" and c.status == "done" for c in snap_all.cards)


@pytest.mark.asyncio
async def test_roster_locks_and_audit_history(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    mem = _make_memory(cfg)
    try:
        lock_mgr = DirectoryWriteLockManager(workspace_root=tmp_path / "ws")
        runner = _FakeRosterRunner(mem, lock_manager=lock_mgr)
        mem.log_audit(
            "roster_run",
            "researcher",
            {
                "session_id": "s1",
                "model_tier": "fast",
                "provider": "gemini",
                "model": "gemini-2.5-flash",
                "locked_paths": ["notes/out.md"],
            },
        )
        inbox = BackgroundTaskInbox(roster_runner=runner, config=cfg)

        async with lock_mgr.acquire([Path("src/report.md")]):
            snap = await inbox.snapshot(include_completed=False)
            assert any(
                c.source == "roster"
                and c.status == "locked"
                and "src/report.md" in c.detail
                for c in snap.cards
            )

        snap_after = await inbox.snapshot(include_completed=True)
        assert not any(c.status == "locked" for c in snap_after.cards)
        assert any(
            c.source == "roster" and c.status == "done" and "researcher" in c.title.lower()
            for c in snap_after.cards
        )
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_inbox_triage_cards_and_secret_redaction(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    mem = _make_memory(cfg)
    try:
        mem.record_inbox_triage(
            message_id="m-draft",
            sender="boss@example.com",
            subject_redacted="Q4 update Bearer eyJhbGciOiJIUzI1NiJ9.abcdefghij.klmnopqrstuv",
            classification="needs_reply",
            privacy_blocked=False,
            draft_id="draft-1",
        )
        mem.record_inbox_triage(
            message_id="m-priv",
            sender="bank@example.com",
            subject_redacted="OTP is 998877",
            classification="privacy_blocked",
            privacy_blocked=True,
            draft_id=None,
        )
        mem.record_inbox_triage(
            message_id="m-info",
            sender="news@example.com",
            subject_redacted="Weekly digest",
            classification="info",
            privacy_blocked=False,
            draft_id=None,
        )

        inbox = BackgroundTaskInbox(
            inbox_service=_FakeInboxService(mem),
            config=cfg,
        )
        snap = await inbox.snapshot(include_completed=False)
        by_id = {c.card_id: c for c in snap.cards}

        assert by_id["inbox:m-draft"].status == "waiting"
        assert by_id["inbox:m-draft"].badge == "Draft"
        assert "eyJhbGciOiJIUzI1NiJ9" not in by_id["inbox:m-draft"].detail
        assert "[REDACTED]" in by_id["inbox:m-draft"].detail
        assert by_id["inbox:m-priv"].status == "paused"
        assert "998877" not in by_id["inbox:m-priv"].detail
        assert "inbox:m-info" not in by_id

        snap_all = await inbox.snapshot(include_completed=True)
        assert any(c.card_id == "inbox:m-info" and c.status == "done" for c in snap_all.cards)
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_personal_cron_jobs_surface_running_failed_paused_queued(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    mem = _make_memory(cfg)
    try:
        cron = PersonalCronEngine(config=cfg, memory=mem)
        cron.register_job(
            job_id="job_run",
            name="Morning Brief",
            schedule="daily at 8:30am",
            prompt="Brief with sk-1234567890abcdefghijklmno",
            enabled=True,
        )
        mem.record_cron_run("job_run", next_run_at=_iso(3600), last_status="running")

        cron.register_job(
            job_id="job_fail",
            name="Weekly Sync",
            schedule="0 * * * *",
            prompt="Sync",
            enabled=True,
        )
        mem.record_cron_run("job_fail", next_run_at=_iso(3600), last_status="failed")

        cron.register_job(
            job_id="job_paused",
            name="Paused Audit",
            schedule="0 9 1 * *",
            prompt="Audit",
            enabled=False,
        )

        cron.register_job(
            job_id="job_queued",
            name="Evening Recap",
            schedule="daily at 7pm",
            prompt="Recap",
            enabled=True,
        )

        inbox = BackgroundTaskInbox(personal_cron=cron, config=cfg)
        snap = await inbox.snapshot()
        by_id = {c.card_id: c for c in snap.cards}

        assert by_id["cron:job_run"].status == "running"
        assert "sk-1234567890" not in by_id["cron:job_run"].detail
        assert by_id["cron:job_fail"].status == "failed"
        assert by_id["cron:job_paused"].status == "paused"
        assert by_id["cron:job_queued"].status == "queued"
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_voice_delegation_overlay_and_summary_text(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    mem = _make_memory(cfg)
    try:
        mem.record_inbox_triage(
            message_id="m-1",
            sender="alice@example.com",
            subject_redacted="Launch note",
            classification="needs_reply",
            privacy_blocked=False,
            draft_id="d-1",
        )
        inbox = BackgroundTaskInbox(
            inbox_service=_FakeInboxService(mem),
            config=cfg,
            max_ephemeral=3,
        )
        card = inbox.track_voice_delegation(
            "Researcher",
            source="roster",
            status="running",
            detail="Checking benchmarks with sk-1234567890abcdefghijklmno",
        )
        assert isinstance(card, TaskCard)
        assert "sk-1234567890" not in card.detail
        assert "[REDACTED]" in card.detail

        snap = await inbox.snapshot()
        assert snap.active_count == 2
        assert snap.summary_text == "Researcher running · 1 draft waiting"
        assert snap.cards[0].card_id == card.card_id

        # Update existing card in-place
        updated = inbox.track_voice_delegation(
            "Researcher",
            card_id=card.card_id,
            source="roster",
            status="done",
            detail="Complete",
        )
        assert updated.card_id == card.card_id
        snap2 = await inbox.snapshot(include_completed=False)
        assert snap2.active_count == 1
        assert snap2.summary_text == "1 draft waiting"

        # Ring buffer eviction
        for i in range(5):
            inbox.track_voice_delegation(f"Voice {i}", status="running")
        voice_cards = await inbox.list_by_source("roster")
        assert len(voice_cards) == 3
        assert {c.title for c in voice_cards} == {"Voice 2", "Voice 3", "Voice 4"}
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_calm_first_sorting_limit_and_source_filter(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    mem = _make_memory(cfg)
    try:
        lock_mgr = DirectoryWriteLockManager(workspace_root=tmp_path / "ws")
        runner = _FakeRosterRunner(mem, lock_manager=lock_mgr)
        runs = [
            OrchestraRunState(
                run_id="r-old-run",
                session_id="s1",
                goal="Older run",
                workspace_root=str(tmp_path / "ws"),
                stage=OrchestraStage.BUILD,
                status="running",
                attempt=1,
                max_attempts=3,
                updated_at=_iso(-100),
            ),
            OrchestraRunState(
                run_id="r-new-run",
                session_id="s1",
                goal="Newer run",
                workspace_root=str(tmp_path / "ws"),
                stage=OrchestraStage.RESEARCH,
                status="running",
                attempt=1,
                max_attempts=3,
                updated_at=_iso(-10),
            ),
            OrchestraRunState(
                run_id="r-fail",
                session_id="s1",
                goal="Failed run",
                workspace_root=str(tmp_path / "ws"),
                stage=OrchestraStage.FAILED,
                status="failed",
                attempt=1,
                max_attempts=3,
                updated_at=_iso(-5),
            ),
            OrchestraRunState(
                run_id="r-done",
                session_id="s1",
                goal="Done run",
                workspace_root=str(tmp_path / "ws"),
                stage=OrchestraStage.COMPLETED,
                status="completed",
                attempt=1,
                max_attempts=3,
                updated_at=_iso(-1),
            ),
        ]
        mem.record_inbox_triage(
            message_id="m-wait",
            sender="carol@example.com",
            subject_redacted="Review draft",
            classification="needs_reply",
            privacy_blocked=False,
            draft_id="d-9",
        )
        cron = PersonalCronEngine(config=cfg, memory=mem)
        cron.register_job(
            job_id="j-q",
            name="Nightly Summary",
            schedule="daily at 9pm",
            prompt="Summarize",
            enabled=True,
        )

        inbox = BackgroundTaskInbox(
            orchestra_engine=_FakeOrchestraEngine(runs),
            roster_runner=runner,
            inbox_service=_FakeInboxService(mem),
            personal_cron=cron,
            config=cfg,
        )

        async with lock_mgr.acquire([Path("docs/spec.md")]):
            snap = await inbox.snapshot(include_completed=True, limit=10)
            statuses = [c.status for c in snap.cards]
            assert statuses == [
                "running",
                "running",
                "locked",
                "waiting",
                "queued",
                "failed",
                "done",
            ]
            assert snap.cards[0].card_id == "orchestra:r-new-run"
            assert snap.cards[1].card_id == "orchestra:r-old-run"

            limited = await inbox.snapshot(include_completed=True, limit=3)
            assert len(limited.cards) == 3
            assert limited.active_count == 4  # counted before truncation

            orch_only = await inbox.snapshot(source="orchestra", include_completed=True)
            assert all(c.source == "orchestra" for c in orch_only.cards)

            with pytest.raises(ValueError, match="Unknown task source"):
                await inbox.list_by_source("invalid")  # type: ignore[arg-type]
    finally:
        mem.close()


@pytest.mark.asyncio
async def test_slow_and_failing_sources_degrade_gracefully(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def _slow_list_runs(*, session_id: str | None = None, limit: int = 20) -> list[Any]:
        time.sleep(0.4)
        return []

    def _boom_list_triage(*, limit: int = 50) -> list[Any]:
        raise RuntimeError("sqlite disk error Bearer topsecrettoken999")

    slow_orch = SimpleNamespace(list_runs=_slow_list_runs)
    failing_inbox = SimpleNamespace(
        _memory=SimpleNamespace(list_inbox_triage=_boom_list_triage),
        is_configured=True,
    )

    inbox = BackgroundTaskInbox(
        orchestra_engine=slow_orch,
        inbox_service=failing_inbox,
        source_timeout_seconds=0.05,
    )
    inbox.track_voice_delegation("Researcher", status="running", detail="Live task")

    with caplog.at_level(logging.WARNING):
        snap = await inbox.snapshot()

    assert "orchestra" in snap.degraded_sources
    assert "inbox" in snap.degraded_sources
    assert len(snap.cards) == 1
    assert snap.cards[0].title == "Researcher"
    assert "topsecrettoken999" not in caplog.text
    assert any("task_inbox.source_failed" in rec.message for rec in caplog.records)


@pytest.mark.asyncio
async def test_task_card_to_dict_has_all_required_keys() -> None:
    card = TaskCard(
        card_id="roster:1",
        source="roster",
        title="Researcher",
        status="running",
        progress=0.5,
        detail="Checking sources",
        updated_at=_iso(),
        badge="Voice",
        action_label="View",
        deep_link="/#roster",
        cancelable=False,
    )
    payload = card.to_dict()
    assert set(payload.keys()) == {
        "card_id",
        "source",
        "title",
        "status",
        "progress",
        "detail",
        "updated_at",
        "badge",
        "action_label",
        "deep_link",
        "cancelable",
    }
    assert payload["progress"] == 0.5
    assert payload["cancelable"] is False
