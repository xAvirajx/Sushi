"""Opt-in redacted day journal and natural-time recall service (Phase 7 item #6)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sushi.core.memory import DayJournalEntry, MemoryStore
from sushi.core.outbound_log import OutboundPayloadLog
from sushi.core.redaction import redact_secrets, redact_value

DAY_JOURNAL_ENABLED_KEY = "day_journal_enabled"

_PAST_N_DAYS_RE = re.compile(
    r"\b(?:(?:in|from|over|during)\s+)?(?:the\s+)?(past|last)\s+(\d{1,3})\s+days?\b",
    re.IGNORECASE,
)
_LAST_WEEK_RE = re.compile(
    r"\b(?:(?:in|from|over|during)\s+)?last\s+week\b",
    re.IGNORECASE,
)
_THIS_WEEK_RE = re.compile(
    r"\b(?:(?:in|from|over|during)\s+)?this\s+week\b",
    re.IGNORECASE,
)
_YESTERDAY_RE = re.compile(
    r"\b(?:from\s+)?yesterday\b",
    re.IGNORECASE,
)
_TODAY_RE = re.compile(
    r"\b(?:from\s+)?today\b",
    re.IGNORECASE,
)
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")

_STOP_WORDS: frozenset[str] = frozenset(
    {
        "about",
        "all",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "been",
        "being",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "done",
        "during",
        "find",
        "for",
        "from",
        "had",
        "happened",
        "has",
        "have",
        "here",
        "how",
        "in",
        "is",
        "it",
        "its",
        "me",
        "my",
        "of",
        "on",
        "or",
        "our",
        "out",
        "over",
        "recall",
        "remember",
        "saw",
        "seen",
        "should",
        "show",
        "so",
        "some",
        "tell",
        "that",
        "the",
        "there",
        "these",
        "this",
        "those",
        "to",
        "up",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)


@dataclass(frozen=True, slots=True)
class TimeWindow:
    """Resolved UTC time window parsed from a natural-language recall query."""

    label: str
    since: datetime | None
    until: datetime | None

    def to_dict(self) -> dict[str, Any]:
        """Serialize time window for API responses."""
        return {
            "label": self.label,
            "since": self.since.isoformat() if self.since is not None else None,
            "until": self.until.isoformat() if self.until is not None else None,
        }


@dataclass(frozen=True, slots=True)
class DayJournalRecallResult:
    """Structured result returned by `DayJournalService.recall`."""

    query: str
    keywords: tuple[str, ...]
    window: TimeWindow
    entries: tuple[DayJournalEntry, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize recall result for API/UI JSON responses."""
        return {
            "query": self.query,
            "keywords": list(self.keywords),
            "window": self.window.to_dict(),
            "entries": [entry.to_dict() for entry in self.entries],
        }


def _ensure_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(UTC)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _start_of_day(dt: datetime) -> datetime:
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def _end_of_day(dt: datetime) -> datetime:
    return _start_of_day(dt) + timedelta(days=1) - timedelta(microseconds=1)


def _parse_since_utc(since: str | datetime | None) -> datetime | None:
    if since is None:
        return None
    if isinstance(since, datetime):
        return _ensure_utc(since)
    return _ensure_utc(datetime.fromisoformat(str(since).strip()))


def parse_relative_time_window(query: str, *, now: datetime | None = None) -> TimeWindow:
    """Parse relative phrases like 'today', 'yesterday', 'last week', 'past 7 days'."""
    ref = now if now is not None else datetime.now(UTC)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=UTC)
    text = str(query or "")

    match = _PAST_N_DAYS_RE.search(text)
    if match:
        prefix = match.group(1).lower()
        days = max(1, min(365, int(match.group(2))))
        since = (ref - timedelta(days=days)).astimezone(UTC)
        until = _end_of_day(ref).astimezone(UTC)
        return TimeWindow(label=f"{prefix}_{days}_days", since=since, until=until)

    if _LAST_WEEK_RE.search(text):
        this_monday = _start_of_day(ref) - timedelta(days=ref.weekday())
        last_monday = this_monday - timedelta(days=7)
        last_sunday_end = this_monday - timedelta(microseconds=1)
        return TimeWindow(
            label="last_week",
            since=last_monday.astimezone(UTC),
            until=last_sunday_end.astimezone(UTC),
        )

    if _THIS_WEEK_RE.search(text):
        this_monday = _start_of_day(ref) - timedelta(days=ref.weekday())
        return TimeWindow(
            label="this_week",
            since=this_monday.astimezone(UTC),
            until=_end_of_day(ref).astimezone(UTC),
        )

    if _YESTERDAY_RE.search(text):
        yesterday = ref - timedelta(days=1)
        return TimeWindow(
            label="yesterday",
            since=_start_of_day(yesterday).astimezone(UTC),
            until=_end_of_day(yesterday).astimezone(UTC),
        )

    if _TODAY_RE.search(text):
        return TimeWindow(
            label="today",
            since=_start_of_day(ref).astimezone(UTC),
            until=_end_of_day(ref).astimezone(UTC),
        )

    return TimeWindow(label="all_time", since=None, until=None)


