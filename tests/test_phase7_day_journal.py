"""Phase 7 item #6 TDD tests: Day journal & natural-time recall."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from sushi.core.day_journal import (
    DAY_JOURNAL_ENABLED_KEY,
    DayJournalService,
    extract_recall_keywords,
    parse_relative_time_window,
)
from sushi.core.memory import DayJournalEntry, MemoryStore
from sushi.core.outbound_log import OutboundPayloadLog
from sushi.core.redaction import REDACTED


def _make_store(tmp_path: Path, *, now: datetime | None = None) -> MemoryStore:
    return MemoryStore(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        now_fn=(lambda: now) if now is not None else None,
        secrets=("SUPER_SECRET_TOKEN_XYZ123",),
    )


def test_memory_store_day_journal_crud_and_fts(tmp_path: Path) -> None:
    now = datetime(2026, 12, 19, 14, 0, tzinfo=UTC)
    store = _make_store(tmp_path, now=now)
    try:
        e1 = store.add_day_journal_entry(
            kind="action",
            app_name="excel.exe",
            title="Reviewed Acme invoice #408",
            summary="Sorted line items and checked GST total.",
            source_ref="action:1",
            metadata={"rows": 42},
            ts=now - timedelta(days=1),
        )
        e2 = store.add_day_journal_entry(
            kind="milestone",
            app_name="chrome.exe",
            title="Shipped v2 release notes",
            summary="Published changelog after final review.",
            source_ref="milestone:1",
            ts=now,
        )
        assert isinstance(e1, DayJournalEntry)
        assert e1.entry_id > 0
        assert e1.kind == "action"
        assert e1.redacted is True
        assert e1.metadata == {"rows": 42}
        assert e1.to_dict()["id"] == e1.entry_id

        listed = store.list_day_journal()
        assert [row.entry_id for row in listed] == [e2.entry_id, e1.entry_id]

        only_milestones = store.list_day_journal(kind="milestone")
        assert [row.entry_id for row in only_milestones] == [e2.entry_id]

        hits = store.search_day_journal("invoice")
        assert [row.entry_id for row in hits] == [e1.entry_id]

        # FTS5 sanitization must safely handle punctuation / operator injection.
        assert store.search_day_journal('invoice" OR * (DROP TABLE day_journal)') != []
        assert store.search_day_journal("!!! ???") == []

        assert store.has_day_journal_source_ref("action:1") is True
        assert store.has_day_journal_source_ref("action:missing") is False

        # Delete removes row from both base table and FTS5 index.
        assert store.delete_day_journal_entry(e1.entry_id) is True
        assert store.delete_day_journal_entry(e1.entry_id) is False
        assert store.search_day_journal("invoice") == []

        cleared = store.clear_day_journal()
        assert cleared == 1
        assert store.list_day_journal() == []
        assert store.search_day_journal("release") == []

        ok, msgs = store.integrity_check()
        assert ok is True, msgs
    finally:
        store.close()


def test_memory_store_day_journal_validates_kind_and_title(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    try:
        with pytest.raises(ValueError, match="kind"):
            store.add_day_journal_entry(kind="invalid", title="Nope")
        with pytest.raises(ValueError, match="title"):
            store.add_day_journal_entry(kind="action", title="   ")
    finally:
        store.close()


def test_memory_store_day_journal_redacts_secrets(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    try:
        entry = store.add_day_journal_entry(
            kind="action",
            app_name="notepad.exe",
            title="Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.aaa.bbb.ccc",
            summary=(
                "Used key sk-proj1234567890abcdefghij and "
                "SUPER_SECRET_TOKEN_XYZ123 password=mysecretpass"
            ),
            source_ref="https://ntfy.sh/super-private-topic-999",
            metadata={"auth": "Authorization: Bearer tok_supersecretvalue"},
        )
        blob = " ".join(
            [
                entry.title,
                entry.summary,
                entry.source_ref,
                str(entry.metadata),
            ]
        )
        assert "sk-proj1234567890abcdefghij" not in blob
        assert "SUPER_SECRET_TOKEN_XYZ123" not in blob
        assert "mysecretpass" not in blob
        assert "super-private-topic-999" not in blob
        assert "tok_supersecretvalue" not in blob
        assert REDACTED in entry.title
        assert REDACTED in entry.summary
        assert REDACTED in entry.source_ref
        assert entry.redacted is True
    finally:
        store.close()


def test_day_journal_opt_in_default_off(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    outbound = OutboundPayloadLog()
    outbound.record(
        provider="gemini",
        model="gemini-2.5-flash",
        role="planner",
        execution_mode="background",
        prompt_summary="Draft reply for invoice #99",
        source_app="outlook.exe",
    )
    service = DayJournalService(store, outbound_log=outbound)
    try:
        assert service.is_enabled() is False
        assert store.get_setting(DAY_JOURNAL_ENABLED_KEY, False) is False

        # Automatic capture and non-explicit milestone must NOT write when disabled.
        assert service.record_action_summary(title="Opened Excel") is None
        assert service.record_milestone(title="Finished taxes") is None
        assert service.sync_from_outbound_log() == 0
        assert store.list_day_journal() == []

        # Explicit user milestone call still persists redacted entry.
        explicit = service.record_milestone(
            title="Submitted Q4 report",
            summary="API key AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz",
            explicit=True,
        )
        assert explicit is not None
        assert "AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz" not in explicit.summary
        assert REDACTED in explicit.summary

        # Enable opt-in capture and verify persistence in app_settings.
        assert service.set_enabled(True) is True
        assert service.is_enabled() is True
        assert store.get_setting(DAY_JOURNAL_ENABLED_KEY, False) is True

        action = service.record_action_summary(
            title="Exported invoice spreadsheet",
            app_name="excel.exe",
        )
        assert action is not None
        synced = service.sync_from_outbound_log()
        assert synced == 1
        # Re-syncing the same outbound entries must be idempotent.
        assert service.sync_from_outbound_log() == 0

        assert service.set_enabled(False) is False
        assert service.record_action_summary(title="Should not write") is None
    finally:
        store.close()


def test_sync_from_outbound_log_respects_since_and_omits_thumbnails(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    outbound = OutboundPayloadLog(secrets=("OUTBOUND_RAW_SECRET_999",))
    # Minimal 1x1 PNG bytes so outbound_log generates a thumbnail_data_url
    tiny_png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
        b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    first = outbound.record(
        provider="groq",
        model="llama-3.3-70b",
        role="planner",
        execution_mode="background",
        prompt_summary="Checked vendor invoice with OUTBOUND_RAW_SECRET_999",
        image_bytes=tiny_png,
        source_app="chrome.exe",
    )
    future_since = datetime.fromisoformat(first["timestamp"]) + timedelta(seconds=10)
    service = DayJournalService(store, outbound_log=outbound)
    try:
        service.set_enabled(True)
        assert service.sync_from_outbound_log(since=future_since) == 0
        assert service.sync_from_outbound_log() == 1

        entries = store.list_day_journal(kind="outbound")
        assert len(entries) == 1
        row = entries[0]
        assert row.app_name == "chrome.exe"
        assert "OUTBOUND_RAW_SECRET_999" not in row.summary
        assert "thumbnail_data_url" not in row.metadata
        assert row.source_ref == f"outbound:{first['seq']}"
    finally:
        store.close()


@pytest.mark.parametrize(
    ("query", "expected_label", "expected_since", "expected_until"),
    [
        (
            "What happened today?",
            "today",
            datetime(2026, 12, 19, 0, 0, 0, tzinfo=UTC),
            datetime(2026, 12, 19, 23, 59, 59, 999999, tzinfo=UTC),
        ),
        (
            "What invoice was that yesterday?",
            "yesterday",
            datetime(2026, 12, 18, 0, 0, 0, tzinfo=UTC),
            datetime(2026, 12, 18, 23, 59, 59, 999999, tzinfo=UTC),
        ),
        (
            "Show notes from this week",
            "this_week",
            datetime(2026, 12, 14, 0, 0, 0, tzinfo=UTC),  # Monday
            datetime(2026, 12, 19, 23, 59, 59, 999999, tzinfo=UTC),
        ),
        (
            "What did I ship last week?",
            "last_week",
            datetime(2026, 12, 7, 0, 0, 0, tzinfo=UTC),
            datetime(2026, 12, 13, 23, 59, 59, 999999, tzinfo=UTC),
        ),
        (
            "Receipts from the past 7 days",
            "past_7_days",
            datetime(2026, 12, 12, 15, 30, 0, tzinfo=UTC),
            datetime(2026, 12, 19, 23, 59, 59, 999999, tzinfo=UTC),
        ),
        (
            "Emails from last 3 days",
            "last_3_days",
            datetime(2026, 12, 16, 15, 30, 0, tzinfo=UTC),
            datetime(2026, 12, 19, 23, 59, 59, 999999, tzinfo=UTC),
        ),
    ],
)
def test_parse_relative_time_windows(
    query: str,
    expected_label: str,
    expected_since: datetime,
    expected_until: datetime,
) -> None:
    now = datetime(2026, 12, 19, 15, 30, 0, tzinfo=UTC)  # Saturday
    window = parse_relative_time_window(query, now=now)
    assert window.label == expected_label
    assert window.since == expected_since
    assert window.until == expected_until


def test_extract_recall_keywords() -> None:
    assert extract_recall_keywords("What invoice was that yesterday?") == ("invoice",)
    assert extract_recall_keywords("Show me PDFs from the past 7 days") == ("pdfs",)
    assert extract_recall_keywords("What did I do yesterday?") == ()


def test_recall_finds_matching_entry_within_relative_window(tmp_path: Path) -> None:
    now = datetime(2026, 12, 19, 15, 30, 0, tzinfo=UTC)
    store = _make_store(tmp_path, now=now)
    service = DayJournalService(store)
    try:
        service.set_enabled(True)
        yesterday_entry = service.record_action_summary(
            title="Opened vendor invoice INV-8842",
            summary="Paid Acme Corp invoice via NEFT.",
            app_name="chrome.exe",
            ts=datetime(2026, 12, 18, 11, 20, 0, tzinfo=UTC),
        )
        service.record_action_summary(
            title="Played lo-fi playlist",
            summary="Music during deep work.",
            app_name="spotify.exe",
            ts=datetime(2026, 12, 18, 16, 0, 0, tzinfo=UTC),
        )
        service.record_action_summary(
            title="Old invoice INV-1001",
            summary="Invoice from two weeks ago.",
            app_name="excel.exe",
            ts=datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC),
        )
        service.record_action_summary(
            title="Today invoice draft INV-9000",
            summary="Drafting today's invoice.",
            app_name="word.exe",
            ts=datetime(2026, 12, 19, 9, 0, 0, tzinfo=UTC),
        )
        assert yesterday_entry is not None

        result = service.recall("What invoice was that yesterday?", now=now, limit=10)
        assert result.window.label == "yesterday"
        assert result.keywords == ("invoice",)
        assert [e.entry_id for e in result.entries] == [yesterday_entry.entry_id]

        # Empty-keyword relative query falls back to listing entries from that window.
        day_result = service.recall("What did I do yesterday?", now=now, limit=10)
        assert day_result.keywords == ()
        assert len(day_result.entries) == 2

        # All-time query without relative phrase still searches across history
        # and ranks exact multi-token match first via BM25.
        all_result = service.recall("INV-1001", now=now, limit=10)
        assert all_result.window.label == "all_time"
        assert len(all_result.entries) >= 1
        assert "INV-1001" in all_result.entries[0].title

        exact_result = service.recall("1001", now=now, limit=10)
        assert len(exact_result.entries) == 1
        assert "INV-1001" in exact_result.entries[0].title
    finally:
        store.close()


def test_async_wrappers(tmp_path: Path) -> None:
    async def _run() -> None:
        now = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)
        store = _make_store(tmp_path, now=now)
        outbound = OutboundPayloadLog()
        outbound.record(
            provider="gemini",
            model="gemini-2.5-flash",
            role="critic",
            execution_mode="background",
            prompt_summary="Verified yesterday contract invoice",
            source_app="chrome.exe",
        )
        service = DayJournalService(store, outbound_log=outbound)
        try:
            assert await service.async_is_enabled() is False
            assert await service.async_set_enabled(True) is True
            entry = await service.async_record_action_summary(
                title="Sent contract invoice PDF",
                app_name="outlook.exe",
                ts=now - timedelta(days=1),
            )
            assert entry is not None
            synced = await service.async_sync_from_outbound_log()
            assert synced == 1
            recalled = await service.async_recall("contract invoice yesterday", now=now)
            assert [e.entry_id for e in recalled.entries] == [entry.entry_id]
            listed = await service.async_list_entries()
            assert len(listed) == 2
            assert await service.async_delete_entry(entry.entry_id) is True
            assert await service.async_clear() == 1
        finally:
            store.close()

    asyncio.run(_run())
