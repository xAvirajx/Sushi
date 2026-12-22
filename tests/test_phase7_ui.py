"""Phase 7 TDD tests: Calm Liquid Glass UI for Task Inbox, Day Journal, Playbooks, and Files."""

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

PHASE7_REQUIRED_IDS = (
    # Background Task Inbox (#11)
    "task-inbox-card-stack",
    "task-inbox-summary",
    "task-inbox-toggle-btn",
    "task-inbox-refresh-btn",
    "task-inbox-list",
    # Day Journal & Recall (#6)
    "day-journal-panel",
    "journal-optin-toggle",
    "journal-recall-input",
    "journal-recall-btn",
    "journal-milestone-input",
    "journal-milestone-btn",
    "journal-sync-btn",
    "journal-clear-btn",
    "journal-results-list",
    # Playbook Library (#8)
    "playbooks-panel",
    "playbooks-refresh-btn",
    "playbooks-list",
    "playbook-proposals-list",
    # Local File Ask & Search (#10)
    "file-search-panel",
    "file-root-path-input",
    "file-root-label-input",
    "file-root-consent-checkbox",
    "file-root-add-btn",
    "file-roots-list",
    "file-index-btn",
    "file-ask-input",
    "file-ask-btn",
    "file-search-btn",
    "file-ask-results",
    "file-draft-handoff-form",
    "file-draft-to-input",
    "file-draft-subject-input",
    "file-draft-btn",
)

PHASE7_ENDPOINTS = (
    "/api/task-inbox?limit=8",
    "/api/journal/status",
    "/api/journal/toggle",
    "/api/journal/entries",
    "/api/journal/recall",
    "/api/journal/milestone",
    "/api/journal/sync-outbound",
    "/api/playbooks",
    "/api/playbooks/proposals/",
    "/api/files/roots",
    "/api/files/index",
    "/api/files/search",
    "/api/files/ask",
    "/api/files/draft-handoff",
)


