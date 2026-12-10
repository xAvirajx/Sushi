"""Gate 6 TDD tests for Chrome/Edge MV3 Side-Panel Espresso/Warm-Bone alignment."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
EXT_DIR = REPO_ROOT / "extensions" / "sushi-sidepanel"
HTML_PATH = EXT_DIR / "sidepanel.html"
CSS_PATH = EXT_DIR / "sidepanel.css"
JS_PATH = EXT_DIR / "sidepanel.js"

PRESERVED_IDS = (
    "status-dot",
    "conn-badge",
    "live-btn",
    "lock-btn",
    "pair-view",
    "pair-form",
    "backend-url",
    "pair-code",
    "pair-submit",
    "pair-error",
    "panel-main",
    "tier-green",
    "tier-amber",
    "tier-red",
    "attach-tab-btn",
    "tab-context-status",
    "amber-countdown-tray",
    "approvals-tray",
    "chat-feed",
    "amber-actions",
    "amber-scroll-btn",
    "barge-in-btn",
    "chat-form",
    "chat-input",
    "send-btn",
)


def test_sidepanel_espresso_and_warm_bone_tokens_present() -> None:
    """sidepanel.css defines calibrated Espresso Dark and Warm Bone Light tokens."""
    css = CSS_PATH.read_text(encoding="utf-8")
    css_upper = css.upper()

    # Espresso Cockpit Dark tokens
    for hex_token in (
        "#15120F",
        "#1F1B17",
        "#2A251F",
        "#F0E9DD",
        "#DCD3C4",
        "#C2B9AC",
        "#887E72",
        "#FFA38C",
        "#EAB143",
        "#7AC98E",
        "#8BC2EA",
    ):
        assert hex_token in css_upper, f"Missing Espresso Dark token {hex_token}"

    # Warm Bone Light tokens
    assert '[data-theme="light"]' in css
    for hex_token in (
        "#F4EFE6",
        "#EBE4D7",
        "#DFD6C5",
        "#1D1915",
        "#38322B",
        "#574F45",
        "#766D61",
        "#9E2A16",
        "#7A4800",
        "#1D5935",
        "#1C4B73",
    ):
        assert hex_token in css_upper, f"Missing Warm Bone Light token {hex_token}"

    assert "--body-weight: 500" in css
    assert "IBM Plex Sans" in css
    assert "IBM Plex Mono" in css


def test_sidepanel_broadwell_and_csp_wall() -> None:
    """sidepanel.html and sidepanel.css obey Broadwell-U GPU and STRICT_LOCAL_CSP rules."""
    html = HTML_PATH.read_text(encoding="utf-8")
    css = CSS_PATH.read_text(encoding="utf-8")

    assert not re.search(r"<style\b", html, re.IGNORECASE)
    assert not re.search(r"""\bstyle\s*=\s*["']""", html, re.IGNORECASE)
    assert not re.search(r"<script\b(?![^>]*\bsrc\s*=)", html, re.IGNORECASE)

    assert "backdrop-filter" not in css.lower()
    assert "#000000" not in css.lower()
    assert not re.search(r"https?://", css, re.IGNORECASE)

    # Check border-radius values: only 0px, 2px (micro-tags), or 50% (status dot)
    for match in re.finditer(r"border-radius\s*:\s*([^;{}]+)", css, re.IGNORECASE):
        val = match.group(1).strip().lower()
        assert val in {"0", "0px", "2px", "50%"}, (
            f"Forbidden border-radius '{val}' in sidepanel.css"
        )

    # Zero blurred box-shadow
    assert not re.search(r"box-shadow\s*:\s*(?!none\b)", css, re.IGNORECASE)


def test_sidepanel_layout_grammar_and_preserved_ids() -> None:
    """sidepanel.html preserves all IDs, adds theme toggle, and uses Warp/hazard classes."""
    html = HTML_PATH.read_text(encoding="utf-8")
    css = CSS_PATH.read_text(encoding="utf-8")

    for dom_id in PRESERVED_IDS:
        assert f'id="{dom_id}"' in html, f"Missing preserved DOM ID #{dom_id}"

    assert 'id="theme-toggle-btn"' in html
    assert 'id="voice-transcript-strip"' in html
    assert "sp-block" in css
    assert "sp-progress" in css
    assert "repeating-linear-gradient" in css
    assert "prefers-reduced-motion" in css


