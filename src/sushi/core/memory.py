"""3-Tier SQLite WAL+FTS5 + Markdown Memory Store for Project Sushi."""

from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
import threading
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sushi.core.router import ChatMessage

logger = logging.getLogger(__name__)

MAX_TIER1_TURNS = 20
MAX_TIER1_CHARS = 6000
MAX_CONTEXT_CHARS = 12_000
DEFAULT_APPROVAL_TTL_SECONDS = 600

_ALLOWED_TIER3_TARGETS: dict[str, str] = {
    "SOUL.md": "config",
    "USER.md": "data",
    "lessons.md": "root",
}

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")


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


class MemoryStore:
    """3-Tier memory manager: Tier-1 RAM window, Tier-2 SQLite WAL+FTS5, Tier-3 Markdown."""

    def __init__(
        self,
        *,
        data_dir: Path | str = Path("data"),
        config_dir: Path | str = Path("config"),
        root_dir: Path | str | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._data_dir = Path(data_dir)
        self._config_dir = Path(config_dir)
        self._root_dir = (
            Path(root_dir) if root_dir is not None else self._data_dir.parent
        )
        self._now = now_fn or _utc_now
        self._lock = threading.RLock()
        self._tier1: dict[str, deque[StoredMessage]] = {}
        self._approval_listeners: list[Callable[[ApprovalRecord], None]] = []

        self._data_dir.mkdir(parents=True, exist_ok=True)
        self._bootstrap_user_md()

        self._db_path = self._data_dir / "sushi.db"
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._configure_pragmas()
        self._init_schema()

    def _bootstrap_user_md(self) -> None:
        user_md = self._data_dir / "USER.md"
        template = self._config_dir / "USER.md.template"
        if not user_md.exists() and template.is_file():
            shutil.copy2(template, user_md)

    def _configure_pragmas(self) -> None:
        with self._lock:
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
        """
        with self._lock:
            self._conn.executescript(schema)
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
        with self._lock:
            self._ensure_session_unlocked(session_id, now_iso)
            cursor = self._conn.execute(
                """
                INSERT INTO messages(session_id, role, content, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (session_id, role, content, now_iso),
            )
            self._conn.commit()
            msg = StoredMessage(
                message_id=int(cursor.lastrowid or 0),
                session_id=session_id,
                role=role,
                content=content,
                created_at=now_iso,
            )
            window = self._tier1.setdefault(session_id, deque())
            window.append(msg)
            self._prune_window(window)
            return msg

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
                    window.append(
                        StoredMessage(
                            message_id=int(row["id"]),
                            session_id=str(row["session_id"]),
                            role=str(row["role"]),
                            content=str(row["content"]),
                            created_at=str(row["created_at"]),
                        )
                    )
                self._prune_window(window)
                self._tier1[session_id] = window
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
        sql += " ORDER BY bm25(messages_fts) ASC LIMIT ?"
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

    def _read_tier3_text(self) -> tuple[str, str]:
        soul_path = self._config_dir / "SOUL.md"
        user_path = self._data_dir / "USER.md"
        soul = soul_path.read_text(encoding="utf-8") if soul_path.is_file() else ""
        user = user_path.read_text(encoding="utf-8") if user_path.is_file() else ""
        return soul.strip(), user.strip()

    def build_prompt_context(
        self,
        *,
        session_id: str,
        query: str,
        max_chars: int = MAX_CONTEXT_CHARS,
        recall_limit: int = 5,
    ) -> list[ChatMessage]:
        """Assemble [SOUL.md + USER.md + FTS5 recall + Tier-1 turns] within `max_chars`."""
        soul, user = self._read_tier3_text()
        recalled = self.recall(
            query, limit=recall_limit, exclude_session_id=session_id
        )
        if not recalled:
            recalled = self.recall(query, limit=recall_limit)

        system_sections: list[str] = []
        if soul:
            system_sections.append(soul)
        if user:
            system_sections.append(user)
        if recalled:
            recall_lines = [
                f"- [{m.session_id}/{m.role}] {m.content}" for m in recalled
            ]
            system_sections.append("## Recalled Memory\n" + "\n".join(recall_lines))

        system_text = "\n\n".join(system_sections)
        # Reserve headroom for recent Tier-1 turns within the 12,000-char budget
        system_budget = min(len(system_text), max(max_chars // 2, max_chars - 4000))
        if len(system_text) > system_budget:
            system_text = system_text[:system_budget]

        messages: list[ChatMessage] = []
        used_chars = 0
        if system_text:
            messages.append(ChatMessage(role="system", content=system_text))
            used_chars += len(system_text)

        tier1_turns = self.get_tier1_window(session_id)
        selected_turns: list[ChatMessage] = []
        for turn in reversed(tier1_turns):
            turn_len = len(turn.content)
            if used_chars + turn_len > max_chars:
                if not selected_turns and max_chars - used_chars > 64:
                    clipped = turn.content[: max_chars - used_chars]
                    selected_turns.append(ChatMessage(role=turn.role, content=clipped))
                break
            selected_turns.append(ChatMessage(role=turn.role, content=turn.content))
            used_chars += turn_len

        selected_turns.reverse()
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
        self._conn.execute(
            """
            INSERT INTO audit_log(event_type, actor, payload_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (event_type, actor, json.dumps(payload), _format_iso(self._now())),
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
            self._conn.commit()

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
        details_payload = details or {}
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
                    summary,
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
            self._conn.commit()

        return ApprovalRecord(
            request_id=request_id,
            session_id=session_id,
            tier=tier,
            action=action,
            summary=summary,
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
        ttl_seconds: int = DEFAULT_APPROVAL_TTL_SECONDS,
    ) -> ApprovalRecord:
        """Gate an agent-proposed Tier-3 Markdown mutation behind Red approval."""
        resolved_path = self._resolve_tier3_path(target_file)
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
        self._log_audit_unlocked("approval_expired", "system", {"request_id": request_id})
        self._conn.commit()
        updated = self._conn.execute(
            "SELECT * FROM pending_approvals WHERE request_id = ?",
            (request_id,),
        ).fetchone()
        assert updated is not None
        return self._row_to_approval(updated)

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
                    target_file = str(existing.details.get("target_file", ""))
                    new_content = str(existing.details.get("new_content", ""))
                    target_path = self._resolve_tier3_path(target_file)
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
                self._conn.commit()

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
            self._conn.commit()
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
                self._ensure_session_unlocked(session_id, now_iso)
                msg_cursor = self._conn.execute(
                    """
                    INSERT INTO messages(session_id, role, content, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (session_id, message_role, message_content, now_iso),
                )
                stored_msg = StoredMessage(
                    message_id=int(msg_cursor.lastrowid or 0),
                    session_id=session_id,
                    role=message_role,
                    content=message_content,
                    created_at=now_iso,
                )

            self._log_audit_unlocked(
                audit_event_type,
                "relay_wake_drain",
                audit_payload or {"idempotency_key": idempotency_key},
            )
            self._conn.commit()

            if stored_msg is not None:
                window = self._tier1.setdefault(session_id, deque())
                window.append(stored_msg)
                self._prune_window(window)
            return True
