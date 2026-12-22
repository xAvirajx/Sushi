"""Consent-scoped, secret-redacted local file index with FTS5 search, ask & draft handoff."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import json
import logging
import os
import re
import sqlite3
import threading
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sushi.body.path_jail import (
    PathJailViolation,
    check_windows_path_hygiene,
    expand_windows_short_path,
    is_symlink_or_junction,
    normalize_win_segment,
)
from sushi.body.safety import ExecutionRequest
from sushi.core.redaction import redact_secrets

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = Path("data/sushi.db")
DEFAULT_MAX_FILES = 500
DEFAULT_MAX_FILE_BYTES = 2_000_000
DEFAULT_MAX_CHUNKS_PER_FILE = 8
DEFAULT_CHUNK_CHARS = 2_000
DEFAULT_SNIPPET_CHARS = 280
DEFAULT_MAX_PDF_PAGES = 5

SUPPORTED_TEXT_EXTENSIONS: frozenset[str] = frozenset(
    {".txt", ".md", ".csv", ".json", ".log", ".py", ".yaml", ".yml", ".toml"}
)
SUPPORTED_PDF_EXTENSIONS: frozenset[str] = frozenset({".pdf"})
SUPPORTED_EXTENSIONS: frozenset[str] = SUPPORTED_TEXT_EXTENSIONS | SUPPORTED_PDF_EXTENSIONS

_FORBIDDEN_ARCHIVE_PREFIXES: tuple[str, ...] = ("d:/sushi-v1-archive",)
_FORBIDDEN_SEGMENTS: frozenset[str] = frozenset(
    {".git", ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".password-store"}
)
_FORBIDDEN_FILE_SUFFIXES: tuple[str, ...] = (
    ".pem",
    ".key",
    ".pfx",
    ".p12",
    ".kdbx",
    ".jks",
    ".keystore",
    ".ppk",
    ".ovpn",
)
_FORBIDDEN_FILE_PREFIXES: tuple[str, ...] = (
    ".env",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "secrets.",
)
_FORBIDDEN_EXACT_FILENAMES: frozenset[str] = frozenset(
    {
        "credentials.json",
        "token.json",
        "client_secret.json",
        "service_account.json",
        "secrets",
        ".netrc",
        ".pgpass",
        ".pypirc",
        ".npmrc",
        "authorized_keys",
        "known_hosts",
    }
)
_WIN_CREDENTIAL_SUBPATHS: tuple[str, ...] = (
    "/appdata/roaming/microsoft/credentials",
    "/appdata/local/microsoft/credentials",
    "/appdata/local/microsoft/vault",
    "/appdata/roaming/microsoft/crypto",
    "/appdata/roaming/microsoft/protect",
    "/appdata/roaming/gnupg",
)
_POSIX_SYSTEM_ROOTS: tuple[str, ...] = (
    "/etc",
    "/proc",
    "/sys",
    "/dev",
    "/boot",
    "/root",
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
)

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_CRLF_CTRL_RE = re.compile(r"[\r\n\x00]+")
_STOPWORDS: frozenset[str] = frozenset(
    {
        "what",
        "where",
        "when",
        "which",
        "who",
        "whom",
        "whose",
        "why",
        "how",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "the",
        "a",
        "an",
        "of",
        "in",
        "on",
        "at",
        "to",
        "for",
        "with",
        "about",
        "from",
        "by",
        "my",
        "me",
        "i",
        "you",
        "your",
        "we",
        "our",
        "they",
        "their",
        "do",
        "does",
        "did",
        "can",
        "could",
        "would",
        "should",
        "will",
        "shall",
        "have",
        "has",
        "had",
        "show",
        "find",
        "tell",
        "give",
        "list",
        "please",
        "file",
        "files",
        "doc",
        "docs",
        "document",
        "documents",
        "folder",
        "that",
        "this",
        "these",
        "those",
        "it",
        "its",
        "and",
        "or",
        "but",
        "not",
        "much",
        "many",
        "any",
        "some",
    }
)


class LocalFileIndexError(ValueError):
    """Structured fail-closed error raised by `LocalFileIndex`."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class AllowedRootRecord:
    """Consent-scoped allowlisted folder persisted in SQLite."""

    root_id: str
    root_path: str
    label: str
    consent_granted: bool
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class IndexStats:
    """Summary counters from an incremental indexing pass."""

    roots_scanned: int = 0
    files_indexed: int = 0
    files_skipped_unchanged: int = 0
    files_pruned: int = 0
    files_skipped_blocked: int = 0
    files_skipped_symlinks: int = 0
    files_skipped_oversize: int = 0
    files_errors: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class FileSearchHit:
    """Single ranked FTS5 search hit with redacted snippet."""

    path: str
    filename: str
    rel_path: str
    root_label: str
    snippet: str
    mtime_iso: str
    size_bytes: int
    score: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class FileCitation:
    """Grounded citation attached to a `FileAskResult`."""

    path: str
    filename: str
    rel_path: str
    root_label: str
    snippet: str
    score: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class FileAskResult:
    """Structured grounded answer bundle returned by `LocalFileIndex.ask`."""

    question: str
    keywords: tuple[str, ...]
    answer: str
    citations: tuple[FileCitation, ...]
    hits: tuple[FileSearchHit, ...]
    grounded: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "keywords": list(self.keywords),
            "answer": self.answer,
            "citations": [c.to_dict() for c in self.citations],
            "hits": [h.to_dict() for h in self.hits],
            "grounded": self.grounded,
        }


