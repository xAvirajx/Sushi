"""Deterministic native 1-call WhatsApp Desktop automation (Windows UIA + SendInput)."""

from __future__ import annotations

import contextlib
import difflib
import logging
import re
import sys
import time
from collections.abc import Callable, Sequence
from typing import Any

from sushi.body.os_primitives import (
    OSPrimitiveError,
    click_mouse_win32,
    find_matching_window,
    focus_window_by_title,
    launch_allowlisted_app,
    read_clipboard,
    resolve_windows_app,
    send_win32_hotkey,
    write_clipboard,
)

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"
_DEFAULT_READY_TIMEOUT_S = 6.0
_SEARCH_SETTLE_S = 0.7
_CHAT_OPEN_SETTLE_S = 0.35
_SEND_VERIFY_SETTLE_S = 0.5
_SEARCH_CONTROL_TYPES = frozenset({"edit", "textbox", "combobox", "document"})
_ROW_CONTROL_TYPES = frozenset({"listitem", "button", "dataitem", "hyperlink", "group", "text"})
_COMPOSER_HINTS = ("type a message", "write a message", "message", "compose")
_SEARCH_HINTS = ("search", "new chat", "find")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", (text or "").casefold())).strip()


def _tokens(text: str) -> list[str]:
    return [tok for tok in _norm(text).split() if tok]


def _recipient_match_score(recipient: str, candidate_text: str) -> int:
    """Return match score (>0) if candidate text matches recipient, else 0."""
    rec_norm = _norm(recipient)
    cand_norm = _norm(candidate_text)
    if not rec_norm or not cand_norm:
        return 0
    if cand_norm == rec_norm:
        return 100
    if cand_norm.startswith(rec_norm):
        return 85
    if rec_norm in cand_norm:
        return 70
    rec_toks = _tokens(recipient)
    cand_toks = set(_tokens(candidate_text))
    if rec_toks and all(tok in cand_toks for tok in rec_toks):
        return 60
    # Match compact alphanumeric strings (e.g. "upkatta" vs "UP KATTAA 🔫").
    rec_compact = re.sub(r"[^a-z0-9]+", "", rec_norm)
    cand_compact = re.sub(r"[^a-z0-9]+", "", cand_norm)
    if len(rec_compact) >= 3 and len(cand_compact) >= 3:
        if rec_compact == cand_compact:
            return 95
        if rec_compact in cand_compact:
            return 80
        # Strip leading "contact info " label from WhatsApp header buttons
        stripped_cand = re.sub(r"^contactinfo", "", cand_compact)
        if stripped_cand and rec_compact in stripped_cand:
            return 78
        ratio = difflib.SequenceMatcher(None, rec_compact, stripped_cand or cand_compact).ratio()
        if ratio >= 0.78:
            return int(50 + ratio * 25)
    return 0


def _ctrl_bbox(ctrl: Any) -> tuple[int, int, int, int] | None:
    raw = getattr(ctrl, "bbox_screen", None)
    if raw is None or len(raw) != 4:
        return None
    try:
        x1, y1, x2, y2 = (int(raw[0]), int(raw[1]), int(raw[2]), int(raw[3]))
    except (TypeError, ValueError):
        return None
    if x2 <= x1 or y2 <= y1:
        return None
    return (x1, y1, x2, y2)


