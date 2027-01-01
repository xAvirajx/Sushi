"""3-Tier SQLite WAL+FTS5 + Markdown Memory Store for Project Sushi."""

from __future__ import annotations

import contextlib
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

from sushi.core.config import (
    DEFAULT_EXCLUDE_APPS,
    is_immutable_exclude_app,
    normalize_app_process_name,
)
from sushi.core.memory_graph import (
    VECTOR_DIM,
    EdgeRecord,
    EntityRecord,
    EpisodeRecord,
    HybridRecallHit,
    VectorHit,
    compute_rrf_scores,
    normalize_canonical_key,
    normalize_relation_name,
    pack_float32_vector,
)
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
MAX_MEMORY_MD_CHARS = 2_200
MAX_USER_MD_CHARS = 1_375
DEFAULT_WAL_CHECKPOINT_THRESHOLD_BYTES = 4 * 1024 * 1024  # 4 MB
DEFAULT_WAL_CHECKPOINT_WRITE_INTERVAL = 250

CORE_INVARIANTS = (
    "## Core Invariants\n"
    "- Local-first runtime (<= 1024 MiB idle / 1536 MiB peak RSS, "
    "shell=False, fail-closed SafetyGate).\n"
    "- Require Red-tier approval for deletes, external sends, credentials, or Tier-3 Markdown "
    "edits (SOUL.md/USER.md/MEMORY.md); conversational facts save to sqlite-vec+FTS5 "
    "without approval."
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
_ACTIVE_EDGE_FILTER = "AND e.invalid_at IS NULL AND e.expired_at IS NULL"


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
    salience: float = 1.0
    access_count: int = 0
    archived: bool = False
    last_accessed_at: str | None = None


VALID_APP_TRUST_LEVELS: frozenset[str] = frozenset(
    {"never_capture", "never_act", "always_ask", "normal"}
)
VALID_APP_TRUST_MATCH_MODES: frozenset[str] = frozenset({"substring", "exact", "glob"})
MAX_APP_TRUST_PATTERN_CHARS = 256
MAX_APP_TRUST_NOTES_CHARS = 500


@dataclass(frozen=True, slots=True)
class AppTrustRuleRecord:
    """Persisted per-app / per-window-title trust rule in SQLite."""

    rule_id: str
    process_name: str
    title_pattern: str
    match_mode: str
    trust_level: str
    block_capture: bool
    block_act: bool
    always_ask: bool
    locked: bool
    notes: str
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


@dataclass(frozen=True, slots=True)
class OvernightTodoRecord:
    """Queued bounded read/research/draft TODO for the overnight digest runner."""

    todo_id: int
    title: str
    kind: str
    prompt: str
    target_path_or_url: str
    status: str
    result_summary: str
    error_code: str
    created_at: str
    updated_at: str
    completed_at: str | None = None


@dataclass(frozen=True, slots=True)
class MorningDigestRecord:
    """Structured morning digest persisted to SQLite for UI/Morning Brief delivery."""

    digest_id: int
    digest_date: str
    summary_markdown: str
    completed_count: int
    failed_count: int
    blocked_count: int
    items: list[dict[str, Any]]
    created_at: str


VALID_DAY_JOURNAL_KINDS: frozenset[str] = frozenset({"action", "outbound", "milestone"})


@dataclass(frozen=True, slots=True)
class DayJournalEntry:
    """Persisted redacted day-journal entry for natural-time recall."""

    entry_id: int
    ts: str
    kind: str
    app_name: str
    title: str
    summary: str
    source_ref: str
    metadata: dict[str, Any]
    redacted: bool = True

    def to_dict(self) -> dict[str, Any]:
        """Serialize entry for API/UI JSON responses."""
        return {
            "id": self.entry_id,
            "ts": self.ts,
            "kind": self.kind,
            "app_name": self.app_name,
            "title": self.title,
            "summary": self.summary,
            "source_ref": self.source_ref,
            "metadata": dict(self.metadata),
            "redacted": self.redacted,
        }


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _format_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def _parse_iso(raw: str) -> datetime:
    return datetime.fromisoformat(raw)


def _normalize_journal_ts(
    value: str | datetime | None,
    *,
    default_now: Callable[[], datetime],
) -> str:
    if value is None:
        dt = default_now()
    elif isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value).strip())
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat(timespec="microseconds")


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
        self._vec_enabled = False
        self._load_vec_extension()
        self._configure_pragmas()
        self._init_schema()

    def _load_vec_extension(self) -> None:
        try:
            import sqlite_vec  # type: ignore[import-untyped]

            self._conn.enable_load_extension(True)
            sqlite_vec.load(self._conn)
            self._vec_enabled = True
        except Exception as exc:
            logger.warning("memory.sqlite_vec_unavailable err=%s", exc)
            self._vec_enabled = False
        finally:
            with contextlib.suppress(sqlite3.Error):
                self._conn.enable_load_extension(False)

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
            salience REAL NOT NULL DEFAULT 1.0,
            access_count INTEGER NOT NULL DEFAULT 0,
            archived INTEGER NOT NULL DEFAULT 0,
            last_accessed_at TEXT,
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

        CREATE TABLE IF NOT EXISTS memory_entities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            canonical_key TEXT NOT NULL UNIQUE,
            entity_type TEXT NOT NULL,
            summary TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_accessed_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_memory_entities_type
            ON memory_entities(entity_type);

        CREATE INDEX IF NOT EXISTS idx_memory_entities_accessed
            ON memory_entities(last_accessed_at DESC);

        CREATE VIRTUAL TABLE IF NOT EXISTS memory_entities_fts USING fts5(
            name,
            entity_type,
            summary,
            content='memory_entities',
            content_rowid='id'
        );

        CREATE TRIGGER IF NOT EXISTS memory_entities_ai AFTER INSERT ON memory_entities BEGIN
            INSERT INTO memory_entities_fts(rowid, name, entity_type, summary)
            VALUES (new.id, new.name, new.entity_type, new.summary);
        END;

        CREATE TRIGGER IF NOT EXISTS memory_entities_ad AFTER DELETE ON memory_entities BEGIN
            INSERT INTO memory_entities_fts(
                memory_entities_fts, rowid, name, entity_type, summary
            )
            VALUES ('delete', old.id, old.name, old.entity_type, old.summary);
        END;

        CREATE TRIGGER IF NOT EXISTS memory_entities_au AFTER UPDATE ON memory_entities BEGIN
            INSERT INTO memory_entities_fts(
                memory_entities_fts, rowid, name, entity_type, summary
            )
            VALUES ('delete', old.id, old.name, old.entity_type, old.summary);
            INSERT INTO memory_entities_fts(rowid, name, entity_type, summary)
            VALUES (new.id, new.name, new.entity_type, new.summary);
        END;

        CREATE TABLE IF NOT EXISTS memory_episodes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_type TEXT NOT NULL,
            summary TEXT NOT NULL,
            raw_message_ids TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_memory_episodes_created
            ON memory_episodes(created_at DESC);

        CREATE TABLE IF NOT EXISTS memory_edges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_entity_id INTEGER NOT NULL,
            target_entity_id INTEGER NOT NULL,
            relation TEXT NOT NULL,
            fact_text TEXT NOT NULL,
            confidence REAL NOT NULL DEFAULT 1.0,
            episode_id INTEGER,
            valid_at TEXT NOT NULL,
            invalid_at TEXT,
            expired_at TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY(source_entity_id) REFERENCES memory_entities(id),
            FOREIGN KEY(target_entity_id) REFERENCES memory_entities(id),
            FOREIGN KEY(episode_id) REFERENCES memory_episodes(id)
        );

        CREATE INDEX IF NOT EXISTS idx_memory_edges_src_active
            ON memory_edges(source_entity_id, invalid_at, expired_at);

        CREATE INDEX IF NOT EXISTS idx_memory_edges_tgt_active
            ON memory_edges(target_entity_id, invalid_at, expired_at);

        CREATE INDEX IF NOT EXISTS idx_memory_edges_rel_active
            ON memory_edges(relation, invalid_at);

        CREATE INDEX IF NOT EXISTS idx_memory_edges_valid_at
            ON memory_edges(valid_at DESC);

        CREATE VIRTUAL TABLE IF NOT EXISTS memory_edges_fts USING fts5(
            relation,
            fact_text,
            content='memory_edges',
            content_rowid='id'
        );

        CREATE TRIGGER IF NOT EXISTS memory_edges_ai AFTER INSERT ON memory_edges BEGIN
            INSERT INTO memory_edges_fts(rowid, relation, fact_text)
            VALUES (new.id, new.relation, new.fact_text);
        END;

        CREATE TRIGGER IF NOT EXISTS memory_edges_ad AFTER DELETE ON memory_edges BEGIN
            INSERT INTO memory_edges_fts(memory_edges_fts, rowid, relation, fact_text)
            VALUES ('delete', old.id, old.relation, old.fact_text);
        END;

        CREATE TRIGGER IF NOT EXISTS memory_edges_au AFTER UPDATE ON memory_edges BEGIN
            INSERT INTO memory_edges_fts(memory_edges_fts, rowid, relation, fact_text)
            VALUES ('delete', old.id, old.relation, old.fact_text);
            INSERT INTO memory_edges_fts(rowid, relation, fact_text)
            VALUES (new.id, new.relation, new.fact_text);
        END;

        CREATE TABLE IF NOT EXISTS overnight_todos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            kind TEXT NOT NULL,
            prompt TEXT NOT NULL,
            target_path_or_url TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'queued',
            result_summary TEXT NOT NULL DEFAULT '',
            error_code TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            completed_at TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_overnight_todos_status
            ON overnight_todos(status, created_at ASC);

        CREATE TABLE IF NOT EXISTS morning_digests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            digest_date TEXT NOT NULL,
            summary_markdown TEXT NOT NULL,
            completed_count INTEGER NOT NULL DEFAULT 0,
            failed_count INTEGER NOT NULL DEFAULT 0,
            blocked_count INTEGER NOT NULL DEFAULT 0,
            items_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_morning_digests_created
            ON morning_digests(created_at DESC);

        CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS app_trust_rules (
            id TEXT PRIMARY KEY,
            process_name TEXT NOT NULL DEFAULT '',
            title_pattern TEXT NOT NULL DEFAULT '',
            match_mode TEXT NOT NULL DEFAULT 'substring',
            trust_level TEXT NOT NULL,
            block_capture INTEGER NOT NULL DEFAULT 0,
            block_act INTEGER NOT NULL DEFAULT 0,
            always_ask INTEGER NOT NULL DEFAULT 0,
            locked INTEGER NOT NULL DEFAULT 0,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_app_trust_rules_proc
            ON app_trust_rules(process_name, title_pattern);

        CREATE TABLE IF NOT EXISTS day_journal (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            kind TEXT NOT NULL,
            app_name TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL,
            summary TEXT NOT NULL DEFAULT '',
            source_ref TEXT NOT NULL DEFAULT '',
            metadata_json TEXT NOT NULL DEFAULT '{}',
            redacted INTEGER NOT NULL DEFAULT 1
        );

        CREATE INDEX IF NOT EXISTS idx_day_journal_ts
            ON day_journal(ts DESC);

        CREATE INDEX IF NOT EXISTS idx_day_journal_kind_ts
            ON day_journal(kind, ts DESC);

        CREATE INDEX IF NOT EXISTS idx_day_journal_source_ref
            ON day_journal(source_ref);

        CREATE VIRTUAL TABLE IF NOT EXISTS day_journal_fts USING fts5(
            app_name,
            title,
            summary,
            source_ref,
            content='day_journal',
            content_rowid='id'
        );

        CREATE TRIGGER IF NOT EXISTS day_journal_ai AFTER INSERT ON day_journal BEGIN
            INSERT INTO day_journal_fts(rowid, app_name, title, summary, source_ref)
            VALUES (new.id, new.app_name, new.title, new.summary, new.source_ref);
        END;

        CREATE TRIGGER IF NOT EXISTS day_journal_ad AFTER DELETE ON day_journal BEGIN
            INSERT INTO day_journal_fts(
                day_journal_fts, rowid, app_name, title, summary, source_ref
            )
            VALUES ('delete', old.id, old.app_name, old.title, old.summary, old.source_ref);
        END;

        CREATE TRIGGER IF NOT EXISTS day_journal_au AFTER UPDATE ON day_journal BEGIN
            INSERT INTO day_journal_fts(
                day_journal_fts, rowid, app_name, title, summary, source_ref
            )
            VALUES ('delete', old.id, old.app_name, old.title, old.summary, old.source_ref);
            INSERT INTO day_journal_fts(rowid, app_name, title, summary, source_ref)
            VALUES (new.id, new.app_name, new.title, new.summary, new.source_ref);
        END;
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
            kn_cols = {
                str(r["name"])
                for r in self._conn.execute("PRAGMA table_info(knowledge_notes)").fetchall()
            }
            if "salience" not in kn_cols:
                self._conn.execute(
                    "ALTER TABLE knowledge_notes ADD COLUMN salience REAL NOT NULL DEFAULT 1.0"
                )
            if "access_count" not in kn_cols:
                self._conn.execute(
                    "ALTER TABLE knowledge_notes ADD COLUMN "
                    "access_count INTEGER NOT NULL DEFAULT 0"
                )
            if "archived" not in kn_cols:
                self._conn.execute(
                    "ALTER TABLE knowledge_notes ADD COLUMN archived INTEGER NOT NULL DEFAULT 0"
                )
            if "last_accessed_at" not in kn_cols:
                self._conn.execute(
                    "ALTER TABLE knowledge_notes ADD COLUMN last_accessed_at TEXT"
                )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_knowledge_notes_salience "
                "ON knowledge_notes(archived, salience DESC, updated_at DESC)"
            )
            if self._vec_enabled:
                self._conn.execute(
                    f"""
                    CREATE VIRTUAL TABLE IF NOT EXISTS memory_vectors USING vec0(
                        item_id TEXT PRIMARY KEY,
                        source_type TEXT,
                        embedding float[{VECTOR_DIM}] distance_metric=cosine
                    )
                    """
                )
            self._seed_immutable_app_trust_rules_unlocked()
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
            (session_id, "New Chat" if session_id != "default" else "Main Chat", now_iso, now_iso),
        )

    def create_session(
        self,
        *,
        session_id: str | None = None,
        title: str = "New Chat",
    ) -> dict[str, Any]:
        """Create (or return existing) persisted chat session row."""
        sid = (session_id or f"chat-{uuid.uuid4().hex[:10]}").strip()[:64]
        clean_title = " ".join(str(title or "New Chat").split()).strip()[:64] or "New Chat"
        now_iso = _format_iso(self._now())
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sessions(id, title, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET updated_at = excluded.updated_at
                """,
                (sid, clean_title, now_iso, now_iso),
            )
            self._commit_unlocked()
            row = self._conn.execute(
                "SELECT id, title, created_at, updated_at FROM sessions WHERE id = ?",
                (sid,),
            ).fetchone()
        return {
            "id": str(row["id"]) if row else sid,
            "title": str(row["title"]) if row else clean_title,
            "created_at": str(row["created_at"]) if row else now_iso,
            "updated_at": str(row["updated_at"]) if row else now_iso,
            "message_count": 0,
            "last_message_preview": "",
        }

    def list_sessions(self, *, limit: int = 30) -> list[dict[str, Any]]:
        """List recent persisted chat sessions ordered by newest activity."""
        cap = max(1, min(100, int(limit)))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    s.id,
                    s.title,
                    s.created_at,
                    s.updated_at,
                    (SELECT COUNT(*) FROM messages m
                     WHERE m.session_id = s.id AND m.role IN ('user', 'assistant')) AS msg_count,
                    (SELECT m2.content FROM messages m2
                     WHERE m2.session_id = s.id AND m2.role IN ('user', 'assistant')
                     ORDER BY m2.id DESC LIMIT 1) AS last_msg
                FROM sessions s
                ORDER BY s.updated_at DESC
                LIMIT ?
                """,
                (cap,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            preview = " ".join(str(row["last_msg"] or "").split()).strip()[:80]
            out.append(
                {
                    "id": str(row["id"]),
                    "title": str(row["title"] or row["id"]),
                    "created_at": str(row["created_at"]),
                    "updated_at": str(row["updated_at"]),
                    "message_count": int(row["msg_count"] or 0),
                    "last_message_preview": preview,
                }
            )
        return out

    def get_session_messages(
        self,
        session_id: str,
        *,
        limit: int = 100,
        include_tools: bool = False,
    ) -> list[dict[str, Any]]:
        """Return chronological persisted conversation turns for a session."""
        sid = session_id.strip() or "default"
        cap = max(1, min(500, int(limit)))
        role_clause = "" if include_tools else "AND role IN ('user', 'assistant')"
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT id, session_id, role, content, created_at
                FROM messages
                WHERE session_id = ? {role_clause}
                ORDER BY id DESC
                LIMIT ?
                """,
                (sid, cap),
            ).fetchall()
        return [
            {
                "id": int(row["id"]),
                "session_id": str(row["session_id"]),
                "role": str(row["role"]),
                "content": str(row["content"]),
                "created_at": str(row["created_at"]),
            }
            for row in reversed(rows)
        ]

    def delete_session(self, session_id: str) -> bool:
        """Delete a chat session, its messages, and evict its Tier-1 RAM cache."""
        sid = session_id.strip()
        if not sid:
            return False
        with self._lock:
            self._conn.execute("DELETE FROM messages WHERE session_id = ?", (sid,))
            cur = self._conn.execute("DELETE FROM sessions WHERE id = ?", (sid,))
            self._tier1.pop(sid, None)
            self._commit_unlocked()
            return cur.rowcount > 0

    def add_message(self, session_id: str, role: str, content: str) -> StoredMessage:
        """Persist a turn to Tier-2 SQLite+FTS5 and update the Tier-1 RAM sliding window."""
        now_iso = _format_iso(self._now())
        safe_content = redact_secrets(content, extra_secrets=self._secrets)
        with self._lock:
            self._ensure_session_unlocked(session_id, now_iso)
            if role == "user":
                title_cand = " ".join(safe_content.split()).strip()[:48]
                if title_cand:
                    self._conn.execute(
                        """
                        UPDATE sessions
                        SET title = ?
                        WHERE id = ? AND (title = id OR title IN ('New Chat', 'Main Chat'))
                        """,
                        (title_cand, session_id),
                    )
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

    def _row_to_knowledge_note(self, row: sqlite3.Row) -> KnowledgeNote:
        keys = set(row.keys()) if hasattr(row, "keys") else set()
        return KnowledgeNote(
            note_id=int(row["id"]),
            topic=str(row["topic"]),
            content=str(row["content"]),
            evidence_ref=str(row["evidence_ref"]),
            content_hash=str(row["content_hash"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            salience=float(row["salience"]) if "salience" in keys else 1.0,
            access_count=int(row["access_count"]) if "access_count" in keys else 0,
            archived=bool(row["archived"]) if "archived" in keys else False,
            last_accessed_at=(
                str(row["last_accessed_at"])
                if "last_accessed_at" in keys and row["last_accessed_at"]
                else None
            ),
        )

    def add_knowledge_note(
        self,
        *,
        topic: str,
        content: str,
        evidence_ref: str,
        salience: float = 1.0,
        embedding: Sequence[float] | None = None,
    ) -> KnowledgeNote:
        """Persist an evidence-gated, deduplicated knowledge note with unlimited retention."""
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
        try:
            salience_val = float(salience)
        except (TypeError, ValueError):
            salience_val = 1.0
        if not (0.05 <= salience_val <= 10.0):
            salience_val = (
                max(0.05, min(10.0, salience_val)) if salience_val == salience_val else 1.0
            )

        digest_src = f"{clean_topic.lower()}\n{clean_content}".encode()
        content_hash = hashlib.sha256(digest_src).hexdigest()
        now_iso = _format_iso(self._now())

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO knowledge_notes(
                    topic, content, evidence_ref, content_hash,
                    salience, access_count, archived, last_accessed_at,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?, ?)
                ON CONFLICT(content_hash) DO UPDATE SET
                    evidence_ref = excluded.evidence_ref,
                    salience = MAX(knowledge_notes.salience, excluded.salience),
                    archived = 0,
                    last_accessed_at = excluded.last_accessed_at,
                    updated_at = excluded.updated_at
                """,
                (
                    clean_topic,
                    clean_content,
                    clean_evidence,
                    content_hash,
                    salience_val,
                    now_iso,
                    now_iso,
                    now_iso,
                ),
            )
            self._commit_unlocked()
            row = self._conn.execute(
                "SELECT * FROM knowledge_notes WHERE content_hash = ?",
                (content_hash,),
            ).fetchone()
            if row is None:
                raise MemoryErrorBase("Failed to retrieve persisted knowledge note.")
            note = self._row_to_knowledge_note(row)
            if embedding is not None and self._vec_enabled:
                self._upsert_vector_unlocked(
                    item_id=f"note:{note.note_id}",
                    source_type="knowledge",
                    embedding=embedding,
                )
                self._commit_unlocked()
            return note

    def archive_knowledge_note(self, note_id: int, *, archived: bool = True) -> bool:
        """Mark a knowledge note archived or active without deleting it from SQLite."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE knowledge_notes SET archived = ?, updated_at = ? WHERE id = ?",
                (1 if archived else 0, _format_iso(self._now()), int(note_id)),
            )
            self._commit_unlocked()
            return cur.rowcount > 0

    def recall_knowledge(
        self,
        query: str,
        *,
        limit: int = 5,
        include_archived: bool = False,
    ) -> list[KnowledgeNote]:
        """Search compiled knowledge notes via FTS5 BM25 + salience ranking."""
        fts_query = _sanitize_fts_query(query)
        if not fts_query or limit <= 0:
            return []
        archive_clause = "" if include_archived else "AND k.archived = 0"
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT k.*
                FROM knowledge_notes_fts f
                JOIN knowledge_notes k ON k.id = f.rowid
                WHERE knowledge_notes_fts MATCH ?
                {archive_clause}
                ORDER BY (bm25(knowledge_notes_fts) - (0.35 * k.salience)) ASC, k.id DESC
                LIMIT ?
                """,
                (fts_query, limit),
            ).fetchall()
        return [self._row_to_knowledge_note(row) for row in rows]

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
        graph_hits: Sequence[EdgeRecord] = (),
        dynamic_state: Mapping[str, Any] | str | None,
    ) -> str:
        sections: list[str] = [f"timestamp: {_format_iso(self._now())}"]
        if user_md:
            sections.append(user_md)
        if graph_hits:
            g_lines = [
                f"- [{e.source_name} {e.relation} {e.target_name} | valid_at={e.valid_at}] "
                f"{e.fact_text}"
                for e in graph_hits
            ]
            sections.append("## Active Knowledge Graph\n" + "\n".join(g_lines))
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
        max_history_turns: int | None = None,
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
        graph_hits = self.query_edges(query, limit=recall_limit)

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
            graph_hits=graph_hits,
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
        if max_history_turns is not None and max_history_turns > 0:
            tier1_turns = tier1_turns[-int(max_history_turns) :]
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
        embedding: Sequence[float] | None = None,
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
            if embedding is not None and self._vec_enabled:
                self._upsert_vector_unlocked(
                    item_id=f"obs:{obs_id}",
                    source_type="observation",
                    embedding=embedding,
                )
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

    def record_episode(
        self,
        *,
        source_type: str,
        summary: str,
        raw_message_ids: Sequence[int] = (),
    ) -> EpisodeRecord:
        """Persist an episodic provenance record in `memory_episodes`."""
        clean_source = (source_type.strip() or "chat")[:64]
        clean_summary = redact_secrets(summary.strip(), extra_secrets=self._secrets)[:1000]
        if not clean_summary:
            raise MemoryErrorBase("Episode summary cannot be empty.")
        clean_ids = tuple(int(mid) for mid in raw_message_ids)
        now_iso = _format_iso(self._now())
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO memory_episodes(source_type, summary, raw_message_ids, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (clean_source, clean_summary, json.dumps(list(clean_ids)), now_iso),
            )
            ep_id = int(cur.lastrowid or 0)
            self._commit_unlocked()
        return EpisodeRecord(
            episode_id=ep_id,
            source_type=clean_source,
            summary=clean_summary,
            raw_message_ids=clean_ids,
            created_at=now_iso,
        )

    def _row_to_entity(self, row: sqlite3.Row) -> EntityRecord:
        return EntityRecord(
            entity_id=int(row["id"]),
            name=str(row["name"]),
            canonical_key=str(row["canonical_key"]),
            entity_type=str(row["entity_type"]),
            summary=str(row["summary"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            last_accessed_at=str(row["last_accessed_at"]),
        )

    def upsert_entity(
        self,
        *,
        name: str,
        entity_type: str = "concept",
        summary: str = "",
        canonical_key: str | None = None,
    ) -> EntityRecord:
        """Insert or update a canonical entity node in `memory_entities`."""
        clean_name = redact_secrets(name.strip(), extra_secrets=self._secrets)[:160]
        if not clean_name:
            raise MemoryErrorBase("Entity name cannot be empty.")
        clean_type = (entity_type.strip().lower() or "concept")[:64]
        clean_summary = redact_secrets(summary.strip(), extra_secrets=self._secrets)[:500]
        key = (
            canonical_key.strip().lower()[:180]
            if canonical_key and canonical_key.strip()
            else normalize_canonical_key(clean_name, clean_type)
        )
        now_iso = _format_iso(self._now())
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO memory_entities(
                    name, canonical_key, entity_type, summary,
                    created_at, updated_at, last_accessed_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(canonical_key) DO UPDATE SET
                    name = excluded.name,
                    summary = CASE
                        WHEN length(excluded.summary) > 0 THEN excluded.summary
                        ELSE memory_entities.summary
                    END,
                    updated_at = excluded.updated_at,
                    last_accessed_at = excluded.last_accessed_at
                """,
                (clean_name, key, clean_type, clean_summary, now_iso, now_iso, now_iso),
            )
            self._commit_unlocked()
            row = self._conn.execute(
                "SELECT * FROM memory_entities WHERE canonical_key = ?",
                (key,),
            ).fetchone()
            assert row is not None
            return self._row_to_entity(row)

    def _row_to_edge(self, row: sqlite3.Row) -> EdgeRecord:
        return EdgeRecord(
            edge_id=int(row["id"]),
            source_entity_id=int(row["source_entity_id"]),
            target_entity_id=int(row["target_entity_id"]),
            source_name=str(row["source_name"]),
            target_name=str(row["target_name"]),
            relation=str(row["relation"]),
            fact_text=str(row["fact_text"]),
            confidence=float(row["confidence"]),
            episode_id=int(row["episode_id"]) if row["episode_id"] is not None else None,
            valid_at=str(row["valid_at"]),
            invalid_at=str(row["invalid_at"]) if row["invalid_at"] else None,
            expired_at=str(row["expired_at"]) if row["expired_at"] else None,
            created_at=str(row["created_at"]),
        )

    def _upsert_vector_unlocked(
        self, *, item_id: str, source_type: str, embedding: Sequence[float]
    ) -> bool:
        if not self._vec_enabled:
            return False
        packed = pack_float32_vector(embedding, dim=VECTOR_DIM)
        self._conn.execute("DELETE FROM memory_vectors WHERE item_id = ?", (item_id,))
        self._conn.execute(
            "INSERT INTO memory_vectors(item_id, source_type, embedding) VALUES (?, ?, ?)",
            (item_id, source_type, packed),
        )
        return True

    def upsert_vector(
        self, *, item_id: str, source_type: str, embedding: Sequence[float]
    ) -> bool:
        """Insert or replace a float32 embedding in `memory_vectors` (`vec0`)."""
        if not self._vec_enabled:
            return False
        clean_id = item_id.strip()
        clean_src = source_type.strip() or "edge"
        if not clean_id:
            return False
        with self._lock:
            ok = self._upsert_vector_unlocked(
                item_id=clean_id, source_type=clean_src, embedding=embedding
            )
            self._commit_unlocked()
            return ok

    def search_vectors(
        self,
        query_embedding: Sequence[float],
        *,
        limit: int = 10,
        source_type: str | None = None,
    ) -> list[VectorHit]:
        """Run cosine KNN search against `sqlite-vec` `memory_vectors`."""
        if not self._vec_enabled or limit <= 0:
            return []
        packed = pack_float32_vector(query_embedding, dim=VECTOR_DIM)
        fetch_k = max(1, int(limit)) * (3 if source_type is not None else 1)
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT item_id, source_type, distance
                FROM memory_vectors
                WHERE embedding MATCH ? AND k = ?
                ORDER BY distance ASC
                """,
                (packed, fetch_k),
            ).fetchall()
        hits: list[VectorHit] = []
        for row in rows:
            row_src = str(row["source_type"])
            if source_type is not None and row_src != source_type:
                continue
            hits.append(
                VectorHit(
                    item_id=str(row["item_id"]),
                    source_type=row_src,
                    distance=float(row["distance"]),
                )
            )
            if len(hits) >= limit:
                break
        return hits

    def upsert_bi_temporal_edge(
        self,
        *,
        source_name: str,
        target_name: str,
        relation: str,
        fact_text: str,
        source_type: str = "concept",
        target_type: str = "concept",
        confidence: float = 1.0,
        episode_id: int | None = None,
        valid_at: datetime | str | None = None,
        supersedes: bool = True,
        supersede_edge_ids: Sequence[int] = (),
        embedding: Sequence[float] | None = None,
    ) -> EdgeRecord:
        """Insert a bi-temporal fact edge, setting `invalid_at` on superseded active edges."""
        clean_fact = redact_secrets(fact_text.strip(), extra_secrets=self._secrets)[:800]
        if not clean_fact:
            raise MemoryErrorBase("Graph edge fact_text cannot be empty.")
        clean_rel = normalize_relation_name(relation)
        conf = max(0.0, min(1.0, float(confidence)))
        now_dt = self._now()
        now_iso = _format_iso(now_dt)
        if valid_at is None:
            valid_iso = now_iso
        elif isinstance(valid_at, datetime):
            valid_iso = _format_iso(valid_at)
        else:
            valid_iso = str(valid_at).strip() or now_iso

        src_entity = self.upsert_entity(name=source_name, entity_type=source_type)
        tgt_entity = self.upsert_entity(name=target_name, entity_type=target_type)

        with self._lock:
            existing = self._conn.execute(
                """
                SELECT e.*, s.name AS source_name, t.name AS target_name
                FROM memory_edges e
                JOIN memory_entities s ON s.id = e.source_entity_id
                JOIN memory_entities t ON t.id = e.target_entity_id
                WHERE e.source_entity_id = ?
                  AND e.target_entity_id = ?
                  AND e.relation = ?
                  AND e.fact_text = ?
                  AND e.invalid_at IS NULL
                  AND e.expired_at IS NULL
                ORDER BY e.id DESC
                LIMIT 1
                """,
                (src_entity.entity_id, tgt_entity.entity_id, clean_rel, clean_fact),
            ).fetchone()
            if existing is not None:
                if embedding is not None and self._vec_enabled:
                    self._upsert_vector_unlocked(
                        item_id=f"edge:{int(existing['id'])}",
                        source_type="edge",
                        embedding=embedding,
                    )
                    self._commit_unlocked()
                return self._row_to_edge(existing)

            superseded_ids: list[int] = [int(eid) for eid in supersede_edge_ids]
            if supersedes:
                active_rows = self._conn.execute(
                    """
                    SELECT id FROM memory_edges
                    WHERE source_entity_id = ?
                      AND relation = ?
                      AND invalid_at IS NULL
                      AND expired_at IS NULL
                    """,
                    (src_entity.entity_id, clean_rel),
                ).fetchall()
                for row in active_rows:
                    rid = int(row["id"])
                    if rid not in superseded_ids:
                        superseded_ids.append(rid)

            if superseded_ids:
                placeholders = ", ".join("?" for _ in superseded_ids)
                self._conn.execute(
                    f"""
                    UPDATE memory_edges
                    SET invalid_at = ?
                    WHERE id IN ({placeholders}) AND invalid_at IS NULL
                    """,
                    [valid_iso, *superseded_ids],
                )
                if self._vec_enabled:
                    for old_id in superseded_ids:
                        self._conn.execute(
                            "DELETE FROM memory_vectors WHERE item_id = ?",
                            (f"edge:{old_id}",),
                        )

            cur = self._conn.execute(
                """
                INSERT INTO memory_edges(
                    source_entity_id, target_entity_id, relation, fact_text,
                    confidence, episode_id, valid_at, invalid_at, expired_at, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)
                """,
                (
                    src_entity.entity_id,
                    tgt_entity.entity_id,
                    clean_rel,
                    clean_fact,
                    conf,
                    episode_id,
                    valid_iso,
                    now_iso,
                ),
            )
            new_id = int(cur.lastrowid or 0)
            if embedding is not None and self._vec_enabled:
                self._upsert_vector_unlocked(
                    item_id=f"edge:{new_id}",
                    source_type="edge",
                    embedding=embedding,
                )
            self._commit_unlocked()
            row = self._conn.execute(
                """
                SELECT e.*, s.name AS source_name, t.name AS target_name
                FROM memory_edges e
                JOIN memory_entities s ON s.id = e.source_entity_id
                JOIN memory_entities t ON t.id = e.target_entity_id
                WHERE e.id = ?
                """,
                (new_id,),
            ).fetchone()
            assert row is not None
            return self._row_to_edge(row)

    def invalidate_edge(self, edge_id: int, *, invalid_at: datetime | str | None = None) -> bool:
        """Mark a bi-temporal edge invalid while keeping full historical provenance."""
        ts = (
            _format_iso(invalid_at)
            if isinstance(invalid_at, datetime)
            else (str(invalid_at).strip() if invalid_at else _format_iso(self._now()))
        )
        with self._lock:
            cur = self._conn.execute(
                "UPDATE memory_edges SET invalid_at = ? WHERE id = ? AND invalid_at IS NULL",
                (ts, int(edge_id)),
            )
            if self._vec_enabled:
                self._conn.execute(
                    "DELETE FROM memory_vectors WHERE item_id = ?",
                    (f"edge:{int(edge_id)}",),
                )
            self._commit_unlocked()
            return cur.rowcount > 0

    def query_edges(
        self,
        query: str = "",
        *,
        entity_key: str | None = None,
        include_invalid: bool = False,
        limit: int = 10,
    ) -> list[EdgeRecord]:
        """Query bi-temporal edges; returns only active (`invalid_at IS NULL`) edges by default."""
        if limit <= 0:
            return []
        active_filter = "" if include_invalid else _ACTIVE_EDGE_FILTER
        cleaned_q = query.strip()
        with self._lock:
            if entity_key:
                rows = self._conn.execute(
                    f"""
                    SELECT e.*, s.name AS source_name, t.name AS target_name
                    FROM memory_edges e
                    JOIN memory_entities s ON s.id = e.source_entity_id
                    JOIN memory_entities t ON t.id = e.target_entity_id
                    WHERE (s.canonical_key = ? OR t.canonical_key = ?)
                    {active_filter}
                    ORDER BY e.valid_at DESC, e.id DESC
                    LIMIT ?
                    """,
                    (entity_key.strip().lower(), entity_key.strip().lower(), limit),
                ).fetchall()
                return [self._row_to_edge(r) for r in rows]

            if not cleaned_q:
                rows = self._conn.execute(
                    f"""
                    SELECT e.*, s.name AS source_name, t.name AS target_name
                    FROM memory_edges e
                    JOIN memory_entities s ON s.id = e.source_entity_id
                    JOIN memory_entities t ON t.id = e.target_entity_id
                    WHERE 1=1 {active_filter}
                    ORDER BY e.valid_at DESC, e.id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                return [self._row_to_edge(r) for r in rows]

            fts_q = _sanitize_fts_query(cleaned_q)
            if not fts_q:
                return []
            edge_rows = self._conn.execute(
                f"""
                SELECT e.*, s.name AS source_name, t.name AS target_name
                FROM memory_edges_fts f
                JOIN memory_edges e ON e.id = f.rowid
                JOIN memory_entities s ON s.id = e.source_entity_id
                JOIN memory_entities t ON t.id = e.target_entity_id
                WHERE memory_edges_fts MATCH ?
                {active_filter}
                ORDER BY bm25(memory_edges_fts) ASC, e.valid_at DESC, e.id DESC
                LIMIT ?
                """,
                (fts_q, limit),
            ).fetchall()
            seen_ids: set[int] = set()
            results: list[EdgeRecord] = []
            for r in edge_rows:
                eid = int(r["id"])
                if eid not in seen_ids:
                    seen_ids.add(eid)
                    results.append(self._row_to_edge(r))
            if len(results) < limit:
                ent_rows = self._conn.execute(
                    """
                    SELECT e.id
                    FROM memory_entities_fts f
                    JOIN memory_entities e ON e.id = f.rowid
                    WHERE memory_entities_fts MATCH ?
                    ORDER BY bm25(memory_entities_fts) ASC
                    LIMIT 8
                    """,
                    (fts_q,),
                ).fetchall()
                if ent_rows:
                    ent_ids = [int(er["id"]) for er in ent_rows]
                    ph = ", ".join("?" for _ in ent_ids)
                    linked_rows = self._conn.execute(
                        f"""
                        SELECT e.*, s.name AS source_name, t.name AS target_name
                        FROM memory_edges e
                        JOIN memory_entities s ON s.id = e.source_entity_id
                        JOIN memory_entities t ON t.id = e.target_entity_id
                        WHERE (e.source_entity_id IN ({ph}) OR e.target_entity_id IN ({ph}))
                        {active_filter}
                        ORDER BY e.valid_at DESC, e.id DESC
                        LIMIT ?
                        """,
                        [*ent_ids, *ent_ids, limit],
                    ).fetchall()
                    for r in linked_rows:
                        eid = int(r["id"])
                        if eid not in seen_ids:
                            seen_ids.add(eid)
                            results.append(self._row_to_edge(r))
                            if len(results) >= limit:
                                break
        return results[:limit]

    def memory_graph_stats(self) -> dict[str, Any]:
        """Return counts and vector index health for the bi-temporal memory store."""
        with self._lock:
            ent_row = self._conn.execute("SELECT COUNT(*) FROM memory_entities").fetchone()
            act_row = self._conn.execute(
                "SELECT COUNT(*) FROM memory_edges WHERE invalid_at IS NULL AND expired_at IS NULL"
            ).fetchone()
            sup_row = self._conn.execute(
                "SELECT COUNT(*) FROM memory_edges WHERE invalid_at IS NOT NULL"
            ).fetchone()
            ep_row = self._conn.execute("SELECT COUNT(*) FROM memory_episodes").fetchone()
            vec_count = 0
            if self._vec_enabled:
                v_row = self._conn.execute("SELECT COUNT(*) FROM memory_vectors").fetchone()
                vec_count = int(v_row[0]) if v_row is not None else 0
        return {
            "entities_count": int(ent_row[0]) if ent_row is not None else 0,
            "active_edges_count": int(act_row[0]) if act_row is not None else 0,
            "superseded_edges_count": int(sup_row[0]) if sup_row is not None else 0,
            "episodes_count": int(ep_row[0]) if ep_row is not None else 0,
            "vectors_count": vec_count,
            "vec_enabled": self._vec_enabled,
            "vector_dim": VECTOR_DIM,
            "vector_health": "ready" if self._vec_enabled else "fts_graph_fallback",
        }

    def graph_timeline(
        self,
        entity_query: str,
        *,
        include_invalid: bool = True,
        limit: int = 20,
    ) -> list[EdgeRecord]:
        """Return chronological bi-temporal edge history for entities matching `entity_query`."""
        cleaned = entity_query.strip()
        if not cleaned or limit <= 0:
            return []
        fts_q = _sanitize_fts_query(cleaned)
        active_filter = "" if include_invalid else _ACTIVE_EDGE_FILTER
        with self._lock:
            ent_ids: list[int] = []
            if fts_q:
                ent_rows = self._conn.execute(
                    """
                    SELECT e.id
                    FROM memory_entities_fts f
                    JOIN memory_entities e ON e.id = f.rowid
                    WHERE memory_entities_fts MATCH ?
                    ORDER BY bm25(memory_entities_fts) ASC
                    LIMIT 10
                    """,
                    (fts_q,),
                ).fetchall()
                ent_ids = [int(r["id"]) for r in ent_rows]
            if not ent_ids:
                return self.query_edges(cleaned, include_invalid=include_invalid, limit=limit)
            placeholders = ", ".join("?" for _ in ent_ids)
            rows = self._conn.execute(
                f"""
                SELECT e.*, s.name AS source_name, t.name AS target_name
                FROM memory_edges e
                JOIN memory_entities s ON s.id = e.source_entity_id
                JOIN memory_entities t ON t.id = e.target_entity_id
                WHERE (e.source_entity_id IN ({placeholders})
                       OR e.target_entity_id IN ({placeholders}))
                {active_filter}
                ORDER BY e.valid_at DESC, e.id DESC
                LIMIT ?
                """,
                [*ent_ids, *ent_ids, limit],
            ).fetchall()
        return [self._row_to_edge(r) for r in rows]

    def hybrid_recall(
        self,
        query: str,
        *,
        limit: int = 10,
        query_embedding: Sequence[float] | None = None,
        rrf_k: int = 60,
        include_invalid: bool = False,
    ) -> list[HybridRecallHit]:
        """Fuse FTS5, sqlite-vec semantic KNN, and active bi-temporal graph edges via RRF."""
        if limit <= 0:
            return []
        cleaned_q = query.strip()
        fts_q = _sanitize_fts_query(cleaned_q)
        if not fts_q and query_embedding is None:
            return []

        candidate_k = max(20, int(limit) * 3)
        active_filter = "" if include_invalid else _ACTIVE_EDGE_FILTER
        ranked_lists: list[list[str]] = []
        weights: list[float] = []
        payloads: dict[str, tuple[str, str, str, str, dict[str, Any]]] = {}

        with self._lock:
            # 1. Bi-temporal knowledge graph edges (FTS5 on edges + entity-linked active edges)
            graph_ids: list[str] = []
            if fts_q:
                edge_rows = self._conn.execute(
                    f"""
                    SELECT e.*, s.name AS source_name, t.name AS target_name
                    FROM memory_edges_fts f
                    JOIN memory_edges e ON e.id = f.rowid
                    JOIN memory_entities s ON s.id = e.source_entity_id
                    JOIN memory_entities t ON t.id = e.target_entity_id
                    WHERE memory_edges_fts MATCH ?
                    {active_filter}
                    ORDER BY bm25(memory_edges_fts) ASC, e.valid_at DESC, e.id DESC
                    LIMIT ?
                    """,
                    (fts_q, candidate_k),
                ).fetchall()
                for row in edge_rows:
                    item_id = f"edge:{int(row['id'])}"
                    if item_id not in payloads:
                        payloads[item_id] = (
                            "graph_edge",
                            f"{row['source_name']} [{row['relation']}] {row['target_name']}",
                            str(row["fact_text"])[:200],
                            str(row["valid_at"]),
                            {
                                "edge_id": int(row["id"]),
                                "relation": str(row["relation"]),
                                "valid_at": str(row["valid_at"]),
                                "invalid_at": row["invalid_at"],
                            },
                        )
                    if item_id not in graph_ids:
                        graph_ids.append(item_id)

                ent_rows = self._conn.execute(
                    """
                    SELECT e.id
                    FROM memory_entities_fts f
                    JOIN memory_entities e ON e.id = f.rowid
                    WHERE memory_entities_fts MATCH ?
                    ORDER BY bm25(memory_entities_fts) ASC
                    LIMIT 8
                    """,
                    (fts_q,),
                ).fetchall()
                if ent_rows:
                    ent_ids = [int(r["id"]) for r in ent_rows]
                    ph = ", ".join("?" for _ in ent_ids)
                    linked_rows = self._conn.execute(
                        f"""
                        SELECT e.*, s.name AS source_name, t.name AS target_name
                        FROM memory_edges e
                        JOIN memory_entities s ON s.id = e.source_entity_id
                        JOIN memory_entities t ON t.id = e.target_entity_id
                        WHERE (e.source_entity_id IN ({ph}) OR e.target_entity_id IN ({ph}))
                        {active_filter}
                        ORDER BY e.valid_at DESC, e.id DESC
                        LIMIT ?
                        """,
                        [*ent_ids, *ent_ids, candidate_k],
                    ).fetchall()
                    for row in linked_rows:
                        item_id = f"edge:{int(row['id'])}"
                        if item_id not in payloads:
                            payloads[item_id] = (
                                "graph_edge",
                                f"{row['source_name']} [{row['relation']}] {row['target_name']}",
                                str(row["fact_text"])[:200],
                                str(row["valid_at"]),
                                {
                                    "edge_id": int(row["id"]),
                                    "relation": str(row["relation"]),
                                    "valid_at": str(row["valid_at"]),
                                    "invalid_at": row["invalid_at"],
                                },
                            )
                        if item_id not in graph_ids:
                            graph_ids.append(item_id)
            if graph_ids:
                ranked_lists.append(graph_ids)
                weights.append(1.25)

            # 2. sqlite-vec semantic nearest neighbors
            vec_ids: list[str] = []
            if query_embedding is not None and self._vec_enabled:
                packed = pack_float32_vector(query_embedding, dim=VECTOR_DIM)
                vec_rows = self._conn.execute(
                    """
                    SELECT item_id, source_type, distance
                    FROM memory_vectors
                    WHERE embedding MATCH ? AND k = ?
                    ORDER BY distance ASC
                    """,
                    (packed, candidate_k),
                ).fetchall()
                for vr in vec_rows:
                    vid = str(vr["item_id"])
                    vdist = float(vr["distance"])
                    if vid.startswith("edge:"):
                        eid = int(vid.split(":", 1)[1])
                        erow = self._conn.execute(
                            """
                            SELECT e.*, s.name AS source_name, t.name AS target_name
                            FROM memory_edges e
                            JOIN memory_entities s ON s.id = e.source_entity_id
                            JOIN memory_entities t ON t.id = e.target_entity_id
                            WHERE e.id = ?
                            """,
                            (eid,),
                        ).fetchone()
                        if erow is None:
                            continue
                        if not include_invalid and (
                            erow["invalid_at"] is not None or erow["expired_at"] is not None
                        ):
                            continue
                        if vid not in payloads:
                            payloads[vid] = (
                                "graph_edge",
                                f"{erow['source_name']} [{erow['relation']}] {erow['target_name']}",
                                str(erow["fact_text"])[:200],
                                str(erow["valid_at"]),
                                {
                                    "edge_id": eid,
                                    "relation": str(erow["relation"]),
                                    "valid_at": str(erow["valid_at"]),
                                    "invalid_at": erow["invalid_at"],
                                    "distance": vdist,
                                },
                            )
                        vec_ids.append(vid)
                    elif vid.startswith("obs:"):
                        oid = int(vid.split(":", 1)[1])
                        if vid not in payloads:
                            orow = self._conn.execute(
                                "SELECT obs_id, session_id, kind, title, summary, created_at "
                                "FROM memory_observations WHERE obs_id = ?",
                                (oid,),
                            ).fetchone()
                            if orow is None:
                                continue
                            payloads[vid] = (
                                "observation",
                                str(orow["title"])[:160],
                                str(orow["summary"])[:200],
                                str(orow["created_at"]),
                                {
                                    "obs_id": oid,
                                    "session_id": str(orow["session_id"]),
                                    "kind": str(orow["kind"]),
                                    "distance": vdist,
                                },
                            )
                        vec_ids.append(vid)
                    elif vid.startswith("note:"):
                        nid = int(vid.split(":", 1)[1])
                        if vid not in payloads:
                            nrow = self._conn.execute(
                                "SELECT id, topic, content, evidence_ref, archived, updated_at "
                                "FROM knowledge_notes WHERE id = ?",
                                (nid,),
                            ).fetchone()
                            if nrow is None or bool(nrow["archived"]):
                                continue
                            payloads[vid] = (
                                "knowledge",
                                str(nrow["topic"])[:160],
                                str(nrow["content"])[:200],
                                str(nrow["updated_at"]),
                                {
                                    "note_id": nid,
                                    "evidence_ref": str(nrow["evidence_ref"]),
                                    "distance": vdist,
                                },
                            )
                        vec_ids.append(vid)
            if vec_ids:
                ranked_lists.append(vec_ids)
                weights.append(1.25)

            # 3. FTS5 keyword lists: observations, knowledge notes, episodic messages
            if fts_q:
                obs_rows = self._conn.execute(
                    """
                    SELECT m.obs_id, m.session_id, m.kind, m.title, m.summary, m.created_at
                    FROM memory_observations_fts f
                    JOIN memory_observations m ON m.obs_id = f.rowid
                    WHERE memory_observations_fts MATCH ?
                    ORDER BY bm25(memory_observations_fts) ASC, m.obs_id DESC
                    LIMIT ?
                    """,
                    (fts_q, candidate_k),
                ).fetchall()
                obs_ids: list[str] = []
                for row in obs_rows:
                    item_id = f"obs:{int(row['obs_id'])}"
                    if item_id not in payloads:
                        payloads[item_id] = (
                            "observation",
                            str(row["title"])[:160],
                            str(row["summary"])[:200],
                            str(row["created_at"]),
                            {
                                "obs_id": int(row["obs_id"]),
                                "session_id": str(row["session_id"]),
                                "kind": str(row["kind"]),
                            },
                        )
                    obs_ids.append(item_id)
                if obs_ids:
                    ranked_lists.append(obs_ids)
                    weights.append(1.0)

                kn_rows = self._conn.execute(
                    """
                    SELECT k.id, k.topic, k.content, k.evidence_ref, k.salience, k.updated_at
                    FROM knowledge_notes_fts f
                    JOIN knowledge_notes k ON k.id = f.rowid
                    WHERE knowledge_notes_fts MATCH ? AND k.archived = 0
                    ORDER BY (bm25(knowledge_notes_fts) - (0.35 * k.salience)) ASC, k.id DESC
                    LIMIT ?
                    """,
                    (fts_q, candidate_k),
                ).fetchall()
                kn_ids: list[str] = []
                for row in kn_rows:
                    item_id = f"note:{int(row['id'])}"
                    if item_id not in payloads:
                        payloads[item_id] = (
                            "knowledge",
                            str(row["topic"])[:160],
                            str(row["content"])[:200],
                            str(row["updated_at"]),
                            {
                                "note_id": int(row["id"]),
                                "evidence_ref": str(row["evidence_ref"]),
                                "salience": float(row["salience"]),
                            },
                        )
                    kn_ids.append(item_id)
                if kn_ids:
                    ranked_lists.append(kn_ids)
                    weights.append(1.0)

                msg_rows = self._conn.execute(
                    """
                    SELECT m.id, m.session_id, m.role, m.content, m.created_at
                    FROM messages_fts f
                    JOIN messages m ON m.id = f.rowid
                    WHERE messages_fts MATCH ?
                    ORDER BY bm25(messages_fts) ASC, m.id DESC
                    LIMIT ?
                    """,
                    (fts_q, candidate_k),
                ).fetchall()
                msg_ids: list[str] = []
                for row in msg_rows:
                    item_id = f"msg:{int(row['id'])}"
                    if item_id not in payloads:
                        payloads[item_id] = (
                            "message",
                            f"{row['session_id']} / {row['role']}",
                            str(row["content"])[:200],
                            str(row["created_at"]),
                            {
                                "message_id": int(row["id"]),
                                "session_id": str(row["session_id"]),
                                "role": str(row["role"]),
                            },
                        )
                    msg_ids.append(item_id)
                if msg_ids:
                    ranked_lists.append(msg_ids)
                    weights.append(0.85)

        if not ranked_lists:
            return []

        rrf_scores = compute_rrf_scores(ranked_lists, rrf_k=rrf_k, weights=weights)
        ordered = sorted(rrf_scores.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
        results: list[HybridRecallHit] = []
        for item_id, score in ordered:
            meta_tuple = payloads.get(item_id)
            if meta_tuple is None:
                continue
            source, title, snippet, created_at, meta = meta_tuple
            results.append(
                HybridRecallHit(
                    item_id=item_id,
                    source=source,
                    title=title,
                    snippet=snippet,
                    rrf_score=round(score, 6),
                    created_at=created_at,
                    metadata=meta,
                )
            )
        return results

    def enqueue_overnight_todo(
        self,
        *,
        title: str,
        kind: str,
        prompt: str,
        target_path_or_url: str = "",
    ) -> OvernightTodoRecord:
        """Queue a bounded overnight TODO (`read`, `research`, or `draft` only)."""
        norm_kind = kind.strip().lower()
        if norm_kind not in {"read", "research", "draft"}:
            raise ValueError(
                f"Unsupported overnight TODO kind '{kind}'; expected read, research, or draft."
            )
        clean_title = redact_secrets(title.strip(), extra_secrets=self._secrets)
        clean_prompt = redact_secrets(prompt.strip(), extra_secrets=self._secrets)
        if not clean_title or not clean_prompt:
            raise ValueError("Overnight TODO requires non-empty title and prompt.")
        now_iso = _format_iso(_utc_now())
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO overnight_todos
                    (title, kind, prompt, target_path_or_url, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'queued', ?, ?)
                """,
                (
                    clean_title,
                    norm_kind,
                    clean_prompt,
                    target_path_or_url.strip(),
                    now_iso,
                    now_iso,
                ),
            )
            self._commit_unlocked()
            row_id = int(cur.lastrowid or 0)
            row = self._conn.execute(
                "SELECT * FROM overnight_todos WHERE id = ?", (row_id,)
            ).fetchone()
        assert row is not None
        return self._row_to_overnight_todo(row)

    def list_overnight_todos(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[OvernightTodoRecord]:
        """List overnight TODOs optionally filtered by `status`."""
        bounded_limit = max(1, min(200, int(limit)))
        with self._lock:
            if status is not None:
                rows = self._conn.execute(
                    """
                    SELECT * FROM overnight_todos
                    WHERE status = ?
                    ORDER BY id ASC
                    LIMIT ?
                    """,
                    (status.strip().lower(), bounded_limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM overnight_todos
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (bounded_limit,),
                ).fetchall()
        return [self._row_to_overnight_todo(r) for r in rows]

    def update_overnight_todo_status(
        self,
        todo_id: int,
        status: str,
        *,
        result_summary: str = "",
        error_code: str = "",
    ) -> bool:
        """Update status and sanitized result/error for an overnight TODO."""
        norm_status = status.strip().lower()
        if norm_status not in {"queued", "running", "completed", "failed", "blocked"}:
            raise ValueError(f"Unsupported overnight TODO status '{status}'.")
        now_iso = _format_iso(_utc_now())
        completed_at = now_iso if norm_status in {"completed", "failed", "blocked"} else None
        clean_summary = redact_secrets(result_summary.strip(), extra_secrets=self._secrets)[:4000]
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE overnight_todos
                SET status = ?, result_summary = ?, error_code = ?, updated_at = ?,
                    completed_at = COALESCE(?, completed_at)
                WHERE id = ?
                """,
                (norm_status, clean_summary, error_code.strip(), now_iso, completed_at, todo_id),
            )
            self._commit_unlocked()
            return cur.rowcount > 0

    def save_morning_digest(
        self,
        *,
        digest_date: str,
        summary_markdown: str,
        completed_count: int,
        failed_count: int,
        blocked_count: int,
        items: list[dict[str, Any]],
    ) -> MorningDigestRecord:
        """Persist a structured morning digest to SQLite."""
        now_iso = _format_iso(_utc_now())
        clean_md = redact_secrets(summary_markdown.strip(), extra_secrets=self._secrets)
        items_json = json.dumps(items, ensure_ascii=False, default=_json_default)
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO morning_digests
                    (digest_date, summary_markdown, completed_count, failed_count,
                     blocked_count, items_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    digest_date.strip(),
                    clean_md,
                    max(0, int(completed_count)),
                    max(0, int(failed_count)),
                    max(0, int(blocked_count)),
                    items_json,
                    now_iso,
                ),
            )
            self._commit_unlocked()
            row_id = int(cur.lastrowid or 0)
            row = self._conn.execute(
                "SELECT * FROM morning_digests WHERE id = ?", (row_id,)
            ).fetchone()
        assert row is not None
        return self._row_to_morning_digest(row)

    def get_latest_morning_digest(self) -> MorningDigestRecord | None:
        """Return the most recent persisted morning digest, if any."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM morning_digests ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return self._row_to_morning_digest(row) if row is not None else None

    def list_morning_digests(self, *, limit: int = 10) -> list[MorningDigestRecord]:
        """List recent morning digests in descending order."""
        bounded_limit = max(1, min(50, int(limit)))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM morning_digests ORDER BY id DESC LIMIT ?",
                (bounded_limit,),
            ).fetchall()
        return [self._row_to_morning_digest(r) for r in rows]

    @staticmethod
    def _row_to_overnight_todo(row: sqlite3.Row) -> OvernightTodoRecord:
        return OvernightTodoRecord(
            todo_id=int(row["id"]),
            title=str(row["title"]),
            kind=str(row["kind"]),
            prompt=str(row["prompt"]),
            target_path_or_url=str(row["target_path_or_url"]),
            status=str(row["status"]),
            result_summary=str(row["result_summary"]),
            error_code=str(row["error_code"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            completed_at=str(row["completed_at"]) if row["completed_at"] is not None else None,
        )

    @staticmethod
    def _row_to_morning_digest(row: sqlite3.Row) -> MorningDigestRecord:
        try:
            parsed_items = json.loads(str(row["items_json"]))
            items_list = parsed_items if isinstance(parsed_items, list) else []
        except ValueError:
            items_list = []
        return MorningDigestRecord(
            digest_id=int(row["id"]),
            digest_date=str(row["digest_date"]),
            summary_markdown=str(row["summary_markdown"]),
            completed_count=int(row["completed_count"]),
            failed_count=int(row["failed_count"]),
            blocked_count=int(row["blocked_count"]),
            items=items_list,
            created_at=str(row["created_at"]),
        )

    def get_setting(self, key: str, default: Any = None) -> Any:
        """Read a non-secret JSON setting from SQLite `app_settings`."""
        clean_key = key.strip()
        if not clean_key:
            return default
        with self._lock:
            row = self._conn.execute(
                "SELECT value_json FROM app_settings WHERE key = ?",
                (clean_key,),
            ).fetchone()
        if row is None:
            return default
        try:
            return json.loads(str(row["value_json"]))
        except ValueError:
            return default

    def set_setting(self, key: str, value: Any) -> None:
        """Persist a non-secret JSON setting into SQLite `app_settings`."""
        clean_key = key.strip()
        if not clean_key:
            raise ValueError("Setting key cannot be empty.")
        now_iso = datetime.now(UTC).isoformat()
        encoded = json.dumps(value, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (clean_key, encoded, now_iso),
            )
            self._commit_unlocked()

    def get_response_speed(self, default: str = "balanced") -> str:
        """Return saved response speed preference (`balanced` or `fastest`)."""
        raw = str(self.get_setting("response_speed", default) or default).strip().lower()
        return raw if raw in {"balanced", "fastest"} else "balanced"

    def set_response_speed(self, speed: str) -> str:
        """Persist response speed preference (`balanced` or `fastest`)."""
        norm = str(speed or "").strip().lower()
        if norm not in {"balanced", "fastest"}:
            raise ValueError("Response speed must be 'balanced' or 'fastest'.")
        self.set_setting("response_speed", norm)
        return norm

    def get_custom_instructions(self, default: str = "") -> str:
        """Return user's custom instructions stored in SQLite `app_settings`."""
        raw = self.get_setting("custom_instructions", default)
        return str(raw or "")[:1500]

    def set_custom_instructions(self, text: str) -> str:
        """Persist user's custom instructions (capped at 1500 chars)."""
        cleaned = redact_secrets(str(text or "").strip(), extra_secrets=self._secrets)[:1500]
        self.set_setting("custom_instructions", cleaned)
        return cleaned

    def get_setup_state(self) -> dict[str, Any]:
        """Return resumable Phase 1 onboarding state (never stores secrets)."""
        default_state: dict[str, Any] = {
            "setup_complete": False,
            "setup_step": "welcome",
            "chosen_profile": "balanced",
            "ai_provider_ref": {
                "mode": "free_router",
                "provider": "free_router",
                "keyring_account": "default",
            },
            "hold_to_talk_shortcut": "ctrl+space",
        }
        stored = self.get_setting("onboarding_setup_state", None)
        if not isinstance(stored, dict):
            return default_state
        merged = dict(default_state)
        if isinstance(stored.get("setup_complete"), bool):
            merged["setup_complete"] = stored["setup_complete"]
        step = str(stored.get("setup_step", "welcome")).strip().lower()
        if step in {"welcome", "mic_test", "dry_run", "pick_ai", "shortcut", "practice", "ready"}:
            merged["setup_step"] = step
        profile = str(stored.get("chosen_profile", "balanced")).strip().lower()
        if profile in {"fast", "balanced", "reasoning"}:
            merged["chosen_profile"] = profile
        shortcut = str(stored.get("hold_to_talk_shortcut", "ctrl+space")).strip().lower()
        if shortcut:
            merged["hold_to_talk_shortcut"] = shortcut[:32]
        raw_ref = stored.get("ai_provider_ref")
        if isinstance(raw_ref, dict):
            merged["ai_provider_ref"] = {
                "mode": str(raw_ref.get("mode", "free_router"))[:32],
                "provider": str(raw_ref.get("provider", "free_router"))[:32],
                "keyring_account": str(raw_ref.get("keyring_account", "default"))[:32],
            }
        return merged

    def update_setup_state(self, patch: Mapping[str, Any]) -> dict[str, Any]:
        """Update resumable onboarding state while strictly stripping any secret fields."""
        state = self.get_setup_state()
        if "setup_complete" in patch and isinstance(patch["setup_complete"], bool):
            state["setup_complete"] = patch["setup_complete"]
        if "setup_step" in patch:
            step = str(patch["setup_step"]).strip().lower()
            valid_steps = {
                "welcome",
                "mic_test",
                "dry_run",
                "pick_ai",
                "shortcut",
                "practice",
                "ready",
            }
            if step in valid_steps:
                state["setup_step"] = step
        if "chosen_profile" in patch:
            profile = str(patch["chosen_profile"]).strip().lower()
            if profile in {"fast", "balanced", "reasoning"}:
                state["chosen_profile"] = profile
        if "hold_to_talk_shortcut" in patch:
            shortcut = str(patch["hold_to_talk_shortcut"]).strip().lower()
            if shortcut:
                state["hold_to_talk_shortcut"] = shortcut[:32]
        if "ai_provider_ref" in patch and isinstance(patch["ai_provider_ref"], Mapping):
            raw_ref = patch["ai_provider_ref"]
            state["ai_provider_ref"] = {
                "mode": str(raw_ref.get("mode", state["ai_provider_ref"]["mode"]))[:32],
                "provider": str(raw_ref.get("provider", state["ai_provider_ref"]["provider"]))[:32],
                "keyring_account": str(
                    raw_ref.get("keyring_account", state["ai_provider_ref"]["keyring_account"])
                )[:32],
            }
        self.set_setting("onboarding_setup_state", state)
        return state

    def get_ai_settings(self) -> dict[str, Any]:
        """Return persisted non-secret Phase 4 'Your AI' settings (default: ₹0 free router)."""
        default_ai: dict[str, Any] = {
            "ai_mode": "free_router",
            "ai_provider": "free_router",
            "ai_model": "",
            "local_llm_backend": "ollama",
            "local_llm_base_url": "http://127.0.0.1:11434/v1",
            "local_llm_model": "",
            "own_server_base_url": "",
            "own_server_model": "",
            "private_lock_local": False,
        }
        stored = self.get_setting("your_ai_settings", None)
        if not isinstance(stored, dict):
            return default_ai
        merged = dict(default_ai)
        mode = str(stored.get("ai_mode", "free_router")).strip().lower()
        if mode in {"free_router", "api_key", "oauth", "local", "own_server"}:
            merged["ai_mode"] = mode
        for str_key, max_len in (
            ("ai_provider", 64),
            ("ai_model", 160),
            ("local_llm_base_url", 512),
            ("local_llm_model", 160),
            ("own_server_base_url", 512),
            ("own_server_model", 160),
        ):
            raw_val = stored.get(str_key)
            if isinstance(raw_val, str):
                merged[str_key] = raw_val.strip()[:max_len]
        backend = str(stored.get("local_llm_backend", "ollama")).strip().lower()
        if backend in {"ollama", "lmstudio"}:
            merged["local_llm_backend"] = backend
        if isinstance(stored.get("private_lock_local"), bool):
            merged["private_lock_local"] = stored["private_lock_local"]
        return merged

    def update_ai_settings(self, patch: Mapping[str, Any]) -> dict[str, Any]:
        """Persist non-secret 'Your AI' settings; hard-strips any key/token/secret fields."""
        allowed_keys = {
            "ai_mode",
            "ai_provider",
            "ai_model",
            "local_llm_backend",
            "local_llm_base_url",
            "local_llm_model",
            "own_server_base_url",
            "own_server_model",
            "private_lock_local",
        }
        state = self.get_ai_settings()
        for key, value in patch.items():
            if key not in allowed_keys:
                continue
            low_k = key.lower()
            if any(bad in low_k for bad in ("secret", "token", "password", "api_key")):
                continue
            if key == "ai_mode" and isinstance(value, str):
                norm = value.strip().lower()
                if norm in {"free_router", "api_key", "oauth", "local", "own_server"}:
                    state["ai_mode"] = norm
            elif key == "local_llm_backend" and isinstance(value, str):
                norm_b = value.strip().lower()
                if norm_b in {"ollama", "lmstudio"}:
                    state["local_llm_backend"] = norm_b
            elif key == "private_lock_local" and isinstance(value, bool):
                state["private_lock_local"] = value
            elif isinstance(value, str):
                max_len = 512 if "url" in key else (64 if key == "ai_provider" else 160)
                state[key] = value.strip()[:max_len]
        self.set_setting("your_ai_settings", state)
        return state

    def get_hold_to_talk_shortcut(self) -> str:
        """Return configured global hold-to-talk shortcut (default `ctrl+space`)."""
        stored = self.get_setting("hold_to_talk_shortcut", None)
        if isinstance(stored, str) and stored.strip():
            return stored.strip().lower()[:32]
        setup_val = self.get_setup_state().get("hold_to_talk_shortcut")
        if isinstance(setup_val, str) and setup_val.strip():
            return setup_val.strip().lower()[:32]
        return "ctrl+space"

    def set_hold_to_talk_shortcut(self, shortcut: str) -> str:
        """Persist the global hold-to-talk shortcut across `app_settings` and setup state."""
        clean = str(shortcut or "").strip().lower()
        if not clean:
            raise ValueError("Hold-to-talk shortcut cannot be empty.")
        tokens = [tok.strip() for tok in clean.split("+") if tok.strip()]
        if not tokens:
            raise ValueError(f"Invalid shortcut '{shortcut}'.")
        normalized = "+".join(tokens)[:32]
        self.set_setting("hold_to_talk_shortcut", normalized)
        self.update_setup_state({"hold_to_talk_shortcut": normalized})
        return normalized

    def get_start_at_login(self) -> bool:
        """Return explicit Start-at-login opt-in preference (defaults to False)."""
        val = self.get_setting("start_at_login", False)
        return bool(val) if isinstance(val, bool) else False

    def set_start_at_login(self, enabled: bool) -> bool:
        """Persist explicit Start-at-login toggle in SQLite `app_settings`."""
        flag = bool(enabled)
        self.set_setting("start_at_login", flag)
        return flag

    def get_language_settings(self) -> dict[str, str]:
        """Return persisted UI and voice language codes (`en`, `hi`, `hinglish`)."""
        from sushi.core.config import SUPPORTED_UI_LANGUAGES

        raw = self.get_setting("language_settings", None)
        ui_lang = "en"
        voice_lang = "en"
        if isinstance(raw, dict):
            cand_ui = str(raw.get("ui_language") or "en").strip().lower()
            cand_voice = str(raw.get("voice_language") or "en").strip().lower()
            if cand_ui in SUPPORTED_UI_LANGUAGES:
                ui_lang = cand_ui
            if cand_voice in SUPPORTED_UI_LANGUAGES:
                voice_lang = cand_voice
        return {"ui_language": ui_lang, "voice_language": voice_lang}

    def set_language_settings(
        self,
        *,
        ui_language: str | None = None,
        voice_language: str | None = None,
    ) -> dict[str, str]:
        """Validate and persist UI and voice language preferences in `app_settings`."""
        from sushi.core.config import SUPPORTED_UI_LANGUAGES

        current = self.get_language_settings()
        if ui_language is not None:
            cand = str(ui_language).strip().lower()
            if cand not in SUPPORTED_UI_LANGUAGES:
                raise ValueError(
                    f"Unsupported UI language '{ui_language}'. "
                    f"Expected one of: {', '.join(SUPPORTED_UI_LANGUAGES)}."
                )
            current["ui_language"] = cand
        if voice_language is not None:
            cand = str(voice_language).strip().lower()
            if cand not in SUPPORTED_UI_LANGUAGES:
                raise ValueError(
                    f"Unsupported voice language '{voice_language}'. "
                    f"Expected one of: {', '.join(SUPPORTED_UI_LANGUAGES)}."
                )
            current["voice_language"] = cand
        self.set_setting("language_settings", current)
        return current

    def get_pending_update(self) -> dict[str, Any] | None:
        """Return non-secret staged update metadata if an update awaits quit-time apply."""
        raw = self.get_setting("pending_update", None)
        return dict(raw) if isinstance(raw, dict) else None

    def set_pending_update(self, payload: Mapping[str, Any] | None) -> None:
        """Persist or clear staged quit-time update metadata in `app_settings`."""
        if payload is None:
            self.set_setting("pending_update", None)
            return
        safe = {
            "version": str(payload.get("version", ""))[:32],
            "installer_path": str(payload.get("installer_path", ""))[:512],
            "sha256": str(payload.get("sha256", "")).lower()[:64],
            "staged_at": str(payload.get("staged_at", ""))[:64],
            "notes": str(payload.get("notes", ""))[:500],
        }
        self.set_setting("pending_update", safe)

    def _seed_immutable_app_trust_rules_unlocked(self) -> None:
        now_iso = _format_iso(self._now())
        for app in DEFAULT_EXCLUDE_APPS:
            norm_proc = normalize_app_process_name(app)
            if not norm_proc:
                continue
            rule_id = f"builtin:{norm_proc}"
            self._conn.execute(
                """
                INSERT INTO app_trust_rules (
                    id, process_name, title_pattern, match_mode, trust_level,
                    block_capture, block_act, always_ask, locked, notes,
                    created_at, updated_at
                )
                VALUES (?, ?, '', 'substring', 'never_capture', 1, 1, 1, 1, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    process_name = excluded.process_name,
                    title_pattern = '',
                    match_mode = 'substring',
                    trust_level = 'never_capture',
                    block_capture = 1,
                    block_act = 1,
                    always_ask = 1,
                    locked = 1,
                    updated_at = excluded.updated_at
                """,
                (
                    rule_id,
                    norm_proc,
                    "Built-in immutable password manager floor",
                    now_iso,
                    now_iso,
                ),
            )

    @staticmethod
    def _row_to_app_trust_rule(row: sqlite3.Row) -> AppTrustRuleRecord:
        return AppTrustRuleRecord(
            rule_id=str(row["id"]),
            process_name=str(row["process_name"]),
            title_pattern=str(row["title_pattern"]),
            match_mode=str(row["match_mode"]),
            trust_level=str(row["trust_level"]),
            block_capture=bool(row["block_capture"]),
            block_act=bool(row["block_act"]),
            always_ask=bool(row["always_ask"]),
            locked=bool(row["locked"]),
            notes=str(row["notes"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def list_app_trust_rules(self) -> list[AppTrustRuleRecord]:
        """List all persisted per-app / per-title trust rules (immutable floor first)."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, process_name, title_pattern, match_mode, trust_level,
                       block_capture, block_act, always_ask, locked, notes,
                       created_at, updated_at
                FROM app_trust_rules
                ORDER BY locked DESC, process_name ASC, title_pattern ASC, created_at ASC
                """
            ).fetchall()
        return [self._row_to_app_trust_rule(row) for row in rows]

    def get_app_trust_rule(self, rule_id: str) -> AppTrustRuleRecord | None:
        """Fetch a single `app_trust_rules` row by `rule_id`."""
        clean_id = str(rule_id or "").strip()
        if not clean_id:
            return None
        with self._lock:
            row = self._conn.execute(
                """
                SELECT id, process_name, title_pattern, match_mode, trust_level,
                       block_capture, block_act, always_ask, locked, notes,
                       created_at, updated_at
                FROM app_trust_rules
                WHERE id = ?
                """,
                (clean_id,),
            ).fetchone()
        return self._row_to_app_trust_rule(row) if row is not None else None

    def upsert_app_trust_rule(
        self,
        *,
        process_name: str = "",
        title_pattern: str = "",
        trust_level: str = "normal",
        match_mode: str = "substring",
        block_capture: bool | None = None,
        block_act: bool | None = None,
        always_ask: bool | None = None,
        notes: str = "",
        rule_id: str | None = None,
    ) -> AppTrustRuleRecord:
        """Create or update a user-editable app/title trust rule in SQLite."""
        level = str(trust_level or "").strip().lower()
        if level not in VALID_APP_TRUST_LEVELS:
            raise ValueError(
                f"Invalid trust_level '{trust_level}'. "
                f"Expected one of: {', '.join(sorted(VALID_APP_TRUST_LEVELS))}."
            )
        mode = str(match_mode or "").strip().lower()
        if mode not in VALID_APP_TRUST_MATCH_MODES:
            raise ValueError(
                f"Invalid match_mode '{match_mode}'. "
                f"Expected one of: {', '.join(sorted(VALID_APP_TRUST_MATCH_MODES))}."
            )
        norm_proc = normalize_app_process_name(process_name)
        if len(norm_proc) > MAX_APP_TRUST_PATTERN_CHARS:
            raise ValueError(
                f"process_name exceeds maximum length of {MAX_APP_TRUST_PATTERN_CHARS} chars."
            )
        clean_title = str(title_pattern or "").strip()
        if len(clean_title) > MAX_APP_TRUST_PATTERN_CHARS:
            raise ValueError(
                f"title_pattern exceeds maximum length of {MAX_APP_TRUST_PATTERN_CHARS} chars."
            )
        if not norm_proc and not clean_title:
            raise ValueError("At least one of process_name or title_pattern must be provided.")

        eff_block_capture = (level == "never_capture") or bool(block_capture)
        eff_block_act = (level == "never_act") or bool(block_act)
        eff_always_ask = (level == "always_ask") or bool(always_ask)
        clean_notes = redact_secrets(
            str(notes or "").strip(), extra_secrets=self._secrets
        )[:MAX_APP_TRUST_NOTES_CHARS]
        clean_id = str(rule_id).strip() if rule_id is not None else ""

        if is_immutable_exclude_app(norm_proc, clean_title):
            raise ValueError(
                "Built-in password manager apps (DEFAULT_EXCLUDE_APPS) are immutable "
                "at never_capture + never_act and cannot be modified or downgraded."
            )
        if clean_id.lower().startswith("builtin:"):
            raise ValueError(f"Built-in immutable trust rule '{clean_id}' cannot be modified.")

        now_iso = _format_iso(self._now())
        with self._lock:
            if clean_id:
                existing_by_id = self._conn.execute(
                    "SELECT id, locked, created_at FROM app_trust_rules WHERE id = ?",
                    (clean_id,),
                ).fetchone()
                if existing_by_id is not None and bool(existing_by_id["locked"]):
                    raise ValueError(
                        f"Built-in immutable trust rule '{clean_id}' cannot be modified."
                    )
                created_at = (
                    str(existing_by_id["created_at"]) if existing_by_id is not None else now_iso
                )
            else:
                existing_match = self._conn.execute(
                    """
                    SELECT id, locked, created_at FROM app_trust_rules
                    WHERE process_name = ? AND title_pattern = ? AND match_mode = ?
                    LIMIT 1
                    """,
                    (norm_proc, clean_title, mode),
                ).fetchone()
                if existing_match is not None:
                    if bool(existing_match["locked"]):
                        raise ValueError(
                            f"Built-in immutable trust rule '{existing_match['id']}' "
                            "cannot be modified."
                        )
                    clean_id = str(existing_match["id"])
                    created_at = str(existing_match["created_at"])
                else:
                    clean_id = f"rule_{uuid.uuid4().hex[:12]}"
                    created_at = now_iso

            self._conn.execute(
                """
                INSERT INTO app_trust_rules (
                    id, process_name, title_pattern, match_mode, trust_level,
                    block_capture, block_act, always_ask, locked, notes,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    process_name = excluded.process_name,
                    title_pattern = excluded.title_pattern,
                    match_mode = excluded.match_mode,
                    trust_level = excluded.trust_level,
                    block_capture = excluded.block_capture,
                    block_act = excluded.block_act,
                    always_ask = excluded.always_ask,
                    notes = excluded.notes,
                    updated_at = excluded.updated_at
                """,
                (
                    clean_id,
                    norm_proc,
                    clean_title,
                    mode,
                    level,
                    int(eff_block_capture),
                    int(eff_block_act),
                    int(eff_always_ask),
                    clean_notes,
                    created_at,
                    now_iso,
                ),
            )
            self._commit_unlocked()
            row = self._conn.execute(
                """
                SELECT id, process_name, title_pattern, match_mode, trust_level,
                       block_capture, block_act, always_ask, locked, notes,
                       created_at, updated_at
                FROM app_trust_rules
                WHERE id = ?
                """,
                (clean_id,),
            ).fetchone()
        assert row is not None
        return self._row_to_app_trust_rule(row)

    def delete_app_trust_rule(self, rule_id: str) -> bool:
        """Delete a user-created trust rule; raises ValueError for immutable built-in rules."""
        clean_id = str(rule_id or "").strip()
        if not clean_id:
            return False
        if clean_id.lower().startswith("builtin:") or is_immutable_exclude_app(clean_id):
            raise ValueError(
                f"Cannot delete immutable built-in password manager trust rule '{clean_id}'."
            )
        with self._lock:
            row = self._conn.execute(
                "SELECT id, process_name, title_pattern, locked FROM app_trust_rules WHERE id = ?",
                (clean_id,),
            ).fetchone()
            if row is None:
                return False
            if bool(row["locked"]) or is_immutable_exclude_app(
                str(row["process_name"]), str(row["title_pattern"])
            ):
                raise ValueError(
                    f"Cannot delete immutable built-in password manager trust rule '{clean_id}'."
                )
            self._conn.execute("DELETE FROM app_trust_rules WHERE id = ?", (clean_id,))
            self._commit_unlocked()
        return True

    @staticmethod
    def _row_to_day_journal_entry(row: sqlite3.Row) -> DayJournalEntry:
        raw_meta = str(row["metadata_json"] or "{}")
        try:
            parsed_meta = json.loads(raw_meta)
        except ValueError:
            parsed_meta = {}
        meta = dict(parsed_meta) if isinstance(parsed_meta, dict) else {}
        return DayJournalEntry(
            entry_id=int(row["id"]),
            ts=str(row["ts"]),
            kind=str(row["kind"]),
            app_name=str(row["app_name"]),
            title=str(row["title"]),
            summary=str(row["summary"]),
            source_ref=str(row["source_ref"]),
            metadata=meta,
            redacted=bool(row["redacted"]),
        )

    def add_day_journal_entry(
        self,
        *,
        kind: str,
        title: str,
        summary: str = "",
        app_name: str = "",
        source_ref: str = "",
        metadata: Mapping[str, Any] | None = None,
        ts: str | datetime | None = None,
        redacted: bool = True,
    ) -> DayJournalEntry:
        """Persist a redacted day-journal entry and update `day_journal_fts` via trigger."""
        norm_kind = str(kind or "").strip().lower()
        if norm_kind not in VALID_DAY_JOURNAL_KINDS:
            raise ValueError(
                f"Invalid day_journal kind '{kind}'. "
                f"Expected one of: {', '.join(sorted(VALID_DAY_JOURNAL_KINDS))}."
            )
        raw_title = str(title or "").strip()
        if not raw_title:
            raise ValueError("day_journal title cannot be empty.")

        norm_ts = _normalize_journal_ts(ts, default_now=self._now)
        safe_app = redact_secrets(str(app_name or "").strip(), extra_secrets=self._secrets)
        safe_title = redact_secrets(raw_title, extra_secrets=self._secrets)
        safe_summary = redact_secrets(str(summary or "").strip(), extra_secrets=self._secrets)
        safe_source_ref = redact_secrets(
            str(source_ref or "").strip(), extra_secrets=self._secrets
        )
        raw_meta = dict(metadata) if metadata is not None else {}
        safe_meta = redact_value(raw_meta, extra_secrets=self._secrets)
        meta_dict = safe_meta if isinstance(safe_meta, dict) else {}
        meta_json = json.dumps(meta_dict, ensure_ascii=False, default=_json_default)
        is_redacted = bool(redacted) or (
            safe_app != str(app_name or "").strip()
            or safe_title != raw_title
            or safe_summary != str(summary or "").strip()
            or safe_source_ref != str(source_ref or "").strip()
            or safe_meta != raw_meta
        )

        with self._lock:
            cursor = self._conn.execute(
                """
                INSERT INTO day_journal (
                    ts, kind, app_name, title, summary, source_ref, metadata_json, redacted
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    norm_ts,
                    norm_kind,
                    safe_app,
                    safe_title,
                    safe_summary,
                    safe_source_ref,
                    meta_json,
                    int(is_redacted),
                ),
            )
            self._commit_unlocked()
            entry_id = int(cursor.lastrowid or 0)
        return DayJournalEntry(
            entry_id=entry_id,
            ts=norm_ts,
            kind=norm_kind,
            app_name=safe_app,
            title=safe_title,
            summary=safe_summary,
            source_ref=safe_source_ref,
            metadata=meta_dict,
            redacted=is_redacted,
        )

    def has_day_journal_source_ref(self, source_ref: str) -> bool:
        """Return True if a `day_journal` row already exists with the given `source_ref`."""
        clean_ref = redact_secrets(str(source_ref or "").strip(), extra_secrets=self._secrets)
        if not clean_ref:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM day_journal WHERE source_ref = ? LIMIT 1",
                (clean_ref,),
            ).fetchone()
        return row is not None

    def _build_day_journal_filters(
        self,
        *,
        alias: str,
        since: str | datetime | None,
        until: str | datetime | None,
        kind: str | None,
    ) -> tuple[list[str], list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if since is not None:
            clauses.append(f"{alias}ts >= ?")
            params.append(_normalize_journal_ts(since, default_now=self._now))
        if until is not None:
            clauses.append(f"{alias}ts <= ?")
            params.append(_normalize_journal_ts(until, default_now=self._now))
        if kind is not None:
            norm_kind = str(kind).strip().lower()
            if norm_kind not in VALID_DAY_JOURNAL_KINDS:
                raise ValueError(
                    f"Invalid day_journal kind '{kind}'. "
                    f"Expected one of: {', '.join(sorted(VALID_DAY_JOURNAL_KINDS))}."
                )
            clauses.append(f"{alias}kind = ?")
            params.append(norm_kind)
        return clauses, params

    def search_day_journal(
        self,
        query: str,
        since: str | datetime | None = None,
        until: str | datetime | None = None,
        kind: str | None = None,
        limit: int = 20,
    ) -> list[DayJournalEntry]:
        """Search `day_journal_fts` with sanitized FTS5 query and optional time/kind filters."""
        fts_query = _sanitize_fts_query(query)
        if not fts_query or limit <= 0:
            return []
        clauses, params = self._build_day_journal_filters(
            alias="d.", since=since, until=until, kind=kind
        )
        where_sql = " AND ".join(["day_journal_fts MATCH ?", *clauses])
        sql = f"""
            SELECT d.id, d.ts, d.kind, d.app_name, d.title, d.summary,
                   d.source_ref, d.metadata_json, d.redacted
            FROM day_journal_fts f
            JOIN day_journal d ON d.id = f.rowid
            WHERE {where_sql}
            ORDER BY bm25(day_journal_fts) ASC, d.ts DESC, d.id DESC
            LIMIT ?
        """
        full_params: list[Any] = [fts_query, *params, int(limit)]
        with self._lock:
            rows = self._conn.execute(sql, full_params).fetchall()
        return [self._row_to_day_journal_entry(row) for row in rows]

    def list_day_journal(
        self,
        since: str | datetime | None = None,
        until: str | datetime | None = None,
        kind: str | None = None,
        limit: int = 50,
    ) -> list[DayJournalEntry]:
        """List newest-first `day_journal` entries with optional time/kind filters."""
        if limit <= 0:
            return []
        clauses, params = self._build_day_journal_filters(
            alias="", since=since, until=until, kind=kind
        )
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT id, ts, kind, app_name, title, summary,
                   source_ref, metadata_json, redacted
            FROM day_journal
            {where_sql}
            ORDER BY ts DESC, id DESC
            LIMIT ?
        """
        full_params: list[Any] = [*params, int(limit)]
        with self._lock:
            rows = self._conn.execute(sql, full_params).fetchall()
        return [self._row_to_day_journal_entry(row) for row in rows]

    def delete_day_journal_entry(self, entry_id: int) -> bool:
        """Delete a single `day_journal` row by ID (trigger removes it from FTS5)."""
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM day_journal WHERE id = ?",
                (int(entry_id),),
            )
            self._commit_unlocked()
            return int(cursor.rowcount or 0) > 0

    def clear_day_journal(self) -> int:
        """Delete all `day_journal` rows (triggers clear `day_journal_fts`)."""
        with self._lock:
            cursor = self._conn.execute("DELETE FROM day_journal")
            self._commit_unlocked()
            return int(cursor.rowcount or 0)
