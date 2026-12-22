"""Stage 6 tests: unlimited retention, bi-temporal graph, sqlite-vec, async extraction, RRF."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from sushi.core.memory import MAX_CONTEXT_CHARS, MemoryStore


def _make_store(tmp_path: Path) -> tuple[MemoryStore, Path, Path]:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nYou are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nName: Owner\n", encoding="utf-8")
    store = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    return store, cfg_dir, data_dir


def test_unlimited_knowledge_retention_1050_notes_zero_fifo_eviction(tmp_path: Path) -> None:
    """Storing 1,000+ knowledge notes retains all rows with zero FIFO eviction and <=12k context."""
    store, _cfg_dir, _data_dir = _make_store(tmp_path)
    try:
        for idx in range(1050):
            store.add_knowledge_note(
                topic=f"topic-{idx}",
                content=f"Verified durable fact number {idx} for retention check.",
                evidence_ref=f"test-run-{idx}",
                salience=2.5 if idx == 0 else 1.0,
            )

        assert store.count_knowledge_notes() == 1050
        # Oldest note (idx=0) must NEVER be evicted and should recall via FTS5 + salience
        oldest_hits = store.recall_knowledge("topic-0 durable fact 0", limit=5)
        assert any(hit.topic == "topic-0" for hit in oldest_hits)

        # Archival flag hides from default recall without deleting from disk
        first_note = oldest_hits[0]
        assert store.archive_knowledge_note(first_note.note_id, archived=True) is True
        assert store.count_knowledge_notes() == 1050
        assert all(
            h.note_id != first_note.note_id
            for h in store.recall_knowledge("topic-0 durable fact 0", limit=5)
        )
        assert any(
            h.note_id == first_note.note_id
            for h in store.recall_knowledge(
                "topic-0 durable fact 0", limit=5, include_archived=True
            )
        )

        # Context window injection remains bounded at MAX_CONTEXT_CHARS = 12,000
        for turn in range(25):
            store.add_message("s-cap", "user", f"Turn {turn}: " + ("context " * 120))
        msgs = store.build_prompt_context(session_id="s-cap", query="durable fact")
        assert sum(len(m.content) for m in msgs) <= MAX_CONTEXT_CHARS
    finally:
        store.close()


def test_bitemporal_tables_and_vec0_schema_created_idempotently(tmp_path: Path) -> None:
    """sushi.db exposes memory_entities, memory_edges, memory_episodes, and vec0 memory_vectors."""
    store, _cfg_dir, data_dir = _make_store(tmp_path)
    try:
        conn = sqlite3.connect(data_dir / "sushi.db")
        try:
            tables = {
                str(r[0])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table', 'index');"
                ).fetchall()
            }
            assert {
                "memory_entities",
                "memory_edges",
                "memory_episodes",
                "memory_vectors",
                "memory_entities_fts",
                "memory_edges_fts",
            }.issubset(tables)
        finally:
            conn.close()
        stats = store.memory_graph_stats()
        assert stats["vec_enabled"] is True
        assert stats["vector_dim"] == 384
        assert stats["entities_count"] == 0
        assert stats["active_edges_count"] == 0
        assert stats["superseded_edges_count"] == 0
    finally:
        store.close()

    # Re-opening existing DB is idempotent
    store2 = MemoryStore(data_dir=data_dir, config_dir=tmp_path / "config")
    try:
        assert store2.memory_graph_stats()["vec_enabled"] is True
    finally:
        store2.close()


def test_bitemporal_fact_update_sets_invalid_at_and_returns_current_truth(tmp_path: Path) -> None:
    """Updating a fact sets invalid_at on the superseded edge and returns active truth."""
    now_box = [datetime(2026, 12, 10, 10, 0, tzinfo=UTC)]
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    store = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, now_fn=lambda: now_box[0])
    try:
        ep1 = store.record_episode(
            source_type="chat",
            summary="User uses Spotify Free and exam is on Monday.",
            raw_message_ids=[1, 2],
        )
        e_spotify_1 = store.upsert_bi_temporal_edge(
            source_name="User",
            source_type="person",
            target_name="Spotify Free",
            target_type="service",
            relation="SUBSCRIPTION_TIER",
            fact_text="User is on Spotify Free plan.",
            episode_id=ep1.episode_id,
        )
        e_exam_1 = store.upsert_bi_temporal_edge(
            source_name="Exam",
            source_type="event",
            target_name="Monday",
            target_type="date",
            relation="SCHEDULED_ON",
            fact_text="My exam is scheduled on Monday.",
            episode_id=ep1.episode_id,
        )
        assert e_spotify_1.invalid_at is None
        assert e_exam_1.invalid_at is None

        # Advance time and update both facts
        now_box[0] = datetime(2026, 12, 11, 14, 30, tzinfo=UTC)
        ep2 = store.record_episode(
            source_type="chat",
            summary="User switched from Spotify Free to Premium and exam moved to Tuesday.",
            raw_message_ids=[3, 4],
        )
        e_spotify_2 = store.upsert_bi_temporal_edge(
            source_name="User",
            source_type="person",
            target_name="Spotify Premium",
            target_type="service",
            relation="SUBSCRIPTION_TIER",
            fact_text="User switched from Spotify Free to Spotify Premium.",
            episode_id=ep2.episode_id,
        )
        e_exam_2 = store.upsert_bi_temporal_edge(
            source_name="Exam",
            source_type="event",
            target_name="Tuesday",
            target_type="date",
            relation="SCHEDULED_ON",
            fact_text="My exam moved to Tuesday.",
            episode_id=ep2.episode_id,
        )

        assert e_spotify_2.invalid_at is None
        assert e_exam_2.invalid_at is None

        # Default query returns ONLY currently valid edges
        active_spotify = store.query_edges("Spotify", limit=10)
        assert [e.edge_id for e in active_spotify] == [e_spotify_2.edge_id]
        assert "Premium" in active_spotify[0].fact_text

        active_exam = store.query_edges("exam", limit=10)
        assert [e.edge_id for e in active_exam] == [e_exam_2.edge_id]
        assert "Tuesday" in active_exam[0].fact_text

        # Historical query returns full timeline with invalid_at populated on superseded edges
        all_exam = store.query_edges("exam", limit=10, include_invalid=True)
        assert len(all_exam) == 2
        by_id = {e.edge_id: e for e in all_exam}
        assert by_id[e_exam_1.edge_id].invalid_at == now_box[0].isoformat()
        assert by_id[e_exam_2.edge_id].invalid_at is None

        stats = store.memory_graph_stats()
        assert stats["active_edges_count"] == 2
        assert stats["superseded_edges_count"] == 2
        assert stats["episodes_count"] == 2
    finally:
        store.close()


def test_sqlite_vec_upsert_search_and_offline_graceful_degradation(tmp_path: Path) -> None:
    """sqlite-vec stores float32 embeddings and EmbeddingProvider degrades cleanly when offline."""
    from sushi.core.memory_graph import VECTOR_DIM, EmbeddingProvider

    store, _cfg_dir, _data_dir = _make_store(tmp_path)
    try:
        v1 = [1.0] + [0.0] * (VECTOR_DIM - 1)
        v2 = [0.0, 1.0] + [0.0] * (VECTOR_DIM - 2)
        assert store.upsert_vector(item_id="edge:101", source_type="edge", embedding=v1) is True
        assert store.upsert_vector(item_id="edge:102", source_type="edge", embedding=v2) is True

        vec_hits = store.search_vectors(v1, limit=5)
        assert len(vec_hits) == 2
        assert vec_hits[0].item_id == "edge:101"
        assert vec_hits[0].distance < 1e-5

        # Offline / no API key degrades gracefully to None (FTS5+Graph fallback)
        provider = EmbeddingProvider(gemini_api_key="", onnx_model_path=None)
        assert provider.embed_sync("hello offline world") is None
        assert provider.health_label == "fts_graph_fallback"
    finally:
        store.close()


def test_hybrid_rrf_recall_under_200ms_on_5000_rows(tmp_path: Path) -> None:
    """Hybrid RRF recall combines FTS5 + sqlite-vec + active graph edges in <200ms on 5k rows."""
    import time

    from sushi.core.memory_graph import VECTOR_DIM

    store, _cfg_dir, _data_dir = _make_store(tmp_path)
    try:
        # Populate 5,000+ synthetic rows across observations, knowledge_notes, edges, and vectors
        now_iso = datetime(2026, 12, 12, 10, 0, tzinfo=UTC).isoformat()
        with store._lock:
            store._conn.executemany(
                """
                INSERT INTO memory_observations(
                    session_id, kind, title, summary, full_text, token_est, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        "bench",
                        "fact",
                        f"Observation {i}: routine log entry",
                        f"Routine telemetry summary {i}",
                        f"Full text body for telemetry observation {i}",
                        16,
                        now_iso,
                    )
                    for i in range(2500)
                ],
            )
            store._conn.executemany(
                """
                INSERT INTO knowledge_notes(
                    topic, content, evidence_ref, content_hash,
                    salience, access_count, archived, last_accessed_at,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, 1.0, 0, 0, ?, ?, ?)
                """,
                [
                    (
                        f"note-topic-{i}",
                        f"Synthesized background note {i} about system tasks.",
                        f"ev-{i}",
                        f"hash-{i}",
                        now_iso,
                        now_iso,
                        now_iso,
                    )
                    for i in range(1500)
                ],
            )
            store._conn.executemany(
                """
                INSERT INTO memory_entities(
                    name, canonical_key, entity_type, summary,
                    created_at, updated_at, last_accessed_at
                )
                VALUES (?, ?, 'concept', '', ?, ?, ?)
                """,
                [
                    (f"Entity {i}", f"concept:entity_{i}", now_iso, now_iso, now_iso)
                    for i in range(1000)
                ],
            )
            store._conn.executemany(
                """
                INSERT INTO memory_edges(
                    source_entity_id, target_entity_id, relation, fact_text,
                    confidence, episode_id, valid_at, invalid_at, expired_at, created_at
                )
                VALUES (?, ?, 'RELATED_TO', ?, 0.9, NULL, ?, NULL, NULL, ?)
                """,
                [
                    (
                        (i % 999) + 1,
                        ((i + 1) % 999) + 1,
                        f"Synthetic graph relationship {i} on local workstation.",
                        now_iso,
                        now_iso,
                    )
                    for i in range(1000)
                ],
            )
            store._conn.commit()

        # Insert target active vs superseded bi-temporal facts + matching vector
        ep = store.record_episode(source_type="chat", summary="Spotify plan switch")
        old_edge = store.upsert_bi_temporal_edge(
            source_name="User",
            source_type="person",
            target_name="Spotify Free",
            target_type="service",
            relation="SPOTIFY_PLAN",
            fact_text="User listens on Spotify Free with ads.",
            episode_id=ep.episode_id,
        )
        new_edge = store.upsert_bi_temporal_edge(
            source_name="User",
            source_type="person",
            target_name="Spotify Premium",
            target_type="service",
            relation="SPOTIFY_PLAN",
            fact_text="User upgraded to Spotify Premium ad-free plan.",
            episode_id=ep.episode_id,
            embedding=[0.9, 0.1] + [0.0] * (VECTOR_DIM - 2),
        )
        assert old_edge.edge_id != new_edge.edge_id

        # Seed 500 background vectors
        noise_vec = [0.0, 0.0, 1.0] + [0.0] * (VECTOR_DIM - 3)
        for i in range(500):
            store.upsert_vector(
                item_id=f"obs:{i + 1}", source_type="observation", embedding=noise_vec
            )

        query_vec = [0.9, 0.1] + [0.0] * (VECTOR_DIM - 2)
        t0 = time.perf_counter()
        hits = store.hybrid_recall("Spotify plan", limit=10, query_embedding=query_vec)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        assert elapsed_ms < 200.0, f"Hybrid recall took {elapsed_ms:.1f} ms (>= 200 ms)"
        assert hits, "Expected hybrid recall hits"
        assert hits[0].item_id == f"edge:{new_edge.edge_id}"
        assert all(h.item_id != f"edge:{old_edge.edge_id}" for h in hits)
    finally:
        store.close()


