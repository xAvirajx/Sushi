(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, txt) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (txt !== undefined) n.textContent = txt;
    return n;
  };
  const loginView = $("m-login-view"), appView = $("m-app-view");
  const loginForm = $("m-login-form"), secretInput = $("m-secret-input"), loginErr = $("m-login-error");
  const connBadge = $("m-conn-badge"), connText = $("m-conn-text"), stagePill = $("m-stage-pill"), voiceBadge = $("m-voice-badge");
  const stopBtn = $("m-stop-btn"), themeBtn = $("m-theme-btn"), hazardTray = $("m-hazard-tray");
  const streamEl = $("m-stream"), chipsEl = $("m-chips"), dockForm = $("m-dock");
  const msgInput = $("m-input"), micBtn = $("m-mic-btn"), liveBtn = $("m-live-btn");
  const sid = "mobile-" + Math.random().toString(36).slice(2, 10);
  const traces = new Map(), blocks = new Map(), hazards = new Map();
  let ws = null, liveWs = null, liveOn = false, oneShotOn = false, rec = null, turnId = null, paused = false, muted = false, reconn = null;

  function syncVoiceBadge() {
    const mode = liveOn ? "[LIVE JARVIS]" : (oneShotOn ? "[ONE-SHOT]" : "[IDLE]");
    const tts = muted ? "[MUTED]" : "[TTS ON]";
    if (voiceBadge) voiceBadge.textContent = mode + " " + tts;
    const muteChip = chipsEl.querySelector('[data-chip="mute"]');
    if (muteChip) muteChip.setAttribute("aria-pressed", String(muted));
  }

  function setTheme(t) {
    const next = t === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    themeBtn.textContent = next === "light" ? "Light" : "Dark";
    themeBtn.setAttribute("aria-pressed", String(next === "light"));
    try { localStorage.setItem("sushi_m_theme", next); } catch {}
  }
  try { setTheme(localStorage.getItem("sushi_m_theme") || "dark"); } catch { setTheme("dark"); }
  themeBtn.addEventListener("click", () => setTheme(document.documentElement.getAttribute("data-theme") === "light" ? "dark" : "light"));

  function setConn(s) {
    connBadge.classList.remove("is-online", "is-offline");
    if (s === "online") {
      connBadge.classList.add("is-online");
      connText.textContent = location.hostname.endsWith(".ts.net") ? "TAILNET" : "ONLINE";
    } else if (s === "offline") {
      connBadge.classList.add("is-offline");
      connText.textContent = "OFFLINE";
    } else connText.textContent = "CONNECTING";
  }

  function setStage(stage, tid) {
    const s = String(stage || "IDLE").toUpperCase();
    stagePill.textContent = s;
    stagePill.classList.remove("is-active", "is-acting");
    if (s === "THINKING" || s === "ROUTING") {
      stagePill.classList.add("is-active");
      stopBtn.classList.remove("hidden");
      if (tid) turnId = tid;
    } else if (s === "ACTING" || s === "TOOL") {
      stagePill.classList.add("is-acting");
      stopBtn.classList.remove("hidden");
      if (tid) turnId = tid;
    } else {
      stopBtn.classList.add("hidden");
      if (s === "DONE" || s === "ERROR" || s === "IDLE") turnId = null;
    }
  }

  function addMsg(role, text, key) {
    const card = el("article", "m-msg " + (role === "user" ? "is-user" : "is-assistant"));
    const head = el("div", "m-msg-head");
    const ts = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    head.append(el("span", "", role === "user" ? "YOU" : "SUSHI"), el("span", "", ts));
    const traceSlot = el("div", "m-trace-slot hidden");
    const body = el("div", "m-msg-body", text || "");
    card.append(head, traceSlot, body);
    streamEl.appendChild(card);
    streamEl.scrollTop = streamEl.scrollHeight;
    const entry = { card, traceSlot, body };
    if (key) blocks.set(key, entry);
    return entry;
  }

  function getTrace(tid) {
    const k = String(tid || "active");
    if (traces.has(k)) return traces.get(k);
    const msg = blocks.get(k) || addMsg("assistant", "", k);
    msg.traceSlot.classList.remove("hidden");
    const box = el("div", "m-trace is-collapsed"), head = el("div", "m-trace-head");
    const summary = el("span", "m-trace-summary", "Thinking...");
    const toggle = el("button", "m-btn m-trace-toggle", "Expand");
    toggle.type = "button";
    toggle.addEventListener("click", () => { toggle.textContent = box.classList.toggle("is-collapsed") ? "Expand" : "Collapse"; });
    head.append(summary, toggle);
    const log = el("div", "m-trace-log");
    box.append(head, log);
    msg.traceSlot.appendChild(box);
    const t = { box, summary, log, steps: 0, start: Date.now() };
    traces.set(k, t);
    return t;
  }

  function traceLine(tid, line) {
    const t = getTrace(tid);
    t.steps += 1;
    t.log.querySelectorAll(".m-trace-line").forEach((n) => n.classList.add("is-past"));
    t.log.appendChild(el("div", "m-trace-line", line));
    t.summary.textContent = line + " (" + ((Date.now() - t.start) / 1000).toFixed(1) + "s)";
  }

  function removeHazard(reqId) {
    const card = hazards.get(String(reqId || ""));
    if (card) card.remove();
    hazards.delete(String(reqId || ""));
    if (hazards.size === 0) hazardTray.classList.add("hidden");
  }

  function renderHazard(ev) {
    const reqId = String(ev.request_id || "");
    if (!reqId || hazards.has(reqId)) return;
    hazardTray.classList.remove("hidden");
    const card = el("div", "m-hazard-card");
    const hash = String(ev.sha256 || ev.canonical_hash || ev.action_hash || "").slice(0, 12);
    const deny = el("button", "m-btn m-btn-stop m-hazard-deny", "Deny Action");
    deny.type = "button";
    deny.addEventListener("click", async () => {
      deny.disabled = true;
      await fetch("/api/approvals/" + encodeURIComponent(reqId), {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Sushi-Client": "mobile" },
        body: JSON.stringify({ decision: "deny" }),
      });
      removeHazard(reqId);
    });
    card.append(
      el("div", "m-hazard-title", "RED SAFETY GATE — DENY ONLY ON MOBILE"),
      el("div", "", String(ev.summary || ev.action || "Irreversible action requested")),
      el("div", "m-hazard-meta", "ID: " + reqId + (hash ? " · SHA256: " + hash : "")),
      el("div", "m-hazard-note", "Approve physically on laptop Win32 Quarantine HWND."),
      deny
    );
    hazardTray.appendChild(card);
    hazards.set(reqId, card);
  }

  function onEvent(ev) {
    if (!ev || typeof ev !== "object") return;
    const t = ev.type, tid = String(ev.turn_id || ev.message_id || "active");
    if (t === "turn_stage") {
      const stage = String(ev.stage || "THINKING").toUpperCase();
      setStage(stage, tid);
      if (stage === "DONE" || stage === "ERROR") {
        const tr = getTrace(tid);
        const sec = ((ev.elapsed_ms || (Date.now() - tr.start)) / 1000).toFixed(1);
        tr.summary.textContent = stage + " · " + sec + "s · " + tr.steps + " step" + (tr.steps === 1 ? "" : "s");
      } else traceLine(tid, stage + (ev.label ? ": " + ev.label : ""));
    } else if (t === "thinking_delta" && ev.text) {
      traceLine(tid, String(ev.text));
    } else if (t === "assistant_chunk" || t === "token") {
      const blk = blocks.get(tid) || addMsg("assistant", "", tid);
      blk.body.textContent += String(ev.delta || ev.text || "");
      streamEl.scrollTop = streamEl.scrollHeight;
    } else if (t === "assistant_done" || t === "final") {
      setStage("IDLE", null);
      const blk = blocks.get(tid) || addMsg("assistant", "", tid);
      if (ev.full_text || ev.text) blk.body.textContent = String(ev.full_text || ev.text);
      streamEl.scrollTop = streamEl.scrollHeight;
    } else if (t === "presence_state") {
      if (typeof ev.tts_muted === "boolean") muted = ev.tts_muted;
      if (typeof ev.live_voice === "boolean") liveOn = ev.live_voice;
      syncVoiceBadge();
    } else if (t === "approval_request" || t === "approval_required") renderHazard(ev);
    else if (t === "approval_resolved") removeHazard(ev.request_id);
    else if (t === "error") { setStage("IDLE", null); addMsg("assistant", "Error: " + String(ev.message || "Request failed")); }
  }

  function connectWs() {
    if (ws && (ws.readyState === 0 || ws.readyState === 1)) return;
    ws = new WebSocket((location.protocol === "https:" ? "wss:" : "ws:") + "//" + location.host + "/ws?client=mobile");
    ws.addEventListener("open", () => { setConn("online"); if (reconn) { clearTimeout(reconn); reconn = null; } });
    ws.addEventListener("message", (e) => { try { onEvent(JSON.parse(e.data)); } catch {} });
    ws.addEventListener("close", () => { setConn("offline"); if (!reconn) reconn = setTimeout(connectWs, 3000); });
  }

  async function sendChat(text, targetSid) {
    const q = String(text || "").trim();
    if (!q) return;
    const useSid = targetSid || sid;
    addMsg("user", q);
    setStage("THINKING", null);
    if (ws && ws.readyState === 1) { ws.send(JSON.stringify({ type: "user_message", text: q, session_id: useSid, profile: "fast" })); return; }
    try {
      const res = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Sushi-Client": "mobile" },
        body: JSON.stringify({ text: q, session_id: useSid, profile: "fast" }),
      });
      if (!res.ok) throw new Error();
      const rd = res.body.getReader(), dec = new TextDecoder();
      let buf = "";
      while (true) {
        const { done, value } = await rd.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        const lines = buf.split("\n");
        buf = lines.pop() || "";
        for (const ln of lines) if (ln.startsWith("data:")) { try { onEvent(JSON.parse(ln.slice(5).trim())); } catch {} }
      }
    } catch { setStage("IDLE", null); addMsg("assistant", "Connection error sending message."); }
  }

  function postPresence(action) {
    return fetch("/api/presence/action", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action }),
    }).catch(() => {});
  }

  async function abortActive() {
    if (turnId) await fetch("/api/turns/" + encodeURIComponent(turnId) + "/abort", { method: "POST" }).catch(() => {});
    postPresence("stop_speaking");
    if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: "turn_abort", turn_id: turnId || "" }));
    setStage("IDLE", null);
  }

  stopBtn.addEventListener("click", abortActive);
  dockForm.addEventListener("submit", (e) => { e.preventDefault(); const v = msgInput.value; msgInput.value = ""; sendChat(v); });

  chipsEl.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-chip]");
    if (!btn) return;
    const act = btn.getAttribute("data-chip");
    if (act === "pause") { paused = !paused; btn.setAttribute("aria-pressed", String(paused)); postPresence("stop_speaking"); }
    else if (act === "brief") sendChat("Give me my morning brief");
    else if (act === "status") sendChat("Check laptop battery and system status");
    else if (act === "mute") { muted = !muted; syncVoiceBadge(); postPresence("mute_tts"); }
    else if (act === "cancel") abortActive();
  });

  function stopLiveMode() {
    if (liveWs && liveWs.readyState === 1) liveWs.send(JSON.stringify({ type: "live_voice_control", action: "stop" }));
    if (liveWs) liveWs.close();
    liveOn = false;
    liveBtn.setAttribute("aria-pressed", "false");
    liveBtn.textContent = "Live";
    syncVoiceBadge();
  }

  micBtn.addEventListener("click", async () => {
    if (rec && rec.state === "recording") { rec.stop(); oneShotOn = false; micBtn.setAttribute("aria-pressed", "false"); micBtn.textContent = "Mic"; syncVoiceBadge(); return; }
    if (liveOn) stopLiveMode();
    if (!navigator.mediaDevices || typeof MediaRecorder === "undefined") { addMsg("assistant", "Mic not supported."); return; }
    try {
      postPresence("start_one_shot");
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true }), chunks = [];
      rec = new MediaRecorder(stream);
      rec.addEventListener("dataavailable", (ev) => { if (ev.data.size > 0) chunks.push(ev.data); });
      rec.addEventListener("stop", async () => {
        stream.getTracks().forEach((tr) => tr.stop());
        oneShotOn = false; syncVoiceBadge();
        const form = new FormData();
        form.append("file", new Blob(chunks, { type: rec.mimeType || "audio/webm" }), "voice.webm");
        setStage("THINKING", null);
        const res = await fetch("/api/voice", { method: "POST", body: form });
        if (res.ok) { const d = await res.json(); if (d.text) await sendChat(d.text, "voice"); }
        else addMsg("assistant", "Voice upload failed.");
        postPresence("stop_one_shot");
        setStage("IDLE", null);
      });
      rec.start(); oneShotOn = true; micBtn.setAttribute("aria-pressed", "true"); micBtn.textContent = "Rec"; syncVoiceBadge();
    } catch { oneShotOn = false; syncVoiceBadge(); addMsg("assistant", "Microphone permission denied."); }
  });

  liveBtn.addEventListener("click", () => {
    if (liveOn && liveWs && liveWs.readyState === 1) { stopLiveMode(); return; }
    if (rec && rec.state === "recording") rec.stop();
    oneShotOn = false;
    liveWs = new WebSocket((location.protocol === "https:" ? "wss:" : "ws:") + "//" + location.host + "/ws/live-voice?client=mobile");
    liveWs.addEventListener("open", () => { liveOn = true; liveBtn.setAttribute("aria-pressed", "true"); liveBtn.textContent = "Live On"; syncVoiceBadge(); liveWs.send(JSON.stringify({ type: "live_voice_control", action: "start" })); });
    liveWs.addEventListener("message", (e) => { try { const d = JSON.parse(e.data); if (d.type === "live_voice_transcript" && d.text) addMsg(d.role === "user" ? "user" : "assistant", d.text); } catch {} });
    liveWs.addEventListener("close", () => { liveOn = false; liveBtn.setAttribute("aria-pressed", "false"); liveBtn.textContent = "Live"; syncVoiceBadge(); });
  });

  function enterApp() {
    loginView.classList.add("hidden"); appView.classList.remove("hidden"); connectWs();
    fetch("/api/presence/status").then((r) => r.ok ? r.json() : null).then((s) => {
      if (s) { muted = Boolean(s.tts_muted); liveOn = Boolean(s.live_voice_active); syncVoiceBadge(); }
    }).catch(() => {});
  }

  loginForm.addEventListener("submit", async (e) => {
    e.preventDefault(); loginErr.classList.add("hidden");
    const res = await fetch("/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ secret: secretInput.value }) });
    if (res.ok) { secretInput.value = ""; enterApp(); }
    else { const err = await res.json().catch(() => ({})); loginErr.textContent = err.detail || "Authentication failed."; loginErr.classList.remove("hidden"); }
  });

  (async function boot() {
    try { const res = await fetch("/api/auth/me"); if (res.ok) enterApp(); else loginView.classList.remove("hidden"); }
    catch { loginView.classList.remove("hidden"); }
  })();
})();