def test_phase7_dom_ids_placement_plain_copy_and_csp() -> None:
    """All Phase 7 DOM IDs exist in proper containers with plain copy and STRICT_LOCAL_CSP."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")

    # 1. Preserve all 15 legacy PWA DOM IDs
    for legacy_id in LEGACY_15_IDS:
        assert f'id="{legacy_id}"' in html, f"Missing legacy DOM id #{legacy_id}"

    # 2. All Phase 7 DOM IDs present
    for dom_id in PHASE7_REQUIRED_IDS:
        assert f'id="{dom_id}"' in html, f"Missing Phase 7 DOM id #{dom_id}"

    # 3. Structural placement
    # Task inbox sits beneath #composer-form and before #workspace-drawer
    composer_pos = html.index('id="composer-form"')
    inbox_pos = html.index('id="task-inbox-card-stack"')
    drawer_pos = html.index('id="workspace-drawer"')
    assert composer_pos < inbox_pos < drawer_pos, (
        "#task-inbox-card-stack must sit right beneath #composer-form inside the bar area"
    )
    # Task inbox uses .glass-surface and starts hidden when quiet
    inbox_tag_match = re.search(r'<section[^>]*id="task-inbox-card-stack"[^>]*>', html)
    assert inbox_tag_match is not None
    assert "glass-surface" in inbox_tag_match.group(0)
    assert "hidden" in inbox_tag_match.group(0)

    # Day Journal & File Search live inside Memory tab (#pane-memory)
    mem_start = html.index('id="pane-memory"')
    ops_start = html.index('id="pane-ops"')
    sys_start = html.index('id="pane-system"')
    memory_slice = html[mem_start:ops_start]
    ops_slice = html[ops_start:sys_start]
    assert 'id="day-journal-panel"' in memory_slice
    assert 'id="file-search-panel"' in memory_slice
    assert 'id="playbooks-panel"' in ops_slice

    # Draft-only handoff button clearly says "Save email draft" (never auto-sends)
    draft_btn_match = re.search(r'<button[^>]*id="file-draft-btn"[^>]*>.*?</button>', html, re.S)
    assert draft_btn_match is not None
    assert "Save email draft" in draft_btn_match.group(0)

    # 4. Plain-language copy in Phase 7 panels (no internal jargon)
    p7_slices = [
        html[inbox_pos:html.index("</section>", inbox_pos)],
        memory_slice[memory_slice.index('id="day-journal-panel"') :],
        ops_slice[ops_slice.index('id="playbooks-panel"') :],
    ]
    combined_p7 = "\n".join(p7_slices)
    for jargon in ("FTS5", "SQLite", "path_jail", "GEMINI_API_KEY", "SUSHI_"):
        assert jargon not in combined_p7, f"Internal jargon '{jargon}' found in Phase 7 UI"

    # 5. STRICT_LOCAL_CSP compliance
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
    for name, text in (("index.html", html), ("styles.css", css), ("app.js", js)):
        assert not re.search(r"https?://", text), f"External URL found in {name}"
    assert "#000000" not in html.lower()
    assert "#000000" not in css.lower()

    # 6. Liquid Glass discipline: child cards do NOT nest backdrop-filter
    assert "data-reduce-transparency" in css
    assert ".task-inbox-card-stack" in css
    assert ".task-inbox-card" in css
    assert ".phase7-panel" in css
    child_rule = re.search(r"\.task-inbox-card\s*\{([^}]*)\}", css)
    assert child_rule is not None
    assert "backdrop-filter" not in child_rule.group(1).lower()
    panel_rule = re.search(r"\.phase7-panel\s*\{([^}]*)\}", css)
    assert panel_rule is not None
    assert "backdrop-filter" not in panel_rule.group(1).lower()

    # 7. API wiring in app.js
    for endpoint in PHASE7_ENDPOINTS:
        assert endpoint in js, f"Missing endpoint '{endpoint}' in app.js"


def test_phase7_ui_runtime_node_dom() -> None:
    """Node DOM verifies polling lifecycle, XSS-safe rendering, progress bar, and API calls."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("Node binary required to verify static/app.js Phase 7 runtime behavior")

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
const intervals = new Map();
let nextIntervalId = 1;
const clearedIntervals = [];
const fetchCalls = [];
let inboxResponse = {
  cards: [],
  active_count: 0,
  summary_text: "All quiet",
  degraded_sources: [],
  generated_at: "2026-12-19T14:00:00Z",
};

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
    if (this._textContent === "") this.children = [];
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
  if (id === "task-inbox-card-stack" || id === "task-inbox-list") {
    el.classList.add("hidden");
  }
  bodyEl.appendChild(el);
  idMap.set(id, el);
}

const winListeners = {};
const docObj = {
  hidden: false,
  activeElement: null,
  documentElement: rootDoc,
  body: { contains: () => true },
  getElementById: (id) => idMap.get(id) || null,
  createElement: (tag) => new MockElement(tag),
  querySelectorAll: (sel) => rootDoc.querySelectorAll(sel),
  addEventListener: (ev, fn) => rootDoc.addEventListener(ev, fn),
};

