"""Phase 6A TDD tests: Undo, Focus Guard, Screen-Region Actions, and App Trust UI."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "src" / "sushi" / "server" / "static"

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

IMMUTABLE_APPS = ("KeePass.exe", "Bitwarden.exe", "1Password.exe", "KeePassXC.exe")


def test_phase6a_ui_dom_ids_csp_and_plain_english_labels() -> None:
    """Verify Phase 6A DOM IDs, chips, trust levels, legacy IDs, and STRICT_LOCAL_CSP."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")

    for legacy_id in LEGACY_15_IDS:
        assert f'id="{legacy_id}"' in html, f"Missing legacy DOM id #{legacy_id}"

    for required_id in (
        "bar-undo-btn",
        "bar-undo-status",
        "bar-focus-btn",
        "bar-focus-label",
        "bar-region-btn",
        "region-action-panel",
        "region-chips-bar",
        "region-capture-btn",
        "region-prompt-input",
        "region-lang-input",
        "region-status-line",
        "region-result-box",
        "app-trust-settings",
        "trust-rule-form",
        "trust-process-input",
        "trust-title-input",
        "trust-level-select",
        "trust-rules-list",
        "trust-immutable-list",
    ):
        assert f'id="{required_id}"' in html, f"Missing Phase 6A DOM id #{required_id}"

    # 5 Screen-Region chips
    region_start = html.index('id="region-action-panel"')
    region_slice = html[region_start : region_start + 3500]
    for chip_label in ("Explain", "Summarize", "Translate", "Click / Act", "Ask"):
        assert chip_label in region_slice, f"Missing chip label '{chip_label}'"

    # Plain-English trust levels & immutable password manager badges
    trust_start = html.index('id="app-trust-settings"')
    trust_slice = html[trust_start : trust_start + 4500]
    for level_label in ("Never Capture", "Never Act", "Always Ask", "Normal"):
        assert level_label in trust_slice, f"Missing trust level label '{level_label}'"
    for app_name in IMMUTABLE_APPS:
        assert app_name in trust_slice, f"Missing immutable app badge '{app_name}'"

    # API endpoint wiring in app.js
    for endpoint in (
        "/api/undo",
        "/api/focus-guard",
        "/api/region/chips",
        "/api/region/capture",
        "/api/region/action",
        "/api/trust-rules",
    ):
        assert endpoint in js, f"Missing endpoint '{endpoint}' in app.js"

    # STRICT_LOCAL_CSP compliance across HTML, JS, CSS
    assert 'style="' not in html
    assert "<style" not in html.lower()
    assert not re.search(r"<script(?![^>]*\bsrc=)", html, re.IGNORECASE)
    for forbidden in (
        ".style.",
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
    ):
        assert forbidden not in js, f"CSP violation '{forbidden}' found in app.js"
    for asset_name, text in (("index.html", html), ("app.js", js), ("styles.css", css)):
        assert not re.search(r"https?://", text), f"External URL in {asset_name}"
    assert "#000000" not in html.lower()
    assert "#000000" not in css.lower()

    # CSS rules for new Phase 6A surfaces
    assert ".region-action-panel" in css
    assert ".region-chip-btn" in css
    assert ".app-trust-settings" in css
    assert ".trust-rule-row" in css