async def test_async_extraction_skips_trivial_tier0_and_batches_substantive_turns(
    tmp_path: Path,
) -> None:
    """Trivial Tier-0 commands enqueue 0 LLM calls; substantive turns run 1 JSON LLM call."""
    import json

    from sushi.core.memory_graph import EmbeddingProvider, MemoryExtractionWorker
    from sushi.core.router import RouterResponse

    class _CountingExtractionRouter:
        def __init__(self) -> None:
            self.calls: list[dict[str, object]] = []

        async def complete(self, messages: list[object], **kwargs: object) -> RouterResponse:
            self.calls.append({"messages": messages, "kwargs": kwargs})
            payload = {
                "episode_summary": "User upgraded Spotify to Premium and moved exam to Tuesday.",
                "facts": [
                    {
                        "source": "User",
                        "source_type": "person",
                        "relation": "SPOTIFY_PLAN",
                        "target": "Spotify Premium",
                        "target_type": "service",
                        "fact_text": "User switched from Spotify Free to Spotify Premium.",
                        "supersedes": True,
                    },
                    {
                        "source": "Exam",
                        "source_type": "event",
                        "relation": "SCHEDULED_ON",
                        "target": "Tuesday",
                        "target_type": "date",
                        "fact_text": "My exam moved to Tuesday.",
                        "supersedes": True,
                    },
                ],
            }
            return RouterResponse(
                text=json.dumps(payload),
                provider="gemini",
                model="gemini-3.8-flash",
                latency_ms=12.0,
            )

    store, _cfg_dir, _data_dir = _make_store(tmp_path)
    router = _CountingExtractionRouter()
    embeddings = EmbeddingProvider(gemini_api_key="", onnx_model_path=None)
    worker = MemoryExtractionWorker(memory=store, router=router, embeddings=embeddings)
    try:
        # Seed prior facts to verify supersession from extracted turn
        store.upsert_bi_temporal_edge(
            source_name="User",
            source_type="person",
            target_name="Spotify Free",
            target_type="service",
            relation="SPOTIFY_PLAN",
            fact_text="User uses Spotify Free.",
        )
        store.upsert_bi_temporal_edge(
            source_name="Exam",
            source_type="event",
            target_name="Monday",
            target_type="date",
            relation="SCHEDULED_ON",
            fact_text="My exam is on Monday.",
        )

        worker.start()
        for trivial in ("play song", "set volume 45", "battery", "what time is it"):
            enqueued = worker.enqueue_turn(
                session_id="s-ext",
                user_text=trivial,
                assistant_text="OK",
                fast_path_matched=(trivial == "battery"),
            )
            assert enqueued is False

        await worker.drain(timeout_s=2.0)
        assert len(router.calls) == 0
        assert worker.stats()["skipped_trivial"] == 4

        enqueued_real = worker.enqueue_turn(
            session_id="s-ext",
            user_text="I switched from Spotify Free to Premium, and my exam moved to Tuesday.",
            assistant_text="Got it, updated your plan and exam schedule.",
            raw_message_ids=[10, 11],
        )
        assert enqueued_real is True
        await worker.drain(timeout_s=3.0)

        assert len(router.calls) == 1
        assert worker.stats()["llm_calls"] == 1
        assert worker.stats()["edges_written"] == 2

        active_edges = store.query_edges("Spotify", limit=10)
        assert len(active_edges) == 1
        assert "Premium" in active_edges[0].fact_text

        all_exam = store.query_edges("exam", limit=10, include_invalid=True)
        assert len(all_exam) == 2
        assert sum(1 for e in all_exam if e.invalid_at is None) == 1
        assert sum(1 for e in all_exam if e.invalid_at is not None) == 1
    finally:
        await worker.stop()
        store.close()


