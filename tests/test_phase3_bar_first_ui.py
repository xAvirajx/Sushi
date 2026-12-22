"""Phase 3 TDD tests: Quiet bar-first Liquid Glass UI for desktop, mobile, and sidepanel."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "src" / "sushi" / "server" / "static"
EXT_DIR = REPO_ROOT / "extensions" / "sushi-sidepanel"

LEGACY_15_IDS = (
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
)


def test_desktop_bar_first_structure_plain_copy_and_settings_controls() -> None:
    """Desktop default view is a quiet compact bar; switchers in expanded bar; tabs behind More."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")

    # 1. All 15 legacy PWA DOM IDs preserved
    for legacy_id in LEGACY_15_IDS:
        assert f'id="{legacy_id}"' in html, f"Missing legacy DOM id #{legacy_id}"

    # 2. Compact bar shell & expanded bar controls exist
    for bar_id in (
        "compact-bar-shell",
        "bar-expand-region",
        "expanded-bar-controls",
        "bar-expand-btn",
        "bar-collapse-btn",
        "workspace-drawer-btn",
        "workspace-drawer",
    ):
        assert f'id="{bar_id}"' in html, f"Missing Phase 3 bar id #{bar_id}"

    # Default app-view starts compact
    assert re.search(
        r'<div[^>]*id="app-view"[^>]*class="[^"]*\bis-compact\b[^"]*"',
        html,
    ), "#app-view must default to is-compact class"

    # Private Mode and Execution Mode switchers live inside #expanded-bar-controls
    exp_start = html.index('id="expanded-bar-controls"')
    drawer_start = html.index('id="workspace-drawer"')
    expanded_slice = html[exp_start:drawer_start]
    assert 'id="private-mode-btn"' in expanded_slice
    assert 'id="exec-mode-switch"' in expanded_slice

    # 6 drawer tabs live inside #workspace-drawer behind the "More" button
    more_btn_match = re.search(
        r'<button[^>]*id="workspace-drawer-btn"[^>]*>.*?</button>',
        html,
        re.DOTALL,
    )
    assert more_btn_match is not None
    assert "More" in more_btn_match.group(0)
    drawer_slice = html[drawer_start:]
    assert 'id="inspector-tabs"' in drawer_slice
    for tab_name in ("orchestra", "voice", "brief", "memory", "ops", "system"):
        assert f'data-tab="{tab_name}"' in drawer_slice

    # Cursor speed + Liquid Glass theme controls surfaced inside Settings (#workspace-drawer)
    assert 'id="action-speed-select"' in drawer_slice
    assert 'id="theme-swatch-btn"' in drawer_slice
    assert 'id="theme-toggle-btn"' in drawer_slice
    assert 'id="reduce-transparency-toggle"' in drawer_slice
    assert "Cursor speed" in drawer_slice

    # Plain language on primary bar & setup (no raw internal jargon)
    bar_slice = html[html.index('id="compact-bar-shell"') : drawer_start]
    for jargon in ("Skydive", "Task Scheduler", "Credential Manager", "P-LOCK"):
        assert jargon not in bar_slice, f"Technical jargon '{jargon}' found on primary bar"

    setup_slice = html[html.index('id="setup-view"') : html.index('id="app-view"')]
    assert "Credential Manager" not in setup_slice
    assert "Task Scheduler" not in setup_slice

    # CSS compact bar styling & STRICT_LOCAL_CSP checks
    assert ".app-shell.is-compact" in css
    assert ".compact-bar-shell" in css
    assert 'style="' not in html
    assert "<style" not in html.lower()


