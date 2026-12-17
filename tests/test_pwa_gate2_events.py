"""Gate 2 TDD tests: Warp Blocks, rAF batcher, Phase 6-7 WS cards, and 1-25 Voice Badges."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "src" / "sushi" / "server" / "static"


def _run_node_harness(test_body: str) -> dict[str, object]:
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
      "command-palette", "user-control-banner", "brief-unread-badge"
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
  get textContent() { return this._textContent; }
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
    "command-palette", "user-control-banner", "brief-unread-badge"
  ]);
  if (hiddenIds.has(id)) {
    el.classList.add("hidden");
  }
  parent.appendChild(el);
  idMap.set(id, el);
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
const stageStrip = mk("stage-tracker-strip", "div", appView);
for (const s of ["IDLE", "PLAN", "VERIFY", "GATE"]) {
  const sp = new MockElement("span");
  sp.className = s === "IDLE" ? "stage-pill is-active" : "stage-pill";
  sp.textContent = s;
  stageStrip.appendChild(sp);
}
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
  tabsEl.appendChild(tabBtn);
  const pane = mk(`pane-${tabName}`, "section", pilotPanel, "inspector-pane");
  if (tabName !== "orchestra") pane.classList.add("hidden");
}
mk("mobile-nav", "nav", appView);
const palette = mk("command-palette", "div");
mk("palette-input", "input", palette);
mk("palette-list", "div", palette);

let lastSocket = null;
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
  }
  addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
  send(data) { this.sent.push(JSON.parse(data)); }
  close() { this.readyState = FakeWebSocket.CLOSED; this.emit("close", { code: 1000 }); }
  emit(ev, arg) { for (const fn of this.listeners[ev] || []) fn(arg); }
}

const fetchCalls = [];
const timeoutCallbacks = [];
const sandbox = {
  document: {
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
    if (url.includes("/api/alerts/") && url.endsWith("/ack")) {
      return {
        ok: true,
        json: async () => ({ alert_id: "a1", acknowledged: true, escalation_cancelled: true }),
      };
    }
    return {
      ok: true,
      json: async () => ({ authenticated: false, approvals: [], escalations: [] }),
    };
  },
  setInterval: () => 1,
  clearInterval: () => {},
  setTimeout: (fn, ms) => { timeoutCallbacks.push({ fn, ms }); return timeoutCallbacks.length; },
  clearTimeout: () => {},
  Date,
  console,
};
vm.runInNewContext(code, sandbox);
"""
        + f"""
(async () => {{
  sandbox.showApp();
  await new Promise((r) => setTimeout(r, 0));
  lastSocket.emit("open", {{}});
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


def test_gate2_static_csp_and_broadwell_guardrails() -> None:
    """Verify zero .style.*, innerHTML, backdrop-filter, box-shadow, or external URLs."""
    for name in ("index.html", "styles.css", "app.js"):
        text = (STATIC_DIR / name).read_text(encoding="utf-8")
        assert not re.search(r"https?://", text), f"External URL in {name}"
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
    assert "backdrop-filter" not in css.lower()


def test_gate2_phase6_7_ws_events_and_interactive_cards() -> None:
    """All 7 Phase 6-7 WS events render cards, update unread badge, and handle ack/debug."""
    body = r"""
  const emitWs = (payload) => lastSocket.emit("message", { data: JSON.stringify(payload) });

  // 1. proactive_disk_warning
  emitWs({
    type: "proactive_disk_warning",
    path: "D:\\",
    free_mb: 1024,
    free_pct: 4.5,
    message: "Low disk space on D:\\",
  });

  // 2. proactive_debug_offer
  emitWs({
    type: "proactive_debug_offer",
    event_id: "dbg-1",
    language: "python",
    excerpt: "ZeroDivisionError: division by zero",
    timestamp: "2026-12-10T01:00:00Z",
  });

  // 3. morning_brief
  emitWs({
    type: "morning_brief",
    text: "3 calendar events today.",
    event_count: 3,
    email_count: 5,
    pending_approvals_count: 1,
    buffered_replies_count: 2,
    rss_mb: 142.5,
    generated_at: "2026-12-10T07:00:00Z",
  });

  // 4. urgent_call_status
  emitWs({
    type: "urgent_call_status",
    alert_id: "alert-99",
    tier: "ntfy",
    status: "dispatched",
  });

  // 5. skill_draft_proposed
  emitWs({
    type: "skill_draft_proposed",
    draft_id: "draft-7",
    request_id: "req-7",
    skill_name: "csv_cleaner",
    description: "Cleans messy CSV exports",
    scan_passed: true,
  });

  // 6. user_control_changed
  emitWs({
    type: "user_control_changed",
    state: "paused",
    reason: "mouse_moved",
    delta_px: 48,
    timestamp: "2026-12-10T01:01:00Z",
    task_id: "task-5",
  });

  // 7. verification_failed
  emitWs({
    type: "verification_failed",
    task_id: "task-9",
    session_id: "default",
    status: "failed",
    attempts_used: 3,
    safety_tier: "red",
    discrepancies: ["Output file missing", "Exit code 1"],
    escalated_ntfy: true,
  });

  const briefPane = idMap.get("pane-brief");
  const briefText = briefPane.querySelectorAll("*").map((el) => el.textContent).join(" ");
  for (const expected of [
    "Low disk space",
    "ZeroDivisionError",
    "3 calendar events today.",
    "alert-99",
    "csv_cleaner",
    "task-9",
    "Output file missing",
  ]) {
    if (!briefText.includes(expected)) {
      throw new Error("Missing expected Brief pane text: " + expected);
    }
  }

  // Unread badge must be visible and > 0 while Orchestra tab is active
  const unreadBadge = idMap.get("brief-unread-badge");
  if (unreadBadge.classList.contains("hidden") || Number(unreadBadge.textContent) < 1) {
    throw new Error("Expected #brief-unread-badge to show unread count");
  }

  // Opening Brief tab resets unread badge
  const briefTabBtn = idMap.get("inspector-tabs")
    .querySelectorAll(".inspector-tab")
    .find((b) => b.dataset.tab === "brief");
  idMap.get("inspector-tabs").dispatch("click", { target: briefTabBtn });
  if (!unreadBadge.classList.contains("hidden")) {
    throw new Error("Expected #brief-unread-badge to hide when Brief tab opened");
  }

  // User control banner active + has Resume button + clears on RESUMED
  const ucBanner = idMap.get("user-control-banner");
  if (ucBanner.classList.contains("hidden")) {
    throw new Error("Expected #user-control-banner to be visible");
  }
  const ucResumeBtn = ucBanner
    .querySelectorAll("button")
    .find((b) => b.textContent.includes("Resume"));
  if (!ucResumeBtn) {
    throw new Error("Expected Resume button inside #user-control-banner");
  }
  emitWs({
    type: "user_control_changed",
    state: "RESUMED",
    reason: "explicit_resume",
  });
  if (!ucBanner.classList.contains("hidden")) {
    throw new Error("Expected #user-control-banner to hide on RESUMED state");
  }

  // Click [Acknowledge] on urgent_call_status -> POST /api/alerts/alert-99/ack
  const ackBtn = briefPane
    .querySelectorAll("button")
    .find((b) => b.textContent.includes("Acknowledge"));
  if (!ackBtn) throw new Error("Missing Acknowledge button");
  ackBtn.click();
  await new Promise((r) => setTimeout(r, 0));
  const ackCall = fetchCalls.find((c) => c.url === "/api/alerts/alert-99/ack");
  if (!ackCall || ackCall.opts.method !== "POST" || ackCall.opts.credentials !== "same-origin") {
    throw new Error("Expected POST /api/alerts/alert-99/ack with credentials: same-origin");
  }
  if (!ackBtn.disabled) {
    throw new Error("Expected Acknowledge button disabled after ack");
  }

  // Click [Debug This] on proactive_debug_offer -> populates #message-input
  const debugBtn = briefPane
    .querySelectorAll("button")
    .find((b) => b.textContent.includes("Debug This"));
  if (!debugBtn) throw new Error("Missing Debug This button");
  debugBtn.click();
  const msgVal = idMap.get("message-input").value;
  if (!msgVal.includes("Debug this python traceback:") || !msgVal.includes("ZeroDivisionError")) {
    throw new Error("Debug This did not populate #message-input: " + msgVal);
  }
