"""Red-first tests for Live Recovery Slice 1: streaming, thought filter, layout & audit pills."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from sushi.body.desktop_tools import humanize_action_summary
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import ChatMessage, StreamChunk, TaskProfile
from sushi.server.app import create_app


def _make_config(tmp_path: Path) -> SushiConfig:
    return SushiConfig(
        app_secret="slice1-secret-1234",
        gemini_api_key="AIza-test",
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
    )


def test_humanize_action_summary_avoids_raw_python_dicts() -> None:
    msg = humanize_action_summary(
        "click",
        {
            "label": "Settings",
            "target_id": None,
            "x": None,
            "y": None,
            "window_title": "Anti-Gravity",
        },
    )
    assert "{" not in msg and "None" not in msg
    assert "Settings" in msg
    assert "Click" in msg

    coord_msg = humanize_action_summary("click", {"x": 500, "y": 500})
    assert "500" in coord_msg and "{" not in coord_msg

    type_msg = humanize_action_summary("type", {"text": "Hello", "window_title": "Notepad"})
    assert "Type" in type_msg and "Notepad" in type_msg and "{" not in type_msg


def test_ws_chat_strips_inline_thought_tags_across_chunk_boundaries(tmp_path: Path) -> None:
    class _ThoughtLeakRouter:
        async def stream(
            self,
            messages: Sequence[ChatMessage],
            *,
            profile: TaskProfile = TaskProfile.FAST,
            **_kwargs: Any,
        ) -> AsyncIterator[StreamChunk]:
            del messages, profile
            for tok in (
                "<tho",
                "ught>Use get_desktop_state? Not available.</tho",
                "ught>Windows UI Automation ",
                "lets apps expose controls.",
            ):
                yield StreamChunk(delta=tok, provider="gemini", model="gemini-3.8-flash")

        async def aclose(self) -> None:
            return None

    cfg = _make_config(tmp_path)
    mem = MemoryStore(data_dir=cfg.data_dir, config_dir=cfg.config_dir, root_dir=tmp_path)
    try:
        app = create_app(cfg, memory=mem, router=_ThoughtLeakRouter())
        client = TestClient(app)
        r = client.post("/api/auth/login", json={"secret": "slice1-secret-1234"})
        assert r.status_code == 200
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "s1",
                    "text": "Explain what Windows UI Automation does.",
                    "profile": "fast",
                }
            )
            chunks: list[str] = []
            done: dict[str, Any] | None = None
            for _ in range(30):
                ev = ws.receive_json()
                if ev.get("type") == "assistant_chunk":
                    chunks.append(str(ev.get("delta") or ""))
                elif ev.get("type") == "assistant_done":
                    done = ev
                elif ev.get("type") == "turn_stage" and ev.get("stage") in {"DONE", "ERROR"}:
                    break
        combined = "".join(chunks)
        assert "get_desktop_state" not in combined
        assert "<thought>" not in combined
        assert "Windows UI Automation lets apps expose controls." in combined
        assert done is not None
        assert "get_desktop_state" not in done["full_text"]
        assert "Windows UI Automation lets apps expose controls." in done["full_text"]
    finally:
        mem.close()


def test_styles_css_collapses_thinking_strip_and_protects_chat_width_and_dock() -> None:
    css = Path("src/sushi/server/static/styles.css").read_text(encoding="utf-8")
    assert ".thinking-strip.is-collapsed .thinking-trace-log" in css
    assert "display: none;" in css
    assert "padding-bottom:" in css
    assert ".op-block-body" in css


def test_app_js_accumulates_thinking_deltas_and_humanizes_audit_pills() -> None:
    node_bin = shutil.which("node")
    assert node_bin is not None
    app_js = Path("src/sushi/server/static/app.js").read_text(encoding="utf-8")
    harness = f"""
const fs = require("fs");
const vm = require("vm");
const code = {json.dumps(app_js)};