def test_sidepanel_js_static_csp_and_behavioral_tokens() -> None:
    """sidepanel.js has zero .style.*/forbidden tokens and implements Gate 6 behaviors."""
    js = JS_PATH.read_text(encoding="utf-8")

    # Zero .style.* mutations or forbidden sinks (even in comments)
    assert ".style." not in js
    for forbidden in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "new Function",
        "chrome.storage.sync",
        "chrome.cookies",
        "<all_urls>",
    ):
        assert forbidden not in js, f"Forbidden token '{forbidden}' in sidepanel.js"
    assert not re.search(r"\beval\s*\(", js)

    # Required Gate 6 behaviors
    assert "sushiTheme" in js
    assert 'setAttribute("data-theme"' in js
    assert "Alt" in js and "KeyT" in js or '"t"' in js.lower()
    assert "sp-block" in js
    assert "MAX_BUBBLES = 40" in js
    assert "TIER-3 RED" in js
    assert "NATIVE WIN32 QUARANTINE ONLY" in js
    assert "sp-progress" in js
    assert "is-barge-cut" in js
    for ev_type in (
        "presence_state",
        "live_voice_transcript",
        "live_voice_fallback",
        "barge_in",
        "privacy_blocked",
        "verification_escalated",
        "escalation_resolved",
        "user_control_changed",
    ):
        assert ev_type in js, f"Missing WS event handler for '{ev_type}'"