def test_memory_write_approval_remains_locked_on_for_memory_md(tmp_path: Path) -> None:
    """memory.write_approval remains constitutionally locked to True for Tier-3 MEMORY.md."""
    import pytest

    from sushi.core.config import SecurityPolicyError, SushiConfig

    with pytest.raises(SecurityPolicyError, match="SUSHI_MEMORY_WRITE_APPROVAL"):
        SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            memory_write_approval=False,
        ).validate()

    store, _cfg_dir, data_dir = _make_store(tmp_path)
    try:
        req = store.propose_tier3_write(
            session_id="s-lock",
            target_file="MEMORY.md",
            new_content="# MEMORY\n- Keep write approval locked.\n",
            summary="Propose MEMORY.md edit",
        )
        assert req.tier == "red"
        assert not (data_dir / "MEMORY.md").exists()
    finally:
        store.close()


def test_server_memory_overview_search_timeline_observations_and_s10_dom(tmp_path: Path) -> None:
    """S10 overview exposes graph/vector health; search/timeline/observations work end-to-end."""
    from fastapi.testclient import TestClient

    from sushi.core.config import SushiConfig
    from sushi.server.app import STATIC_DIR, create_app

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nYou are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="test-secret-stage6-123",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    store = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    app = create_app(cfg, memory=store)
    with TestClient(app) as client:
        login = client.post("/api/auth/login", json={"secret": "test-secret-stage6-123"})
        assert login.status_code == 200

        store.upsert_bi_temporal_edge(
            source_name="User",
            source_type="person",
            target_name="Spotify Free",
            target_type="service",
            relation="SPOTIFY_PLAN",
            fact_text="User was on Spotify Free.",
        )
        store.upsert_bi_temporal_edge(
            source_name="User",
            source_type="person",
            target_name="Spotify Premium",
            target_type="service",
            relation="SPOTIFY_PLAN",
            fact_text="User switched to Spotify Premium.",
        )
        obs = store.add_observation(
            session_id="s10",
            kind="fact",
            title="Spotify billing receipt",
            summary="Monthly Premium renewal active",
            full_text="Full payload: Spotify Premium monthly subscription confirmed.",
        )

        ov = client.get("/api/memory/overview")
        assert ov.status_code == 200
        ov_data = ov.json()
        assert "graph_stats" in ov_data
        gstats = ov_data["graph_stats"]
        assert gstats["entities_count"] == 3
        assert gstats["active_edges_count"] == 1
        assert gstats["superseded_edges_count"] == 1
        assert gstats["vec_enabled"] is True

        sr = client.get("/api/memory/search", params={"q": "Spotify Premium"})
        assert sr.status_code == 200
        sr_hits = sr.json()["hits"]
        assert any(h["source"] == "graph_edge" for h in sr_hits)

        # Layer 2 timeline (observation anchor & entity history)
        tl_obs = client.get("/api/memory/timeline", params={"anchor_id": obs.obs_id})
        assert tl_obs.status_code == 200
        assert any(item["obs_id"] == obs.obs_id for item in tl_obs.json()["observations"])

        tl_ent = client.get("/api/memory/timeline", params={"entity": "User"})
        assert tl_ent.status_code == 200
        assert len(tl_ent.json()["edges"]) == 2

        # Layer 3 get_observations
        obs_res = client.get("/api/memory/observations", params={"ids": str(obs.obs_id)})
        assert obs_res.status_code == 200
        full_txt = obs_res.json()["observations"][0]["full_text"]
        assert "Spotify Premium monthly subscription" in full_txt

    store.close()

    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for required_id in (
        "memory-entities-badge",
        "memory-edges-badge",
        "memory-vec-badge",
    ):
        assert f'id="{required_id}"' in html, f"Missing S10 DOM id {required_id}"