def _ctrl_center(ctrl: Any) -> tuple[int, int] | None:
    bbox = _ctrl_bbox(ctrl)
    if bbox is None:
        return None
    return ((bbox[0] + bbox[2]) // 2, (bbox[1] + bbox[3]) // 2)


def _ctrl_text_blob(ctrl: Any) -> str:
    parts = [
        str(getattr(ctrl, "name", "") or ""),
        str(getattr(ctrl, "automation_id", "") or ""),
        str(getattr(ctrl, "value", "") or ""),
    ]
    return " ".join(p.strip() for p in parts if p.strip())


def _is_placeholder_or_empty(text: str) -> bool:
    norm = _norm(text)
    if not norm:
        return True
    return norm in {"type a message", "write a message", "message", "compose message"}


def _default_uia_snapshot(hwnd: int) -> Any | None:
    if not _IS_WIN:
        return None
    try:
        import sushi_native

        return sushi_native.uia_tree.extract_uia_tree(hwnd, 1500)
    except Exception as exc:
        logger.debug("whatsapp_desktop.uia_snapshot_failed hwnd=%s err=%s", hwnd, exc)
        return None


def _get_controls(snap: Any | None) -> list[Any]:
    if snap is None:
        return []
    return list(getattr(snap, "controls", ()) or ())


def _find_search_box(controls: Sequence[Any]) -> Any | None:
    for ctrl in controls:
        ctype = str(getattr(ctrl, "control_type", "") or "").strip().lower()
        if ctype not in _SEARCH_CONTROL_TYPES:
            continue
        blob = _ctrl_text_blob(ctrl).casefold()
        if any(hint in blob for hint in _SEARCH_HINTS):
            return ctrl
    # Real Windows 11 WhatsApp Desktop WebView2 exposes the search input with empty name
    # and an ephemeral React automation_id in the upper-left pane.
    for ctrl in controls:
        ctype = str(getattr(ctrl, "control_type", "") or "").strip().lower()
        if ctype not in {"edit", "textbox"}:
            continue
        bbox = _ctrl_bbox(ctrl)
        if bbox is not None and bbox[1] < 240 and bbox[0] < 460:
            return ctrl
    return None


def _find_composer(controls: Sequence[Any], search_ctrl: Any | None = None) -> Any | None:
    search_id = id(search_ctrl) if search_ctrl is not None else -1
    bboxes = [b for c in controls if (b := _ctrl_bbox(c)) is not None]
    win_h = max((b[3] for b in bboxes), default=0)
    win_w = max((b[2] for b in bboxes), default=0)
    candidates: list[tuple[int, int, Any]] = []
    for ctrl in controls:
        if id(ctrl) == search_id:
            continue
        ctype = str(getattr(ctrl, "control_type", "") or "").strip().lower()
        if ctype not in _SEARCH_CONTROL_TYPES:
            continue
        aid = str(getattr(ctrl, "automation_id", "") or "").strip().casefold()
        if aid == "rootwebarea":
            continue
        bbox = _ctrl_bbox(ctrl)
        if (
            ctype == "document"
            and bbox is not None
            and win_h > 200
            and win_w > 200
            and (bbox[3] - bbox[1]) > int(win_h * 0.65)
        ):
            continue
        blob = _ctrl_text_blob(ctrl).casefold()
        if any(hint in blob for hint in _SEARCH_HINTS):
            continue
        y_pos = bbox[1] if bbox is not None else 0
        is_hint = 1 if any(hint in blob for hint in _COMPOSER_HINTS) else 0
        if is_hint or bbox is not None:
            candidates.append((is_hint, y_pos, ctrl))
    if candidates:
        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return candidates[0][2]
    # Real Windows 11 WhatsApp Desktop WebView2 exposes the bottom message composer bar
    # as an unnamed wide `Group` at the bottom of the right pane.
    max_x = win_w
    max_y = win_h
    search_bbox = _ctrl_bbox(search_ctrl) if search_ctrl is not None else None
    min_right_x = search_bbox[2] if search_bbox is not None else int(max_x * 0.28)
    group_cands: list[tuple[int, int, Any]] = []
    for ctrl in controls:
        if id(ctrl) == search_id:
            continue
        ctype = str(getattr(ctrl, "control_type", "") or "").strip().lower()
        if ctype != "group":
            continue
        bbox = _ctrl_bbox(ctrl)
        if bbox is None:
            continue
        gw = bbox[2] - bbox[0]
        gh = bbox[3] - bbox[1]
        if (
            bbox[0] >= min_right_x
            and gw >= 220
            and 24 <= gh <= 180
            and (max_y == 0 or bbox[1] >= int(max_y * 0.72))
        ):
            group_cands.append((bbox[1], gw, ctrl))
    if not group_cands:
        return None
    group_cands.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return group_cands[0][2]


def _find_chat_row(
    controls: Sequence[Any],
    recipient: str,
    *,
    search_ctrl: Any | None = None,
) -> Any | None:
    search_id = id(search_ctrl) if search_ctrl is not None else -1
    search_bbox = _ctrl_bbox(search_ctrl) if search_ctrl is not None else None
    search_bottom = search_bbox[3] if search_bbox is not None else 0
    bboxes = [bbox for c in controls if (bbox := _ctrl_bbox(c)) is not None]
    max_x = max((bbox[2] for bbox in bboxes), default=1200)
    left_pane_limit = max_x * 0.55 if max_x > 200 else max_x

    scored: list[tuple[int, int, Any]] = []
    for ctrl in controls:
        if id(ctrl) == search_id:
            continue
        ctype = str(getattr(ctrl, "control_type", "") or "").strip().lower()
        if ctype not in _ROW_CONTROL_TYPES:
            continue
        label = str(getattr(ctrl, "name", "") or "").strip()
        if not label:
            continue
        score = _recipient_match_score(recipient, label)
        if score <= 0:
            continue
        bbox = _ctrl_bbox(ctrl)
        if bbox is not None:
            if search_bottom and bbox[1] < search_bottom - 4:
                continue
            if bbox[0] > left_pane_limit:
                continue
        type_bonus = 20 if ctype in {"listitem", "button", "dataitem"} else 5
        scored.append((score + type_bonus, -(bbox[1] if bbox is not None else 0), ctrl))
    if not scored:
        return None
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return scored[0][2]


def _verify_opened_chat(
    controls: Sequence[Any],
    recipient: str,
    *,
    search_ctrl: Any | None = None,
    composer_ctrl: Any | None = None,
) -> str | None:
    """Verify opened WhatsApp chat header matches `recipient`; return matched header or None."""
    if composer_ctrl is None:
        return None
    search_id = id(search_ctrl) if search_ctrl is not None else -1
    composer_id = id(composer_ctrl)
    comp_bbox = _ctrl_bbox(composer_ctrl)
    search_bbox = _ctrl_bbox(search_ctrl) if search_ctrl is not None else None
    right_pane_min_x = (comp_bbox[0] - 80) if comp_bbox is not None else 0
    if search_bbox is not None and comp_bbox is not None and search_bbox[2] <= comp_bbox[0] + 40:
        right_pane_min_x = max(right_pane_min_x, search_bbox[2] - 20)

    best_score = 0
    best_title = ""
    for ctrl in controls:
        if id(ctrl) in {search_id, composer_id}:
            continue
        ctype = str(getattr(ctrl, "control_type", "") or "").strip().lower()
        if ctype in _SEARCH_CONTROL_TYPES:
            continue
        label = str(getattr(ctrl, "name", "") or "").strip()
        if not label:
            continue
        score = _recipient_match_score(recipient, label)
        if score <= 0:
            continue
        bbox = _ctrl_bbox(ctrl)
        if bbox is not None and comp_bbox is not None:
            # Prefer header elements in the chat pane above the composer.
            if bbox[1] >= comp_bbox[1]:
                continue
            if right_pane_min_x and bbox[2] <= right_pane_min_x:
                continue
        if score > best_score:
            best_score = score
            best_title = label
    return best_title or None


def _composer_click_point(composer_ctrl: Any | None) -> tuple[int, int] | None:
    bbox = _ctrl_bbox(composer_ctrl)
    if bbox is None:
        return None
    ctype = str(getattr(composer_ctrl, "control_type", "") or "").strip().lower()
    if ctype == "group":
        # Aim near center-left of the message bar, clear of attach/emoji and mic icons.
        return (bbox[0] + int((bbox[2] - bbox[0]) * 0.45), (bbox[1] + bbox[3]) // 2)
    return ((bbox[0] + bbox[2]) // 2, (bbox[1] + bbox[3]) // 2)


def _composer_looks_cleared(composer_ctrl: Any | None, sent_message: str) -> bool:
    if composer_ctrl is None:
        return True
    val = str(getattr(composer_ctrl, "value", "") or "").strip()
    if not val:
        return True
    if _is_placeholder_or_empty(val):
        return True
    return _norm(sent_message) not in _norm(val)


def _ensure_whatsapp_ready(
    *,
    resolve_app_fn: Callable[[str], str | None],
    launch_fn: Callable[[str], str],
    focus_fn: Callable[[str], str],
    find_window_fn: Callable[[str], tuple[int, str] | None],
    sleep_fn: Callable[[float], None],
    clock_fn: Callable[[], float],
    ready_timeout_s: float,
) -> tuple[int, str] | None:
    """Launch & foreground installed WhatsApp Desktop (never opens web.whatsapp.com)."""
    existing = find_window_fn("WhatsApp")
    if existing is None:
        resolved = resolve_app_fn("whatsapp")
        if not resolved:
            return None
        launch_fn("whatsapp")

    deadline = clock_fn() + max(0.5, float(ready_timeout_s))
    while True:
        match = find_window_fn("WhatsApp")
        if match is not None:
            with contextlib.suppress(OSPrimitiveError):
                focus_fn("WhatsApp")
                return match
        if clock_fn() >= deadline:
            return match
        sleep_fn(0.25)


def _safe_read_clipboard(read_clip_fn: Callable[[], str]) -> str | None:
    try:
        return read_clip_fn()
    except Exception:
        return None


def _safe_write_clipboard(write_clip_fn: Callable[[str], None], text: str) -> None:
    try:
        write_clip_fn(text)
    except Exception as exc:
        logger.debug("whatsapp_desktop.clipboard_write_failed err=%s", exc)


def _default_find_whatsapp_window(title_query: str) -> tuple[int, str] | None:
    """Find the real WhatsApp Desktop window (avoiding IDE/browser titles containing 'WhatsApp')."""
    if not _IS_WIN:
        return find_matching_window(title_query)
    try:
        from sushi.body.os_primitives import (
            _default_enum_windows_with_pid,
            _default_process_name,
        )

        wins = _default_enum_windows_with_pid()
        needle = title_query.strip().casefold()
        for hwnd, title, _pid in wins:
            if title.strip().casefold() == needle:
                return (hwnd, title)
        for hwnd, title, pid in wins:
            pname = _default_process_name(pid).casefold()
            if "whatsapp" in pname:
                return (hwnd, title)
        for hwnd, title, pid in wins:
            if "whatsapp" in title.casefold():
                pname = _default_process_name(pid).casefold()
                if not any(
                    bad in pname
                    for bad in ("chrome", "msedge", "firefox", "code", "antigravity", "cursor")
                ):
                    return (hwnd, title)
    except Exception as exc:
        logger.debug("whatsapp_desktop.window_lookup_fallback err=%s", exc)
    return find_matching_window(title_query)


def _emit_cursor_for_ctrl(
    cursor_overlay: Any | None,
    ctrl: Any | None,
    point: tuple[int, int] | None,
    *,
    label: str = "",
    click: bool = True,
) -> None:
    if cursor_overlay is None:
        return
    bbox = _ctrl_bbox(ctrl) if ctrl is not None else None
    if bbox is not None:
        with contextlib.suppress(Exception):
            cursor_overlay.highlight_rect(
                bbox[0], bbox[1], bbox[2] - bbox[0], bbox[3] - bbox[1], label=label
            )
    if point is not None:
        with contextlib.suppress(Exception):
            cursor_overlay.move_to(point[0], point[1])
            if click:
                cursor_overlay.pulse_click(point[0], point[1])


def press_enter_in_whatsapp_composer(
    recipient: str,
    *,
    expected_message: str = "",
    focus_fn: Callable[[str], str] | None = None,
    find_window_fn: Callable[[str], tuple[int, str] | None] | None = None,
    uia_snapshot_fn: Callable[[int], Any | None] | None = None,
    hotkey_fn: Callable[[str], str] | None = None,
    click_fn: Callable[..., Any] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    cursor_overlay: Any | None = None,
) -> dict[str, Any]:
    """Re-verify opened WhatsApp chat matches `recipient`, press Enter, and confirm cleared."""
    focuser = focus_fn or focus_window_by_title
    finder = find_window_fn or _default_find_whatsapp_window
    snapper = uia_snapshot_fn or _default_uia_snapshot
    hotkeys = hotkey_fn or send_win32_hotkey
    clicker = click_fn or click_mouse_win32
    sleeper = sleep_fn or time.sleep

    win = finder("WhatsApp")
    if win is None:
        return {
            "status": "failed",
            "recipient": recipient,
            "verified_chat": "",
            "error_code": "WHATSAPP_WINDOW_CLOSED",
            "error": "WhatsApp Desktop window is no longer open.",
        }
    hwnd, _title = win
    with contextlib.suppress(OSPrimitiveError):
        focuser("WhatsApp")
    sleeper(0.1)

    snap = snapper(hwnd)
    controls = _get_controls(snap)
    search_ctrl = _find_search_box(controls)
    composer = _find_composer(controls, search_ctrl=search_ctrl)
    verified = _verify_opened_chat(
        controls, recipient, search_ctrl=search_ctrl, composer_ctrl=composer
    )
    if not verified:
        return {
            "status": "failed",
            "recipient": recipient,
            "verified_chat": "",
            "error_code": "CHAT_CHANGED_ABORTED",
            "error": (
                f"Active WhatsApp chat no longer matches '{recipient}'; "
                "refusing to press Send."
            ),
        }

    comp_center = _composer_click_point(composer)
    if comp_center is not None:
        _emit_cursor_for_ctrl(
            cursor_overlay, composer, comp_center, label="Message box", click=True
        )
        clicker(comp_center[0], comp_center[1])
        sleeper(0.05)

    hotkeys("enter")
    sleeper(_SEND_VERIFY_SETTLE_S)

    post_snap = snapper(hwnd)
    post_controls = _get_controls(post_snap)
    post_search = _find_search_box(post_controls)
    post_composer = _find_composer(post_controls, search_ctrl=post_search)
    cleared = _composer_looks_cleared(post_composer, expected_message)
    if not cleared:
        return {
            "status": "failed",
            "recipient": recipient,
            "verified_chat": verified,
            "composer_cleared": False,
            "error_code": "SEND_NOT_CONFIRMED",
            "error": "Composer did not clear after pressing Enter.",
        }
    return {
        "status": "sent",
        "recipient": recipient,
        "verified_chat": verified,
        "composer_cleared": True,
    }


def send_whatsapp_desktop_messages(
    recipients: Sequence[str],
    message: str,
    *,
    dry_run_draft: bool = False,
    confirm_fn: Callable[[str, str], bool] | None = None,
    resolve_app_fn: Callable[[str], str | None] | None = None,
    launch_fn: Callable[[str], str] | None = None,
    focus_fn: Callable[[str], str] | None = None,
    find_window_fn: Callable[[str], tuple[int, str] | None] | None = None,
    uia_snapshot_fn: Callable[[int], Any | None] | None = None,
    hotkey_fn: Callable[[str], str] | None = None,
    click_fn: Callable[..., Any] | None = None,
    read_clip_fn: Callable[[], str] | None = None,
    write_clip_fn: Callable[[str], None] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    clock_fn: Callable[[], float] | None = None,
    ready_timeout_s: float = _DEFAULT_READY_TIMEOUT_S,
    cursor_overlay: Any | None = None,
) -> dict[str, Any]:
    """Launch WhatsApp Desktop, verify each chat via UIA, draft or confirm+send message."""
    clean_recipients = [str(r).strip() for r in recipients if str(r).strip()]
    clean_message = str(message or "")
    if not clean_recipients:
        return {
            "ok": False,
            "app": "whatsapp_desktop",
            "dry_run_draft": bool(dry_run_draft),
            "error_code": "MISSING_RECIPIENTS",
            "error": "At least one recipient name is required.",
            "results": [],
            "sent_count": 0,
            "drafted_count": 0,
            "denied_count": 0,
            "failed_count": 0,
        }
    if not clean_message.strip():
        return {
            "ok": False,
            "app": "whatsapp_desktop",
            "dry_run_draft": bool(dry_run_draft),
            "error_code": "EMPTY_MESSAGE",
            "error": "Message text cannot be empty.",
            "results": [],
            "sent_count": 0,
            "drafted_count": 0,
            "denied_count": 0,
            "failed_count": 0,
        }

    resolver = resolve_app_fn or resolve_windows_app
    launcher = launch_fn or launch_allowlisted_app
    focuser = focus_fn or focus_window_by_title
    finder = find_window_fn or _default_find_whatsapp_window
    snapper = uia_snapshot_fn or _default_uia_snapshot
    hotkeys = hotkey_fn or send_win32_hotkey
    clicker = click_fn or click_mouse_win32
    reader = read_clip_fn or read_clipboard
    writer = write_clip_fn or write_clipboard
    sleeper = sleep_fn or time.sleep
    clock = clock_fn or time.monotonic

    try:
        win = _ensure_whatsapp_ready(
            resolve_app_fn=resolver,
            launch_fn=launcher,
            focus_fn=focuser,
            find_window_fn=finder,
            sleep_fn=sleeper,
            clock_fn=clock,
            ready_timeout_s=ready_timeout_s,
        )
    except OSPrimitiveError as exc:
        return {
            "ok": False,
            "app": "whatsapp_desktop",
            "dry_run_draft": bool(dry_run_draft),
            "error_code": exc.code,
            "error": exc.message,
            "results": [],
            "sent_count": 0,
            "drafted_count": 0,
            "denied_count": 0,
            "failed_count": len(clean_recipients),
        }

    if win is None:
        return {
            "ok": False,
            "app": "whatsapp_desktop",
            "dry_run_draft": bool(dry_run_draft),
            "error_code": "WHATSAPP_DESKTOP_UNAVAILABLE",
            "error": (
                "WhatsApp Desktop app is not installed or did not open. "
                "Refusing to fall back to web.whatsapp.com automatically."
            ),
            "results": [],
            "sent_count": 0,
            "drafted_count": 0,
            "denied_count": 0,
            "failed_count": len(clean_recipients),
        }

    hwnd, _title = win
    prior_clipboard = _safe_read_clipboard(reader)
    results: list[dict[str, Any]] = []
    sent_count = 0
    drafted_count = 0
    denied_count = 0
    failed_count = 0

    try:
        for recipient in clean_recipients:
            with contextlib.suppress(OSPrimitiveError):
                focuser("WhatsApp")
            snap = snapper(hwnd)
            controls = _get_controls(snap)
            search_ctrl = _find_search_box(controls)
            search_center = _ctrl_center(search_ctrl) if search_ctrl is not None else None
            if search_center is not None:
                _emit_cursor_for_ctrl(
                    cursor_overlay, search_ctrl, search_center, label="Search", click=True
                )
                clicker(search_center[0], search_center[1])
                sleeper(0.08)
            else:
                hotkeys("ctrl+f")
                sleeper(0.12)

            hotkeys("ctrl+a")
            sleeper(0.04)
            hotkeys("backspace")
            sleeper(0.04)
            _safe_write_clipboard(writer, recipient)
            hotkeys("ctrl+v")
            sleeper(_SEARCH_SETTLE_S)

            search_snap = snapper(hwnd)
            search_controls = _get_controls(search_snap)
            active_search = _find_search_box(search_controls) or search_ctrl
            row = _find_chat_row(search_controls, recipient, search_ctrl=active_search)
            row_center = _ctrl_center(row) if row is not None else None
            if row_center is not None:
                _emit_cursor_for_ctrl(cursor_overlay, row, row_center, label=recipient, click=True)
                clicker(row_center[0], row_center[1])
                sleeper(_CHAT_OPEN_SETTLE_S)
                chat_snap = snapper(hwnd)
                chat_controls = _get_controls(chat_snap)
                chat_search = _find_search_box(chat_controls)
                composer = _find_composer(chat_controls, search_ctrl=chat_search)
                verified_chat = _verify_opened_chat(
                    chat_controls, recipient, search_ctrl=chat_search, composer_ctrl=composer
                )
            else:
                # Try Enter first (selects top match in WhatsApp WebView2), then Down+Enter,
                # then clicking the first row under the filter chips. Never send if unmatched.
                verified_chat = None
                composer = None
                for attempt in range(3):
                    if attempt == 0:
                        hotkeys("enter")
                    elif attempt == 1:
                        # Re-focus search box, try Down+Enter
                        sb_center = _ctrl_center(active_search) if active_search else None
                        if sb_center is not None:
                            clicker(sb_center[0], sb_center[1])
                            sleeper(0.06)
                        hotkeys("down")
                        sleeper(0.08)
                        hotkeys("enter")
                    else:
                        sb_bbox = _ctrl_bbox(active_search) if active_search else None
                        if sb_bbox is None:
                            break
                        # Skip filter chip strip (All/Unread/Groups) just below search input.
                        filter_bottom = sb_bbox[3]
                        for ctrl in search_controls:
                            cname = str(getattr(ctrl, "name", "") or "").strip().casefold()
                            cb = _ctrl_bbox(ctrl)
                            if (
                                cb is not None
                                and cname in {"all", "unread", "favourites", "favorites", "groups"}
                                and cb[3] > filter_bottom
                            ):
                                filter_bottom = cb[3]
                        clicker(sb_bbox[0] + 90, filter_bottom + 42)
                    sleeper(_CHAT_OPEN_SETTLE_S)
                    chat_snap = snapper(hwnd)
                    chat_controls = _get_controls(chat_snap)
                    chat_search = _find_search_box(chat_controls)
                    composer = _find_composer(chat_controls, search_ctrl=chat_search)
                    verified_chat = _verify_opened_chat(
                        chat_controls, recipient, search_ctrl=chat_search, composer_ctrl=composer
                    )
                    if verified_chat:
                        break
            if not verified_chat:
                results.append(
                    {
                        "status": "failed",
                        "recipient": recipient,
                        "verified_chat": "",
                        "error_code": "CONTACT_NOT_FOUND",
                        "error": (
                            f"Could not verify opened WhatsApp chat for '{recipient}'. "
                            "Stopped without typing or sending."
                        ),
                    }
                )
                failed_count += 1
                continue

            comp_center = _composer_click_point(composer)
            if comp_center is not None:
                _emit_cursor_for_ctrl(
                    cursor_overlay, composer, comp_center, label="Message box", click=True
                )
                clicker(comp_center[0], comp_center[1])
                sleeper(0.06)
            _safe_write_clipboard(writer, clean_message)
            hotkeys("ctrl+v")
            sleeper(0.1)

            if dry_run_draft:
                results.append(
                    {
                        "status": "drafted",
                        "recipient": recipient,
                        "verified_chat": verified_chat,
                    }
                )
                drafted_count += 1
                continue

            if confirm_fn is not None and not confirm_fn(verified_chat, clean_message):
                results.append(
                    {
                        "status": "denied",
                        "recipient": recipient,
                        "verified_chat": verified_chat,
                    }
                )
                denied_count += 1
                continue

            hotkeys("enter")
            sleeper(_SEND_VERIFY_SETTLE_S)

            post_snap = snapper(hwnd)
            post_controls = _get_controls(post_snap)
            post_search = _find_search_box(post_controls)
            post_composer = _find_composer(post_controls, search_ctrl=post_search)
            cleared = _composer_looks_cleared(post_composer, clean_message)
            if cleared:
                results.append(
                    {
                        "status": "sent",
                        "recipient": recipient,
                        "verified_chat": verified_chat,
                        "composer_cleared": True,
                    }
                )
                sent_count += 1
            else:
                results.append(
                    {
                        "status": "failed",
                        "recipient": recipient,
                        "verified_chat": verified_chat,
                        "composer_cleared": False,
                        "error_code": "SEND_NOT_CONFIRMED",
                        "error": "Composer did not clear after pressing Enter.",
                    }
                )
                failed_count += 1
    finally:
        if prior_clipboard is not None:
            _safe_write_clipboard(writer, prior_clipboard)

    ok = failed_count == 0 and (sent_count > 0 or drafted_count > 0)
    return {
        "ok": ok,
        "app": "whatsapp_desktop",
        "dry_run_draft": bool(dry_run_draft),
        "results": results,
        "sent_count": sent_count,
        "drafted_count": drafted_count,
        "denied_count": denied_count,
        "failed_count": failed_count,
    }


__all__ = [
    "press_enter_in_whatsapp_composer",
    "send_whatsapp_desktop_messages",
]
