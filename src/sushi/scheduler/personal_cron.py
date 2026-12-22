"""Native ₹0 SQLite-backed Personal Cron Engine (Asia/Kolkata, NL parser, catch-up policy)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sushi.core.config import SushiConfig
from sushi.core.memory import (
    MAX_MEMORY_MD_CHARS,
    MAX_USER_MD_CHARS,
    CronJobRecord,
    MemoryStore,
)
from sushi.core.redaction import redact_secrets

logger = logging.getLogger(__name__)

DEFAULT_TIMEZONE = "Asia/Kolkata"
CATCHUP_WINDOW_SECONDS = 4 * 3600  # 4-hour catch-up window per ADR 011
NORMAL_GRACE_SECONDS = 120.0
_IST_FIXED = timezone(timedelta(hours=5, minutes=30), name="Asia/Kolkata")

_DAY_NAMES: dict[str, int] = {
    "sun": 0,
    "sunday": 0,
    "mon": 1,
    "monday": 1,
    "tue": 2,
    "tuesday": 2,
    "wed": 3,
    "wednesday": 3,
    "thu": 4,
    "thursday": 4,
    "fri": 5,
    "friday": 5,
    "sat": 6,
    "saturday": 6,
}

_TIME_PART_RE = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", re.IGNORECASE)
_INTERVAL_RE = re.compile(
    r"^(?:interval:(\d+)(s|seconds?|secs?|m|minutes?|mins?|h|hours?|hrs?)?|"
    r"every\s+(\d+)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h))$",
    re.IGNORECASE,
)
_DAILY_RE = re.compile(
    r"^(?:daily|every\s+day|every\s+morning)(?:\s+at)?(?:\s+(.+?))?(?:\s+ist)?$",
    re.IGNORECASE,
)
_WEEKDAY_RE = re.compile(
    r"^(?:every\s+weekday|weekdays)(?:\s+at)?(?:\s+(.+?))?(?:\s+ist)?$",
    re.IGNORECASE,
)
_WEEKLY_RE = re.compile(
    r"^(?:weekly(?:\s+on)?|every)\s+"
    r"(sunday|sun|monday|mon|tuesday|tue|wednesday|wed|thursday|thu|friday|fri|saturday|sat)"
    r"(?:\s+(?:at\s+)?(.+?))?(?:\s+ist)?$",
    re.IGNORECASE,
)
_MONTHLY_RE = re.compile(
    r"^monthly(?:\s+on(?:\s+the)?)?\s+(\d{1,2})(?:st|nd|rd|th)?"
    r"(?:\s+(?:at\s+)?(.+?))?(?:\s+ist)?$",
    re.IGNORECASE,
)
_AT_TIME_RE = re.compile(
    r"^(?:tomorrow\s+)?at\s+(.+?)(?:\s+ist)?$",
    re.IGNORECASE,
)


class ScheduleParseError(ValueError):
    """Raised when a cron, interval, or natural-language schedule string is invalid."""


@dataclass(frozen=True, slots=True)
class ParsedSchedule:
    """Normalized cron or interval schedule representation."""

    raw: str
    cron_expr: str | None = None
    interval_seconds: int | None = None

    @property
    def storage_expr(self) -> str:
        """Canonical string persisted in SQLite `cron_jobs.cron_expr`."""
        if self.cron_expr is not None:
            return self.cron_expr
        assert self.interval_seconds is not None
        return f"interval:{self.interval_seconds}"


@dataclass(frozen=True, slots=True)
class TelosDriftReport:
    """Summary emitted by the built-in Monthly TELOS & Memory Drift Audit."""

    summary: str
    soul_chars: int
    user_chars: int
    recent_audit_count: int
    generated_at: str
    memory_chars: int = 0
    blind_spots: tuple[str, ...] = ()


def resolve_timezone(tz_name: str = DEFAULT_TIMEZONE) -> tzinfo:
    """Resolve `tz_name` via `ZoneInfo` with Windows-safe `Asia/Kolkata` & `UTC` fallback."""
    cleaned = tz_name.strip() or DEFAULT_TIMEZONE
    try:
        return ZoneInfo(cleaned)
    except ZoneInfoNotFoundError as exc:
        low = cleaned.lower()
        if low in {"asia/kolkata", "asia/calcutta", "ist"}:
            return _IST_FIXED
        if low in {"utc", "etc/utc"}:
            return UTC
        raise ScheduleParseError(f"Unknown timezone '{tz_name}'.") from exc


def _parse_time_hm(
    raw_time: str | None, *, default_hour: int = 9, default_min: int = 0
) -> tuple[int, int]:
    if not raw_time or not raw_time.strip():
        return default_hour, default_min
    m = _TIME_PART_RE.search(raw_time.strip())
    if not m:
        raise ScheduleParseError(f"Could not parse time '{raw_time}'.")
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    ampm = (m.group(3) or "").lower()
    if ampm == "pm" and hour < 12:
        hour += 12
    elif ampm == "am" and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ScheduleParseError(f"Time out of range in '{raw_time}'.")
    return hour, minute


def _parse_cron_field(
    field: str, min_val: int, max_val: int, *, allow_seven_as_zero: bool = False
) -> set[int]:
    values: set[int] = set()
    for part in field.split(","):
        part = part.strip()
        if not part:
            raise ScheduleParseError(f"Empty cron field segment in '{field}'.")
        step = 1
        if "/" in part:
            base, step_raw = part.split("/", 1)
            try:
                step = int(step_raw)
            except ValueError as exc:
                raise ScheduleParseError(f"Invalid cron step '{part}'.") from exc
            if step <= 0:
                raise ScheduleParseError(f"Cron step must be > 0 in '{part}'.")
        else:
            base = part

        if base == "*":
            lo, hi = min_val, max_val
        elif "-" in base:
            lo_raw, hi_raw = base.split("-", 1)
            try:
                lo, hi = int(lo_raw), int(hi_raw)
            except ValueError as exc:
                raise ScheduleParseError(f"Invalid cron range '{part}'.") from exc
        else:
            try:
                lo = hi = int(base)
            except ValueError as exc:
                raise ScheduleParseError(f"Invalid cron value '{part}'.") from exc

        if lo > hi or lo < min_val or hi > max_val:
            raise ScheduleParseError(
                f"Cron value out of bounds [{min_val}..{max_val}] in '{part}'."
            )
        for val in range(lo, hi + 1, step):
            values.add(0 if (allow_seven_as_zero and val == 7) else val)
    return values


def _parse_five_field_cron(expr: str) -> tuple[set[int], set[int], set[int], set[int], set[int]]:
    fields = expr.split()
    if len(fields) != 5:
        raise ScheduleParseError(f"Expected 5-field cron expression, got '{expr}'.")
    minutes = _parse_cron_field(fields[0], 0, 59)
    hours = _parse_cron_field(fields[1], 0, 23)
    doms = _parse_cron_field(fields[2], 1, 31)
    months = _parse_cron_field(fields[3], 1, 12)
    dows = _parse_cron_field(fields[4], 0, 7, allow_seven_as_zero=True)
    return minutes, hours, doms, months, dows


def parse_schedule_spec(raw: str) -> ParsedSchedule:
    """Parse standard 5-field cron, interval (`every 15 minutes`), or natural language."""
    cleaned = raw.strip()
    if not cleaned:
        raise ScheduleParseError("Schedule expression cannot be empty.")

    # Direct interval
    m_int = _INTERVAL_RE.match(cleaned)
    if m_int:
        qty = int(m_int.group(1) or m_int.group(3))
        unit = (m_int.group(2) or m_int.group(4) or "s").lower()
        if qty <= 0:
            raise ScheduleParseError("Interval quantity must be positive.")
        mult = 1 if unit.startswith("s") else (60 if unit.startswith("m") else 3600)
        return ParsedSchedule(raw=cleaned, interval_seconds=qty * mult)

    # Check 5-field cron directly
    if len(cleaned.split()) == 5:
        try:
            _parse_five_field_cron(cleaned)
            return ParsedSchedule(raw=cleaned, cron_expr=" ".join(cleaned.split()))
        except ScheduleParseError:
            pass

    # Natural language: daily / weekdays / weekly / monthly
    m_daily = _DAILY_RE.match(cleaned)
    if m_daily:
        hour, minute = _parse_time_hm(m_daily.group(1), default_hour=8, default_min=30)
        return ParsedSchedule(raw=cleaned, cron_expr=f"{minute} {hour} * * *")

    m_weekday = _WEEKDAY_RE.match(cleaned)
    if m_weekday:
        hour, minute = _parse_time_hm(m_weekday.group(1), default_hour=8, default_min=30)
        return ParsedSchedule(raw=cleaned, cron_expr=f"{minute} {hour} * * 1-5")

    m_weekly = _WEEKLY_RE.match(cleaned)
    if m_weekly:
        dow = _DAY_NAMES[m_weekly.group(1).lower()]
        hour, minute = _parse_time_hm(m_weekly.group(2), default_hour=9, default_min=0)
        return ParsedSchedule(raw=cleaned, cron_expr=f"{minute} {hour} * * {dow}")

    m_monthly = _MONTHLY_RE.match(cleaned)
    if m_monthly:
        dom = int(m_monthly.group(1))
        if not 1 <= dom <= 31:
            raise ScheduleParseError(f"Monthly day out of range: {dom}.")
        hour, minute = _parse_time_hm(m_monthly.group(2), default_hour=9, default_min=0)
        return ParsedSchedule(raw=cleaned, cron_expr=f"{minute} {hour} {dom} * *")

    m_at = _AT_TIME_RE.match(cleaned)
    if m_at:
        hour, minute = _parse_time_hm(m_at.group(1))
        return ParsedSchedule(raw=cleaned, cron_expr=f"{minute} {hour} * * *")

    raise ScheduleParseError(f"Unrecognized schedule expression '{raw}'.")


def _cron_dow(dt: datetime) -> int:
    # Python weekday(): Mon=0..Sun=6 -> cron DOW: Sun=0, Mon=1..Sat=6
    return (dt.weekday() + 1) % 7


def compute_next_run(
    schedule_expr: str,
    after: datetime,
    *,
    timezone_name: str = DEFAULT_TIMEZONE,
) -> datetime:
    """Compute the next scheduled UTC datetime strictly after `after`."""
    parsed = parse_schedule_spec(schedule_expr)
    base_utc = after.astimezone(UTC) if after.tzinfo else after.replace(tzinfo=UTC)
    if parsed.interval_seconds is not None:
        return base_utc + timedelta(seconds=parsed.interval_seconds)

    assert parsed.cron_expr is not None
    minutes, hours, doms, months, dows = _parse_five_field_cron(parsed.cron_expr)
    tz = resolve_timezone(timezone_name)
    cur = base_utc.astimezone(tz).replace(second=0, microsecond=0) + timedelta(minutes=1)

    for _ in range(400_000):
        if cur.month not in months:
            if cur.month == 12:
                cur = cur.replace(year=cur.year + 1, month=1, day=1, hour=0, minute=0)
            else:
                cur = cur.replace(month=cur.month + 1, day=1, hour=0, minute=0)
            continue
        if cur.day not in doms or _cron_dow(cur) not in dows:
            cur = (cur + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if cur.hour not in hours:
            cur = (cur + timedelta(hours=1)).replace(minute=0)
            continue
        if cur.minute not in minutes:
            cur = cur + timedelta(minutes=1)
            continue
        return cur.astimezone(UTC)

    raise ScheduleParseError(f"Could not find next occurrence within 1 year for '{schedule_expr}'.")


CronJobRunner = Callable[[CronJobRecord, str], Awaitable[str]]


class PersonalCronEngine:
    """Native ₹0 personal cron scheduler backed by SQLite `cron_jobs`."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        memory: MemoryStore,
        job_runner: CronJobRunner | None = None,
        morning_brief_fn: Callable[[], Awaitable[str]] | None = None,
        now_fn: Callable[[], datetime] | None = None,
        poll_interval_s: float = 30.0,
    ) -> None:
        self._config = config
        self._memory = memory
        self._job_runner = job_runner
        self._morning_brief_fn = morning_brief_fn
        self._now = now_fn or (lambda: datetime.now(UTC))
        self._poll_interval_s = max(0.5, float(poll_interval_s))
        self._tick_lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None

    @property
    def is_running(self) -> bool:
        """Return True while the background cron loop task is active."""
        return self._task is not None and not self._task.done()

    def register_job(
        self,
        *,
        job_id: str,
        name: str,
        schedule: str,
        prompt: str,
        catch_up_missed: bool = False,
        enabled: bool = True,
        timezone_name: str = DEFAULT_TIMEZONE,
        next_run_at: datetime | None = None,
    ) -> CronJobRecord:
        """Validate, compile, and persist a personal cron job."""
        parsed = parse_schedule_spec(schedule)
        resolve_timezone(timezone_name)
        now = self._now()
        nxt = next_run_at or compute_next_run(
            parsed.storage_expr, now, timezone_name=timezone_name
        )
        return self._memory.upsert_cron_job(
            job_id=job_id,
            name=name,
            cron_expr=parsed.storage_expr,
            prompt=prompt,
            next_run_at=nxt.astimezone(UTC).isoformat(),
            catch_up_missed=catch_up_missed,
            enabled=enabled,
            timezone_name=timezone_name,
        )

    def ensure_builtin_jobs(self) -> None:
        """Seed built-in 8:30 AM IST Morning Brief & Monthly TELOS Drift Audit if missing."""
        if self._memory.get_cron_job("morning_brief") is None:
            self.register_job(
                job_id="morning_brief",
                name="Daily Morning Brief",
                schedule=self._config.morning_brief_cron,
                prompt=(
                    "Generate the 8:30 AM IST Morning Brief summarizing Google Calendar, "
                    "Gmail triage, pending tasks, and Sushi system health."
                ),
                catch_up_missed=True,
                enabled=True,
                timezone_name=DEFAULT_TIMEZONE,
            )
        if self._memory.get_cron_job("telos_drift_audit") is None:
            self.register_job(
                job_id="telos_drift_audit",
                name="Monthly TELOS & Memory Drift Audit",
                schedule="0 9 1 * *",
                prompt=(
                    "Audit recent user/agent actions against SOUL.md and USER.md TELOS goals; "
                    "surface drift or stale memory observations without unapproved Tier-3 writes."
                ),
                catch_up_missed=False,
                enabled=True,
                timezone_name=DEFAULT_TIMEZONE,
            )

    async def run_telos_drift_audit(self) -> TelosDriftReport:
        """Run the built-in TELOS Blind-Spot & Drift Audit without mutating Tier-3 Markdown."""
        now_dt = self._now()
        soul_path = self._config.config_dir / "SOUL.md"
        user_path = self._config.data_dir / "USER.md"
        mem_path = self._config.data_dir / "MEMORY.md"
        soul_text = soul_path.read_text(encoding="utf-8") if soul_path.is_file() else ""
        user_text = user_path.read_text(encoding="utf-8") if user_path.is_file() else ""
        mem_text = mem_path.read_text(encoding="utf-8") if mem_path.is_file() else ""
        since_iso = (now_dt - timedelta(days=30)).astimezone(UTC).isoformat()
        recent_audits = self._memory.count_recent_audit_events(since_iso=since_iso)

        recent_obs = self._memory.list_recent_observations(limit=50)
        obs_corpus = " ".join(f"{o.title} {o.snippet}" for o in recent_obs).lower()

        blind_spots: list[str] = []
        if len(user_text) > MAX_USER_MD_CHARS:
            blind_spots.append(
                f"USER.md exceeds {MAX_USER_MD_CHARS} char cap ({len(user_text)} chars)."
            )
        if len(mem_text) > MAX_MEMORY_MD_CHARS:
            blind_spots.append(
                f"MEMORY.md exceeds {MAX_MEMORY_MD_CHARS} char cap ({len(mem_text)} chars)."
            )

        for raw_line in user_text.splitlines():
            stripped = raw_line.strip()
            if not stripped.startswith("-"):
                continue
            goal_text = stripped.lstrip("-").strip()
            if not goal_text or len(goal_text) < 4:
                continue
            keywords = [
                w.lower()
                for w in re.findall(r"[A-Za-z]{4,}", goal_text)
                if w.lower() not in {"goal", "keep", "with", "that", "this", "from", "under"}
            ]
            if keywords and not any(kw in obs_corpus for kw in keywords):
                blind_spots.append(f"Unobserved TELOS item: {goal_text[:100]}")

        bs_note = f" BlindSpots={len(blind_spots)}." if blind_spots else " BlindSpots=0."
        summary = (
            f"Monthly TELOS & Memory Drift Audit ({now_dt.date().isoformat()}): "
            f"SOUL={len(soul_text)} chars, USER={len(user_text)}/{MAX_USER_MD_CHARS} chars, "
            f"MEMORY={len(mem_text)}/{MAX_MEMORY_MD_CHARS} chars, "
            f"audit_events_30d={recent_audits}.{bs_note} "
            "Tier-3 Markdown unchanged (write_approval=true)."
        )
        self._memory.log_audit(
            "telos_drift_audit",
            "personal_cron",
            {
                "soul_chars": len(soul_text),
                "user_chars": len(user_text),
                "memory_chars": len(mem_text),
                "recent_audit_count": recent_audits,
                "blind_spots": blind_spots[:10],
            },
        )
        return TelosDriftReport(
            summary=summary,
            soul_chars=len(soul_text),
            user_chars=len(user_text),
            recent_audit_count=recent_audits,
            generated_at=now_dt.astimezone(UTC).isoformat(),
            memory_chars=len(mem_text),
            blind_spots=tuple(blind_spots),
        )

    def _build_isolated_context(self, job: CronJobRecord) -> str:
        soul_path = self._config.config_dir / "SOUL.md"
        user_path = self._config.data_dir / "USER.md"
        soul = soul_path.read_text(encoding="utf-8") if soul_path.is_file() else ""
        user = user_path.read_text(encoding="utf-8") if user_path.is_file() else ""
        return (
            f"[Isolated Personal Cron Context: {job.job_id}]\n"
            f"{soul[:1200]}\n{user[:1200]}\n\nTask: {job.prompt}"
        ).strip()

    async def _execute_job(self, job: CronJobRecord) -> str:
        if job.job_id == "morning_brief" and self._morning_brief_fn is not None:
            return await self._morning_brief_fn()
        if job.job_id == "telos_drift_audit" and self._job_runner is None:
            report = await self.run_telos_drift_audit()
            return report.summary
        if self._job_runner is not None:
            isolated_ctx = self._build_isolated_context(job)
            return await self._job_runner(job, isolated_ctx)
        self._memory.log_audit(
            "personal_cron_executed",
            "personal_cron",
            {"job_id": job.job_id, "name": job.name},
        )
        return f"Executed cron job '{job.name}'."

    async def run_pending_once(self) -> dict[str, str]:
        """Evaluate all enabled jobs against `now()`, applying catch-up vs skip policy."""
        async with self._tick_lock:
            now = self._now()
            now_utc = now.astimezone(UTC) if now.tzinfo else now.replace(tzinfo=UTC)
            outcomes: dict[str, str] = {}
            for job in self._memory.list_cron_jobs(enabled_only=True):
                due_dt = datetime.fromisoformat(job.next_run_at)
                if due_dt.tzinfo is None:
                    due_dt = due_dt.replace(tzinfo=UTC)
                if now_utc < due_dt:
                    continue

                missed_s = (now_utc - due_dt).total_seconds()
                next_dt = compute_next_run(
                    job.cron_expr, now_utc, timezone_name=job.timezone
                )
                next_iso = next_dt.astimezone(UTC).isoformat()

                if not job.catch_up_missed and missed_s > NORMAL_GRACE_SECONDS:
                    self._memory.record_cron_run(
                        job.job_id, next_run_at=next_iso, last_status="skipped_missed"
                    )
                    outcomes[job.job_id] = "skipped_missed"
                    continue

                if job.catch_up_missed and missed_s > CATCHUP_WINDOW_SECONDS:
                    self._memory.record_cron_run(
                        job.job_id, next_run_at=next_iso, last_status="skipped_stale"
                    )
                    outcomes[job.job_id] = "skipped_stale"
                    continue

                # Advance next_run_at before awaiting execution so crash/sleep never double-fires
                self._memory.record_cron_run(
                    job.job_id,
                    last_run_at=now_utc.isoformat(),
                    next_run_at=next_iso,
                    last_status="running",
                )
                try:
                    await self._execute_job(job)
                    self._memory.record_cron_run(
                        job.job_id,
                        last_run_at=now_utc.isoformat(),
                        next_run_at=next_iso,
                        last_status="executed",
                    )
                    outcomes[job.job_id] = "executed"
                except Exception as exc:
                    safe_err = redact_secrets(str(exc), config=self._config)
                    logger.exception(
                        "personal_cron.job_failed job_id=%s err=%s", job.job_id, safe_err
                    )
                    self._memory.record_cron_run(
                        job.job_id,
                        last_run_at=now_utc.isoformat(),
                        next_run_at=next_iso,
                        last_status="failed",
                    )
                    outcomes[job.job_id] = "failed"
            return outcomes

    def start(self) -> None:
        """Start the background `asyncio` cron loop if enabled and not already running."""
        if not self._config.cron_enabled or self.is_running:
            return
        self.ensure_builtin_jobs()
        self._stop_event = asyncio.Event()

        async def _loop() -> None:
            assert self._stop_event is not None
            while not self._stop_event.is_set():
                try:
                    await self.run_pending_once()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("personal_cron.loop_tick_failed")
                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(), timeout=self._poll_interval_s
                    )
                except TimeoutError:
                    continue

        self._task = asyncio.create_task(_loop())

    async def stop(self) -> None:
        """Cancel and await the background cron loop cleanly."""
        if self._stop_event is not None:
            self._stop_event.set()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
