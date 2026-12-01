"""Tests for 3-tier SQLite WAL+FTS5 + Markdown memory and Red-tier approval gating."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from sushi.core.memory import (
    MAX_CONTEXT_CHARS,
    MAX_TIER1_CHARS,
    MAX_TIER1_TURNS,
    ApprovalError,
    MemoryStore,
)


def _setup_store(tmp_path: Path) -> tuple[MemoryStore, Path, Path]:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir()
    (cfg_dir / "SOUL.md").write_text("# SOUL\nYou are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text(
        "# USER\nName: Owner\n", encoding="utf-8"
    )
    store = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    return store, cfg_dir, data_dir


def test_wal_pragmas_and_user_md_bootstrap(tmp_path: Path) -> None:
    """Boot configures WAL pragmas, creates FTS5 tables, and copies USER.md.template."""
    store, _cfg_dir, data_dir = _setup_store(tmp_path)
    try:
        user_md = data_dir / "USER.md"
        assert user_md.is_file()
        assert "Name: Owner" in user_md.read_text(encoding="utf-8")

        conn = sqlite3.connect(data_dir / "sushi.db")
        try:
            journal = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            assert str(journal).lower() == "wal"
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table', 'index');"
                ).fetchall()
            }
            assert {
                "sessions",
                "messages",
                "messages_fts",
                "pending_approvals",
                "audit_log",
                "idx_messages_session_created",
                "idx_pending_status_expires",
                "idx_audit_created",
            }.issubset(tables)
        finally:
            conn.close()
    finally:
        store.close()


def test_tier1_window_prunes_to_20_turns_and_6000_chars(tmp_path: Path) -> None:
    """Tier-1 RAM sliding window caps at 20 turns and ~6000 chars while Tier-2 keeps all."""
    store, _cfg_dir, _data_dir = _setup_store(tmp_path)
    try:
        for i in range(25):
            store.add_message("s1", "user", f"Turn {i}: " + ("x" * 200))
        window = store.get_tier1_window("s1")
        assert len(window) <= MAX_TIER1_TURNS
        assert sum(len(m.content) for m in window) <= MAX_TIER1_CHARS
        assert "Turn 24:" in window[-1].content

        # Now push massive messages so char cap prunes below 20 turns
        for i in range(6):
            store.add_message("s2", "user", f"Big {i}: " + ("y" * 1500))
        window2 = store.get_tier1_window("s2")
        assert sum(len(m.content) for m in window2) <= MAX_TIER1_CHARS
        assert len(window2) <= 4
    finally:
        store.close()


def test_fts5_bm25_recall_and_12k_prompt_budget(tmp_path: Path) -> None:
    """FTS5 recalls relevant episodic memories even with punctuation, within 12k chars."""
    store, _cfg_dir, _data_dir = _setup_store(tmp_path)
    try:
        store.add_message(
            "archive",
            "user",
            "My favorite espresso beans are Ethiopian Yirgacheffe light roast.",
        )
        store.add_message(
            "archive",
            "assistant",
            "Noted! You prefer Ethiopian Yirgacheffe light roast.",
        )
        # Fill current session with lots of text to test 12,000-char cap
        for i in range(15):
            store.add_message("active", "user", f"Noise {i}: " + ("z" * 600))

        recalled = store.recall("What espresso beans? Ethiopian:Yirgacheffe!", limit=3)
        assert any("Yirgacheffe" in r.content for r in recalled)

        messages = store.build_prompt_context(
            session_id="active",
            query="Ethiopian espresso beans?",
        )
        total_chars = sum(len(m.content) for m in messages)
        assert total_chars <= MAX_CONTEXT_CHARS
        joined = "\n".join(m.content for m in messages)
        assert "You are Sushi" in joined
        assert "Name: Owner" in joined
        assert "Yirgacheffe" in joined
    finally:
        store.close()


def test_tier3_markdown_write_requires_red_approval_and_is_idempotent(
    tmp_path: Path,
) -> None:
    """Agent-proposed Tier-3 edits block behind pending_approvals until approved."""
    store, _cfg_dir, data_dir = _setup_store(tmp_path)
    try:
        user_md = data_dir / "USER.md"
        original = user_md.read_text(encoding="utf-8")

        req = store.propose_tier3_write(
            session_id="s1",
            target_file="USER.md",
            new_content="# USER\nName: Aviraj\n",
            summary="Update user name in TELOS profile",
        )
        assert req.tier == "red"
        assert req.status == "pending"
        # File MUST NOT be modified before approval
        assert user_md.read_text(encoding="utf-8") == original

        pending = store.list_pending_approvals()
        assert len(pending) == 1
        assert pending[0].request_id == req.request_id

        # Approve once
        resolved1 = store.resolve_approval(req.request_id, decision="approve")
        assert resolved1.status == "approved"
        assert "Name: Aviraj" in user_md.read_text(encoding="utf-8")

        # Idempotent replay returns same resolved record without error
        resolved2 = store.resolve_approval(req.request_id, decision="approve")
        assert resolved2.status == "approved"
        assert resolved2.resolved_at == resolved1.resolved_at
        assert store.list_pending_approvals() == []
    finally:
        store.close()


def test_tier3_deny_and_path_traversal_and_expiry(tmp_path: Path) -> None:
    """Denied edits leave files untouched; path traversal and expired cards are rejected."""
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    store = MemoryStore(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        now_fn=lambda: now,
    )
    (tmp_path / "config").mkdir(exist_ok=True)
    (tmp_path / "config" / "SOUL.md").write_text("SOUL", encoding="utf-8")
    try:
        with pytest.raises(ApprovalError):
            store.propose_tier3_write(
                session_id="s1",
                target_file="../.env",
                new_content="HACKED",
                summary="Evil traversal",
            )

        req_deny = store.propose_tier3_write(
            session_id="s1",
            target_file="SOUL.md",
            new_content="MODIFIED SOUL",
            summary="Change persona",
        )
        denied = store.resolve_approval(req_deny.request_id, decision="deny")
        assert denied.status == "denied"
        assert (tmp_path / "config" / "SOUL.md").read_text(encoding="utf-8") == "SOUL"

        # Expiry test
        req_exp = store.propose_tier3_write(
            session_id="s1",
            target_file="USER.md",
            new_content="EXPIRED",
            summary="Should expire",
            ttl_seconds=600,
        )
        now = now + timedelta(seconds=601)
        assert store.list_pending_approvals() == []
        with pytest.raises(ApprovalError, match="expired"):
            store.resolve_approval(req_exp.request_id, decision="approve")
    finally:
        store.close()