def test_desktop_bar_auto_expand_and_collapse_node_dom() -> None:
    """Node DOM verifies compact default, auto-expand on reply/approval/escalation, and collapse."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("Node binary required to verify static/app.js bar-first state")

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
  return String(el.tagName || "").toLowerCase() === sel.toLowerCase();
}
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
  prepend(...els) { this.append(...els); }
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
  focus() {}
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
for (const id of HTML_IDS) {
  const tag = id.includes("form") ? "form" : id.includes("select") ? "select" : "div";
  const el = new MockElement(tag, id);
  if (id === "app-view") {
    el.classList.add("is-compact", "hidden");
    el.dataset.barState = "compact";
  }
  if (
    id === "bar-expand-region"
    || id === "expanded-bar-controls"
    || id === "live-lyrics-panel"
    || id === "hud-tile-grid"
  ) {
    el.classList.add("hidden");
  }
  bodyEl.appendChild(el);
  idMap.set(id, el);
}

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
  WebSocket: class { constructor() {} addEventListener() {} close() {} },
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
  Date, Math, performance: { now: () => Date.now() }, console,
};
vm.runInNewContext('"use strict";\n' + code, sandbox);

(async () => {
  const appView = idMap.get("app-view");
  sandbox.showApp();
  if (!appView.classList.contains("is-compact")) {
    throw new Error("Expected #app-view to stay compact on initial showApp()");
  }

  // 1. Expand button toggles expanded controls
  idMap.get("bar-expand-btn").click();
  if (appView.classList.contains("is-compact")) {
    throw new Error("Expected #bar-expand-btn click to expand bar");
  }
  idMap.get("bar-collapse-btn").click();
  if (!appView.classList.contains("is-compact")) {
    throw new Error("Expected #bar-collapse-btn click to collapse empty bar");
  }

  // 2. Reply auto-expands bar; Clear chat collapses it back
  sandbox.appendMessage("assistant", "Hello there");
  if (appView.classList.contains("is-compact")) {
    throw new Error("Expected appendMessage to auto-expand bar");
  }
  idMap.get("rhino-clear-btn").click();
  if (!appView.classList.contains("is-compact")) {
    throw new Error("Expected Clear chat to collapse bar when idle");
  }

  // 3. Approval card auto-expands bar
  sandbox.renderApprovalCard({
    request_id: "r1", tier: "red", action: "delete_file", summary: "Delete file",
    details: {}, expires_at: new Date(Date.now() + 60000).toISOString()
  });
  if (appView.classList.contains("is-compact")) {
    throw new Error("Expected renderApprovalCard to auto-expand bar");
  }

  // Clear approvals tray and collapse, then test escalation auto-expand
  idMap.get("approvals-tray").textContent = "";
  idMap.get("bar-collapse-btn").click();
  sandbox.renderEscalationCard({
    ticket_id: "t1", reason: "Check failed", attempt: 3, tier_level: 1, confidence: 0.5,
    unmet_criteria: [], weakest_assumptions: [],
    expires_at: new Date(Date.now() + 60000).toISOString(),
  });
  if (appView.classList.contains("is-compact")) {
    throw new Error("Expected renderEscalationCard to auto-expand bar");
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
    assert proc.returncode == 0, f"Bar-first Node DOM test failed:\n{proc.stdout}\n{proc.stderr}"
    assert json.loads(proc.stdout.strip())["ok"] is True


def test_mobile_and_sidepanel_bar_first_alignment() -> None:
    """/m mobile and MV3 sidepanel align to the quiet bar-first layout with hidden More controls."""
    mob_html = (STATIC_DIR / "mobile.html").read_text(encoding="utf-8")
    mob_css = (STATIC_DIR / "mobile.css").read_text(encoding="utf-8")
    mob_js = (STATIC_DIR / "mobile.js").read_text(encoding="utf-8")

    # Mobile quiet bar-first hooks
    assert 'id="m-app-view" class="m-shell is-compact hidden"' in mob_html
    assert 'id="m-more-btn"' in mob_html
    assert 'id="m-more-panel"' in mob_html
    more_idx = mob_html.index('id="m-more-panel"')
    dock_idx = mob_html.index('id="m-dock"')
    mob_more_slice = mob_html[more_idx:dock_idx]
    assert 'id="m-priv-btn"' in mob_more_slice
    assert 'id="m-exec-modes"' in mob_more_slice
    assert ".m-shell.is-compact" in mob_css
    assert "is-compact" in mob_js

    # Budget < 25 KB
    mob_bytes = (
        len(mob_html.encode("utf-8"))
        + len(mob_css.encode("utf-8"))
        + len(mob_js.encode("utf-8"))
    )
    assert mob_bytes < 25 * 1024

    # Sidepanel quiet bar-first hooks
    sp_html = (EXT_DIR / "sidepanel.html").read_text(encoding="utf-8")
    sp_css = (EXT_DIR / "sidepanel.css").read_text(encoding="utf-8")
    sp_js = (EXT_DIR / "sidepanel.js").read_text(encoding="utf-8")

    assert 'id="panel-main" class="sp-main is-compact hidden"' in sp_html
    assert 'id="sp-more-btn"' in sp_html
    assert 'id="sp-controls-drawer"' in sp_html
    sp_drawer_idx = sp_html.index('id="sp-controls-drawer"')
    sp_feed_idx = sp_html.index('id="chat-feed"')
    sp_drawer_slice = sp_html[sp_drawer_idx:sp_feed_idx]
    assert 'id="tier-green"' in sp_drawer_slice
    assert 'id="attach-tab-btn"' in sp_drawer_slice
    assert ".sp-main.is-compact" in sp_css
    assert "is-compact" in sp_js
