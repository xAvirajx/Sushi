"""Idempotent FIFO Wake-Drain sync loop for SUSHI_MODE=hybrid."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
from collections.abc import Awaitable, Callable

import httpx

from sushi.core.memory import ApprovalError, MemoryStore
from sushi.relay.client import RelayClient, RelayClientError, RelayQueueItem

logger = logging.getLogger(__name__)

BACKOFF_SCHEDULE_S: tuple[float, ...] = (5.0, 10.0, 20.0, 60.0)
_OFFLINE_DNS_MARKERS: tuple[str, ...] = (
    "getaddrinfo failed",
    "name or service not known",
    "temporary failure in name resolution",
    "nodename nor servname",
    "no address associated with hostname",
    "network is unreachable",
    "err_name_not_resolved",
)


def _is_offline_dns_error(exc: BaseException) -> bool:
    """Return True when `exc` (or its cause chain) indicates offline DNS/network unreachability."""
    cur: BaseException | None = exc
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, socket.gaierror):
            return True
        msg = str(cur).lower()
        if any(marker in msg for marker in _OFFLINE_DNS_MARKERS):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


class WakeDrainWorker:
    """Polls D1 offline_queue on wake/interval, commits locally first, then acks."""

    def __init__(
        self,
        *,
        client: RelayClient,
        memory: MemoryStore,
        interval_seconds: float = 30.0,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._client = client
        self._memory = memory
        self._interval = max(1.0, float(interval_seconds))
        self._sleep = sleep_fn or asyncio.sleep
        self._task: asyncio.Task[None] | None = None

    def next_backoff(self, failure_count: int) -> float:
        """Return bounded exponential backoff (5s -> 10s -> 20s -> 60s cap)."""
        idx = min(max(failure_count - 1, 0), len(BACKOFF_SCHEDULE_S) - 1)
        return BACKOFF_SCHEDULE_S[idx]

    def _apply_item_locally(self, item: RelayQueueItem) -> bool:
        """Commit one item to SQLite before ack; return True if newly applied."""
        if self._memory.is_relay_event_processed(item.idempotency_key):
            return False

        if item.kind in {"chat", "voice_transcript", "action"}:
            text = str(item.payload.get("text", "")).strip()
            return self._memory.commit_relay_event(
                idempotency_key=item.idempotency_key,
                session_id=item.session_id,
                message_role="user" if text else None,
                message_content=text or None,
                audit_event_type=f"relay_{item.kind}",
                audit_payload={
                    "relay_id": item.id,
                    "idempotency_key": item.idempotency_key,
                    "session_id": item.session_id,
                    "kind": item.kind,
                },
            )

        if item.kind == "approval_decision":
            request_id = str(item.payload.get("request_id", "")).strip()
            decision = str(item.payload.get("decision", "")).strip().lower()
            resolution_note = "ok"
            if request_id and decision in {"approve", "deny"}:
                try:
                    self._memory.resolve_approval(request_id, decision=decision)
                except ApprovalError as exc:
                    logger.warning(
                        "wake_drain.approval_skip id=%s request_id=%s err=%s",
                        item.id,
                        request_id,
                        exc,
                    )
                    resolution_note = f"skipped:{exc}"
            else:
                resolution_note = "invalid_payload"

            return self._memory.commit_relay_event(
                idempotency_key=item.idempotency_key,
                session_id=item.session_id,
                audit_event_type="relay_approval_decision",
                audit_payload={
                    "relay_id": item.id,
                    "request_id": request_id,
                    "decision": decision,
                    "note": resolution_note,
                },
            )

        logger.warning(
            "wake_drain.unknown_kind id=%s kind=%s", item.id, item.kind
        )
        return self._memory.commit_relay_event(
            idempotency_key=item.idempotency_key,
            session_id=item.session_id,
            audit_event_type="relay_unknown_kind",
            audit_payload={"relay_id": item.id, "kind": item.kind},
        )

    async def drain_once(self) -> int:
        """Fetch pending queue items in id ASC order, commit locally, then ack."""
        items = await self._client.fetch_queue(limit=50)
        if not items:
            return 0

        newly_applied = 0
        ack_ids: list[int] = []
        for item in sorted(items, key=lambda x: x.id):
            if self._apply_item_locally(item):
                newly_applied += 1
            ack_ids.append(item.id)

        if ack_ids:
            await self._client.ack_items(ack_ids)
        return newly_applied

    async def run_loop(self) -> None:
        """Continuously drain on startup and every interval with bounded backoff."""
        failures = 0
        while True:
            try:
                drained = await self.drain_once()
                if drained > 0:
                    logger.info("wake_drain.drained count=%d", drained)
                failures = 0
                await self._sleep(self._interval)
            except asyncio.CancelledError:
                raise
            except (RelayClientError, httpx.HTTPError, OSError) as exc:
                failures += 1
                delay = self.next_backoff(failures)
                if _is_offline_dns_error(exc):
                    if failures == 1:
                        logger.info(
                            "wake_drain.offline_relay_unreachable delay_s=%.1f err=%s",
                            delay,
                            exc,
                        )
                    else:
                        logger.debug(
                            "wake_drain.backoff failures=%d delay_s=%.1f err=%s",
                            failures,
                            delay,
                            exc,
                        )
                elif failures <= 3 or failures % 10 == 0:
                    logger.warning(
                        "wake_drain.backoff failures=%d delay_s=%.1f err=%s",
                        failures,
                        delay,
                        exc,
                    )
                else:
                    logger.debug(
                        "wake_drain.backoff failures=%d delay_s=%.1f err=%s",
                        failures,
                        delay,
                        exc,
                    )
                await self._sleep(delay)

    def start(self) -> asyncio.Task[None]:
        """Start the background wake-drain asyncio task."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.run_loop(), name="sushi-wake-drain")
        return self._task

    async def stop(self) -> None:
        """Cancel and await the background wake-drain task cleanly."""
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None