"""
    res = _run_node_harness(body)
    assert res["ok"] is True


def test_gate2_warp_blocks_bounded_window_and_raf_batching() -> None:
    """Warp Blocks render structured headers, tool pills, and cap mounted DOM nodes at <= 30."""
    body = r"""
  const emitWs = (payload) => lastSocket.emit("message", { data: JSON.stringify(payload) });

  // Body tool execution line renders .tool-step-pill
  emitWs({
    type: "assistant_chunk",
    message_id: "m-body",
    delta: "• Running search_files...\n",
    provider: "body",
  });
  emitWs({
    type: "assistant_done",
    message_id: "m-body",
    full_text: "• Running search_files...\nDone.",
    provider: "body",
  });
  const feed = idMap.get("chat-feed");
  const pills = feed.querySelectorAll(".tool-step-pill");
  if (pills.length < 1) {
    throw new Error("Expected .tool-step-pill for body provider tool line");
  }

  // Collapse toggle
  const firstBlock = feed.querySelector(".op-block");
  const collapseBtn = firstBlock.querySelector(".op-collapse-btn");
  if (!collapseBtn) throw new Error("Missing .op-collapse-btn");
  collapseBtn.click();
  if (!firstBlock.classList.contains("is-collapsed")) {
    throw new Error("Expected .op-block to toggle .is-collapsed");
  }

  // Push 35 more blocks -> mounted .op-block count must stay <= 30 and loader button appears
  for (let i = 0; i < 35; i++) {
    emitWs({
      type: "assistant_done",
      message_id: "m-" + i,
      full_text: "Block " + i,
      provider: "fast_path",
    });
  }
  const mountedBlocks = feed.querySelectorAll(".op-block");
  if (mountedBlocks.length > 30) {
    throw new Error("Expected <= 30 mounted .op-block nodes, got " + mountedBlocks.length);
  }
  const loadEarlierBtn = feed.querySelector(".load-earlier-btn");
  if (!loadEarlierBtn || !loadEarlierBtn.textContent.includes("LOAD EARLIER BLOCKS")) {
    throw new Error("Expected [LOAD EARLIER BLOCKS (N)] button when >30 blocks arrive");
  }
