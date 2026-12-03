"""Red-first tests for 3-layer progressive MemoryStore v2, char caps, and TELOS drift audit."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from sushi.core.config import SushiConfig
from sushi.core.memory import (
    MAX_MEMORY_MD_CHARS,
    MAX_USER_MD_CHARS,
    ApprovalError,
    MemoryStore,
)
from sushi.scheduler.personal_cron import PersonalCronEngine


def _make_store(tmp_path: Path, *, now: datetime | None = None) -> tuple[MemoryStore, Path, Path]:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nYou are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text(
        "# USER\n- Goal: Ship Phase 7 safely\n- Goal: Keep RSS under 384 MB\n",
        encoding="utf-8",
    )
    store = MemoryStore(
        data_dir=data_dir,
        config_dir=cfg_dir,
        now_fn=(lambda: now) if now is not None else None,
    )
    return store, cfg_dir, data_dir


def test_three_layer_progressive_disclosure_search_timeline_get(tmp_path: Path) -> None:
    """search() -> timeline() -> get_observations() loads compact index before full payloads."""
    base = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    idx = 0

    def tick() -> datetime:
        nonlocal idx
        idx += 1
        return base + timedelta(minutes=idx)

    store = MemoryStore(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        now_fn=tick,
    )
    try:
        obs_ids: list[int] = []
        for i in range(9):
            rec = store.add_observation(
                session_id="s-mem",
                kind="fact" if i % 2 == 0 else "tool",
                title=(
                    f"Event {i}: Twilio India +91 routing rule"
                    if i == 4
                    else f"Event {i}: Routine step {i}"
                ),
                summary=f"Summary {i}",
                full_text=f"FULL_PAYLOAD_{i}_" + ("x" * 600),
            )
            obs_ids.append(rec.obs_id)

        # Layer 1: compact index rows (no full_text bloat)
        hits = store.search("Twilio India", limit=5)
        assert len(hits) == 1
        hit = hits[0]
        assert hit.obs_id == obs_ids[4]
        assert not hasattr(hit, "full_text")
        assert len(hit.snippet) <= 180
        assert hit.token_est > 100

        # Layer 2: chronological timeline around anchor_id
        window = store.timeline(hit.obs_id, before=2, after=2)
        assert [row.obs_id for row in window] == obs_ids[2:7]

        # Layer 3: fetch full payloads strictly for selected IDs
        full_recs = store.get_observations([obs_ids[4], obs_ids[5]])
        assert [r.obs_id for r in full_recs] == [obs_ids[4], obs_ids[5]]
        assert "FULL_PAYLOAD_4_" in full_recs[0].full_text
        assert "FULL_PAYLOAD_5_" in full_recs[1].full_text

        # Edge cases: empty query, missing timeline anchor, empty get_observations
        assert store.search("", limit=5) == []
        assert store.timeline(999999) == []
        assert store.get_observations([]) == []
    finally:
        store.close()


def test_curated_memory_caps_approval_gate_and_static_prefix_stability(tmp_path: Path) -> None:
    """MEMORY.md <= 2,200 chars, USER.md <= 1,375 chars, memory.write_approval=True enforced."""
    store, _cfg_dir, data_dir = _make_store(tmp_path)
    try:
        assert MAX_MEMORY_MD_CHARS == 2200
        assert MAX_USER_MD_CHARS == 1375

        # Oversized Tier-3 proposals fail closed
        with pytest.raises(ApprovalError, match="2200"):
            store.propose_tier3_write(
                session_id="s1",
                target_file="MEMORY.md",
                new_content="m" * 2201,
                summary="Too large MEMORY.md",
            )
        with pytest.raises(ApprovalError, match="1375"):
            store.propose_tier3_write(
                session_id="s1",
                target_file="USER.md",
                new_content="u" * 1376,
                summary="Too large USER.md",
            )

        # Valid MEMORY.md write must queue pending approval (never overwrite silently)
        mem_file = data_dir / "MEMORY.md"
        assert not mem_file.exists()
        req = store.propose_tier3_write(
            session_id="s1",
            target_file="MEMORY.md",
            new_content="# MEMORY\n- Prefer +1 Twilio caller ID for +91 calls.\n",
            summary="Save Twilio +91 rule",
        )
        assert req.tier == "red"
        assert req.action == "tier3_markdown_write"
        assert not mem_file.exists()

        # Approve writes MEMORY.md and preserves byte-identical build_static_prefix()
        store.resolve_approval(req.request_id, decision="approve")
        assert mem_file.is_file()

        prefix1 = store.build_static_prefix()
        store.add_message("s1", "user", "What is my memory?")
        prefix2 = store.build_static_prefix()
        assert prefix1 == prefix2

        # Even if files on disk were manually edited beyond cap, read_curated_memory() caps them
        mem_file.write_text("M" * 4000, encoding="utf-8")
        (data_dir / "USER.md").write_text("U" * 3000, encoding="utf-8")
        curated_mem, curated_user = store.read_curated_memory()
        assert len(curated_mem) <= 2200
        assert len(curated_user) <= 1375
    finally:
        store.close()


async def test_monthly_telos_blind_spot_and_drift_audit(tmp_path: Path) -> None:
    """Monthly TELOS Audit flags unused goals & budget stats without Tier-3 writes."""
    store, cfg_dir, data_dir = _make_store(tmp_path)
    cfg = SushiConfig(data_dir=data_dir, config_dir=cfg_dir)
    cron = PersonalCronEngine(config=cfg, memory=store)
    try:
        (data_dir / "USER.md").write_text(
            "# USER\n- Build daily Jarvis morning brief\n- Marathon training consistency\n",
            encoding="utf-8",
        )
        store.add_observation(
            session_id="s1",
            kind="fact",
            title="Morning brief shipped",
            summary="Morning brief cron active",
            full_text="Configured 8:30 AM IST morning brief cron job.",
        )
        report = await cron.run_telos_drift_audit()
        assert "TELOS" in report.summary
        assert report.user_chars <= 1375
        assert len(report.blind_spots) >= 1
        assert any("marathon" in b.lower() for b in report.blind_spots)
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Gate 5B Regressions: P7-M1 (PRAGMA busy_timeout) & P7-M2 (Tier-3 Redact/Cap)
# ---------------------------------------------------------------------------


def test_memory_configures_sqlite_busy_timeout_and_hardens_tier3_writes(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """P7-M1 + P7-M2: busy_timeout>=5000 configured; Tier-3 redacts secrets & warns on cap."""
    import logging

    store, _cfg_dir, data_dir = _make_store(tmp_path)
    try:
        busy = int(store._conn.execute("PRAGMA busy_timeout;").fetchone()[0])
        assert busy >= 5000

        # Propose Tier-3 write containing an API secret -> must be redacted before storage/write
        req = store.propose_tier3_write(
            session_id="s1",
            target_file="MEMORY.md",
            new_content="# MEMORY\nKey AIzaSyLeakSecretKey123456789\n",
            summary="Save key",
        )
        assert "AIzaSyLeakSecretKey123456789" not in str(req.details.get("new_content", ""))
        store.resolve_approval(req.request_id, decision="approve")
        mem_text = (data_dir / "MEMORY.md").read_text(encoding="utf-8")
        assert "AIzaSyLeakSecretKey123456789" not in mem_text

        # Tampered DB approval exceeding MAX_MEMORY_MD_CHARS must fail closed at resolve time
        oversize = store.create_pending_approval(
            session_id="s1",
            tier="red",
            action="tier3_markdown_write",
            summary="Bypass attempt",
            details={"target_file": "MEMORY.md", "new_content": "X" * (MAX_MEMORY_MD_CHARS + 5)},
        )
        with pytest.raises(ApprovalError, match="2200"):
            store.resolve_approval(oversize.request_id, decision="approve")

        # Reading pre-existing oversized MEMORY.md emits a warning instead of silent slicing
        (data_dir / "MEMORY.md").write_text("M" * (MAX_MEMORY_MD_CHARS + 200), encoding="utf-8")
        with caplog.at_level(logging.WARNING):
            capped_mem, _ = store.read_curated_memory()
        assert len(capped_mem) == MAX_MEMORY_MD_CHARS
        assert any("MEMORY.md" in rec.getMessage() for rec in caplog.records)
    finally:
        store.close()