@dataclass(frozen=True, slots=True)
class DraftHandoffResult:
    """Outcome of staging a draft-only `InboxService` email handoff."""

    draft_id: str
    provider: str
    to: str
    subject: str
    attached_files: tuple[str, ...]
    sent: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "draft_id": self.draft_id,
            "provider": self.provider,
            "to": self.to,
            "subject": self.subject,
            "attached_files": list(self.attached_files),
            "sent": self.sent,
        }


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _normalize_slash_lower(raw: str | Path) -> str:
    s = str(raw).replace("\\", "/")
    while "//" in s and not s.startswith("//"):
        s = s.replace("//", "/")
    stripped = s.rstrip("/")
    if not stripped and s.startswith("/"):
        return "/"
    if len(stripped) == 2 and stripped[1] == ":" and stripped[0].isalpha():
        return stripped.lower() + "/"
    return stripped.lower()


def _collapse_for_prefix_check(raw: str | Path) -> str:
    norm = str(raw).strip().replace("\\", "/")
    drive = ""
    if len(norm) >= 2 and norm[1] == ":" and norm[0].isalpha():
        drive = norm[:2].lower()
        norm = norm[2:]
    is_abs = norm.startswith("/")
    stack: list[str] = []
    for part in norm.split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            if stack:
                stack.pop()
        else:
            stack.append(normalize_win_segment(part))
    prefix = f"{drive}/" if drive else ("/" if is_abs else "")
    return prefix + "/".join(stack)


def _matches_prefix(norm_path: str, prefix: str) -> bool:
    p = prefix.rstrip("/").lower()
    if not p:
        return norm_path == "/"
    return norm_path == p or norm_path.startswith(p + "/")


def _is_forbidden_archive_path(path: str | Path) -> bool:
    collapsed = _collapse_for_prefix_check(path)
    norm = _normalize_slash_lower(path)
    return any(
        _matches_prefix(collapsed, pref) or _matches_prefix(norm, pref)
        for pref in _FORBIDDEN_ARCHIVE_PREFIXES
    )


def _windows_system_prefixes() -> tuple[str, ...]:
    prefixes = [
        "c:/windows",
        "c:/program files",
        "c:/program files (x86)",
        "c:/programdata",
        "c:/system volume information",
        "c:/$recycle.bin",
    ]
    for env_key in ("SYSTEMROOT", "WINDIR"):
        val = os.environ.get(env_key, "").strip()
        if val:
            prefixes.append(_normalize_slash_lower(val))
    return tuple(dict.fromkeys(prefixes))


def _is_forbidden_root(path: Path) -> str | None:
    """Return reason string if `path` is disallowed as an allowlisted root."""
    if _is_forbidden_archive_path(path):
        return "Refusing to index protected archive D:\\sushi-v1-archive."

    norm = _normalize_slash_lower(path)
    collapsed = _collapse_for_prefix_check(path)

    # Reject bare drive roots or filesystem root
    if norm == "/" or (len(norm) == 3 and norm[1:] == ":/" and norm[0].isalpha()):
        return "Refusing to allowlist filesystem or drive root."

    for sys_prefix in _windows_system_prefixes():
        if _matches_prefix(norm, sys_prefix) or _matches_prefix(collapsed, sys_prefix):
            return f"Refusing to allowlist Windows system directory '{path}'."

    if os.name != "nt":
        for sys_prefix in _POSIX_SYSTEM_ROOTS:
            if _matches_prefix(norm, sys_prefix) or _matches_prefix(collapsed, sys_prefix):
                return f"Refusing to allowlist system directory '{path}'."

    for cred_sub in _WIN_CREDENTIAL_SUBPATHS:
        if cred_sub in norm or cred_sub in collapsed:
            return f"Refusing to allowlist credential directory '{path}'."

    # Any forbidden segment (.ssh, .gnupg, .aws, .git, etc.)
    for seg in path.parts:
        seg_norm = normalize_win_segment(seg)
        if seg_norm in _FORBIDDEN_SEGMENTS or seg_norm.startswith(".env"):
            return f"Refusing to allowlist protected directory segment '{seg}'."

    return None


def is_secret_or_blocked_file(path: Path, *, rel_parts: Sequence[str] = ()) -> bool:
    """Return True if a file or any relative segment matches secret/env hard-blocks."""
    parts = list(rel_parts) if rel_parts else list(path.parts)
    for raw_seg in parts:
        seg = normalize_win_segment(raw_seg)
        if not seg:
            return True
        if seg in _FORBIDDEN_SEGMENTS or seg.startswith(".env"):
            return True

    name_norm = normalize_win_segment(path.name)
    if not name_norm:
        return True
    if name_norm in _FORBIDDEN_EXACT_FILENAMES:
        return True
    if any(name_norm.startswith(pref) for pref in _FORBIDDEN_FILE_PREFIXES):
        return True
    return any(name_norm.endswith(suf) for suf in _FORBIDDEN_FILE_SUFFIXES)


def _is_within_root(candidate: Path, root: Path) -> bool:
    try:
        candidate.relative_to(root)
        return True
    except ValueError:
        cand_norm = _normalize_slash_lower(candidate)
        root_norm = _normalize_slash_lower(root)
        return _matches_prefix(cand_norm, root_norm)