def test_phase6a_ui_runtime_undo_focus_region_and_trust_node_dom() -> None:
    """Node DOM verifies Undo, Focus Guard, Screen-Region actions, and App Trust Rules."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("Node binary required to verify static/app.js runtime behavior")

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
  if (id === "app-view") el.classList.add("is-compact", "hidden");
  if (id === "region-action-panel" || id === "bar-undo-status" || id === "trust-rule-error") {
    el.classList.add("hidden");
  }
  bodyEl.appendChild(el);
  idMap.set(id, el);
}

const fetchCalls = [];
let focusQuiet = false;
let trustRules = [
  {
    rule_id: "builtin:1password",
    process_name: "1Password.exe",
    title_pattern: "",
    trust_level: "never_capture",
    locked: true,
  },
];

const sandbox = {
  document: {
    hidden: false,
    activeElement: null,
    documentElement: rootDoc,
    body: { contains: () => true },
    getElementById: (id) => idMap.get(id) || null,
    createElement: (tag) => new MockElement(tag),
    querySelectorAll: (sel) => rootDoc.querySelectorAll(sel),
    addEventListener: (ev, fn) => rootDoc.addEventListener(ev, fn),
  },
  window: { devicePixelRatio: 1.5, addEventListener: () => {} },
  navigator: { onLine: true },
  location: { protocol: "http:", host: "127.0.0.1:8090" },
  WebSocket: class { constructor() {} addEventListener() {} close() {} },
  fetch: async (url, opts = {}) => {
    const method = (opts.method || "GET").toUpperCase();
    const body = opts.body ? JSON.parse(opts.body) : null;
    fetchCalls.push({ url, method, body });
    if (url === "/api/undo" && method === "POST") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          action_type: "send_win32_text",
          message: "Undid typed text.",
        }),
      };
    }
    if (url === "/api/focus-guard" && method === "GET") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          is_quiet: focusQuiet,
          reason: focusQuiet ? "manual" : null,
          manual_override: focusQuiet,
          queued_count: 2,
        }),
      };
    }
    if (url === "/api/focus-guard" && method === "POST") {
      focusQuiet = !focusQuiet;
      return {
        ok: true,
        status: 200,
        json: async () => ({
          is_quiet: focusQuiet,
          reason: focusQuiet ? "manual" : null,
          manual_override: focusQuiet,
          queued_count: 2,
        }),
      };
    }
    if (url === "/api/region/chips") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          chips: [
            {
              action_id: "explain",
              label: "Explain",
              prompt: "Explain",
              requires_input: false,
              requires_safety_gate: false,
            },
            {
              action_id: "summarize",
              label: "Summarize",
              prompt: "Summarize",
              requires_input: false,
              requires_safety_gate: false,
            },
            {
              action_id: "translate",
              label: "Translate",
              prompt: "Translate",
              requires_input: false,
              requires_safety_gate: false,
            },
            {
              action_id: "click_act",
              label: "Click / Act",
              prompt: "Act",
              requires_input: false,
              requires_safety_gate: true,
            },
            {
              action_id: "ask",
              label: "Ask",
              prompt: "",
              requires_input: true,
              requires_safety_gate: false,
            },
          ],
        }),
      };
    }
    if (url === "/api/region/capture" && method === "POST") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          region_id: "reg-1",
          descriptor: { bbox: [0, 0, 300, 200], chips: [] },
        }),
      };
    }
    if (url === "/api/region/action" && method === "POST") {
      return {
        ok: true,
        status: 200,
        json: async () => ({ ok: true, action: body.action_id, text: "Region summary output." }),
      };
    }
    if (url === "/api/trust-rules" && method === "GET") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          rules: trustRules,
          immutable_apps: ["KeePass.exe", "Bitwarden.exe", "1Password.exe", "KeePassXC.exe"],
        }),
      };
    }
    if (url === "/api/trust-rules" && method === "POST") {
      const rule = {
        rule_id: "user-1",
        process_name: body.process_name || "",
        title_pattern: body.title_pattern || "",
        trust_level: body.trust_level || "normal",
        locked: false,
      };
      trustRules.push(rule);
      return { ok: true, status: 200, json: async () => ({ rule }) };
    }
    if (url === "/api/trust-rules/user-1" && method === "DELETE") {
      trustRules = trustRules.filter((r) => r.rule_id !== "user-1");
      return { ok: true, status: 200, json: async () => ({ deleted: true }) };
    }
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
  Date, Math, performance: { now: () => Date.now() }, console,
};
vm.runInNewContext('"use strict";\n' + code, sandbox);

const flush = async () => {
  for (let i = 0; i < 6; i++) {
    await new Promise((r) => setTimeout(r, 0));
  }
};

(async () => {
  sandbox.showApp();
  await flush();

  // 1. Undo via button + Ctrl+Shift+Z
  idMap.get("bar-undo-btn").click();
  await flush();
  if (!idMap.get("bar-undo-status").textContent.includes("Undid")) {
    throw new Error("Expected #bar-undo-status to display undo result");
  }
  rootDoc.dispatch("keydown", {
    ctrlKey: true,
    shiftKey: true,
    key: "Z",
    preventDefault: () => {},
  });
  await flush();
  const undoPosts = fetchCalls.filter((c) => c.url === "/api/undo" && c.method === "POST");
  if (undoPosts.length < 2) {
    throw new Error("Expected both button and Ctrl+Shift+Z to POST /api/undo");
  }

  // 2. Focus Guard toggle
  idMap.get("bar-focus-btn").click();
  await flush();
  if (idMap.get("bar-focus-btn").getAttribute("aria-pressed") !== "true") {
    throw new Error("Expected #bar-focus-btn aria-pressed='true' after toggle");
  }

  // 3. Screen-Region open via Ctrl+Alt+C + capture + chip action
  rootDoc.dispatch("keydown", { ctrlKey: true, altKey: true, key: "c", preventDefault: () => {} });
  await flush();
  const regionPanel = idMap.get("region-action-panel");
  if (regionPanel.classList.contains("hidden")) {
    throw new Error("Expected Ctrl+Alt+C to open #region-action-panel");
  }
  const explainBtn = idMap.get("region-chips-bar").querySelector('[data-region-action="explain"]');
  if (!explainBtn) throw new Error("Expected Explain chip button inside #region-chips-bar");
  explainBtn.click();
  await flush();
  if (!idMap.get("region-result-box").textContent.includes("Region summary output")) {
    throw new Error("Expected #region-result-box to render action result");
  }

  // 4. App Trust settings hydrate, create, and delete
  idMap.get("trust-process-input").value = "notepad.exe";
  idMap.get("trust-level-select").value = "always_ask";
  idMap.get("trust-rule-form").dispatch("submit", { preventDefault: () => {} });
  await flush();
  if (!fetchCalls.some((c) => c.url === "/api/trust-rules" && c.method === "POST")) {
    throw new Error("Expected #trust-rule-form submit to POST /api/trust-rules");
  }
  const delBtn = idMap.get("trust-rules-list").querySelector('[data-delete-rule-id="user-1"]');
  if (!delBtn) throw new Error("Expected delete button for user-1 trust rule");
  delBtn.click();
  await flush();
  if (!fetchCalls.some((c) => c.url === "/api/trust-rules/user-1" && c.method === "DELETE")) {
    throw new Error("Expected DELETE /api/trust-rules/user-1");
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
    assert proc.returncode == 0, f"Phase 6A Node DOM test failed:\n{proc.stdout}\n{proc.stderr}"
    assert json.loads(proc.stdout.strip())["ok"] is True
