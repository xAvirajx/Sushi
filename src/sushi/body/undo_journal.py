"""Bounded in-memory + optional SQLite Undo Journal for safe desktop action reversal."""

from __future__ import annotations

import contextlib
import ctypes
import inspect
import json
import logging
import shutil
import sqlite3
import sys
import threading
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from sushi.body.os_primitives import send_win32_hotkey
from sushi.body.path_jail import PathJailViolation, resolve_jailed_relative_path
from sushi.core.redaction import redact_value

if TYPE_CHECKING:
    from sushi.body.modes import DesktopAction

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"

DEFAULT_MAX_UNDO_ENTRIES = 50
MAX_BACKSPACE_COUNT = 5000

IRREVERSIBLE_ACTION_TYPES: frozenset[str] = frozenset(
    {
        "gmail_send",
        "send_email",
        "email_send",
        "whatsapp_send",
        "send_whatsapp",
        "send_message",
        "sms_send",
        "payment",
        "pay",
        "checkout",
        "transfer",
        "delete_file",
        "file_delete",
        "gmail_delete",
        "calendar_delete",
        "run_shell",
        "powershell",
        "cmd",
        "submit",
        "post",
        "tweet",
        "publish",
    }
)

_TYPED_TEXT_ACTIONS: frozenset[str] = frozenset({"send_win32_text", "type_text", "type"})
_FILE_MOVE_ACTIONS: frozenset[str] = frozenset(
    {"file_move", "file_rename", "move_file", "rename_file"}
)
_SOFT_TRASH_ACTIONS: frozenset[str] = frozenset(
    {"file_soft_delete", "soft_trash", "trash_file"}
)
_BROWSER_NAV_ACTIONS: frozenset[str] = frozenset({"browser_navigate", "goto_url"})
_BROWSER_TAB_CLOSE_ACTIONS: frozenset[str] = frozenset({"browser_tab_close", "close_tab"})
_SETTING_ALIASES: dict[str, str] = {
    "volume_up": "set_volume",
    "volume_down": "set_volume",
    "volume": "set_volume",
    "mute": "set_mute",
    "unmute": "set_mute",
    "theme_change": "set_ui_theme",
    "ui_theme": "set_ui_theme",
    "execution_mode": "set_execution_mode",
}
_SETTING_ACTIONS: frozenset[str] = frozenset(
    {
        "set_volume",
        "volume_up",
        "volume_down",
        "mute",
        "unmute",
        "set_mute",
        "set_ui_theme",
        "theme_change",
        "set_execution_mode",
        "execution_mode",
        "setting_change",
        "toggle",
    }
)

ForegroundWindowFn = Callable[[], tuple[int | None, str]]
HotkeyFn = Callable[[str], Awaitable[Any] | Any]
BackspacesFn = Callable[[int], Awaitable[Any] | Any]
GotoUrlFn = Callable[[str], Awaitable[Any] | Any]
ReopenTabFn = Callable[[str | None], Awaitable[Any] | Any]
UndoHandler = Callable[["UndoEntry"], Awaitable[Any] | Any]


@dataclass(frozen=True, slots=True)
class UndoEntry:
    """Single bounded undo journal entry for an executed desktop/system action."""

    action_id: str
    timestamp: str
    hwnd: int | None
    window_title: str
    action_type: str
    reversible: bool
    inverse_payload: dict[str, Any] = field(default_factory=dict)
    summary: str = ""
    undone: bool = False
    undone_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize entry into a JSON-safe dictionary."""
        return {
            "action_id": self.action_id,
            "timestamp": self.timestamp,
            "hwnd": self.hwnd,
            "window_title": self.window_title,
            "action_type": self.action_type,
            "reversible": self.reversible,
            "inverse_payload": dict(self.inverse_payload),
            "summary": self.summary,
            "undone": self.undone,
            "undone_at": self.undone_at,
        }


@dataclass(frozen=True, slots=True)
class UndoResult:
    """Structured outcome returned by `UndoJournal.undo_last()` / `undo_entry()`."""

    ok: bool
    action_id: str | None = None
    action_type: str = ""
    reversible: bool = True
    error_code: str | None = None
    message: str = ""
    entry: UndoEntry | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize result into a JSON-safe dictionary for fast-path / UI responses."""
        return {
            "ok": self.ok,
            "action_id": self.action_id,
            "action_type": self.action_type,
            "reversible": self.reversible,
            "error_code": self.error_code,
            "message": self.message,
            "details": dict(self.details),
        }


