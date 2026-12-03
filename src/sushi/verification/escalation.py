"""Stage 4 Interactive PWA EscalationWaiter (120s fail-closed asyncio.Event pattern)."""

from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sushi.verification.models import (
    EscalationDecision,
    EscalationDecisionType,
    EscalationTicket,
)

logger = logging.getLogger(__name__)

_VALID_DECISIONS = frozenset({"retry_hint", "take_over", "abort"})


class EscalationWaiter:
    """Tracks interactive Stage 4 escalation tickets with `120s` fail-closed timeout."""

    def __init__(
        self,
        *,
        on_escalate: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
        on_resolved: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
        default_ttl_seconds: float = 120.0,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._on_escalate = on_escalate
        self._on_resolved = on_resolved
        self._default_ttl_seconds = float(default_ttl_seconds)
        self._now = now_fn or (lambda: datetime.now(UTC))
        self._tickets: dict[str, EscalationTicket] = {}
        self._events: dict[str, asyncio.Event] = {}
        self._decisions: dict[str, EscalationDecision] = {}

    @property
    def pending_count(self) -> int:
        """Number of currently suspended escalation tickets."""
        return len(self._events)

    def list_pending(self) -> list[EscalationTicket]:
        """Return currently unresolved escalation tickets (dropping already-expired entries)."""
        now_iso = self._now().isoformat()
        active: list[EscalationTicket] = []
        for tid, ticket in list(self._tickets.items()):
            if ticket.expires_at and ticket.expires_at <= now_iso and tid in self._events:
                self._decisions[tid] = EscalationDecision(
                    decision="expired", resolved_at=now_iso
                )
                ev = self._events.pop(tid, None)
                self._tickets.pop(tid, None)
                if ev is not None:
                    ev.set()
                continue
            if tid in self._events:
                active.append(ticket)
        return active

    @staticmethod
    def ticket_to_event(ticket: EscalationTicket, *, ttl_s: float) -> dict[str, Any]:
        """Serialize an `EscalationTicket` to the PWA WebSocket `verification_escalated` frame."""
        return {
            "type": "verification_escalated",
            "ticket_id": ticket.ticket_id,
            "task_id": ticket.task_id,
            "session_id": ticket.session_id,
            "reason": ticket.reason,
            "attempt": ticket.attempt,
            "tier_level": ticket.tier_level,
            "unmet_criteria": list(ticket.unmet_criteria),
            "weakest_assumptions": list(ticket.weakest_assumptions),
            "confidence": ticket.confidence,
            "ttl_s": ttl_s,
            "expires_at": ticket.expires_at,
            "actions": ["retry_hint", "take_over", "abort"],
        }

    async def _emit(
        self,
        callback: Callable[[dict[str, Any]], Awaitable[None] | None] | None,
        payload: dict[str, Any],
    ) -> None:
        if callback is None:
            return
        res = callback(payload)
        if inspect.isawaitable(res):
            await res

    async def open_ticket(
        self,
        *,
        task_id: str,
        session_id: str,
        reason: str,
        attempt: int,
        tier_level: int,
        unmet_criteria: tuple[str, ...] = (),
        weakest_assumptions: tuple[str, ...] = (),
        confidence: float = 0.0,
        ttl_seconds: float | None = None,
    ) -> EscalationDecision:
        """Emit `verification_escalated` and suspend until user resolves or TTL expires."""
        effective_ttl = (
            self._default_ttl_seconds if ttl_seconds is None else max(0.01, float(ttl_seconds))
        )
        now = self._now()
        ticket_id = str(uuid.uuid4())
        expires_at = (now + timedelta(seconds=effective_ttl)).isoformat()
        ticket = EscalationTicket(
            ticket_id=ticket_id,
            task_id=task_id,
            session_id=session_id,
            reason=reason,
            attempt=attempt,
            tier_level=tier_level,
            unmet_criteria=unmet_criteria,
            weakest_assumptions=weakest_assumptions,
            confidence=confidence,
            expires_at=expires_at,
        )
        wait_event = asyncio.Event()
        self._tickets[ticket_id] = ticket
        self._events[ticket_id] = wait_event

        try:
            await self._emit(self._on_escalate, self.ticket_to_event(ticket, ttl_s=effective_ttl))
            try:
                await asyncio.wait_for(wait_event.wait(), timeout=effective_ttl)
            except TimeoutError:
                expired_dec = EscalationDecision(
                    decision="expired",
                    hint="",
                    resolved_at=self._now().isoformat(),
                )
                self._decisions.setdefault(ticket_id, expired_dec)
                await self._emit(
                    self._on_resolved,
                    {
                        "type": "escalation_resolved",
                        "ticket_id": ticket_id,
                        "task_id": task_id,
                        "decision": "expired",
                        "resolved_at": expired_dec.resolved_at,
                    },
                )
                return self._decisions[ticket_id]
            except asyncio.CancelledError:
                self._decisions.setdefault(
                    ticket_id,
                    EscalationDecision(
                        decision="abort",
                        hint="",
                        resolved_at=self._now().isoformat(),
                    ),
                )
                raise

            return self._decisions.get(
                ticket_id,
                EscalationDecision(
                    decision="abort",
                    hint="",
                    resolved_at=self._now().isoformat(),
                ),
            )
        finally:
            self._events.pop(ticket_id, None)
            self._tickets.pop(ticket_id, None)
            self._decisions.pop(ticket_id, None)

    async def resolve(
        self,
        ticket_id: str,
        *,
        decision: str,
        hint: str = "",
    ) -> dict[str, Any]:
        """Resolve an active escalation ticket (`retry_hint` | `take_over` | `abort`)."""
        norm = decision.strip().lower()
        if norm not in _VALID_DECISIONS:
            raise ValueError(
                f"Invalid escalation decision '{decision}'; "
                "expected retry_hint, take_over, or abort."
            )
        dec_lit: EscalationDecisionType = (
            "retry_hint"
            if norm == "retry_hint"
            else "take_over"
            if norm == "take_over"
            else "abort"
        )
        ticket = self._tickets.get(ticket_id)
        existing = self._decisions.get(ticket_id)
        if existing is not None:
            return {
                "type": "escalation_resolved",
                "ticket_id": ticket_id,
                "task_id": ticket.task_id if ticket else "",
                "decision": existing.decision,
                "hint": existing.hint,
                "resolved_at": existing.resolved_at,
            }

        if ticket is None or ticket_id not in self._events:
            raise KeyError(f"Unknown or already resolved escalation ticket '{ticket_id}'.")

        resolved_at = self._now().isoformat()
        clean_hint = hint.strip() if dec_lit == "retry_hint" else ""
        rec = EscalationDecision(decision=dec_lit, hint=clean_hint, resolved_at=resolved_at)
        self._decisions[ticket_id] = rec
        ev = self._events.get(ticket_id)
        if ev is not None:
            ev.set()

        payload: dict[str, Any] = {
            "type": "escalation_resolved",
            "ticket_id": ticket_id,
            "task_id": ticket.task_id,
            "decision": dec_lit,
            "hint": clean_hint,
            "resolved_at": resolved_at,
        }
        await self._emit(self._on_resolved, payload)
        return payload

    async def close(self) -> None:
        """Wake all pending escalation waiters fail-closed (`abort`) on shutdown."""
        now_iso = self._now().isoformat()
        for ticket_id, ev in list(self._events.items()):
            self._decisions.setdefault(
                ticket_id,
                EscalationDecision(decision="abort", hint="", resolved_at=now_iso),
            )
            ev.set()
        self._events.clear()
        self._tickets.clear()
