"""Natural-language schedule & event-trigger parser for bar commands (Phase 8 #16)."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sushi.scheduler.personal_cron import (
    DEFAULT_TIMEZONE,
    ScheduleParseError,
    _parse_time_hm,
    compute_next_run,
    parse_schedule_spec,
    resolve_timezone,
)

_TIME_EXPR = r"\d{1,2}(?::\d{2})?\s*(?:am|pm)?"

# Time-based cron phrases
_AT_TIME_LEAD_RE = re.compile(
    rf"^(?:(?:please|can you|could you)\s+)?"
    rf"(?:(tomorrow)\s+)?at\s+({_TIME_EXPR})(?:\s+ist)?\s*(?:,|:|-|\s+to\s+|\s+)\s*(.+)$",
    re.IGNORECASE,
)
_REMIND_AT_RE = re.compile(
    rf"^(?:remind\s+me|schedule(?:\s+(?:a\s+)?(?:task|job|reminder))?)\s+"
    rf"(?:(tomorrow)\s+)?at\s+({_TIME_EXPR})(?:\s+ist)?\s*(?:,|:|-|\s+to\s+|\s+)\s*(.+)$",
    re.IGNORECASE,
)
_RECURRING_LEAD_RE = re.compile(
    rf"^(?:(every\s+weekday(?:\s+at\s+{_TIME_EXPR})?)|"
    rf"(weekdays(?:\s+at\s+{_TIME_EXPR})?)|"
    rf"(daily(?:\s+(?:at\s+)?{_TIME_EXPR})?)|"
    rf"(every\s+(?:day|morning)(?:\s+(?:at\s+)?{_TIME_EXPR})?)|"
    rf"(every\s+(?:sunday|sun|monday|mon|tuesday|tue|wednesday|wed|thursday|thu|friday|fri|saturday|sat)(?:\s+(?:at\s+)?{_TIME_EXPR})?)|"
    rf"(weekly(?:\s+on)?\s+(?:sunday|sun|monday|mon|tuesday|tue|wednesday|wed|thursday|thu|friday|fri|saturday|sat)(?:\s+(?:at\s+)?{_TIME_EXPR})?)|"
    rf"(every\s+\d+\s*(?:seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h))|"
    rf"(monthly(?:\s+on(?:\s+the)?)?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:\s+(?:at\s+)?{_TIME_EXPR})?))"
    rf"(?:\s+ist)?\s*(?:,|:|-|\s+to\s+|\s+)\s*(.+)$",
    re.IGNORECASE,
)
# Event-based local trigger phrases
_WHEN_EVENT_LEAD_RE = re.compile(
    r"^(?:(?:remind|notify|tell|ping|alert)\s+me\s+)?when\s+(.+?)"
    r"(?:\s*(?:,|:|\bthen\b)\s*(.+))?$",
    re.IGNORECASE,
)

# Mutating verbs require SafetyTier.RED approval before scheduling
_MUTATING_ACTION_RE = re.compile(
    r"\b(?:tidy|clean(?:up)?|organi[sz]e|sort|move|rename|delete|remove|erase|trash|"
    r"archive|send|email|mail|reply|post|publish|message|text|whatsapp|pay|buy|"
    r"purchase|transfer|run|execute|shell|powershell|pwsh|cmd|script|install|"
    r"uninstall|write|edit|modify|update|overwrite|clear|purge|wipe|format|restart|"
    r"shutdown|kill|close\s+all)\b",
    re.IGNORECASE,
)

_TRIGGER_EVENT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\b(?:copy|copying|transfer|backup)\b.*"
            r"\b(?:finish|finishes|done|complete|completes|ends?)\b",
            re.IGNORECASE,
        ),
        "copy_complete",
    ),
    (
        re.compile(
            r"\b(?:download|downloads?)\b.*"
            r"\b(?:finish|finishes|done|complete|completes|ends?)\b",
            re.IGNORECASE,
        ),
        "download_complete",
    ),
    (
        re.compile(
            r"\b(?:build|tests?|compile|install)\b.*"
            r"\b(?:finish|finishes|done|complete|completes|fail|fails|pass|passes)\b",
            re.IGNORECASE,
        ),
        "build_complete",
    ),
    (
        re.compile(
            r"\b(?:email|mail|message)\b.*\b(?:arrives?|comes?|received?)\b",
            re.IGNORECASE,
        ),
        "email_received",
    ),
    (re.compile(r"\bbattery\b.*\b(?:low|drops?|below|under)\b", re.IGNORECASE), "battery_low"),
    (
        re.compile(
            r"\bfile\b.*\b(?:created?|added|arrives?|saved?|changes?|changed)\b",
            re.IGNORECASE,
        ),
        "file_created",
    ),
)


@dataclass(frozen=True, slots=True)
class ParsedNLSchedule:
    """Normalized natural-language schedule or local event trigger."""

    kind: Literal["cron", "trigger"]
    raw_text: str
    task_text: str
    schedule_expr: str
    trigger_event: str
    one_shot: bool
    mutating: bool
    risk_reason: str
    timezone_name: str
    next_run_iso: str
    suggested_id: str
    summary: str


def is_mutating_schedule_task(task_text: str) -> tuple[bool, str]:
    """Classify whether a scheduled task mutates files, apps, shell, or external channels."""
    cleaned = task_text.strip()
    if not cleaned:
        return False, ""
    # Draft-only email reminders ("draft a reply") are non-mutating vs send/delete/tidy
    lowered = cleaned.lower()
    if lowered.startswith("draft ") and not re.search(
        r"\b(?:send|delete|remove|tidy|clean|move|run|execute)\b", lowered
    ):
        return False, ""
    m = _MUTATING_ACTION_RE.search(cleaned)
    if m:
        return True, f"Mutating action '{m.group(0).lower()}' requires Red approval to schedule."
    return False, ""


def _make_id(prefix: str, key: str) -> str:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]
    return f"{prefix}_{digest}"


def _clean_task(task: str) -> str:
    cleaned = task.strip().rstrip(".!?").strip()
    return cleaned


def _classify_trigger_event(condition: str) -> str:
    for pattern, event_name in _TRIGGER_EVENT_PATTERNS:
        if pattern.search(condition):
            return event_name
    return ""


def parse_nl_schedule(
    raw_text: str,
    *,
    now: datetime | None = None,
    timezone_name: str = DEFAULT_TIMEZONE,
) -> ParsedNLSchedule | None:
    """Parse a natural-language bar phrase into a cron job or local event trigger spec.

    Returns `None` when the text is not a scheduling phrase.
    """
    text = raw_text.strip().rstrip(".!?").strip()
    if not text or len(text) > 400:
        return None
    tz = resolve_timezone(timezone_name)
    now_dt = (now or datetime.now(UTC)).astimezone(tz)

    # 1. Recurring cron/interval phrase ("Every weekday at 9:30 am, check calendar")
    m_rec = _RECURRING_LEAD_RE.fullmatch(text)
    if m_rec:
        groups = m_rec.groups()
        spec_part = next((g for g in groups[:-1] if g), "")
        task_text = _clean_task(groups[-1] or "")
        if spec_part and task_text:
            try:
                parsed = parse_schedule_spec(spec_part)
                nxt = compute_next_run(
                    parsed.storage_expr, now_dt, timezone_name=timezone_name
                )
            except ScheduleParseError:
                return None
            mutating, reason = is_mutating_schedule_task(task_text)
            return ParsedNLSchedule(
                kind="cron",
                raw_text=raw_text,
                task_text=task_text,
                schedule_expr=parsed.storage_expr,
                trigger_event="",
                one_shot=False,
                mutating=mutating,
                risk_reason=reason,
                timezone_name=timezone_name,
                next_run_iso=nxt.astimezone(UTC).isoformat(),
                suggested_id=_make_id("nlcron", f"{parsed.storage_expr}:{task_text.lower()}"),
                summary=f"Schedule recurring ({parsed.storage_expr}): {task_text}",
            )

    # 2. One-shot time phrase ("At 3 pm, tidy my downloads" / "Remind me at 4 pm to ...")
    m_at = _REMIND_AT_RE.fullmatch(text) or _AT_TIME_LEAD_RE.fullmatch(text)
    if m_at:
        tomorrow_flag, time_part, task_raw = m_at.groups()
        task_text = _clean_task(task_raw or "")
        if not task_text:
            return None
        try:
            hour, minute = _parse_time_hm(time_part)
        except ScheduleParseError:
            return None
        target_local = now_dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if tomorrow_flag or target_local <= now_dt:
            target_local += timedelta(days=1)
        cron_expr = f"{minute} {hour} * * *"
        mutating, reason = is_mutating_schedule_task(task_text)
        return ParsedNLSchedule(
            kind="cron",
            raw_text=raw_text,
            task_text=task_text,
            schedule_expr=cron_expr,
            trigger_event="",
            one_shot=True,
            mutating=mutating,
            risk_reason=reason,
            timezone_name=timezone_name,
            next_run_iso=target_local.astimezone(UTC).isoformat(),
            suggested_id=_make_id("nlcron", f"{cron_expr}:{task_text.lower()}"),
            summary=f"Schedule at {target_local.strftime('%I:%M %p').lstrip('0')}: {task_text}",
        )

    # 3. Event trigger phrase ("Remind me when this copy finishes")
    m_when = _WHEN_EVENT_LEAD_RE.fullmatch(text)
    if m_when:
        condition = (m_when.group(1) or "").strip()
        action_part = _clean_task(m_when.group(2) or "")
        event_name = _classify_trigger_event(condition)
        if not event_name:
            return None
        task_text = action_part or f"Notify when {condition}"
        mutating, reason = is_mutating_schedule_task(action_part) if action_part else (False, "")
        return ParsedNLSchedule(
            kind="trigger",
            raw_text=raw_text,
            task_text=task_text,
            schedule_expr="",
            trigger_event=event_name,
            one_shot=True,
            mutating=mutating,
            risk_reason=reason,
            timezone_name=timezone_name,
            next_run_iso="",
            suggested_id=_make_id("nltrig", f"{event_name}:{task_text.lower()}"),
            summary=f"Trigger on {event_name}: {task_text}",
        )

    return None