class MockClassList {{
  constructor() {{ this._set = new Set(); }}
  add(...n) {{ n.forEach((x) => this._set.add(x)); }}
  remove(...n) {{ n.forEach((x) => this._set.delete(x)); }}
  contains(n) {{ return this._set.has(n); }}
  toggle(n, f) {{
    if (f === undefined) {{
      if (this._set.has(n)) {{ this._set.delete(n); return false; }}
      this._set.add(n); return true;
    }}
    if (f) this._set.add(n); else this._set.delete(n);
    return Boolean(f);
  }}
}}
class MockElement {{
  constructor(tag, id = "") {{
    this.tagName = tag.toUpperCase();
    this.id = id;
    this.className = "";
    this.classList = new MockClassList();
    this.children = [];
    this.parentNode = null;
    this.dataset = {{}};
    this.attrs = {{}};
    this.listeners = {{}};
    this.textContent = "";
    this.value = "";
    this.scrollTop = 0;
    this.scrollHeight = 100;
    this.clientHeight = 100;
  }}
  appendChild(el) {{ el.parentNode = this; this.children.push(el); return el; }}
  append(...els) {{ els.forEach((el) => this.appendChild(el)); }}
  remove() {{
    if (this.parentNode) {{
      this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
    }}
  }}
  setAttribute(k, v) {{ this.attrs[k] = String(v); }}
  getAttribute(k) {{ return this.attrs[k] ?? null; }}
  addEventListener(ev, fn) {{ (this.listeners[ev] ||= []).push(fn); }}
  focus() {{}}
  querySelectorAll(sel) {{
    const out = [];
    const cls = sel.startsWith(".") ? sel.slice(1) : null;
    const walk = (n) => {{
      for (const c of n.children) {{
        if (cls && String(c.className).split(/\\s+/).includes(cls)) out.push(c);
        walk(c);
      }}
    }};
    walk(this);
    return out;
  }}
  querySelector(sel) {{ return this.querySelectorAll(sel)[0] || null; }}
}}
const idMap = new Map();
for (const id of [
  "login-view", "app-view", "login-form", "secret-input", "login-error", "ws-status",
  "logout-btn", "chat-feed", "approvals-tray", "composer-form", "message-input",
  "profile-select", "mic-btn", "user-control-banner", "offline-banner", "sleep-banner"
]) idMap.set(id, new MockElement("div", id));

let lastSocket = null;
class FakeWS {{
  static OPEN = 1;
  static CONNECTING = 0;
  static CLOSED = 3;
  constructor() {{ this.readyState = 1; this.listeners = {{}}; lastSocket = this; }}
  addEventListener(ev, fn) {{ (this.listeners[ev] ||= []).push(fn); }}
  send() {{}}
  emit(ev, arg) {{ (this.listeners[ev] || []).forEach((fn) => fn(arg)); }}
}}
const sandbox = {{
  document: {{
    getElementById: (id) => idMap.get(id) || null,
    createElement: (tag) => new MockElement(tag),
    body: {{ contains: (el) => Boolean(el && el.parentNode) }},
  }},
  window: {{ addEventListener: () => {{}} }},
  navigator: {{ onLine: true }},
  location: {{ protocol: "http:", host: "127.0.0.1:8090" }},
  WebSocket: FakeWS,
  fetch: async () => ({{
    ok: true, json: async () => ({{ authenticated: false, approvals: [] }}),
  }}),
  setInterval: () => 1, clearInterval: () => {{}}, setTimeout: () => 1, clearTimeout: () => {{}},
  Date, console,
}};
vm.runInNewContext(code, sandbox);
(async () => {{
  sandbox.showApp();
  await new Promise((r) => setTimeout(r, 0));
  lastSocket.emit("open", {{}});

  for (const tok of ["get", "_des", "ktop", "_state", "?"]) {{
    lastSocket.emit("message", {{
      data: JSON.stringify({{ type: "thinking_delta", turn_id: "t1", text: tok }})
    }});
  }}
  const strip = idMap.get("chat-feed").querySelector(".thinking-strip");
  if (!strip || !strip.classList.contains("is-collapsed")) {{
    throw new Error("thinking-strip must start collapsed");
  }}
  const lines = strip.querySelectorAll(".thinking-trace-line");
  if (lines.length !== 1) {{
    throw new Error("Expected 1 continuous thinking element, got " + lines.length);
  }}
  if (lines[0].textContent !== "get_desktop_state?") {{
    throw new Error("Unexpected accumulated text: " + lines[0].textContent);
  }}

  lastSocket.emit("message", {{
    data: JSON.stringify({{
      type: "approval_resolved",
      request_id: "b8874c55-1234-4567-89ab-cdef01234567",
      status: "approved",
      summary: "Click Settings",
    }})
  }});
  const feedText = idMap.get("chat-feed").children
    .map((c) => c.querySelector(".op-block-body")?.textContent || c.textContent)
    .join(" | ");
  if (feedText.includes("b8874c55")) {{
    throw new Error("Raw UUID leaked into chat feed: " + feedText);
  }}
  if (!feedText.includes("Approved: Click Settings")) {{
    throw new Error("Expected clean approval status pill, got: " + feedText);
  }}
  console.log(JSON.stringify({{ ok: true }}));
}})().catch((err) => {{
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
}});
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
    assert proc.returncode == 0, f"Node Slice 1 test failed:\n{proc.stdout}\n{proc.stderr}"