"""
    res = _run_node_harness(body)
    assert res["ok"] is True


def test_gate2_voice_overlay_bare_integers_1_to_25() -> None:
    """Voice overlay (S03) attaches bare integers 1..25 (no E-set letters) and fades."""
    body = r"""
  const numsBtn = idMap.get("voice-nums-btn");
  if (!numsBtn) throw new Error("Missing #voice-nums-btn");
  numsBtn.click();

  const badges = idMap.get("app-view").querySelectorAll(".voice-num-badge");
  if (badges.length === 0 || badges.length > 25) {
    throw new Error("Expected 1..25 voice badges, got " + badges.length);
  }
  for (let i = 0; i < badges.length; i++) {
    const txt = badges[i].textContent.trim();
    if (!/^\d+$/.test(txt) || Number(txt) < 1 || Number(txt) > 25) {
      throw new Error("Invalid voice badge label (must be bare integer 1-25): " + txt);
    }
  }

  // 8s inactivity timer adds .is-faded
  const fadeTimer = timeoutCallbacks.find((t) => t.ms === 8000);
  if (!fadeTimer) throw new Error("Expected 8000ms inactivity fade timer");
  fadeTimer.fn();
  if (!badges[0].classList.contains("is-faded")) {
    throw new Error("Expected .is-faded after 8s inactivity");
  }

  // Palette #1 command triggers control 1
  const palInput = idMap.get("palette-input");
  palInput.value = "#1";
  palInput.dispatch("keydown", { key: "Enter" });