def test_chat_endpoint_skips_tier0_and_extracts_substantive_turn_async(tmp_path: Path) -> None:
    """POST /api/chat skips Tier-0 extraction and runs 1 async JSON call on substantive turns."""
    import json
    from collections.abc import AsyncIterator, Sequence
    from typing import Any

    from fastapi.testclient import TestClient

    from sushi.core.config import SushiConfig
    from sushi.core.router import ChatMessage, RouterResponse, StreamChunk, TaskProfile
    from sushi.server.app import create_app

    class _FakeDualRouter:
        def __init__(self) -> None:
            self.stream_calls: list[list[ChatMessage]] = []
            self.complete_calls: list[list[ChatMessage]] = []

        async def stream(
            self,
            messages: Sequence[ChatMessage],
            *,
            profile: TaskProfile = TaskProfile.FAST,
            **_kwargs: Any,
        ) -> AsyncIterator[StreamChunk]:
            self.stream_calls.append(list(messages))
            yield StreamChunk(
                delta="Got it, updated your music plan.",
                provider="gemini",
                model="gemini-3.8-flash",
            )

        async def complete(
            self,
            messages: Sequence[ChatMessage],
            *,
            profile: TaskProfile = TaskProfile.FAST,
            **_kwargs: Any,
        ) -> RouterResponse:
            self.complete_calls.append(list(messages))
            payload = {
                "episode_summary": "User switched from Spotify Free to Premium.",
                "facts": [
                    {
                        "source": "User",
                        "source_type": "person",
                        "relation": "SPOTIFY_PLAN",
                        "target": "Spotify Premium",
                        "target_type": "service",
                        "fact_text": "User switched from Spotify Free to Spotify Premium.",
                        "supersedes": True,
                    }
                ],
            }
            return RouterResponse(
                text=json.dumps(payload),
                provider="gemini",
                model="gemini-3.8-flash",
                latency_ms=10.0,
            )

        async def aclose(self) -> None:
            return None

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nYou are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="test-secret-chat-stage6",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    store = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    fake_router = _FakeDualRouter()
    app = create_app(cfg, memory=store, router=fake_router)  # type: ignore[arg-type]
    try:
        with TestClient(app) as client:
            login_res = client.post("/api/auth/login", json={"secret": "test-secret-chat-stage6"})
            assert login_res.status_code == 200

            # 1. Tier-0 fast-path turn -> 0 extraction calls
            r_fp = client.post(
                "/api/chat",
                json={"session_id": "c1", "text": "battery"},
            )
            assert r_fp.status_code == 200
            assert len(fake_router.complete_calls) == 0

            # 2. Substantive turn -> 1 async extraction call
            r_chat = client.post(
                "/api/chat",
                json={
                    "session_id": "c1",
                    "text": "I switched from Spotify Free to Spotify Premium today.",
                },
            )
            assert r_chat.status_code == 200

            # Give background task a brief moment to complete
            import time

            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if app.state.memory_extractor.stats()["processed"] >= 1:
                    break
                time.sleep(0.02)

            assert len(fake_router.complete_calls) == 1
            active_edges = store.query_edges("Spotify", limit=5)
            assert len(active_edges) == 1
            assert "Premium" in active_edges[0].fact_text

            # 3. build_prompt_context injects active graph fact with byte-identical prefix
            prefix_before = store.build_static_prefix()
            ctx = store.build_prompt_context(session_id="c2", query="Spotify plan")
            assert ctx[0].content == prefix_before
            trailing = "\n".join(m.content for m in ctx[1:])
            assert "Spotify Premium" in trailing
            assert sum(len(m.content) for m in ctx) <= MAX_CONTEXT_CHARS
    finally:
        store.close()


