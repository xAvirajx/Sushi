"""TDD tests for Phase 8 (#16): natural-language bar scheduling with Red gate for mutations."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from sushi.body.fast_path import FastPathRouter
from sushi.body.safety import ApprovalDeniedError, SafetyGate, SafetyTier
from sushi.core.config import load_config
from sushi.core.memory import MemoryStore

IST = timezone(timedelta(hours=5, minutes=30), name="Asia/Kolkata")


def _make_memory(tmp_path: Path, now_dt: datetime | None = None) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nHelpful", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    clock = (lambda: now_dt) if now_dt is not None else (lambda: datetime.now(UTC))
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path, now_fn=clock)


def test_parse_nl_schedule_covers_one_shot_recurring_and_triggers() -> None:
    """Parser handles 'At 3 pm, ...', recurring phrases, and event trigger phrases."""
    from sushi.scheduler.nl_schedule import parse_nl_schedule

    base_ist = datetime(2026, 12, 19, 10, 0, tzinfo=IST)

    p1 = parse_nl_schedule("At 3 pm, tidy my downloads", now=base_ist, timezone_name="Asia/Kolkata")
    assert p1 is not None
    assert p1.kind == "cron"
    assert p1.schedule_expr == "0 15 * * *"
    assert p1.task_text == "tidy my downloads"
    assert p1.one_shot is True
    assert p1.mutating is True

    # Already past 3 pm -> schedules for next day
    late_ist = datetime(2026, 12, 19, 17, 0, tzinfo=IST)
    p1_next = parse_nl_schedule(
        "At 3 pm, tidy my downloads", now=late_ist, timezone_name="Asia/Kolkata"
    )
    assert p1_next is not None
    assert datetime.fromisoformat(p1_next.next_run_iso).astimezone(IST).day == 20

    # Recurring read-only reminder
    p2 = parse_nl_schedule(
        "Every weekday at 9:30 am, check my calendar",
        now=base_ist,
        timezone_name="Asia/Kolkata",
    )
    assert p2 is not None
    assert p2.kind == "cron"
    assert p2.schedule_expr == "30 9 * * 1-5"
    assert p2.one_shot is False
    assert p2.mutating is False

    # Interval schedule
    p3 = parse_nl_schedule(
        "Every 30 minutes, check my inbox",
        now=base_ist,
        timezone_name="Asia/Kolkata",
    )
    assert p3 is not None
    assert p3.kind == "cron"
    assert p3.schedule_expr == "interval:1800"
    assert p3.mutating is False

    # Event trigger routed to local_triggers.py
    p4 = parse_nl_schedule(
        "Remind me when this copy finishes",
        now=base_ist,
        timezone_name="Asia/Kolkata",
    )
    assert p4 is not None
    assert p4.kind == "trigger"
    assert p4.trigger_event == "copy_complete"
    assert p4.mutating is False

    # Non-schedule text returns None
    assert parse_nl_schedule("what is the weather today", now=base_ist) is None
    assert parse_nl_schedule("open notepad", now=base_ist) is None


async def test_fast_path_schedules_read_only_reminder_and_event_trigger(tmp_path: Path) -> None:
    """Read-only NL schedule phrases register in PersonalCronEngine / LocalTriggerEngine."""
    from sushi.scheduler.local_triggers import LocalTriggerEngine
    from sushi.scheduler.personal_cron import PersonalCronEngine

    now_ist = datetime(2026, 12, 19, 10, 0, tzinfo=IST)
    mem = _make_memory(tmp_path, now_dt=now_ist)
    try:
        cfg = load_config(env_file=tmp_path / "missing.env", environ={})
        gate = SafetyGate(mem)
        cron = PersonalCronEngine(config=cfg, memory=mem, now_fn=lambda: now_ist)
        triggers = LocalTriggerEngine(config=cfg, memory=mem, now_fn=lambda: now_ist)

        router = FastPathRouter(
            safety_gate=gate,
            on_schedule_cron=lambda spec: cron.register_job(
                job_id=spec.suggested_id,
                name=spec.task_text[:60],
                schedule=spec.schedule_expr,
                prompt=spec.task_text,
                timezone_name=spec.timezone_name,
                next_run_at=datetime.fromisoformat(spec.next_run_iso),
            ),
            on_schedule_trigger=lambda spec: triggers.register_event_trigger(
                rule_id=spec.suggested_id,
                source="local_event",
                event_type=spec.trigger_event,
                action_prompt=spec.task_text,
            ),
        )

        res1 = await router.handle("Remind me at 4 pm to review notes")
        assert res1.matched is True
        assert res1.intent == "schedule_cron"
        assert res1.tier in (SafetyTier.GREEN, SafetyTier.YELLOW)
        jobs = mem.list_cron_jobs()
        assert len(jobs) == 1
        assert "review notes" in jobs[0].prompt.lower()

        res2 = await router.handle("Remind me when this copy finishes")
        assert res2.matched is True
        assert res2.intent == "schedule_trigger"
        rules = mem.list_trigger_rules(source="local_event", enabled_only=True)
        assert len(rules) == 1
        assert rules[0].match_criteria.get("event_type") == "copy_complete"
    finally:
        mem.close()


async def test_mutating_nl_schedule_is_red_gated_and_blocked_on_deny(tmp_path: Path) -> None:
    """'At 3 pm, tidy my downloads' MUST require Red approval before creating any cron job."""
    from sushi.scheduler.personal_cron import PersonalCronEngine

    now_ist = datetime(2026, 12, 19, 10, 0, tzinfo=IST)
    mem = _make_memory(tmp_path, now_dt=now_ist)
    try:
        cfg = load_config(env_file=tmp_path / "missing.env", environ={})
        seen_tiers: list[SafetyTier] = []

        async def _on_req(ev: dict[str, Any]) -> None:
            seen_tiers.append(SafetyTier(str(ev["tier"])))
            mem.resolve_approval(str(ev["request_id"]), decision="deny")

        gate = SafetyGate(mem, on_approval_request=_on_req)
        cron = PersonalCronEngine(config=cfg, memory=mem, now_fn=lambda: now_ist)

        router = FastPathRouter(
            safety_gate=gate,
            on_schedule_cron=lambda spec: cron.register_job(
                job_id=spec.suggested_id,
                name=spec.task_text[:60],
                schedule=spec.schedule_expr,
                prompt=spec.task_text,
                timezone_name=spec.timezone_name,
                next_run_at=datetime.fromisoformat(spec.next_run_iso),
            ),
        )

        with pytest.raises(ApprovalDeniedError):
            await router.handle("At 3 pm, tidy my downloads")

        assert seen_tiers == [SafetyTier.RED]
        assert mem.list_cron_jobs() == []
    finally:
        mem.close()


async def test_mutating_nl_schedule_registers_when_red_approved(tmp_path: Path) -> None:
    """Approved Red-tier mutating NL schedule persists cleanly to cron_jobs."""
    from sushi.scheduler.personal_cron import PersonalCronEngine

    now_ist = datetime(2026, 12, 19, 10, 0, tzinfo=IST)
    mem = _make_memory(tmp_path, now_dt=now_ist)
    try:
        cfg = load_config(env_file=tmp_path / "missing.env", environ={})

        async def _on_req(ev: dict[str, Any]) -> None:
            mem.resolve_approval(str(ev["request_id"]), decision="approve")

        gate = SafetyGate(mem, on_approval_request=_on_req)
        cron = PersonalCronEngine(config=cfg, memory=mem, now_fn=lambda: now_ist)

        router = FastPathRouter(
            safety_gate=gate,
            on_schedule_cron=lambda spec: cron.register_job(
                job_id=spec.suggested_id,
                name=spec.task_text[:60],
                schedule=spec.schedule_expr,
                prompt=spec.task_text,
                timezone_name=spec.timezone_name,
                next_run_at=datetime.fromisoformat(spec.next_run_iso),
            ),
        )

        res = await router.handle("At 3 pm, tidy my downloads")
        assert res.matched is True
        assert res.intent == "schedule_cron"
        assert res.tier == SafetyTier.RED
        jobs = mem.list_cron_jobs()
        assert len(jobs) == 1
        assert jobs[0].cron_expr == "0 15 * * *"
        assert "tidy my downloads" in jobs[0].prompt.lower()
    finally:
        mem.close()


def test_personal_cron_supports_at_time_spec() -> None:
    """parse_schedule_spec also accepts 'at 3 pm' and 'at 15:30' directly."""
    from sushi.scheduler.personal_cron import parse_schedule_spec

    assert parse_schedule_spec("at 3 pm").cron_expr == "0 15 * * *"
    assert parse_schedule_spec("at 15:30").cron_expr == "30 15 * * *"
    assert parse_schedule_spec("tomorrow at 9:15 am").cron_expr == "15 9 * * *"
