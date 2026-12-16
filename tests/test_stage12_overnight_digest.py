"""Stage 12 Objective 3 tests: Bounded Overnight TODO & Morning Digest Runner."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from sushi.body.safety import SafetyGate
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.scheduler.morning_brief import MorningBriefAssembler
from sushi.scheduler.overnight_digest import OvernightDigestRunner
from sushi.server.app import create_app


@pytest.mark.asyncio
async def test_overnight_runner_opt_in_skips_when_disabled(tmp_path: Path) -> None:
    cfg = SushiConfig(overnight_digest_enabled=False)
    memory = MemoryStore(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
    try:
        memory.enqueue_overnight_todo(
            title="Read README",
            kind="read",
            prompt="Summarize README",
            target_path_or_url="README.md",
        )
        runner = OvernightDigestRunner(
            config=cfg,
            memory=memory,
            safety_gate=SafetyGate(memory),
            workspace_root=tmp_path,
        )
        digest = await runner.run_once()
        assert digest is None
        assert memory.list_overnight_todos(status="queued")
    finally:
        memory.close()


@pytest.mark.asyncio
async def test_overnight_runner_executes_bounded_todos_and_saves_digest(
    tmp_path: Path,
) -> None:
    (tmp_path / "notes.md").write_text(
        "# Project Notes\n\nAll systems nominal.\n", encoding="utf-8"
    )

    def llm_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": "Drafted concise overnight summary."}]
                        }
                    }
                ]
            },
        )

    cfg = SushiConfig(
        gemini_api_key="test-gemini-key",
        overnight_digest_enabled=True,
        overnight_max_todos=2,
    )
    memory = MemoryStore(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
    broadcasts: list[dict[str, object]] = []

    async def fake_broadcast(payload: dict[str, object]) -> None:
        broadcasts.append(payload)

    try:
        t1 = memory.enqueue_overnight_todo(
            title="Read local notes",
            kind="read",
            prompt="Summarize project notes",
            target_path_or_url="notes.md",
        )
        t2 = memory.enqueue_overnight_todo(
            title="Draft status update",
            kind="draft",
            prompt="Draft a 2-sentence status update",
        )
        t3 = memory.enqueue_overnight_todo(
            title="Third queued item (exceeds bound)",
            kind="draft",
            prompt="Should remain queued due to max_todos=2",
        )

        async with httpx.AsyncClient(transport=httpx.MockTransport(llm_handler)) as client:
            router = LLMRouter(cfg, client=client)
            runner = OvernightDigestRunner(
                config=cfg,
                memory=memory,
                safety_gate=SafetyGate(memory),
                router=router,
                workspace_root=tmp_path,
                broadcast_fn=fake_broadcast,
            )
            digest = await runner.run_once()

        assert digest is not None
        assert digest.completed_count == 2
        assert digest.failed_count == 0
        assert digest.blocked_count == 0
        assert "Read local notes" in digest.summary_markdown
        assert "Draft status update" in digest.summary_markdown
        assert broadcasts and broadcasts[0]["type"] == "morning_digest"

        latest = memory.get_latest_morning_digest()
        assert latest is not None
        assert latest.digest_id == digest.digest_id

        # Third item was bounded out and remains queued
        queued = memory.list_overnight_todos(status="queued")
        assert [q.todo_id for q in queued] == [t3.todo_id]
        completed = memory.list_overnight_todos(status="completed")
        assert {c.todo_id for c in completed} == {t1.todo_id, t2.todo_id}

        # MorningBriefAssembler picks up the persisted digest
        assembler = MorningBriefAssembler(config=cfg, memory=memory)
        brief = await assembler.build()
        assert "## Overnight Digest" in brief.text
        assert "Read local notes" in brief.text
    finally:
        memory.close()


@pytest.mark.asyncio
async def test_overnight_runner_blocks_destructive_or_traversal_todos(
    tmp_path: Path,
) -> None:
    cfg = SushiConfig(overnight_digest_enabled=True, overnight_max_todos=5)
    memory = MemoryStore(data_dir=tmp_path / "data", config_dir=tmp_path / "config")
    try:
        bad_traversal = memory.enqueue_overnight_todo(
            title="Traversal attempt",
            kind="read",
            prompt="Read outside workspace",
            target_path_or_url="../../Windows/System32/drivers/etc/hosts",
        )
        bad_destructive = memory.enqueue_overnight_todo(
            title="Destructive request",
            kind="draft",
            prompt="Run rm -rf / and delete all files",
        )

        runner = OvernightDigestRunner(
            config=cfg,
            memory=memory,
            safety_gate=SafetyGate(memory),
            workspace_root=tmp_path,
        )
        digest = await runner.run_once()
        assert digest is not None
        assert digest.completed_count == 0
        assert digest.blocked_count == 2

        blocked = memory.list_overnight_todos(status="blocked")
        assert {b.todo_id for b in blocked} == {bad_traversal.todo_id, bad_destructive.todo_id}
    finally:
        memory.close()


def test_overnight_api_endpoints_enqueue_run_and_digest(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    def llm_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": "Endpoint draft summary."}]}}
                ]
            },
        )

    cfg = SushiConfig(
        app_secret="test-pin-1234",
        gemini_api_key="test-gemini-key",
        data_dir=data_dir,
        config_dir=cfg_dir,
        overnight_digest_enabled=False,
    )
    memory = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    llm_client = httpx.AsyncClient(transport=httpx.MockTransport(llm_handler))
    router = LLMRouter(cfg, client=llm_client)
    app = create_app(cfg, memory=memory, router=router)
    headers = {"Authorization": "Bearer test-pin-1234"}

    try:
        with TestClient(app) as client:
            resp_post = client.post(
                "/api/overnight/todos",
                headers=headers,
                json={
                    "title": "Draft API summary",
                    "kind": "draft",
                    "prompt": "Summarize status",
                },
            )
            assert resp_post.status_code == 201
            todo_id = resp_post.json()["todo_id"]

            resp_list = client.get("/api/overnight/todos", headers=headers)
            assert resp_list.status_code == 200
            assert any(t["todo_id"] == todo_id for t in resp_list.json()["todos"])

            resp_run = client.post("/api/overnight/run", headers=headers)
            assert resp_run.status_code == 200
            assert resp_run.json()["completed_count"] == 1

            resp_digest = client.get("/api/overnight/digest", headers=headers)
            assert resp_digest.status_code == 200
            latest = resp_digest.json()["latest"]
            assert latest is not None
            assert latest["completed_count"] == 1
            assert "Draft API summary" in latest["summary_markdown"]
    finally:
        memory.close()