def extract_recall_keywords(query: str) -> tuple[str, ...]:
    """Extract clean deduplicated FTS keywords after removing time phrases and stop words."""
    stripped = str(query or "")
    for pattern in (
        _PAST_N_DAYS_RE,
        _LAST_WEEK_RE,
        _THIS_WEEK_RE,
        _YESTERDAY_RE,
        _TODAY_RE,
    ):
        stripped = pattern.sub(" ", stripped)

    seen: list[str] = []
    for raw in _TOKEN_RE.findall(stripped):
        tok = raw.lower()
        if tok in _STOP_WORDS:
            continue
        if len(tok) < 2 and not tok.isdigit():
            continue
        if tok not in seen:
            seen.append(tok)
        if len(seen) >= 12:
            break
    return tuple(seen)


class DayJournalService:
    """Opt-in, redacted day-journal recorder and natural-time recall service."""

    def __init__(
        self,
        memory: MemoryStore,
        outbound_log: OutboundPayloadLog | None = None,
        *,
        secrets: Sequence[str] = (),
    ) -> None:
        self._memory = memory
        self._outbound_log = outbound_log
        self._secrets: tuple[str, ...] = tuple(s for s in secrets if s)

    def _redact(self, text: str) -> str:
        return redact_secrets(text, extra_secrets=self._secrets)

    def is_enabled(self) -> bool:
        """Return whether opt-in day journal capture is enabled (defaults to False)."""
        val = self._memory.get_setting(DAY_JOURNAL_ENABLED_KEY, False)
        return val if isinstance(val, bool) else False

    def set_enabled(self, enabled: bool) -> bool:
        """Persist the opt-in day journal capture flag in `app_settings`."""
        flag = bool(enabled)
        self._memory.set_setting(DAY_JOURNAL_ENABLED_KEY, flag)
        return flag

    def record_action_summary(
        self,
        *,
        title: str,
        summary: str = "",
        app_name: str = "",
        source_ref: str = "",
        metadata: Mapping[str, Any] | None = None,
        ts: str | datetime | None = None,
    ) -> DayJournalEntry | None:
        """Record a redacted action summary when opt-in capture is enabled."""
        if not self.is_enabled():
            return None
        safe_meta = redact_value(dict(metadata or {}), extra_secrets=self._secrets)
        return self._memory.add_day_journal_entry(
            kind="action",
            app_name=self._redact(str(app_name or "").strip()),
            title=self._redact(str(title or "").strip()),
            summary=self._redact(str(summary or "").strip()),
            source_ref=self._redact(str(source_ref or "").strip()),
            metadata=safe_meta if isinstance(safe_meta, dict) else {},
            ts=ts,
            redacted=True,
        )

    def record_milestone(
        self,
        *,
        title: str,
        summary: str = "",
        app_name: str = "",
        source_ref: str = "",
        metadata: Mapping[str, Any] | None = None,
        ts: str | datetime | None = None,
        explicit: bool = False,
    ) -> DayJournalEntry | None:
        """Record a redacted milestone when enabled or explicitly requested by the user."""
        if not explicit and not self.is_enabled():
            return None
        safe_meta = redact_value(dict(metadata or {}), extra_secrets=self._secrets)
        return self._memory.add_day_journal_entry(
            kind="milestone",
            app_name=self._redact(str(app_name or "").strip()),
            title=self._redact(str(title or "").strip()),
            summary=self._redact(str(summary or "").strip()),
            source_ref=self._redact(str(source_ref or "").strip()),
            metadata=safe_meta if isinstance(safe_meta, dict) else {},
            ts=ts,
            redacted=True,
        )

    def sync_from_outbound_log(self, since: str | datetime | None = None) -> int:
        """Mirror redacted outbound model-call metadata into `day_journal` (idempotent)."""
        if not self.is_enabled() or self._outbound_log is None:
            return 0
        since_dt = _parse_since_utc(since)
        entries = list(reversed(self._outbound_log.list_entries()))
        inserted = 0
        for item in entries:
            raw_ts = str(item.get("timestamp") or "").strip()
            if not raw_ts:
                continue
            item_dt = _ensure_utc(datetime.fromisoformat(raw_ts))
            if since_dt is not None and item_dt < since_dt:
                continue
            seq = item.get("seq")
            source_ref = f"outbound:{seq}"
            if self._memory.has_day_journal_source_ref(source_ref):
                continue

            provider = self._redact(str(item.get("provider") or "unknown").strip())
            model = self._redact(str(item.get("model") or "").strip())
            role = self._redact(str(item.get("role") or "planner").strip())
            app_name = self._redact(str(item.get("source_app") or "").strip())
            execution_mode = self._redact(str(item.get("execution_mode") or "background").strip())
            prompt_summary = self._redact(str(item.get("prompt_summary") or "").strip())

            title = (
                f"{app_name}: {provider} ({role})"
                if app_name
                else f"{provider} ({role})"
            )
            summary = prompt_summary or f"{execution_mode} call to {provider}/{model}".rstrip("/")
            safe_meta = redact_value(
                {
                    "seq": seq,
                    "provider": provider,
                    "model": model,
                    "role": role,
                    "execution_mode": execution_mode,
                    "private_mode": bool(item.get("private_mode")),
                    "masked_apps": list(item.get("masked_apps") or ()),
                    "uia_control_count": int(item.get("uia_control_count") or 0),
                    "redacted_password_count": int(item.get("redacted_password_count") or 0),
                },
                extra_secrets=self._secrets,
            )
            self._memory.add_day_journal_entry(
                kind="outbound",
                app_name=app_name,
                title=title,
                summary=summary,
                source_ref=source_ref,
                metadata=safe_meta if isinstance(safe_meta, dict) else {},
                ts=item_dt,
                redacted=True,
            )
            inserted += 1
        return inserted

    def recall(
        self,
        query: str,
        *,
        now: datetime | None = None,
        limit: int = 10,
        kind: str | None = None,
    ) -> DayJournalRecallResult:
        """Recall redacted journal entries matching natural relative time and keywords."""
        window = parse_relative_time_window(query, now=now)
        keywords = extract_recall_keywords(query)
        if keywords:
            entries = self._memory.search_day_journal(
                " ".join(keywords),
                since=window.since,
                until=window.until,
                kind=kind,
                limit=limit,
            )
        elif window.since is not None or window.until is not None:
            entries = self._memory.list_day_journal(
                since=window.since,
                until=window.until,
                kind=kind,
                limit=limit,
            )
        else:
            entries = []
        return DayJournalRecallResult(
            query=query,
            keywords=keywords,
            window=window,
            entries=tuple(entries),
        )

    def list_entries(
        self,
        *,
        since: str | datetime | None = None,
        until: str | datetime | None = None,
        kind: str | None = None,
        limit: int = 50,
    ) -> list[DayJournalEntry]:
        """List newest-first journal entries."""
        return self._memory.list_day_journal(
            since=since,
            until=until,
            kind=kind,
            limit=limit,
        )

    def delete_entry(self, entry_id: int) -> bool:
        """Delete a single journal entry by ID."""
        return self._memory.delete_day_journal_entry(entry_id)

    def clear(self) -> int:
        """Delete all journal entries."""
        return self._memory.clear_day_journal()

    async def async_is_enabled(self) -> bool:
        """Async wrapper around `is_enabled`."""
        return await asyncio.to_thread(self.is_enabled)

    async def async_set_enabled(self, enabled: bool) -> bool:
        """Async wrapper around `set_enabled`."""
        return await asyncio.to_thread(self.set_enabled, enabled)

    async def async_record_action_summary(
        self,
        *,
        title: str,
        summary: str = "",
        app_name: str = "",
        source_ref: str = "",
        metadata: Mapping[str, Any] | None = None,
        ts: str | datetime | None = None,
    ) -> DayJournalEntry | None:
        """Async wrapper around `record_action_summary`."""
        return await asyncio.to_thread(
            self.record_action_summary,
            title=title,
            summary=summary,
            app_name=app_name,
            source_ref=source_ref,
            metadata=metadata,
            ts=ts,
        )

    async def async_record_milestone(
        self,
        *,
        title: str,
        summary: str = "",
        app_name: str = "",
        source_ref: str = "",
        metadata: Mapping[str, Any] | None = None,
        ts: str | datetime | None = None,
        explicit: bool = False,
    ) -> DayJournalEntry | None:
        """Async wrapper around `record_milestone`."""
        return await asyncio.to_thread(
            self.record_milestone,
            title=title,
            summary=summary,
            app_name=app_name,
            source_ref=source_ref,
            metadata=metadata,
            ts=ts,
            explicit=explicit,
        )

    async def async_sync_from_outbound_log(
        self, since: str | datetime | None = None
    ) -> int:
        """Async wrapper around `sync_from_outbound_log`."""
        return await asyncio.to_thread(self.sync_from_outbound_log, since)

    async def async_recall(
        self,
        query: str,
        *,
        now: datetime | None = None,
        limit: int = 10,
        kind: str | None = None,
    ) -> DayJournalRecallResult:
        """Async wrapper around `recall`."""
        return await asyncio.to_thread(
            self.recall,
            query,
            now=now,
            limit=limit,
            kind=kind,
        )

    async def async_list_entries(
        self,
        *,
        since: str | datetime | None = None,
        until: str | datetime | None = None,
        kind: str | None = None,
        limit: int = 50,
    ) -> list[DayJournalEntry]:
        """Async wrapper around `list_entries`."""
        return await asyncio.to_thread(
            self.list_entries,
            since=since,
            until=until,
            kind=kind,
            limit=limit,
        )

    async def async_delete_entry(self, entry_id: int) -> bool:
        """Async wrapper around `delete_entry`."""
        return await asyncio.to_thread(self.delete_entry, entry_id)

    async def async_clear(self) -> int:
        """Async wrapper around `clear`."""
        return await asyncio.to_thread(self.clear)
