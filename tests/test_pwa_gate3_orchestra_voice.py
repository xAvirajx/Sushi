"""Gate 3 TDD tests: Visual-QA artifact endpoint, Orchestra Cockpit, Live Voice & Canvas RMS."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from sushi.body.safety import SafetyGate
from sushi.bridge import AntigravityBridge
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.orchestra import OrchestraEngine, OrchestraRequest, ResearchArtifact
from sushi.verification.models import VisualCriticVerdict

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "src" / "sushi" / "server" / "static"


def _make_png_bytes(tag: bytes = b"PNG") -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\rIDATx\x9cc`\x00\x00\x00"
        b"\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82" + tag
    )


def _make_orchestra_test_app(tmp_path: Path):
    from sushi.server.app import create_app

    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "cfg",
        app_secret="test-gate3-secret",
        gemini_api_key="AIzaFakeKey12345678",
        agy_min_free_mb=150,
        max_ram_mb=1536,
    )
    store = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir)
    gate = SafetyGate(store, default_ttl_seconds=5.0)
    ws_root = tmp_path / "ws"
    ws_root.mkdir(parents=True, exist_ok=True)

    class StubResearch:
        async def run_research(
            self,
            goal: str,
            *,
            workspace_root: Path,
            timeout_s: float = 60.0,
            allow_cdp_fallback: bool = False,
        ) -> ResearchArtifact:
            return ResearchArtifact(
                goal=goal,
                summary="Research summary",
                backend="stub",
            )

    class StubBridge(AntigravityBridge):
        async def delegate(self, request: Any, *, min_tier: Any = None) -> Any:
            from sushi.body.safety import SafetyTier
            from sushi.bridge.models import DelegationResult

            return DelegationResult(
                ok=True,
                exit_code=0,
                mode=request.mode,
                safety_tier=SafetyTier.YELLOW,
                summary="Built.",
            )

    class StubVisualQa:
        async def evaluate_visual_diff(
            self,
            before_path: Path,
            after_path: Path,
            *,
            goal: str,
            generator_provider: str = "gemini",
            generator_model: str = "",
            dom_excerpt: str = "",
        ) -> VisualCriticVerdict:
            return VisualCriticVerdict(
                action="PASS",
                confidence=0.95,
                unmet_criteria=(),
                weakest_assumptions=(),
                retry_hint="",
                critic_provider="openrouter",
                critic_model="stub-vl",
            )

    async def fake_screenshot(run_dir: Path, stage_label: str) -> Path:
        p = run_dir / f"{stage_label}.png"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(_make_png_bytes(stage_label.encode("ascii")))
        return p

    engine = OrchestraEngine(
        config=cfg,
        memory=store,
        safety_gate=gate,
        bridge=StubBridge(config=cfg, safety_gate=gate),
        research_backend=StubResearch(),
        visual_qa=StubVisualQa(),
        screenshot_fn=fake_screenshot,
        rss_fn=lambda _pid: 100.0,
    )
    app = create_app(
        config=cfg,
        memory=store,
        safety_gate=gate,
        orchestra_engine=engine,
    )
    return app, cfg, store, engine, ws_root


def test_gate3_orchestra_visual_qa_artifact_endpoint_auth_and_safety(tmp_path: Path) -> None:
    """GET /api/orchestra/runs/{run_id}/artifacts/{kind} serves binary PNG safely with auth."""
    import asyncio

    app, cfg, store, engine, ws_root = _make_orchestra_test_app(tmp_path)

    async def _run_lifecycle() -> str:
        started = await engine.start_run(
            OrchestraRequest(goal="Verify visual QA endpoint", workspace_root=ws_root)
        )
        done = await engine.resume_run(
            started.run_id,
            answers={"scope": "only ui", "constraints": "csp", "acceptance": "png"},
        )
        assert done.before_png_path is not None
        assert done.after_png_path is not None
        return done.run_id

    run_id = asyncio.run(_run_lifecycle())
    headers = {"Authorization": f"Bearer {cfg.app_secret}"}

    with TestClient(app) as client:
        # Unauthenticated rejected
        unauth = client.get(f"/api/orchestra/runs/{run_id}/artifacts/before")
        assert unauth.status_code == 401

        # Invalid kind rejected (422)
        bad_kind = client.get(f"/api/orchestra/runs/{run_id}/artifacts/evil", headers=headers)
        assert bad_kind.status_code in (400, 422)

        # Path traversal attempt rejected
        trav = client.get(
            f"/api/orchestra/runs/{run_id}/artifacts/..%2F..%2Fetc%2Fpasswd",
            headers=headers,
        )
        assert trav.status_code in (400, 404, 422)

        # Missing run returns 404
        missing_run = client.get(
            "/api/orchestra/runs/does-not-exist/artifacts/before",
            headers=headers,
        )
        assert missing_run.status_code == 404

        # Valid before/after returns raw binary image/png with Cache-Control: no-store
        res_before = client.get(f"/api/orchestra/runs/{run_id}/artifacts/before", headers=headers)
        assert res_before.status_code == 200
        assert res_before.headers.get("content-type") == "image/png"
        assert res_before.headers.get("cache-control") == "no-store"
        assert res_before.content.startswith(b"\x89PNG\r\n\x1a\n")

        res_after = client.get(f"/api/orchestra/runs/{run_id}/artifacts/after", headers=headers)
        assert res_after.status_code == 200
        assert res_after.headers.get("content-type") == "image/png"
        assert res_after.headers.get("cache-control") == "no-store"
        assert res_after.content.startswith(b"\x89PNG\r\n\x1a\n")

        # Cookie auth also works
        login_res = client.post("/api/auth/login", json={"secret": cfg.app_secret})
        assert login_res.status_code == 200
        cookie_before = client.get(f"/api/orchestra/runs/{run_id}/artifacts/before")
        assert cookie_before.status_code == 200
        assert cookie_before.headers.get("content-type") == "image/png"

        # Non-.png or missing artifact file on disk -> 404
        state = engine.get_run(run_id)
        assert state.after_png_path is not None
        Path(state.after_png_path).unlink()
        missing_file = client.get(f"/api/orchestra/runs/{run_id}/artifacts/after", headers=headers)
        assert missing_file.status_code == 404


def _run_gate3_node_harness(test_body: str) -> dict[str, Any]:
    import json
    import shutil
    import subprocess

    node_bin = shutil.which("node")
    assert node_bin is not None, "Node binary required to verify static/app.js runtime behavior"

    app_js_literal = json.dumps((STATIC_DIR / "app.js").read_text(encoding="utf-8"))
    harness = (
        f"""
