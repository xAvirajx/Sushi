"""8:30 AM IST Daily Morning Brief assembler (Calendar, Gmail triage, tasks, health)."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psutil

from sushi.channels.urgent_alerts import send_urgent_alert
from sushi.connectors.calendar import CalendarConnector
from sushi.connectors.gmail import GmailConnector
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.redaction import redact_secrets
from sushi.verification.evidence import sanitize_untrusted_text, wrap_untrusted_block

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MorningBriefReport:
    """Structured Morning Brief output pushed to PWA and optional `ntfy`."""

    text: str
    event_count: int
    email_count: int
    pending_approvals_count: int
    buffered_replies_count: int
    rss_mb: float
    generated_at: str


class MorningBriefAssembler:
    """Aggregates Calendar, Gmail, pending tasks, and system health into Morning Brief."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        memory: MemoryStore,
        calendar: CalendarConnector | None = None,
        gmail: GmailConnector | None = None,
        broadcast_fn: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        ntfy_sender: Callable[..., Awaitable[Any]] | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._config = config
        self._memory = memory
        self._calendar = calendar
        self._gmail = gmail
        self._broadcast = broadcast_fn
        self._ntfy_sender = ntfy_sender or send_urgent_alert
        self._now = now_fn or (lambda: datetime.now(UTC))

    async def build(self) -> MorningBriefReport:
        """Collect all Morning Brief sections safely (no crash when connectors unconfigured)."""
        now_dt = self._now()
        sections: list[str] = [f"# Morning Brief ({now_dt.date().isoformat()})"]

        # 1. Calendar events
        event_count = 0
        if self._calendar is not None and self._calendar.is_configured:
            try:
                events = await self._calendar.list_upcoming_events(
                    time_min=now_dt,
                    time_max=now_dt + timedelta(hours=24),
                    max_results=8,
                )
                event_count = len(events)
                if events:
                    lines = [
                        f"- {sanitize_untrusted_text(ev.summary)} "
                        f"({sanitize_untrusted_text(ev.start)})"
                        for ev in events
                    ]
                    wrapped_cal = wrap_untrusted_block("morning_brief.calendar", "\n".join(lines))
                    sections.append("## Calendar (Next 24h)\n" + wrapped_cal)
                else:
                    sections.append("## Calendar (Next 24h)\n- No upcoming events.")
            except Exception as exc:
                safe_err = sanitize_untrusted_text(redact_secrets(str(exc), config=self._config))
                logger.warning("morning_brief.calendar_failed err=%s", safe_err)
                sections.append(f"## Calendar (Next 24h)\n- Unavailable: {safe_err}")
        else:
            sections.append("## Calendar (Next 24h)\n- Not configured.")

        # 2. Gmail triage summary
        email_count = 0
        if self._gmail is not None and self._gmail.is_configured:
            try:
                msgs = await self._gmail.search_messages("is:unread", max_results=5)
                email_count = len(msgs)
                if msgs:
                    lines = [
                        f"- {sanitize_untrusted_text(m.subject or '(No subject)')} — "
                        f"{sanitize_untrusted_text(m.sender)}"
                        for m in msgs
                    ]
                    wrapped_mail = wrap_untrusted_block("morning_brief.gmail", "\n".join(lines))
                    sections.append("## Gmail Triage\n" + wrapped_mail)
                else:
                    sections.append("## Gmail Triage\n- Inbox zero (no unread messages).")
            except Exception as exc:
                safe_err = sanitize_untrusted_text(redact_secrets(str(exc), config=self._config))
                logger.warning("morning_brief.gmail_failed err=%s", safe_err)
                sections.append(f"## Gmail Triage\n- Unavailable: {safe_err}")
        else:
            sections.append("## Gmail Triage\n- Not configured.")

        # 3. Pending approvals & buffered replies
        pending_approvals = self._memory.list_pending_approvals()
        buffered_items = self._memory.list_trigger_queue(status="buffered")
        task_lines = [
            f"- Pending Red approvals: {len(pending_approvals)}",
            f"- Buffered email drafts (7m window): {len(buffered_items)}",
        ]
        for rec in pending_approvals[:3]:
            task_lines.append(f"  - [{rec.action}] {sanitize_untrusted_text(rec.summary)}")
        sections.append("## Pending Tasks\n" + "\n".join(task_lines))

        # 3b. Latest Overnight Digest (if present in SQLite)
        latest_digest = self._memory.get_latest_morning_digest()
        if latest_digest is not None:
            digest_lines = [
                f"- Date: {latest_digest.digest_date} "
                f"(completed={latest_digest.completed_count}, "
                f"blocked={latest_digest.blocked_count}, "
                f"failed={latest_digest.failed_count})",
                sanitize_untrusted_text(latest_digest.summary_markdown[:1200]),
            ]
            sections.append("## Overnight Digest\n" + "\n".join(digest_lines))

        # 4. System health
        proc = psutil.Process()
        rss_mb = round(proc.memory_info().rss / (1024 * 1024), 2)
        ram_pct = float(psutil.virtual_memory().percent)
        sections.append(
            f"## System Health\n- Mode: {self._config.mode.value} | "
            f"RSS: {rss_mb} MB / {self._config.target_ram_mb} MB | Host RAM: {ram_pct:.1f}%"
        )

        text = "\n\n".join(sections)
        return MorningBriefReport(
            text=text,
            event_count=event_count,
            email_count=email_count,
            pending_approvals_count=len(pending_approvals),
            buffered_replies_count=len(buffered_items),
            rss_mb=rss_mb,
            generated_at=now_dt.astimezone(UTC).isoformat(),
        )

    async def build_and_push(self, *, push_ntfy: bool = False) -> MorningBriefReport:
        """Assemble the Morning Brief and push to PWA WebSocket (+ optional `ntfy`)."""
        report = await self.build()
        if self._broadcast is not None:
            await self._broadcast(
                {
                    "type": "morning_brief",
                    "text": report.text,
                    "event_count": report.event_count,
                    "email_count": report.email_count,
                    "pending_approvals_count": report.pending_approvals_count,
                    "buffered_replies_count": report.buffered_replies_count,
                    "rss_mb": report.rss_mb,
                    "generated_at": report.generated_at,
                }
            )
        if push_ntfy and self._config.ntfy_topic.strip():
            await self._ntfy_sender(
                self._config,
                title="Sushi Morning Brief",
                message=report.text[:800],
            )
        return report