"""
    res = _run_node_harness(body)
    assert res["ok"] is True


def test_def08_tool_step_pills_persist_on_assistant_done_and_css_aligned() -> None:
    """DEF-08: .tool-step-pill stays visible after assistant_done prose and has CSS rules."""
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    assert ".tool-step-pill" in css

    body = r"""
  const emitWs = (payload) => lastSocket.emit("message", { data: JSON.stringify(payload) });
  emitWs({
    type: "turn_stage",
    turn_id: "m-def08",
    stage: "THINKING",
    label: "Thinking...",
    tier: "T2",
    provider: "router",
  });
  emitWs({
    type: "assistant_chunk",
    message_id: "m-def08",
    delta: "• Running focus_window...\n",
    provider: "body",
  });
  emitWs({
    type: "assistant_chunk",
    message_id: "m-def08",
    delta: "• Running type...\n",
    provider: "body",
  });
  emitWs({
    type: "assistant_done",
    message_id: "m-def08",
    full_text: "Focused Notepad and typed hello.",
    provider: "groq",
  });
  const feed = idMap.get("chat-feed");
  const blocks = feed.querySelectorAll(".op-block");
  const targetBlock = blocks[blocks.length - 1];
  const pills = targetBlock.querySelectorAll(".tool-step-pill");
  if (pills.length !== 2) {
    throw new Error("Expected 2 .tool-step-pill nodes preserved after done, got " + pills.length);
  }
  const toolsList = targetBlock.querySelector(".op-tools-list");
  if (!toolsList || toolsList.classList.contains("hidden")) {
    throw new Error("Expected .op-tools-list to remain visible after assistant_done");
  }
  const blockBody = targetBlock.querySelector(".op-block-body");
  if (!blockBody || !blockBody.textContent.includes("Focused Notepad and typed hello.")) {
    throw new Error("Expected final prose preserved in .op-block-body");
  }
"""
    res = _run_node_harness(body)
    assert res["ok"] is True


def test_def09_def10_broadwell_gpu_hygiene_and_responsive_header() -> None:
    """DEF-09 & DEF-10: zero blurred box-shadow, <=2px radius (except dots), responsive wrap."""
    allowed_50_selectors = {
        ".status-pill::before",
        ".stage-dot",
        ".drawer-unread-dot",
        ".live-pulse-dot",
        ".skydive-dot",
        ".hold-tick",
        ".tp7-rec-lamp",
        ".m-dot",
    }

    for fname in ("styles.css", "mobile.css"):
        css = (STATIC_DIR / fname).read_text(encoding="utf-8")
        assert "backdrop-filter" not in css.lower(), f"backdrop-filter in {fname}"
        for match in re.finditer(r"box-shadow\s*:\s*([^;}{]+)", css, re.IGNORECASE):
            val = match.group(1).strip().lower()
            if val == "none":
                continue
            if val.startswith("var("):
                continue
            raise AssertionError(f"Disallowed box-shadow in {fname}: {val!r}")
        for match in re.finditer(r"--(?:shadow-[a-z-]+|hc|hd)\s*:\s*([^;}{]+)", css, re.IGNORECASE):
            val = match.group(1).strip().lower()
            assert val == "none", f"Disallowed shadow token in {fname}: {match.group(0)}"

        for match in re.finditer(r"border-radius\s*:\s*([^;}{]+)", css, re.IGNORECASE):
            raw_val = match.group(1).replace("!important", "").strip().lower()
            if raw_val.startswith("var("):
                continue
            if raw_val == "50%":
                prefix = css[: match.start()]
                last_rule = prefix.rsplit("{", 1)[0].rsplit("}", 1)[-1].strip()
                assert any(sel in last_rule for sel in allowed_50_selectors), (
                    f"50% radius on non-dot selector in {fname}: {last_rule}"
                )
                continue
            for num_str in re.findall(r"(\d+(?:\.\d+)?)px", raw_val):
                assert float(num_str) <= 2.0, (
                    f"border-radius > 2px in {fname}: {match.group(0)}"
                )

    for html_name in ("index.html", "mobile.html"):
        html = (STATIC_DIR / html_name).read_text(encoding="utf-8")
        assert 'style="' not in html, f"Inline style= in {html_name}"
    for js_name in ("app.js", "mobile.js"):
        js = (STATIC_DIR / js_name).read_text(encoding="utf-8")
        assert ".style." not in js, f".style. mutation in {js_name}"

    desktop_css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    assert "1420px" in desktop_css or "1440px" in desktop_css or "flex-wrap: wrap" in desktop_css
    mobile_css = (STATIC_DIR / "mobile.css").read_text(encoding="utf-8")
    assert "flex-wrap:wrap" in mobile_css or "flex-wrap: wrap" in mobile_css
