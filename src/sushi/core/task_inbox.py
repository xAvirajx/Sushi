"""Unified calm Background Task Inbox aggregating Orchestra, Roster, Inbox, and Cron."""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from sushi.core.redaction import redact_secrets

logger = logging.getLogger(__name__)

TaskSource = Literal["orchestra", "roster", "inbox", "cron"]
TaskStatus = Literal["running", "waiting", "paused", "done", "failed", "queued", "locked"]

ALL_TASK_SOURCES: tuple[TaskSource, ...] = ("orchestra", "roster", "inbox", "cron")
_VALID_SOURCES: frozenset[str] = frozenset(ALL_TASK_SOURCES)
_VALID_STATUSES: frozenset[str] = frozenset(
    {"running", "waiting", "paused", "done", "failed", "queued", "locked"}
)
_ACTIVE_STATUSES: frozenset[str] = frozenset({"running", "locked", "waiting", "paused"})

_STATUS_SORT_ORDER: dict[str, int] = {
    "running": 0,
    "locked": 1,
    "waiting": 2,
    "paused": 3,
    "queued": 4,
    "failed": 5,
    "done": 6,
}

_ORCHESTRA_STAGE_META: dict[str, tuple[TaskStatus, float | None, str, str]] = {
    "research": ("running", 0.2, "Research", "View"),
    "awaiting_grill": ("waiting", 0.4, "Grill", "Answer"),
    "scaffold": ("running", 0.6, "Scaffold", "View"),
    "build": ("running", 0.8, "Build", "View"),
    "visual_qa": ("running", 0.9, "Visual QA", "View"),
    "completed": ("done", 1.0, "Done", "View"),
    "circuit_open": ("paused", None, "Escalated", "Inspect"),
    "failed": ("failed", None, "Failed", "Inspect"),
}

_MAX_TITLE_CHARS = 120
_MAX_DETAIL_CHARS = 240
_SHORT_SUMMARY_LABEL_CHARS = 32


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _parse_ts(raw: str) -> float:
    if not raw:
        return 0.0
    text = raw.strip()
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def _clamp_progress(value: float | None) -> float | None:
    if value is None:
        return None
    return max(0.0, min(1.0, float(value)))


def _validate_source(source: str) -> TaskSource:
    cleaned = source.strip().lower()
    if cleaned not in _VALID_SOURCES:
        raise ValueError(f"Unknown task source: {source!r}")
    return cleaned  # type: ignore[return-value]


def _validate_status(status: str) -> TaskStatus:
    cleaned = status.strip().lower()
    if cleaned not in _VALID_STATUSES:
        raise ValueError(f"Unknown task status: {status!r}")
    return cleaned  # type: ignore[return-value]


@dataclass(frozen=True, slots=True)
class TaskCard:
    """Single calm, redacted background task card surfaced to HUD/PWA/native bar."""

    card_id: str
    source: TaskSource
    title: str
    status: TaskStatus
    progress: float | None
    detail: str
    updated_at: str
    badge: str
    action_label: str
    deep_link: str
    cancelable: bool

    def to_dict(self) -> dict[str, Any]:
        """Serialize card to a JSON-safe dictionary."""
        return {
            "card_id": self.card_id,
            "source": self.source,
            "title": self.title,
            "status": self.status,
            "progress": self.progress,
            "detail": self.detail,
            "updated_at": self.updated_at,
            "badge": self.badge,
            "action_label": self.action_label,
            "deep_link": self.deep_link,
            "cancelable": self.cancelable,
        }