def test_query_edges_and_context_match_entity_names_not_in_fact_text(tmp_path: Path) -> None:
    """query_edges and build_prompt_context match entity names even if omitted in fact_text."""
    store, _cfg_dir, _data_dir = _make_store(tmp_path)
    try:
        store.upsert_bi_temporal_edge(
            source_name="Project Aurora",
            source_type="project",
            target_name="Rust Crate",
            target_type="concept",
            relation="USES_STACK",
            fact_text="Migrated audio pipeline to zero-copy ring buffer.",
        )
        hits = store.query_edges("Aurora", limit=5)
        assert len(hits) == 1
        assert "ring buffer" in hits[0].fact_text

        ctx = store.build_prompt_context(session_id="ent-q", query="Aurora")
        trailing = "\n".join(m.content for m in ctx[1:])
        assert "zero-copy ring buffer" in trailing
    finally:
        store.close()


def test_observations_and_notes_vector_indexing_and_api_search_embedding(
    tmp_path: Path, monkeypatch: object
) -> None:
    """Observations/notes store vec0 embeddings and /api/memory/search uses embed_async."""
    import pytest
    from fastapi.testclient import TestClient

    from sushi.core.config import SushiConfig
    from sushi.core.memory_graph import VECTOR_DIM
    from sushi.server.app import create_app

    mp = monkeypatch
    assert isinstance(mp, pytest.MonkeyPatch)

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nYou are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")

    store = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    cfg = SushiConfig(
        app_secret="test-secret-vec-search",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    app = create_app(cfg, memory=store)
    try:
        obs_vec = [0.0, 0.0, 0.0, 1.0] + [0.0] * (VECTOR_DIM - 4)
        note_vec = [0.0, 0.0, 0.0, 0.0, 1.0] + [0.0] * (VECTOR_DIM - 5)
        obs = store.add_observation(
            session_id="v1",
            kind="fact",
            title="Audio hardware calibration",
            summary="Microphone gain tuned",
            full_text="Full calibration log for Realtek array.",
            embedding=obs_vec,
        )
        note = store.add_knowledge_note(
            topic="gpu-constraint",
            content="Broadwell-U forbids backdrop-filter blur.",
            evidence_ref="AGENTS.md",
            embedding=note_vec,
        )
        assert store.memory_graph_stats()["vectors_count"] == 2

        embed_queries: list[str] = []

        async def _fake_embed_async(text: str) -> list[float]:
            embed_queries.append(text)
            return obs_vec

        with TestClient(app) as client:
            mp.setattr(app.state.embedding_provider, "embed_async", _fake_embed_async)
            login_res = client.post("/api/auth/login", json={"secret": "test-secret-vec-search"})
            assert login_res.status_code == 200

            # Query has zero lexical overlap with obs title/summary, so only vec0 can match!
            sr = client.get("/api/memory/search", params={"q": "unrelated semantic probe"})
            assert sr.status_code == 200
            assert embed_queries == ["unrelated semantic probe"]
            hits = sr.json()["hits"]
            assert any(h["id"] == f"obs:{obs.obs_id}" for h in hits)
            assert note.note_id >= 1
    finally:
        store.close()


def test_trivial_tier0_patterns_extended_skip_extraction() -> None:
    """Additional Tier-0 fast-path utterances are classified as trivial."""
    from sushi.core.memory_graph import is_trivial_turn

    for cmd in ("cpu and ram", "2 + 2", "pause spotify", "previous track", "125 * 48 equals"):
        assert is_trivial_turn(cmd) is True, f"Expected trivial for {cmd!r}"
    assert is_trivial_turn("My dentist appointment moved to Friday 3pm.") is False


def test_s10_memory_inspector_dom_renders_graph_and_vector_badges() -> None:
    """Memory (S10) Node DOM renders entities, active vs superseded edges, and vec health."""
    import json
    import re
    import shutil
    import subprocess

    from sushi.server.app import STATIC_DIR

    node_bin = shutil.which("node")
    assert node_bin is not None, "Node binary required to verify static/app.js S10 rendering"

    html_text = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    html_ids = sorted(set(re.findall(r'\bid="([^"]+)"', html_text)))
    app_js_literal = json.dumps((STATIC_DIR / "app.js").read_text(encoding="utf-8"))
    html_ids_literal = json.dumps(html_ids)

    harness = (
        f"""
const vm = require("vm");
const HTML_IDS = {html_ids_literal};
const code = {app_js_literal};
"""
        + r"""
const idMap = new Map();
function makeEl(tag, id) {
  const classes = new Set();
  const attrs = new Map();
  const listeners = new Map();
  const el = {
    tagName: String(tag || "DIV").toUpperCase(),
    id: id || "",
    textContent: "",
    value: "",
    disabled: false,
    children: [],
    dataset: {},
    classList: {
      add: (...c) => c.forEach((x) => classes.add(x)),
      remove: (...c) => c.forEach((x) => classes.delete(x)),
      toggle: (c, f) => {
        if (f === undefined) {
          return classes.has(c) ? !classes.delete(c) : (classes.add(c), true);
        }
        if (f) { classes.add(c); return true; }
        classes.delete(c);
        return false;
      },
      contains: (c) => classes.has(c),
    },
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: (k) => (attrs.has(k) ? attrs.get(k) : null),
    appendChild: (ch) => { el.children.push(ch); return ch; },
    append: (...chs) => chs.forEach((c) => el.children.push(c)),
    addEventListener: (ev, fn) => {
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    },
    querySelectorAll: () => [],
    querySelector: () => null,
  };
  return el;
}
for (const id of HTML_IDS) idMap.set(id, makeEl("div", id));
const windowObj = {
  location: { protocol: "http:", host: "127.0.0.1:8090", pathname: "/" },
  addEventListener: () => {},
  matchMedia: () => ({ matches: false }),
};
const sandbox = {
  window: windowObj,
  self: windowObj,
  location: windowObj.location,
  document: {
    getElementById: (id) => idMap.get(id) || null,
    createElement: (tag) => makeEl(tag, ""),
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {},
  },
  navigator: {},
  localStorage: { getItem: () => null, setItem: () => {} },
  fetch: async () => ({ ok: true, status: 200, json: async () => ({}) }),
  WebSocket: function FakeWs() {
    this.readyState = 1;
    this.addEventListener = () => {};
    this.close = () => {};
  },
  console,
  setTimeout,
  clearTimeout,
  setInterval: () => 1,
  clearInterval: () => {},
  URL,
  URLSearchParams,
};
vm.createContext(sandbox);
vm.runInContext(code, sandbox);

sandbox.renderMemoryOverview({
  files: [],
  knowledge_notes_count: 1050,
  graph_stats: {
    entities_count: 42,
    active_edges_count: 19,
    superseded_edges_count: 7,
    vectors_count: 18,
    vec_enabled: true,
    embedding_backend: "gemini_cloud",
  },
});

const entText = idMap.get("memory-entities-badge").textContent;
const edgText = idMap.get("memory-edges-badge").textContent;
const vecText = idMap.get("memory-vec-badge").textContent;
if (entText !== "ENTITIES: 42") throw new Error("Unexpected entities badge: " + entText);
if (!edgText.includes("19 active") || !edgText.includes("7 superseded")) {
  throw new Error("Unexpected edges badge: " + edgText);
}
if (!vecText.includes("GEMINI_CLOUD") || !vecText.includes("18")) {
  throw new Error("Unexpected vec badge: " + vecText);
}

sandbox.renderMemoryOverview({
  files: [],
  knowledge_notes_count: 5,
  graph_stats: {
    entities_count: 2,
    active_edges_count: 1,
    superseded_edges_count: 0,
    vec_enabled: false,
  },
});
if (idMap.get("memory-vec-badge").textContent !== "VEC: FTS+GRAPH") {
  throw new Error("Expected fallback VEC badge");
}
"""
    )
    proc = subprocess.run(
        [node_bin, "-"],
        input=harness,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
        timeout=15.0,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
