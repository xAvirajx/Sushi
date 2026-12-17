"""Gate 4 TDD tests: Control Center backend APIs, UI drawers, CSP & Gate 3 polish."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from sushi.body.safety import SafetyGate
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import RouterResponse
from sushi.roster import DirectoryWriteLockManager, RosterRunner

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "src" / "sushi" / "server" / "static"


def _make_gate4_test_app(
    tmp_path: Path,
    *,
    extra_cfg: dict[str, Any] | None = None,
    fake_router: Any | None = None,
    lock_timeout_s: float = 0.08,
):
    from sushi.server.app import create_app

    data_dir = tmp_path / "data"
    cfg_dir = tmp_path / "cfg"
    ws_dir = tmp_path / "ws"
    data_dir.mkdir(parents=True, exist_ok=True)
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "src").mkdir(parents=True, exist_ok=True)

    (cfg_dir / "SOUL.md").write_text("# Sushi\nCandid local assistant.\n", encoding="utf-8")
    (data_dir / "USER.md").write_text("# User\nTimezone: Asia/Kolkata\n", encoding="utf-8")
    (data_dir / "MEMORY.md").write_text("# Memory\n- Prefers concise outputs.\n", encoding="utf-8")

    cfg_kwargs: dict[str, Any] = {
        "data_dir": data_dir,
        "config_dir": cfg_dir,
        "app_secret": "test-gate4-secret-xyz",
        "gemini_api_key": "AIzaFakeSecretToken1234567890",
        "groq_api_key": "gsk_fakeSecretGroqKey1234567890",
        "inbox_enabled": True,
        "inbox_email": "sushi@example.com",
        "inbox_allowed_senders": "boss@example.com",
        "mailgun_api_key": "mg-secret-key-9999",
        "mailgun_webhook_signing_key": "mg-sign-secret-8888",
        "whatsapp_app_secret": "wa-app-secret-7777",
        "whatsapp_cloud_access_token": "wa-token-secret-6666",
    }
    if extra_cfg:
        cfg_kwargs.update(extra_cfg)
    cfg = SushiConfig(**cfg_kwargs)
    store = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir)
    gate = SafetyGate(store, default_ttl_seconds=120.0)
    router = fake_router or AsyncMock()
    if fake_router is None:
        router.complete = AsyncMock(
            return_value=RouterResponse(
                text="Roster step completed cleanly.",
                provider="groq",
                model="openai/gpt-oss-120b",
                latency_ms=12.0,
            )
        )
    lock_mgr = DirectoryWriteLockManager(workspace_root=ws_dir, lock_timeout_s=lock_timeout_s)
    runner = RosterRunner(
        config=cfg,
        memory=store,
        safety_gate=gate,
        router=router,
        lock_manager=lock_mgr,
    )
    app = create_app(
        config=cfg,
        memory=store,
        safety_gate=gate,
        router=router,
        roster_runner=runner,
    )
    return app, cfg, store, gate, ws_dir, lock_mgr


def test_gate4_all_control_center_endpoints_require_auth(tmp_path: Path) -> None:
    """Every new Gate 4 /api/* endpoint must fail closed with 401 when unauthenticated."""
    app, _cfg, _store, _gate, ws_dir, _lock_mgr = _make_gate4_test_app(tmp_path)
    with TestClient(app) as client:
        gets = [
            "/api/memory/overview",
            "/api/memory/search?q=test&limit=10",
            "/api/roster/status",
            "/api/inbox/messages",
            "/api/cron/status",
            "/api/system/audit",
        ]
        for path in gets:
            res = client.get(path)
            assert res.status_code == 401, f"Expected 401 for unauthenticated GET {path}"

        posts = [
            (
                "/api/memory/propose",
                {"target_file": "MEMORY.md", "content": "Note", "reason": "Test"},
            ),
            (
                "/api/roster/runs",
                {"profile": "researcher", "goal": "Inspect", "workspace_root": str(ws_dir)},
            ),
            ("/api/inbox/messages/msg-1/request-send", {}),
            ("/api/cron/reply-buffer/rep-1/cancel", {}),
        ]
        for path, body in posts:
            res = client.post(path, json=body)
            assert res.status_code == 401, f"Expected 401 for unauthenticated POST {path}"


def test_gate4_memory_overview_search_overflow_and_red_propose(tmp_path: Path) -> None:
    """Memory overview reports counts/overflow, FTS5 search works, and propose is Red-gated."""
    app, cfg, store, _gate, _ws_dir, _lock_mgr = _make_gate4_test_app(tmp_path)
    # Force USER.md overflow > 1375 chars
    (cfg.data_dir / "USER.md").write_text("U" * 1500, encoding="utf-8")
    store.add_observation(
        session_id="default",
        kind="fact",
        title="Broadwell GPU Rule",
        summary="Zero backdrop-filter or blurred shadows on Broadwell-U.",
        full_text="Broadwell-U requires zero backdrop-filter and zero blurred box-shadow.",
    )
    store.add_knowledge_note(
        topic="UI Layout",
        content="Concept 2 Espresso Cockpit uses 62/38 split.",
        evidence_ref="docs/ui.md",
    )

    headers = {"Authorization": f"Bearer {cfg.app_secret}"}
    with TestClient(app) as client:
        ov_res = client.get("/api/memory/overview", headers=headers)
        assert ov_res.status_code == 200
        ov = ov_res.json()
        assert ov["memory_write_approval"] is True
        by_name = {f["name"]: f for f in ov["files"]}
        assert set(by_name.keys()) == {"SOUL.md", "USER.md", "MEMORY.md"}
        assert by_name["USER.md"]["chars"] == 1500
        assert by_name["USER.md"]["overflow"] is True
        assert by_name["MEMORY.md"]["overflow"] is False
        assert by_name["SOUL.md"]["read_only"] is True

        # Search bounds validation (limit=0 or limit=51 -> 422)
        bad_lo = client.get("/api/memory/search?q=Broadwell&limit=0", headers=headers)
        assert bad_lo.status_code == 422
        bad_hi = client.get("/api/memory/search?q=Broadwell&limit=51", headers=headers)
        assert bad_hi.status_code == 422

        sr_res = client.get("/api/memory/search?q=Broadwell&limit=10", headers=headers)
        assert sr_res.status_code == 200
        hits = sr_res.json()["hits"]
        assert any("Broadwell" in h["title"] or "Broadwell" in h["snippet"] for h in hits)

        # Propose write: must NOT mutate MEMORY.md directly; creates Red pending approval
        prop_res = client.post(
            "/api/memory/propose",
            headers=headers,
            json={
                "target_file": "MEMORY.md",
                "content": "# Memory\n- Proposed new rule.\n",
                "reason": "Capture preference",
            },
        )
        assert prop_res.status_code == 202
        prop_data = prop_res.json()
        req_id = prop_data["request_id"]
        assert prop_data["tier"] == "red"
        assert "Proposed new rule." not in (cfg.data_dir / "MEMORY.md").read_text(encoding="utf-8")

        # Browser extension origin CANNOT approve Red memory write (403)
        ext_res = client.post(
            f"/api/approvals/{req_id}",
            headers={**headers, "Origin": "chrome-extension://gnpgmfhdlkepjppdkkjiieabkoibnhdb"},
            json={"decision": "approve"},
        )
        assert ext_res.status_code == 403

        # Cookie-authenticated PWA approval applies write cleanly
        assert client.post("/api/auth/login", json={"secret": cfg.app_secret}).status_code == 200
        ok_res = client.post(f"/api/approvals/{req_id}", json={"decision": "approve"})
        assert ok_res.status_code == 200
        assert "Proposed new rule." in (cfg.data_dir / "MEMORY.md").read_text(encoding="utf-8")


def test_gate4_roster_status_runs_and_lock_conflict_409(tmp_path: Path) -> None:
    """Roster status exposes 5 profiles & locks; locked directory returns 409."""
    import asyncio

    app, cfg, _store, _gate, ws_dir, lock_mgr = _make_gate4_test_app(tmp_path)
    headers = {"Authorization": f"Bearer {cfg.app_secret}"}

    with TestClient(app) as client:
        st_res = client.get("/api/roster/status", headers=headers)
        assert st_res.status_code == 200
        st = st_res.json()
        assert {p["name"] for p in st["profiles"]} == {
            "researcher",
            "architect",
            "coder",
            "reviewer",
            "ops",
        }

        # Invalid profile -> 422
        bad_prof = client.post(
            "/api/roster/runs",
            headers=headers,
            json={"profile": "hacker", "goal": "Test", "workspace_root": str(ws_dir)},
        )
        assert bad_prof.status_code == 422

        # Valid researcher run succeeds and records audit row
        run_res = client.post(
            "/api/roster/runs",
            headers=headers,
            json={"profile": "researcher", "goal": "Audit codebase", "workspace_root": str(ws_dir)},
        )
        assert run_res.status_code == 200
        run_data = run_res.json()
        assert run_data["ok"] is True
        assert run_data["profile_name"] == "researcher"

        st_after = client.get("/api/roster/status", headers=headers).json()
        assert len(st_after["recent_runs"]) >= 1

    # Simulate held directory lock -> POST /api/roster/runs returns 409
    async def _test_lock_409() -> None:
        import httpx

        asgi = httpx.ASGITransport(app=app)
        async with (
            lock_mgr.acquire([Path("src")]),
            httpx.AsyncClient(transport=asgi, base_url="http://127.0.0.1:8090") as aclient,
        ):
            conflict = await aclient.post(
                "/api/roster/runs",
                headers=headers,
                json={
                    "profile": "coder",
                    "goal": "Edit src",
                    "workspace_root": str(ws_dir),
                    "target_paths": ["src/app.py"],
                },
            )
            assert conflict.status_code == 409

    asyncio.run(_test_lock_409())


def test_gate4_inbox_messages_and_red_send_approval(tmp_path: Path) -> None:
    """Inbox lists triaged messages and request-send creates a Red approval (404 if missing)."""
    app, cfg, store, _gate, _ws_dir, _lock_mgr = _make_gate4_test_app(tmp_path)
    store.record_inbox_triage(
        message_id="msg-drafted-1",
        sender="boss@example.com",
        subject_redacted="Q4 Review",
        classification="needs_reply",
        privacy_blocked=False,
        draft_id="draft-42",
    )
    store.record_inbox_triage(
        message_id="msg-no-draft-2",
        sender="info@example.com",
        subject_redacted="FYI Newsletter",
        classification="info",
        privacy_blocked=False,
        draft_id=None,
    )
    headers = {"Authorization": f"Bearer {cfg.app_secret}"}

    with TestClient(app) as client:
        res = client.get("/api/inbox/messages", headers=headers)
        assert res.status_code == 200
        items = {m["message_id"]: m for m in res.json()["messages"]}
        assert "msg-drafted-1" in items
        assert items["msg-drafted-1"]["status"] == "draft_staged"

        # Missing message -> 404
        assert (
            client.post("/api/inbox/messages/missing-id/request-send", headers=headers).status_code
            == 404
        )
        # Missing draft -> 404
        assert (
            client.post(
                "/api/inbox/messages/msg-no-draft-2/request-send", headers=headers
            ).status_code
            == 404
        )

        # Valid request-send -> 202 + Red pending approval
        send_res = client.post(
            "/api/inbox/messages/msg-drafted-1/request-send",
            headers=headers,
        )
        assert send_res.status_code == 202
        send_data = send_res.json()
        assert send_data["tier"] == "red"
        req_id = send_data["request_id"]
        pending_ids = {p.request_id for p in store.list_pending_approvals()}
        assert req_id in pending_ids

        # Extension origin blocked (403) on Red approve
        ext_res = client.post(
            f"/api/approvals/{req_id}",
            headers={**headers, "Origin": "chrome-extension://gnpgmfhdlkepjppdkkjiieabkoibnhdb"},
            json={"decision": "approve"},
        )
        assert ext_res.status_code == 403


def test_gate4_cron_status_and_reply_buffer_cancel(tmp_path: Path) -> None:
    """Cron status lists jobs & 7-min buffered replies; cancel transitions state or returns 404."""
    app, cfg, store, _gate, _ws_dir, _lock_mgr = _make_gate4_test_app(tmp_path)
    ready_at = (datetime.now(UTC) + timedelta(minutes=7)).isoformat()
    buf_item = store.enqueue_trigger_item(
        source_msg_id="gmail-lead-99",
        rule_id="builtin_lead_draft_reply",
        draft_payload={
            "to": "lead@example.com",
            "subject": "Re: Proposal",
            "body": "Thanks for reaching out!",
        },
        ready_at=ready_at,
        status="buffered",
    )
    headers = {"Authorization": f"Bearer {cfg.app_secret}"}

    with TestClient(app) as client:
        res = client.get("/api/cron/status", headers=headers)
        assert res.status_code == 200
        data = res.json()
        job_ids = {j["job_id"] for j in data["jobs"]}
        assert "morning_brief" in job_ids
        assert any(r["reply_id"] == buf_item.item_id for r in data["reply_buffer"])

        # Cancel buffered reply
        cancel_res = client.post(
            f"/api/cron/reply-buffer/{buf_item.item_id}/cancel",
            headers=headers,
        )
        assert cancel_res.status_code == 200
        assert cancel_res.json()["cancelled"] is True

        # Second cancel or missing ID -> 404
        assert (
            client.post(
                f"/api/cron/reply-buffer/{buf_item.item_id}/cancel",
                headers=headers,
            ).status_code
            == 404
        )
        assert (
            client.post("/api/cron/reply-buffer/nonexistent/cancel", headers=headers).status_code
            == 404
        )


def test_gate4_system_audit_redacts_secrets_and_stays_read_only(tmp_path: Path) -> None:
    """GET /api/system/audit returns AGENTS.md, hooks, MCP, add-ons without leaking secrets."""
    app, cfg, _store, _gate, _ws_dir, _lock_mgr = _make_gate4_test_app(tmp_path)
    headers = {"Authorization": f"Bearer {cfg.app_secret}"}

    with TestClient(app) as client:
        res = client.get("/api/system/audit", headers=headers)
        assert res.status_code == 200
        raw_text = res.text
        for secret_val in (
            cfg.app_secret,
            cfg.gemini_api_key,
            cfg.groq_api_key,
            cfg.mailgun_api_key,
            cfg.mailgun_webhook_signing_key,
            cfg.whatsapp_app_secret,
            cfg.whatsapp_cloud_access_token,
        ):
            assert secret_val not in raw_text, f"Secret leaked in /api/system/audit: {secret_val}"

        data = res.json()
        assert data["agents_md"]["line_cap"] == 60
        assert data["agents_md"]["byte_cap"] == 24000
        assert isinstance(data["agents_md"]["overflow"], bool)
        assert len(data["hooks"]) >= 1
        assert all("event" in h and "command" in h for h in data["hooks"])
        assert "servers" in data["mcp_hub"]
        assert "oauth_dpapi" in data["mcp_hub"]
        assert set(data["addons"].keys()) >= {"split_rpc", "whatsapp", "webcam_gestures"}
        assert data["security_posture"]["memory_write_approval"] is True
        assert data["security_posture"]["skills_write_approval"] is True
        assert data["security_posture"]["skills_lock_present"] is True
        assert data["security_posture"]["pinned_skills_count"] > 0


def _run_gate4_node_harness(test_body: str) -> dict[str, Any]:
    import json
    import re
    import shutil
    import subprocess

    node_bin = shutil.which("node")
    assert node_bin is not None, "Node binary required for static/app.js tests"

    html_text = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    # Extract all id="..." from index.html so mock DOM matches real index.html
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
function matchesSelector(el, sel) {
  if (!sel) return false;
  if (sel.startsWith("#")) return el.id === sel.slice(1);
  if (sel.startsWith(".")) return el.classList && el.classList.contains(sel.slice(1));
  const attrMatch = /^\[([^=\]]+)(?:="([^"]*)")?\]$/.exec(sel);
  if (attrMatch) {
    const val = el.getAttribute(attrMatch[1]);
    return attrMatch[2] !== undefined ? val === attrMatch[2] : val !== null;
  }
  return String(el.tagName || "").toLowerCase() === sel.toLowerCase();
}
class MockElement {
  constructor(tag, id = "") {
    this.tagName = String(tag || "div").toUpperCase();
    this.id = id;
    this.type = "";
    this.checked = false;
    this.src = "";
    this.max = 100;
    this.children = [];
    this.parentNode = null;
    this.dataset = {};
    this.attributes = {};
    this.listeners = {};
    this._textContent = "";
    this._value = "";
    this.disabled = false;
    this.scrollTop = 0;
    this.scrollHeight = 100;
    this.clientHeight = 100;
    this._rect = { width: 80, height: 44, top: 10, left: 10 };
    this._classes = new Set();
    const syncClass = () => { this._className = Array.from(this._classes).join(" "); };
    this._className = "";
    this.classList = {
      add: (...cs) => { for (const c of cs) if (c) this._classes.add(c); syncClass(); },
      remove: (...cs) => { for (const c of cs) this._classes.delete(c); syncClass(); },
      contains: (c) => this._classes.has(c),
      toggle: (c, force) => {
        if (force === true) this._classes.add(c);
        else if (force === false) this._classes.delete(c);
        else if (this._classes.has(c)) this._classes.delete(c);
        else this._classes.add(c);
        syncClass();
        return this._classes.has(c);
      },
    };
  }
  get value() { return this._value; }
  set value(v) { this._value = v; }
  get className() { return this._className; }
  set className(v) {
    this._className = String(v || "");
    this._classes = new Set(this._className.split(/\s+/).filter(Boolean));
  }
  get textContent() {
    if (this.children.length > 0) return this.children.map((c) => c.textContent).join("");
    return this._textContent;
  }
  set textContent(v) {
    this._textContent = String(v);
    if (this._textContent === "") {
      const clearIds = (node) => {
        for (const c of node.children) { if (c.id) idMap.delete(c.id); clearIds(c); }
      };
      clearIds(this);
      this.children = [];
    }
  }
  setAttribute(k, v) {
    this.attributes[k] = String(v);
    if (k.startsWith("data-")) {
      const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      this.dataset[camel] = String(v);
    }
  }
  getAttribute(k) {
    return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null;
  }
  append(...els) {
    for (const el of els) {
      if (!el) continue;
      if (el.parentNode) el.parentNode.children = el.parentNode.children.filter((c) => c !== el);
      el.parentNode = this;
      this.children.push(el);
      const reg = (n) => {
        if (n.id) idMap.set(n.id, n);
        for (const c of n.children || []) reg(c);
      };
      reg(el);
    }
  }
  appendChild(el) { this.append(el); return el; }
  prepend(...els) {
    for (let i = els.length - 1; i >= 0; i--) {
      const el = els[i];
      if (!el) continue;
      if (el.parentNode) el.parentNode.children = el.parentNode.children.filter((c) => c !== el);
      el.parentNode = this;
      this.children.unshift(el);
      const reg = (n) => {
        if (n.id) idMap.set(n.id, n);
        for (const c of n.children || []) reg(c);
      };
      reg(el);
    }
  }
  insertBefore(newNode, refNode) {
    const idx = refNode ? this.children.indexOf(refNode) : -1;
    if (newNode.parentNode) {
      newNode.parentNode.children = newNode.parentNode.children.filter((c) => c !== newNode);
    }
    newNode.parentNode = this;
    if (idx >= 0) this.children.splice(idx, 0, newNode);
    else this.children.push(newNode);
  }
  remove() {
    if (this.parentNode) {
      this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
      this.parentNode = null;
    }
  }
  addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
  dispatch(ev, arg = {}) {
    if (!arg.target) arg.target = this;
    if (!arg.preventDefault) arg.preventDefault = () => {};
    for (const fn of this.listeners[ev] || []) fn(arg);
  }
  click() { this.dispatch("click", { target: this, preventDefault: () => {} }); }
  focus() { this.focused = (this.focused || 0) + 1; }
  closest(sel) {
    let cur = this;
    while (cur) { if (matchesSelector(cur, sel)) return cur; cur = cur.parentNode; }
    return null;
  }
  querySelectorAll(sel) {
    const parts = sel.split(",").map((s) => s.trim()).filter(Boolean);
    const out = [];
    const walk = (node) => {
      for (const c of node.children) {
        if (parts.some((p) => matchesSelector(c, p))) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  getBoundingClientRect() { return this._rect; }
}

const rootDoc = new MockElement("html");
rootDoc.dataset = { theme: "dark", register: "desk" };
const bodyEl = new MockElement("body");
rootDoc.appendChild(bodyEl);
const OUTSIDE_APP_VIEW = new Set([
  "offline-banner", "login-view", "login-form", "secret-input", "login-btn",
  "login-error", "command-palette", "palette-input", "palette-list", "palette-footer"
]);
const appViewPre = new MockElement("section", "app-view");
appViewPre.classList.add("hidden");
bodyEl.appendChild(appViewPre);
idMap.set("app-view", appViewPre);

for (const id of HTML_IDS) {
  if (id === "app-view") continue;
  const tag = id.includes("form") ? "form"
    : id.includes("input") || id.includes("reason") ? "input"
    : id.includes("textarea") || id.includes("content")
      || id === "orchestra-goal" || id === "message-input" ? "textarea"
    : id.includes("select") || id.includes("target") || id === "roster-profile-select" ? "select"
    : id.includes("btn") ? "button"
    : id.includes("canvas") ? "canvas"
    : "div";
  const el = new MockElement(tag, id);
  if (id.includes("banner") || id.includes("unread-badge")
      || id === "command-palette" || id === "memory-propose-form"
      || id === "roster-conflict-banner"
      || id === "pane-voice" || id === "pane-brief" || id === "pane-memory"
      || id === "pane-ops" || id === "pane-system"
      || id === "ops-section-inbox" || id === "ops-section-cron") {
    el.classList.add("hidden");
  }
  if (OUTSIDE_APP_VIEW.has(id)) {
    bodyEl.appendChild(el);
  } else {
    appViewPre.appendChild(el);
  }
  idMap.set(id, el);
}
// Nest Ops sub-sections inside pane-ops so visibility & voice-badge checks match real DOM
const paneOpsEl = idMap.get("pane-ops");
for (const subId of [
  "ops-subtabs", "ops-section-roster", "ops-section-inbox", "ops-section-cron"
]) {
  const subEl = idMap.get(subId);
  if (subEl && paneOpsEl) paneOpsEl.appendChild(subEl);
}
for (const cid of ["roster-form", "roster-refresh-btn"]) {
  const cEl = idMap.get(cid);
  if (cEl) idMap.get("ops-section-roster").appendChild(cEl);
}
for (const cid of [
  "roster-profile-select", "roster-goal-input", "roster-workspace-input", "roster-launch-btn"
]) {
  const cEl = idMap.get(cid);
  if (cEl) idMap.get("roster-form").appendChild(cEl);
}
for (const cid of ["inbox-refresh-btn", "inbox-request-send-btn"]) {
  const cEl = idMap.get(cid);
  if (cEl) idMap.get("ops-section-inbox").appendChild(cEl);
}
for (const cid of ["cron-refresh-btn"]) {
  const cEl = idMap.get(cid);
  if (cEl) idMap.get("ops-section-cron").appendChild(cEl);
}
// Ensure inspector tabs exist
const tabsEl = idMap.get("inspector-tabs");
for (const tabName of ["orchestra", "voice", "brief", "memory", "ops", "system"]) {
  const btn = new MockElement("button");
  btn.className = tabName === "orchestra" ? "inspector-tab is-active" : "inspector-tab";
  btn.dataset.tab = tabName;
  btn.textContent = tabName;
  tabsEl.appendChild(btn);
}

const socketsByUrl = new Map();
class FakeWebSocket {
  static OPEN = 1;
  constructor(url) {
    this.url = url;
    this.readyState = 1;
    this.listeners = {};
    this.sent = [];
    socketsByUrl.set(url, this);
  }
  addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
  send(data) { this.sent.push(data); }
  close() { this.readyState = 3; }
  emit(ev, arg) { for (const fn of this.listeners[ev] || []) fn(arg); }
}

const fetchCalls = [];
let mockFetchImpl = null;
const sandbox = {
  document: {
    hidden: false,
    documentElement: rootDoc,
    body: { contains: () => true },
    getElementById: (id) => idMap.get(id) || null,
    createElement: (tag) => new MockElement(tag),
    querySelectorAll: (sel) => rootDoc.querySelectorAll(sel),
    addEventListener: (ev, fn) => rootDoc.addEventListener(ev, fn),
  },
  window: { addEventListener: () => {} },
  navigator: { onLine: true },
  location: { protocol: "http:", host: "127.0.0.1:8090" },
  WebSocket: FakeWebSocket,
  fetch: async (url, opts = {}) => {
    fetchCalls.push({ url, opts });
    if (typeof mockFetchImpl === "function") return mockFetchImpl(url, opts);
    return {
      ok: true,
      status: 200,
      json: async () => ({ authenticated: false, approvals: [], escalations: [] }),
    };
  },
  requestAnimationFrame: () => 1,
  cancelAnimationFrame: () => {},
  setInterval: () => 1,
  clearInterval: () => {},
  setTimeout: () => 1,
  clearTimeout: () => {},
  Date,
  Math,
  performance: { now: () => Date.now() },
  console,
};
vm.runInNewContext(code, sandbox);
"""
        + f"""
(async () => {{
  sandbox.showApp();
  await new Promise((r) => setTimeout(r, 0));
{test_body}
  console.log(JSON.stringify({{ ok: true }}));
}})().catch((err) => {{
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
}});
"""
    )
    proc = subprocess.run(
        [node_bin],
        input=harness,
        text=True,
        capture_output=True,
        shell=False,
        check=False,
        timeout=10.0,
    )
    assert proc.returncode == 0, f"Node harness failed:\n{proc.stdout}\n{proc.stderr}"
    return json.loads(proc.stdout.strip())


def test_gate4_slice2_memory_and_system_audit_dom() -> None:
    """Slice 2: Memory (S10) & System Audit (S14) DOM renders overflow ****, FTS5, and audit."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for required_id in (
        "memory-tier3-list",
        "memory-search-form",
        "memory-search-input",
        "memory-search-results",
        "memory-propose-toggle-btn",
        "memory-propose-form",
        "system-agents-ledger",
        "system-hooks-table",
        "system-mcp-list",
        "system-addons-strip",
        "system-security-posture",
    ):
        assert f'id="{required_id}"' in html, f"Missing Slice 2 DOM id {required_id}"

    body = r"""
  mockFetchImpl = async (url, opts = {}) => {
    if (url === "/api/memory/overview") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          files: [
            {
              name: "SOUL.md", chars: 350, lines: 8, cap_chars: 1200,
              utilization_pct: 29.2, overflow: false, read_only: true, excerpt: "# Sushi"
            },
            {
              name: "USER.md", chars: 1500, lines: 30, cap_chars: 1375,
              utilization_pct: 109.1, overflow: true, read_only: false, excerpt: "# User"
            },
            {
              name: "MEMORY.md", chars: 500, lines: 12, cap_chars: 2200,
              utilization_pct: 22.7, overflow: false, read_only: false,
              excerpt: "<script>alert(1)</script>"
            }
          ],
          knowledge_notes_count: 4,
          memory_write_approval: true,
          pending_memory_proposals: []
        }),
      };
    }
    if (url.startsWith("/api/memory/search")) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          query: "broadwell",
          limit: 20,
          hits: [
            {
              source: "observation", id: "obs:1", session_id: "default",
              kind: "fact", title: "Broadwell GPU", snippet: "No backdrop-filter",
              created_at: "2026-12-10T00:00:00Z"
            }
          ]
        }),
      };
    }
    if (url === "/api/memory/propose" && opts.method === "POST") {
      return {
        ok: true,
        status: 202,
        json: async () => ({
          accepted: true,
          request_id: "req-mem-1",
          status: "pending",
          tier: "red",
          approval: {
            type: "approval_request",
            request_id: "req-mem-1",
            tier: "red",
            action: "tier3_markdown_write",
            summary: "Tier-3 write to MEMORY.md",
            details: { target_file: "MEMORY.md" },
            expires_at: "2099-01-01T00:00:00Z",
            browser_approve_allowed: true
          }
        }),
      };
    }
    if (url === "/api/system/audit") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          agents_md: {
            present: true, lines: ["# Rules"], line_count: 65, line_cap: 60,
            byte_count: 1800, byte_cap: 24000, overflow: true
          },
          hooks: [{ event: "PostToolUse", matcher: "write_file", command: "ui_guard.py" }],
          mcp_hub: {
            active_server_count: 1,
            servers: [{
              name: "canva", transport: "http", enabled: true, connected: false,
              tool_count: 2, tool_names: ["list_designs", "export_design"]
            }],
            oauth_dpapi: {
              google_oauth_client_configured: true,
              google_oauth_authenticated: false,
              dpapi_keyring_available: true
            }
          },
          addons: {
            split_rpc: { enabled: false, online: false, outbox_count: 0 },
            whatsapp: { enabled: false, route: "cloud_api" },
            webcam_gestures: {
              enabled: false, active: false, active_remaining_s: 0, max_duration_s: 180
            }
          },
          security_posture: {
            skills_lock_present: true, pinned_skills_count: 17,
            skills_write_approval: true, memory_write_approval: true,
            strict_local_csp: true, shell_false_enforced: true
          }
        }),
      };
    }
    return { ok: true, status: 200, json: async () => ({ approvals: [], escalations: [] }) };
  };

  // Switch to Memory tab -> loads overview & renders **** overflow sentinel on USER.md
  const memTab = idMap.get("inspector-tabs")
    .querySelectorAll(".inspector-tab")
    .find((b) => b.dataset.tab === "memory");
  idMap.get("inspector-tabs").dispatch("click", { target: memTab });
  await new Promise((r) => setTimeout(r, 0));
  const tier3List = idMap.get("memory-tier3-list");
  if (!tier3List.textContent.includes("****")) {
    throw new Error("Expected NASA-STD-3001 **** overflow sentinel on overflowing USER.md");
  }

  // Search FTS5
  idMap.get("memory-search-input").value = "broadwell";
  idMap.get("memory-search-form").dispatch("submit");
  await new Promise((r) => setTimeout(r, 0));
  if (!idMap.get("memory-search-results").textContent.includes("Broadwell GPU")) {
    throw new Error("Expected FTS5 search hit in #memory-search-results");
  }

  // Propose memory write -> queues Red card in #approvals-tray
  idMap.get("memory-propose-toggle-btn").click();
  if (idMap.get("memory-propose-form").classList.contains("hidden")) {
    throw new Error("Expected #memory-propose-form visible after toggle click");
  }
  idMap.get("memory-propose-target").value = "MEMORY.md";
  idMap.get("memory-propose-reason").value = "Test rule";
  idMap.get("memory-propose-content").value = "- Remember X";
  idMap.get("memory-propose-form").dispatch("submit");
  await new Promise((r) => setTimeout(r, 0));
  if (!idMap.get("approval-req-mem-1")) {
    throw new Error("Expected Red approval card #approval-req-mem-1 in #approvals-tray");
  }

  // Switch to System tab -> renders AGENTS.md overflow ****, hooks, MCP, add-ons, posture
  const sysTab = idMap.get("inspector-tabs")
    .querySelectorAll(".inspector-tab")
    .find((b) => b.dataset.tab === "system");
  idMap.get("inspector-tabs").dispatch("click", { target: sysTab });
  await new Promise((r) => setTimeout(r, 0));
  if (!idMap.get("system-agents-ledger").textContent.includes("****")) {
    throw new Error("Expected **** overflow sentinel on AGENTS.md ledger when line_count > 60");
  }
  if (!idMap.get("system-hooks-table").textContent.includes("ui_guard.py")) {
    throw new Error("Expected ui_guard.py in #system-hooks-table");
  }
  if (!idMap.get("system-mcp-list").textContent.includes("canva")) {
    throw new Error("Expected canva in #system-mcp-list");
  }
  if (!idMap.get("system-addons-strip").textContent.includes("GESTURES")) {
    throw new Error("Expected GESTURES badge in #system-addons-strip");
  }
  if (!idMap.get("system-security-posture").textContent.includes("17")) {
    throw new Error("Expected pinned skills count 17 in #system-security-posture");
  }
"""
    res = _run_gate4_node_harness(body)
    assert res["ok"] is True


def test_gate4_slice3_roster_inbox_cron_palette_and_chords_dom() -> None:
    """Slice 3: Roster, Agent Inbox, Cron/Buffer, Command Palette, G+ chords, & S03 badges."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for required_id in (
        "ops-subtabs",
        "ops-section-roster",
        "roster-form",
        "roster-profile-select",
        "roster-goal-input",
        "roster-workspace-input",
        "roster-launch-btn",
        "roster-conflict-banner",
        "roster-locks-list",
        "roster-result-box",
        "ops-section-inbox",
        "inbox-messages-table",
        "inbox-draft-preview",
        "inbox-request-send-btn",
        "ops-section-cron",
        "cron-jobs-table",
        "cron-reply-buffer-list",
    ):
        assert f'id="{required_id}"' in html, f"Missing Slice 3 DOM id {required_id}"

    body = r"""
  let nextRosterStatus = 200;
  let bufferCancelled = false;
  mockFetchImpl = async (url, opts = {}) => {
    if (url === "/api/roster/status") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          profiles: [
            { name: "researcher", role: "Read-only recon", read_only: true, model_tier: "fast" },
            { name: "coder", role: "Scoped writer", read_only: false, model_tier: "reasoning" }
          ],
          active_locks: [{ workspace: "D:\\Sushi V2", path: "src/app.py" }],
          recent_runs: [
            {
              profile: "researcher",
              model_tier: "fast",
              provider: "groq",
              created_at: "2026-12-10T00:00:00Z"
            }
          ]
        }),
      };
    }
    if (url === "/api/roster/runs" && opts.method === "POST") {
      if (nextRosterStatus === 409) {
        return {
          ok: false,
          status: 409,
          json: async () => ({ detail: "Directory lock timeout on src/app.py" }),
        };
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          profile_name: "researcher",
          model_tier: "fast",
          provider: "groq",
          model: "openai/gpt-oss-120b",
          output: "Recon output ok",
          locked_paths: []
        }),
      };
    }
    if (url === "/api/inbox/messages") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          inbox_enabled: true,
          transport_configured: true,
          messages: [
            {
              message_id: "msg-in-1",
              sender: "boss@example.com",
              subject: "<img src=x onerror=alert(1)> Weekly Sync",
              classification: "needs_reply",
              received_at: "2026-12-10T00:00:00Z",
              draft_id: "draft-1",
              draft_preview: "Got it, reviewing now.",
              status: "draft_staged",
              privacy_blocked: false
            }
          ]
        }),
      };
    }
    if (url === "/api/inbox/messages/msg-in-1/request-send" && opts.method === "POST") {
      return {
        ok: true,
        status: 202,
        json: async () => ({
          accepted: true,
          request_id: "req-send-1",
          status: "pending",
          tier: "red",
          approval: {
            type: "approval_request",
            request_id: "req-send-1",
            tier: "red",
            action: "gmail_send",
            summary: "Send drafted reply to boss@example.com",
            details: { message_id: "msg-in-1" },
            expires_at: "2099-01-01T00:00:00Z",
            browser_approve_allowed: true
          }
        }),
      };
    }
    if (url === "/api/cron/status") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          cron_enabled: true,
          reply_buffer_minutes: 7,
          jobs: [
            {
              job_id: "morning_brief",
              name: "Daily Morning Brief",
              schedule: "30 8 * * *",
              next_run_at: "2026-12-10T03:00:00Z",
              last_status: "executed"
            }
          ],
          reply_buffer: bufferCancelled
            ? []
            : [{
                reply_id: "rep-77",
                target: "lead@example.com",
                subject: "Re: Quote",
                preview: "Thanks for reaching out!",
                sends_at: "2026-12-10T03:07:00Z",
                status: "buffered"
              }]
        }),
      };
    }
    if (url === "/api/cron/reply-buffer/rep-77/cancel" && opts.method === "POST") {
      bufferCancelled = true;
      return {
        ok: true,
        status: 200,
        json: async () => ({ reply_id: "rep-77", cancelled: true, status: "cancelled" }),
      };
    }
    return { ok: true, status: 200, json: async () => ({ approvals: [], escalations: [] }) };
  };

  // 1. Command Palette includes all 5 Gate 4 actions
  idMap.get("palette-open-btn").click();
  const palText = idMap.get("palette-list").textContent;
  for (const label of [
    "Open Memory Inspector",
    "Open Roster",
    "Open Agent Inbox",
    "Open Cron & Buffer",
    "Open System & Hooks Audit"
  ]) {
    if (!palText.includes(label)) {
      throw new Error("Missing Gate 4 Command Palette action: " + label);
    }
  }
  rootDoc.dispatch("keydown", { key: "Escape" });

  // 2. G+R chord opens Ops -> Roster and loads locks
  rootDoc.dispatch("keydown", { key: "g" });
  rootDoc.dispatch("keydown", { key: "r" });
  await new Promise((r) => setTimeout(r, 10));
  if (idMap.get("pane-ops").classList.contains("hidden")) {
    throw new Error("Expected G+R chord to show #pane-ops");
  }
  if (!idMap.get("roster-locks-list").textContent.includes("src/app.py")) {
    throw new Error("Expected active directory lock in #roster-locks-list");
  }

  // Submit Roster run -> 200 output, then 409 conflict banner
  idMap.get("roster-profile-select").value = "researcher";
  idMap.get("roster-goal-input").value = "Audit repo";
  idMap.get("roster-workspace-input").value = "D:\\Sushi V2";
  idMap.get("roster-form").dispatch("submit");
  await new Promise((r) => setTimeout(r, 0));
  if (!idMap.get("roster-result-box").textContent.includes("Recon output ok")) {
    throw new Error("Expected Roster run output in #roster-result-box");
  }
  nextRosterStatus = 409;
  idMap.get("roster-form").dispatch("submit");
  await new Promise((r) => setTimeout(r, 0));
  if (idMap.get("roster-conflict-banner").classList.contains("hidden")) {
    throw new Error("Expected #roster-conflict-banner visible on 409 lock conflict");
  }

  // 3. G+I chord opens Ops -> Agent Inbox, click row inspects draft, Request Red-Tier Send
  rootDoc.dispatch("keydown", { key: "g" });
  rootDoc.dispatch("keydown", { key: "i" });
  await new Promise((r) => setTimeout(r, 10));
  const inboxRows = idMap.get("inbox-messages-table").querySelectorAll("tr");
  if (inboxRows.length < 2) {
    throw new Error("Expected inbox message row in #inbox-messages-table");
  }
  inboxRows[1].click();
  if (!idMap.get("inbox-draft-preview").textContent.includes("Got it, reviewing now.")) {
    throw new Error("Expected draft preview in #inbox-draft-preview");
  }
  idMap.get("inbox-request-send-btn").click();
  await new Promise((r) => setTimeout(r, 0));
  if (!idMap.get("approval-req-send-1")) {
    throw new Error("Expected Red approval card #approval-req-send-1 in #approvals-tray");
  }

  // 4. G+C chord opens Ops -> Cron & Buffer, Cancel button removes buffered item
  rootDoc.dispatch("keydown", { key: "g" });
  rootDoc.dispatch("keydown", { key: "c" });
  await new Promise((r) => setTimeout(r, 10));
  if (!idMap.get("cron-jobs-table").textContent.includes("Daily Morning Brief")) {
    throw new Error("Expected Daily Morning Brief in #cron-jobs-table");
  }
  const cancelBtn = idMap.get("cron-reply-buffer-list").querySelector("button");
  if (!cancelBtn) {
    throw new Error("Expected [Cancel] button in #cron-reply-buffer-list");
  }
  cancelBtn.click();
  await new Promise((r) => setTimeout(r, 0));
  if (idMap.get("cron-reply-buffer-list").textContent.includes("lead@example.com")) {
    throw new Error("Expected cancelled reply removed from #cron-reply-buffer-list");
  }

  // 5. Voice Numbers 1-25 re-render cleanly when switching tabs
  idMap.get("voice-nums-btn").click();
  const badges = idMap.get("app-view").querySelectorAll(".voice-num-badge");
  if (badges.length === 0 || badges.length > 25) {
    throw new Error("Expected 1..25 voice badges across Gate 4 controls");
  }
"""
    res = _run_gate4_node_harness(body)
    assert res["ok"] is True


def test_gate4_slice4_gate3_polish_and_strict_csp_invariants() -> None:
    """Slice 4: Gate 3 #profile-select / STOP AUDIO polish + STRICT_LOCAL_CSP & Broadwell."""
    import re

    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")

    # Gate 3 polish assertions
    assert ".profile-select {\n  height: 44px;" in css
    assert "white-space: nowrap;" in css

    # Legacy 15 DOM IDs intact
    for legacy_id in (
        "login-view",
        "app-view",
        "login-form",
        "secret-input",
        "login-error",
        "logout-btn",
        "ws-status",
        "offline-banner",
        "sleep-banner",
        "chat-feed",
        "approvals-tray",
        "composer-form",
        "message-input",
        "profile-select",
        "mic-btn",
    ):
        assert f'id="{legacy_id}"' in html

    # STRICT_LOCAL_CSP + Broadwell-U GPU wall across all static files
    for name in ("index.html", "styles.css", "app.js", "sw.js", "pcm-worklet.js"):
        text = (STATIC_DIR / name).read_text(encoding="utf-8")
        assert not re.search(r"https?://", text), f"External URL in {name}"
        for forbidden in (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "new Function",
        ):
            assert forbidden not in text, f"Forbidden sink {forbidden} in {name}"
    assert 'style="' not in html
    assert "<style" not in html.lower()
    assert ".style." not in js
    assert "backdrop-filter" in css.lower()
    assert '[data-reduce-transparency="true"]' in css
    assert "webgl" not in css.lower()



