"""Native ₹0 deterministic local trigger engine (1-5 min polling, 7-min reply buffer)."""

from __future__ import annotations

import asyncio
import contextlib
import email.utils
import hashlib
import json
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sushi.connectors.gmail import GmailConnector, GmailMessage
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore, TriggerQueueItem, TriggerRuleRecord
from sushi.core.redaction import redact_secrets
from sushi.verification.evidence import wrap_untrusted_block

logger = logging.getLogger(__name__)

_QUOTED_STR_RE = re.compile(r'"(?:\\.|[^"\\])*"')
_ANGLE_ADDR_RE = re.compile(r"<([^<>]+)>")


@dataclass(frozen=True, slots=True)
class WebhookDispatchResult:
    """Structured response for authenticated loopback `POST /api/webhooks/local-trigger`."""

    accepted: bool
    deduplicated: bool
    event_id: str
    wrapped_payload: str


def _extract_email(sender: str) -> str:
    unquoted = _QUOTED_STR_RE.sub(" ", sender)
    angles = [str(a).strip().lower() for a in _ANGLE_ADDR_RE.findall(unquoted) if str(a).strip()]
    if angles:
        return angles[-1]
    parsed = [
        addr.strip().lower() for _, addr in email.utils.getaddresses([sender]) if addr.strip()
    ]
    return parsed[-1] if parsed else sender.strip().lower()