def get_foreground_window_info() -> tuple[int | None, str]:
    """Return `(hwnd, title)` for the active Win32 foreground window."""
    if not _IS_WIN:
        return (None, "")
    try:
        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int

        hwnd_raw = user32.GetForegroundWindow()
        if not hwnd_raw:
            return (None, "")
        hwnd = int(hwnd_raw)
        length = int(user32.GetWindowTextLengthW(hwnd))
        if length <= 0:
            return (hwnd, "")
        buf = ctypes.create_unicode_buffer(length + 1)
        copied = int(user32.GetWindowTextW(hwnd, buf, length + 1))
        title = buf.value[:copied] if copied > 0 else ""
        return (hwnd, title)
    except OSError as exc:
        logger.debug("undo_journal.foreground_probe_failed err=%s", exc)
        return (None, "")


def _sanitize_json_payload(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    if not payload:
        return {}
    redacted = redact_value(dict(payload))
    encoded = json.dumps(redacted, ensure_ascii=False, default=str)
    parsed = json.loads(encoded)
    if isinstance(parsed, dict):
        return parsed
    return {"value": parsed}


def _normalize_title_for_match(title: str) -> str:
    return title.lstrip("* ").strip().casefold()


def _is_safe_http_url(url: str) -> bool:
    if not url:
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


async def _maybe_await(res: Any) -> Any:
    if inspect.isawaitable(res):
        return await res
    return res


class UndoJournal:
    """Thread-safe bounded ring buffer (max 50) + optional SQLite journal for reversible undo."""

    def __init__(
        self,
        *,
        max_entries: int = DEFAULT_MAX_UNDO_ENTRIES,
        db_path: Path | str | None = None,
        workspace_dir: Path | None = None,
        trash_dir: Path | None = None,
        get_foreground_window_fn: ForegroundWindowFn | None = None,
        send_hotkey_fn: HotkeyFn | None = None,
        send_backspaces_fn: BackspacesFn | None = None,
        goto_url_fn: GotoUrlFn | None = None,
        reopen_tab_fn: ReopenTabFn | None = None,
        handlers: Mapping[str, UndoHandler] | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        if max_entries < 1:
            raise ValueError(f"max_entries must be >= 1, got {max_entries}.")
        self._max_entries = int(max_entries)
        self._workspace_dir = Path(workspace_dir) if workspace_dir is not None else None
        if trash_dir is not None:
            self._trash_dir: Path | None = Path(trash_dir)
        elif self._workspace_dir is not None:
            self._trash_dir = self._workspace_dir.parent / "trash"
        else:
            self._trash_dir = None

        self._get_fg_fn: ForegroundWindowFn = (
            get_foreground_window_fn or get_foreground_window_info
        )
        self._send_hotkey_fn: HotkeyFn = send_hotkey_fn or send_win32_hotkey
        self._send_backspaces_fn: BackspacesFn | None = send_backspaces_fn
        self._goto_url_fn: GotoUrlFn | None = goto_url_fn
        self._reopen_tab_fn: ReopenTabFn | None = reopen_tab_fn
        self._now_fn: Callable[[], datetime] = now_fn or (lambda: datetime.now(UTC))

        self._lock = threading.RLock()
        self._entries: deque[UndoEntry] = deque(maxlen=self._max_entries)
        self._handlers: dict[str, UndoHandler] = {
            k.strip().lower(): v for k, v in (handlers or {}).items() if k.strip()
        }

        self._db_conn: sqlite3.Connection | None = None
        if db_path is not None:
            resolved_db = Path(db_path)
            resolved_db.parent.mkdir(parents=True, exist_ok=True)
            self._db_conn = sqlite3.connect(str(resolved_db), check_same_thread=False)
            self._init_sqlite(self._db_conn)
            self._load_from_sqlite(self._db_conn)

    @property
    def max_entries(self) -> int:
        """Maximum ring-buffer capacity (default 50)."""
        return self._max_entries

    def _init_sqlite(self, conn: sqlite3.Connection) -> None:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS undo_journal (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                action_id TEXT NOT NULL UNIQUE,
                timestamp TEXT NOT NULL,
                hwnd INTEGER,
                window_title TEXT NOT NULL,
                action_type TEXT NOT NULL,
                reversible INTEGER NOT NULL,
                inverse_payload TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                undone INTEGER NOT NULL DEFAULT 0,
                undone_at TEXT
            )
            """
        )
        conn.commit()

    def _load_from_sqlite(self, conn: sqlite3.Connection) -> None:
        rows = conn.execute(
            """
            SELECT action_id, timestamp, hwnd, window_title, action_type,
                   reversible, inverse_payload, summary, undone, undone_at
            FROM undo_journal
            ORDER BY seq DESC
            LIMIT ?
            """,
            (self._max_entries,),
        ).fetchall()
        for row in reversed(rows):
            raw_payload = row[6] or "{}"
            try:
                payload = json.loads(raw_payload)
                if not isinstance(payload, dict):
                    payload = {"value": payload}
            except json.JSONDecodeError as exc:
                logger.warning("undo_journal.corrupt_payload action_id=%s err=%s", row[0], exc)
                payload = {}
            self._entries.append(
                UndoEntry(
                    action_id=str(row[0]),
                    timestamp=str(row[1]),
                    hwnd=int(row[2]) if row[2] is not None else None,
                    window_title=str(row[3] or ""),
                    action_type=str(row[4]),
                    reversible=bool(row[5]),
                    inverse_payload=payload,
                    summary=str(row[7] or ""),
                    undone=bool(row[8]),
                    undone_at=str(row[9]) if row[9] is not None else None,
                )
            )

    def _persist_insert(self, entry: UndoEntry) -> None:
        if self._db_conn is None:
            return
        with self._lock:
            self._db_conn.execute(
                """
                INSERT INTO undo_journal (
                    action_id, timestamp, hwnd, window_title, action_type,
                    reversible, inverse_payload, summary, undone, undone_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.action_id,
                    entry.timestamp,
                    entry.hwnd,
                    entry.window_title,
                    entry.action_type,
                    1 if entry.reversible else 0,
                    json.dumps(entry.inverse_payload, ensure_ascii=False),
                    entry.summary,
                    1 if entry.undone else 0,
                    entry.undone_at,
                ),
            )
            self._db_conn.execute(
                """
                DELETE FROM undo_journal
                WHERE seq NOT IN (
                    SELECT seq FROM undo_journal ORDER BY seq DESC LIMIT ?
                )
                """,
                (self._max_entries,),
            )
            self._db_conn.commit()

    def _persist_mark_undone(self, action_id: str, undone_at: str) -> None:
        if self._db_conn is None:
            return
        with self._lock:
            self._db_conn.execute(
                "UPDATE undo_journal SET undone = 1, undone_at = ? WHERE action_id = ?",
                (undone_at, action_id),
            )
            self._db_conn.commit()

    def close(self) -> None:
        """Close underlying SQLite connection if configured."""
        with self._lock:
            if self._db_conn is not None:
                with contextlib.suppress(sqlite3.Error):
                    self._db_conn.close()
                self._db_conn = None

    def register_handler(self, action_type: str, handler: UndoHandler) -> None:
        """Register or replace an undo callback for `action_type` (or `setting:<key>`)."""
        key = action_type.strip().lower()
        if not key:
            raise ValueError("action_type cannot be empty.")
        with self._lock:
            self._handlers[key] = handler

    def record(
        self,
        *,
        action_type: str,
        hwnd: int | None = None,
        window_title: str = "",
        reversible: bool = True,
        inverse_payload: Mapping[str, Any] | None = None,
        action_id: str | None = None,
        timestamp: str | None = None,
        summary: str = "",
    ) -> UndoEntry:
        """Append an executed action to the bounded ring buffer (and SQLite if enabled)."""
        norm_type = action_type.strip().lower()
        if not norm_type:
            raise ValueError("action_type cannot be empty.")
        payload = _sanitize_json_payload(inverse_payload)
        is_reversible = bool(reversible)
        if norm_type in IRREVERSIBLE_ACTION_TYPES or bool(payload.get("irreversible")):
            is_reversible = False

        entry = UndoEntry(
            action_id=action_id or uuid.uuid4().hex,
            timestamp=timestamp or self._now_fn().isoformat(),
            hwnd=int(hwnd) if hwnd is not None else None,
            window_title=str(window_title or ""),
            action_type=norm_type,
            reversible=is_reversible,
            inverse_payload=payload,
            summary=str(summary or ""),
            undone=False,
            undone_at=None,
        )
        with self._lock:
            self._entries.append(entry)
            self._persist_insert(entry)
        return entry

    def record_desktop_action(
        self,
        action: DesktopAction,
        *,
        reversible: bool | None = None,
        inverse_payload: Mapping[str, Any] | None = None,
        action_id: str | None = None,
        summary: str = "",
    ) -> UndoEntry:
        """Record an executed `DesktopAction` with safe defaults and password redaction."""
        norm_type = action.action_type.strip().lower()
        payload: dict[str, Any] = dict(inverse_payload or {})
        eff_reversible = True if reversible is None else bool(reversible)

        if action.is_password:
            eff_reversible = False
            payload.pop("char_count", None)
            payload.pop("text", None)
        elif norm_type in _TYPED_TEXT_ACTIONS and "char_count" not in payload:
            payload["char_count"] = len(action.value or "")

        return self.record(
            action_type=norm_type,
            hwnd=action.hwnd,
            window_title=action.window_title,
            reversible=eff_reversible,
            inverse_payload=payload,
            action_id=action_id,
            summary=summary or action.label,
        )

    def list_entries(
        self,
        limit: int | None = None,
        *,
        newest_first: bool = True,
        include_undone: bool = True,
    ) -> list[UndoEntry]:
        """Return bounded journal entries (newest-first by default)."""
        with self._lock:
            items = list(self._entries)
        if not include_undone:
            items = [e for e in items if not e.undone]
        if newest_first:
            items.reverse()
        if limit is not None and limit >= 0:
            items = items[:limit]
        return items

    def get(self, action_id: str) -> UndoEntry | None:
        """Look up an entry by `action_id`."""
        with self._lock:
            for entry in reversed(self._entries):
                if entry.action_id == action_id:
                    return entry
        return None

    def peek_latest(self) -> UndoEntry | None:
        """Return the most recent not-yet-undone entry, or `None` if empty."""
        with self._lock:
            for entry in reversed(self._entries):
                if not entry.undone:
                    return entry
        return None

    def clear(self) -> int:
        """Clear all entries from memory and SQLite (if configured)."""
        with self._lock:
            count = len(self._entries)
            self._entries.clear()
            if self._db_conn is not None:
                self._db_conn.execute("DELETE FROM undo_journal")
                self._db_conn.commit()
            return count

    def _mark_undone(self, action_id: str) -> UndoEntry | None:
        undone_at = self._now_fn().isoformat()
        with self._lock:
            updated: UndoEntry | None = None
            new_items: list[UndoEntry] = []
            for entry in self._entries:
                if entry.action_id == action_id:
                    updated = UndoEntry(
                        action_id=entry.action_id,
                        timestamp=entry.timestamp,
                        hwnd=entry.hwnd,
                        window_title=entry.window_title,
                        action_type=entry.action_type,
                        reversible=entry.reversible,
                        inverse_payload=entry.inverse_payload,
                        summary=entry.summary,
                        undone=True,
                        undone_at=undone_at,
                    )
                    new_items.append(updated)
                else:
                    new_items.append(entry)
            self._entries = deque(new_items, maxlen=self._max_entries)
            self._persist_mark_undone(action_id, undone_at)
            return updated

    def _verify_target_window(self, entry: UndoEntry) -> UndoResult | None:
        if entry.hwnd is None and not entry.window_title:
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=entry.reversible,
                error_code="WINDOW_UNVERIFIED",
                message=(
                    f"Cannot verify target window for '{entry.action_type}': "
                    "no hwnd or window_title recorded."
                ),
                entry=entry,
            )
        fg_hwnd, fg_title = self._get_fg_fn()
        if entry.hwnd is not None and (fg_hwnd is None or int(fg_hwnd) != int(entry.hwnd)):
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=entry.reversible,
                error_code="WINDOW_MISMATCH",
                message=(
                    f"Target window changed (expected hwnd={entry.hwnd} "
                    f"'{entry.window_title}', active hwnd={fg_hwnd} '{fg_title}')."
                ),
                entry=entry,
            )
        if entry.window_title:
            expected_norm = _normalize_title_for_match(entry.window_title)
            actual_norm = _normalize_title_for_match(fg_title or "")
            if not actual_norm or actual_norm != expected_norm:
                return UndoResult(
                    ok=False,
                    action_id=entry.action_id,
                    action_type=entry.action_type,
                    reversible=entry.reversible,
                    error_code="WINDOW_MISMATCH",
                    message=(
                        f"Target window title changed (expected '{entry.window_title}', "
                        f"active '{fg_title}')."
                    ),
                    entry=entry,
                )
        return None

    async def _undo_typed_text(self, entry: UndoEntry) -> UndoResult:
        strategy = str(entry.inverse_payload.get("strategy") or "backspace").strip().lower()
        raw_count = entry.inverse_payload.get("char_count", 0)
        try:
            char_count = int(raw_count)
        except (TypeError, ValueError):
            char_count = -1

        if strategy not in {"backspace", "ctrl_z"}:
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=entry.reversible,
                error_code="INVALID_INVERSE_PAYLOAD",
                message=f"Unsupported typed-text undo strategy '{strategy}'.",
                entry=entry,
            )
        if strategy == "backspace" and (char_count <= 0 or char_count > MAX_BACKSPACE_COUNT):
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=entry.reversible,
                error_code="INVALID_INVERSE_PAYLOAD",
                message=f"Invalid character count ({char_count}) for typed-text undo.",
                entry=entry,
            )

        mismatch = self._verify_target_window(entry)
        if mismatch is not None:
            return mismatch

        if strategy == "ctrl_z":
            await _maybe_await(self._send_hotkey_fn("ctrl+z"))
            updated = self._mark_undone(entry.action_id)
            return UndoResult(
                ok=True,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=True,
                message=f"Sent Ctrl+Z to '{entry.window_title or entry.hwnd}'.",
                entry=updated,
                details={"strategy": "ctrl_z"},
            )

        if self._send_backspaces_fn is not None:
            await _maybe_await(self._send_backspaces_fn(char_count))
        else:
            for _ in range(char_count):
                await _maybe_await(self._send_hotkey_fn("backspace"))

        updated = self._mark_undone(entry.action_id)
        return UndoResult(
            ok=True,
            action_id=entry.action_id,
            action_type=entry.action_type,
            reversible=True,
            message=(
                f"Undid {char_count} typed character(s) in "
                f"'{entry.window_title or entry.hwnd}'."
            ),
            entry=updated,
            details={"strategy": "backspace", "char_count": char_count},
        )

    def _undo_file_move(self, entry: UndoEntry) -> UndoResult:
        if self._workspace_dir is None:
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=entry.reversible,
                error_code="WORKSPACE_UNCONFIGURED",
                message="Workspace directory is not configured for file move undo.",
                entry=entry,
            )
        src_rel = str(entry.inverse_payload.get("src") or "").strip()
        dst_rel = str(entry.inverse_payload.get("dst") or "").strip()
        if not src_rel or not dst_rel:
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=entry.reversible,
                error_code="INVALID_INVERSE_PAYLOAD",
                message="File move undo requires non-empty 'src' and 'dst' workspace paths.",
                entry=entry,
            )

        try:
            _root_src, src_path, src_parts = resolve_jailed_relative_path(
                self._workspace_dir, src_rel, block_protected=True
            )
            _root_dst, dst_path, dst_parts = resolve_jailed_relative_path(
                self._workspace_dir, dst_rel, block_protected=True
            )
        except PathJailViolation as exc:
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=entry.reversible,
                error_code=exc.code,
                message=exc.message,
                entry=entry,
            )

        if not dst_path.exists():
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=entry.reversible,
                error_code="UNDO_TARGET_MISSING",
                message=f"Moved path '{'/'.join(dst_parts)}' no longer exists.",
                entry=entry,
            )
        if src_path.exists():
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=entry.reversible,
                error_code="UNDO_CONFLICT",
                message=f"Refusing to overwrite existing '{'/'.join(src_parts)}'.",
                entry=entry,
            )

        try:
            src_path.parent.mkdir(parents=True, exist_ok=True)
            dst_path.rename(src_path)
        except OSError as exc:
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=entry.reversible,
                error_code="WORKSPACE_IO_ERROR",
                message=f"Failed to restore '{'/'.join(src_parts)}': {exc}",
                entry=entry,
            )

        updated = self._mark_undone(entry.action_id)
        return UndoResult(
            ok=True,
            action_id=entry.action_id,
            action_type=entry.action_type,
            reversible=True,
            message=f"Moved '{'/'.join(dst_parts)}' back to '{'/'.join(src_parts)}'.",
            entry=updated,
            details={"src": "/".join(src_parts), "dst": "/".join(dst_parts)},
        )

    def _undo_soft_trash(self, entry: UndoEntry) -> UndoResult:
        if self._workspace_dir is None or self._trash_dir is None:
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=entry.reversible,
                error_code="WORKSPACE_UNCONFIGURED",
                message="Workspace/trash directories are not configured for restore.",
                entry=entry,
            )
        src_rel = str(entry.inverse_payload.get("src") or "").strip()
        trash_rel = str(
            entry.inverse_payload.get("trash_path") or entry.inverse_payload.get("dst") or ""
        ).strip()
        if not src_rel or not trash_rel:
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=entry.reversible,
                error_code="INVALID_INVERSE_PAYLOAD",
                message="Soft-trash restore requires 'src' and 'trash_path'.",
                entry=entry,
            )

        try:
            _ws_root, src_path, src_parts = resolve_jailed_relative_path(
                self._workspace_dir, src_rel, block_protected=True
            )
            _tr_root, trashed_path, tr_parts = resolve_jailed_relative_path(
                self._trash_dir, trash_rel, block_protected=False
            )
        except PathJailViolation as exc:
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=entry.reversible,
                error_code=exc.code,
                message=exc.message,
                entry=entry,
            )

        if not trashed_path.exists() or not trashed_path.is_file():
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=entry.reversible,
                error_code="UNDO_TARGET_MISSING",
                message=f"Trashed item '{'/'.join(tr_parts)}' not found in trash.",
                entry=entry,
            )
        if src_path.exists():
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=entry.reversible,
                error_code="UNDO_CONFLICT",
                message=f"Refusing to overwrite existing '{'/'.join(src_parts)}'.",
                entry=entry,
            )

        try:
            src_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                trashed_path.rename(src_path)
            except OSError:
                shutil.move(str(trashed_path), str(src_path))
        except OSError as exc:
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=entry.reversible,
                error_code="WORKSPACE_IO_ERROR",
                message=f"Failed to restore '{'/'.join(src_parts)}' from trash: {exc}",
                entry=entry,
            )

        updated = self._mark_undone(entry.action_id)
        return UndoResult(
            ok=True,
            action_id=entry.action_id,
            action_type=entry.action_type,
            reversible=True,
            message=f"Restored '{'/'.join(src_parts)}' from trash.",
            entry=updated,
            details={"src": "/".join(src_parts), "trash_path": "/".join(tr_parts)},
        )

    async def _undo_browser(self, entry: UndoEntry) -> UndoResult:
        prev_url = str(
            entry.inverse_payload.get("previous_url") or entry.inverse_payload.get("url") or ""
        ).strip()
        if prev_url and not _is_safe_http_url(prev_url):
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=entry.reversible,
                error_code="INVALID_URL",
                message=f"Refusing unsafe browser undo URL '{prev_url}'.",
                entry=entry,
            )

        if entry.action_type in _BROWSER_NAV_ACTIONS:
            if not prev_url:
                return UndoResult(
                    ok=False,
                    action_id=entry.action_id,
                    action_type=entry.action_type,
                    reversible=entry.reversible,
                    error_code="INVALID_INVERSE_PAYLOAD",
                    message="Browser navigation undo requires 'previous_url'.",
                    entry=entry,
                )
            if self._goto_url_fn is None:
                return UndoResult(
                    ok=False,
                    action_id=entry.action_id,
                    action_type=entry.action_type,
                    reversible=entry.reversible,
                    error_code="HANDLER_UNAVAILABLE",
                    message="No browser navigation handler configured.",
                    entry=entry,
                )
            await _maybe_await(self._goto_url_fn(prev_url))
            updated = self._mark_undone(entry.action_id)
            return UndoResult(
                ok=True,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=True,
                message=f"Navigated back to {prev_url}.",
                entry=updated,
                details={"previous_url": prev_url},
            )

        # browser_tab_close / close_tab
        use_hotkey = bool(entry.inverse_payload.get("use_hotkey", False))
        if self._reopen_tab_fn is not None and not use_hotkey:
            await _maybe_await(self._reopen_tab_fn(prev_url or None))
            updated = self._mark_undone(entry.action_id)
            return UndoResult(
                ok=True,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=True,
                message=f"Reopened closed browser tab ({prev_url or 'last tab'}).",
                entry=updated,
                details={"previous_url": prev_url or None},
            )

        if use_hotkey or (
            self._goto_url_fn is None and (entry.hwnd is not None or entry.window_title)
        ):
            mismatch = self._verify_target_window(entry)
            if mismatch is not None:
                return mismatch
            await _maybe_await(self._send_hotkey_fn("ctrl+shift+t"))
            updated = self._mark_undone(entry.action_id)
            return UndoResult(
                ok=True,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=True,
                message="Sent Ctrl+Shift+T to reopen closed browser tab.",
                entry=updated,
                details={"strategy": "ctrl+shift+t", "previous_url": prev_url or None},
            )

        if self._goto_url_fn is not None and prev_url:
            await _maybe_await(self._goto_url_fn(prev_url))
            updated = self._mark_undone(entry.action_id)
            return UndoResult(
                ok=True,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=True,
                message=f"Reopened URL {prev_url}.",
                entry=updated,
                details={"previous_url": prev_url},
            )

        return UndoResult(
            ok=False,
            action_id=entry.action_id,
            action_type=entry.action_type,
            reversible=entry.reversible,
            error_code="HANDLER_UNAVAILABLE",
            message="No browser reopen/navigation handler or verified window configured.",
            entry=entry,
        )

    def _resolve_registered_handler(self, entry: UndoEntry) -> UndoHandler | None:
        with self._lock:
            if entry.action_type in self._handlers:
                return self._handlers[entry.action_type]
            alias = _SETTING_ALIASES.get(entry.action_type)
            if alias and alias in self._handlers:
                return self._handlers[alias]
            setting_key = str(entry.inverse_payload.get("setting_key") or "").strip().lower()
            if setting_key:
                for candidate in (f"setting:{setting_key}", setting_key):
                    if candidate in self._handlers:
                        return self._handlers[candidate]
        return None

    async def _execute_undo(self, entry: UndoEntry) -> UndoResult:
        if not entry.reversible or entry.action_type in IRREVERSIBLE_ACTION_TYPES:
            return UndoResult(
                ok=False,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=False,
                error_code="IRREVERSIBLE_ACTION",
                message=(
                    f"Cannot undo '{entry.action_type}': external send or destructive action "
                    "is irreversible."
                ),
                entry=entry,
            )

        custom_handler = self._resolve_registered_handler(entry)
        if custom_handler is not None:
            try:
                out = await _maybe_await(custom_handler(entry))
            except Exception as exc:
                logger.warning(
                    "undo_journal.handler_failed action_id=%s type=%s err=%s",
                    entry.action_id,
                    entry.action_type,
                    exc,
                )
                return UndoResult(
                    ok=False,
                    action_id=entry.action_id,
                    action_type=entry.action_type,
                    reversible=entry.reversible,
                    error_code="UNDO_HANDLER_FAILED",
                    message=f"Failed to undo '{entry.action_type}': {exc}",
                    entry=entry,
                )
            updated = self._mark_undone(entry.action_id)
            return UndoResult(
                ok=True,
                action_id=entry.action_id,
                action_type=entry.action_type,
                reversible=True,
                message=f"Undid '{entry.action_type}'.",
                entry=updated,
                details={"output": out} if out is not None else {},
            )

        if entry.action_type in _TYPED_TEXT_ACTIONS:
            return await self._undo_typed_text(entry)
        if entry.action_type in _FILE_MOVE_ACTIONS:
            return self._undo_file_move(entry)
        if entry.action_type in _SOFT_TRASH_ACTIONS:
            return self._undo_soft_trash(entry)
        if entry.action_type in (_BROWSER_NAV_ACTIONS | _BROWSER_TAB_CLOSE_ACTIONS):
            return await self._undo_browser(entry)

        kind_hint = (
            "setting/toggle" if entry.action_type in _SETTING_ACTIONS else entry.action_type
        )
        return UndoResult(
            ok=False,
            action_id=entry.action_id,
            action_type=entry.action_type,
            reversible=entry.reversible,
            error_code="HANDLER_UNAVAILABLE",
            message=f"No undo handler registered for {kind_hint} ('{entry.action_type}').",
            entry=entry,
        )

    async def undo_last(self) -> UndoResult:
        """Undo the most recent non-undone entry (refusing irreversible actions)."""
        target = self.peek_latest()
        if target is None:
            return UndoResult(
                ok=False,
                error_code="NOTHING_TO_UNDO",
                message="Nothing to undo.",
            )
        return await self._execute_undo(target)

    async def undo_entry(self, action_id: str) -> UndoResult:
        """Undo a specific journal entry by `action_id`."""
        target = self.get(action_id)
        if target is None:
            return UndoResult(
                ok=False,
                action_id=action_id,
                error_code="ENTRY_NOT_FOUND",
                message=f"Undo entry '{action_id}' not found.",
            )
        if target.undone:
            return UndoResult(
                ok=False,
                action_id=action_id,
                action_type=target.action_type,
                reversible=target.reversible,
                error_code="ALREADY_UNDONE",
                message=f"Action '{action_id}' was already undone.",
                entry=target,
            )
        return await self._execute_undo(target)


__all__ = [
    "DEFAULT_MAX_UNDO_ENTRIES",
    "IRREVERSIBLE_ACTION_TYPES",
    "MAX_BACKSPACE_COUNT",
    "UndoEntry",
    "UndoHandler",
    "UndoJournal",
    "UndoResult",
    "get_foreground_window_info",
]