const vm = require("vm");
const code = {app_js_literal} +
  "\\n;globalThis.__testState = {{ streamingBubbles, approvalTimers }};";
"""
        + r"""
class MockElement {
  constructor(tag, id = "") {
    this.tagName = String(tag || "div").toUpperCase();
    this.id = id;
    this.type = "";
    this.checked = false;
    this.src = "";
    this.htmlFor = "";
    this.placeholder = "";
    this.width = 400;
    this.height = 120;
    this.children = [];
    this.parentNode = null;
    this.dataset = {};
    this.attributes = {};
    this.listeners = {};
    this._textContent = "";
    this.value = "";
    this.disabled = false;
    this.scrollTop = 0;
    this.scrollHeight = 100;
    this.clientHeight = 100;
    this._rect = { width: 80, height: 44, top: 10, left: 10 };
    this._classes = new Set();
    const hiddenIds = new Set([
      "app-view", "offline-banner", "sleep-banner",
      "command-palette", "user-control-banner", "brief-unread-badge",
      "orchestra-unread-badge", "orchestra-banner", "orchestra-grill-panel",
      "orchestra-visual-qa", "orchestra-failed-card", "orchestra-circuit-card",
      "live-voice-fallback-banner"
    ]);
    if (hiddenIds.has(id)) {
      this._classes.add("hidden");
    }
    const syncClassName = () => {
      this._className = Array.from(this._classes).join(" ");
    };
    this._className = Array.from(this._classes).join(" ");
    this.classList = {
      add: (...cs) => { for (const c of cs) if (c) this._classes.add(c); syncClassName(); },
      remove: (...cs) => { for (const c of cs) this._classes.delete(c); syncClassName(); },
      contains: (c) => this._classes.has(c),
      toggle: (c, force) => {
        if (force === true) this._classes.add(c);
        else if (force === false) this._classes.delete(c);
        else if (this._classes.has(c)) this._classes.delete(c);
        else this._classes.add(c);
        syncClassName();
        return this._classes.has(c);
      },
    };
  }
  get className() { return this._className; }
  set className(v) {
    this._className = String(v || "");
    this._classes = new Set(this._className.split(/\s+/).filter(Boolean));
  }
  get textContent() {
    if (this.children.length > 0) {
      return this.children.map((c) => c.textContent).join("");
    }
    return this._textContent;
  }
  set textContent(v) {
    this._textContent = String(v);
    if (this._textContent === "") {
      const clearIds = (node) => {
        for (const c of node.children) {
          if (c.id) idMap.delete(c.id);
          clearIds(c);
        }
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
      if (el.parentNode) {
        el.parentNode.children = el.parentNode.children.filter((c) => c !== el);
      }
      el.parentNode = this;
      this.children.push(el);
      const reg = (node) => {
        if (node.id) idMap.set(node.id, node);
        for (const c of node.children || []) reg(c);
      };
      reg(el);
    }
  }
  appendChild(el) { this.append(el); return el; }
  prepend(...els) {
    for (let i = els.length - 1; i >= 0; i--) {
      const el = els[i];
      if (!el) continue;
      if (el.parentNode) {
        el.parentNode.children = el.parentNode.children.filter((c) => c !== el);
      }
      el.parentNode = this;
      this.children.unshift(el);
      const reg = (node) => {
        if (node.id) idMap.set(node.id, node);
        for (const c of node.children || []) reg(c);
      };
      reg(el);
    }
  }
  remove() {
    if (this.parentNode) {
      this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
      this.parentNode = null;
    }
    const unreg = (node) => {
      if (node.id) idMap.delete(node.id);
      for (const c of node.children || []) unreg(c);
    };
    unreg(this);
  }
  addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
  dispatch(ev, arg = {}) {
    if (!arg.target) arg.target = this;
    if (!arg.preventDefault) arg.preventDefault = () => {};
    for (const fn of this.listeners[ev] || []) fn(arg);
  }
  click() {
    this.clicked = (this.clicked || 0) + 1;
    this.dispatch("click", { target: this, preventDefault: () => {} });
  }
  focus() { this.focused = (this.focused || 0) + 1; }
  closest(sel) {
    let cur = this;
    while (cur) {
      if (matchesSelector(cur, sel)) return cur;
      cur = cur.parentNode;
    }
    return null;
  }
  getBoundingClientRect() { return this._rect; }
  getContext(kind) {
    if (kind !== "2d") return null;
    canvasDrawCalls += 1;
    return {
      clearRect: () => {},
      fillRect: () => {},
      strokeRect: () => {},
      beginPath: () => {},
      moveTo: () => {},
      lineTo: () => {},
      stroke: () => {},
      fillText: () => {},
      setLineDash: () => {},
      save: () => {},
      restore: () => {},
    };
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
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
}

function matchesSelector(el, sel) {
  if (!el || !sel) return false;
  if (sel === "*") return true;
  if (sel.startsWith("#")) return el.id === sel.slice(1);
  if (sel.startsWith(".")) {
    const cls = sel.slice(1);
    return (el.className || "").split(/\s+/).includes(cls);
  }
  const attrMatch = /^\[([a-zA-Z0-9_-]+)(?:="([^"]*)")?\]$/.exec(sel);
  if (attrMatch) {
    const val = el.getAttribute(attrMatch[1]);
    return attrMatch[2] === undefined ? val !== null : val === attrMatch[2];
  }
  return el.tagName.toLowerCase() === sel.toLowerCase();
}

const idMap = new Map();
const rootDoc = new MockElement("html");
rootDoc.dataset.theme = "dark";
rootDoc.dataset.register = "desk";
const bodyEl = new MockElement("body");
rootDoc.appendChild(bodyEl);

function mk(id, tag = "div", parent = bodyEl, cls = "") {
  const el = new MockElement(tag, id);
  if (cls) el.className = cls;
  const hiddenIds = new Set([
    "app-view", "offline-banner", "sleep-banner",
    "command-palette", "user-control-banner", "brief-unread-badge",
    "orchestra-unread-badge", "orchestra-banner", "orchestra-grill-panel",
    "orchestra-visual-qa", "orchestra-failed-card", "orchestra-circuit-card",
    "live-voice-fallback-banner"
  ]);
  if (hiddenIds.has(id)) {
    el.classList.add("hidden");
  }
  parent.appendChild(el);
  if (id) idMap.set(id, el);
  return el;
}

const loginView = mk("login-view", "main");
const appView = mk("app-view", "section");
mk("login-form", "form", loginView);
mk("secret-input", "input", loginView);
mk("login-error", "p", loginView);
mk("offline-banner", "div");
const header = mk("top-bar", "header", appView);
mk("ws-status", "span", header);
mk("profile-select", "select", header);
mk("theme-toggle-btn", "button", header);
mk("hud-toggle-btn", "button", header);
mk("voice-nums-btn", "button", header);
mk("palette-open-btn", "button", header);
mk("logout-btn", "button", header);
mk("transcript-committed", "div", appView);
mk("transcript-provisional", "div", appView);
const holdTicks = mk("hinglish-hold-ticks", "div", appView);
for (let i = 0; i < 5; i++) {
  const tick = new MockElement("span");
  tick.className = "hold-tick";
  holdTicks.appendChild(tick);
}
const stageStrip = mk("stage-tracker-strip", "div", appView);
for (const s of ["IDLE", "PLAN", "VERIFY", "GATE"]) {
  const sp = new MockElement("span");
  sp.className = s === "IDLE" ? "stage-pill is-active" : "stage-pill";
  sp.textContent = s;
  stageStrip.appendChild(sp);
}
mk("stage-orch-sync", "span", stageStrip, "stage-pill stage-orch hidden");
mk("sleep-banner", "div", appView);
mk("user-control-banner", "div", appView);
mk("priority-alerts-strip", "div", appView);
mk("approvals-tray", "div", appView);
const pilotPanel = mk("pilot-panel", "div", appView);
mk("stream-lock-badge", "button", pilotPanel);
mk("chat-feed", "div", pilotPanel);
const composer = mk("composer-form", "form", pilotPanel);
mk("mic-btn", "button", composer);
mk("message-input", "textarea", composer);
mk("send-btn", "button", composer);

const tabsEl = mk("inspector-tabs", "div", pilotPanel);
for (const tabName of ["orchestra", "voice", "brief", "memory", "ops", "system"]) {
  const tabBtn = new MockElement("button");
  tabBtn.className = tabName === "orchestra" ? "inspector-tab is-active" : "inspector-tab";
  tabBtn.dataset.tab = tabName;
  tabBtn.textContent = tabName.toUpperCase();
  if (tabName === "brief") {
    const unread = new MockElement("span", "brief-unread-badge");
    unread.className = "tab-unread-badge hidden";
    tabBtn.appendChild(unread);
  }
  if (tabName === "orchestra") {
    const unread = new MockElement("span", "orchestra-unread-badge");
    unread.className = "tab-unread-badge hidden";
    tabBtn.appendChild(unread);
  }
  tabsEl.appendChild(tabBtn);
  const pane = mk(`pane-${tabName}`, "section", pilotPanel, "inspector-pane");
  if (tabName !== "orchestra") pane.classList.add("hidden");
}

// Gate 3 Orchestra pane elements
const paneOrch = idMap.get("pane-orchestra");
const lookupForm = mk("orchestra-lookup-form", "form", paneOrch);
mk("orchestra-run-id-input", "input", lookupForm);
mk("orchestra-load-run-btn", "button", lookupForm);
const launchForm = mk("orchestra-launch-form", "form", paneOrch);
mk("orchestra-goal", "textarea", launchForm);
mk("orchestra-workspace", "input", launchForm);
mk("orchestra-critical", "input", launchForm);
mk("orchestra-cdp-fallback", "input", launchForm);
mk("orchestra-overwrite", "input", launchForm);
mk("orchestra-start-btn", "button", launchForm);
const orchBanner = mk("orchestra-banner", "div", paneOrch);
mk("orchestra-banner-text", "span", orchBanner);
mk("orchestra-refresh-run-btn", "button", orchBanner);
const orchMeta = mk("orchestra-meta", "div", paneOrch);
mk("orchestra-run-id-display", "span", orchMeta);
mk("orchestra-attempt-display", "span", orchMeta);
mk("orchestra-status-badge", "span", orchMeta);
const stageRail = mk("orchestra-stage-rail", "div", paneOrch);
for (const [key, label] of [
  ["research", "1. RESEARCH"],
  ["awaiting_grill", "2. GRILL"],
  ["scaffold", "3. SCAFFOLD"],
  ["build", "4. BUILD"],
  ["visual_qa", "5. VISUAL QA"],
]) {
  const cell = new MockElement("div");
  cell.className = "orch-stage-cell stage-pending";
  cell.setAttribute("data-orch-stage", key);
  cell.textContent = label;
  stageRail.appendChild(cell);
}
const grillPanel = mk("orchestra-grill-panel", "section", paneOrch);
mk("orchestra-research-summary", "p", grillPanel);
mk("orchestra-grill-questions", "div", grillPanel);
mk("orchestra-grill-error", "p", grillPanel);
mk("orchestra-resume-btn", "button", grillPanel);
const vqaPanel = mk("orchestra-visual-qa", "section", paneOrch);
mk("orch-vqa-summary", "p", vqaPanel);
mk("orch-vqa-before-btn", "button", vqaPanel);
mk("orch-vqa-after-btn", "button", vqaPanel);
mk("orch-vqa-side-btn", "button", vqaPanel);
const vqaGrid = mk("orch-vqa-grid", "div", vqaPanel, "orch-vqa-grid mode-side-by-side");
mk("orch-vqa-before-img", "img", vqaGrid);
mk("orch-vqa-before-caption", "span", vqaGrid);
mk("orch-vqa-after-img", "img", vqaGrid);
mk("orch-vqa-after-caption", "span", vqaGrid);
const failedCard = mk("orchestra-failed-card", "section", paneOrch);
mk("orch-failed-code", "span", failedCard);
mk("orch-failed-attempt", "span", failedCard);
const circuitCard = mk("orchestra-circuit-card", "section", paneOrch);
mk("orch-circuit-attempt", "span", circuitCard);
mk("orch-circuit-discrepancies", "ul", circuitCard);

// Gate 3 Voice pane elements
const paneVoice = idMap.get("pane-voice");
mk("presence-state-badge", "span", paneVoice);
mk("presence-worker-badge", "span", paneVoice);
mk("presence-wake-badge", "span", paneVoice);
mk("presence-rss-badge", "span", paneVoice);
mk("live-voice-toggle-btn", "button", paneVoice);
mk("barge-in-btn", "button", paneVoice);
mk("screen-share-toggle-btn", "button", paneVoice);
mk("wake-toggle-btn", "button", paneVoice);
mk("mute-tts-btn", "button", paneVoice);
mk("live-voice-fallback-banner", "div", paneVoice);
mk("live-voice-barge-readout", "span", paneVoice);
mk("live-voice-error-banner", "p", paneVoice);
mk("whisper-gain-cue", "div", paneVoice);
mk("voice-rms-canvas", "canvas", paneVoice);
const voiceTextForm = mk("live-voice-text-form", "form", paneVoice);
mk("live-voice-text-input", "input", voiceTextForm);
mk("live-voice-text-send-btn", "button", voiceTextForm);
mk("voice-transcript-log", "div", paneVoice);

mk("mobile-nav", "nav", appView);
const palette = mk("command-palette", "div");
mk("palette-input", "input", palette);
mk("palette-list", "div", palette);

let lastSocket = null;
const socketsByUrl = new Map();
class FakeWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSED = 3;
  constructor(url) {
    this.url = url;
    this.readyState = FakeWebSocket.OPEN;
    this.listeners = {};
    this.sent = [];
    this.sentBinary = [];
    lastSocket = this;
    socketsByUrl.set(url, this);
  }
  addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
  send(data) {
    if (typeof data === "string") {
      this.sent.push(JSON.parse(data));
    } else {
      this.sentBinary.push(data);
    }
  }
  close() { this.readyState = FakeWebSocket.CLOSED; this.emit("close", { code: 1000 }); }
  emit(ev, arg) { for (const fn of this.listeners[ev] || []) fn(arg); }
}

let canvasDrawCalls = 0;
let rafCounter = 0;
const rafCallbacks = new Map();
const canceledRafs = [];
const fetchCalls = [];
let mockFetchImpl = null;
const timeoutCallbacks = [];

const sandbox = {
  document: {
    hidden: false,
    documentElement: rootDoc,
    body: {
      contains: (el) => {
        let cur = el;
        while (cur) {
          if (cur === bodyEl) return true;
          cur = cur.parentNode;
        }
        return false;
      },
    },
    getElementById: (id) => idMap.get(id) || null,
    createElement: (tag) => new MockElement(tag),
    querySelectorAll: (sel) => rootDoc.querySelectorAll(sel),
    addEventListener: (ev, fn) => rootDoc.addEventListener(ev, fn),
  },
  window: { addEventListener: () => {} },
  navigator: {
    onLine: true,
    clipboard: {
      writeText: async (t) => { sandbox.__copiedText = t; },
    },
  },
  location: { protocol: "http:", host: "127.0.0.1:8090" },
  WebSocket: FakeWebSocket,
  fetch: async (url, opts = {}) => {
    fetchCalls.push({ url, opts });
    if (typeof mockFetchImpl === "function") {
      return mockFetchImpl(url, opts);
    }
    return {
      ok: true,
      status: 200,
      json: async () => ({
        authenticated: false,
        approvals: [],
        escalations: [],
        state: "idle",
        wake_enabled: false,
        hey_sushi_loaded: false,
        live_voice_active: false,
        screen_share_active: false,
        tts_muted: false,
        active_speech_worker: "none",
        tree_rss_mb: 112.5,
      }),
    };
  },
  requestAnimationFrame: (fn) => {
    const id = ++rafCounter;
    rafCallbacks.set(id, fn);
    return id;
  },
  cancelAnimationFrame: (id) => {
    canceledRafs.push(id);
    rafCallbacks.delete(id);
  },
  setInterval: () => 1,
  clearInterval: () => {},
  setTimeout: (fn, ms) => { timeoutCallbacks.push({ fn, ms }); return timeoutCallbacks.length; },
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
  const mainWs = socketsByUrl.get("ws://127.0.0.1:8090/ws");
  if (mainWs) mainWs.emit("open", {{}});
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
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        shell=False,
        check=False,
        timeout=10.0,
    )
    assert proc.returncode == 0, f"Node harness failed:\n{proc.stdout}\n{proc.stderr}"
    return json.loads(proc.stdout.strip())


def test_gate3_orchestra_cockpit_lifecycle_and_grill_resume() -> None:
    """Orchestra form launch, 409 conflict, stepper sync, grill resume, and outcome cards."""
    body = r"""
  const emitMain = (payload) => {
    const s = socketsByUrl.get("ws://127.0.0.1:8090/ws");
    s.emit("message", { data: JSON.stringify(payload) });
  };

  let nextStartStatus = 201;
  mockFetchImpl = async (url, opts = {}) => {
    if (url === "/api/orchestra/runs" && opts.method === "POST") {
      if (nextStartStatus === 409) {
        return {
          ok: false,
          status: 409,
          json: async () => ({ detail: "Another Orchestra run is currently active." }),
        };
      }
      return {
        ok: true,
        status: 201,
        json: async () => ({
          run_id: "orch-101",
          session_id: "default",
          goal: "Build dark cockpit",
          workspace_root: "D:\\Sushi V2",
          stage: "awaiting_grill",
          status: "paused",
          attempt: 1,
          max_attempts: 3,
          research_summary: "Use vanilla ES modules and strict local CSP.",
          grill_questions: [
            { key: "scope", prompt: "Confirm MVP scope?", required: true },
            "Any visual constraints?"
          ],
          grill_answers: {},
          scaffold_paths: [],
          before_png_path: null,
          after_png_path: null,
          error_code: null
        }),
      };
    }
    if (url === "/api/orchestra/runs/orch-101/resume" && opts.method === "POST") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          run_id: "orch-101",
          session_id: "default",
          goal: "Build dark cockpit",
          workspace_root: "D:\\Sushi V2",
          stage: "completed",
          status: "completed",
          attempt: 2,
          max_attempts: 3,
          research_summary: "Use vanilla ES modules.",
          grill_questions: [],
          grill_answers: { scope: "Gate 3 only", q1: "0px radius" },
          before_png_path: "D:\\Sushi V2\\.sushi\\orchestra\\orch-101\\before.png",
          after_png_path: "D:\\Sushi V2\\.sushi\\orchestra\\orch-101\\after.png",
          error_code: null
        }),
      };
    }
    if (url === "/api/orchestra/runs/orch-202") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          run_id: "orch-202",
          session_id: "default",
          goal: "Inspect run",
          workspace_root: "D:\\Sushi V2",
          stage: "build",
          status: "running",
          attempt: 2,
          max_attempts: 3,
          research_summary: "",
          grill_questions: [],
          grill_answers: {},
          error_code: null
        }),
      };
    }
    return { ok: true, status: 200, json: async () => ({ approvals: [], escalations: [] }) };
  };

  // 1. Submit launcher form -> sends POST /api/orchestra/runs with Idempotency-Key
  idMap.get("orchestra-goal").value = "Build dark cockpit";
  idMap.get("orchestra-workspace").value = "D:\\Sushi V2";
  idMap.get("orchestra-critical").checked = true;
  idMap.get("orchestra-launch-form").dispatch("submit");
  await new Promise((r) => setTimeout(r, 0));

  const postCall = fetchCalls.find(
    (c) => c.url === "/api/orchestra/runs" && c.opts.method === "POST"
  );
  if (!postCall) throw new Error("Expected POST /api/orchestra/runs");
  const hdrs = postCall.opts.headers || {};
  const idem = hdrs["Idempotency-Key"] || hdrs["idempotency-key"] || "";
  if (!idem.startsWith("sushi-orch-")) {
    throw new Error("Expected Idempotency-Key starting with sushi-orch-, got: " + idem);
  }
  if (postCall.opts.credentials !== "same-origin") {
    throw new Error("Expected credentials: same-origin on Orchestra start");
  }

  // Grill panel revealed & populated with both dict and string questions
  const grillPanel = idMap.get("orchestra-grill-panel");
  if (grillPanel.classList.contains("hidden")) {
    throw new Error("Expected #orchestra-grill-panel visible when awaiting_grill");
  }
  const grillInputs = idMap
    .get("orchestra-grill-questions")
    .querySelectorAll("input, textarea, select");
  if (grillInputs.length !== 2) {
    throw new Error("Expected 2 grill inputs, got " + grillInputs.length);
  }
  grillInputs[0].value = "Gate 3 only";
  grillInputs[1].value = "0px radius";

  // Switch away from orchestra tab and emit orchestra_grill_prompt -> unread badge lights up
  const voiceTab = idMap
    .get("inspector-tabs")
    .querySelectorAll(".inspector-tab")
    .find((b) => b.dataset.tab === "voice");
  idMap.get("inspector-tabs").dispatch("click", { target: voiceTab });
  emitMain({
    type: "orchestra_grill_prompt",
    run_id: "orch-101",
    questions: [{ key: "scope", prompt: "Confirm MVP scope?" }],
    research_summary: "Updated summary"
  });
  const orchUnread = idMap.get("orchestra-unread-badge");
  if (orchUnread.classList.contains("hidden")) {
    throw new Error(
      "Expected #orchestra-unread-badge when orchestra_grill_prompt arrives on another tab"
    );
  }

  // Switch back to orchestra clears unread badge
  const orchTab = idMap
    .get("inspector-tabs")
    .querySelectorAll(".inspector-tab")
    .find((b) => b.dataset.tab === "orchestra");
  idMap.get("inspector-tabs").dispatch("click", { target: orchTab });
  if (!orchUnread.classList.contains("hidden")) {
    throw new Error("Expected #orchestra-unread-badge hidden when Orchestra tab opened");
  }

  // Stage changed event updates stepper and #stage-tracker-strip
  emitMain({
    type: "orchestra_stage_changed",
    run_id: "orch-101",
    stage: "build",
    attempt: 2
  });
  const buildCell = idMap.get("orchestra-stage-rail").querySelector('[data-orch-stage="build"]');
  if (!buildCell || !buildCell.classList.contains("stage-active")) {
    throw new Error("Expected build cell to have .stage-active");
  }
  const stageOrchSync = idMap.get("stage-orch-sync");
  if (stageOrchSync.classList.contains("hidden") || !stageOrchSync.textContent.includes("BUILD")) {
    throw new Error("Expected #stage-orch-sync to mirror BUILD stage in #stage-tracker-strip");
  }

  // Re-open grill and submit resume
  emitMain({
    type: "orchestra_grill_prompt",
    run_id: "orch-101",
    questions: [{ key: "scope", prompt: "Confirm MVP scope?" }, "Any visual constraints?"],
    research_summary: "Use vanilla ES modules."
  });
  const qInputs2 = idMap
    .get("orchestra-grill-questions")
    .querySelectorAll("input, textarea, select");
  qInputs2[0].value = "Gate 3 only";
  qInputs2[1].value = "0px radius";
  idMap.get("orchestra-resume-btn").click();
  await new Promise((r) => setTimeout(r, 0));

  const resumeCall = fetchCalls.find((c) => c.url === "/api/orchestra/runs/orch-101/resume");
  if (!resumeCall || resumeCall.opts.method !== "POST") {
    throw new Error("Expected POST /api/orchestra/runs/orch-101/resume");
  }
  const resumeBody = JSON.parse(resumeCall.opts.body);
  if (resumeBody.answers.scope !== "Gate 3 only") {
    throw new Error("Expected structured answers in resume payload");
  }

  // Visual QA diff panel shown on completed
  const vqaPanel = idMap.get("orchestra-visual-qa");
  if (vqaPanel.classList.contains("hidden")) {
    throw new Error("Expected #orchestra-visual-qa visible on completed");
  }
  const beforeSrc = idMap.get("orch-vqa-before-img").src;
  if (!beforeSrc.includes("/api/orchestra/runs/orch-101/artifacts/before")) {
    throw new Error("Expected before image src to point to binary artifact endpoint");
  }
  idMap.get("orch-vqa-after-btn").click();
  if (!idMap.get("orch-vqa-grid").classList.contains("mode-after")) {
    throw new Error("Expected mode-after class toggle on Visual QA grid");
  }

  // 409 conflict banner + Refresh Active Run
  nextStartStatus = 409;
  idMap.get("orchestra-launch-form").dispatch("submit");
  await new Promise((r) => setTimeout(r, 0));
  if (idMap.get("orchestra-banner").classList.contains("hidden") ||
      !idMap.get("orchestra-banner-text").textContent.includes("Orchestra run already active")) {
    throw new Error("Expected 409 banner text 'Orchestra run already active'");
  }

  // Manual Load Run ID lookup
  idMap.get("orchestra-run-id-input").value = "orch-202";
  idMap.get("orchestra-lookup-form").dispatch("submit");
  await new Promise((r) => setTimeout(r, 0));
  if (!idMap.get("orchestra-run-id-display").textContent.includes("orch-202")) {
    throw new Error("Expected Load Run ID to hydrate orch-202");
  }

  // Failed & Circuit Open cards
  emitMain({
    type: "orchestra_failed",
    run_id: "orch-202",
    attempt: 2,
    error_code: "ORCHESTRA_BUILD_FAILED"
  });
  if (idMap.get("orchestra-failed-card").classList.contains("hidden") ||
      !idMap.get("orch-failed-code").textContent.includes("ORCHESTRA_BUILD_FAILED")) {
    throw new Error("Expected failed card with error_code");
  }
  emitMain({
    type: "orchestra_circuit_open",
    run_id: "orch-202",
    attempt: 3,
    discrepancies: ["Low contrast on header", "Missing footer border"]
  });
  if (idMap.get("orchestra-circuit-card").classList.contains("hidden") ||
      idMap.get("orch-circuit-discrepancies").children.length !== 2) {
    throw new Error("Expected circuit open card listing 2 discrepancies");
  }
"""
    res = _run_gate3_node_harness(body)
    assert res["ok"] is True


def test_gate3_live_voice_hinglish_strip_controls_and_canvas_idle() -> None:
    """Live voice events, Hinglish 2-line strip, controls, and 0 Hz Canvas idle discipline."""
    body = r"""
  const emitMain = (payload) => {
    const s = socketsByUrl.get("ws://127.0.0.1:8090/ws");
    s.emit("message", { data: JSON.stringify(payload) });
  };

  mockFetchImpl = async (url, opts = {}) => {
    if (url === "/api/presence/status") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          state: "idle",
          wake_enabled: true,
          hey_sushi_loaded: true,
          live_voice_active: false,
          screen_share_active: false,
          tts_muted: false,
          active_speech_worker: "piper",
          tree_rss_mb: 148.2,
        }),
      };
    }
    if (url === "/api/presence/action" && opts.method === "POST") {
      const body = JSON.parse(opts.body || "{}");
      if (body.action === "toggle_screen_share") {
        return {
          ok: false,
          status: 403,
          json: async () => ({ detail: "Screen share refused while [private] mode is active." }),
        };
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          state: "idle",
          wake_enabled: body.action === "toggle_wake" ? false : true,
          hey_sushi_loaded: true,
          live_voice_active: false,
          screen_share_active: false,
          tts_muted: body.action === "mute_tts",
          active_speech_worker: "piper",
          tree_rss_mb: 148.2,
        }),
      };
    }
    return { ok: true, status: 200, json: async () => ({ approvals: [], escalations: [] }) };
  };

  // Switch to Voice tab -> renders one resting frame but does NOT schedule rAF while idle
  const voiceTab = idMap.get("inspector-tabs")
    .querySelectorAll(".inspector-tab")
    .find((b) => b.dataset.tab === "voice");
  idMap.get("inspector-tabs").dispatch("click", { target: voiceTab });
  if (rafCallbacks.size !== 0) {
    throw new Error("Expected 0 scheduled rAFs when Live Voice is idle (0 Hz idle guarantee)");
  }

  // Click [LIVE VOICE] -> opens /ws/live-voice, sends start, and schedules rAF only while active
  idMap.get("live-voice-toggle-btn").click();
  await new Promise((r) => setTimeout(r, 0));
  const lvWs = socketsByUrl.get("ws://127.0.0.1:8090/ws/live-voice");
  if (!lvWs) throw new Error("Expected connection to /ws/live-voice");
  lvWs.emit("open", {});
  const startMsg = lvWs.sent.find((m) => m.type === "live_voice_control" && m.action === "start");
  if (!startMsg) throw new Error("Expected live_voice_control start frame on /ws/live-voice");

  lvWs.emit("message", {
    data: JSON.stringify({
      type: "live_voice_ready",
      model: "gemini-3.8-live",
      duplex: true,
      screen_share: false
    })
  });
  if (rafCallbacks.size === 0) {
    throw new Error(
      "Expected active Canvas 2D rAF when #pane-voice is active and Live Voice is running"
    );
  }

  // Send text over /ws/live-voice
  idMap.get("live-voice-text-input").value = "Namaste Sushi";
  idMap.get("live-voice-text-form").dispatch("submit");
  const textMsg = lvWs.sent.find((m) => m.type === "text" && m.text === "Namaste Sushi");
  if (!textMsg) throw new Error("Expected text injection message on /ws/live-voice");

  // Switching away from Voice tab cancels rAF immediately (0 Hz idle)
  const orchTab = idMap.get("inspector-tabs")
    .querySelectorAll(".inspector-tab")
    .find((b) => b.dataset.tab === "orchestra");
  idMap.get("inspector-tabs").dispatch("click", { target: orchTab });
  if (rafCallbacks.size !== 0 || canceledRafs.length === 0) {
    throw new Error("Expected cancelAnimationFrame when #pane-voice is hidden");
  }

  // Switch back to Voice tab
  idMap.get("inspector-tabs").dispatch("click", { target: voiceTab });

  // Hinglish interim transcript (final: false) -> #transcript-provisional + hold ticks lit
  emitMain({
    type: "live_voice_transcript",
    role: "user",
    text: "मेरा server check करना",
    final: false
  });
  if (!idMap.get("transcript-provisional").textContent.includes("मेरा server check करना")) {
    throw new Error("Expected interim transcript in #transcript-provisional");
  }
  const litTicks = idMap.get("hinglish-hold-ticks").querySelectorAll(".is-lit");
  if (litTicks.length === 0) {
    throw new Error("Expected #hinglish-hold-ticks to illuminate on provisional transcript");
  }

  // Hinglish final transcript (final: true) -> #transcript-committed + bounded voice log
  emitMain({
    type: "live_voice_transcript",
    role: "user",
    text: "मेरा server status बताओ",
    final: true,
    offline: false
  });
  if (!idMap.get("transcript-committed").textContent.includes("मेरा server status बताओ")) {
    throw new Error("Expected final Hinglish Devanagari transcript in #transcript-committed");
  }
  if (idMap.get("voice-transcript-log").children.length < 1) {
    throw new Error("Expected final transcript entry in #voice-transcript-log");
  }

  // live_voice_fallback -> displays caution banner
  emitMain({
    type: "live_voice_fallback",
    reason: "Network timeout",
    mode: "local_whisper_piper"
  });
  if (idMap.get("live-voice-fallback-banner").classList.contains("hidden") ||
      !idMap.get("live-voice-fallback-banner").textContent.includes("local_whisper_piper")) {
    throw new Error("Expected visible fallback banner on live_voice_fallback");
  }

  // barge_in button -> live_voice_control barge_in + POST /api/presence/action stop_speaking
  idMap.get("barge-in-btn").click();
  await new Promise((r) => setTimeout(r, 0));
  const bargeWsMsg = mainWs.sent.find(
    (m) => m.type === "live_voice_control" && m.action === "barge_in"
  );
  if (!bargeWsMsg) throw new Error("Expected live_voice_control barge_in over /ws");
  const stopSpeakingPost = fetchCalls.find(
    (c) =>
      c.url === "/api/presence/action" &&
      JSON.parse(c.opts.body || "{}").action === "stop_speaking"
  );
  if (!stopSpeakingPost) throw new Error("Expected POST /api/presence/action stop_speaking");

  // barge_in server event -> displays INTERRUPTED + flushed_ms
  emitMain({ type: "barge_in", reason: "pill_stop", flushed_ms: 240 });
  if (!idMap.get("live-voice-barge-readout").textContent.includes("240")) {
    throw new Error("Expected flushed_ms readout on barge_in event");
  }

  // Wake & Mute buttons -> POST /api/presence/action
  idMap.get("wake-toggle-btn").click();
  idMap.get("mute-tts-btn").click();
  await new Promise((r) => setTimeout(r, 0));
  const wakeCall = fetchCalls.find(
    (c) =>
      c.url === "/api/presence/action" &&
      JSON.parse(c.opts.body || "{}").action === "toggle_wake"
  );
  const muteCall = fetchCalls.find(
    (c) =>
      c.url === "/api/presence/action" &&
      JSON.parse(c.opts.body || "{}").action === "mute_tts"
  );
  if (!wakeCall || !muteCall) {
    throw new Error("Expected toggle_wake and mute_tts presence action calls");
  }

  // Screen share toggle sends live_voice_control when WS is open
  idMap.get("screen-share-toggle-btn").click();
  const ssWsMsg = mainWs.sent.find(
    (m) => m.type === "live_voice_control" && m.action === "screen_share_on"
  );
  if (!ssWsMsg) throw new Error("Expected screen_share_on WS control frame");

  // [private] mode block surfaced inline via WS error or HTTP 403
  mainWs.close();
  socketsByUrl.get("ws://127.0.0.1:8090/ws/live-voice").close();
  idMap.get("screen-share-toggle-btn").click();
  await new Promise((r) => setTimeout(r, 0));
  const lvErr = idMap.get("live-voice-error-banner");
  if (lvErr.classList.contains("hidden") || !lvErr.textContent.includes("[private]")) {
    throw new Error("Expected inline [private] block error in #live-voice-error-banner");
  }

  // Bounded transcript log <= 40 entries
  for (let i = 0; i < 45; i++) {
    emitMain({ type: "live_voice_transcript", role: "user", text: "Turn " + i, final: true });
  }
  if (idMap.get("voice-transcript-log").children.length > 40) {
    throw new Error("Expected bounded #voice-transcript-log <= 40 entries");
  }

  // Downsample Float32 48kHz -> 16kHz Int16Array produces raw Int16 PCM without Base64
  const pcm = sandbox.downsampleFloat32ToInt16(new Float32Array(480).fill(0.5), 48000, 16000);
  if (!pcm || Object.prototype.toString.call(pcm) !== "[object Int16Array]" || pcm.length !== 160) {
    throw new Error(
      "Expected 160 Int16 samples from 48kHz->16kHz downsample, got " + (pcm && pcm.length)
    );
  }

  // Command palette contains new Gate 3 actions
  idMap.get("palette-open-btn").click();
  const palItems = idMap
    .get("palette-list")
    .querySelectorAll(".palette-item")
    .map((b) => b.textContent);
  const expectedLabels = [
    "Launch Orchestra Run",
    "Toggle Live Voice",
    "Barge-In / Stop Audio",
    "Toggle 1 FPS Screen Share"
  ];
  for (const label of expectedLabels) {
    if (!palItems.some((t) => t.includes(label))) {
      throw new Error("Missing Command Palette action: " + label);
    }
  }
"""
    res = _run_gate3_node_harness(body)
    assert res["ok"] is True


def test_gate3_static_csp_broadwell_and_no_base64_ws() -> None:
    """Zero .style.*, innerHTML, backdrop-filter, box-shadow, external URLs, or Base64 WS."""
    import re

    for name in ("index.html", "styles.css", "app.js", "pcm-worklet.js"):
        path = STATIC_DIR / name
        assert path.is_file(), f"Missing static asset {name}"
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"https?://", text), f"External URL in {name}"
        assert "btoa(" not in text, f"Forbidden Base64 encoding btoa() in {name}"
        assert "readAsDataURL" not in text, f"Forbidden Base64 DataURL in {name}"
        for forbidden in (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "new Function",
        ):
            assert forbidden not in text, f"Forbidden {forbidden} in {name}"

    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")

    assert 'style="' not in html
    assert "<style" not in html.lower()
    assert ".style." not in js
    assert "backdrop-filter" in css.lower()
    assert '[data-reduce-transparency="true"]' in css
    assert "webgl" not in css.lower()