const sandbox = {
  document: docObj,
  window: {
    devicePixelRatio: 1.5,
    addEventListener: (ev, fn) => { (winListeners[ev] ||= []).push(fn); },
  },
  navigator: { onLine: true },
  location: { protocol: "http:", host: "127.0.0.1:8090" },
  WebSocket: class { constructor() {} addEventListener() {} close() {} },
  fetch: async (url, opts = {}) => {
    const method = (opts.method || "GET").toUpperCase();
    const body = opts.body ? JSON.parse(opts.body) : null;
    fetchCalls.push({ url, method, body });
    if (url === "/api/auth/me") {
      return {
        ok: true,
        status: 200,
        json: async () => ({ authenticated: true, setup_complete: true }),
      };
    }
    if (url.startsWith("/api/task-inbox")) {
      return { ok: true, status: 200, json: async () => inboxResponse };
    }
    if (url === "/api/journal/status") {
      return { ok: true, status: 200, json: async () => ({ enabled: false }) };
    }
    if (url === "/api/journal/toggle" && method === "POST") {
      return { ok: true, status: 200, json: async () => ({ enabled: body.enabled }) };
    }
    if (url.startsWith("/api/journal/recall")) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          query: "invoice yesterday",
          window: { label: "yesterday" },
          keywords: ["invoice"],
          entries: [{
            id: 7,
            kind: "milestone",
            title: "Sent invoice #42",
            summary: "Acme PDF",
            ts: "2026-12-18T10:00:00Z",
          }],
        }),
      };
    }
    if (url === "/api/journal/milestone" && method === "POST") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          entry: {
            id: 8,
            kind: "milestone",
            title: body.title,
            summary: body.summary || "",
            ts: "2026-12-19T12:00:00Z",
          },
        }),
      };
    }
    if (url === "/api/journal/sync-outbound" && method === "POST") {
      return { ok: true, status: 200, json: async () => ({ synced: 3 }) };
    }
    if (url === "/api/journal/entries/7" && method === "DELETE") {
      return { ok: true, status: 200, json: async () => ({ deleted: true }) };
    }
    if (url === "/api/journal/entries" && method === "DELETE") {
      return { ok: true, status: 200, json: async () => ({ cleared: 2 }) };
    }
    if (url === "/api/playbooks" && method === "GET") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          playbooks: [{
            id: "excel-sort",
            name: "Excel Sort",
            app: "Excel",
            risk_tier: "amber",
            enabled: false,
            description: "Sort rows",
          }],
          proposals: [{
            proposal_id: "prop-1",
            playbook_id: "excel-sort",
            step_id: "s2",
            status: "pending_red_approval",
            reason: "Button moved",
            proposed_selector: "SortBtn2",
          }],
        }),
      };
    }
    if (url.endsWith("/enable")) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          enabled: false,
          self_test: { ok: false, message: "Dry-run check failed for Sort button." },
        }),
      };
    }
    if (url.endsWith("/self-test")) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: false,
          message: "Control moved; repair suggested.",
          outcomes: [],
        }),
      };
    }
    if (url.endsWith("/disable")) {
      return {
        ok: true,
        status: 200,
        json: async () => ({ playbook: { id: "excel-sort", enabled: false } }),
      };
    }
    if (url === "/api/playbooks/proposals/prop-1/decide" && method === "POST") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          proposal: {
            proposal_id: "prop-1",
            status: body.approved ? "applied" : "rejected",
          },
        }),
      };
    }
    if (url === "/api/files/roots" && method === "GET") {
      return {
        ok: true,
        status: 200,
        json: async () => ({ roots: [{ root_id: "r1", root_path: "D:\\Docs", label: "Docs" }] }),
      };
    }
    if (url === "/api/files/roots" && method === "POST") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          root: { root_id: "r2", root_path: body.path, label: body.label || "Notes" },
        }),
      };
    }
    if (url === "/api/files/roots/r1" && method === "DELETE") {
      return { ok: true, status: 200, json: async () => ({ deleted: true }) };
    }
    if (url === "/api/files/index" && method === "POST") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          files_indexed: 4,
          files_skipped_unchanged: 1,
          files_pruned: 0,
          files_blocked: 0,
        }),
      };
    }
    if (url.startsWith("/api/files/search")) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          query: "budget",
          hits: [{
            path: "D:\\Docs\\budget.txt",
            filename: "budget.txt",
            root_label: "Docs",
            snippet: "Q4 budget summary",
          }],
        }),
      };
    }
    if (url === "/api/files/ask" && method === "POST") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          question: body.question,
          answer: "Q4 budget is listed in budget.txt.",
          citations: [{
            path: "D:\\Docs\\budget.txt",
            filename: "budget.txt",
            snippet: "Q4 budget summary",
          }],
        }),
      };
    }
    if (url === "/api/files/draft-handoff" && method === "POST") {
      return { ok: true, status: 200, json: async () => ({ draft_id: "d-99", sent: false }) };
    }
    return {
      ok: true,
      status: 200,
      json: async () => ({ authenticated: false, approvals: [], escalations: [] }),
    };
  },
  requestAnimationFrame: () => 1,
  cancelAnimationFrame: () => {},
  setInterval: (fn, ms) => {
    const id = nextIntervalId++;
    intervals.set(id, { fn, ms });
    return id;
  },
  clearInterval: (id) => {
    clearedIntervals.push(id);
    intervals.delete(id);
  },
  setTimeout: (fn, ms) => setTimeout(fn, ms),
  clearTimeout: (id) => clearTimeout(id),
  Date, Math, performance: { now: () => Date.now() }, console,
};
vm.runInNewContext('"use strict";\n' + code, sandbox);

