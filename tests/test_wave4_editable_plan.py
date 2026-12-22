"""TDD tests for Phase 8 (#14): editable plan card store & API before DRIVE / Orchestra runs."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.server.app import create_app


def _make_client(tmp_path: Path) -> TestClient:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    cfg = SushiConfig(
        app_secret="wave4-secret-xyz",
        gemini_api_key="test-gemini",
        groq_api_key="test-groq",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)

    async def fake_llm(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"candidates": []})

    router = LLMRouter(cfg, client=httpx.AsyncClient(transport=httpx.MockTransport(fake_llm)))
    app = create_app(cfg, memory=mem, router=router)
    client = TestClient(app, client=("127.0.0.1", 50000))
    return client


def test_editable_plan_store_reorder_delete_and_rejects_injected_step() -> None:
    """Users can reorder/delete draft steps, but cannot inject arbitrary unvetted step IDs."""
    from sushi.body.plan_store import EditablePlanStore, PlanError

    store = EditablePlanStore()
    plan = store.create_plan(
        kind="drive",
        title="Sort monthly invoices",
        session_id="s1",
        steps=[
            {"step_id": "a", "title": "Open Downloads", "tier": "green"},
            {"step_id": "b", "title": "Filter PDF invoices", "tier": "yellow"},
            {"step_id": "c", "title": "Move to Invoices folder", "tier": "red"},
        ],
    )
    assert plan.status == "draft"
    assert [s.step_id for s in plan.steps] == ["a", "b", "c"]

    # Reorder & delete in one call
    updated = store.update_steps(plan.plan_id, ["c", "a"])
    assert [s.step_id for s in updated.steps] == ["c", "a"]

    # Move step up/down
    moved = store.move_step(plan.plan_id, "a", "up")
    assert [s.step_id for s in moved.steps] == ["a", "c"]

    # Reject unknown injected step ID
    with pytest.raises(PlanError):
        store.update_steps(plan.plan_id, ["a", "injected-evil-step"])

    # Reject duplicate step IDs
    with pytest.raises(PlanError):
        store.update_steps(plan.plan_id, ["a", "a"])

    # Confirm locks plan from further edits
    approved = store.confirm_plan(plan.plan_id)
    assert approved.status == "approved"
    with pytest.raises(PlanError):
        store.delete_step(plan.plan_id, "a")


def test_editable_plan_cannot_confirm_empty_plan() -> None:
    """Deleting all steps prevents confirming an empty draft plan."""
    from sushi.body.plan_store import EditablePlanStore, PlanError

    store = EditablePlanStore()
    plan = store.create_plan(
        kind="orchestra",
        title="Build widget",
        session_id="s1",
        steps=[{"step_id": "s1", "title": "Scaffold docs", "tier": "yellow"}],
    )
    store.delete_step(plan.plan_id, "s1")
    with pytest.raises(PlanError):
        store.confirm_plan(plan.plan_id)


def test_wave4_plan_api_lifecycle_and_mobile_red_gate(tmp_path: Path) -> None:
    """API supports draft -> reorder/delete -> confirm/cancel; blocks mobile approve of Red plan."""
    client = _make_client(tmp_path)
    login = client.post("/api/auth/login", json={"secret": "wave4-secret-xyz"})
    assert login.status_code == 200

    res = client.post(
        "/api/plans",
        json={
            "kind": "drive",
            "title": "Organize invoices",
            "steps": [
                {"step_id": "s1", "title": "Scan folder", "tier": "green"},
                {"step_id": "s2", "title": "Group by month", "tier": "yellow"},
                {"step_id": "s3", "title": "Delete temp files", "tier": "red"},
            ],
        },
    )
    assert res.status_code == 201
    plan_id = res.json()["plan_id"]

    pending = client.get("/api/plans/pending")
    assert pending.status_code == 200
    assert any(p["plan_id"] == plan_id for p in pending.json()["plans"])

    # Reorder & remove s2
    upd = client.post(
        f"/api/plans/{plan_id}/steps",
        json={"ordered_step_ids": ["s3", "s1"]},
    )
    assert upd.status_code == 200
    assert [s["step_id"] for s in upd.json()["steps"]] == ["s3", "s1"]

    # Mobile client cannot confirm a plan containing a Red step
    mob_try = client.post(
        f"/api/plans/{plan_id}/confirm",
        headers={"X-Sushi-Client": "mobile"},
    )
    assert mob_try.status_code == 403

    # Local desktop confirms cleanly
    conf = client.post(f"/api/plans/{plan_id}/confirm")
    assert conf.status_code == 200
    assert conf.json()["status"] == "approved"
    assert [s["step_id"] for s in conf.json()["steps"]] == ["s3", "s1"]


def test_desktop_bar_contains_editable_plan_card_and_respects_csp(tmp_path: Path) -> None:
    """Expanded bar ships interactive plan card DOM IDs with zero CSP violations."""
    client = _make_client(tmp_path)
    html = client.get("/").text
    for dom_id in (
        "plan-editor-card",
        "plan-editor-kind",
        "plan-editor-title",
        "plan-steps-list",
        "plan-confirm-btn",
        "plan-cancel-btn",
    ):
        assert f'id="{dom_id}"' in html, f"Missing #{dom_id} in index.html"

    js = client.get("/static/app.js").text
    for forbidden in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
        ".style.",
    ):
        assert forbidden not in js, f"CSP violation {forbidden!r} in app.js"
