"""3-Tier SQLite WAL+FTS5 + Markdown Memory Store for Project Sushi."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import sqlite3
import threading
import uuid
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sushi.core.redaction import redact_secrets, redact_value
from sushi.core.router import ChatMessage

logger = logging.getLogger(__name__)

MAX_TIER1_TURNS = 20
MAX_TIER1_CHARS = 6000
MAX_TIER1_SESSIONS = 64
MAX_CONTEXT_CHARS = 12_000
DEFAULT_APPROVAL_TTL_SECONDS = 600
MAX_TRACE_ENTRY_CHARS = 600
MAX_KNOWLEDGE_NOTE_CHARS = 800
MAX_KNOWLEDGE_NOTES = 500
MAX_MEMORY_MD_CHARS = 2_200
MAX_USER_MD_CHARS = 1_375
DEFAULT_WAL_CHECKPOINT_THRESHOLD_BYTES = 4 * 1024 * 1024  # 4 MB
DEFAULT_WAL_CHECKPOINT_WRITE_INTERVAL = 250

CORE_INVARIANTS = (
    "## Core Invariants\n"
    "- Local-first runtime (<= 384 MB RSS, shell=False, fail-closed SafetyGate).\n"
    "- Require Red-tier approval for deletes, external sends, credentials, or Tier-3 edits."
)

DEFAULT_STATIC_TOOL_DECLARATIONS: tuple[str, ...] = (
    "fast_path: deterministic local time, date, battery, system_status, math, timers, volume, "
    "app launch, workspace delete, shell",
    "browser_cdp: attach-only page_info, dom_snapshot, screenshot, goto_url, "
    "click_at_xy, type_text",
    "cua_mcp: desktop UIA get_desktop_state, click, type, scroll, hotkey",
    "discover_tools: query deferred body/MCP tools by keyword when baseline tools are insufficient",
)

_ALLOWED_TIER3_TARGETS: dict[str, str] = {
    "SOUL.md": "config",
    "USER.md": "data",
    "MEMORY.md": "data",
    "lessons.md": "root",
}

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_DYNAMIC_TAG_RE = re.compile(r"<\s*(/?)\s*dynamic_context\b", re.IGNORECASE)


class MemoryErrorBase(RuntimeError):
    """Base exception for memory store errors."""


class ApprovalError(MemoryErrorBase):
    """Raised when an approval request is invalid, missing, or expired."""


@dataclass(frozen=True, slots=True)
class StoredMessage:
    """Single persisted or working-memory turn."""

    role: str
    content: str
    created_at: str
    session_id: str = "default"
    message_id: int | None = None


@dataclass(frozen=True, slots=True)
class ApprovalRecord:
    """Persistent Red-tier Action Card record."""

    request_id: str
    session_id: str
    tier: str
    action: str
    summary: str
    details: dict[str, Any]
    status: str
    created_at: str
    expires_at: str
    resolved_at: str | None = None


@dataclass(frozen=True, slots=True)
class KnowledgeNote:
    """Evidence-gated, deduplicated compiled knowledge entry."""

    note_id: int
    topic: str
    content: str
    evidence_ref: str
    content_hash: str
    created_at: str
    updated_at: str


def compact_tool_output(raw_text: str, *, max_chars: int = MAX_TRACE_ENTRY_CHARS) -> str:
    """Bound verbose tool/stdout logs using head+tail compaction without losing outcome lines."""
    if max_chars <= 0:
        return ""
    lines = [line.rstrip() for line in raw_text.splitlines() if line.strip()]
    cleaned = "\n".join(lines).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars < 64:
        return cleaned[:max_chars]

    # Reserve room for marker; keep ~60% head, ~40% tail so error/final lines survive
    marker_tpl = "\n...[compacted {n} chars]...\n"
    reserve = len(marker_tpl.format(n=len(cleaned)))
    body_budget = max(16, max_chars - reserve)
    head_len = max(8, (body_budget * 3) // 5)
    tail_len = max(8, body_budget - head_len)
    omitted = max(0, len(cleaned) - head_len - tail_len)
    compacted = f"{cleaned[:head_len]}{marker_tpl.format(n=omitted)}{cleaned[-tail_len:]}"
    return compacted[:max_chars]


def compact_retry_traces(
    turns: Sequence[StoredMessage],
    *,
    max_entry_chars: int = MAX_TRACE_ENTRY_CHARS,
) -> list[StoredMessage]:
    """Collapse older retry/tool traces while keeping the latest trace and user turns intact."""
    if not turns:
        return []

    last_tool_idx = -1
    retry_indices: list[int] = []
    for idx, turn in enumerate(turns):
        if turn.role == "tool":
            last_tool_idx = idx
        elif turn.role == "assistant" and "retry" in turn.content.lower():
            retry_indices.append(idx)

    retry_cutoff_idx = max(
        last_tool_idx,
        retry_indices[-1] if len(retry_indices) >= 2 else -1,
    )

    compacted: list[StoredMessage] = []
    suppressed_retries = 0
    for idx, turn in enumerate(turns):
        is_older_tool = turn.role == "tool" and idx < last_tool_idx
        is_retry_chatter = (
            turn.role == "assistant"
            and idx < retry_cutoff_idx
            and "retry" in turn.content.lower()
        )
        if is_older_tool or is_retry_chatter:
            suppressed_retries += 1
            continue

        if suppressed_retries > 0:
            summary = (
                f"[tool_output] [compacted {suppressed_retries} "
                "earlier retry/tool trace(s)]"
            )
            compacted.append(
                StoredMessage(
                    role="user",
                    content=summary,
                    created_at=turn.created_at,
                    session_id=turn.session_id,
                )
            )
            suppressed_retries = 0

        if turn.role == "tool":
            bounded = compact_tool_output(turn.content, max_chars=max_entry_chars)
            compacted.append(
                StoredMessage(
                    message_id=turn.message_id,
                    session_id=turn.session_id,
                    role="user",
                    content=f"[tool_output] {bounded}",
                    created_at=turn.created_at,
                )
            )
        else:
            compacted.append(turn)
    return compacted


@dataclass(frozen=True, slots=True)
class VerificationRunRecord:
    """Persisted Phase 3 verification pipeline audit row."""

    id: int
    task_id: str
    session_id: str
    safety_tier: str
    attempts_used: int
    status: str
    critic_provider: str | None
    critic_model: str | None
    discrepancies: tuple[str, ...]
    evidence_hash: str
    created_at: str


@dataclass(frozen=True, slots=True)
class CronJobRecord:
    """Persisted personal cron job row."""

    job_id: str
    name: str
    cron_expr: str
    prompt: str
    catch_up_missed: bool
    enabled: bool
    timezone: str
    last_run_at: str | None
    next_run_at: str
    last_status: str | None
    created_at: str


@dataclass(frozen=True, slots=True)
class TriggerRuleRecord:
    """Persisted deterministic local trigger rule."""

    rule_id: str
    source: str
    match_criteria: dict[str, Any]
    action: str
    buffer_minutes: int
    enabled: bool


@dataclass(frozen=True, slots=True)
class TriggerQueueItem:
    """Persisted buffered trigger action (e.g., 7-minute human reply buffer)."""

    item_id: str
    source_msg_id: str
    rule_id: str
    draft_payload: dict[str, Any]
    ready_at: str
    status: str
    created_at: str


@dataclass(frozen=True, slots=True)
class UrgentCallRecord:
    """Persisted urgent notification/call audit row (`ntfy` | `callmebot` | `twilio`)."""

    call_id: str
    alert_id: str
    tier: str
    status: str
    provider_sid: str | None
    created_at: str


@dataclass(frozen=True, slots=True)
class ObservationIndexRow:
    """Layer 1 compact memory observation index row (no `full_text` payload)."""

    obs_id: int
    session_id: str
    kind: str
    title: str
    snippet: str
    token_est: int
    created_at: str


@dataclass(frozen=True, slots=True)
class ObservationRecord:
    """Layer 3 full memory observation payload fetched strictly for selected IDs."""

    obs_id: int
    session_id: str
    kind: str
    title: str
    summary: str
    full_text: str
    token_est: int
    created_at: str


@dataclass(frozen=True, slots=True)
class SkillDraftRecord:
    """Persisted approval-gated distilled SKILL.md draft row."""

    draft_id: str
    skill_name: str
    skill_path: str
    description: str
    content_md: str
    scan_passed: bool
    scan_findings: tuple[dict[str, Any], ...]
    approval_request_id: str | None
    status: str
    created_at: str


@dataclass(frozen=True, slots=True)
class OrchestraRunRecord:
    """Persisted Cross-App Orchestra run cursor and bounded state."""

    run_id: str
    session_id: str
    goal: str
    workspace_root: str
    stage: str
    status: str
    attempt: int
    max_attempts: int
    research_summary: str
    grill_questions: tuple[dict[str, Any], ...]
    grill_answers: dict[str, str]
    scaffold_paths: tuple[str, ...]
    before_png_path: str | None
    after_png_path: str | None
    error_code: str | None
    lease_expires_at: str | None
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class OrchestraStepRecord:
    """Persisted Cross-App Orchestra stage step audit row (disk path only, zero BLOBs)."""

    step_id: int
    run_id: str
    attempt: int
    stage: str
    status: str
    summary: str
    artifact_path: str | None
    created_at: str


@dataclass(frozen=True, slots=True)
class InboxTriageRecord:
    """Persisted bounded Agent Inbox triage metadata row (capped at 200 latest)."""

    triage_id: str
    message_id: str
    sender: str
    subject_redacted: str
    classification: str
    privacy_blocked: bool
    draft_id: str | None
    created_at: str


@dataclass(frozen=True, slots=True)
class SplitOutboxItem:
    """Persisted SUSHI_MODE=split offline Body RPC outbox entry (max 50, 24h TTL)."""

    item_id: str
    idempotency_key: str
    method: str
    params: dict[str, Any]
    safety_tier: str
    status: str
    created_at: str
    expires_at: str
    session_id: str = "default"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _format_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def _parse_iso(raw: str) -> datetime:
    return datetime.fromisoformat(raw)


def _sanitize_fts_query(query: str) -> str:
    tokens = _FTS_TOKEN_RE.findall(query)
    if not tokens:
        return ""
    return " OR ".join(f'"{tok}"' for tok in tokens[:12])


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (set, frozenset)):
        return sorted(str(item) for item in obj)
    return str(obj)


class MemoryStore:
    """3-Tier memory manager: Tier-1 RAM window, Tier-2 SQLite WAL+FTS5, Tier-3 Markdown."""

    def __init__(
        self,
        *,
        data_dir: Path | str = Path("data"),
        config_dir: Path | str = Path("config"),
        root_dir: Path | str | None = None,
        now_fn: Callable[[], datetime] | None = None,
        secrets: Sequence[str] = (),
        wal_checkpoint_threshold_bytes: int = DEFAULT_WAL_CHECKPOINT_THRESHOLD_BYTES,
        wal_checkpoint_write_interval: int = DEFAULT_WAL_CHECKPOINT_WRITE_INTERVAL,
    ) -> None:
        self._data_dir = Path(data_dir)
        self._config_dir = Path(config_dir)
        self._root_dir = (
            Path(root_dir) if root_dir is not None else self._data_dir.parent
        )
        self._now = now_fn or _utc_now
        self._lock = threading.RLock()
        self._secrets: tuple[str, ...] = tuple(s for s in secrets if s)
        self._tier1: OrderedDict[str, deque[StoredMessage]] = OrderedDict()
        self._approval_listeners: list[Callable[[ApprovalRecord], None]] = []
        self._wal_checkpoint_threshold_bytes = max(1024, int(wal_checkpoint_threshold_bytes))
        self._wal_checkpoint_write_interval = max(1, int(wal_checkpoint_write_interval))
        self._writes_since_checkpoint = 0

        self._data_dir.mkdir(parents=True, exist_ok=True)
        self._bootstrap_user_md()

        self._db_path = self._data_dir / "sushi.db"
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._configure_pragmas()
        self._init_schema()

    def register_redaction_secrets(self, secrets: Sequence[str]) -> None:
        """Register additional runtime secrets for redaction before SQLite persistence."""
        with self._lock:
            merged = list(self._secrets)
            for item in secrets:
                if item and item not in merged:
                    merged.append(item)
            self._secrets = tuple(merged)

    def wal_size_bytes(self) -> int:
        """Return current SQLite `-wal` sidecar size in bytes (`0` if absent)."""
        wal_path = Path(f"{self._db_path}-wal")
        try:
            return int(wal_path.stat().st_size)
        except OSError:
            return 0

    def _checkpoint_wal_unlocked(self) -> int:
        row = self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
        busy = int(row[0]) if row is not None else 0
        if busy == 0:
            self._writes_since_checkpoint = 0
        else:
            logger.debug(
                "memory.wal_checkpoint_busy busy=%s log=%s checkpointed=%s",
                busy,
                row[1] if row is not None and len(row) > 1 else -1,
                row[2] if row is not None and len(row) > 2 else -1,
            )
        return self.wal_size_bytes()

    def maybe_checkpoint_wal(self, *, force: bool = False) -> tuple[bool, int]:
        """Run `PRAGMA wal_checkpoint(TRUNCATE)` when forced or `-wal` exceeds threshold."""
        with self._lock:
            wal_bytes = self.wal_size_bytes()
            if force or wal_bytes >= self._wal_checkpoint_threshold_bytes:
                post_bytes = self._checkpoint_wal_unlocked()
                return True, post_bytes
            return False, wal_bytes

    def _commit_unlocked(self) -> None:
        self._conn.commit()
        self._writes_since_checkpoint += 1
        if (
            self._writes_since_checkpoint >= self._wal_checkpoint_write_interval
            or self.wal_size_bytes() >= self._wal_checkpoint_threshold_bytes
        ):
            self._checkpoint_wal_unlocked()

    def integrity_check(self) -> tuple[bool, list[str]]:
        """Run `PRAGMA integrity_check` and return `(ok, messages)`."""
        with self._lock:
            rows = self._conn.execute("PRAGMA integrity_check;").fetchall()
        msgs = [str(row[0]) for row in rows]
        return (msgs == ["ok"], msgs)

    def _bootstrap_user_md(self) -> None:
        user_md = self._data_dir / "USER.md"
        template = self._config_dir / "USER.md.template"
        if not user_md.exists() and template.is_file():
            shutil.copy2(template, user_md)

    def _configure_pragmas(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA cache_size=-8000;")
            self._conn.execute("PRAGMA mmap_size=0;")
            self._conn.execute("PRAGMA foreign_keys=ON;")

    def _init_schema(self) -> None:
        schema = """
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(session_id) REFERENCES sessions(id)
        );

        CREATE INDEX IF NOT EXISTS idx_messages_session_created
            ON messages(session_id, created_at);

        CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
            content,
            content='messages',
            content_rowid='id'
        );

        CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
            INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
        END;

        CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
            INSERT INTO messages_fts(messages_fts, rowid, content)
            VALUES ('delete', old.id, old.content);
        END;

        CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
            INSERT INTO messages_fts(messages_fts, rowid, content)
            VALUES ('delete', old.id, old.content);
            INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
        END;

        CREATE TABLE IF NOT EXISTS pending_approvals (
            request_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            tier TEXT NOT NULL,
            action TEXT NOT NULL,
            summary TEXT NOT NULL,
            details_json TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            resolved_at TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_pending_status_expires
            ON pending_approvals(status, expires_at);

        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL,
            actor TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_audit_created
            ON audit_log(created_at);

        CREATE TABLE IF NOT EXISTS processed_relay_events (
            idempotency_key TEXT PRIMARY KEY,
            processed_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS verification_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            safety_tier TEXT NOT NULL,
            attempts_used INTEGER NOT NULL,
            status TEXT NOT NULL,
            critic_provider TEXT,
            critic_model TEXT,
            discrepancies_json TEXT NOT NULL,
            evidence_hash TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_verification_runs_session_created
            ON verification_runs(session_id, created_at);

        CREATE TABLE IF NOT EXISTS knowledge_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            topic TEXT NOT NULL,
            content TEXT NOT NULL,
            evidence_ref TEXT NOT NULL,
            content_hash TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_knowledge_notes_updated
            ON knowledge_notes(updated_at);

        CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_notes_fts USING fts5(
            topic,
            content,
            content='knowledge_notes',
            content_rowid='id'
        );

        CREATE TRIGGER IF NOT EXISTS knowledge_notes_ai AFTER INSERT ON knowledge_notes BEGIN
            INSERT INTO knowledge_notes_fts(rowid, topic, content)
            VALUES (new.id, new.topic, new.content);
        END;

        CREATE TRIGGER IF NOT EXISTS knowledge_notes_ad AFTER DELETE ON knowledge_notes BEGIN
            INSERT INTO knowledge_notes_fts(knowledge_notes_fts, rowid, topic, content)
            VALUES ('delete', old.id, old.topic, old.content);
        END;

        CREATE TRIGGER IF NOT EXISTS knowledge_notes_au AFTER UPDATE ON knowledge_notes BEGIN
            INSERT INTO knowledge_notes_fts(knowledge_notes_fts, rowid, topic, content)
            VALUES ('delete', old.id, old.topic, old.content);
            INSERT INTO knowledge_notes_fts(rowid, topic, content)
            VALUES (new.id, new.topic, new.content);
        END;

        CREATE TABLE IF NOT EXISTS cron_jobs (
            job_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            cron_expr TEXT NOT NULL,
            prompt TEXT NOT NULL,
            catch_up_missed INTEGER NOT NULL DEFAULT 0,
            enabled INTEGER NOT NULL DEFAULT 1,
            timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
            last_run_at TEXT,
            next_run_at TEXT NOT NULL,
            last_status TEXT,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_cron_jobs_enabled_next
            ON cron_jobs(enabled, next_run_at);

        CREATE TABLE IF NOT EXISTS trigger_rules (
            rule_id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            match_json TEXT NOT NULL,
            action TEXT NOT NULL,
            buffer_minutes INTEGER NOT NULL DEFAULT 0,
            enabled INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS trigger_queue (
            item_id TEXT PRIMARY KEY,
            source_msg_id TEXT UNIQUE NOT NULL,
            rule_id TEXT NOT NULL,
            draft_payload_json TEXT NOT NULL,
            ready_at TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_trigger_queue_status_ready
            ON trigger_queue(status, ready_at);

        CREATE TABLE IF NOT EXISTS trigger_dedup (
            dedup_key TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            processed_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS urgent_call_log (
            call_id TEXT PRIMARY KEY,
            alert_id TEXT NOT NULL,
            tier TEXT NOT NULL,
            status TEXT NOT NULL,
            provider_sid TEXT,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_urgent_call_log_tier_created
            ON urgent_call_log(tier, created_at);

        CREATE INDEX IF NOT EXISTS idx_urgent_call_log_alert
            ON urgent_call_log(alert_id);

        CREATE TABLE IF NOT EXISTS skill_drafts (
            draft_id TEXT PRIMARY KEY,
            skill_name TEXT NOT NULL,
            skill_path TEXT NOT NULL,
            description TEXT NOT NULL,
            content_md TEXT NOT NULL,
            scan_passed INTEGER NOT NULL,
            scan_findings_json TEXT NOT NULL,
            approval_request_id TEXT,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_skill_drafts_status_created
            ON skill_drafts(status, created_at);

        CREATE TABLE IF NOT EXISTS memory_observations (
            obs_id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT NOT NULL,
            full_text TEXT NOT NULL,
            token_est INTEGER NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_memory_observations_created
            ON memory_observations(created_at);

        CREATE VIRTUAL TABLE IF NOT EXISTS memory_observations_fts USING fts5(
            title,
            summary,
            full_text,
            content='memory_observations',
            content_rowid='obs_id'
        );

        CREATE TRIGGER IF NOT EXISTS memory_observations_ai AFTER INSERT ON memory_observations
        BEGIN
            INSERT INTO memory_observations_fts(rowid, title, summary, full_text)
            VALUES (new.obs_id, new.title, new.summary, new.full_text);
        END;

        CREATE TRIGGER IF NOT EXISTS memory_observations_ad AFTER DELETE ON memory_observations
        BEGIN
            INSERT INTO memory_observations_fts(
                memory_observations_fts, rowid, title, summary, full_text
            )
            VALUES ('delete', old.obs_id, old.title, old.summary, old.full_text);
        END;

        CREATE TRIGGER IF NOT EXISTS memory_observations_au AFTER UPDATE ON memory_observations
        BEGIN
            INSERT INTO memory_observations_fts(
                memory_observations_fts, rowid, title, summary, full_text
            )
            VALUES ('delete', old.obs_id, old.title, old.summary, old.full_text);
            INSERT INTO memory_observations_fts(rowid, title, summary, full_text)
            VALUES (new.obs_id, new.title, new.summary, new.full_text);
        END;

        CREATE TABLE IF NOT EXISTS orchestra_runs (
            run_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            goal TEXT NOT NULL,
            workspace_root TEXT NOT NULL,
            stage TEXT NOT NULL,
            status TEXT NOT NULL,
            attempt INTEGER NOT NULL DEFAULT 1,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            research_summary TEXT NOT NULL DEFAULT '',
            grill_questions_json TEXT NOT NULL DEFAULT '[]',
            grill_answers_json TEXT NOT NULL DEFAULT '{}',
            scaffold_paths_json TEXT NOT NULL DEFAULT '[]',
            before_png_path TEXT,
            after_png_path TEXT,
            error_code TEXT,
            lease_expires_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_orchestra_runs_session_updated
            ON orchestra_runs(session_id, updated_at);

        CREATE TABLE IF NOT EXISTS orchestra_steps (
            step_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            attempt INTEGER NOT NULL,
            stage TEXT NOT NULL,
            status TEXT NOT NULL,
            summary TEXT NOT NULL,
            artifact_path TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY(run_id) REFERENCES orchestra_runs(run_id)
        );

        CREATE INDEX IF NOT EXISTS idx_orchestra_steps_run_id
            ON orchestra_steps(run_id, step_id);

        CREATE TABLE IF NOT EXISTS inbox_triage (
            triage_id TEXT PRIMARY KEY,
            message_id TEXT UNIQUE NOT NULL,
            sender TEXT NOT NULL,
            subject_redacted TEXT NOT NULL,
            classification TEXT NOT NULL,
            privacy_blocked INTEGER NOT NULL DEFAULT 0,
            draft_id TEXT,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_inbox_triage_created
            ON inbox_triage(created_at);

        CREATE TABLE IF NOT EXISTS split_outbox (
            item_id TEXT PRIMARY KEY,
            idempotency_key TEXT UNIQUE NOT NULL,
            method TEXT NOT NULL,
            params_json TEXT NOT NULL,
            safety_tier TEXT NOT NULL,
            session_id TEXT NOT NULL DEFAULT 'default',
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_split_outbox_status_expires
            ON split_outbox(status, expires_at);
        """
        with self._lock:
            self._conn.executescript(schema)
            cron_cols = {
                str(r["name"])
                for r in self._conn.execute("PRAGMA table_info(cron_jobs)").fetchall()
            }
            if "timezone" not in cron_cols:
                self._conn.execute(
                    "ALTER TABLE cron_jobs ADD COLUMN timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata'"
                )
            outbox_cols = {
                str(r["name"])
                for r in self._conn.execute("PRAGMA table_info(split_outbox)").fetchall()
            }
            if "session_id" not in outbox_cols:
                self._conn.execute(
                    "ALTER TABLE split_outbox ADD COLUMN "
                    "session_id TEXT NOT NULL DEFAULT 'default'"
                )
            self._conn.commit()

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()

    def _ensure_session_unlocked(self, session_id: str, now_iso: str) -> None:
        self._conn.execute(
            """
            INSERT INTO sessions(id, title, created_at, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET updated_at = excluded.updated_at
            """,
            (session_id, session_id, now_iso, now_iso),
        )

    def add_message(self, session_id: str, role: str, content: str) -> StoredMessage:
        """Persist a turn to Tier-2 SQLite+FTS5 and update the Tier-1 RAM sliding window."""
        now_iso = _format_iso(self._now())
        safe_content = redact_secrets(content, extra_secrets=self._secrets)
        with self._lock:
            self._ensure_session_unlocked(session_id, now_iso)
            cursor = self._conn.execute(
                """
                INSERT INTO messages(session_id, role, content, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (session_id, role, safe_content, now_iso),
            )
            self._commit_unlocked()
            msg = StoredMessage(
                message_id=int(cursor.lastrowid or 0),
                session_id=session_id,
                role=role,
                content=(
                    compact_tool_output(safe_content) if role == "tool" else safe_content
                ),
                created_at=now_iso,
            )
            window = self._touch_tier1_unlocked(session_id)
            window.append(msg)
            self._prune_window(window)
            return msg

    def _touch_tier1_unlocked(
        self, session_id: str, window: deque[StoredMessage] | None = None
    ) -> deque[StoredMessage]:
        if session_id in self._tier1:
            self._tier1.move_to_end(session_id)
            return self._tier1[session_id]
        target = window if window is not None else deque()
        self._tier1[session_id] = target
        while len(self._tier1) > MAX_TIER1_SESSIONS:
            self._tier1.popitem(last=False)
        return target

    def _prune_window(self, window: deque[StoredMessage]) -> None:
        while len(window) > MAX_TIER1_TURNS:
            window.popleft()
        total_chars = sum(len(m.content) for m in window)
        while total_chars > MAX_TIER1_CHARS and len(window) > 1:
            removed = window.popleft()
            total_chars -= len(removed.content)

    def get_tier1_window(self, session_id: str) -> list[StoredMessage]:
        """Return bounded Tier-1 turns for `session_id`, hydrating from SQLite if cold."""
        with self._lock:
            if session_id not in self._tier1:
                rows = self._conn.execute(
                    """
                    SELECT id, session_id, role, content, created_at
                    FROM messages
                    WHERE session_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (session_id, MAX_TIER1_TURNS),
                ).fetchall()
                window: deque[StoredMessage] = deque()
                for row in reversed(rows):
                    raw_role = str(row["role"])
                    raw_content = str(row["content"])
                    window.append(
                        StoredMessage(
                            message_id=int(row["id"]),
                            session_id=str(row["session_id"]),
                            role=raw_role,
                            content=(
                                compact_tool_output(raw_content)
                                if raw_role == "tool"
                                else raw_content
                            ),
                            created_at=str(row["created_at"]),
                        )
                    )
                self._prune_window(window)
                self._touch_tier1_unlocked(session_id, window)
            else:
                self._tier1.move_to_end(session_id)
            return list(self._tier1[session_id])

    def recall(
        self,
        query: str,
        *,
        limit: int = 5,
        exclude_session_id: str | None = None,
    ) -> list[StoredMessage]:
        """Search Tier-2 FTS5 index using BM25 ranking."""
        fts_query = _sanitize_fts_query(query)
        if not fts_query or limit <= 0:
            return []

        sql = """
            SELECT m.id, m.session_id, m.role, m.content, m.created_at
            FROM messages_fts f
            JOIN messages m ON m.id = f.rowid
            WHERE messages_fts MATCH ?
        """
        params: list[Any] = [fts_query]
        if exclude_session_id is not None:
            sql += " AND m.session_id != ?"
            params.append(exclude_session_id)
        sql += " ORDER BY bm25(messages_fts) ASC, m.id DESC LIMIT ?"
        params.append(limit)

        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [
            StoredMessage(
                message_id=int(row["id"]),
                session_id=str(row["session_id"]),
                role=str(row["role"]),
                content=str(row["content"]),
                created_at=str(row["created_at"]),
            )
            for row in rows
        ]

    def add_knowledge_note(
        self,
        *,
        topic: str,
        content: str,
        evidence_ref: str,
    ) -> KnowledgeNote:
        """Persist an evidence-gated, deduplicated knowledge note within bounded capacity."""
        clean_topic = redact_secrets(topic.strip(), extra_secrets=self._secrets)
        clean_evidence = redact_secrets(evidence_ref.strip(), extra_secrets=self._secrets)
        clean_content = redact_secrets(
            compact_tool_output(content, max_chars=MAX_KNOWLEDGE_NOTE_CHARS),
            extra_secrets=self._secrets,
        )
        if not clean_topic or not clean_content:
            raise MemoryErrorBase("Knowledge note topic and content cannot be empty.")
        if not clean_evidence:
            raise MemoryErrorBase(
                "Knowledge note rejected: non-empty evidence_ref is required (evidence-gated)."
            )

        digest_src = f"{clean_topic.lower()}\n{clean_content}".encode()
        content_hash = hashlib.sha256(digest_src).hexdigest()
        now_iso = _format_iso(self._now())

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO knowledge_notes(
                    topic, content, evidence_ref, content_hash, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(content_hash) DO UPDATE SET
                    evidence_ref = excluded.evidence_ref,
                    updated_at = excluded.updated_at
                """,
                (clean_topic, clean_content, clean_evidence, content_hash, now_iso, now_iso),
            )
            count_row = self._conn.execute("SELECT COUNT(*) FROM knowledge_notes").fetchone()
            total = int(count_row[0]) if count_row is not None else 0
            if total > MAX_KNOWLEDGE_NOTES:
                excess = total - MAX_KNOWLEDGE_NOTES
                self._conn.execute(
                    """
                    DELETE FROM knowledge_notes
                    WHERE id IN (
                        SELECT id FROM knowledge_notes
                        ORDER BY updated_at ASC, id ASC
                        LIMIT ?
                    )
                    """,
                    (excess,),
                )
            self._commit_unlocked()
            row = self._conn.execute(
                "SELECT * FROM knowledge_notes WHERE content_hash = ?",
                (content_hash,),
            ).fetchone()
            if row is None:
                raise MemoryErrorBase("Failed to retrieve persisted knowledge note.")
            return KnowledgeNote(
                note_id=int(row["id"]),
                topic=str(row["topic"]),
                content=str(row["content"]),
                evidence_ref=str(row["evidence_ref"]),
                content_hash=str(row["content_hash"]),
                created_at=str(row["created_at"]),
                updated_at=str(row["updated_at"]),
            )

    def recall_knowledge(self, query: str, *, limit: int = 5) -> list[KnowledgeNote]:
        """Search compiled knowledge notes via FTS5 BM25 ranking."""
        fts_query = _sanitize_fts_query(query)
        if not fts_query or limit <= 0:
            return []
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT k.*
                FROM knowledge_notes_fts f
                JOIN knowledge_notes k ON k.id = f.rowid
                WHERE knowledge_notes_fts MATCH ?
                ORDER BY bm25(knowledge_notes_fts) ASC, k.id DESC
                LIMIT ?
                """,
                (fts_query, limit),
            ).fetchall()
        return [
            KnowledgeNote(
                note_id=int(row["id"]),
                topic=str(row["topic"]),
                content=str(row["content"]),
                evidence_ref=str(row["evidence_ref"]),
                content_hash=str(row["content_hash"]),
                created_at=str(row["created_at"]),
                updated_at=str(row["updated_at"]),
            )
            for row in rows
        ]

    def count_knowledge_notes(self) -> int:
        """Return total persisted compiled knowledge note rows."""
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM knowledge_notes").fetchone()
            return int(row[0]) if row is not None else 0

    def read_curated_memory(self) -> tuple[str, str]:
        """Return `(memory_md, user_md)` strictly capped to `2,200` and `1,375` chars."""
        mem_path = self._data_dir / "MEMORY.md"
        user_path = self._data_dir / "USER.md"
        mem = mem_path.read_text(encoding="utf-8").strip() if mem_path.is_file() else ""
        user = user_path.read_text(encoding="utf-8").strip() if user_path.is_file() else ""
        if len(mem) > MAX_MEMORY_MD_CHARS:
            logger.warning(
                "memory.curated_cap_exceeded file=MEMORY.md len=%s cap=%s",
                len(mem),
                MAX_MEMORY_MD_CHARS,
            )
        if len(user) > MAX_USER_MD_CHARS:
            logger.warning(
                "memory.curated_cap_exceeded file=USER.md len=%s cap=%s",
                len(user),
                MAX_USER_MD_CHARS,
            )
        return mem[:MAX_MEMORY_MD_CHARS], user[:MAX_USER_MD_CHARS]

    def _read_tier3_text(self) -> tuple[str, str]:
        soul_path = self._config_dir / "SOUL.md"
        soul = soul_path.read_text(encoding="utf-8").strip() if soul_path.is_file() else ""
        _, user = self.read_curated_memory()
        return soul, user

    def _assemble_static_prefix(
        self,
        soul: str,
        *,
        tool_declarations: Sequence[str] | None = None,
        curated_memory_md: str = "",
    ) -> str:
        decls = (
            DEFAULT_STATIC_TOOL_DECLARATIONS
            if tool_declarations is None
            else tuple(tool_declarations)
        )
        sections: list[str] = []
        if soul:
            sections.append(soul)
        if curated_memory_md:
            sections.append(curated_memory_md[:MAX_MEMORY_MD_CHARS])
        sections.append(CORE_INVARIANTS)
        if decls:
            sections.append("## Tool Declarations\n" + "\n".join(f"- {item}" for item in decls))
        return "\n\n".join(sections)

    def build_static_prefix(
        self,
        *,
        tool_declarations: Sequence[str] | None = None,
    ) -> str:
        """Build the byte-identical static prompt prefix (SOUL + MEMORY + invariants + tools)."""
        soul, _ = self._read_tier3_text()
        memory_md, _ = self.read_curated_memory()
        return self._assemble_static_prefix(
            soul,
            tool_declarations=tool_declarations,
            curated_memory_md=memory_md,
        )

    def _build_dynamic_context(
        self,
        *,
        user_md: str,
        recalled: Sequence[StoredMessage],
        knowledge_hits: Sequence[KnowledgeNote],
        dynamic_state: Mapping[str, Any] | str | None,
    ) -> str:
        sections: list[str] = [f"timestamp: {_format_iso(self._now())}"]
        if user_md:
            sections.append(user_md)
        if knowledge_hits:
            k_lines = [
                f"- [{k.topic} | {k.evidence_ref}] {k.content}" for k in knowledge_hits
            ]
            sections.append("## Compiled Knowledge\n" + "\n".join(k_lines))
        if recalled:
            recall_lines = [f"- [{m.session_id}/{m.role}] {m.content}" for m in recalled]
            sections.append("## Recalled Memory\n" + "\n".join(recall_lines))
        if dynamic_state:
            state_text = (
                json.dumps(
                    dict(dynamic_state),
                    sort_keys=True,
                    ensure_ascii=False,
                    default=_json_default,
                )
                if isinstance(dynamic_state, Mapping)
                else str(dynamic_state).strip()
            )
            if state_text:
                sections.append(f"## Runtime State\n{state_text}")
        body = _DYNAMIC_TAG_RE.sub(
            lambda m: f"&lt;{m.group(1)}dynamic_context",
            "\n\n".join(sections),
        )
        return f"<dynamic_context>\n{body}\n</dynamic_context>"

    def build_prompt_context(
        self,
        *,
        session_id: str,
        query: str,
        max_chars: int = MAX_CONTEXT_CHARS,
        recall_limit: int = 5,
        dynamic_state: Mapping[str, Any] | str | None = None,
        tool_declarations: Sequence[str] | None = None,
    ) -> list[ChatMessage]:
        """Assemble byte-identical static prefix + Tier-1 turns + trailing dynamic context."""
        soul, user_md = self._read_tier3_text()
        memory_md, _ = self.read_curated_memory()
        recalled = self.recall(
            query, limit=recall_limit, exclude_session_id=session_id
        )
        if not recalled:
            recalled = self.recall(query, limit=recall_limit)
        knowledge_hits = self.recall_knowledge(query, limit=recall_limit)

        static_prefix = self._assemble_static_prefix(
            soul,
            tool_declarations=tool_declarations,
            curated_memory_md=memory_md,
        )
        static_budget = max(0, min(len(static_prefix), max(max_chars // 2, max_chars - 4000)))
        if len(static_prefix) > static_budget:
            static_prefix = static_prefix[:static_budget]

        messages: list[ChatMessage] = []
        used_chars = 0
        if static_prefix:
            messages.append(ChatMessage(role="system", content=static_prefix))
            used_chars += len(static_prefix)

        dynamic_text = self._build_dynamic_context(
            user_md=user_md,
            recalled=recalled,
            knowledge_hits=knowledge_hits,
            dynamic_state=dynamic_state,
        )
        context_cap = max(max_chars // 2, max_chars - 4000)
        dynamic_budget = max(0, min(len(dynamic_text), context_cap - used_chars))
        if len(dynamic_text) > dynamic_budget:
            closing_tag = "\n</dynamic_context>"
            min_len = len("<dynamic_context>") + len(closing_tag)
            if dynamic_budget > min_len:
                dynamic_text = dynamic_text[: dynamic_budget - len(closing_tag)] + closing_tag
            else:
                dynamic_text = ""
        used_chars += len(dynamic_text)

        tier1_turns = compact_retry_traces(self.get_tier1_window(session_id))
        selected_turns: list[ChatMessage] = []
        for turn in reversed(tier1_turns):
            role_low = turn.role.strip().lower()
            if role_low == "system":
                safe_role = "user"
                safe_content = f"[session_note] {turn.content}"
            elif role_low == "tool":
                safe_role = "user"
                safe_content = f"[tool_output] {turn.content}"
            else:
                safe_role = turn.role
                safe_content = turn.content

            turn_len = len(safe_content)
            if used_chars + turn_len > max_chars:
                if not selected_turns and max_chars - used_chars > 64:
                    clipped = safe_content[: max_chars - used_chars]
                    selected_turns.append(ChatMessage(role=safe_role, content=clipped))
                break
            selected_turns.append(ChatMessage(role=safe_role, content=safe_content))
            used_chars += turn_len

        selected_turns.reverse()
        if dynamic_text:
            dynamic_msg = ChatMessage(role="user", content=dynamic_text)
            if selected_turns and selected_turns[-1].role == "user":
                messages.extend(selected_turns[:-1])
                messages.append(dynamic_msg)
                messages.append(selected_turns[-1])
            else:
                messages.extend(selected_turns)
                messages.append(dynamic_msg)
        else:
            messages.extend(selected_turns)
        return messages

    def _resolve_tier3_path(self, target_file: str) -> Path:
        if "/" in target_file or "\\" in target_file or ".." in target_file:
            raise ApprovalError(f"Invalid Tier-3 target path '{target_file}'.")
        scope = _ALLOWED_TIER3_TARGETS.get(target_file)
        if scope is None:
            allowed = ", ".join(sorted(_ALLOWED_TIER3_TARGETS))
            raise ApprovalError(
                f"Target '{target_file}' is not an allowed Tier-3 file ({allowed})."
            )
        if scope == "config":
            return self._config_dir / target_file
        if scope == "data":
            return self._data_dir / target_file
        return self._root_dir / target_file

    def _log_audit_unlocked(
        self, event_type: str, actor: str, payload: dict[str, Any]
    ) -> None:
        safe_payload = redact_value(payload, extra_secrets=self._secrets)
        self._conn.execute(
            """
            INSERT INTO audit_log(event_type, actor, payload_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (event_type, actor, json.dumps(safe_payload), _format_iso(self._now())),
        )

    def log_audit(
        self,
        event_type: str,
        actor: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        """Persist a structured audit entry to SQLite `audit_log`."""
        with self._lock:
            self._log_audit_unlocked(event_type, actor, payload or {})
            self._commit_unlocked()

    def register_approval_listener(
        self, callback: Callable[[ApprovalRecord], None]
    ) -> Callable[[], None]:
        """Register a callback invoked whenever an approval resolves or expires."""
        with self._lock:
            self._approval_listeners.append(callback)

        def _unsubscribe() -> None:
            with self._lock:
                if callback in self._approval_listeners:
                    self._approval_listeners.remove(callback)

        return _unsubscribe

    def _notify_approval_listeners(self, record: ApprovalRecord) -> None:
        with self._lock:
            listeners = list(self._approval_listeners)
        for listener in listeners:
            try:
                listener(record)
            except Exception:
                logger.exception(
                    "memory.approval_listener_failed request_id=%s", record.request_id
                )

    def create_pending_approval(
        self,
        *,
        session_id: str,
        tier: str,
        action: str,
        summary: str,
        details: dict[str, Any] | None = None,
        ttl_seconds: float | int = DEFAULT_APPROVAL_TTL_SECONDS,
    ) -> ApprovalRecord:
        """Persist a new Red-tier (or gated) Action Card to SQLite."""
        now_dt = self._now()
        expires_dt = now_dt + timedelta(seconds=ttl_seconds)
        request_id = str(uuid.uuid4())
        safe_summary = redact_secrets(summary, extra_secrets=self._secrets)
        raw_details = details or {}
        scrubbed = redact_value(raw_details, extra_secrets=self._secrets)
        details_payload: dict[str, Any] = (
            dict(scrubbed) if isinstance(scrubbed, dict) else {}
        )
        now_iso = _format_iso(now_dt)
        expires_iso = _format_iso(expires_dt)

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO pending_approvals(
                    request_id, session_id, tier, action, summary,
                    details_json, status, created_at, expires_at, resolved_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, NULL)
                """,
                (
                    request_id,
                    session_id,
                    tier,
                    action,
                    safe_summary,
                    json.dumps(details_payload),
                    now_iso,
                    expires_iso,
                ),
            )
            self._log_audit_unlocked(
                "approval_requested",
                "agent",
                {"request_id": request_id, "tier": tier, "action": action},
            )
            self._commit_unlocked()

        return ApprovalRecord(
            request_id=request_id,
            session_id=session_id,
            tier=tier,
            action=action,
            summary=safe_summary,
            details=details_payload,
            status="pending",
            created_at=now_iso,
            expires_at=expires_iso,
            resolved_at=None,
        )

    def propose_tier3_write(
        self,
        *,
        session_id: str,
        target_file: str,
        new_content: str,
        summary: str,
        ttl_seconds: float | int = DEFAULT_APPROVAL_TTL_SECONDS,
    ) -> ApprovalRecord:
        """Gate an agent-proposed Tier-3 Markdown mutation behind Red approval."""
        resolved_path = self._resolve_tier3_path(target_file)
        if target_file == "MEMORY.md" and len(new_content) > MAX_MEMORY_MD_CHARS:
            raise ApprovalError(
                f"MEMORY.md exceeds {MAX_MEMORY_MD_CHARS} char cap ({len(new_content)} chars)."
            )
        if target_file == "USER.md" and len(new_content) > MAX_USER_MD_CHARS:
            raise ApprovalError(
                f"USER.md exceeds {MAX_USER_MD_CHARS} char cap ({len(new_content)} chars)."
            )
        return self.create_pending_approval(
            session_id=session_id,
            tier="red",
            action="tier3_markdown_write",
            summary=summary,
            details={
                "target_file": target_file,
                "resolved_path": str(resolved_path),
                "new_content": new_content,
            },
            ttl_seconds=ttl_seconds,
        )

    def _row_to_approval(self, row: sqlite3.Row) -> ApprovalRecord:
        return ApprovalRecord(
            request_id=str(row["request_id"]),
            session_id=str(row["session_id"]),
            tier=str(row["tier"]),
            action=str(row["action"]),
            summary=str(row["summary"]),
            details=dict(json.loads(str(row["details_json"]))),
            status=str(row["status"]),
            created_at=str(row["created_at"]),
            expires_at=str(row["expires_at"]),
            resolved_at=str(row["resolved_at"]) if row["resolved_at"] else None,
        )

    def list_pending_approvals(self) -> list[ApprovalRecord]:
        """Return all unresolved, non-expired pending approval cards."""
        now_dt = self._now()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM pending_approvals
                WHERE status = 'pending'
                ORDER BY created_at ASC
                """
            ).fetchall()
        active: list[ApprovalRecord] = []
        for row in rows:
            rec = self._row_to_approval(row)
            if _parse_iso(rec.expires_at) > now_dt:
                active.append(rec)
        return active

    def _expire_approval_unlocked(self, request_id: str, now_dt: datetime) -> ApprovalRecord:
        self._conn.execute(
            """
            UPDATE pending_approvals
            SET status = 'expired', resolved_at = ?
            WHERE request_id = ?
            """,
            (_format_iso(now_dt), request_id),
        )
        self._conn.execute(
            """
            UPDATE skill_drafts
            SET status = 'expired'
            WHERE approval_request_id = ? AND status = 'pending'
            """,
            (request_id,),
        )
        self._log_audit_unlocked("approval_expired", "system", {"request_id": request_id})
        self._commit_unlocked()
        updated = self._conn.execute(
            "SELECT * FROM pending_approvals WHERE request_id = ?",
            (request_id,),
        ).fetchone()
        assert updated is not None
        return self._row_to_approval(updated)

    def expire_orphaned_approvals(
        self,
        *,
        preserve_actions: Sequence[str] = ("tier3_markdown_write",),
    ) -> int:
        """Expire orphaned pending approvals on startup while preserving Tier-3 replay."""
        now_dt = self._now()
        now_iso = _format_iso(now_dt)
        preserved = frozenset(preserve_actions)
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT request_id, action, expires_at
                FROM pending_approvals
                WHERE status = 'pending'
                """
            ).fetchall()
            to_expire: list[tuple[str, str]] = []
            for row in rows:
                req_id = str(row["request_id"])
                action = str(row["action"])
                expires_at = _parse_iso(str(row["expires_at"]))
                if action not in preserved or expires_at <= now_dt:
                    to_expire.append((req_id, action))

            if not to_expire:
                return 0

            for req_id, action in to_expire:
                self._conn.execute(
                    """
                    UPDATE pending_approvals
                    SET status = 'expired', resolved_at = ?
                    WHERE request_id = ?
                    """,
                    (now_iso, req_id),
                )
                if action == "skill_write":
                    self._conn.execute(
                        """
                        UPDATE skill_drafts
                        SET status = 'expired'
                        WHERE approval_request_id = ? AND status = 'pending'
                        """,
                        (req_id,),
                    )
                self._log_audit_unlocked(
                    "approval_orphaned_expired",
                    "system",
                    {"request_id": req_id, "action": action},
                )
            self._commit_unlocked()
            return len(to_expire)

    def count_approvals(self, *, status: str | None = None) -> int:
        """Return count of approval rows, optionally filtered by status."""
        with self._lock:
            if status is None:
                row = self._conn.execute("SELECT COUNT(*) FROM pending_approvals").fetchone()
            else:
                row = self._conn.execute(
                    "SELECT COUNT(*) FROM pending_approvals WHERE status = ?",
                    (status,),
                ).fetchone()
            return int(row[0]) if row is not None else 0

    def resolve_approval(self, request_id: str, *, decision: str) -> ApprovalRecord:
        """Approve or deny a pending card idempotently, applying Tier-3 writes on approve."""
        normalized = decision.strip().lower()
        if normalized not in {"approve", "deny"}:
            raise ApprovalError(f"Invalid approval decision '{decision}'.")

        expired_rec: ApprovalRecord | None = None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM pending_approvals WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if row is None:
                raise ApprovalError(f"Unknown approval request_id '{request_id}'.")

            existing = self._row_to_approval(row)
            if existing.status != "pending":
                return existing

            now_dt = self._now()
            if _parse_iso(existing.expires_at) <= now_dt:
                expired_rec = self._expire_approval_unlocked(request_id, now_dt)
            else:
                new_status = "approved" if normalized == "approve" else "denied"
                resolved_iso = _format_iso(now_dt)

                if new_status == "approved" and existing.action == "tier3_markdown_write":
                    from sushi.body.path_jail import is_symlink_or_junction

                    target_file = str(existing.details.get("target_file", ""))
                    raw_content = str(existing.details.get("new_content", ""))
                    if target_file == "MEMORY.md" and len(raw_content) > MAX_MEMORY_MD_CHARS:
                        raise ApprovalError(
                            f"MEMORY.md exceeds {MAX_MEMORY_MD_CHARS} char cap "
                            f"({len(raw_content)} chars)."
                        )
                    if target_file == "USER.md" and len(raw_content) > MAX_USER_MD_CHARS:
                        raise ApprovalError(
                            f"USER.md exceeds {MAX_USER_MD_CHARS} char cap "
                            f"({len(raw_content)} chars)."
                        )
                    target_path = self._resolve_tier3_path(target_file)
                    if is_symlink_or_junction(target_path.parent) or is_symlink_or_junction(
                        target_path
                    ):
                        raise ApprovalError(
                            f"Tier-3 target '{target_path}' cannot traverse symlinks or junctions."
                        )
                    new_content = redact_secrets(raw_content, extra_secrets=self._secrets)
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    target_path.write_text(new_content, encoding="utf-8")

                self._conn.execute(
                    """
                    UPDATE pending_approvals
                    SET status = ?, resolved_at = ?
                    WHERE request_id = ?
                    """,
                    (new_status, resolved_iso, request_id),
                )
                self._log_audit_unlocked(
                    "approval_resolved",
                    "user",
                    {"request_id": request_id, "decision": normalized, "status": new_status},
                )
                self._commit_unlocked()

                updated = self._conn.execute(
                    "SELECT * FROM pending_approvals WHERE request_id = ?",
                    (request_id,),
                ).fetchone()
                assert updated is not None
                resolved_rec = self._row_to_approval(updated)
        if expired_rec is not None:
            self._notify_approval_listeners(expired_rec)
            raise ApprovalError(f"Approval request '{request_id}' has expired.")
        self._notify_approval_listeners(resolved_rec)
        return resolved_rec

    def expire_approval(self, request_id: str) -> ApprovalRecord:
        """Mark a pending approval row `expired` fail-closed so `/ws` never replays it."""
        now_dt = self._now()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM pending_approvals WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if row is None:
                raise ApprovalError(f"Unknown approval request_id '{request_id}'.")
            existing = self._row_to_approval(row)
            if existing.status != "pending":
                return existing
            expired_rec = self._expire_approval_unlocked(request_id, now_dt)
        self._notify_approval_listeners(expired_rec)
        return expired_rec

    def is_relay_event_processed(self, idempotency_key: str) -> bool:
        """Return True if a Worker relay event key was already committed locally."""
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM processed_relay_events WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            return row is not None

    def mark_relay_event_processed(self, idempotency_key: str) -> bool:
        """Record `idempotency_key` via INSERT OR IGNORE; return True if newly inserted."""
        now_iso = _format_iso(self._now())
        with self._lock:
            cursor = self._conn.execute(
                """
                INSERT OR IGNORE INTO processed_relay_events(idempotency_key, processed_at)
                VALUES (?, ?)
                """,
                (idempotency_key, now_iso),
            )
            self._commit_unlocked()
            return cursor.rowcount > 0

    def commit_relay_event(
        self,
        *,
        idempotency_key: str,
        session_id: str,
        message_role: str | None = None,
        message_content: str | None = None,
        audit_event_type: str = "relay_event_drained",
        audit_payload: dict[str, Any] | None = None,
    ) -> bool:
        """Atomically record idempotency key, optional message turn, and audit entry."""
        now_iso = _format_iso(self._now())
        with self._lock:
            cursor = self._conn.execute(
                """
                INSERT OR IGNORE INTO processed_relay_events(idempotency_key, processed_at)
                VALUES (?, ?)
                """,
                (idempotency_key, now_iso),
            )
            if cursor.rowcount == 0:
                return False

            stored_msg: StoredMessage | None = None
            if message_role is not None and message_content:
                safe_msg_content = redact_secrets(
                    message_content, extra_secrets=self._secrets
                )
                self._ensure_session_unlocked(session_id, now_iso)
                msg_cursor = self._conn.execute(
                    """
                    INSERT INTO messages(session_id, role, content, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (session_id, message_role, safe_msg_content, now_iso),
                )
                stored_msg = StoredMessage(
                    message_id=int(msg_cursor.lastrowid or 0),
                    session_id=session_id,
                    role=message_role,
                    content=safe_msg_content,
                    created_at=now_iso,
                )

            self._log_audit_unlocked(
                audit_event_type,
                "relay_wake_drain",
                audit_payload or {"idempotency_key": idempotency_key},
            )
            self._commit_unlocked()

            if stored_msg is not None:
                window = self._tier1.setdefault(session_id, deque())
                window.append(stored_msg)
                self._prune_window(window)
            return True

    def _row_to_verification_run(self, row: sqlite3.Row) -> VerificationRunRecord:
        raw_disc = json.loads(str(row["discrepancies_json"]))
        discrepancies = (
            tuple(str(item) for item in raw_disc) if isinstance(raw_disc, list) else ()
        )
        return VerificationRunRecord(
            id=int(row["id"]),
            task_id=str(row["task_id"]),
            session_id=str(row["session_id"]),
            safety_tier=str(row["safety_tier"]),
            attempts_used=int(row["attempts_used"]),
            status=str(row["status"]),
            critic_provider=(
                str(row["critic_provider"]) if row["critic_provider"] is not None else None
            ),
            critic_model=(
                str(row["critic_model"]) if row["critic_model"] is not None else None
            ),
            discrepancies=discrepancies,
            evidence_hash=str(row["evidence_hash"]),
            created_at=str(row["created_at"]),
        )

    def record_verification_run(
        self,
        *,
        task_id: str,
        session_id: str,
        safety_tier: str,
        attempts_used: int,
        status: str,
        critic_provider: str | None = None,
        critic_model: str | None = None,
        discrepancies: Sequence[str] = (),
        evidence_hash: str = "",
    ) -> VerificationRunRecord:
        """Persist a 4-stage verification run record without touching Tier-3 Markdown."""
        now_iso = _format_iso(self._now())
        disc_tuple = tuple(
            redact_secrets(str(d), extra_secrets=self._secrets) for d in discrepancies
        )
        with self._lock:
            cursor = self._conn.execute(
                """
                INSERT INTO verification_runs(
                    task_id, session_id, safety_tier, attempts_used, status,
                    critic_provider, critic_model, discrepancies_json,
                    evidence_hash, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    session_id,
                    safety_tier,
                    attempts_used,
                    status,
                    critic_provider,
                    critic_model,
                    json.dumps(list(disc_tuple)),
                    evidence_hash,
                    now_iso,
                ),
            )
            run_id = int(cursor.lastrowid or 0)
            self._log_audit_unlocked(
                "verification_run",
                "verification",
                {
                    "run_id": run_id,
                    "task_id": task_id,
                    "session_id": session_id,
                    "safety_tier": safety_tier,
                    "attempts_used": attempts_used,
                    "status": status,
                },
            )
            self._commit_unlocked()
        return VerificationRunRecord(
            id=run_id,
            task_id=task_id,
            session_id=session_id,
            safety_tier=safety_tier,
            attempts_used=attempts_used,
            status=status,
            critic_provider=critic_provider,
            critic_model=critic_model,
            discrepancies=disc_tuple,
            evidence_hash=evidence_hash,
            created_at=now_iso,
        )

    def list_verification_runs(
        self,
        *,
        session_id: str | None = None,
        limit: int = 20,
    ) -> list[VerificationRunRecord]:
        """Return recent verification audit runs ordered newest-first."""
        if limit <= 0:
            return []
        with self._lock:
            if session_id is None:
                rows = self._conn.execute(
                    "SELECT * FROM verification_runs ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM verification_runs
                    WHERE session_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (session_id, limit),
                ).fetchall()
        return [self._row_to_verification_run(row) for row in rows]

    def _row_to_cron_job(self, row: sqlite3.Row) -> CronJobRecord:
        return CronJobRecord(
            job_id=str(row["job_id"]),
            name=str(row["name"]),
            cron_expr=str(row["cron_expr"]),
            prompt=str(row["prompt"]),
            catch_up_missed=bool(row["catch_up_missed"]),
            enabled=bool(row["enabled"]),
            timezone=str(row["timezone"] or "Asia/Kolkata"),
            last_run_at=str(row["last_run_at"]) if row["last_run_at"] else None,
            next_run_at=str(row["next_run_at"]),
            last_status=str(row["last_status"]) if row["last_status"] else None,
            created_at=str(row["created_at"]),
        )

    def upsert_cron_job(
        self,
        *,
        job_id: str,
        name: str,
        cron_expr: str,
        prompt: str,
        next_run_at: str,
        catch_up_missed: bool = False,
        enabled: bool = True,
        timezone_name: str = "Asia/Kolkata",
    ) -> CronJobRecord:
        """Insert or update a personal cron job in SQLite."""
        now_iso = _format_iso(self._now())
        safe_prompt = redact_secrets(prompt, extra_secrets=self._secrets)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO cron_jobs(
                    job_id, name, cron_expr, prompt, catch_up_missed,
                    enabled, timezone, last_run_at, next_run_at, last_status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    name = excluded.name,
                    cron_expr = excluded.cron_expr,
                    prompt = excluded.prompt,
                    catch_up_missed = excluded.catch_up_missed,
                    enabled = excluded.enabled,
                    timezone = excluded.timezone,
                    next_run_at = excluded.next_run_at
                """,
                (
                    job_id,
                    name,
                    cron_expr,
                    safe_prompt,
                    1 if catch_up_missed else 0,
                    1 if enabled else 0,
                    timezone_name,
                    next_run_at,
                    now_iso,
                ),
            )
            self._commit_unlocked()
            row = self._conn.execute(
                "SELECT * FROM cron_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            assert row is not None
            return self._row_to_cron_job(row)

    def get_cron_job(self, job_id: str) -> CronJobRecord | None:
        """Return a single persisted cron job by ID, or None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM cron_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
        return self._row_to_cron_job(row) if row is not None else None

    def list_cron_jobs(self, *, enabled_only: bool = False) -> list[CronJobRecord]:
        """List persisted personal cron jobs ordered by next_run_at."""
        sql = "SELECT * FROM cron_jobs"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY next_run_at ASC, job_id ASC"
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        return [self._row_to_cron_job(row) for row in rows]

    def record_cron_run(
        self,
        job_id: str,
        *,
        next_run_at: str,
        last_status: str,
        last_run_at: str | None = None,
    ) -> None:
        """Atomically update `last_run_at`, `next_run_at`, and `last_status`."""
        with self._lock:
            if last_run_at is not None:
                self._conn.execute(
                    """
                    UPDATE cron_jobs
                    SET last_run_at = ?, next_run_at = ?, last_status = ?
                    WHERE job_id = ?
                    """,
                    (last_run_at, next_run_at, last_status, job_id),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE cron_jobs
                    SET next_run_at = ?, last_status = ?
                    WHERE job_id = ?
                    """,
                    (next_run_at, last_status, job_id),
                )
            self._commit_unlocked()

    def upsert_trigger_rule(
        self,
        *,
        rule_id: str,
        source: str,
        match_criteria: Mapping[str, Any],
        action: str,
        buffer_minutes: int = 0,
        enabled: bool = True,
    ) -> TriggerRuleRecord:
        """Persist or update a deterministic local trigger rule."""
        safe_match = redact_value(dict(match_criteria), extra_secrets=self._secrets)
        match_json = json.dumps(safe_match, sort_keys=True)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO trigger_rules(
                    rule_id, source, match_json, action, buffer_minutes, enabled
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(rule_id) DO UPDATE SET
                    source = excluded.source,
                    match_json = excluded.match_json,
                    action = excluded.action,
                    buffer_minutes = excluded.buffer_minutes,
                    enabled = excluded.enabled
                """,
                (
                    rule_id,
                    source,
                    match_json,
                    action,
                    max(0, int(buffer_minutes)),
                    1 if enabled else 0,
                ),
            )
            self._commit_unlocked()
        return TriggerRuleRecord(
            rule_id=rule_id,
            source=source,
            match_criteria=dict(safe_match) if isinstance(safe_match, dict) else {},
            action=action,
            buffer_minutes=max(0, int(buffer_minutes)),
            enabled=enabled,
        )

    def list_trigger_rules(
        self, *, source: str | None = None, enabled_only: bool = True
    ) -> list[TriggerRuleRecord]:
        """List deterministic local trigger rules."""
        clauses: list[str] = []
        params: list[Any] = []
        if enabled_only:
            clauses.append("enabled = 1")
        if source is not None:
            clauses.append("source = ?")
            params.append(source)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM trigger_rules {where} ORDER BY rule_id ASC",
                params,
            ).fetchall()
        return [
            TriggerRuleRecord(
                rule_id=str(row["rule_id"]),
                source=str(row["source"]),
                match_criteria=dict(json.loads(str(row["match_json"]))),
                action=str(row["action"]),
                buffer_minutes=int(row["buffer_minutes"]),
                enabled=bool(row["enabled"]),
            )
            for row in rows
        ]

    def claim_trigger_dedup(self, dedup_key: str, *, source: str = "gmail") -> bool:
        """Atomically claim `dedup_key`; returns False if already processed."""
        now_iso = _format_iso(self._now())
        with self._lock:
            cursor = self._conn.execute(
                """
                INSERT OR IGNORE INTO trigger_dedup(dedup_key, source, processed_at)
                VALUES (?, ?, ?)
                """,
                (dedup_key, source, now_iso),
            )
            self._commit_unlocked()
            return int(cursor.rowcount or 0) > 0

    def _row_to_trigger_item(self, row: sqlite3.Row) -> TriggerQueueItem:
        return TriggerQueueItem(
            item_id=str(row["item_id"]),
            source_msg_id=str(row["source_msg_id"]),
            rule_id=str(row["rule_id"]),
            draft_payload=dict(json.loads(str(row["draft_payload_json"]))),
            ready_at=str(row["ready_at"]),
            status=str(row["status"]),
            created_at=str(row["created_at"]),
        )

    def enqueue_trigger_item(
        self,
        *,
        source_msg_id: str,
        rule_id: str,
        draft_payload: Mapping[str, Any],
        ready_at: str,
        status: str = "buffered",
    ) -> TriggerQueueItem:
        """Stage a buffered trigger item (idempotent on unique `source_msg_id`)."""
        now_iso = _format_iso(self._now())
        item_id = str(uuid.uuid4())
        safe_payload = redact_value(dict(draft_payload), extra_secrets=self._secrets)
        payload_json = json.dumps(safe_payload, sort_keys=True)
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO trigger_queue(
                    item_id, source_msg_id, rule_id, draft_payload_json,
                    ready_at, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (item_id, source_msg_id, rule_id, payload_json, ready_at, status, now_iso),
            )
            self._commit_unlocked()
            row = self._conn.execute(
                "SELECT * FROM trigger_queue WHERE source_msg_id = ?",
                (source_msg_id,),
            ).fetchone()
            assert row is not None
            return self._row_to_trigger_item(row)

    def list_trigger_queue(self, *, status: str | None = None) -> list[TriggerQueueItem]:
        """List items in `trigger_queue`, optionally filtered by status."""
        with self._lock:
            if status is None:
                rows = self._conn.execute(
                    "SELECT * FROM trigger_queue ORDER BY created_at ASC"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM trigger_queue WHERE status = ? ORDER BY created_at ASC",
                    (status,),
                ).fetchall()
        return [self._row_to_trigger_item(row) for row in rows]

    def list_due_trigger_items(self, now_iso: str) -> list[TriggerQueueItem]:
        """Return buffered items whose `ready_at <= now_iso`."""
        now_dt = _parse_iso(now_iso)
        items = self.list_trigger_queue(status="buffered")
        return [item for item in items if _parse_iso(item.ready_at) <= now_dt]

    def update_trigger_item_status(
        self,
        item_id: str,
        status: str,
        *,
        expected_status: str | None = None,
    ) -> bool:
        """Transition a `trigger_queue` item status atomically with optional CAS guard."""
        with self._lock:
            if expected_status is None:
                cursor = self._conn.execute(
                    "UPDATE trigger_queue SET status = ? WHERE item_id = ?",
                    (status, item_id),
                )
            else:
                cursor = self._conn.execute(
                    "UPDATE trigger_queue SET status = ? WHERE item_id = ? AND status = ?",
                    (status, item_id, expected_status),
                )
            self._commit_unlocked()
            return int(cursor.rowcount or 0) > 0

    def count_recent_audit_events(self, *, since_iso: str | None = None) -> int:
        """Count audit_log rows (optionally since `since_iso`) for health/drift summaries."""
        with self._lock:
            if since_iso:
                row = self._conn.execute(
                    "SELECT COUNT(*) FROM audit_log WHERE created_at >= ?", (since_iso,)
                ).fetchone()
            else:
                row = self._conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()
        return int(row[0]) if row is not None else 0

    def list_audit_events(
        self,
        *,
        event_type: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Return bounded recent audit_log entries ordered newest-first."""
        cap = max(1, min(100, int(limit)))
        with self._lock:
            if event_type is not None:
                rows = self._conn.execute(
                    """
                    SELECT id, event_type, actor, payload_json, created_at
                    FROM audit_log
                    WHERE event_type = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (event_type, cap),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT id, event_type, actor, payload_json, created_at
                    FROM audit_log
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (cap,),
                ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                payload = json.loads(str(r["payload_json"]))
                if not isinstance(payload, dict):
                    payload = {}
            except ValueError:
                payload = {}
            out.append(
                {
                    "id": int(r["id"]),
                    "event_type": str(r["event_type"]),
                    "actor": str(r["actor"]),
                    "payload": payload,
                    "created_at": str(r["created_at"]),
                }
            )
        return out

    def record_urgent_call(
        self,
        *,
        alert_id: str,
        tier: str,
        status: str,
        provider_sid: str | None = None,
        call_id: str | None = None,
        created_at: str | None = None,
    ) -> UrgentCallRecord:
        """Persist an urgent alert/call attempt in `urgent_call_log`."""
        rec_id = call_id or str(uuid.uuid4())
        now_iso = created_at or _format_iso(self._now())
        safe_sid = (
            redact_secrets(provider_sid, extra_secrets=self._secrets)
            if provider_sid
            else None
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO urgent_call_log(
                    call_id, alert_id, tier, status, provider_sid, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (rec_id, alert_id, tier, status, safe_sid, now_iso),
            )
            self._commit_unlocked()
        return UrgentCallRecord(
            call_id=rec_id,
            alert_id=alert_id,
            tier=tier,
            status=status,
            provider_sid=safe_sid,
            created_at=now_iso,
        )

    def count_urgent_calls(
        self,
        tier: str,
        *,
        since_iso: str,
        statuses: Sequence[str] = ("sent", "escalated"),
    ) -> int:
        """Count urgent calls for `tier` matching `statuses` since `since_iso`."""
        if not statuses:
            return 0
        placeholders = ", ".join("?" for _ in statuses)
        since_dt = _parse_iso(since_iso)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT created_at FROM urgent_call_log
                WHERE tier = ? AND status IN ({placeholders})
                """,
                [tier, *statuses],
            ).fetchall()
        return sum(1 for row in rows if _parse_iso(str(row["created_at"])) >= since_dt)

    def is_alert_acknowledged(self, alert_id: str) -> bool:
        """Return True if `alert_id` has an `acknowledged` entry in `urgent_call_log`."""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT 1 FROM urgent_call_log
                WHERE alert_id = ? AND status = 'acknowledged'
                LIMIT 1
                """,
                (alert_id,),
            ).fetchone()
            return row is not None

    def acknowledge_alert(
        self,
        alert_id: str,
        *,
        tier: str = "pwa",
        provider_sid: str | None = None,
        created_at: str | None = None,
    ) -> UrgentCallRecord:
        """Record an urgent alert acknowledgment in `urgent_call_log`."""
        return self.record_urgent_call(
            alert_id=alert_id,
            tier=tier,
            status="acknowledged",
            provider_sid=provider_sid,
            created_at=created_at,
        )

    def list_urgent_calls(
        self,
        *,
        alert_id: str | None = None,
        limit: int = 50,
    ) -> list[UrgentCallRecord]:
        """List recent `urgent_call_log` rows ordered newest-first."""
        if limit <= 0:
            return []
        with self._lock:
            if alert_id is None:
                rows = self._conn.execute(
                    "SELECT * FROM urgent_call_log ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM urgent_call_log
                    WHERE alert_id = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (alert_id, limit),
                ).fetchall()
        return [
            UrgentCallRecord(
                call_id=str(row["call_id"]),
                alert_id=str(row["alert_id"]),
                tier=str(row["tier"]),
                status=str(row["status"]),
                provider_sid=str(row["provider_sid"]) if row["provider_sid"] else None,
                created_at=str(row["created_at"]),
            )
            for row in rows
        ]

    def add_observation(
        self,
        *,
        session_id: str,
        kind: str,
        title: str,
        summary: str,
        full_text: str,
    ) -> ObservationRecord:
        """Persist a 3-layer progressive observation in `memory_observations` + FTS5."""
        clean_title = redact_secrets(title.strip(), extra_secrets=self._secrets)[:180]
        clean_summary = redact_secrets(summary.strip(), extra_secrets=self._secrets)[:320]
        clean_full = redact_secrets(full_text, extra_secrets=self._secrets)
        if not clean_title:
            raise MemoryErrorBase("Observation title cannot be empty.")
        token_est = max(1, len(clean_full) // 4)
        now_iso = _format_iso(self._now())
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO memory_observations(
                    session_id, kind, title, summary, full_text, token_est, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (session_id, kind, clean_title, clean_summary, clean_full, token_est, now_iso),
            )
            obs_id = int(cur.lastrowid or 0)
            self._commit_unlocked()
        return ObservationRecord(
            obs_id=obs_id,
            session_id=session_id,
            kind=kind,
            title=clean_title,
            summary=clean_summary,
            full_text=clean_full,
            token_est=token_est,
            created_at=now_iso,
        )

    def _row_to_observation_index(self, row: sqlite3.Row) -> ObservationIndexRow:
        raw_summary = str(row["summary"] or "").strip()
        snippet = raw_summary if len(raw_summary) <= 160 else raw_summary[:157] + "..."
        return ObservationIndexRow(
            obs_id=int(row["obs_id"]),
            session_id=str(row["session_id"]),
            kind=str(row["kind"]),
            title=str(row["title"]),
            snippet=snippet,
            token_est=int(row["token_est"]),
            created_at=str(row["created_at"]),
        )

    def search(
        self,
        query: str,
        *,
        limit: int = 10,
        kind: str | None = None,
    ) -> list[ObservationIndexRow]:
        """Layer 1 progressive recall: return compact FTS5 observation index rows."""
        fts_query = _sanitize_fts_query(query)
        if not fts_query or limit <= 0:
            return []
        sql = """
            SELECT m.obs_id, m.session_id, m.kind, m.title, m.summary, m.token_est, m.created_at
            FROM memory_observations_fts f
            JOIN memory_observations m ON m.obs_id = f.rowid
            WHERE memory_observations_fts MATCH ?
        """
        params: list[Any] = [fts_query]
        if kind is not None:
            sql += " AND m.kind = ?"
            params.append(kind)
        sql += " ORDER BY bm25(memory_observations_fts) ASC, m.obs_id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_observation_index(row) for row in rows]

    def timeline(
        self,
        anchor_id: int,
        *,
        before: int = 3,
        after: int = 3,
    ) -> list[ObservationIndexRow]:
        """Layer 2 progressive recall: chronological index window around `anchor_id`."""
        before_n = max(0, int(before))
        after_n = max(0, int(after))
        with self._lock:
            anchor = self._conn.execute(
                """
                SELECT obs_id, session_id, kind, title, summary, token_est, created_at
                FROM memory_observations WHERE obs_id = ?
                """,
                (anchor_id,),
            ).fetchone()
            if anchor is None:
                return []
            prev_rows = self._conn.execute(
                """
                SELECT obs_id, session_id, kind, title, summary, token_est, created_at
                FROM memory_observations
                WHERE obs_id < ?
                ORDER BY obs_id DESC
                LIMIT ?
                """,
                (anchor_id, before_n),
            ).fetchall()
            next_rows = self._conn.execute(
                """
                SELECT obs_id, session_id, kind, title, summary, token_est, created_at
                FROM memory_observations
                WHERE obs_id > ?
                ORDER BY obs_id ASC
                LIMIT ?
                """,
                (anchor_id, after_n),
            ).fetchall()
        ordered = list(reversed(prev_rows)) + [anchor] + list(next_rows)
        return [self._row_to_observation_index(row) for row in ordered]

    def get_observations(self, ids: Sequence[int]) -> list[ObservationRecord]:
        """Layer 3 progressive recall: fetch full payloads only for selected `ids`."""
        clean_ids = [int(i) for i in ids]
        if not clean_ids:
            return []
        placeholders = ", ".join("?" for _ in clean_ids)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM memory_observations WHERE obs_id IN ({placeholders})",
                clean_ids,
            ).fetchall()
        by_id = {
            int(row["obs_id"]): ObservationRecord(
                obs_id=int(row["obs_id"]),
                session_id=str(row["session_id"]),
                kind=str(row["kind"]),
                title=str(row["title"]),
                summary=str(row["summary"]),
                full_text=str(row["full_text"]),
                token_est=int(row["token_est"]),
                created_at=str(row["created_at"]),
            )
            for row in rows
        }
        return [by_id[i] for i in clean_ids if i in by_id]

    def list_recent_observations(self, *, limit: int = 50) -> list[ObservationIndexRow]:
        """Return recent observation index rows newest-first."""
        if limit <= 0:
            return []
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT obs_id, session_id, kind, title, summary, token_est, created_at
                FROM memory_observations
                ORDER BY obs_id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [self._row_to_observation_index(row) for row in rows]

    def _row_to_skill_draft(self, row: sqlite3.Row) -> SkillDraftRecord:
        raw_findings = json.loads(str(row["scan_findings_json"]))
        findings = (
            tuple(dict(item) for item in raw_findings if isinstance(item, dict))
            if isinstance(raw_findings, list)
            else ()
        )
        return SkillDraftRecord(
            draft_id=str(row["draft_id"]),
            skill_name=str(row["skill_name"]),
            skill_path=str(row["skill_path"]),
            description=str(row["description"]),
            content_md=str(row["content_md"]),
            scan_passed=bool(row["scan_passed"]),
            scan_findings=findings,
            approval_request_id=(
                str(row["approval_request_id"]) if row["approval_request_id"] else None
            ),
            status=str(row["status"]),
            created_at=str(row["created_at"]),
        )

    def save_skill_draft(
        self,
        *,
        draft_id: str | None = None,
        skill_name: str,
        skill_path: str,
        description: str,
        content_md: str,
        scan_passed: bool,
        scan_findings: Sequence[Mapping[str, Any]] = (),
        approval_request_id: str | None = None,
        status: str = "pending",
    ) -> SkillDraftRecord:
        """Persist a distilled skill draft into `skill_drafts`."""
        did = draft_id or str(uuid.uuid4())
        now_iso = _format_iso(self._now())
        safe_content = redact_secrets(content_md, extra_secrets=self._secrets)
        findings_list = [dict(f) for f in scan_findings]
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO skill_drafts(
                    draft_id, skill_name, skill_path, description, content_md,
                    scan_passed, scan_findings_json, approval_request_id, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    did,
                    skill_name,
                    skill_path,
                    description,
                    safe_content,
                    1 if scan_passed else 0,
                    json.dumps(findings_list),
                    approval_request_id,
                    status,
                    now_iso,
                ),
            )
            self._commit_unlocked()
            row = self._conn.execute(
                "SELECT * FROM skill_drafts WHERE draft_id = ?", (did,)
            ).fetchone()
            assert row is not None
            return self._row_to_skill_draft(row)

    def get_skill_draft(self, draft_id: str) -> SkillDraftRecord | None:
        """Return a persisted `skill_drafts` record or None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM skill_drafts WHERE draft_id = ?", (draft_id,)
            ).fetchone()
        return self._row_to_skill_draft(row) if row is not None else None

    def list_skill_drafts(self, *, status: str | None = None) -> list[SkillDraftRecord]:
        """List skill drafts ordered newest-first."""
        with self._lock:
            if status is None:
                rows = self._conn.execute(
                    "SELECT * FROM skill_drafts ORDER BY created_at DESC"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM skill_drafts WHERE status = ? ORDER BY created_at DESC",
                    (status,),
                ).fetchall()
        return [self._row_to_skill_draft(row) for row in rows]

    def update_skill_draft_status(
        self,
        draft_id: str,
        *,
        status: str,
        approval_request_id: str | None = None,
    ) -> SkillDraftRecord | None:
        """Update `skill_drafts.status` (and optionally `approval_request_id`)."""
        with self._lock:
            if approval_request_id is not None:
                self._conn.execute(
                    """
                    UPDATE skill_drafts
                    SET status = ?, approval_request_id = ?
                    WHERE draft_id = ?
                    """,
                    (status, approval_request_id, draft_id),
                )
            else:
                self._conn.execute(
                    "UPDATE skill_drafts SET status = ? WHERE draft_id = ?",
                    (status, draft_id),
                )
            self._commit_unlocked()
            row = self._conn.execute(
                "SELECT * FROM skill_drafts WHERE draft_id = ?", (draft_id,)
            ).fetchone()
        return self._row_to_skill_draft(row) if row is not None else None

    def _row_to_orchestra_run(self, row: sqlite3.Row) -> OrchestraRunRecord:
        raw_qs = json.loads(str(row["grill_questions_json"] or "[]"))
        raw_ans = json.loads(str(row["grill_answers_json"] or "{}"))
        raw_paths = json.loads(str(row["scaffold_paths_json"] or "[]"))
        return OrchestraRunRecord(
            run_id=str(row["run_id"]),
            session_id=str(row["session_id"]),
            goal=str(row["goal"]),
            workspace_root=str(row["workspace_root"]),
            stage=str(row["stage"]),
            status=str(row["status"]),
            attempt=int(row["attempt"]),
            max_attempts=int(row["max_attempts"]),
            research_summary=str(row["research_summary"] or ""),
            grill_questions=tuple(dict(q) for q in raw_qs if isinstance(q, dict)),
            grill_answers={str(k): str(v) for k, v in raw_ans.items()}
            if isinstance(raw_ans, dict)
            else {},
            scaffold_paths=tuple(str(p) for p in raw_paths),
            before_png_path=str(row["before_png_path"]) if row["before_png_path"] else None,
            after_png_path=str(row["after_png_path"]) if row["after_png_path"] else None,
            error_code=str(row["error_code"]) if row["error_code"] else None,
            lease_expires_at=str(row["lease_expires_at"]) if row["lease_expires_at"] else None,
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def _row_to_orchestra_step(self, row: sqlite3.Row) -> OrchestraStepRecord:
        return OrchestraStepRecord(
            step_id=int(row["step_id"]),
            run_id=str(row["run_id"]),
            attempt=int(row["attempt"]),
            stage=str(row["stage"]),
            status=str(row["status"]),
            summary=str(row["summary"]),
            artifact_path=str(row["artifact_path"]) if row["artifact_path"] else None,
            created_at=str(row["created_at"]),
        )

    def create_orchestra_run(
        self,
        *,
        run_id: str | None = None,
        session_id: str = "default",
        goal: str,
        workspace_root: str,
        stage: str = "research",
        status: str = "running",
        attempt: int = 1,
        max_attempts: int = 3,
        lease_expires_at: str | None = None,
    ) -> OrchestraRunRecord:
        """Create and persist a new Cross-App Orchestra run record."""
        rid = run_id or str(uuid.uuid4())
        now_iso = _format_iso(self._now())
        safe_goal = redact_secrets(goal, extra_secrets=self._secrets)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO orchestra_runs(
                    run_id, session_id, goal, workspace_root, stage, status,
                    attempt, max_attempts, lease_expires_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    session_id,
                    safe_goal,
                    workspace_root,
                    stage,
                    status,
                    int(attempt),
                    max(1, min(3, int(max_attempts))),
                    lease_expires_at,
                    now_iso,
                    now_iso,
                ),
            )
            self._commit_unlocked()
            row = self._conn.execute(
                "SELECT * FROM orchestra_runs WHERE run_id = ?", (rid,)
            ).fetchone()
            assert row is not None
            return self._row_to_orchestra_run(row)

    def update_orchestra_run(
        self,
        run_id: str,
        *,
        stage: str | None = None,
        status: str | None = None,
        attempt: int | None = None,
        research_summary: str | None = None,
        grill_questions: Sequence[Mapping[str, Any]] | None = None,
        grill_answers: Mapping[str, str] | None = None,
        scaffold_paths: Sequence[str] | None = None,
        before_png_path: str | None = None,
        after_png_path: str | None = None,
        error_code: str | None = None,
        clear_error_code: bool = False,
        lease_expires_at: str | None = None,
    ) -> OrchestraRunRecord | None:
        """Update mutable fields on an existing Orchestra run record."""
        updates: list[str] = ["updated_at = ?"]
        now_iso = _format_iso(self._now())
        params: list[Any] = [now_iso]
        if stage is not None:
            updates.append("stage = ?")
            params.append(stage)
        if status is not None:
            updates.append("status = ?")
            params.append(status)
        if attempt is not None:
            updates.append("attempt = ?")
            params.append(int(attempt))
        if research_summary is not None:
            updates.append("research_summary = ?")
            params.append(
                redact_secrets(research_summary[:8000], extra_secrets=self._secrets)
            )
        if grill_questions is not None:
            safe_qs = redact_value([dict(q) for q in grill_questions], extra_secrets=self._secrets)
            updates.append("grill_questions_json = ?")
            params.append(json.dumps(safe_qs))
        if grill_answers is not None:
            safe_ans = redact_value(dict(grill_answers), extra_secrets=self._secrets)
            updates.append("grill_answers_json = ?")
            params.append(json.dumps(safe_ans))
        if scaffold_paths is not None:
            updates.append("scaffold_paths_json = ?")
            params.append(json.dumps([str(p) for p in scaffold_paths]))
        if before_png_path is not None:
            updates.append("before_png_path = ?")
            params.append(before_png_path)
        if after_png_path is not None:
            updates.append("after_png_path = ?")
            params.append(after_png_path)
        if clear_error_code:
            updates.append("error_code = NULL")
        elif error_code is not None:
            updates.append("error_code = ?")
            params.append(redact_secrets(error_code, extra_secrets=self._secrets))
        if lease_expires_at is not None:
            updates.append("lease_expires_at = ?")
            params.append(lease_expires_at)

        params.append(run_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE orchestra_runs SET {', '.join(updates)} WHERE run_id = ?",
                params,
            )
            self._commit_unlocked()
            row = self._conn.execute(
                "SELECT * FROM orchestra_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        return self._row_to_orchestra_run(row) if row is not None else None

    def get_orchestra_run(self, run_id: str) -> OrchestraRunRecord | None:
        """Return a persisted `orchestra_runs` record by ID, or None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM orchestra_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        return self._row_to_orchestra_run(row) if row is not None else None

    def list_orchestra_runs(
        self, *, session_id: str | None = None, limit: int = 20
    ) -> list[OrchestraRunRecord]:
        """List recent Orchestra runs ordered newest-first."""
        if limit <= 0:
            return []
        with self._lock:
            if session_id is None:
                rows = self._conn.execute(
                    "SELECT * FROM orchestra_runs ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM orchestra_runs
                    WHERE session_id = ?
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (session_id, limit),
                ).fetchall()
        return [self._row_to_orchestra_run(row) for row in rows]

    def append_orchestra_step(
        self,
        *,
        run_id: str,
        attempt: int,
        stage: str,
        status: str,
        summary: str,
        artifact_path: str | None = None,
    ) -> OrchestraStepRecord:
        """Append a bounded Orchestra stage step record (`artifact_path` on disk, zero BLOBs)."""
        now_iso = _format_iso(self._now())
        safe_summary = redact_secrets(summary[:4000], extra_secrets=self._secrets)
        with self._lock:
            cursor = self._conn.execute(
                """
                INSERT INTO orchestra_steps(
                    run_id, attempt, stage, status, summary, artifact_path, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (run_id, int(attempt), stage, status, safe_summary, artifact_path, now_iso),
            )
            step_id = int(cursor.lastrowid or 0)
            self._commit_unlocked()
        return OrchestraStepRecord(
            step_id=step_id,
            run_id=run_id,
            attempt=int(attempt),
            stage=stage,
            status=status,
            summary=safe_summary,
            artifact_path=artifact_path,
            created_at=now_iso,
        )

    def list_orchestra_steps(self, run_id: str) -> list[OrchestraStepRecord]:
        """List step audit records for an Orchestra run in chronological order."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM orchestra_steps WHERE run_id = ? ORDER BY step_id ASC",
                (run_id,),
            ).fetchall()
        return [self._row_to_orchestra_step(row) for row in rows]

    def record_inbox_triage(
        self,
        *,
        message_id: str,
        sender: str,
        subject_redacted: str,
        classification: str,
        privacy_blocked: bool = False,
        draft_id: str | None = None,
        max_rows: int = 200,
    ) -> InboxTriageRecord:
        """Persist bounded Agent Inbox triage metadata, pruning oldest rows over 200."""
        tid = str(uuid.uuid4())
        now_iso = _format_iso(self._now())
        safe_sender = redact_secrets(sender[:256], extra_secrets=self._secrets)
        safe_subject = redact_secrets(subject_redacted[:300], extra_secrets=self._secrets)
        cap = max(1, min(200, int(max_rows)))
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO inbox_triage(
                    triage_id, message_id, sender, subject_redacted,
                    classification, privacy_blocked, draft_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(message_id) DO UPDATE SET
                    classification = excluded.classification,
                    privacy_blocked = excluded.privacy_blocked,
                    draft_id = COALESCE(excluded.draft_id, inbox_triage.draft_id)
                """,
                (
                    tid,
                    message_id,
                    safe_sender,
                    safe_subject,
                    classification,
                    1 if privacy_blocked else 0,
                    draft_id,
                    now_iso,
                ),
            )
            self._conn.execute(
                """
                DELETE FROM inbox_triage
                WHERE triage_id NOT IN (
                    SELECT triage_id FROM inbox_triage
                    ORDER BY rowid DESC
                    LIMIT ?
                )
                """,
                (cap,),
            )
            self._commit_unlocked()
            row = self._conn.execute(
                "SELECT * FROM inbox_triage WHERE message_id = ?",
                (message_id,),
            ).fetchone()
            assert row is not None
            return InboxTriageRecord(
                triage_id=str(row["triage_id"]),
                message_id=str(row["message_id"]),
                sender=str(row["sender"]),
                subject_redacted=str(row["subject_redacted"]),
                classification=str(row["classification"]),
                privacy_blocked=bool(row["privacy_blocked"]),
                draft_id=str(row["draft_id"]) if row["draft_id"] else None,
                created_at=str(row["created_at"]),
            )

    def list_inbox_triage(self, *, limit: int = 50) -> list[InboxTriageRecord]:
        """List recent Agent Inbox triage rows ordered newest-first."""
        if limit <= 0:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM inbox_triage ORDER BY rowid DESC LIMIT ?",
                (min(200, int(limit)),),
            ).fetchall()
        return [
            InboxTriageRecord(
                triage_id=str(r["triage_id"]),
                message_id=str(r["message_id"]),
                sender=str(r["sender"]),
                subject_redacted=str(r["subject_redacted"]),
                classification=str(r["classification"]),
                privacy_blocked=bool(r["privacy_blocked"]),
                draft_id=str(r["draft_id"]) if r["draft_id"] else None,
                created_at=str(r["created_at"]),
            )
            for r in rows
        ]

    def _row_to_split_outbox(self, row: sqlite3.Row) -> SplitOutboxItem:
        try:
            params = json.loads(str(row["params_json"]))
            if not isinstance(params, dict):
                params = {}
        except ValueError:
            params = {}
        keys = set(row.keys()) if hasattr(row, "keys") else set()
        return SplitOutboxItem(
            item_id=str(row["item_id"]),
            idempotency_key=str(row["idempotency_key"]),
            method=str(row["method"]),
            params=params,
            safety_tier=str(row["safety_tier"]),
            status=str(row["status"]),
            created_at=str(row["created_at"]),
            expires_at=str(row["expires_at"]),
            session_id=str(row["session_id"] or "default") if "session_id" in keys else "default",
        )

    def enqueue_split_outbox(
        self,
        *,
        idempotency_key: str,
        method: str,
        params: Mapping[str, Any],
        safety_tier: str,
        session_id: str = "default",
        ttl_hours: int = 24,
        max_pending: int = 50,
    ) -> SplitOutboxItem:
        """Queue a non-Red split RPC item (idempotent, max 50 pending, 24h TTL)."""
        now_dt = self._now()
        now_iso = _format_iso(now_dt)
        expires_iso = _format_iso(now_dt + timedelta(hours=max(1, int(ttl_hours))))
        safe_params = redact_value(dict(params), extra_secrets=self._secrets)
        params_json = json.dumps(safe_params, ensure_ascii=False)
        cap = max(1, min(50, int(max_pending)))
        with self._lock:
            self._conn.execute(
                "DELETE FROM split_outbox WHERE status = 'pending' AND expires_at <= ?",
                (now_iso,),
            )
            existing = self._conn.execute(
                "SELECT * FROM split_outbox WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                self._commit_unlocked()
                return self._row_to_split_outbox(existing)
            count_row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM split_outbox WHERE status = 'pending'",
            ).fetchone()
            pending_cnt = int(count_row["cnt"]) if count_row is not None else 0
            if pending_cnt >= cap:
                raise MemoryErrorBase(
                    f"SPLIT_OUTBOX_FULL: split_outbox reached max {cap} pending items."
                )
            item_id = str(uuid.uuid4())
            clean_session = session_id.strip() or "default"
            self._conn.execute(
                """
                INSERT INTO split_outbox(
                    item_id, idempotency_key, method, params_json,
                    safety_tier, session_id, status, created_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    item_id,
                    idempotency_key,
                    method,
                    params_json,
                    safety_tier,
                    clean_session,
                    now_iso,
                    expires_iso,
                ),
            )
            self._commit_unlocked()
            row = self._conn.execute(
                "SELECT * FROM split_outbox WHERE item_id = ?", (item_id,)
            ).fetchone()
            assert row is not None
            return self._row_to_split_outbox(row)

    def list_pending_split_outbox(self, *, limit: int = 50) -> list[SplitOutboxItem]:
        """List non-expired pending split_outbox items in FIFO order."""
        if limit <= 0:
            return []
        now_iso = _format_iso(self._now())
        with self._lock:
            self._conn.execute(
                "DELETE FROM split_outbox WHERE status = 'pending' AND expires_at <= ?",
                (now_iso,),
            )
            self._commit_unlocked()
            rows = self._conn.execute(
                """
                SELECT * FROM split_outbox
                WHERE status = 'pending'
                ORDER BY rowid ASC
                LIMIT ?
                """,
                (min(50, int(limit)),),
            ).fetchall()
        return [self._row_to_split_outbox(r) for r in rows]

    def mark_split_outbox_sent(self, item_id: str) -> bool:
        """Mark a split_outbox item as sent/acknowledged after Body RPC execution."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE split_outbox SET status = 'sent' WHERE item_id = ? AND status = 'pending'",
                (item_id,),
            )
            self._commit_unlocked()
            return cur.rowcount > 0

    def prune_old_records(self, *, retention_days: int = 30) -> int:
        """Prune aged episodic SQLite rows beyond `retention_days` and truncate WAL."""
        days = max(1, int(retention_days))
        now_dt = self._now()
        now_iso = _format_iso(now_dt)
        cutoff_iso = _format_iso(now_dt - timedelta(days=days))
        deleted = 0
        with self._lock:
            for sql, params in (
                ("DELETE FROM messages WHERE created_at < ?", (cutoff_iso,)),
                ("DELETE FROM audit_log WHERE created_at < ?", (cutoff_iso,)),
                ("DELETE FROM inbox_triage WHERE created_at < ?", (cutoff_iso,)),
                ("DELETE FROM verification_runs WHERE created_at < ?", (cutoff_iso,)),
                ("DELETE FROM urgent_call_log WHERE created_at < ?", (cutoff_iso,)),
                ("DELETE FROM trigger_dedup WHERE processed_at < ?", (cutoff_iso,)),
                (
                    "DELETE FROM split_outbox WHERE expires_at <= ? OR "
                    "(status != 'pending' AND created_at < ?)",
                    (now_iso, cutoff_iso),
                ),
                (
                    "DELETE FROM orchestra_steps WHERE run_id IN ("
                    "SELECT run_id FROM orchestra_runs "
                    "WHERE status IN ('completed', 'failed', 'circuit_open') "
                    "AND updated_at < ?)",
                    (cutoff_iso,),
                ),
                (
                    "DELETE FROM orchestra_runs "
                    "WHERE status IN ('completed', 'failed', 'circuit_open') "
                    "AND updated_at < ?",
                    (cutoff_iso,),
                ),
            ):
                cur = self._conn.execute(sql, params)
                deleted += max(0, int(cur.rowcount))
            self._commit_unlocked()
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error as exc:
                logger.warning("memory.prune_checkpoint_failed err=%s", exc)
        return deleted