def test_sidepanel_js_node_dom_theme_and_block_cap() -> None:
    """Node.js DOM harness verifies theme toggle, Warp block cap (<=40), and Red Deny-only."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available")

    harness = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

function makeEl(tag, id) {
  return {
    tagName: (tag || "DIV").toUpperCase(),
    id: id || "",
    className: "",
    textContent: "",
    value: "",
    type: "",
    disabled: false,
    rows: 2,
    placeholder: "",
    max: 0,
    scrollTop: 0,
    scrollHeight: 100,
    children: [],
    dataset: {},
    attrs: {},
    listeners: {},
    parentElement: null,
    classList: {
      _set: new Set(),
      add(...c) { c.forEach(x => this._set.add(x)); },
      remove(...c) { c.forEach(x => this._set.delete(x)); },
      toggle(c, force) {
        if (force === undefined) {
          if (this._set.has(c)) { this._set.delete(c); return false; }
          this._set.add(c); return true;
        }
        if (force) { this._set.add(c); return true; }
        this._set.delete(c); return false;
      },
      contains(c) { return this._set.has(c); }
    },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); },
    dispatchEvent(evObj) {
      for (const fn of (this.listeners[evObj.type] || [])) fn(evObj);
    },
    appendChild(child) {
      child.parentElement = this;
      this.children.push(child);
      return child;
    },
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx >= 0) this.children.splice(idx, 1);
      child.parentElement = null;
      return child;
    },
    remove() {
      if (this.parentElement) this.parentElement.removeChild(this);
    },
    get firstChild() { return this.children[0] || null; }
  };
}

const byId = new Map();
for (const id of [
  "pair-view", "panel-main", "pair-form", "backend-url", "pair-code", "pair-error",
  "status-dot", "conn-badge", "lock-btn", "live-btn", "theme-toggle-btn",
  "attach-tab-btn", "tab-context-status", "voice-transcript-strip",
  "voice-state-label", "voice-committed", "voice-provisional",
  "amber-countdown-tray", "approvals-tray", "chat-feed", "chat-form",
  "chat-input", "amber-actions", "amber-scroll-btn", "barge-in-btn"
]) {
  byId.set(id, makeEl("div", id));
}
byId.get("backend-url").value = "http://127.0.0.1:8090";
const tierPills = ["green", "amber", "red"].map(t => {
  const el = makeEl("button", "tier-" + t);
  el.dataset.tier = t;
  return el;
});

const docEl = makeEl("html", "");
const document = {
  documentElement: docEl,
  getElementById(id) {
    if (byId.has(id)) return byId.get(id);
    for (const el of byId.values()) {
      const stack = [...el.children];
      while (stack.length) {
        const cur = stack.shift();
        if (cur.id === id) return cur;
        stack.push(...cur.children);
      }
    }
    return null;
  },
  querySelectorAll(sel) {
    return sel === ".sp-tier-pill" ? tierPills : [];
  },
  createElement(tag) { return makeEl(tag, ""); },
  addEventListener(ev, fn) { docEl.addEventListener(ev, fn); }
};

const storageData = { sushiTheme: "light", sushiAppSecret: "sec-123" };
let lastWs = null;
class FakeWS {
  constructor(url) {
    this.url = url;
    this.readyState = 1;
    this.sent = [];
    this.listeners = {};
    lastWs = this;
  }
  addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); }
  send(data) { this.sent.push(JSON.parse(data)); }
  close() { this.readyState = 3; }
  emit(ev, payload) {
    for (const fn of (this.listeners[ev] || [])) fn(payload);
  }
}
FakeWS.OPEN = 1;

const runtimeListeners = [];
const chrome = {
  storage: {
    local: {
      get(keys, cb) { cb(Object.assign({}, storageData)); },
      set(obj) { Object.assign(storageData, obj); return Promise.resolve(); },
      remove(k) { delete storageData[k]; return Promise.resolve(); }
    }
  },
  runtime: {
    sendMessage(_m, cb) { if (cb) cb({ ok: false }); },
    onMessage: { addListener(fn) { runtimeListeners.push(fn); } }
  }
};

const src = fs.readFileSync(process.argv[1], "utf8");
vm.runInNewContext(src, {
  document, window: {}, chrome, WebSocket: FakeWS, URL,
  setInterval, clearInterval, setTimeout, clearTimeout,
  fetch: async () => ({ ok: true, json: async () => ({}) }),
  console, Map, Set, Array, String, Number, Boolean, Math, JSON, Date
});

assert.strictEqual(docEl.getAttribute("data-theme"), "light");
byId.get("theme-toggle-btn").dispatchEvent({ type: "click", isTrusted: true });
assert.strictEqual(docEl.getAttribute("data-theme"), "dark");
assert.strictEqual(storageData.sushiTheme, "dark");

// Test Warp block cap <= 40
assert.ok(lastWs, "WebSocket should connect on stored secret");
for (let i = 0; i < 48; i++) {
  lastWs.emit("message", {
    data: JSON.stringify({ type: "assistant_done", message_id: "m" + i, full_text: "Block " + i })
  });
}
const feed = byId.get("chat-feed");
assert.ok(feed.children.length <= 40, "Expected <= 40 blocks, got " + feed.children.length);
assert.ok(feed.children[0].className.includes("sp-block"));

// Test Red card has Deny only and no Approve
lastWs.emit("message", {
  data: JSON.stringify({
    type: "approval_request",
    request_id: "req-1",
    action: "delete_file",
    summary: "Delete foo.txt",
    details: { sha256: "a1b2c3d4e5f6" },
    expires_at: Math.floor(Date.now() / 1000) + 60
  })
});
const tray = byId.get("approvals-tray");
assert.strictEqual(tray.children.length, 1);
function flattenNode(n) {
  return [n.tagName, n.className, n.textContent, ...n.children.map(flattenNode)].join(" ");
}
const cardText = flattenNode(tray.children[0]);
assert.ok(cardText.includes("Deny"));
assert.ok(!cardText.includes("Approve"));
assert.ok(cardText.includes("A1B2"));

// Test Amber countdown uses <progress>
lastWs.emit("message", {
  data: JSON.stringify({
    type: "sidepanel_amber_countdown",
    action_id: "amb-1",
    summary: "Scroll page",
    countdown_s: 4,
    origin: "https://example.com",
    url: "https://example.com"
  })
});
const amberTray = byId.get("amber-countdown-tray");
assert.strictEqual(amberTray.children.length, 1);
assert.ok(flattenNode(amberTray.children[0]).includes("PROGRESS"));
// Clean up active timers via lock-btn so node exits immediately
byId.get("lock-btn").dispatchEvent({ type: "click", isTrusted: true });
console.log("NODE_HARNESS_OK");
"""
    proc = subprocess.run(
        [node_bin, "-e", harness, str(JS_PATH)],
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert proc.returncode == 0, f"Node harness failed:\n{proc.stdout}\n{proc.stderr}"
    assert "NODE_HARNESS_OK" in proc.stdout

