/* Sushi Side-Panel Client — safe textContent DOM rendering, chrome.storage.local secret, Anti-ThisBash Red isolation */
(() => {
  "use strict";

  const STORAGE_KEYS = ["sushiBackendUrl", "sushiAppSecret", "sushiTheme"];
  const MAX_BUBBLES = 40;
  let backendUrl = "http://127.0.0.1:8090";
  let appSecret = "";
  let currentTheme = "dark";
  let ws = null;
  let liveVoiceActive = false;
  let activeTier = "green";
  let activeTabState = { tabId: 0, origin: "", url: "" };
  let activeAmber = null; // { actionId, timerId, origin, url }
  let bargeCutTimer = null;
  const assistantBubbles = new Map();
  const redCardTimers = new Map();

  const pairView = document.getElementById("pair-view");
  const panelMain = document.getElementById("panel-main");
  const pairForm = document.getElementById("pair-form");
  const backendUrlInput = document.getElementById("backend-url");
  const pairCodeInput = document.getElementById("pair-code");
  const pairError = document.getElementById("pair-error");
  const statusDot = document.getElementById("status-dot");
  const connBadge = document.getElementById("conn-badge");
  const lockBtn = document.getElementById("lock-btn");
  const liveBtn = document.getElementById("live-btn");
  const themeToggleBtn = document.getElementById("theme-toggle-btn");
  const attachTabBtn = document.getElementById("attach-tab-btn");
  const tabContextStatus = document.getElementById("tab-context-status");
  const voiceStrip = document.getElementById("voice-transcript-strip");
  const voiceStateLabel = document.getElementById("voice-state-label");
  const voiceCommitted = document.getElementById("voice-committed");
  const voiceProvisional = document.getElementById("voice-provisional");
  const amberTray = document.getElementById("amber-countdown-tray");
  const approvalsTray = document.getElementById("approvals-tray");
  const chatFeed = document.getElementById("chat-feed");
  const chatForm = document.getElementById("chat-form");
  const chatInput = document.getElementById("chat-input");
  const amberActions = document.getElementById("amber-actions");
  const amberScrollBtn = document.getElementById("amber-scroll-btn");
  const bargeInBtn = document.getElementById("barge-in-btn");
  const spMoreBtn = document.getElementById("sp-more-btn");
  const spControlsDrawer = document.getElementById("sp-controls-drawer");
  const tierButtons = Array.from(document.querySelectorAll(".sp-tier-pill"));
  let controlsOpen = false;

  function syncPanelCompact() {
    if (!panelMain || !panelMain.classList) {
      return;
    }
    const hasFeed = Boolean(chatFeed && chatFeed.children && chatFeed.children.length > 0);
    const hasApprovals = Boolean(approvalsTray && approvalsTray.children && approvalsTray.children.length > 0);
    const hasAmber = Boolean(amberTray && amberTray.children && amberTray.children.length > 0);
    const hasVoice = Boolean(voiceStrip && voiceStrip.classList && !voiceStrip.classList.contains("hidden"));
    const expanded = controlsOpen || hasFeed || hasApprovals || hasAmber || hasVoice;
    panelMain.classList.toggle("is-compact", !expanded);
  }

  function applyTheme(theme) {
    currentTheme = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", currentTheme);
    if (themeToggleBtn) {
      themeToggleBtn.textContent = currentTheme === "light" ? "DARK" : "LIGHT";
      themeToggleBtn.setAttribute("aria-pressed", currentTheme === "light" ? "true" : "false");
    }
  }

  function toggleTheme(persist) {
    const next = currentTheme === "light" ? "dark" : "light";
    applyTheme(next);
    if (persist && chrome && chrome.storage && chrome.storage.local) {
      chrome.storage.local.set({ sushiTheme: next });
    }
  }

  function setStatus(stateClass, badgeText) {
    statusDot.className = "sp-dot " + stateClass;
    connBadge.textContent = badgeText;
  }

  function showPairError(msg) {
    pairError.textContent = msg;
    pairError.classList.remove("hidden");
  }

  function clearPairError() {
    pairError.textContent = "";
    pairError.classList.add("hidden");
  }

  function isValidLoopbackOrTailscale(rawUrl) {
    try {
      const parsed = new URL(rawUrl);
      if (
        parsed.protocol === "http:" &&
        (parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost") &&
        parsed.port === "8090"
      ) {
        return true;
      }
      return false;
    } catch {
      return false;
    }
  }

  function toWsUrl(httpUrl, path) {
    const parsed = new URL(httpUrl);
    parsed.protocol = parsed.protocol === "https:" ? "wss:" : "ws:";
    parsed.pathname = path;
    parsed.search = "";
    return parsed.toString();
  }

  function formatTimeStamp() {
    const d = new Date();
    const hh = String(d.getHours()).padStart(2, "0");
    const mm = String(d.getMinutes()).padStart(2, "0");
    const ss = String(d.getSeconds()).padStart(2, "0");
    return hh + ":" + mm + ":" + ss;
  }

  function roleBadgeText(role) {
    if (role === "user") return "USER";
    if (role === "fast-path") return "FAST-PATH";
    if (role === "tool") return "TOOL";
    if (role === "error") return "ERROR";
    return "SUSHI";
  }

  function enforceBlockCap() {
    while (chatFeed.children.length > MAX_BUBBLES) {
      const first = chatFeed.firstChild;
      if (!first) break;
      chatFeed.removeChild(first);
    }
    while (assistantBubbles.size > MAX_BUBBLES) {
      const oldestKey = assistantBubbles.keys().next().value;
      const oldestCard = assistantBubbles.get(oldestKey)?.parentElement;
      assistantBubbles.delete(oldestKey);
      if (oldestCard && oldestCard.parentElement === chatFeed) {
        oldestCard.remove();
      }
    }
  }

  function appendMessage(role, text, idKey) {
    if (idKey && assistantBubbles.has(idKey)) {
      const existing = assistantBubbles.get(idKey);
      existing.textContent = text;
      chatFeed.scrollTop = chatFeed.scrollHeight;
      return existing;
    }
    const card = document.createElement("div");
    card.className = "sp-block " + role;

    const head = document.createElement("div");
    head.className = "sp-block-head";

    const roleTag = document.createElement("span");
    roleTag.className = "sp-block-role";
    roleTag.textContent = roleBadgeText(role);

    const timeTag = document.createElement("span");
    timeTag.className = "sp-block-time";
    timeTag.textContent = formatTimeStamp();

    head.appendChild(roleTag);
    head.appendChild(timeTag);

    const body = document.createElement("div");
    body.className = "sp-block-body";
    body.textContent = text;

    card.appendChild(head);
    card.appendChild(body);
    chatFeed.appendChild(card);

    if (idKey) {
      assistantBubbles.set(idKey, body);
    }
    enforceBlockCap();
    syncPanelCompact();
    chatFeed.scrollTop = chatFeed.scrollHeight;
    return body;
  }

  function clearTray(trayEl) {
    while (trayEl.firstChild) {
      trayEl.removeChild(trayEl.firstChild);
    }
  }

  function clearRedCardTimers() {
    for (const timerId of redCardTimers.values()) {
      clearInterval(timerId);
    }
    redCardTimers.clear();
  }

  function removeRedCard(requestId) {
    const key = String(requestId || "");
    if (redCardTimers.has(key)) {
      clearInterval(redCardTimers.get(key));
      redCardTimers.delete(key);
    }
    const card = document.getElementById("red-" + key);
    if (card) {
      card.remove();
    }
    syncPanelCompact();
  }

  function extractDigestPrefix(ev) {
    const raw =
      ev.digest_prefix ||
      ev.sha256 ||
      (ev.details && (ev.details.digest_prefix || ev.details.sha256 || ev.details.hash)) ||
      "";
    const s = String(raw).trim();
    return s ? s.slice(0, 4).toUpperCase() : "";
  }

  function renderReadOnlyRedCard(ev) {
    const reqKey = String(ev.request_id || "");
    const cardId = "red-" + reqKey;
    if (document.getElementById(cardId)) {
      return;
    }
    const card = document.createElement("div");
    card.id = cardId;
    card.className = "sp-card red";

    const topHazard = document.createElement("div");
    topHazard.className = "sp-hazard-strip";

    const banner = document.createElement("div");
    banner.className = "sp-red-banner";
    banner.textContent = "TIER-3 RED — NATIVE WIN32 QUARANTINE ONLY";

    const body = document.createElement("div");
    body.className = "sp-card-body";

    const title = document.createElement("div");
    title.className = "sp-card-title";
    const digestPrefix = extractDigestPrefix(ev);
    title.textContent =
      "Action: " +
      String(ev.action || "Action") +
      (digestPrefix ? " [" + digestPrefix + "]" : "");

    const meta = document.createElement("div");
    meta.className = "sp-card-meta";
    meta.textContent =
      String(ev.summary || "") +
      " — Approval is isolated to Zone 1 Native Win32 Quarantine (read-only in browser).";

    body.appendChild(title);
    body.appendChild(meta);

    if (ev.details && typeof ev.details === "object" && Object.keys(ev.details).length > 0) {
      const detailsPre = document.createElement("pre");
      detailsPre.className = "sp-card-details";
      detailsPre.textContent = JSON.stringify(ev.details, null, 2);
      body.appendChild(detailsPre);
    }

    const ttlEl = document.createElement("div");
    ttlEl.className = "sp-card-ttl";
    const expiresAt = Number(ev.expires_at || 0);
    function updateTtlText() {
      if (!expiresAt) {
        ttlEl.textContent = "TTL: 120s fail-closed";
        return;
      }
      const left = Math.max(0, Math.ceil(expiresAt - Date.now() / 1000));
      ttlEl.textContent = left > 0 ? "Expires in " + left + "s" : "EXPIRED — FAIL-CLOSED";
    }
    updateTtlText();
    if (expiresAt) {
      const ttlTimer = setInterval(() => {
        if (!document.getElementById(cardId)) {
          clearInterval(ttlTimer);
          redCardTimers.delete(reqKey);
          return;
        }
        updateTtlText();
      }, 1000);
      redCardTimers.set(reqKey, ttlTimer);
    }
    body.appendChild(ttlEl);

    const actions = document.createElement("div");
    actions.className = "sp-card-actions";

    const denyBtn = document.createElement("button");
    denyBtn.type = "button";
    denyBtn.className = "sp-btn-danger";
    denyBtn.textContent = "Deny";
    denyBtn.addEventListener("click", (clickEv) => {
      if (!clickEv.isTrusted || !ws || ws.readyState !== WebSocket.OPEN) {
        return;
      }
      ws.send(
        JSON.stringify({
          type: "approval_response",
          request_id: ev.request_id,
          decision: "deny",
        })
      );
      denyBtn.disabled = true;
    });

    actions.appendChild(denyBtn);
    body.appendChild(actions);

    const bottomHazard = document.createElement("div");
    bottomHazard.className = "sp-hazard-strip";

    card.appendChild(topHazard);
    card.appendChild(banner);
    card.appendChild(body);
    card.appendChild(bottomHazard);
    approvalsTray.appendChild(card);
    syncPanelCompact();
  }

  function renderEscalationCard(ev) {
    const cardId = "esc-" + String(ev.ticket_id || "");
    if (document.getElementById(cardId)) {
      return;
    }
    const card = document.createElement("div");
    card.id = cardId;
    card.className = "sp-card amber";

    const title = document.createElement("div");
    title.className = "sp-card-title";
    title.textContent = "Verification Escalated (" + String(ev.reason || "Check failed") + ")";

    const meta = document.createElement("div");
    meta.className = "sp-card-meta";
    const criteria = Array.isArray(ev.unmet_criteria) ? ev.unmet_criteria.join("; ") : "";
    meta.textContent = criteria || "Choose how Sushi should proceed.";

    const hintInput = document.createElement("input");
    hintInput.type = "text";
    hintInput.placeholder = "Optional retry hint...";
    hintInput.setAttribute("aria-label", "Retry hint");

    const actions = document.createElement("div");
    actions.className = "sp-card-actions";

    for (const [decision, label, cls] of [
      ["retry_hint", "Retry with Hint", "sp-btn-amber"],
      ["take_over", "Take Over", "sp-btn-secondary"],
      ["abort", "Abort", "sp-btn-danger"],
    ]) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = cls;
      btn.textContent = label;
      btn.addEventListener("click", (clickEv) => {
        if (!clickEv.isTrusted || !ws || ws.readyState !== WebSocket.OPEN) {
          return;
        }
        ws.send(
          JSON.stringify({
            type: "escalation_response",
            ticket_id: ev.ticket_id,
            decision: decision,
            hint: hintInput.value || "",
          })
        );
        card.remove();
      });
      actions.appendChild(btn);
    }

    card.appendChild(title);
    card.appendChild(meta);
    card.appendChild(hintInput);
    card.appendChild(actions);
    approvalsTray.appendChild(card);
    syncPanelCompact();
  }

  function renderPrivacyCard(ev) {
    const card = document.createElement("div");
    card.className = "sp-card privacy";

    const title = document.createElement("div");
    title.className = "sp-card-title";
    title.textContent = "Privacy Guard: " + String(ev.reason || "Blocked outbound payload");

    const meta = document.createElement("div");
    meta.className = "sp-card-meta";
    meta.textContent = String(ev.summary || "Sensitive pattern redacted or blocked locally.");

    const actions = document.createElement("div");
    actions.className = "sp-card-actions";
    const dismissBtn = document.createElement("button");
    dismissBtn.type = "button";
    dismissBtn.className = "sp-btn-secondary";
    dismissBtn.textContent = "Dismiss";
    dismissBtn.addEventListener("click", () => card.remove());

    actions.appendChild(dismissBtn);
    card.appendChild(title);
    card.appendChild(meta);
    card.appendChild(actions);
    approvalsTray.appendChild(card);
    syncPanelCompact();
  }

  function abortActiveAmber(reasonText) {
    if (!activeAmber) {
      return;
    }
    const current = activeAmber;
    activeAmber = null;
    if (current.timerId) {
      clearInterval(current.timerId);
    }
    clearTray(amberTray);
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "sidepanel_amber_cancel", action_id: current.actionId }));
    }
    if (reasonText) {
      appendMessage("assistant", reasonText);
    }
  }

  function showAmberCountdown(actionId, summary, countdownSec, tabOrigin, tabUrl) {
    abortActiveAmber("");
    clearTray(amberTray);
    const totalSec = Math.max(1, Math.round(countdownSec || 4));
    let remaining = totalSec;

    const card = document.createElement("div");
    card.className = "sp-card amber";

    const title = document.createElement("div");
    title.className = "sp-card-title";
    title.textContent = "Amber Action (" + remaining + "s)";

    const meta = document.createElement("div");
    meta.className = "sp-card-meta";
    meta.textContent = summary;

    const progress = document.createElement("progress");
    progress.className = "sp-progress";
    progress.max = totalSec;
    progress.value = remaining;

    const actions = document.createElement("div");
    actions.className = "sp-card-actions";
    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "sp-btn-danger";
    cancelBtn.textContent = "Abort";
    cancelBtn.addEventListener("click", (clickEv) => {
      if (!clickEv.isTrusted) {
        return;
      }
      abortActiveAmber("Amber action aborted by user.");
    });

    actions.appendChild(cancelBtn);
    card.appendChild(title);
    card.appendChild(meta);
    card.appendChild(progress);
    card.appendChild(actions);
    amberTray.appendChild(card);
    syncPanelCompact();

    const timerId = setInterval(() => {
      remaining -= 1;
      if (remaining <= 0) {
        clearInterval(timerId);
        activeAmber = null;
        clearTray(amberTray);
        return;
      }
      title.textContent = "Amber Action (" + remaining + "s)";
      progress.value = remaining;
    }, 1000);

    activeAmber = { actionId, timerId, origin: tabOrigin, url: tabUrl };
  }

  function triggerBargeCutFlash() {
    if (!voiceStrip) return;
    voiceStrip.classList.remove("hidden");
    voiceStrip.classList.add("is-barge-cut");
    if (voiceStateLabel) {
      voiceStateLabel.textContent = "CUT";
    }
    if (bargeCutTimer) {
      clearTimeout(bargeCutTimer);
    }
    bargeCutTimer = setTimeout(() => {
      voiceStrip.classList.remove("is-barge-cut");
    }, 150);
  }

  function connectWebSocket() {
    if (!appSecret) {
      return;
    }
    if (ws) {
      try {
        ws.close();
      } catch {
        // ignore close error
      }
    }
    setStatus("offline", "CONNECTING");
    ws = new WebSocket(toWsUrl(backendUrl, "/ws"));

    ws.addEventListener("open", () => {
      setStatus("offline", "AUTH");
      ws.send(JSON.stringify({ type: "auth", secret: appSecret }));
      ws.send(JSON.stringify({ type: "ping" }));
    });

    ws.addEventListener("message", (event) => {
      let msg = null;
      try {
        msg = JSON.parse(String(event.data || ""));
      } catch {
        return;
      }
      if (!msg || typeof msg !== "object") {
        return;
      }
      if (msg.type === "auth_ok" || msg.type === "pong") {
        setStatus("online", "CONNECTED");
      } else if (msg.type === "assistant_chunk") {
        const key = String(msg.message_id || "stream");
        const prev = assistantBubbles.has(key) ? assistantBubbles.get(key).textContent : "";
        appendMessage("assistant", prev + String(msg.delta || ""), key);
      } else if (msg.type === "assistant_done") {
        const key = String(msg.message_id || "stream");
        appendMessage("assistant", String(msg.full_text || ""), key);
      } else if (msg.type === "approval_request") {
        renderReadOnlyRedCard(msg);
      } else if (msg.type === "approval_resolved") {
        removeRedCard(msg.request_id);
      } else if (msg.type === "verification_escalated") {
        renderEscalationCard(msg);
      } else if (msg.type === "escalation_resolved") {
        const card = document.getElementById("esc-" + String(msg.ticket_id || ""));
        if (card) {
          card.remove();
        }
      } else if (msg.type === "presence_state") {
        liveVoiceActive = Boolean(msg.live_voice);
        liveBtn.setAttribute("aria-pressed", liveVoiceActive ? "true" : "false");
        const st = String(msg.state || "idle");
        if (voiceStateLabel) {
          voiceStateLabel.textContent = st.toUpperCase();
        }
        if (st === "listening") {
          setStatus("listening", "LISTENING");
        } else if (st === "speaking") {
          setStatus("speaking", "SPEAKING");
        } else {
          setStatus("online", "CONNECTED");
        }
      } else if (msg.type === "live_voice_transcript" && msg.text) {
        if (voiceStrip) {
          voiceStrip.classList.remove("hidden");
        }
        const isFinal = msg.is_final !== false;
        if (isFinal && voiceCommitted) {
          voiceCommitted.textContent = String(msg.text);
          if (voiceProvisional) voiceProvisional.textContent = "";
        } else if (voiceProvisional) {
          voiceProvisional.textContent = String(msg.text);
        }
        if (isFinal) {
          appendMessage(msg.role === "user" ? "user" : "assistant", String(msg.text));
        }
      } else if (msg.type === "live_voice_fallback") {
        liveVoiceActive = false;
        liveBtn.setAttribute("aria-pressed", "false");
        if (voiceStateLabel) {
          voiceStateLabel.textContent = "FALLBACK";
        }
        appendMessage("tool", "Live Voice fallback: " + String(msg.reason || "local mode"));
      } else if (msg.type === "barge_in") {
        triggerBargeCutFlash();
      } else if (msg.type === "privacy_blocked") {
        renderPrivacyCard(msg);
      } else if (msg.type === "user_control_changed") {
        appendMessage(
          "tool",
          "Control state: " + String(msg.control || msg.state || "updated")
        );
      } else if (msg.type === "sidepanel_amber_countdown") {
        showAmberCountdown(
          String(msg.action_id || ""),
          String(msg.summary || "Browser action"),
          Number(msg.countdown_s || 4),
          String(msg.origin || ""),
          String(msg.url || "")
        );
      } else if (msg.type === "sidepanel_amber_executed") {
        if (activeAmber && activeAmber.actionId === String(msg.action_id || "")) {
          clearInterval(activeAmber.timerId);
          activeAmber = null;
        }
        clearTray(amberTray);
        appendMessage("fast-path", "Amber action completed: " + String(msg.action || "action"));
      } else if (msg.type === "sidepanel_amber_aborted") {
        if (activeAmber && activeAmber.actionId === String(msg.action_id || "")) {
          clearInterval(activeAmber.timerId);
          activeAmber = null;
        }
        clearTray(amberTray);
      } else if (msg.type === "error") {
        appendMessage("error", "Error [" + String(msg.code || "ERR") + "]: " + String(msg.message || ""));
      }
    });

    ws.addEventListener("close", () => {
      setStatus("offline", "DISCONNECTED");
    });
  }

  function showAuthenticatedUi() {
    pairView.classList.add("hidden");
    panelMain.classList.remove("hidden");
    lockBtn.classList.remove("hidden");
    connectWebSocket();
  }

  if (themeToggleBtn) {
    themeToggleBtn.addEventListener("click", (clickEv) => {
      if (!clickEv.isTrusted) {
        return;
      }
      toggleTheme(true);
    });
  }

  document.addEventListener("keydown", (keyEv) => {
    if (
      keyEv.altKey &&
      !keyEv.ctrlKey &&
      !keyEv.metaKey &&
      (keyEv.code === "KeyT" || String(keyEv.key || "").toLowerCase() === "t")
    ) {
      keyEv.preventDefault();
      toggleTheme(true);
    }
  });

  pairForm.addEventListener("submit", async (submitEv) => {
    submitEv.preventDefault();
    if (!submitEv.isTrusted) {
      return;
    }
    clearPairError();
    const candidateUrl = String(backendUrlInput.value || "").trim().replace(/\/+$/, "");
    const rawCredential = String(pairCodeInput.value || "").trim();
    if (!isValidLoopbackOrTailscale(candidateUrl)) {
      showPairError("Endpoint must be http://127.0.0.1:8090 or http://localhost:8090.");
      return;
    }
    if (!rawCredential) {
      showPairError("Enter the 6-digit pairing code or app secret.");
      return;
    }

    try {
      let secretToStore = rawCredential;
      if (/^\d{6}$/.test(rawCredential)) {
        const resp = await fetch(candidateUrl + "/api/presence/pair/claim", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code: rawCredential }),
        });
        const data = await resp.json();
        if (!resp.ok || !data.secret) {
          showPairError(String(data.detail || "Pairing code rejected."));
          return;
        }
        secretToStore = String(data.secret);
      } else {
        const probe = await fetch(candidateUrl + "/api/presence/status", {
          headers: { Authorization: "Bearer " + secretToStore },
        });
        if (!probe.ok) {
          showPairError("App secret rejected (" + probe.status + ").");
          return;
        }
      }
      backendUrl = candidateUrl;
      appSecret = secretToStore;
      await chrome.storage.local.set({
        sushiBackendUrl: backendUrl,
        sushiAppSecret: appSecret,
      });
      pairCodeInput.value = "";
      showAuthenticatedUi();
    } catch (err) {
      showPairError(err && err.message ? String(err.message) : "Failed to connect locally.");
    }
  });

  lockBtn.addEventListener("click", async () => {
    appSecret = "";
    await chrome.storage.local.remove("sushiAppSecret");
    if (ws) {
      ws.close();
      ws = null;
    }
    if (activeAmber) {
      clearInterval(activeAmber.timerId);
      activeAmber = null;
    }
    clearRedCardTimers();
    assistantBubbles.clear();
    clearTray(chatFeed);
    clearTray(approvalsTray);
    clearTray(amberTray);
    tabContextStatus.textContent = "No tab attached";
    panelMain.classList.add("hidden");
    lockBtn.classList.add("hidden");
    pairView.classList.remove("hidden");
    setStatus("offline", "LOCKED");
  });

  for (const pill of tierButtons) {
    pill.addEventListener("click", () => {
      activeTier = String(pill.dataset.tier || "green");
      for (const btn of tierButtons) {
        const isSelf = btn === pill;
        btn.classList.toggle("active", isSelf);
        btn.setAttribute("aria-pressed", isSelf ? "true" : "false");
      }
      amberActions.classList.toggle("hidden", activeTier !== "amber");
    });
  }

  attachTabBtn.addEventListener("click", async (clickEv) => {
    if (!clickEv.isTrusted || !appSecret) {
      return;
    }
    tabContextStatus.textContent = "Reading active tab...";
    chrome.runtime.sendMessage({ type: "READ_ACTIVE_TAB" }, async (res) => {
      if (!res || !res.ok || !res.payload) {
        tabContextStatus.textContent = res && res.error ? res.error : "Read failed";
        return;
      }
      try {
        const p = res.payload;
        activeTabState = { tabId: p.tab_id || 0, origin: p.origin || "", url: p.url || "" };
        const resp = await fetch(backendUrl + "/api/sidepanel/context", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: "Bearer " + appSecret,
          },
          body: JSON.stringify(p),
        });
        const data = await resp.json();
        if (!resp.ok) {
          tabContextStatus.textContent = String(data.detail || "Context blocked");
          return;
        }
        tabContextStatus.textContent =
          "Attached (" + String(data.bytes || 0) + " B, nonce=" + String(data.nonce || "") + ")";
      } catch {
        tabContextStatus.textContent = "Context upload failed";
      }
    });
  });

  if (spMoreBtn && spControlsDrawer) {
    spMoreBtn.addEventListener("click", (clickEv) => {
      if (clickEv && clickEv.isTrusted === false) {
        return;
      }
      controlsOpen = !controlsOpen;
      spControlsDrawer.classList.toggle("hidden", !controlsOpen);
      spMoreBtn.setAttribute("aria-expanded", controlsOpen ? "true" : "false");
      syncPanelCompact();
    });
  }

  liveBtn.addEventListener("click", (clickEv) => {
    if (!clickEv.isTrusted || !ws || ws.readyState !== WebSocket.OPEN) {
      return;
    }
    ws.send(
      JSON.stringify({
        type: "live_voice_control",
        action: liveVoiceActive ? "stop" : "start",
      })
    );
  });

  bargeInBtn.addEventListener("click", (clickEv) => {
    if (!clickEv.isTrusted || !ws || ws.readyState !== WebSocket.OPEN) {
      return;
    }
    ws.send(JSON.stringify({ type: "live_voice_control", action: "barge_in" }));
  });

  amberScrollBtn.addEventListener("click", async (clickEv) => {
    if (!clickEv.isTrusted || !appSecret) {
      return;
    }
    chrome.runtime.sendMessage({ type: "READ_ACTIVE_TAB" }, async (res) => {
      if (!res || !res.ok || !res.payload) {
        appendMessage("assistant", "Cannot run Amber action: active tab unreadable.");
        return;
      }
      const p = res.payload;
      const resp = await fetch(backendUrl + "/api/sidepanel/amber", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: "Bearer " + appSecret,
        },
        body: JSON.stringify({
          tab_id: p.tab_id || 0,
          origin: p.origin || "",
          url: p.url || "",
          action: "scroll",
          args: { direction: "down" },
          user_trusted: true,
          has_sensitive_form: Boolean(p.has_sensitive_form),
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        appendMessage("assistant", "Amber blocked: " + String(data.detail || resp.status));
      }
    });
  });

  chatForm.addEventListener("submit", (submitEv) => {
    submitEv.preventDefault();
    if (!submitEv.isTrusted) {
      return;
    }
    const text = String(chatInput.value || "").trim();
    if (!text || !ws || ws.readyState !== WebSocket.OPEN) {
      return;
    }
    appendMessage("user", text);
    ws.send(JSON.stringify({ type: "user_message", session_id: "default", text: text }));
    chatInput.value = "";
  });

  chrome.runtime.onMessage.addListener((msg) => {
    if (msg && msg.type === "TAB_CONTEXT_CHANGED") {
      if (
        activeAmber &&
        (activeAmber.origin !== msg.origin || activeAmber.url !== msg.url)
      ) {
        abortActiveAmber("Amber action auto-aborted because the active tab navigated.");
      }
      activeTabState = {
        tabId: msg.tabId || 0,
        origin: msg.origin || "",
        url: msg.url || "",
      };
    }
  });

  chrome.storage.local.get(STORAGE_KEYS, (stored) => {
    applyTheme(stored && stored.sushiTheme ? String(stored.sushiTheme) : "dark");
    if (stored && stored.sushiBackendUrl && isValidLoopbackOrTailscale(stored.sushiBackendUrl)) {
      backendUrl = stored.sushiBackendUrl;
      backendUrlInput.value = backendUrl;
    }
    if (stored && stored.sushiAppSecret) {
      appSecret = String(stored.sushiAppSecret);
      showAuthenticatedUi();
    }
  });
})();