def _extract_keywords(question: str, *, max_terms: int = 8) -> tuple[str, ...]:
    tokens = _FTS_TOKEN_RE.findall(question.lower())
    seen: list[str] = []
    for tok in tokens:
        if tok in _STOPWORDS:
            continue
        if len(tok) < 2 and not tok.isdigit():
            continue
        if tok not in seen:
            seen.append(tok)
        if len(seen) >= max_terms:
            break
    return tuple(seen)


def _build_fts_query(tokens: Sequence[str], *, operator: str = "AND") -> str:
    quoted = [f'"{tok}"' for tok in tokens if tok]
    if not quoted:
        return ""
    return f" {operator} ".join(quoted)


def _chunk_text(
    text: str,
    *,
    chunk_chars: int = DEFAULT_CHUNK_CHARS,
    max_chunks: int = DEFAULT_MAX_CHUNKS_PER_FILE,
) -> list[str]:
    cleaned = text.replace("\x00", "").strip()
    if not cleaned:
        return []
    chunks: list[str] = []
    for start in range(0, len(cleaned), chunk_chars):
        part = cleaned[start : start + chunk_chars].strip()
        if part:
            chunks.append(part)
        if len(chunks) >= max_chunks:
            break
    return chunks


def _extract_pdf_text_and_metadata(
    path: Path,
    *,
    size_bytes: int,
    max_chars: int,
) -> tuple[str, dict[str, Any]]:
    meta: dict[str, Any] = {"pdf": True, "filename": path.name, "size_bytes": size_bytes}
    lines: list[str] = [f"PDF document: {path.name} ({size_bytes} bytes)"]
    page_count: int | None = None

    try:
        import pypdf
    except ImportError:
        logger.warning("local_file_index.pypdf_missing path=%s", path.name)
        meta["page_count"] = None
        return "\n".join(lines), meta

    try:
        reader = pypdf.PdfReader(str(path))
        page_count = len(reader.pages)
        meta["page_count"] = page_count
        lines.append(f"Pages: {page_count}")

        raw_info = reader.metadata
        if raw_info is not None:
            for key in ("title", "author", "subject"):
                val = getattr(raw_info, key, None)
                if isinstance(val, str) and val.strip():
                    meta[key] = val.strip()[:300]
                    lines.append(f"{key.capitalize()}: {val.strip()[:300]}")

        collected = len("\n".join(lines))
        for page in reader.pages[:DEFAULT_MAX_PDF_PAGES]:
            if collected >= max_chars:
                break
            page_text = (page.extract_text() or "").strip()
            if page_text:
                remaining = max(0, max_chars - collected)
                clipped = page_text[:remaining]
                lines.append(clipped)
                collected += len(clipped)
    except Exception as exc:
        logger.warning(
            "local_file_index.pdf_parse_fallback path=%s err=%s",
            path.name,
            exc,
        )
        meta["page_count"] = page_count
        meta["parse_error"] = type(exc).__name__

    return "\n".join(lines), meta


def _clamp_snippet(text: str, *, max_chars: int = DEFAULT_SNIPPET_CHARS) -> str:
    single = re.sub(r"\s+", " ", text).strip()
    if len(single) <= max_chars:
        return single
    return single[: max_chars - 3].rstrip() + "..."


def _sanitize_header_line(raw: str) -> str:
    return _CRLF_CTRL_RE.sub(" ", raw).strip()


