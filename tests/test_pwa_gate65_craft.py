"""Gate 6.5 TDD tests: Blueprint aesthetic, tactile hardware craft, and micro-components."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "src" / "sushi" / "server" / "static"
SIDEPANEL_CSS = REPO_ROOT / "extensions" / "sushi-sidepanel" / "sidepanel.css"


def test_gate65_slice1_glass_cockpit_keycaps_segmented_meters_and_sidepanel_sync() -> None:
    """Slice 1: Glass Cockpit telemetry strip, keycaps, segmented meters, and sidepanel craft."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    sp_css = SIDEPANEL_CSS.read_text(encoding="utf-8")

    for required_id in (
        "cockpit-mission-clock",
        "pyramid-step-bar",
        "tp7-rec-lamp",
        "tp7-mode-badge",
        "cockpit-rss-datum",
        "cockpit-link-datum",
        "active-stage-pill",
        "telemetry-meter-pill",
        "voice-mode-switch",
        "circle-search-btn",
        "workspace-drawer-btn",
    ):
        assert f'id="{required_id}"' in html, f"Missing DOM id #{required_id}"

    assert ".cockpit-telemetry-grid" in css
    assert ".pyramid-step" in css
    assert ".tp7-rec-lamp" in css
    assert "appearance: none" in css
    assert "prefers-reduced-motion" in css

    assert "border-bottom-width: 3px" in sp_css
    assert "transform: translateY(1px)" in sp_css
    assert "repeating-linear-gradient" in sp_css

    for asset_name, text in (
        ("index.html", html),
        ("styles.css", css),
        ("sidepanel.css", sp_css),
    ):
        assert not re.search(r"https?://", text), f"External URL in {asset_name}"
        assert "#000000" not in text.lower(), f"#000000 in {asset_name}"
        assert "webgl" not in text.lower(), f"webgl in {asset_name}"
    assert "backdrop-filter" in css.lower()
    assert "backdrop-filter" not in sp_css.lower(), "backdrop-filter in sidepanel.css"
    assert not re.search(r"box-shadow\s*:\s*(?!none\b)", sp_css, re.IGNORECASE)


