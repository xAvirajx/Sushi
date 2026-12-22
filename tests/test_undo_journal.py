"""TDD tests for Phase 6A UndoJournal (ring buffer, SQLite, Win32/file/browser/settings)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sushi.body.modes import DesktopAction


async def test_undo_journal_ring_buffer_bounded_50() -> None:
    """UndoJournal keeps at most max_entries (default 50) in a bounded ring buffer."""
    from sushi.body.undo_journal import DEFAULT_MAX_UNDO_ENTRIES, UndoJournal

    assert DEFAULT_MAX_UNDO_ENTRIES == 50
    journal = UndoJournal()
    assert journal.max_entries == 50

    for idx in range(60):
        entry = journal.record(
            action_type="set_volume",
            hwnd=100 + idx,
            window_title=f"Win {idx}",
            reversible=True,
            inverse_payload={"previous_value": idx},
        )
        assert entry.action_id
        assert entry.timestamp
        assert entry.hwnd == 100 + idx
        assert entry.window_title == f"Win {idx}"
        assert entry.action_type == "set_volume"
        assert entry.reversible is True
        assert entry.inverse_payload == {"previous_value": idx}

    entries = journal.list_entries(newest_first=False)
    assert len(entries) == 50
    assert entries[0].inverse_payload["previous_value"] == 10
    assert entries[-1].inverse_payload["previous_value"] == 59


async def test_undo_journal_sqlite_persistence_and_eviction(tmp_path: Path) -> None:
    """Optional SQLite-backed ring buffer persists entries, prunes old rows, and records undone."""
    from sushi.body.undo_journal import UndoJournal

    db_path = tmp_path / "undo.db"
    vol_box = [80]

    j1 = UndoJournal(max_entries=3, db_path=db_path)
    try:
        for val in (10, 20, 30, 40, 50):
            j1.record(
                action_type="set_volume",
                reversible=True,
                inverse_payload={"previous_value": val},
            )
        assert len(j1.list_entries()) == 3
    finally:
        j1.close()

    j2 = UndoJournal(
        max_entries=3,
        db_path=db_path,
        handlers={
            "set_volume": lambda entry: vol_box.__setitem__(
                0, int(entry.inverse_payload["previous_value"])
            )
        },
    )
    try:
        loaded = j2.list_entries(newest_first=False)
        assert [e.inverse_payload["previous_value"] for e in loaded] == [30, 40, 50]
        res = await j2.undo_last()
        assert res.ok is True
        assert vol_box[0] == 50
    finally:
        j2.close()

    j3 = UndoJournal(max_entries=3, db_path=db_path)
    try:
        reloaded = j3.list_entries(newest_first=False)
        assert [e.undone for e in reloaded] == [False, False, True]
    finally:
        j3.close()


async def test_undo_typed_text_verifies_window_before_backspace_and_ctrl_z() -> None:
    """Typed text undo verifies foreground hwnd/title before Backspace x N or Ctrl+Z."""
    from sushi.body.undo_journal import UndoJournal

    fg_state: list[tuple[int | None, str]] = [(202, "Slack - General")]
    sent_hotkeys: list[str] = []

    journal = UndoJournal(
        get_foreground_window_fn=lambda: fg_state[0],
        send_hotkey_fn=lambda k: sent_hotkeys.append(k) or f"sent:{k}",
    )

    e1 = journal.record(
        action_type="send_win32_text",
        hwnd=101,
        window_title="Untitled - Notepad",
        reversible=True,
        inverse_payload={"char_count": 4},
    )

    # 1. Foreground hwnd mismatch -> refuse cleanly
    res_mismatch_hwnd = await journal.undo_last()
    assert res_mismatch_hwnd.ok is False
    assert res_mismatch_hwnd.error_code == "WINDOW_MISMATCH"
    assert sent_hotkeys == []
    assert journal.get(e1.action_id) is not None
    assert journal.get(e1.action_id).undone is False  # type: ignore[union-attr]

    # 2. Same hwnd, different window title -> refuse cleanly
    fg_state[0] = (101, "1Password - Vault")
    res_mismatch_title = await journal.undo_last()
    assert res_mismatch_title.ok is False
    assert res_mismatch_title.error_code == "WINDOW_MISMATCH"
    assert sent_hotkeys == []

    # 3. Matching hwnd + Notepad dirty title (* prefix) -> sends Backspace x 4
    fg_state[0] = (101, "*Untitled - Notepad")
    res_ok = await journal.undo_last()
    assert res_ok.ok is True
    assert sent_hotkeys == ["backspace", "backspace", "backspace", "backspace"]

    # 4. Ctrl+Z strategy when specified
    sent_hotkeys.clear()
    journal.record(
        action_type="send_win32_text",
        hwnd=101,
        window_title="Untitled - Notepad",
        reversible=True,
        inverse_payload={"char_count": 12, "strategy": "ctrl_z"},
    )
    fg_state[0] = (101, "Untitled - Notepad")
    res_ctrl_z = await journal.undo_last()
    assert res_ctrl_z.ok is True
    assert sent_hotkeys == ["ctrl+z"]


async def test_undo_file_move_and_soft_trash_within_path_jail(tmp_path: Path) -> None:
    """File move/rename and soft-trash restore strictly respect path_jail.py bounds."""
    from sushi.body.undo_journal import UndoJournal

    ws = tmp_path / "workspace"
    trash = tmp_path / "trash"
    (ws / "notes").mkdir(parents=True)
    trash.mkdir(parents=True)

    journal = UndoJournal(workspace_dir=ws, trash_dir=trash)

    # 1. File move/rename restore
    moved_file = ws / "notes" / "renamed.txt"
    moved_file.write_text("hello world", encoding="utf-8")
    journal.record(
        action_type="file_move",
        reversible=True,
        inverse_payload={"src": "notes/original.txt", "dst": "notes/renamed.txt"},
    )
    res_move = await journal.undo_last()
    assert res_move.ok is True
    assert (ws / "notes" / "original.txt").read_text(encoding="utf-8") == "hello world"
    assert not moved_file.exists()

    # 2. Conflict check refuses to overwrite an existing file at src
    (ws / "notes" / "renamed.txt").write_text("new", encoding="utf-8")
    journal.record(
        action_type="file_rename",
        reversible=True,
        inverse_payload={"src": "notes/original.txt", "dst": "notes/renamed.txt"},
    )
    res_conflict = await journal.undo_last()
    assert res_conflict.ok is False
    assert res_conflict.error_code == "UNDO_CONFLICT"
    assert (ws / "notes" / "original.txt").read_text(encoding="utf-8") == "hello world"

    # 3. Path jail blocks traversal, absolute paths, and protected files
    e_traversal = journal.record(
        action_type="file_move",
        reversible=True,
        inverse_payload={"src": "../outside.txt", "dst": "notes/renamed.txt"},
    )
    res_traversal = await journal.undo_entry(e_traversal.action_id)
    assert res_traversal.ok is False
    assert res_traversal.error_code in {"WORKSPACE_ESCAPE", "INVALID_NAME"}

    e_escape = journal.record(
        action_type="file_move",
        reversible=True,
        inverse_payload={"src": "C:/outside.txt", "dst": "notes/renamed.txt"},
    )
    res_escape = await journal.undo_entry(e_escape.action_id)
    assert res_escape.ok is False
    assert res_escape.error_code == "WORKSPACE_ESCAPE"

    e_prot = journal.record(
        action_type="file_move",
        reversible=True,
        inverse_payload={"src": ".env", "dst": "notes/renamed.txt"},
    )
    res_prot = await journal.undo_entry(e_prot.action_id)
    assert res_prot.ok is False
    assert res_prot.error_code == "SENSITIVE_PATH"

    # 4. Soft-trashed file in data/trash/ restores into workspace
    trashed = trash / "20261218_draft.txt"
    trashed.write_text("restorable draft", encoding="utf-8")
    e_trash = journal.record(
        action_type="file_soft_delete",
        reversible=True,
        inverse_payload={"src": "notes/draft.txt", "trash_path": "20261218_draft.txt"},
    )
    res_trash = await journal.undo_entry(e_trash.action_id)
    assert res_trash.ok is True
    assert (ws / "notes" / "draft.txt").read_text(encoding="utf-8") == "restorable draft"
    assert not trashed.exists()


async def test_undo_browser_navigation_and_tab_close() -> None:
    """Browser navigation and tab close undo call goto_url / reopen_tab / Ctrl+Shift+T safely."""
    from sushi.body.undo_journal import UndoJournal

    navigated: list[str] = []
    reopened: list[str | None] = []
    hotkeys: list[str] = []
    fg_state: list[tuple[int | None, str]] = [(505, "Microsoft Edge")]

    async def _goto(url: str) -> str:
        navigated.append(url)
        return url

    journal = UndoJournal(
        get_foreground_window_fn=lambda: fg_state[0],
        send_hotkey_fn=lambda k: hotkeys.append(k) or k,
        goto_url_fn=_goto,
        reopen_tab_fn=lambda url: reopened.append(url) or (url or "reopened"),
    )

    # 1. Browser navigation back to safe URL
    journal.record(
        action_type="browser_navigate",
        reversible=True,
        inverse_payload={"previous_url": "https://example.com/page1"},
    )
    res_nav = await journal.undo_last()
    assert res_nav.ok is True
    assert navigated == ["https://example.com/page1"]

    # 2. Unsafe javascript: URL blocked fail-closed
    e_bad = journal.record(
        action_type="browser_navigate",
        reversible=True,
        inverse_payload={"previous_url": "javascript:alert(1)"},
    )
    res_bad = await journal.undo_entry(e_bad.action_id)
    assert res_bad.ok is False
    assert res_bad.error_code == "INVALID_URL"

    # 3. Tab close via reopen_tab_fn
    e_tab = journal.record(
        action_type="browser_tab_close",
        reversible=True,
        inverse_payload={"previous_url": "https://docs.python.org/3/"},
    )
    res_tab = await journal.undo_entry(e_tab.action_id)
    assert res_tab.ok is True
    assert reopened == ["https://docs.python.org/3/"]

    # 4. Tab close via Ctrl+Shift+T hotkey when no reopen_tab_fn is set
    j_hk = UndoJournal(
        get_foreground_window_fn=lambda: fg_state[0],
        send_hotkey_fn=lambda k: hotkeys.append(k) or k,
    )
    j_hk.record(
        action_type="browser_tab_close",
        hwnd=505,
        window_title="Microsoft Edge",
        reversible=True,
        inverse_payload={"previous_url": "https://example.com", "use_hotkey": True},
    )
    fg_state[0] = (999, "Notepad")
    res_hk_fail = await j_hk.undo_last()
    assert res_hk_fail.ok is False
    assert res_hk_fail.error_code == "WINDOW_MISMATCH"
    assert hotkeys == []

    fg_state[0] = (505, "Microsoft Edge")
    res_hk_ok = await j_hk.undo_last()
    assert res_hk_ok.ok is True
    assert hotkeys == ["ctrl+shift+t"]


async def test_undo_settings_and_toggles_via_handler_registry() -> None:
    """Volume, mute, theme, and execution mode restore prior values via handler registry."""
    from sushi.body.undo_journal import UndoJournal

    state: dict[str, Any] = {
        "volume": 80,
        "muted": True,
        "theme": {"accent": "rust", "appearance": "light", "reduce_transparency": True},
        "mode": "drive",
    }

    journal = UndoJournal()
    journal.register_handler(
        "set_volume",
        lambda e: state.__setitem__("volume", e.inverse_payload["previous_value"]),
    )
    journal.register_handler(
        "set_mute",
        lambda e: state.__setitem__("muted", e.inverse_payload["previous_value"]),
    )
    journal.register_handler(
        "set_ui_theme",
        lambda e: state.__setitem__("theme", e.inverse_payload["previous_value"]),
    )
    journal.register_handler(
        "set_execution_mode",
        lambda e: state.__setitem__("mode", e.inverse_payload["previous_value"]),
    )

    journal.record(
        action_type="set_volume",
        reversible=True,
        inverse_payload={"previous_value": 45},
    )
    journal.record(
        action_type="mute",
        reversible=True,
        inverse_payload={"previous_value": False},
    )
    journal.record(
        action_type="set_ui_theme",
        reversible=True,
        inverse_payload={
            "previous_value": {
                "accent": "teal",
                "appearance": "dark",
                "reduce_transparency": False,
            }
        },
    )
    journal.record(
        action_type="set_execution_mode",
        reversible=True,
        inverse_payload={"previous_value": "background"},
    )

    assert (await journal.undo_last()).ok is True
    assert state["mode"] == "background"
    assert (await journal.undo_last()).ok is True
    assert state["theme"] == {"accent": "teal", "appearance": "dark", "reduce_transparency": False}
    assert (await journal.undo_last()).ok is True
    assert state["muted"] is False
    assert (await journal.undo_last()).ok is True
    assert state["volume"] == 45
    res_empty = await journal.undo_last()
    assert res_empty.ok is False
    assert res_empty.error_code == "NOTHING_TO_UNDO"


async def test_undo_refuses_irreversible_external_sends_and_hard_deletes() -> None:
    """External sends (email/WhatsApp/payment) and hard deletes are irreversible and refused."""
    from sushi.body.undo_journal import UndoJournal

    fg_state = (101, "Notepad")
    hotkeys: list[str] = []
    journal = UndoJournal(
        get_foreground_window_fn=lambda: fg_state,
        send_hotkey_fn=lambda k: hotkeys.append(k),
    )

    # Prior reversible action should NOT be silently undone behind an irreversible one!
    journal.record(
        action_type="send_win32_text",
        hwnd=101,
        window_title="Notepad",
        reversible=True,
        inverse_payload={"char_count": 3},
    )

    for action_type in ("whatsapp_send", "gmail_send", "payment", "delete_file"):
        entry = journal.record(
            action_type=action_type,
            reversible=True,  # Even if caller mistakenly passes True, journal enforces False
            inverse_payload={"target": "external"},
        )
        assert entry.reversible is False

        res = await journal.undo_last()
        assert res.ok is False
        assert res.reversible is False
        assert res.error_code == "IRREVERSIBLE_ACTION"
        assert action_type in res.message
        assert hotkeys == []


async def test_undo_record_desktop_action_helper() -> None:
    """record_desktop_action populates hwnd/window_title/char_count and marks passwords unsafe."""
    from sushi.body.undo_journal import UndoJournal

    journal = UndoJournal()
    typed = DesktopAction(
        action_type="type_text",
        hwnd=777,
        window_title="Notes",
        value="hello!",
    )
    e1 = journal.record_desktop_action(typed)
    assert e1.hwnd == 777
    assert e1.window_title == "Notes"
    assert e1.reversible is True
    assert e1.inverse_payload["char_count"] == 6

    pw = DesktopAction(
        action_type="type_text",
        hwnd=888,
        window_title="Login",
        value="super-secret",
        is_password=True,
    )
    e2 = journal.record_desktop_action(pw)
    assert e2.reversible is False
    assert "char_count" not in e2.inverse_payload
