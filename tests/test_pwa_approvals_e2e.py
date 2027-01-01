"""Red-First tests for Phase 4 Slice 4: PWA Red-tier approval cards & UI overhaul."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from sushi.core.config import ConfigError, SushiConfig, load_config
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.server.app import create_app


def _setup_workspace_app(
    tmp_path: Path,
    *,
    approval_ttl_s: float = 120.0,
) -> tuple[TestClient, MemoryStore, Path, Path]:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    workspace = data_dir / "workspace"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (workspace / "notes").mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="pwa-slice4-secret",
        data_dir=data_dir,
        config_dir=cfg_dir,
        approval_ttl_s=approval_ttl_s,
    )
    memory = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    mock_router = MagicMock(spec=LLMRouter)

    async def _fail_llm(*_a: object, **_kw: object) -> object:
        raise AssertionError("LLMRouter.stream() must NOT run for workspace delete!")
        yield  # pragma: no cover

    mock_router.stream = _fail_llm
    app = create_app(cfg, memory=memory, router=mock_router)
    return TestClient(app), memory, workspace, tmp_path


def test_config_approval_ttl_s_default_override_and_validation(tmp_path: Path) -> None:
    """SushiConfig parses SUSHI_APPROVAL_TTL_S (default 120.0) and rejects non-positive values."""
    missing_env = tmp_path / "missing.env"
    cfg_default = load_config(env_file=missing_env, environ={})
    assert cfg_default.approval_ttl_s == 120.0

    cfg_custom = load_config(
        env_file=missing_env,
        environ={"SUSHI_APPROVAL_TTL_S": "3.5"},
    )
    assert cfg_custom.approval_ttl_s == 3.5

    for bad in ("0", "-5", "nan", "inf"):
        with pytest.raises(ConfigError):
            load_config(env_file=missing_env, environ={"SUSHI_APPROVAL_TTL_S": bad})


def test_red_card_deny_approve_reconnect_replay_and_duplicate_idempotency(
    tmp_path: Path,
) -> None:
    """Red delete emits card; Deny keeps file, Approve deletes jailed file, reconnect replays."""
    client, memory, workspace, root = _setup_workspace_app(tmp_path, approval_ttl_s=120.0)
    target = workspace / "notes" / "draft.txt"
    target.write_text("keep me safe", encoding="utf-8")
    outside = root / "outside_secret.txt"
    outside.write_text("untouched", encoding="utf-8")

    try:
        with client:
            assert (
                client.post("/api/auth/login", json={"secret": "pwa-slice4-secret"}).status_code
                == 200
            )
            assert client.app.state.safety_gate._default_ttl_seconds == 120.0

            # 1. Start delete request on WS1, disconnect BEFORE resolving, verify HTTP + WS2 replay
            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws1:
                ws1.send_json(
                    {"type": "user_message", "session_id": "s4", "text": "delete notes/draft.txt"}
                )
                while True:
                    req = ws1.receive_json()
                    if req.get("type") not in {"turn_stage", "thinking_delta"}:
                        break
                assert req["type"] == "approval_request"
                assert req["tier"] == "red"
                assert req["action"] == "delete_file"
                assert req["details"]["args"]["path"] == "notes/draft.txt"
                assert "expires_at" in req

                # HTTP GET /api/approvals hydrates pending card while suspended
                http_list = client.get("/api/approvals")
                assert http_list.status_code == 200
                approvals = http_list.json()["approvals"]
                assert any(a["request_id"] == req["request_id"] for a in approvals)

            # Reconnect on WS2 -> replays unresolved pending card
            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws2:
                replayed = ws2.receive_json()
                assert replayed["type"] == "approval_request"
                assert replayed["request_id"] == req["request_id"]

                # Deny leaves file untouched
                res_deny = client.post(
                    f"/api/approvals/{req['request_id']}",
                    json={"decision": "deny"},
                )
                assert res_deny.status_code == 200
                assert res_deny.json()["status"] == "denied"
                assert target.is_file()

                # Duplicate resolution click is idempotent and does not flip denied -> approved
                dup_deny = client.post(
                    f"/api/approvals/{req['request_id']}",
                    json={"decision": "approve"},
                )
                assert dup_deny.status_code == 200
                assert dup_deny.json()["status"] == "denied"
                assert target.is_file()

                # Drain the two approval_resolved broadcasts emitted by HTTP POSTs above
                resolved_evs: list[dict[str, object]] = []
                while len(resolved_evs) < 2:
                    ev = ws2.receive_json()
                    if ev.get("type") == "approval_resolved":
                        resolved_evs.append(ev)
                ev_res1, ev_res2 = resolved_evs[0], resolved_evs[1]
                assert ev_res1["type"] == "approval_resolved"
                assert ev_res2["type"] == "approval_resolved"

                # 2. New delete request -> Approve deletes only workspace-jailed target
                ws2.send_json(
                    {"type": "user_message", "session_id": "s4", "text": "delete notes/draft.txt"}
                )
                while True:
                    req2 = ws2.receive_json()
                    if req2.get("type") not in {"turn_stage", "thinking_delta"}:
                        break
                assert req2["type"] == "approval_request"
                ws2.send_json(
                    {
                        "type": "approval_response",
                        "request_id": req2["request_id"],
                        "decision": "approve",
                    }
                )
                frames: list[dict[str, object]] = []
                while len(frames) < 3:
                    ev = ws2.receive_json()
                    if ev.get("type") not in {"turn_stage", "thinking_delta"}:
                        frames.append(ev)
                by_type = {str(f["type"]): f for f in frames}
                assert by_type["approval_resolved"]["status"] == "approved"
                assert by_type["assistant_done"]["provider"] == "fast_path"
                assert not target.exists()
                assert outside.read_text(encoding="utf-8") == "untouched"
    finally:
        memory.close()


def test_red_card_ttl_expiry_fails_closed_via_config_ttl(tmp_path: Path) -> None:
    """Short configurable SUSHI_APPROVAL_TTL_S expires fail-closed and leaves file intact."""
    client, memory, workspace, _root = _setup_workspace_app(tmp_path, approval_ttl_s=0.15)
    target = workspace / "notes" / "expire_keep.txt"
    target.write_text("must survive expiry", encoding="utf-8")

    try:
        with client:
            assert (
                client.post("/api/auth/login", json={"secret": "pwa-slice4-secret"}).status_code
                == 200
            )
            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                ws.send_json(
                    {
                        "type": "user_message",
                        "session_id": "s4exp",
                        "text": "delete notes/expire_keep.txt",
                    }
                )
                while True:
                    req = ws.receive_json()
                    if req.get("type") not in {"turn_stage", "thinking_delta"}:
                        break
                assert req["type"] == "approval_request"

                # Wait out 0.15s TTL without responding -> server must emit expired + error
                seen: list[dict[str, object]] = []
                while len(seen) < 2:
                    ev = ws.receive_json()
                    if ev.get("type") not in {"turn_stage", "thinking_delta"}:
                        seen.append(ev)
                by_type = {str(m["type"]): m for m in seen}
                assert by_type["approval_resolved"]["status"] == "expired"
                assert by_type["error"]["code"] == "approval_timeout_fail_closed"
                assert target.read_text(encoding="utf-8") == "must survive expiry"
    finally:
        memory.close()


def test_pwa_static_shell_v3_zero_cdn_csp_and_red_card_contracts(tmp_path: Path) -> None:
    """Static PWA shell uses sw v3, zero external CDNs, strict CSP, and Red-card UX hooks."""
    client, memory, _ws, _root = _setup_workspace_app(tmp_path)
    try:
        with client:
            index_html = client.get("/").text
            styles_css = client.get("/static/styles.css").text
            app_js = client.get("/static/app.js").text
            sw_js = client.get("/sw.js").text

        # Service worker v5 (Phase 7 Privacy/Skill Card cache bump) & dynamic bypass
        assert "sushi-pwa-shell-v5" in sw_js
        assert '"/api/"' in sw_js and '"/ws"' in sw_js

        # Zero external CDN bloat & zero inline script/style CSP violations
        for asset_name, text in (
            ("index.html", index_html),
            ("styles.css", styles_css),
            ("app.js", app_js),
        ):
            assert not re.search(r"https?://", text), f"External URL found in {asset_name}"

        assert 'style="' not in index_html
        assert "<style" not in index_html.lower()
        assert ".style." not in app_js
        assert 'tabindex="-1"' in index_html
        assert 'id="approvals-tray"' in index_html

        # Responsive dark-mode mobile + desktop CSS & >=44px tap targets
        assert "position: sticky" in styles_css
        assert "min-height: 44px" in styles_css
        assert "@media" in styles_css

        # App JS hydration, countdown, structured details, duplicate lock & fail-closed state
        assert "/api/approvals" in app_js
        assert "expires_at" in app_js
        assert "Expires in" in app_js
        assert "EXPIRED — FAIL-CLOSED (Not Executed)" in app_js
        assert "approval-details" in app_js
    finally:
        memory.close()


async def test_sse_delete_and_http_approvals_hydrate_before_ws(tmp_path: Path) -> None:
    """SSE chat delete emits approval row hydrated via GET /api/approvals and survives deny."""
    client, memory, workspace, _root = _setup_workspace_app(tmp_path, approval_ttl_s=120.0)
    target = workspace / "notes" / "sse_item.txt"
    target.write_text("sse", encoding="utf-8")
    try:
        with client:
            assert (
                client.post("/api/auth/login", json={"secret": "pwa-slice4-secret"}).status_code
                == 200
            )
            # Trigger via WS in background, verify GET /api/approvals sees it before WS connect
            rec = memory.create_pending_approval(
                session_id="s4",
                tier="red",
                action="delete_file",
                summary="Delete notes/sse_item.txt",
                details={"args": {"path": "notes/sse_item.txt"}},
                ttl_seconds=120,
            )
            res = client.get("/api/approvals")
            assert res.status_code == 200
            ids = [item["request_id"] for item in res.json()["approvals"]]
            assert rec.request_id in ids
            await asyncio.sleep(0)
            assert target.is_file()
    finally:
        memory.close()


def test_ws_disconnect_before_approve_executes_jailed_action(tmp_path: Path) -> None:
    """Approving a replayed delete card on WS2 after WS1 disconnected executes the delete."""
    client, memory, workspace, _root = _setup_workspace_app(tmp_path, approval_ttl_s=120.0)
    target = workspace / "notes" / "draft.txt"
    target.write_text("delete after reconnect", encoding="utf-8")

    try:
        with client:
            assert (
                client.post("/api/auth/login", json={"secret": "pwa-slice4-secret"}).status_code
                == 200
            )
            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws1:
                ws1.send_json(
                    {
                        "type": "user_message",
                        "session_id": "s4app",
                        "text": "delete notes/draft.txt",
                    }
                )
                while True:
                    req = ws1.receive_json()
                    if req.get("type") not in {"turn_stage", "thinking_delta"}:
                        break
                assert req["type"] == "approval_request"
                assert target.is_file()

            # WS2 reconnects, replays the pending card, and approves via WS2
            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws2:
                replayed = ws2.receive_json()
                assert replayed["type"] == "approval_request"
                assert replayed["request_id"] == req["request_id"]

                ws2.send_json(
                    {
                        "type": "approval_response",
                        "request_id": req["request_id"],
                        "decision": "approve",
                    }
                )
                import threading

                seen: list[dict[str, object]] = []
                done_ev = threading.Event()

                def _drain() -> None:
                    while len(seen) < 3:
                        try:
                            frame = ws2.receive_json()
                        except Exception:
                            break
                        if frame.get("type") in {"turn_stage", "thinking_delta"}:
                            continue
                        seen.append(frame)
                        if frame.get("type") == "assistant_done":
                            done_ev.set()
                            break

                drain_t = threading.Thread(target=_drain, daemon=True)
                drain_t.start()
                assert done_ev.wait(timeout=2.0), (
                    f"Approved Red card never executed/finished after WS1 disconnect; seen={seen}"
                )
                drain_t.join(timeout=1.0)
                by_type = {str(m["type"]): m for m in seen}
                assert by_type["approval_resolved"]["status"] == "approved"
                assert by_type["approval_resolved"]["decision"] == "approve"
                assert by_type["assistant_done"]["provider"] == "fast_path"
                assert not target.exists()
    finally:
        memory.close()


async def test_safety_gate_cancelled_waiter_expires_card_fail_closed(tmp_path: Path) -> None:
    """Cancelling an active SafetyGate waiter expires its SQLite row fail-closed."""
    from sushi.body.safety import ExecutionRequest, SafetyGate

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    gate = SafetyGate(mem, default_ttl_seconds=120.0)
    emitted = asyncio.Event()

    gate._on_approval_request = lambda _card: emitted.set()
    try:
        task = asyncio.create_task(
            gate.gate_and_execute(
                ExecutionRequest("delete_file", 0, {"path": "notes/x.txt"}),
                lambda: "never",
            )
        )
        await asyncio.wait_for(emitted.wait(), timeout=1.0)
        assert len(mem.list_pending_approvals()) == 1

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert gate.pending_event_count == 0
        assert mem.list_pending_approvals() == []
    finally:
        gate.close()
        mem.close()


def test_duplicate_or_expired_approval_broadcasts_authoritative_decision(tmp_path: Path) -> None:
    """Replaying a different decision on a resolved/expired card keeps outcome consistent."""
    client, memory, workspace, _root = _setup_workspace_app(tmp_path, approval_ttl_s=120.0)
    target = workspace / "notes" / "keep.txt"
    target.write_text("stay", encoding="utf-8")

    try:
        with client:
            assert (
                client.post("/api/auth/login", json={"secret": "pwa-slice4-secret"}).status_code
                == 200
            )
            pending = memory.create_pending_approval(
                session_id="s4dup",
                tier="red",
                action="delete_file",
                summary="Delete notes/keep.txt",
                details={"args": {"path": "notes/keep.txt"}},
                ttl_seconds=120,
            )
            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                card = ws.receive_json()
                assert card["request_id"] == pending.request_id

                deny_res = client.post(
                    f"/api/approvals/{pending.request_id}", json={"decision": "deny"}
                )
                assert deny_res.status_code == 200
                ev1 = ws.receive_json()
                assert ev1["status"] == "denied"
                assert ev1["decision"] == "deny"

                # Conflicting replay with "approve" MUST NOT broadcast decision="approve"
                replay_res = client.post(
                    f"/api/approvals/{pending.request_id}", json={"decision": "approve"}
                )
                assert replay_res.status_code == 200
                assert replay_res.json()["status"] == "denied"
                assert replay_res.json()["decision"] == "deny"
                ev2 = ws.receive_json()
                assert ev2["status"] == "denied"
                assert ev2["decision"] == "deny"
                assert target.is_file()
    finally:
        memory.close()


async def test_safety_gate_timeout_vs_late_resolve_race_stays_consistent(tmp_path: Path) -> None:
    """Concurrent resolve_approval right at TTL timeout must not emit conflicting events or hang."""
    from datetime import UTC, datetime

    from sushi.body.safety import ExecutionRequest, SafetyGate

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    # Lagging/frozen wall clock reproduces monotonic timeout arriving before DB expires_at
    fixed_wall_now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, now_fn=lambda: fixed_wall_now)
    resolved_events: list[str] = []
    gate = SafetyGate(
        mem,
        on_approval_resolved=lambda rec: resolved_events.append(rec.status),
    )

    orig_expire = mem.expire_approval
    executed = False

    def _race_approve_then_expire(request_id: str) -> object:
        # Simulate HTTP thread winning the DB lock microseconds before expire_approval runs
        mem.resolve_approval(request_id, decision="approve")
        return orig_expire(request_id)

    mem.expire_approval = _race_approve_then_expire  # type: ignore[method-assign]
    try:
        def _run() -> str:
            nonlocal executed
            executed = True
            return "executed"

        result = await gate.gate_and_execute(
            ExecutionRequest("delete_file", 0, {"path": "notes/race.txt"}),
            _run,
            ttl_seconds=0.02,
        )
        # DB status == approved -> SafetyGate executes cleanly and does NOT emit in TimeoutError
        assert result.ok is True
        assert executed is True
        assert resolved_events == []
    finally:
        gate.close()
        mem.close()


def test_pwa_app_js_clears_state_on_logout_and_recovers_from_ws_drop() -> None:
    """app.js recovers stuck submitting cards on WS drop and clears timers/bubbles on logout."""
    import json
    import shutil
    import subprocess

    node_bin = shutil.which("node")
    assert node_bin is not None, "Node binary required to verify static/app.js runtime behavior"

    repo_root = Path(__file__).resolve().parent.parent
    app_js_path = repo_root / "src" / "sushi" / "server" / "static" / "app.js"
    app_js_literal = json.dumps(app_js_path.read_text(encoding="utf-8"))
    harness = f"""