def test_gate65_slice2_static_blueprint_microcomponents_html_css() -> None:
    """Slice 2 static checks: Rhino P-LOCK bar, S12 sparkline, Peek overlay, Raycast footer, HUD."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")

    for required_id in (
        "composer-lock-rail",
        "p-lock-verify",
        "p-lock-critical",
        "p-lock-dryrun",
        "rhino-clear-btn",
        "watchdog-rss-canvas",
        "flag-clap",
        "flag-vad",
        "flag-hinglish",
        "flag-ws-bin",
        "peek-overlay",
        "peek-meta",
        "peek-body",
        "peek-close-btn",
        "hud-tile-grid",
        "stream-conductor-state",
    ):
        assert f'id="{required_id}"' in html, f"Missing Slice 2 DOM id #{required_id}"

    for footer_tok in ("RUN", "SWITCH", "ABORT"):
        assert footer_tok in html, f"Missing Raycast action footer token {footer_tok}"

    assert ".composer-dock" in css
    assert ".p-lock-chip" in css
    assert ".hud-tile-grid" in css
    assert ".peek-backdrop" in css
    assert ".palette-keycap" in css


def test_gate65_slice2_runtime_microcomponents_node_dom() -> None:
    """Slice 2 Node DOM: Houdini, Tektronix 10x8, Rhino P-LOCK, Conductor, Peek, Palette, HUD."""
    node_bin = shutil.which("node")
    assert node_bin is not None, "Node binary required to verify static/app.js runtime behavior"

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
function matchesSelector(el, sel) {
  if (!el || !sel) return false;
  if (sel === "*") return true;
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
    this.width = id === "watchdog-rss-canvas" ? 120 : 400;
    this.height = id === "watchdog-rss-canvas" ? 20 : 120;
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
  focus() { this.focused = (this.focused || 0) + 1; activeEl = this; }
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
  getContext(kind) {
    if (kind !== "2d") return null;
    const ops = (canvasOps[this.id] ||= { texts: [], strokes: [], fills: [] });
    return {
      fillStyle: "",
      strokeStyle: "",
      lineWidth: 1,
      font: "",
      clearRect: () => {},
      fillRect: (...a) => ops.fills.push(a),
      strokeRect: () => {},
      beginPath: () => {},
      moveTo: () => {},
      lineTo: () => {},
      stroke: function() { ops.strokes.push(this.strokeStyle); },
      fillText: (t) => ops.texts.push(String(t)),
      setLineDash: () => {},
      save: () => {},
      restore: () => {},
    };
  }
}

const canvasOps = {};
const rootDoc = new MockElement("html");
rootDoc.dataset = { theme: "dark", register: "desk" };
const bodyEl = new MockElement("body");
rootDoc.appendChild(bodyEl);
let activeEl = bodyEl;

const OUTSIDE_APP_VIEW = new Set([
  "offline-banner", "login-view", "login-form", "secret-input", "login-btn",
  "login-error", "command-palette", "palette-input", "palette-list", "palette-footer",
  "peek-overlay", "peek-meta", "peek-body", "peek-close-btn"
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
    : id.includes("btn") || id.startsWith("p-lock-") ? "button"
    : id.includes("canvas") ? "canvas"
    : "div";
  const el = new MockElement(tag, id);
  if (id.includes("banner") || id.includes("unread-badge")
      || id === "command-palette" || id === "peek-overlay" || id === "hud-tile-grid"
      || id === "memory-propose-form" || id === "roster-conflict-banner"
      || id === "pane-voice" || id === "pane-brief" || id === "pane-memory"
      || id === "pane-ops" || id === "pane-system"
      || id === "ops-section-inbox" || id === "ops-section-cron") {
    el.classList.add("hidden");
  }
  if (OUTSIDE_APP_VIEW.has(id)) bodyEl.appendChild(el);
  else appViewPre.appendChild(el);
  idMap.set(id, el);
}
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
  send(data) { this.sent.push(JSON.parse(data)); }
  close() { this.readyState = 3; }
  emit(ev, arg) { for (const fn of this.listeners[ev] || []) fn(arg); }
}

const sandbox = {
  document: {
    hidden: false,
    documentElement: rootDoc,
    get activeElement() { return activeEl; },
    body: { contains: () => true },
    getElementById: (id) => idMap.get(id) || null,
    createElement: (tag) => new MockElement(tag),
    querySelectorAll: (sel) => rootDoc.querySelectorAll(sel),
    addEventListener: (ev, fn) => rootDoc.addEventListener(ev, fn),
  },
  getComputedStyle: () => ({
    getPropertyValue: (prop) => {
      const dark = rootDoc.dataset.theme !== "light";
      if (prop === "--bg-deck") return dark ? "#1F1B17" : "#EBE4D7";
      if (prop === "--bg-canvas") return dark ? "#15120F" : "#F4EFE6";
      if (prop === "--ink-primary") return dark ? "#F0E9DD" : "#1D1915";
      if (prop === "--ink-meta") return dark ? "#C2B9AC" : "#574F45";
      if (prop === "--border-subtle") return "rgba(136,126,114,0.36)";
      if (prop === "--signal-caution") return dark ? "#EAB143" : "#7A4800";
      if (prop === "--signal-nominal") return dark ? "#7AC98E" : "#1D5935";
      if (prop === "--signal-focus") return dark ? "#8BC2EA" : "#1C4B73";
      return "";
    }
  }),
  window: { addEventListener: () => {} },
  navigator: { onLine: true },
  location: { protocol: "http:", host: "127.0.0.1:8090" },
  WebSocket: FakeWebSocket,
  fetch: async () => ({
    ok: true,
    status: 200,
    json: async () => ({ authenticated: false, approvals: [], escalations: [] }),
  }),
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
vm.runInNewContext('"use strict";\n' + code, sandbox);

(async () => {
  sandbox.showApp();
  await new Promise((r) => setTimeout(r, 0));
  const ws = socketsByUrl.get("ws://127.0.0.1:8090/ws");
  ws.emit("open", {});

  // 1. Clean Stage 8 message block without [B|L|C|R] wireframe rail
  const created = sandbox.appendMessage("assistant", "Tool execution ok", "Sushi (fast)");
  if (created.wrapper.querySelector(".houdini-flag-rail")) {
    throw new Error("Expected [B|L|C|R] .houdini-flag-rail removed in Stage 8");
  }

  // 2. Tektronix 10x8 oscilloscope calibrated labels (-55 dBFS TRIG) & polarity flip
  sandbox.drawVoiceRmsFrame(true);
  const voiceOps = canvasOps["voice-rms-canvas"];
  const hasDb = voiceOps && voiceOps.texts.some((t) => t.includes("-55"));
  const hasTrig = voiceOps && voiceOps.texts.some((t) => t.includes("TRIG"));
  if (!hasDb || !hasTrig) {
    throw new Error("Expected Tektronix dBFS and TRIG labels on #voice-rms-canvas");
  }
  const darkStrokes = [...voiceOps.strokes];
  rootDoc.dataset.theme = "light";
  sandbox.drawVoiceRmsFrame(true);
  if (!voiceOps.strokes.some((s) => s === "#1D1915")) {
    throw new Error("Expected #voice-rms-canvas trace polarity flip to #1D1915 in Light mode");
  }
  rootDoc.dataset.theme = "dark";

  // 3. Rhino / Elektron P-LOCK verify & critical toggles + auto-reset on send + S12 RAM sparkline
  idMap.get("p-lock-verify").click();
  idMap.get("p-lock-critical").click();
  if (!idMap.get("p-lock-verify").classList.contains("is-locked")) {
    throw new Error("Expected #p-lock-verify to highlight .is-locked");
  }
  idMap.get("message-input").value = "Run safety check";
  idMap.get("composer-form").dispatch("submit");
  const sentTurn = ws.sent.find((m) => m.type === "user_message" && m.text === "Run safety check");
  if (!sentTurn || sentTurn.verify !== true || sentTurn.critical !== true) {
    throw new Error("Expected user_message with verify:true and critical:true from P-LOCK");
  }
  if (
    idMap.get("p-lock-verify").classList.contains("is-locked") ||
    idMap.get("p-lock-critical").classList.contains("is-locked")
  ) {
    throw new Error("Expected P-LOCK flags to auto-reset after send");
  }
  sandbox.updateTelemetryStrip({
    rss_mb: 168.15,
    target_ram_mb: 1024,
    max_ram_mb: 1536,
    mode: "hybrid",
    asyncio_tasks: 7,
    queued_count: 1,
  });
  if (
    !idMap.get("telemetry-rss").textContent.includes("168") ||
    !idMap.get("telemetry-mode").textContent.includes("HYBRID")
  ) {
    throw new Error(
      "Expected telemetry strip to update RSS and MODE with ram limits, got: " +
      idMap.get("telemetry-rss").textContent +
      " / " +
      idMap.get("telemetry-mode").textContent
    );
  }
  if (!canvasOps["watchdog-rss-canvas"] || canvasOps["watchdog-rss-canvas"].strokes.length === 0) {
    throw new Error("Expected Watchdog RAM sparkline draw on updateTelemetryStrip");
  }

  // 4. Open MCT Time Conductor + buffered counter + Snap Live
  const feed = idMap.get("chat-feed");
  feed.scrollTop = 0;
  feed.scrollHeight = 500;
  feed.clientHeight = 100;
  feed.dispatch("scroll");
  sandbox.appendMessage("assistant", "Buffered turn", "Sushi (fast)");
  const condText = idMap.get("stream-conductor-state").textContent;
  if (!condText.includes("INSPECT PAUSED") || !condText.includes("+1 buffered")) {
    throw new Error("Expected Open MCT Time Conductor paused buffered state, got: " + condText);
  }
  idMap.get("stream-lock-badge").click();
  if (!idMap.get("stream-conductor-state").textContent.includes("LIVE STREAM")) {
    throw new Error("Expected Snap Live to restore LIVE STREAM state");
  }

  // 5. Linear Space Peek
  const peekBtn = created.wrapper.querySelector(".op-peek-btn");
  if (!peekBtn) throw new Error("Missing .op-peek-btn on Warp Block");
  peekBtn.click();
  const peekHidden = idMap.get("peek-overlay").classList.contains("hidden");
  const peekText = idMap.get("peek-body").textContent;
  if (peekHidden || !peekText.includes("Tool execution ok")) {
    throw new Error("Expected #peek-overlay to open with block content");
  }
  rootDoc.dispatch("keydown", { key: "Escape" });
  if (!idMap.get("peek-overlay").classList.contains("hidden")) {
    throw new Error("Expected Escape to close #peek-overlay");
  }

  // 6. Command Palette frozen groups ACTIONS | MISSIONS | MEMORY | SYSTEM + keycaps
  idMap.get("palette-open-btn").click();
  const groupLabels = idMap
    .get("palette-list")
    .querySelectorAll(".palette-group-label")
    .map((g) => g.textContent);
  const expectedGroups = ["ACTIONS", "MISSIONS", "MEMORY", "SYSTEM"];
  if (JSON.stringify(groupLabels) !== JSON.stringify(expectedGroups)) {
    throw new Error(
      "Expected frozen palette groups ACTIONS|MISSIONS|MEMORY|SYSTEM, got: " +
      JSON.stringify(groupLabels)
    );
  }
  if (idMap.get("palette-list").querySelectorAll(".palette-keycap").length === 0) {
    throw new Error("Expected boxed .palette-keycap elements in Command Palette");
  }
  const paletteTexts = idMap
    .get("palette-list")
    .querySelectorAll(".palette-item")
    .map((b) => b.textContent);
  for (const requiredCmd of [
    "Switch Mode: Quiet",
    "Switch Mode: Guide Me",
    "Switch Mode: Preview Only",
    "Switch Mode: Active Control",
    "Toggle Private Mode",
    "Emergency STOP",
    "Open Outbound Payload Log",
  ]) {
    if (!paletteTexts.some((t) => t.includes(requiredCmd))) {
      throw new Error("Missing DEF-16 Command Palette action: " + requiredCmd);
    }
  }

  // 7. Leica 12-tile Lean-Back HUD
  idMap.get("hud-toggle-btn").click();
  if (rootDoc.dataset.register !== "hud") throw new Error("Expected data-register='hud'");
  if (idMap.get("hud-tile-grid").classList.contains("hidden")) {
    throw new Error("Expected #hud-tile-grid visible in HUD mode");
  }
  const hudTiles = idMap.get("hud-tile-grid").querySelectorAll(".hud-tile");
  if (hudTiles.length === 0 || hudTiles.length > 12) {
    throw new Error("Expected 1..12 HUD tiles, got: " + hudTiles.length);
  }

  console.log(JSON.stringify({ ok: true }));
})().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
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
    assert proc.returncode == 0, f"Slice 2 Node DOM test failed:\n{proc.stdout}\n{proc.stderr}"
    assert json.loads(proc.stdout.strip())["ok"] is True
