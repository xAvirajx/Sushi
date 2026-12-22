"""TDD tests for Phase 7 FastAPI routes: journal, playbooks, file search, and task inbox."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.server.app import create_app

APP_SECRET = "super-secret-pin-123"
TEST_LOCAL_BASE_URL = "http://127.0.0.1:8090"


class _FakeDraftRef:
    def __init__(self, draft_id: str = "draft-123", provider: str = "mock") -> None:
        self.draft_id = draft_id
        self.provider = provider


class _DraftOnlyInboxStub:
    """Stub inbox exposing create_draft only (asserts send_email is never invoked)."""

    is_configured = False

    def __init__(self) -> None:
        self.drafts: list[dict[str, Any]] = []
        self.send_called = False

    async def create_draft(
        self,
        *,
        to: str,
        subject: str,
        body: str,
        account_id: str | None = None,
    ) -> _FakeDraftRef:
        self.drafts.append(
            {"to": to, "subject": subject, "body": body, "account_id": account_id}
        )
        return _FakeDraftRef(draft_id=f"draft-{len(self.drafts)}", provider="mock")

    async def send_email(self, **_kwargs: Any) -> None:
        self.send_called = True
        raise AssertionError("send_email must never be called for draft handoff")

    async def aclose(self) -> None:
        return None


def _make_phase7_app(
    tmp_path: Path,
    *,
    inbox_service: Any | None = None,
    client_addr: tuple[str, int] = ("127.0.0.1", 50000),
) -> tuple[TestClient, MemoryStore, Any]:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    cfg = SushiConfig(
        app_secret=APP_SECRET,
        gemini_api_key="test-gemini-secret-xyz",
        groq_api_key="test-groq-secret-xyz",
        data_dir=data_dir,
        config_dir=cfg_dir,
        port=8090,
        tray_enabled=False,
        cron_enabled=False,
        inbox_enabled=False,
    )
    memory = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)

    sse = (
        "data: "
        + json.dumps({"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})
        + "\n\n"
    ).encode()

    async def _llm(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    async def _stt(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"text": "hello"})

    router = LLMRouter(cfg, client=httpx.AsyncClient(transport=httpx.MockTransport(_llm)))
    stt_client = httpx.AsyncClient(transport=httpx.MockTransport(_stt))

    app = create_app(
        cfg,
        memory=memory,
        router=router,
        stt_client=stt_client,
        inbox_service=inbox_service,
        clock=lambda: 1000.0,
    )
    client = TestClient(app, base_url=TEST_LOCAL_BASE_URL, client=client_addr)
    return client, memory, app


def _login(client: TestClient) -> None:
    resp = client.post(
        "/api/auth/login",
        json={"secret": APP_SECRET},
        headers={"Origin": TEST_LOCAL_BASE_URL},
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/journal/status", None),
        ("POST", "/api/journal/toggle", {"enabled": True}),
        ("GET", "/api/journal/entries", None),
        ("GET", "/api/journal/recall?q=today", None),
        ("POST", "/api/journal/milestone", {"title": "Shipped"}),
        ("POST", "/api/journal/sync-outbound", None),
        ("DELETE", "/api/journal/entries/1", None),
        ("DELETE", "/api/journal/entries", None),
        ("GET", "/api/playbooks", None),
        ("POST", "/api/playbooks/spotify-play/enable", None),
        ("POST", "/api/playbooks/spotify-play/disable", None),
        ("POST", "/api/playbooks/spotify-play/self-test", None),
        ("POST", "/api/playbooks/proposals/p1/decide", {"approved": False}),
        ("GET", "/api/playbooks/spotify-play/skill", None),
        ("GET", "/api/files/roots", None),
        ("POST", "/api/files/roots", {"path": "C:/tmp", "consent_granted": True}),
        ("DELETE", "/api/files/roots/r1", None),
        ("POST", "/api/files/index", None),
        ("GET", "/api/files/search?q=hello", None),
        ("POST", "/api/files/ask", {"question": "What is here?"}),
        (
            "POST",
            "/api/files/draft-handoff",
            {"file_paths": [], "to": "a@example.com", "subject": "Hi", "body": "Body"},
        ),
        ("GET", "/api/task-inbox", None),
        ("POST", "/api/task-inbox/delegations", {"title": "Task"}),
    ],
)
def test_all_phase7_endpoints_require_auth(
    tmp_path: Path, method: str, path: str, body: dict[str, Any] | None
) -> None:
    """Every Phase 7 endpoint rejects unauthenticated callers with 401 and sets CSP/no-store."""
    client, memory, _app = _make_phase7_app(tmp_path)
    try:
        with client:
            if method == "GET":
                resp = client.get(path)
            elif method == "POST":
                resp = client.post(path, json=body or {}, headers={"Origin": TEST_LOCAL_BASE_URL})
            else:
                resp = client.delete(path, headers={"Origin": TEST_LOCAL_BASE_URL})
            assert resp.status_code == 401, (
                f"{method} {path} returned {resp.status_code}: {resp.text}"
            )
            assert "default-src 'self'" in resp.headers.get("content-security-policy", "")
            assert resp.headers.get("cache-control") == "no-store"
    finally:
        memory.close()


def test_app_state_wiring_temp_db_and_shutdown_close(tmp_path: Path) -> None:
    """App exposes Phase 7 services on app.state, shares temp db_path, and closes index cleanly."""
    client, memory, app = _make_phase7_app(tmp_path)
    try:
        with client:
            assert hasattr(app.state, "day_journal")
            assert hasattr(app.state, "playbook_library")
            assert hasattr(app.state, "local_file_index")
            assert hasattr(app.state, "task_inbox")
            index = app.state.local_file_index
            assert index.db_path.parent == (tmp_path / "data").resolve() or (
                index.db_path.resolve() == (tmp_path / "data" / "sushi.db").resolve()
            )
            _login(client)
            assert client.get("/api/journal/status").status_code == 200
        # After exiting TestClient lifespan, the SQLite connection is closed.
        with pytest.raises(sqlite3.ProgrammingError):
            app.state.local_file_index._conn.execute("SELECT 1")
    finally:
        memory.close()


def test_journal_routes_lifecycle(tmp_path: Path) -> None:
    """Day Journal starts OFF, toggles, records explicit milestones, recalls, deletes, clears."""
    client, memory, app = _make_phase7_app(tmp_path)
    try:
        with client:
            _login(client)
            hdrs = {"Origin": TEST_LOCAL_BASE_URL}

            st = client.get("/api/journal/status")
            assert st.status_code == 200
            assert st.json() == {"enabled": False}

            tog = client.post("/api/journal/toggle", json={"enabled": True}, headers=hdrs)
            assert tog.status_code == 200
            assert tog.json() == {"enabled": True}

            # Record an outbound event and sync idempotently
            app.state.outbound_log.record(
                provider="gemini",
                model="gemini-2.5-flash",
                role="brain",
                execution_mode="chat",
                prompt_summary="Reviewed Q4 budget spreadsheet",
                source_app="Excel",
            )
            sync1 = client.post("/api/journal/sync-outbound", headers=hdrs)
            assert sync1.status_code == 200
            assert sync1.json()["synced"] >= 1
            sync2 = client.post("/api/journal/sync-outbound", headers=hdrs)
            assert sync2.status_code == 200
            assert sync2.json()["synced"] == 0

            # Explicit milestone (with secret that must be redacted)
            ms = client.post(
                "/api/journal/milestone",
                json={
                    "title": "Completed launch checklist",
                    "summary": "Used key test-gemini-secret-xyz for smoke test",
                    "app_name": "Sushi",
                },
                headers=hdrs,
            )
            assert ms.status_code == 200
            entry = ms.json()["entry"]
            assert entry is not None
            assert entry["kind"] == "milestone"
            assert "test-gemini-secret-xyz" not in entry["summary"]

            entries_resp = client.get("/api/journal/entries?limit=30&kind=milestone")
            assert entries_resp.status_code == 200
            entries_body = entries_resp.json()
            assert entries_body["enabled"] is True
            assert len(entries_body["entries"]) == 1

            recall = client.get("/api/journal/recall?q=launch+today&limit=10")
            assert recall.status_code == 200
            recall_body = recall.json()
            assert "entries" in recall_body
            assert "window" in recall_body
            assert any("launch" in e["title"].lower() for e in recall_body["entries"])

            entry_id = entry["id"]
            deleted = client.delete(f"/api/journal/entries/{entry_id}", headers=hdrs)
            assert deleted.status_code == 200
            assert deleted.json() == {"deleted": True}

            cleared = client.delete("/api/journal/entries", headers=hdrs)
            assert cleared.status_code == 200
            assert isinstance(cleared.json()["cleared"], int)
    finally:
        memory.close()


def test_playbook_routes_and_proposal_decisions(tmp_path: Path) -> None:
    """Playbooks list/enable/self-test/skill/disable and repair proposal status codes."""
    client, memory, app = _make_phase7_app(tmp_path)
    try:
        with client:
            _login(client)
            hdrs = {"Origin": TEST_LOCAL_BASE_URL}

            listing = client.get("/api/playbooks")
            assert listing.status_code == 200
            body = listing.json()
            assert len(body["playbooks"]) >= 4
            assert isinstance(body["proposals"], list)

            skill = client.get("/api/playbooks/spotify-play/skill")
            assert skill.status_code == 200
            assert skill.json()["playbook_id"] == "spotify-play"
            assert "disable-model-invocation" in skill.json()["markdown"]

            missing_skill = client.get("/api/playbooks/no-such-playbook/skill")
            assert missing_skill.status_code == 404

            st = client.post("/api/playbooks/spotify-play/self-test", headers=hdrs)
            assert st.status_code == 200
            assert "ok" in st.json()

            en = client.post("/api/playbooks/spotify-play/enable", headers=hdrs)
            assert en.status_code == 200
            assert "playbook" in en.json()

            dis = client.post("/api/playbooks/spotify-play/disable", headers=hdrs)
            assert dis.status_code == 200
            assert dis.json()["playbook"]["enabled"] is False

            # Unknown proposal -> 404
            unknown = client.post(
                "/api/playbooks/proposals/does-not-exist/decide",
                json={"approved": True},
                headers=hdrs,
            )
            assert unknown.status_code == 404

            # Proxy header rejected on consent-sensitive route -> 403
            proxied = client.post(
                "/api/playbooks/proposals/does-not-exist/decide",
                json={"approved": True},
                headers={**hdrs, "X-Forwarded-For": "203.0.113.5"},
            )
            assert proxied.status_code == 403

            # Seed pending repair proposal via library internals for decision tests
            from datetime import UTC, datetime, timedelta

            from sushi.learning.playbooks import PlaybookRepairProposal

            now = datetime.now(UTC)
            prop = PlaybookRepairProposal(
                proposal_id="prop-deny",
                playbook_id="spotify-play",
                step_id=app.state.playbook_library.get_playbook("spotify-play").steps[0].step_id,
                old_selector={"name": "Old"},
                proposed_selector={"name": "New"},
                vision_hint="Play button",
                confidence=0.9,
                reason="Selector shifted",
                risk_tier="red",
                created_at=now.isoformat(),
                expires_at=(now + timedelta(seconds=120)).isoformat(),
                red_ttl_seconds=120,
                status="pending_red_approval",
                scan_passed=True,
                approval_request_id="tok-123",
            )
            app.state.playbook_library._proposals[prop.proposal_id] = prop

            # Wrong approval token -> 403
            bad_tok = client.post(
                "/api/playbooks/proposals/prop-deny/decide",
                json={"approved": True, "approval_token": "wrong"},
                headers=hdrs,
            )
            assert bad_tok.status_code == 403

            # Explicit deny -> 200 with status="denied"
            denied = client.post(
                "/api/playbooks/proposals/prop-deny/decide",
                json={"approved": False},
                headers=hdrs,
            )
            assert denied.status_code == 200
            assert denied.json()["proposal"]["status"] == "denied"

            # Re-deciding resolved proposal -> 409
            conflict = client.post(
                "/api/playbooks/proposals/prop-deny/decide",
                json={"approved": True, "approval_token": "tok-123"},
                headers=hdrs,
            )
            assert conflict.status_code == 409
    finally:
        memory.close()


def test_local_file_routes_consent_search_ask_and_draft_only_handoff(tmp_path: Path) -> None:
    """File routes enforce consent, local-device check, secret redaction, and draft-only handoff."""
    inbox_stub = _DraftOnlyInboxStub()
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    note = docs_dir / "quarterly_notes.md"
    note.write_text(
        "Quarterly roadmap focuses on latency reduction. Key=test-gemini-secret-xyz",
        encoding="utf-8",
    )

    client, memory, _app = _make_phase7_app(tmp_path, inbox_service=inbox_stub)
    try:
        with client:
            _login(client)
            hdrs = {"Origin": TEST_LOCAL_BASE_URL}

            # Consent required -> 400
            no_consent = client.post(
                "/api/files/roots",
                json={"path": str(docs_dir), "label": "Docs", "consent_granted": False},
                headers=hdrs,
            )
            assert no_consent.status_code == 400

            # Proxy header rejected on POST /api/files/roots -> 403
            proxied = client.post(
                "/api/files/roots",
                json={"path": str(docs_dir), "label": "Docs", "consent_granted": True},
                headers={**hdrs, "X-Forwarded-For": "198.51.100.7"},
            )
            assert proxied.status_code == 403

            # Add valid root
            added = client.post(
                "/api/files/roots",
                json={"path": str(docs_dir), "label": "Docs", "consent_granted": True},
                headers=hdrs,
            )
            assert added.status_code == 200
            root_id = added.json()["root"]["root_id"]

            roots = client.get("/api/files/roots")
            assert roots.status_code == 200
            assert len(roots.json()["roots"]) == 1

            idx = client.post("/api/files/index", headers=hdrs)
            assert idx.status_code == 200
            assert idx.json()["files_indexed"] == 1

            search = client.get("/api/files/search?q=roadmap&limit=10")
            assert search.status_code == 200
            s_body = search.json()
            assert s_body["query"] == "roadmap"
            assert len(s_body["hits"]) == 1
            assert "test-gemini-secret-xyz" not in s_body["hits"][0]["snippet"]

            ask = client.post(
                "/api/files/ask",
                json={"question": "What does the roadmap focus on?", "limit": 5},
                headers=hdrs,
            )
            assert ask.status_code == 200
            ask_body = ask.json()
            assert ask_body["grounded"] is True
            assert len(ask_body["citations"]) >= 1

            draft = client.post(
                "/api/files/draft-handoff",
                json={
                    "file_paths": [str(note)],
                    "to": "alice@example.com",
                    "subject": "Q4 Roadmap",
                    "body": "Please review.",
                },
                headers=hdrs,
            )
            assert draft.status_code == 200
            d_body = draft.json()
            assert d_body["sent"] is False
            assert inbox_stub.send_called is False
            assert len(inbox_stub.drafts) == 1

            deleted = client.delete(f"/api/files/roots/{root_id}", headers=hdrs)
            assert deleted.status_code == 200
            assert deleted.json() == {"deleted": True}
            after = client.get("/api/files/search?q=roadmap")
            assert after.status_code == 200
            assert after.json()["hits"] == []
    finally:
        memory.close()


def test_task_inbox_routes_and_validation(tmp_path: Path) -> None:
    """Task inbox returns quiet snapshot, tracks delegations, and validates source filter."""
    client, memory, _app = _make_phase7_app(tmp_path)
    try:
        with client:
            _login(client)
            hdrs = {"Origin": TEST_LOCAL_BASE_URL}

            empty = client.get("/api/task-inbox?limit=12&include_completed=false&source=")
            assert empty.status_code == 200
            e_body = empty.json()
            assert e_body["active_count"] == 0
            assert e_body["summary_text"] == "All quiet"

            bad_src = client.get("/api/task-inbox?source=bogus")
            assert bad_src.status_code == 400

            deleg = client.post(
                "/api/task-inbox/delegations",
                json={
                    "title": "Research competitors",
                    "source": "roster",
                    "status": "running",
                    "detail": "Scanning notes",
                },
                headers=hdrs,
            )
            assert deleg.status_code == 200
            card = deleg.json()["card"]
            assert card["source"] == "roster"
            assert card["status"] == "running"

            snap = client.get("/api/task-inbox?limit=12&include_completed=false&source=roster")
            assert snap.status_code == 200
            s_body = snap.json()
            assert s_body["active_count"] == 1
            assert any(c["card_id"] == card["card_id"] for c in s_body["cards"])
    finally:
        memory.close()