const flush = async () => {
  for (let i = 0; i < 8; i++) await new Promise((r) => setTimeout(r, 0));
};

(async () => {
  // 1. Quiet task inbox stays hidden on initial showApp()
  sandbox.showApp();
  await flush();
  const stack = idMap.get("task-inbox-card-stack");
  if (!stack.classList.contains("hidden")) {
    throw new Error("Expected #task-inbox-card-stack to stay hidden when active_count === 0");
  }
  const pollEntries = Array.from(intervals.entries()).filter(([, v]) => v.ms === 15000);
  if (pollEntries.length !== 1) {
    throw new Error(
      "Expected exactly one 15000ms task inbox poll interval, got " + pollEntries.length
    );
  }
  const [pollId, pollInfo] = pollEntries[0];

  // 2. When document.hidden is true, interval tick MUST NOT fetch
  const beforeHidden = fetchCalls.filter((c) => c.url.startsWith("/api/task-inbox")).length;
  docObj.hidden = true;
  await pollInfo.fn();
  await flush();
  const afterHidden = fetchCalls.filter((c) => c.url.startsWith("/api/task-inbox")).length;
  if (afterHidden !== beforeHidden) {
    throw new Error("Expected task inbox poll to skip fetching when document.hidden is true");
  }
  docObj.hidden = false;

  // 3. Active task card renders safely with <progress max="100" value="60"> and no XSS
  inboxResponse = {
    cards: [{
      card_id: "c1",
      source: "roster",
      title: "<img src=x onerror=alert(1)> Researcher",
      status: "running",
      progress: 0.6,
      detail: "Checking quarterly notes",
      badge: "Voice",
      updated_at: "2026-12-19T14:01:00Z",
    }],
    active_count: 1,
    summary_text: "Researcher running",
    degraded_sources: [],
    generated_at: "2026-12-19T14:01:00Z",
  };
  await pollInfo.fn();
  await flush();
  if (stack.classList.contains("hidden")) {
    throw new Error("Expected #task-inbox-card-stack visible when active_count > 0");
  }
  if (!idMap.get("task-inbox-summary").textContent.includes("Researcher running")) {
    throw new Error("Expected summary text 'Researcher running'");
  }
  // Toggle expands list
  idMap.get("task-inbox-toggle-btn").click();
  const listEl = idMap.get("task-inbox-list");
  if (listEl.classList.contains("hidden")) {
    throw new Error("Expected #task-inbox-toggle-btn to show #task-inbox-list");
  }
  const prog = listEl.querySelector("progress");
  if (!prog || prog.getAttribute("max") !== "100" || prog.getAttribute("value") !== "60") {
    throw new Error("Expected native <progress max='100' value='60'> in task card");
  }
  if (!listEl.textContent.includes("<img src=x onerror=alert(1)>")) {
    throw new Error("Expected XSS-like title rendered safely as literal textContent");
  }
  if (listEl.querySelector("img")) {
    throw new Error("XSS img element must never be created");
  }

  // 4. Logout / showLogin cleans up polling interval
  sandbox.showLogin();
  if (!clearedIntervals.includes(pollId)) {
    throw new Error("Expected showLogin() to clear task inbox polling interval");
  }
  // Re-enter app and test beforeunload cleanup too
  sandbox.showApp();
  await flush();
  const pollEntries2 = Array.from(intervals.entries()).filter(([, v]) => v.ms === 15000);
  if (pollEntries2.length !== 1) throw new Error("Expected poll interval restarted on showApp()");
  for (const fn of winListeners.beforeunload || []) fn();
  if (!clearedIntervals.includes(pollEntries2[0][0])) {
    throw new Error("Expected beforeunload to clear task inbox polling interval");
  }

  // 5. Day Journal interactions
  idMap.get("journal-optin-toggle").checked = true;
  idMap.get("journal-optin-toggle").dispatch("change");
  await flush();
  const hasToggle = fetchCalls.some(
    (c) => c.url === "/api/journal/toggle" && c.body && c.body.enabled === true
  );
  if (!hasToggle) {
    throw new Error("Expected POST /api/journal/toggle with enabled:true");
  }
  idMap.get("journal-milestone-input").value = "Shipped Phase 7";
  idMap.get("journal-milestone-btn").click();
  await flush();
  const hasMilestone = fetchCalls.some(
    (c) => c.url === "/api/journal/milestone" && c.body.title === "Shipped Phase 7"
  );
  if (!hasMilestone) {
    throw new Error("Expected POST /api/journal/milestone");
  }
  idMap.get("journal-recall-input").value = "invoice yesterday";
  idMap.get("journal-recall-btn").click();
  await flush();
  if (!idMap.get("journal-results-list").textContent.includes("Sent invoice #42")) {
    throw new Error("Expected recall result rendered in #journal-results-list");
  }
  const jDel = idMap.get("journal-results-list").querySelector('[data-journal-delete-id="7"]');
  if (!jDel) throw new Error("Expected delete button on journal entry");
  jDel.click();
  await flush();
  if (!fetchCalls.some((c) => c.url === "/api/journal/entries/7" && c.method === "DELETE")) {
    throw new Error("Expected DELETE /api/journal/entries/7");
  }
  idMap.get("journal-sync-btn").click();
  await flush();
  if (!fetchCalls.some((c) => c.url === "/api/journal/sync-outbound" && c.method === "POST")) {
    throw new Error("Expected POST /api/journal/sync-outbound");
  }
  idMap.get("journal-clear-btn").click();
  await flush();
  if (!fetchCalls.some((c) => c.url === "/api/journal/entries" && c.method === "DELETE")) {
    throw new Error("Expected DELETE /api/journal/entries");
  }

  // 6. Playbooks & Red-tier repair proposals
  idMap.get("playbooks-refresh-btn").click();
  await flush();
  if (!idMap.get("playbook-proposals-list").textContent.includes("Button moved")) {
    throw new Error("Expected proposal reason text rendered in #playbook-proposals-list");
  }
  const pbEnable = idMap.get("playbooks-list").querySelector('[data-playbook-action="enable"]');
  const pbTest = idMap.get("playbooks-list").querySelector('[data-playbook-action="self-test"]');
  if (!pbEnable || !pbTest) throw new Error("Expected enable and self-test buttons for playbook");
  pbEnable.click();
  await flush();
  const blockedMsg = idMap.get("playbooks-status-line").textContent;
  if (!blockedMsg.includes("Dry-run check failed for Sort button.")) {
    throw new Error("Expected blocked enable message, got: " + blockedMsg);
  }
  pbTest.click();
  await flush();
  const failTestMsg = idMap.get("playbooks-status-line").textContent;
  if (!failTestMsg.includes("Control moved; repair suggested.")) {
    throw new Error("Expected failed self-test message, got: " + failTestMsg);
  }
  if (!fetchCalls.some((c) => c.url === "/api/playbooks/excel-sort/enable")) {
    throw new Error("Expected POST /api/playbooks/excel-sort/enable");
  }
  if (!fetchCalls.some((c) => c.url === "/api/playbooks/excel-sort/self-test")) {
    throw new Error("Expected POST /api/playbooks/excel-sort/self-test");
  }
  const approveProp = idMap.get("playbook-proposals-list").querySelector(
    '[data-proposal-decision="approve"]'
  );
  if (!approveProp) throw new Error("Expected approve button for repair proposal");
  approveProp.click();
  await flush();
  const hasPropDecide = fetchCalls.some(
    (c) => c.url === "/api/playbooks/proposals/prop-1/decide" && c.body.approved === true
  );
  if (!hasPropDecide) {
    throw new Error("Expected POST /api/playbooks/proposals/prop-1/decide with approved:true");
  }

  // 7. Local File Ask & Search (consent fail-closed + draft-only handoff)
  idMap.get("file-root-path-input").value = "D:\\Notes";
  idMap.get("file-root-label-input").value = "Notes";
  idMap.get("file-root-consent-checkbox").checked = false;
  idMap.get("file-root-add-btn").click();
  await flush();
  if (fetchCalls.some((c) => c.url === "/api/files/roots" && c.method === "POST")) {
    throw new Error("Add root MUST fail closed when consent checkbox is unchecked");
  }
  idMap.get("file-root-consent-checkbox").checked = true;
  idMap.get("file-root-add-btn").click();
  await flush();
  const hasRootPost = fetchCalls.some(
    (c) => c.url === "/api/files/roots" && c.method === "POST" && c.body.consent_granted === true
  );
  if (!hasRootPost) {
    throw new Error("Expected POST /api/files/roots with consent_granted:true");
  }
  if (!idMap.get("file-roots-list").textContent.includes("D:\\Docs")) {
    throw new Error("Expected allowed folder root_path rendered in #file-roots-list");
  }
  idMap.get("file-index-btn").click();
  await flush();
  if (!fetchCalls.some((c) => c.url === "/api/files/index" && c.method === "POST")) {
    throw new Error("Expected POST /api/files/index");
  }
  const idxStatus = idMap.get("file-status-line").textContent;
  if (!idxStatus.includes("Indexed 4 files (1 unchanged).")) {
    throw new Error("Expected real IndexStats counts in #file-status-line, got: " + idxStatus);
  }
  idMap.get("file-ask-input").value = "budget";
  idMap.get("file-search-btn").click();
  await flush();
  if (!idMap.get("file-ask-results").textContent.includes("budget.txt")) {
    throw new Error("Expected file search hit rendered in #file-ask-results");
  }
  idMap.get("file-ask-btn").click();
  await flush();
  if (!idMap.get("file-ask-results").textContent.includes("Q4 budget is listed")) {
    throw new Error("Expected file ask answer rendered in #file-ask-results");
  }
  idMap.get("file-draft-to-input").value = "alex@example.com";
  idMap.get("file-draft-subject-input").value = "Q4 Budget";
  idMap.get("file-draft-handoff-form").dispatch("submit", { preventDefault: () => {} });
  await flush();
  const handoffCall = fetchCalls.find(
    (c) => c.url === "/api/files/draft-handoff" && c.method === "POST"
  );
  const handoffOk = handoffCall
    && handoffCall.body.to === "alex@example.com"
    && handoffCall.body.file_paths.includes("D:\\Docs\\budget.txt");
  if (!handoffOk) {
    throw new Error("Expected POST /api/files/draft-handoff with selected hit path");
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
    assert proc.returncode == 0, f"Phase 7 Node DOM test failed:\n{proc.stdout}\n{proc.stderr}"
    assert json.loads(proc.stdout.strip())["ok"] is True