@dataclass(frozen=True, slots=True)
class TaskInboxSnapshot:
    """Point-in-time snapshot of active and recent background tasks."""

    cards: list[TaskCard]
    active_count: int
    summary_text: str
    degraded_sources: list[str]
    generated_at: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize snapshot to a JSON-safe dictionary."""
        return {
            "cards": [card.to_dict() for card in self.cards],
            "active_count": self.active_count,
            "summary_text": self.summary_text,
            "degraded_sources": list(self.degraded_sources),
            "generated_at": self.generated_at,
        }


def _short_label(title: str) -> str:
    cleaned = " ".join(title.split())
    if len(cleaned) <= _SHORT_SUMMARY_LABEL_CHARS:
        return cleaned
    return f"{cleaned[: _SHORT_SUMMARY_LABEL_CHARS - 1].rstrip()}…"


def _build_summary_text(cards: list[TaskCard]) -> str:
    running = [c for c in cards if c.status == "running"]
    locked = [c for c in cards if c.status == "locked"]
    waiting = [c for c in cards if c.status == "waiting"]
    paused = [c for c in cards if c.status == "paused"]
    failed = [c for c in cards if c.status == "failed"]

    parts: list[str] = []
    if len(running) == 1:
        parts.append(f"{_short_label(running[0].title)} running")
    elif len(running) > 1:
        parts.append(f"{len(running)} running")

    if locked:
        parts.append(f"{len(locked)} locked")

    if waiting:
        inbox_drafts = [c for c in waiting if c.source == "inbox" and c.badge.lower() == "draft"]
        if len(inbox_drafts) == len(waiting):
            noun = "draft" if len(waiting) == 1 else "drafts"
            parts.append(f"{len(waiting)} {noun} waiting")
        else:
            parts.append(f"{len(waiting)} waiting")

    if paused and len(parts) < 3:
        parts.append(f"{len(paused)} paused")

    if failed and len(parts) < 3:
        parts.append(f"{len(failed)} failed")

    if not parts:
        return "All quiet"
    return " · ".join(parts[:3])


class BackgroundTaskInbox:
    """Concurrent, timeout-bounded aggregator across Orchestra, Roster, Inbox, and Cron."""

    def __init__(
        self,
        orchestra_engine: Any | None = None,
        roster_runner: Any | None = None,
        roster_lock_manager: Any | None = None,
        inbox_service: Any | None = None,
        personal_cron: Any | None = None,
        *,
        memory: Any | None = None,
        config: Any | None = None,
        source_timeout_seconds: float = 2.0,
        max_ephemeral: int = 20,
    ) -> None:
        self._orchestra_engine = orchestra_engine
        self._roster_runner = roster_runner
        self._roster_lock_manager = roster_lock_manager
        self._inbox_service = inbox_service
        self._personal_cron = personal_cron
        self._memory = memory
        self._config = config
        self._source_timeout_seconds = max(0.01, float(source_timeout_seconds))
        self._max_ephemeral = max(1, int(max_ephemeral))
        self._ephemeral_lock = threading.RLock()
        self._ephemeral: deque[TaskCard] = deque(maxlen=self._max_ephemeral)

    def _redact(self, text: str, *, max_chars: int) -> str:
        if not text:
            return ""
        cleaned = " ".join(text.split())
        scrubbed = redact_secrets(cleaned, config=self._config)
        if len(scrubbed) <= max_chars:
            return scrubbed
        return f"{scrubbed[: max_chars - 1].rstrip()}…"

    def _resolve_memory(self, preferred_owner: Any | None = None) -> Any | None:
        if preferred_owner is not None:
            owner_mem = getattr(preferred_owner, "_memory", None)
            if owner_mem is not None:
                return owner_mem
        if self._memory is not None:
            return self._memory
        for owner in (
            self._orchestra_engine,
            self._roster_runner,
            self._inbox_service,
            self._personal_cron,
        ):
            if owner is not None:
                owner_mem = getattr(owner, "_memory", None)
                if owner_mem is not None:
                    return owner_mem
        return None

    def track_voice_delegation(
        self,
        title: str,
        *,
        source: TaskSource = "roster",
        status: TaskStatus = "running",
        detail: str = "",
        card_id: str | None = None,
        progress: float | None = None,
        badge: str = "Voice",
        action_label: str = "View",
        deep_link: str = "/#roster",
        cancelable: bool = False,
    ) -> TaskCard:
        """Record or update an ephemeral in-memory voice delegation card (ring-buffered)."""
        valid_source = _validate_source(source)
        valid_status = _validate_status(status)
        cid = card_id.strip() if card_id and card_id.strip() else f"voice:{uuid.uuid4().hex[:12]}"
        card = TaskCard(
            card_id=cid,
            source=valid_source,
            title=self._redact(title, max_chars=_MAX_TITLE_CHARS) or "Voice task",
            status=valid_status,
            progress=_clamp_progress(progress),
            detail=self._redact(detail, max_chars=_MAX_DETAIL_CHARS),
            updated_at=_now_iso(),
            badge=self._redact(badge, max_chars=24) or "Voice",
            action_label=self._redact(action_label, max_chars=24) or "View",
            deep_link=deep_link,
            cancelable=bool(cancelable),
        )
        with self._ephemeral_lock:
            replaced = False
            updated: deque[TaskCard] = deque(maxlen=self._max_ephemeral)
            for existing in self._ephemeral:
                if existing.card_id == cid:
                    updated.append(card)
                    replaced = True
                else:
                    updated.append(existing)
            if not replaced:
                updated.append(card)
            self._ephemeral = updated
        return card

    def _collect_orchestra(self) -> list[TaskCard]:
        engine = self._orchestra_engine
        if engine is None:
            return []
        runs = engine.list_runs(limit=20)
        cards: list[TaskCard] = []
        for run in runs:
            stage_raw = str(getattr(run.stage, "value", run.stage)).strip().lower()
            status, progress, badge, action_label = _ORCHESTRA_STAGE_META.get(
                stage_raw,
                ("queued", None, stage_raw.replace("_", " ").title() or "Orchestra", "View"),
            )
            detail_parts = [f"Stage: {stage_raw.replace('_', ' ')}"]
            if getattr(run, "error_code", None):
                detail_parts.append(str(run.error_code))
            else:
                detail_parts.append(f"Attempt {run.attempt}/{run.max_attempts}")
            updated_at = str(getattr(run, "updated_at", "") or getattr(run, "created_at", "") or "")
            cards.append(
                TaskCard(
                    card_id=f"orchestra:{run.run_id}",
                    source="orchestra",
                    title=(
                        self._redact(str(run.goal), max_chars=_MAX_TITLE_CHARS)
                        or "Orchestra run"
                    ),
                    status=status,
                    progress=_clamp_progress(progress),
                    detail=self._redact(" · ".join(detail_parts), max_chars=_MAX_DETAIL_CHARS),
                    updated_at=updated_at or _now_iso(),
                    badge=badge,
                    action_label=action_label,
                    deep_link=f"/#orchestra/{run.run_id}",
                    cancelable=False,
                )
            )
        return cards

    def _iter_lock_managers(self) -> list[Any]:
        managers: list[Any] = []
        seen_ids: set[int] = set()

        def _add(candidate: Any | None) -> None:
            if candidate is None:
                return
            cid = id(candidate)
            if cid not in seen_ids:
                seen_ids.add(cid)
                managers.append(candidate)

        _add(self._roster_lock_manager)
        if self._roster_runner is not None:
            _add(getattr(self._roster_runner, "_lock_manager", None))
            cached = getattr(self._roster_runner, "_lock_managers", None)
            if isinstance(cached, dict):
                for mgr in list(cached.values()):
                    _add(mgr)
        return managers

    def _collect_roster(self) -> list[TaskCard]:
        cards: list[TaskCard] = []
        now_iso = _now_iso()

        # Active directory write locks (real attribute `_held` on DirectoryWriteLockManager)
        for mgr in self._iter_lock_managers():
            held = getattr(mgr, "_held", None)
            if not isinstance(held, dict) or not held:
                continue
            ws_root = getattr(mgr, "_workspace_root", None)
            ws_label = Path(ws_root).name if ws_root else "workspace"
            for rel_path in sorted(str(k) for k in list(held.keys())):
                safe_rel = self._redact(rel_path, max_chars=160)
                cards.append(
                    TaskCard(
                        card_id=f"roster:lock:{ws_label}:{rel_path}",
                        source="roster",
                        title=self._redact(
                            f"Write lock · {ws_label}", max_chars=_MAX_TITLE_CHARS
                        ),
                        status="locked",
                        progress=None,
                        detail=self._redact(
                            f"Holding {safe_rel}", max_chars=_MAX_DETAIL_CHARS
                        ),
                        updated_at=now_iso,
                        badge="Locked",
                        action_label="View",
                        deep_link="/#roster",
                        cancelable=False,
                    )
                )

        # Recent completed roster dispatches logged to audit_log by RosterRunner.run_task()
        if self._roster_runner is not None:
            mem = self._resolve_memory(self._roster_runner)
            if mem is not None and hasattr(mem, "list_audit_events"):
                events = mem.list_audit_events(event_type="roster_run", limit=10)
                for ev in events:
                    actor = str(ev.get("actor") or "teammate")
                    payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
                    provider = str(payload.get("provider") or "")
                    model = str(payload.get("model") or "")
                    locked_paths = payload.get("locked_paths")
                    detail_parts = []
                    if provider or model:
                        detail_parts.append(f"{provider}:{model}".strip(":"))
                    if isinstance(locked_paths, list) and locked_paths:
                        joined = ", ".join(str(p) for p in locked_paths[:3])
                        detail_parts.append(f"paths: {joined}")
                    cards.append(
                        TaskCard(
                            card_id=f"roster:audit:{ev.get('id')}",
                            source="roster",
                            title=self._redact(actor.title(), max_chars=_MAX_TITLE_CHARS),
                            status="done",
                            progress=1.0,
                            detail=self._redact(
                                " · ".join(detail_parts) or "Roster turn completed",
                                max_chars=_MAX_DETAIL_CHARS,
                            ),
                            updated_at=str(ev.get("created_at") or now_iso),
                            badge="Done",
                            action_label="View",
                            deep_link="/#roster",
                            cancelable=False,
                        )
                    )
        return cards

    def _collect_inbox(self) -> list[TaskCard]:
        svc = self._inbox_service
        if svc is None:
            return []
        mem = self._resolve_memory(svc)
        if mem is None or not hasattr(mem, "list_inbox_triage"):
            return []
        rows = mem.list_inbox_triage(limit=25)
        cards: list[TaskCard] = []
        for row in rows:
            cls = str(row.classification or "").strip().lower()
            has_draft = bool(row.draft_id)
            if row.privacy_blocked or cls == "privacy_blocked":
                status: TaskStatus = "paused"
                badge = "Privacy"
                action_label = "Review"
            elif has_draft:
                status = "waiting"
                badge = "Draft"
                action_label = "Review"
            elif cls in {"needs_reply", "needs_review"}:
                status = "waiting"
                badge = "Inbox"
                action_label = "Review"
            elif cls == "quarantined_unknown":
                status = "done"
                badge = "Quarantined"
                action_label = "View"
            else:
                status = "done"
                badge = "Triaged"
                action_label = "View"

            sender = self._redact(str(row.sender or "unknown"), max_chars=80)
            subject = self._redact(str(row.subject_redacted or "(no subject)"), max_chars=160)
            cards.append(
                TaskCard(
                    card_id=f"inbox:{row.message_id}",
                    source="inbox",
                    title=self._redact(f"Email from {sender}", max_chars=_MAX_TITLE_CHARS),
                    status=status,
                    progress=None,
                    detail=subject,
                    updated_at=str(row.created_at or _now_iso()),
                    badge=badge,
                    action_label=action_label,
                    deep_link="/#inbox",
                    cancelable=False,
                )
            )
        return cards

    def _collect_cron(self) -> list[TaskCard]:
        cron = self._personal_cron
        if cron is None:
            return []
        mem = self._resolve_memory(cron)
        if mem is None or not hasattr(mem, "list_cron_jobs"):
            return []
        jobs = mem.list_cron_jobs(enabled_only=False)
        cards: list[TaskCard] = []
        for job in jobs:
            last_status = str(job.last_status or "").strip().lower()
            if not job.enabled:
                status: TaskStatus = "paused"
                badge = "Paused"
                action_label = "View"
            elif last_status == "running":
                status = "running"
                badge = "Running"
                action_label = "View"
            elif last_status == "failed":
                status = "failed"
                badge = "Failed"
                action_label = "Inspect"
            else:
                status = "queued"
                badge = "Scheduled"
                action_label = "View"

            detail_parts = [f"Next: {job.next_run_at}"]
            if job.cron_expr:
                detail_parts.append(str(job.cron_expr))
            if last_status:
                detail_parts.append(f"Last: {last_status}")
            updated_at = str(job.last_run_at or job.created_at or job.next_run_at or _now_iso())
            cards.append(
                TaskCard(
                    card_id=f"cron:{job.job_id}",
                    source="cron",
                    title=self._redact(str(job.name or job.job_id), max_chars=_MAX_TITLE_CHARS),
                    status=status,
                    progress=None,
                    detail=self._redact(" · ".join(detail_parts), max_chars=_MAX_DETAIL_CHARS),
                    updated_at=updated_at,
                    badge=badge,
                    action_label=action_label,
                    deep_link="/#cron",
                    cancelable=False,
                )
            )
        return cards

    async def _run_source(
        self,
        source_name: TaskSource,
        collector: Callable[[], list[TaskCard]],
    ) -> tuple[TaskSource, list[TaskCard], bool]:
        try:
            cards = await asyncio.wait_for(
                asyncio.to_thread(collector),
                timeout=self._source_timeout_seconds,
            )
            return source_name, cards, False
        except TimeoutError:
            logger.warning(
                "task_inbox.source_failed source=%s err=timeout after %.2fs",
                source_name,
                self._source_timeout_seconds,
            )
            return source_name, [], True
        except Exception as exc:
            safe_err = redact_secrets(str(exc), config=self._config) or type(exc).__name__
            logger.warning(
                "task_inbox.source_failed source=%s err=%s",
                source_name,
                safe_err,
            )
            return source_name, [], True

    async def snapshot(
        self,
        *,
        limit: int = 12,
        include_completed: bool = False,
        source: TaskSource | None = None,
    ) -> TaskInboxSnapshot:
        """Collect task cards across sources concurrently with isolated timeouts."""
        target_sources: tuple[TaskSource, ...] = (
            ALL_TASK_SOURCES if source is None else (_validate_source(source),)
        )

        collectors: dict[TaskSource, Callable[[], list[TaskCard]]] = {
            "orchestra": self._collect_orchestra,
            "roster": self._collect_roster,
            "inbox": self._collect_inbox,
            "cron": self._collect_cron,
        }
        results = await asyncio.gather(
            *(self._run_source(src, collectors[src]) for src in target_sources)
        )

        merged: list[TaskCard] = []
        degraded_sources: list[str] = []
        for src_name, src_cards, is_degraded in results:
            if is_degraded:
                degraded_sources.append(src_name)
            merged.extend(src_cards)

        with self._ephemeral_lock:
            for eph in self._ephemeral:
                if source is None or eph.source == target_sources[0]:
                    merged.append(eph)

        active_count = sum(1 for c in merged if c.status in _ACTIVE_STATUSES)
        summary_text = _build_summary_text(merged)

        visible = merged if include_completed else [c for c in merged if c.status != "done"]
        visible.sort(
            key=lambda c: (
                _STATUS_SORT_ORDER.get(c.status, 99),
                -_parse_ts(c.updated_at),
                c.card_id,
            )
        )
        cap = max(0, int(limit))
        return TaskInboxSnapshot(
            cards=visible[:cap],
            active_count=active_count,
            summary_text=summary_text,
            degraded_sources=degraded_sources,
            generated_at=_now_iso(),
        )

    async def list_by_source(
        self,
        source: TaskSource,
        *,
        limit: int = 12,
        include_completed: bool = False,
    ) -> list[TaskCard]:
        """Return calm-sorted cards strictly for a single validated task source."""
        valid = _validate_source(source)
        snap = await self.snapshot(
            limit=limit,
            include_completed=include_completed,
            source=valid,
        )
        return snap.cards
