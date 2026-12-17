"""Tests for Slice 3: SQLite relay idempotency, RelayClient signing, and WakeDrainWorker."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from sushi.core.config import SushiConfig, SushiMode
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.relay.client import RelayClient, RelayClientError
from sushi.relay.middleware import (
    ORIGIN_SIGNATURE_HEADER,
    ORIGIN_TIMESTAMP_HEADER,
    verify_origin_headers,
)
from sushi.relay.wake_drain import WakeDrainWorker
from sushi.server.app import create_app


def test_memory_relay_event_idempotency(tmp_path: Path) -> None:
    """processed_relay_events enforces INSERT OR IGNORE idempotency in SQLite."""
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    store = MemoryStore(data_dir=tmp_path / "data", config_dir=cfg_dir)
    try:
        assert store.is_relay_event_processed("evt-1") is False
        assert store.mark_relay_event_processed("evt-1") is True
        assert store.is_relay_event_processed("evt-1") is True
        # Second mark is a no-op returning False
        assert store.mark_relay_event_processed("evt-1") is False
    finally:
        store.close()


async def test_relay_client_signs_queue_and_ack_requests() -> None:
    """RelayClient signs GET /api/relay/queue and POST /api/relay/ack with HMAC Origin Auth."""
    now = 1_700_000_000.0
    relay_secret = "relay-secret-789"
    captured: list[tuple[str, str, dict[str, str], bytes]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = request.content
        hdrs = {k: v for k, v in request.headers.items()}
        captured.append((request.method, str(request.url.raw_path, "ascii"), hdrs, body))
        if request.url.path == "/api/relay/queue":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": 2,
                            "idempotency_key": "k2",
                            "session_id": "s1",
                            "kind": "chat",
                            "payload": {"text": "second"},
                            "created_at": 100,
                            "expires_at": 200,
                        },
                        {
                            "id": 1,
                            "idempotency_key": "k1",
                            "session_id": "s1",
                            "kind": "voice_transcript",
                            "payload": {"text": "first"},
                            "created_at": 90,
                            "expires_at": 200,
                        },
                    ]
                },
            )
        if request.url.path == "/api/relay/ack":
            return httpx.Response(200, json={"acked": 2})
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = RelayClient(
        relay_url="https://sushi-relay.example.workers.dev",
        relay_secret=relay_secret,
        http_client=http,
        clock=lambda: now,
    )
    try:
        items = await client.fetch_queue(limit=25)
        assert [item.id for item in items] == [1, 2]

        acked = await client.ack_items([1, 2])
        assert acked == 2

        for method, path_and_query, hdrs, body in captured:
            ok, reason = verify_origin_headers(
                relay_secret=relay_secret,
                method=method,
                path_and_query=path_and_query,
                body=body,
                timestamp_raw=hdrs.get(ORIGIN_TIMESTAMP_HEADER.lower()),
                signature_raw=hdrs.get(ORIGIN_SIGNATURE_HEADER.lower()),
                now=now,
            )
            assert ok, f"Signature verification failed: {reason}"
    finally:
        await http.aclose()


async def test_wake_drain_strict_fifo_commit_before_ack_and_flaky_ack_idempotency(
    tmp_path: Path,
) -> None:
    """WakeDrainWorker drains in id ASC order, commits locally before ack, and dedupes retries."""
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    store = MemoryStore(data_dir=tmp_path / "data", config_dir=cfg_dir)

    pending_approval = store.propose_tier3_write(
        session_id="s-wake",
        target_file="USER.md",
        new_content="# USER\nUpdated via wake drain\n",
        summary="Update USER.md",
    )

    queue_rows = [
        {
            "id": 10,
            "idempotency_key": "evt-10",
            "session_id": "s-wake",
            "kind": "chat",
            "payload": {"text": "First message while asleep"},
            "created_at": 100,
            "expires_at": 9999999999,
        },
        {
            "id": 11,
            "idempotency_key": "evt-11",
            "session_id": "s-wake",
            "kind": "voice_transcript",
            "payload": {"text": "Second voice note"},
            "created_at": 101,
            "expires_at": 9999999999,
        },
        {
            "id": 12,
            "idempotency_key": "evt-12",
            "session_id": "s-wake",
            "kind": "approval_decision",
            "payload": {"request_id": pending_approval.request_id, "decision": "approve"},
            "created_at": 102,
            "expires_at": 9999999999,
        },
        {
            "id": 13,
            "idempotency_key": "evt-13",
            "session_id": "s-wake",
            "kind": "action",
            "payload": {"text": "Check inbox"},
            "created_at": 103,
            "expires_at": 9999999999,
        },
    ]
    ack_attempts = 0
    acked_ids: set[int] = set()

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal ack_attempts
        if request.url.path == "/api/relay/queue":
            remaining = [r for r in queue_rows if r["id"] not in acked_ids]
            return httpx.Response(200, json={"items": remaining})
        if request.url.path == "/api/relay/ack":
            ack_attempts += 1
            if ack_attempts == 1:
                # Simulate Wi-Fi drop AFTER local SQLite commit
                return httpx.Response(503, json={"detail": "transient wifi drop"})
            body = json.loads(request.content.decode("utf-8"))
            for item_id in body["ids"]:
                acked_ids.add(int(item_id))
            return httpx.Response(200, json={"acked": len(body["ids"])})
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = RelayClient(
        relay_url="https://sushi-relay.example.workers.dev",
        relay_secret="relay-secret-789",
        http_client=http,
    )
    worker = WakeDrainWorker(client=client, memory=store, interval_seconds=30.0)

    try:
        # First drain commits locally, then fails on ack -> raises explicit RelayClientError
        with pytest.raises(RelayClientError):
            await worker.drain_once()

        # Local SQLite ALREADY committed all 4 items in strict FIFO order
        turns = store.get_tier1_window("s-wake")
        assert [t.content for t in turns] == [
            "First message while asleep",
            "Second voice note",
            "Check inbox",
        ]
        assert "Updated via wake drain" in (tmp_path / "data" / "USER.md").read_text(
            encoding="utf-8"
        )

        # Second drain skips duplicate idempotency keys and succeeds on ack
        count2 = await worker.drain_once()
        assert count2 == 0
        assert acked_ids == {10, 11, 12, 13}
        turns_after = store.get_tier1_window("s-wake")
        assert len(turns_after) == 3
    finally:
        await http.aclose()
        store.close()


async def test_wake_drain_exponential_backoff_on_worker_errors(tmp_path: Path) -> None:
    """WakeDrainWorker backs off 5s -> 10s -> 20s -> 60s cap on transient Worker errors."""
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    store = MemoryStore(data_dir=tmp_path / "data", config_dir=cfg_dir)

    async def failing_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(502, json={"detail": "bad gateway"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(failing_handler))
    client = RelayClient(
        relay_url="https://sushi-relay.example.workers.dev",
        relay_secret="relay-secret-789",
        http_client=http,
    )
    recorded_sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        recorded_sleeps.append(seconds)
        if len(recorded_sleeps) >= 5:
            raise asyncio.CancelledError

    worker = WakeDrainWorker(
        client=client,
        memory=store,
        interval_seconds=30.0,
        sleep_fn=fake_sleep,
    )
    try:
        with pytest.raises(asyncio.CancelledError):
            await worker.run_loop()
        assert recorded_sleeps == [5.0, 10.0, 20.0, 60.0, 60.0]
    finally:
        await http.aclose()
        store.close()


def test_local_mode_never_creates_wake_drain_worker(tmp_path: Path) -> None:
    """SUSHI_MODE=local boots FastAPI with zero RelayClient or WakeDrainWorker overhead."""
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    cfg = SushiConfig(
        mode=SushiMode.LOCAL,
        app_secret="secret-123",
        data_dir=tmp_path / "data",
        config_dir=cfg_dir,
    )
    memory = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir)
    llm_http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={}))
    )
    stt_http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={}))
    )
    router = LLMRouter(cfg, client=llm_http)
    app = create_app(cfg, memory=memory, router=router, stt_client=stt_http)

    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        assert getattr(app.state, "wake_drain_worker", None) is None
    memory.close()


async def test_wake_drain_offline_dns_error_suppresses_warning_spam(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """DEF-17: Offline/DNS errors in WakeDrainWorker avoid repeated WARNING log spam."""
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    store = MemoryStore(data_dir=tmp_path / "data", config_dir=cfg_dir)

    async def dns_failing_handler(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("[Errno 11001] getaddrinfo failed")

    http = httpx.AsyncClient(transport=httpx.MockTransport(dns_failing_handler))
    client = RelayClient(
        relay_url="https://sushi-relay.example.workers.dev",
        relay_secret="relay-secret-789",
        http_client=http,
    )
    recorded_sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        recorded_sleeps.append(seconds)
        if len(recorded_sleeps) >= 4:
            raise asyncio.CancelledError

    worker = WakeDrainWorker(
        client=client,
        memory=store,
        interval_seconds=30.0,
        sleep_fn=fake_sleep,
    )
    try:
        with (
            caplog.at_level(logging.DEBUG, logger="sushi.relay.wake_drain"),
            pytest.raises(asyncio.CancelledError),
        ):
            await worker.run_loop()
        assert recorded_sleeps == [5.0, 10.0, 20.0, 60.0]
        assert not any(rec.levelno >= logging.WARNING for rec in caplog.records)
        info_msgs = [rec for rec in caplog.records if rec.levelno == logging.INFO]
        assert len(info_msgs) == 1
    finally:
        await http.aclose()
        store.close()