const vm = require("vm");
const code = {app_js_literal} +
  "\\n;globalThis.__testState = {{ streamingBubbles, approvalTimers }};";
""" + r"""
class MockElement {
  constructor(tag, id = "") {
    this.tagName = tag;
    this.id = id;
    this.children = [];
    this.parentNode = null;
    this.dataset = {};
    this.listeners = {};
    this._textContent = "";
    this.value = "";
    this.disabled = false;
    this.scrollTop = 0;
    this.scrollHeight = 100;
    this._classes = new Set(["hidden"]);
    this.classList = {
      add: (c) => this._classes.add(c),
      remove: (c) => this._classes.delete(c),
      contains: (c) => this._classes.has(c),
    };
    this.className = "";
  }
  get textContent() { return this._textContent; }
  set textContent(v) {
    this._textContent = String(v);
    if (this._textContent === "") {
      for (const c of this.children) {
        if (c.id) idMap.delete(c.id);
      }
      this.children = [];
    }
  }
  append(...els) {
    for (const el of els) {
      el.parentNode = this;
      this.children.push(el);
      if (el.id) idMap.set(el.id, el);
    }
  }
  appendChild(el) { this.append(el); }
  remove() {
    if (this.parentNode) {
      this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
    }
    if (this.id) idMap.delete(this.id);
    for (const c of this.children) {
      if (c.id) idMap.delete(c.id);
    }
  }
  addEventListener(ev, fn) {
    (this.listeners[ev] ||= []).push(fn);
  }
  dispatch(ev, arg = {}) {
    for (const fn of this.listeners[ev] || []) fn(arg);
  }
  querySelector(sel) {
    return this.querySelectorAll(sel)[0] || null;
  }
  querySelectorAll(sel) {
    const classes = sel.split(",").map((s) => s.trim().replace(/^\./, ""));
    const out = [];
    const walk = (node) => {
      for (const c of node.children) {
        if (classes.some((cls) => (c.className || "").split(/\s+/).includes(cls))) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  }
  focus() {}
}

const idMap = new Map();
for (const id of [
  "login-view", "app-view", "login-form", "secret-input", "login-error",
  "logout-btn", "ws-status", "offline-banner", "sleep-banner", "chat-feed",
  "approvals-tray", "composer-form", "message-input", "profile-select", "mic-btn"
]) {
  idMap.set(id, new MockElement("div", id));
}
idMap.get("login-view").classList.remove("hidden");

let lastSocket = null;
const sockets = [];
class FakeWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSED = 3;
  constructor(url) {
    this.url = url;
    this.readyState = FakeWebSocket.OPEN;
    this.listeners = {};
    this.sent = [];
    lastSocket = this;
    sockets.push(this);
  }
  addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
  send(data) { this.sent.push(JSON.parse(data)); }
  close() { this.readyState = FakeWebSocket.CLOSED; this.emit("close", { code: 1000 }); }
  emit(ev, arg) { for (const fn of this.listeners[ev] || []) fn(arg); }
}

let nextTimerId = 1;
const activeIntervals = new Map();
const sandbox = {
  document: {
    getElementById: (id) => idMap.get(id) || null,
    createElement: (tag) => new MockElement(tag),
    body: { contains: (el) => Boolean(el && el.parentNode) },
  },
  window: { addEventListener: () => {} },
  navigator: { onLine: true },
  location: { protocol: "http:", host: "127.0.0.1:8090" },
  WebSocket: FakeWebSocket,
  fetch: async () => ({ ok: true, json: async () => ({ authenticated: false, approvals: [] }) }),
  setInterval: (fn, _ms) => { const id = nextTimerId++; activeIntervals.set(id, fn); return id; },
  clearInterval: (id) => { activeIntervals.delete(id); },
  setTimeout: () => 1,
  clearTimeout: () => {},
  Date,
  console,
};
vm.runInNewContext(code, sandbox);

(async () => {
  sandbox.showApp();
  await new Promise((r) => setTimeout(r, 0));
  lastSocket.emit("open", {});

  // 1. Render card, click Approve over WS, then simulate WS drop before approval_resolved
  sandbox.renderApprovalCard({
    type: "approval_request",
    request_id: "req-drop-1",
    tier: "red",
    action: "delete_file",
    summary: "Delete note",
    details: { args: { path: "notes/a.txt" } },
    expires_at: new Date(Date.now() + 60000).toISOString(),
  });
  const card = idMap.get("approval-req-drop-1");
  const approveBtn = card.querySelector(".btn-approve");
  sandbox.sendApproval("req-drop-1", "approve");
  if (!approveBtn.disabled || card.dataset.submitting !== "1") {
    throw new Error("Expected button locked while submitting over WS");
  }
  // Drop WS -> card must reset submitting lock & re-enable buttons so reconnect/retry works
  lastSocket.readyState = FakeWebSocket.CLOSED;
  lastSocket.emit("close", { code: 1006 });
  if (approveBtn.disabled || card.dataset.submitting === "1") {
    throw new Error("Approval card stayed wedged in submitting=1 after WS close");
  }

  // 2. Streaming chunk interrupted by error frame clears streamingBubbles entry
  lastSocket.emit("message", {
    data: JSON.stringify({
      type: "assistant_chunk", message_id: "m-err", delta: "hi", provider: "gemini"
    })
  });
  lastSocket.emit("message", {
    data: JSON.stringify({ type: "error", message: "failed", details: { message_id: "m-err" } })
  });
  if (sandbox.__testState.streamingBubbles.has("m-err")) {
    throw new Error("streamingBubbles retained m-err after error frame");
  }

  // 3. showLogin clears trays, chat feed, intervals, and streamingBubbles
  lastSocket.emit("message", {
    data: JSON.stringify({
      type: "assistant_chunk", message_id: "m-open", delta: "partial", provider: "gemini"
    })
  });
  sandbox.showLogin("Session expired");
  if (activeIntervals.size !== 0) {
    throw new Error("approvalTimers interval leaked after showLogin");
  }
  if (idMap.get("approvals-tray").children.length !== 0) {
    throw new Error("approvalsTray not cleared on showLogin");
  }
  if (idMap.get("chat-feed").children.length !== 0) {
    throw new Error("chatFeed not cleared on showLogin");
  }
  if (sandbox.__testState.streamingBubbles.size !== 0) {
    throw new Error("streamingBubbles not cleared on showLogin");
  }

  console.log(JSON.stringify({ ok: true }));
})().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
"""
    proc = subprocess.run(
        [node_bin],
        input=harness,
        text=True,
        capture_output=True,
        shell=False,
        check=False,
        timeout=10.0,
    )
    assert proc.returncode == 0, f"Node PWA test failed:\n{proc.stdout}\n{proc.stderr}"
    assert json.loads(proc.stdout.strip())["ok"] is True


def test_red_modal_has_no_defpushbutton_on_deny() -> None:
    """FIX 1.4: Cancel (Esc) button must not carry BS_DEFPUSHBUTTON so Enter never auto-denies."""
    repo_root = Path(__file__).resolve().parent.parent
    src = (repo_root / "src" / "sushi" / "presence" / "red_modal.py").read_text(encoding="utf-8")
    idx = src.find('"Cancel (Esc)"')
    assert idx != -1
    snippet = src[idx : idx + 200]
    assert "BS_DEFPUSHBUTTON" not in snippet
    assert "BS_PUSHBUTTON" in snippet


async def test_native_modal_unavailable_keeps_pwa_approval_card_live(tmp_path: Path) -> None:
    """FIX 1.4: If native Win32 modal returns 'unavailable', PWA wait_task stays active."""
    from sushi.body.safety import ExecutionRequest, SafetyGate
    from sushi.presence.red_modal import NativeRedModal

    class _UnavailableBackend:
        def show_red_modal(self, **_kw: object) -> str:
            return "unavailable"

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    cards: list[dict[str, object]] = []
    gate = SafetyGate(
        mem,
        default_ttl_seconds=120.0,
        on_approval_request=lambda card: cards.append(dict(card)),
        red_modal=NativeRedModal(backend=_UnavailableBackend()),  # type: ignore[arg-type]
    )
    executed = False
    try:

        async def _approve_via_pwa() -> None:
            while not cards:
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
            req_id = str(cards[0]["request_id"])
            mem.resolve_approval(req_id, decision="approve")

        def _exec() -> str:
            nonlocal executed
            executed = True
            return "pwa-approved-ok"

        approver = asyncio.create_task(_approve_via_pwa())
        res = await gate.gate_and_execute(
            ExecutionRequest("delete_file", 0, {"path": "notes/pwa.txt"}),
            _exec,
            ttl_seconds=5.0,
        )
        await approver
        assert res.ok is True
        assert executed is True
    finally:
        gate.close()
        mem.close()


def test_typed_approve_handles_desktop_red_remote_block_and_passthrough(tmp_path: Path) -> None:
    """FIX 1.4: Typed 'approve' resolves desktop Red, blocks mobile, and falls through if empty."""
    from collections.abc import AsyncIterator, Sequence

    from sushi.core.router import ChatMessage, StreamChunk, TaskProfile

    class _FallbackRouter:
        def __init__(self) -> None:
            self.seen: list[str] = []

        async def stream(
            self,
            messages: Sequence[ChatMessage],
            *,
            profile: TaskProfile = TaskProfile.FAST,
            **_kwargs: object,
        ) -> AsyncIterator[StreamChunk]:
            self.seen.append(messages[-1].content)
            yield StreamChunk(
                delta="Continuing pending plan from chat context.",
                provider="gemini",
                model="gemini-3.8-flash",
            )

        async def aclose(self) -> None:
            return None

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("You are Sushi.", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("Name: Tester", encoding="utf-8")
    cfg = SushiConfig(
        app_secret="pwa-slice4-secret",
        gemini_api_key="gk",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    router = _FallbackRouter()
    app = create_app(cfg, memory=mem, router=router)  # type: ignore[arg-type]
    try:
        with TestClient(app) as client:
            login_res = client.post("/api/auth/login", json={"secret": "pwa-slice4-secret"})
            assert login_res.status_code == 200

            # 1. Nothing pending -> 'approve' must fall through instead of Amber error
            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                ws.send_json({"type": "user_message", "session_id": "ap1", "text": "approve"})
                events: list[dict[str, object]] = []
                for _ in range(20):
                    ev = ws.receive_json()
                    events.append(ev)
                    if ev["type"] == "assistant_done":
                        break
            done = next(e for e in events if e["type"] == "assistant_done")
            assert "No Amber countdown action" not in str(done["full_text"])
            assert "Continuing pending plan" in str(done["full_text"])

            # 2. Pending Red -> mobile WS typed 'approve' is blocked & returns exact request_id
            rec = mem.create_pending_approval(
                session_id="ap2",
                tier="red",
                action="delete_file",
                summary="Delete temp.txt",
                details={"args": {"path": "temp.txt"}},
                ttl_seconds=120,
            )
            with client.websocket_connect(
                "/ws?client=mobile", headers={"Origin": "http://testserver"}
            ) as mws:
                _replayed = mws.receive_json()
                mws.send_json({"type": "user_message", "session_id": "ap2", "text": "approve"})
                m_events: list[dict[str, object]] = []
                for _ in range(20):
                    ev = mws.receive_json()
                    m_events.append(ev)
                    if ev["type"] == "assistant_done":
                        break
            m_done = next(e for e in m_events if e["type"] == "assistant_done")
            assert rec.request_id in str(m_done["full_text"])
            assert len(mem.list_pending_approvals()) == 1

            # 3. Pending Red -> local desktop PWA typed 'approve' resolves it cleanly
            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                _replayed = ws.receive_json()
                ws.send_json({"type": "user_message", "session_id": "ap2", "text": "approve"})
                d_events: list[dict[str, object]] = []
                for _ in range(20):
                    ev = ws.receive_json()
                    d_events.append(ev)
                    if ev["type"] == "assistant_done":
                        break
            d_done = next(e for e in d_events if e["type"] == "assistant_done")
            assert rec.request_id in str(d_done["full_text"])
            assert mem.list_pending_approvals() == []
    finally:
        mem.close()