class LocalTriggerEngine:
    """Pure-Python asyncio trigger poller (`0 MB` when unconfigured) with 7-min reply buffer."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        memory: MemoryStore,
        gmail: GmailConnector | None = None,
        inbox_service: Any | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._config = config
        self._memory = memory
        self._gmail = gmail
        self._inbox = inbox_service
        self._now = now_fn or (lambda: datetime.now(UTC))
        self._poll_lock = asyncio.Lock()
        self._flush_lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None

    @property
    def is_running(self) -> bool:
        """Return True while the background polling task is active."""
        return self._task is not None and not self._task.done()

    def ensure_default_rules(
        self,
        *,
        newsletter_whitelist: Sequence[str] = (),
        spam_keywords: Sequence[str] = (
            "lottery",
            "crypto prize",
            "urgent wire",
            "claim your prize",
        ),
        lead_keywords: Sequence[str] = ("project quote", "proposal", "hiring", "partnership"),
    ) -> None:
        """Seed deterministic spam, newsletter whitelist, lead, and draft-reply rules."""
        self._memory.upsert_trigger_rule(
            rule_id="builtin_spam_filter",
            source="gmail",
            match_criteria={"keywords": [k.lower() for k in spam_keywords]},
            action="quarantine_spam",
            buffer_minutes=0,
            enabled=True,
        )
        self._memory.upsert_trigger_rule(
            rule_id="builtin_newsletter_whitelist",
            source="gmail",
            match_criteria={"sender_domains": [d.lower() for d in newsletter_whitelist]},
            action="label_newsletter",
            buffer_minutes=0,
            enabled=bool(newsletter_whitelist),
        )
        self._memory.upsert_trigger_rule(
            rule_id="builtin_lead_labeling",
            source="gmail",
            match_criteria={"keywords": [k.lower() for k in lead_keywords]},
            action="label_lead",
            buffer_minutes=0,
            enabled=True,
        )
        self._memory.upsert_trigger_rule(
            rule_id="builtin_lead_draft_reply",
            source="gmail",
            match_criteria={
                "keywords": [k.lower() for k in lead_keywords],
                "reply_template": (
                    "Thanks for reaching out! I received your note and will review "
                    "the details shortly."
                ),
            },
            action="draft_reply",
            buffer_minutes=self._config.reply_buffer_minutes,
            enabled=True,
        )

    @staticmethod
    def _matches_rule(msg: GmailMessage, rule: TriggerRuleRecord) -> bool:
        criteria = rule.match_criteria
        haystack = f"{msg.sender}\n{msg.subject}\n{msg.snippet}\n{msg.body_text}".lower()
        sender_email = _extract_email(msg.sender)

        domains = [str(d).lower() for d in criteria.get("sender_domains", ()) if d]
        if domains and any(sender_email.endswith(f"@{d}") or d in sender_email for d in domains):
            return True

        keywords = [str(k).lower() for k in criteria.get("keywords", ()) if k]
        return bool(keywords and any(kw in haystack for kw in keywords))

    def stage_buffered_reply(
        self,
        *,
        source_msg_id: str,
        rule_id: str,
        to: str,
        subject: str,
        body: str,
        thread_id: str = "",
        buffer_minutes: int | None = None,
    ) -> TriggerQueueItem:
        """Stage a draft-only reply into the 7-minute human reply buffer (`trigger_queue`)."""
        delay_m = (
            self._config.reply_buffer_minutes
            if buffer_minutes is None
            else max(0, int(buffer_minutes))
        )
        now_dt = self._now()
        ready_at = (now_dt + timedelta(minutes=delay_m)).astimezone(UTC).isoformat()
        return self._memory.enqueue_trigger_item(
            source_msg_id=source_msg_id,
            rule_id=rule_id,
            draft_payload={
                "to": to,
                "subject": subject,
                "body": body,
                "thread_id": thread_id,
            },
            ready_at=ready_at,
            status="buffered",
        )

    def register_event_trigger(
        self,
        *,
        rule_id: str,
        source: str = "local_event",
        event_type: str,
        action_prompt: str,
        match_criteria: dict[str, Any] | None = None,
        enabled: bool = True,
    ) -> TriggerRuleRecord:
        """Persist a local natural-language event trigger rule in SQLite `trigger_rules`."""
        criteria = dict(match_criteria or {})
        criteria["event_type"] = event_type.strip().lower()
        criteria["action_prompt"] = action_prompt.strip()[:400]
        rec = self._memory.upsert_trigger_rule(
            rule_id=rule_id,
            source=source.strip() or "local_event",
            match_criteria=criteria,
            action="notify_event",
            buffer_minutes=0,
            enabled=enabled,
        )
        self._memory.log_audit(
            "local_trigger_registered",
            source,
            {"rule_id": rule_id, "event_type": criteria["event_type"]},
        )
        return rec

    def cancel_buffered_reply(self, item_id: str) -> bool:
        """Instantly cancel a buffered reply before dispatch is claimed."""
        return self._memory.update_trigger_item_status(
            item_id, "cancelled", expected_status="buffered"
        )

    async def flush_ready_replies(self) -> int:
        """Create Gmail drafts (NEVER auto-send) for buffered items whose 7-min window elapsed."""
        if self._gmail is None or not self._gmail.is_configured:
            return 0
        async with self._flush_lock:
            now_iso = self._now().astimezone(UTC).isoformat()
            due_items = self._memory.list_due_trigger_items(now_iso)
            dispatched = 0
            for item in due_items:
                payload = item.draft_payload
                to_addr = str(payload.get("to", "")).strip()
                subject = str(payload.get("subject", "Re:")).strip()
                body = str(payload.get("body", "")).strip()
                thread_id = str(payload.get("thread_id", "")).strip() or None
                if not to_addr or not body:
                    self._memory.update_trigger_item_status(
                        item.item_id, "cancelled", expected_status="buffered"
                    )
                    continue
                if not self._memory.update_trigger_item_status(
                    item.item_id, "dispatching", expected_status="buffered"
                ):
                    continue
                try:
                    await self._gmail.create_draft_reply(
                        to=to_addr,
                        subject=subject,
                        body=body,
                        thread_id=thread_id,
                        session_id="local_triggers",
                    )
                except Exception:
                    self._memory.update_trigger_item_status(
                        item.item_id, "buffered", expected_status="dispatching"
                    )
                    raise
                self._memory.update_trigger_item_status(
                    item.item_id, "dispatched", expected_status="dispatching"
                )
                dispatched += 1
            return dispatched

    async def poll_once(self) -> int:
        """Run one deterministic poll cycle over unread Gmail/Agent Inbox and flush drafts."""
        processed_messages = 0
        if self._inbox is not None and self._inbox.is_configured:
            inbox_results = await self._inbox.poll_once()
            processed_messages += len(inbox_results)
        if self._gmail is None or not self._gmail.is_configured:
            return processed_messages
        async with self._poll_lock:
            rules = self._memory.list_trigger_rules(source="gmail", enabled_only=True)
            if rules:
                messages = await self._gmail.search_messages("is:unread", max_results=20)
                for msg in messages:
                    if not self._memory.claim_trigger_dedup(
                        f"gmail:{msg.message_id}", source="gmail"
                    ):
                        continue
                    processed_messages += 1
                    for rule in rules:
                        if not self._matches_rule(msg, rule):
                            continue
                        if rule.action == "quarantine_spam":
                            await self._gmail.modify_labels(
                                msg.message_id,
                                add_labels=("SPAM",),
                                remove_labels=("INBOX",),
                                session_id="local_triggers",
                            )
                        elif rule.action == "label_newsletter":
                            await self._gmail.modify_labels(
                                msg.message_id,
                                add_labels=("NEWSLETTER",),
                                session_id="local_triggers",
                            )
                        elif rule.action == "label_lead":
                            await self._gmail.modify_labels(
                                msg.message_id,
                                add_labels=("LEAD",),
                                session_id="local_triggers",
                            )
                        elif rule.action == "draft_reply":
                            template = str(
                                rule.match_criteria.get(
                                    "reply_template",
                                    "Thanks for your message. I will reply shortly.",
                                )
                            )
                            sender_email = _extract_email(msg.sender)
                            if sender_email:
                                self.stage_buffered_reply(
                                    source_msg_id=msg.message_id,
                                    rule_id=rule.rule_id,
                                    to=sender_email,
                                    subject=f"Re: {msg.subject}" if msg.subject else "Re:",
                                    body=template,
                                    thread_id=msg.thread_id,
                                    buffer_minutes=rule.buffer_minutes,
                                )
            await self.flush_ready_replies()
            return processed_messages

    def handle_webhook_event(
        self,
        *,
        source: str,
        event_type: str,
        payload: dict[str, Any],
        event_id: str = "",
    ) -> WebhookDispatchResult:
        """Process an authenticated local `npx n8n` webhook event with dedup & isolation."""
        clean_source = source.strip() or "n8n"
        clean_type = event_type.strip() or "trigger"
        canonical_payload = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
        fallback_hash = hashlib.sha256(canonical_payload).hexdigest()[:24]
        dedup_id = event_id.strip() or f"{clean_source}:{clean_type}:{fallback_hash}"
        dedup_key = f"webhook:{dedup_id}"
        is_new = self._memory.claim_trigger_dedup(dedup_key, source=clean_source)
        raw_text = redact_secrets(
            json.dumps(payload, sort_keys=True, default=str), config=self._config
        )
        wrapped = wrap_untrusted_block(f"webhook.{clean_source}.{clean_type}", raw_text)
        if is_new:
            self._memory.log_audit(
                "local_webhook_trigger",
                clean_source,
                {"event_type": clean_type, "event_id": dedup_id},
            )
        return WebhookDispatchResult(
            accepted=True,
            deduplicated=not is_new,
            event_id=dedup_id,
            wrapped_payload=wrapped,
        )

    def start(self) -> None:
        """Start the background trigger poller only when Gmail or Inbox is configured."""
        gmail_ready = self._gmail is not None and self._gmail.is_configured
        inbox_ready = self._inbox is not None and self._inbox.is_configured
        if self.is_running or (not gmail_ready and not inbox_ready):
            return
        self._stop_event = asyncio.Event()
        interval = float(self._config.trigger_poll_interval_s)

        async def _loop() -> None:
            assert self._stop_event is not None
            while not self._stop_event.is_set():
                try:
                    await self.poll_once()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("local_triggers.poll_failed")
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
                except TimeoutError:
                    continue

        self._task = asyncio.create_task(_loop())

    async def stop(self) -> None:
        """Stop and await the background trigger poller task."""
        if self._stop_event is not None:
            self._stop_event.set()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