class LocalFileIndex:
    """Consent-scoped local file search & ask engine backed by SQLite WAL + FTS5."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        *,
        memory_store: Any | None = None,
        config: Any | None = None,
        extra_secrets: Sequence[str] = (),
        max_chunks_per_file: int = DEFAULT_MAX_CHUNKS_PER_FILE,
        chunk_chars: int = DEFAULT_CHUNK_CHARS,
    ) -> None:
        if db_path is not None:
            resolved_db = Path(db_path)
        elif memory_store is not None:
            candidate = getattr(memory_store, "db_path", None) or getattr(
                memory_store, "_db_path", None
            )
            resolved_db = Path(candidate) if candidate is not None else DEFAULT_DB_PATH
        else:
            resolved_db = DEFAULT_DB_PATH

        self._db_path = resolved_db
        self._config = config
        self._secrets: tuple[str, ...] = tuple(s for s in extra_secrets if s)
        self._max_chunks_per_file = max(1, int(max_chunks_per_file))
        self._chunk_chars = max(200, int(chunk_chars))
        self._lock = threading.RLock()

        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._configure_pragmas()
        self._init_schema()

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _configure_pragmas(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute("PRAGMA busy_timeout=5000;")

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS local_file_roots (
                    root_id TEXT PRIMARY KEY,
                    root_path TEXT NOT NULL UNIQUE,
                    label TEXT NOT NULL,
                    consent_granted INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS local_file_index (
                    file_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    root_id TEXT NOT NULL,
                    path TEXT NOT NULL UNIQUE,
                    rel_path TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    extension TEXT NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    chunk_count INTEGER NOT NULL DEFAULT 1,
                    mtime_iso TEXT NOT NULL,
                    indexed_at TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY (root_id) REFERENCES local_file_roots(root_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_local_file_index_root
                    ON local_file_index(root_id);

                CREATE VIRTUAL TABLE IF NOT EXISTS local_file_fts USING fts5(
                    file_id UNINDEXED,
                    root_id UNINDEXED,
                    filename,
                    rel_path,
                    root_label,
                    content,
                    tokenize='porter unicode61'
                );
                """
            )
            self._conn.commit()

    def _redact(self, text: str) -> str:
        return redact_secrets(text, extra_secrets=self._secrets, config=self._config)

    def _validate_root_path(self, raw_path: Path | str) -> Path:
        raw_str = str(raw_path).strip()
        if not raw_str:
            raise LocalFileIndexError("INVALID_ROOT", "Folder path cannot be empty.")

        if _is_forbidden_archive_path(raw_str):
            raise LocalFileIndexError(
                "FORBIDDEN_ROOT",
                "Refusing to index protected archive D:\\sushi-v1-archive.",
            )

        candidate = Path(raw_str).expanduser()
        try:
            check_windows_path_hygiene(candidate, raw_str)
        except PathJailViolation as exc:
            raise LocalFileIndexError("INVALID_ROOT", exc.message) from exc

        pre_reason = _is_forbidden_root(candidate)
        if pre_reason is not None:
            raise LocalFileIndexError("FORBIDDEN_ROOT", pre_reason)

        if not candidate.exists():
            raise LocalFileIndexError("INVALID_ROOT", f"Folder '{raw_str}' does not exist.")
        if not candidate.is_dir():
            raise LocalFileIndexError("INVALID_ROOT", f"Path '{raw_str}' is not a directory.")

        resolved = expand_windows_short_path(candidate).resolve(strict=True)
        post_reason = _is_forbidden_root(resolved)
        if post_reason is not None:
            raise LocalFileIndexError("FORBIDDEN_ROOT", post_reason)
        return resolved

    def add_allowed_root(
        self,
        path: Path | str,
        *,
        label: str | None = None,
        consent_granted: bool = False,
    ) -> AllowedRootRecord:
        """Allowlist a local folder for indexing; fails closed unless `consent_granted=True`."""
        if not consent_granted:
            raise LocalFileIndexError(
                "CONSENT_REQUIRED",
                "Explicit user consent (consent_granted=True) is required to allowlist a folder.",
            )

        canonical = self._validate_root_path(path)
        root_str = str(canonical)
        clean_label = (label.strip() if label else canonical.name) or root_str
        clean_label = self._redact(clean_label)[:120]
        now_iso = _utc_now_iso()

        with self._lock:
            existing = self._conn.execute(
                "SELECT root_id, root_path, label, consent_granted, created_at "
                "FROM local_file_roots WHERE root_path = ?",
                (root_str,),
            ).fetchone()
            if existing is not None:
                return AllowedRootRecord(
                    root_id=str(existing["root_id"]),
                    root_path=str(existing["root_path"]),
                    label=str(existing["label"]),
                    consent_granted=bool(existing["consent_granted"]),
                    created_at=str(existing["created_at"]),
                )

            root_id = uuid.uuid4().hex[:16]
            self._conn.execute(
                """
                INSERT INTO local_file_roots
                    (root_id, root_path, label, consent_granted, created_at)
                VALUES (?, ?, ?, 1, ?)
                """,
                (root_id, root_str, clean_label, now_iso),
            )
            self._conn.commit()
            return AllowedRootRecord(
                root_id=root_id,
                root_path=root_str,
                label=clean_label,
                consent_granted=True,
                created_at=now_iso,
            )

    def list_allowed_roots(self) -> list[AllowedRootRecord]:
        """Return all consent-scoped allowlisted roots ordered by creation time."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT root_id, root_path, label, consent_granted, created_at
                FROM local_file_roots
                ORDER BY created_at ASC
                """
            ).fetchall()
        return [
            AllowedRootRecord(
                root_id=str(r["root_id"]),
                root_path=str(r["root_path"]),
                label=str(r["label"]),
                consent_granted=bool(r["consent_granted"]),
                created_at=str(r["created_at"]),
            )
            for r in rows
        ]

    def remove_allowed_root(self, root_id: str) -> bool:
        """Remove an allowlisted root and purge all its indexed file and FTS5 entries."""
        cleaned = root_id.strip()
        if not cleaned:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT root_id FROM local_file_roots WHERE root_id = ?",
                (cleaned,),
            ).fetchone()
            if row is None:
                return False
            self._conn.execute("DELETE FROM local_file_fts WHERE root_id = ?", (cleaned,))
            self._conn.execute("DELETE FROM local_file_index WHERE root_id = ?", (cleaned,))
            self._conn.execute("DELETE FROM local_file_roots WHERE root_id = ?", (cleaned,))
            self._conn.commit()
            return True

    def _delete_indexed_file(self, file_id: int) -> None:
        self._conn.execute("DELETE FROM local_file_fts WHERE file_id = ?", (file_id,))
        self._conn.execute("DELETE FROM local_file_index WHERE file_id = ?", (file_id,))

    def _upsert_indexed_file(
        self,
        *,
        root: AllowedRootRecord,
        canonical_file: Path,
        rel_path: str,
        st: os.stat_result,
        sha256: str,
        chunks: list[str],
        metadata: dict[str, Any],
    ) -> None:
        now_iso = _utc_now_iso()
        mtime_iso = datetime.fromtimestamp(st.st_mtime, tz=UTC).isoformat()
        meta_json = json.dumps(metadata, ensure_ascii=False)
        safe_filename = self._redact(canonical_file.name)
        safe_rel = self._redact(rel_path)

        with self._lock:
            existing = self._conn.execute(
                "SELECT file_id FROM local_file_index WHERE path = ?",
                (str(canonical_file),),
            ).fetchone()
            if existing is not None:
                file_id = int(existing["file_id"])
                self._conn.execute(
                    """
                    UPDATE local_file_index
                    SET root_id = ?, rel_path = ?, filename = ?, extension = ?,
                        mtime_ns = ?, size_bytes = ?, sha256 = ?, chunk_count = ?,
                        mtime_iso = ?, indexed_at = ?, metadata_json = ?
                    WHERE file_id = ?
                    """,
                    (
                        root.root_id,
                        safe_rel,
                        safe_filename,
                        canonical_file.suffix.lower(),
                        st.st_mtime_ns,
                        st.st_size,
                        sha256,
                        max(1, len(chunks)),
                        mtime_iso,
                        now_iso,
                        meta_json,
                        file_id,
                    ),
                )
                self._conn.execute("DELETE FROM local_file_fts WHERE file_id = ?", (file_id,))
            else:
                cur = self._conn.execute(
                    """
                    INSERT INTO local_file_index (
                        root_id, path, rel_path, filename, extension,
                        mtime_ns, size_bytes, sha256, chunk_count,
                        mtime_iso, indexed_at, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        root.root_id,
                        str(canonical_file),
                        safe_rel,
                        safe_filename,
                        canonical_file.suffix.lower(),
                        st.st_mtime_ns,
                        st.st_size,
                        sha256,
                        max(1, len(chunks)),
                        mtime_iso,
                        now_iso,
                        meta_json,
                    ),
                )
                file_id = int(cur.lastrowid or 0)

            fts_chunks = chunks if chunks else [f"{safe_filename} {safe_rel}"]
            for chunk in fts_chunks:
                self._conn.execute(
                    """
                    INSERT INTO local_file_fts (
                        file_id, root_id, filename, rel_path, root_label, content
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (file_id, root.root_id, safe_filename, safe_rel, root.label, chunk),
                )

    def _index_single_root(
        self,
        root: AllowedRootRecord,
        *,
        remaining_files: int,
        max_file_bytes: int,
    ) -> IndexStats:
        root_path = Path(root.root_path)
        if not root_path.exists() or not root_path.is_dir():
            logger.warning("local_file_index.root_missing root_id=%s", root.root_id)
            return IndexStats(roots_scanned=1)

        if _is_forbidden_root(root_path) is not None:
            logger.warning("local_file_index.root_forbidden root_id=%s", root.root_id)
            return IndexStats(roots_scanned=1, files_skipped_blocked=1)

        canonical_root = expand_windows_short_path(root_path).resolve(strict=True)
        with self._lock:
            existing_rows = {
                str(r["path"]): (
                    int(r["file_id"]),
                    int(r["mtime_ns"]),
                    int(r["size_bytes"]),
                    str(r["sha256"]),
                )
                for r in self._conn.execute(
                    "SELECT file_id, path, mtime_ns, size_bytes, sha256 "
                    "FROM local_file_index WHERE root_id = ?",
                    (root.root_id,),
                ).fetchall()
            }

        seen_paths: set[str] = set()
        hit_limit = False
        indexed = 0
        unchanged = 0
        blocked = 0
        symlinks = 0
        oversize = 0
        errors = 0

        for dirpath, dirnames, filenames in os.walk(canonical_root, followlinks=False):
            current_dir = Path(dirpath)
            try:
                dir_rel = current_dir.relative_to(canonical_root)
            except ValueError:
                dirnames[:] = []
                blocked += 1
                continue

            # Prune forbidden dirs and symlink/junction dirs before descending
            kept_dirs: list[str] = []
            for dname in sorted(dirnames):
                child_dir = current_dir / dname
                if is_symlink_or_junction(child_dir):
                    symlinks += 1
                    logger.warning("local_file_index.skip_symlink_dir path=%s", child_dir)
                    continue
                seg_norm = normalize_win_segment(dname)
                if seg_norm in _FORBIDDEN_SEGMENTS or seg_norm.startswith(".env"):
                    blocked += 1
                    continue
                kept_dirs.append(dname)
            dirnames[:] = kept_dirs

            for fname in sorted(filenames):
                if indexed + unchanged >= remaining_files:
                    hit_limit = True
                    break

                raw_file = current_dir / fname
                rel_parts = (*dir_rel.parts, fname)
                if is_symlink_or_junction(raw_file):
                    try:
                        resolved_target = expand_windows_short_path(raw_file).resolve(strict=True)
                    except OSError as exc:
                        symlinks += 1
                        logger.warning(
                            "local_file_index.skip_broken_symlink path=%s err=%s",
                            raw_file,
                            exc,
                        )
                        continue
                    if not _is_within_root(resolved_target, canonical_root):
                        symlinks += 1
                        logger.warning(
                            "local_file_index.skip_escape_symlink path=%s", raw_file
                        )
                        continue
                    if is_secret_or_blocked_file(resolved_target):
                        blocked += 1
                        continue
                    canonical_file = resolved_target
                else:
                    if is_secret_or_blocked_file(raw_file, rel_parts=rel_parts):
                        blocked += 1
                        continue
                    canonical_file = expand_windows_short_path(raw_file).resolve(strict=False)
                    if not _is_within_root(canonical_file, canonical_root):
                        blocked += 1
                        continue

                ext = canonical_file.suffix.lower()
                if ext not in SUPPORTED_EXTENSIONS:
                    continue

                if _is_forbidden_archive_path(canonical_file):
                    blocked += 1
                    continue

                try:
                    st = canonical_file.stat()
                except OSError as exc:
                    errors += 1
                    logger.warning(
                        "local_file_index.stat_failed path=%s err=%s", canonical_file, exc
                    )
                    continue

                if st.st_size > max_file_bytes:
                    oversize += 1
                    continue

                file_key = str(canonical_file)
                seen_paths.add(file_key)
                prev = existing_rows.get(file_key)
                if prev is not None and prev[1] == st.st_mtime_ns and prev[2] == st.st_size:
                    unchanged += 1
                    continue

                try:
                    raw_bytes = canonical_file.read_bytes()
                except OSError as exc:
                    errors += 1
                    logger.warning(
                        "local_file_index.read_failed path=%s err=%s", canonical_file, exc
                    )
                    continue

                sha256 = hashlib.sha256(raw_bytes).hexdigest()
                if prev is not None and prev[3] == sha256:
                    mtime_iso = datetime.fromtimestamp(st.st_mtime, tz=UTC).isoformat()
                    with self._lock:
                        self._conn.execute(
                            "UPDATE local_file_index SET mtime_ns = ?, size_bytes = ?, "
                            "mtime_iso = ? WHERE file_id = ?",
                            (st.st_mtime_ns, st.st_size, mtime_iso, prev[0]),
                        )
                    unchanged += 1
                    continue

                max_extract_chars = self._chunk_chars * self._max_chunks_per_file
                metadata: dict[str, Any] = {}
                if ext in SUPPORTED_PDF_EXTENSIONS:
                    raw_text, metadata = _extract_pdf_text_and_metadata(
                        canonical_file,
                        size_bytes=st.st_size,
                        max_chars=max_extract_chars,
                    )
                else:
                    try:
                        raw_text = raw_bytes.decode("utf-8", errors="replace")
                    except Exception as exc:
                        errors += 1
                        logger.warning(
                            "local_file_index.decode_failed path=%s err=%s",
                            canonical_file,
                            exc,
                        )
                        continue

                # Redact BEFORE splitting and persisting into SQLite FTS5
                redacted_text = self._redact(raw_text)
                chunks = _chunk_text(
                    redacted_text,
                    chunk_chars=self._chunk_chars,
                    max_chunks=self._max_chunks_per_file,
                )
                rel_posix = "/".join(rel_parts)
                self._upsert_indexed_file(
                    root=root,
                    canonical_file=canonical_file,
                    rel_path=rel_posix,
                    st=st,
                    sha256=sha256,
                    chunks=chunks,
                    metadata=metadata,
                )
                indexed += 1

            if hit_limit:
                break

        pruned = 0
        with self._lock:
            for existing_path, (file_id, _mtime, _size, _sha) in existing_rows.items():
                if existing_path in seen_paths:
                    continue
                if not hit_limit or not Path(existing_path).exists():
                    self._delete_indexed_file(file_id)
                    pruned += 1
            self._conn.commit()

        return IndexStats(
            roots_scanned=1,
            files_indexed=indexed,
            files_skipped_unchanged=unchanged,
            files_pruned=pruned,
            files_skipped_blocked=blocked,
            files_skipped_symlinks=symlinks,
            files_skipped_oversize=oversize,
            files_errors=errors,
        )

    def index_all(
        self,
        *,
        max_files: int = DEFAULT_MAX_FILES,
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    ) -> IndexStats:
        """Incrementally index all consent-scoped roots and prune deleted files."""
        capped_files = max(1, int(max_files))
        capped_bytes = max(1, int(max_file_bytes))
        roots = self.list_allowed_roots()
        total = IndexStats()
        remaining = capped_files

        for root in roots:
            if not root.consent_granted or remaining <= 0:
                continue
            part = self._index_single_root(
                root,
                remaining_files=remaining,
                max_file_bytes=capped_bytes,
            )
            remaining = max(0, remaining - part.files_indexed - part.files_skipped_unchanged)
            total = IndexStats(
                roots_scanned=total.roots_scanned + part.roots_scanned,
                files_indexed=total.files_indexed + part.files_indexed,
                files_skipped_unchanged=(
                    total.files_skipped_unchanged + part.files_skipped_unchanged
                ),
                files_pruned=total.files_pruned + part.files_pruned,
                files_skipped_blocked=total.files_skipped_blocked + part.files_skipped_blocked,
                files_skipped_symlinks=total.files_skipped_symlinks + part.files_skipped_symlinks,
                files_skipped_oversize=total.files_skipped_oversize + part.files_skipped_oversize,
                files_errors=total.files_errors + part.files_errors,
            )
        return total

    async def async_index_all(
        self,
        *,
        max_files: int = DEFAULT_MAX_FILES,
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    ) -> IndexStats:
        """Async wrapper around `index_all()` executed in a worker thread."""
        return await asyncio.to_thread(
            self.index_all,
            max_files=max_files,
            max_file_bytes=max_file_bytes,
        )

    def _query_fts(
        self, fts_query: str, *, limit: int
    ) -> list[FileSearchHit]:
        if not fts_query:
            return []
        capped_limit = max(1, min(int(limit), 50))
        with self._lock:
            try:
                rows = self._conn.execute(
                    """
                    SELECT
                        i.path,
                        i.filename,
                        i.rel_path,
                        f.root_label,
                        snippet(local_file_fts, 5, '', '', '...', 32) AS raw_snippet,
                        i.mtime_iso,
                        i.size_bytes,
                        bm25(local_file_fts) AS rank
                    FROM local_file_fts f
                    JOIN local_file_index i ON i.file_id = f.file_id
                    WHERE local_file_fts MATCH ?
                    ORDER BY rank ASC
                    LIMIT ?
                    """,
                    (fts_query, capped_limit * 3),
                ).fetchall()
            except sqlite3.OperationalError as exc:
                logger.warning("local_file_index.fts_query_error query=%s err=%s", fts_query, exc)
                return []

        dedup: dict[str, FileSearchHit] = {}
        for row in rows:
            path_str = str(row["path"])
            if path_str in dedup:
                continue
            raw_snippet = str(row["raw_snippet"] or "")
            safe_snippet = _clamp_snippet(self._redact(raw_snippet))
            score = round(abs(float(row["rank"] or 0.0)), 4)
            dedup[path_str] = FileSearchHit(
                path=path_str,
                filename=str(row["filename"]),
                rel_path=str(row["rel_path"]),
                root_label=str(row["root_label"]),
                snippet=safe_snippet,
                mtime_iso=str(row["mtime_iso"]),
                size_bytes=int(row["size_bytes"]),
                score=score,
            )
            if len(dedup) >= capped_limit:
                break
        return list(dedup.values())

    def search(self, query: str, *, limit: int = 10) -> list[FileSearchHit]:
        """Run a safe FTS5 search over indexed allowlisted files."""
        tokens = _FTS_TOKEN_RE.findall(query)
        if not tokens:
            return []
        fts_query = _build_fts_query(tokens[:10], operator="AND")
        return self._query_fts(fts_query, limit=limit)

    async def async_search(self, query: str, *, limit: int = 10) -> list[FileSearchHit]:
        """Async wrapper around `search()` executed in a worker thread."""
        return await asyncio.to_thread(self.search, query, limit=limit)

    def ask(self, question: str, *, limit: int = 5) -> FileAskResult:
        """Answer a natural question using strictly grounded FTS5 hits & citations."""
        cleaned_q = question.strip()
        keywords = _extract_keywords(cleaned_q)
        if not keywords:
            return FileAskResult(
                question=cleaned_q,
                keywords=(),
                answer="No searchable keywords found in your question.",
                citations=(),
                hits=(),
                grounded=False,
            )

        fts_query = _build_fts_query(keywords, operator="OR")
        hits = self._query_fts(fts_query, limit=limit)
        if not hits:
            return FileAskResult(
                question=cleaned_q,
                keywords=keywords,
                answer=(
                    "I could not find any indexed files matching your question "
                    f"({', '.join(keywords)})."
                ),
                citations=(),
                hits=(),
                grounded=False,
            )

        citations = tuple(
            FileCitation(
                path=hit.path,
                filename=hit.filename,
                rel_path=hit.rel_path,
                root_label=hit.root_label,
                snippet=hit.snippet,
                score=hit.score,
            )
            for hit in hits
        )
        summary_lines = [f"Found {len(hits)} matching file(s) in your allowlisted folders:"]
        for idx, hit in enumerate(hits, start=1):
            summary_lines.append(
                f"{idx}. [{hit.root_label}] {hit.rel_path}: {hit.snippet}"
            )
        return FileAskResult(
            question=cleaned_q,
            keywords=keywords,
            answer="\n".join(summary_lines),
            citations=citations,
            hits=tuple(hits),
            grounded=True,
        )

    async def async_ask(self, question: str, *, limit: int = 5) -> FileAskResult:
        """Async wrapper around `ask()` executed in a worker thread."""
        return await asyncio.to_thread(self.ask, question, limit=limit)

    def _validate_handoff_file(
        self, raw_path: Path | str, allowed_roots: Sequence[AllowedRootRecord]
    ) -> tuple[Path, AllowedRootRecord, str]:
        raw_str = str(raw_path).strip()
        if not raw_str:
            raise LocalFileIndexError("INVALID_FILE", "Attachment file path cannot be empty.")

        if _is_forbidden_archive_path(raw_str):
            raise LocalFileIndexError(
                "FORBIDDEN_ROOT",
                "Refusing to attach file from D:\\sushi-v1-archive.",
            )

        raw_obj = Path(raw_str).expanduser()
        try:
            check_windows_path_hygiene(raw_obj, raw_str)
        except PathJailViolation as exc:
            raise LocalFileIndexError("INVALID_FILE", exc.message) from exc

        if not raw_obj.exists() and not is_symlink_or_junction(raw_obj):
            raise LocalFileIndexError("FILE_NOT_FOUND", f"File '{raw_str}' does not exist.")

        if is_secret_or_blocked_file(raw_obj):
            raise LocalFileIndexError(
                "SECRET_FILE_BLOCKED",
                f"Refusing to attach blocked secret/env file '{raw_obj.name}'.",
            )

        # Resolve symlink target strictly first so symlink escapes always fail closed
        try:
            resolved_target = expand_windows_short_path(raw_obj).resolve(strict=True)
        except OSError as exc:
            raise LocalFileIndexError(
                "SYMLINK_ESCAPE",
                f"Cannot safely resolve attachment '{raw_str}': {exc}",
            ) from exc

        if not resolved_target.is_file():
            raise LocalFileIndexError("INVALID_FILE", f"Attachment '{raw_str}' is not a file.")

        if _is_forbidden_archive_path(resolved_target):
            raise LocalFileIndexError(
                "FORBIDDEN_ROOT",
                "Refusing to attach file resolving to D:\\sushi-v1-archive.",
            )

        if is_secret_or_blocked_file(resolved_target):
            raise LocalFileIndexError(
                "SECRET_FILE_BLOCKED",
                f"Refusing to attach blocked secret/env file '{resolved_target.name}'.",
            )

        matched_root: AllowedRootRecord | None = None
        raw_abs = raw_obj if raw_obj.is_absolute() else raw_obj.absolute()
        for root in allowed_roots:
            if not root.consent_granted:
                continue
            canonical_root = expand_windows_short_path(Path(root.root_path)).resolve(strict=False)
            if _is_within_root(resolved_target, canonical_root):
                if is_symlink_or_junction(raw_abs) and not _is_within_root(
                    raw_abs.parent.resolve(strict=False), canonical_root
                ):
                    # Verify the link itself is also inside the root
                    continue
                matched_root = root
                break

        if matched_root is None:
            if is_symlink_or_junction(raw_abs):
                raise LocalFileIndexError(
                    "SYMLINK_ESCAPE",
                    f"Symlink '{raw_str}' resolves outside allowlisted folders.",
                )
            raise LocalFileIndexError(
                "PATH_OUTSIDE_ALLOWLIST",
                f"File '{raw_str}' is outside all consent-scoped allowlisted folders.",
            )

        canonical_root = expand_windows_short_path(Path(matched_root.root_path)).resolve(
            strict=False
        )
        rel_parts = resolved_target.relative_to(canonical_root).parts
        if is_secret_or_blocked_file(resolved_target, rel_parts=rel_parts):
            raise LocalFileIndexError(
                "SECRET_FILE_BLOCKED",
                f"Refusing to attach blocked secret/env file '{'/'.join(rel_parts)}'.",
            )

        return resolved_target, matched_root, "/".join(rel_parts)

    async def async_draft_handoff(
        self,
        inbox_service: Any,
        *,
        file_paths: Sequence[Path | str],
        to: str,
        subject: str,
        body: str,
        account_id: str | None = None,
    ) -> DraftHandoffResult:
        """Validate allowlisted files and create a DRAFT ONLY in `InboxService` (never sends)."""
        clean_to = _sanitize_header_line(to)
        if not clean_to:
            raise LocalFileIndexError("INVALID_RECIPIENT", "Draft recipient 'to' cannot be empty.")

        allowed_roots = self.list_allowed_roots()
        validated: list[tuple[Path, AllowedRootRecord, str]] = [
            self._validate_handoff_file(fp, allowed_roots) for fp in file_paths
        ]

        safe_subject = self._redact(_sanitize_header_line(subject))[:300]
        safe_body = self._redact(body).strip()
        attached_paths = tuple(str(p) for p, _r, _rel in validated)

        if validated:
            lines = ["", "", "Referenced local files (draft only — review before sending):"]
            for fpath, root, rel in validated:
                size_bytes = fpath.stat().st_size
                lines.append(f"- [{root.label}] {rel} ({size_bytes} bytes)")
            full_body = safe_body + "\n".join(lines)
        else:
            full_body = safe_body

        draft_ref: Any = None
        direct_create = getattr(inbox_service, "create_draft", None)
        if callable(direct_create):
            sig = inspect.signature(direct_create)
            kwargs: dict[str, Any] = {
                "to": clean_to,
                "subject": safe_subject,
                "body": full_body,
            }
            if account_id is not None and "account_id" in sig.parameters:
                kwargs["account_id"] = account_id
            result = direct_create(**kwargs)
            draft_ref = await result if inspect.isawaitable(result) else result
        else:
            safety_gate = getattr(inbox_service, "_safety_gate", None)
            transport = getattr(inbox_service, "_transport", None)
            if safety_gate is None or transport is None:
                raise LocalFileIndexError(
                    "DRAFT_HANDOFF_UNSUPPORTED",
                    "Provided inbox_service does not support draft creation.",
                )
            args: dict[str, Any] = {
                "to": clean_to,
                "subject": safe_subject[:80],
                "attachments": list(attached_paths),
            }
            if account_id is not None:
                args["account_id"] = account_id
            req = ExecutionRequest(
                tool_name="gmail_draft",
                tier_level=0,
                args=args,
                session_id="local_file_index",
                source="local_file_index",
                summary=f"Stage draft-only file handoff to {clean_to} ({len(validated)} file(s))",
            )
            gate_res = await safety_gate.gate_and_execute(
                req,
                lambda: transport.create_draft(clean_to, safe_subject, full_body),
            )
            draft_ref = gate_res.output

        draft_id = str(getattr(draft_ref, "draft_id", "") or "")
        provider = str(getattr(draft_ref, "provider", "inbox") or "inbox")
        return DraftHandoffResult(
            draft_id=draft_id,
            provider=provider,
            to=clean_to,
            subject=safe_subject,
            attached_files=attached_paths,
            sent=False,
        )

    def draft_handoff(
        self,
        inbox_service: Any,
        *,
        file_paths: Sequence[Path | str],
        to: str,
        subject: str,
        body: str,
        account_id: str | None = None,
    ) -> DraftHandoffResult:
        """Synchronous wrapper around `async_draft_handoff()` (creates draft only, never sends)."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(
                self.async_draft_handoff(
                    inbox_service,
                    file_paths=file_paths,
                    to=to,
                    subject=subject,
                    body=body,
                    account_id=account_id,
                )
            )
        raise LocalFileIndexError(
            "EVENT_LOOP_RUNNING",
            "Use async_draft_handoff() when calling from inside an active event loop.",
        )

    def close(self) -> None:
        """Close the underlying SQLite connection cleanly."""
        with self._lock, contextlib.suppress(sqlite3.Error):
            self._conn.close()
