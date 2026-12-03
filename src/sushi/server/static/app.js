const loginView = document.getElementById("login-view");
const appView = document.getElementById("app-view");
const loginForm = document.getElementById("login-form");
const secretInput = document.getElementById("secret-input");
const loginError = document.getElementById("login-error");
const logoutBtn = document.getElementById("logout-btn");
const wsStatus = document.getElementById("ws-status");
const offlineBanner = document.getElementById("offline-banner");
const sleepBanner = document.getElementById("sleep-banner");
const chatFeed = document.getElementById("chat-feed");
const approvalsTray = document.getElementById("approvals-tray");
const composerForm = document.getElementById("composer-form");
const messageInput = document.getElementById("message-input");
const profileSelect = document.getElementById("profile-select");
const micBtn = document.getElementById("mic-btn");

let ws = null;
let reconnectDelay = 1000;
let laptopOnline = true;
let mediaRecorder = null;
let audioChunks = [];
const streamingBubbles = new Map();
const approvalTimers = new Map();
const pendingApprovalTimeouts = new Map();

function unlockApprovalCard(card) {
  if (!card || card.dataset.expired === "1") {
    return;
  }
  delete card.dataset.submitting;
  card.querySelectorAll(".btn-approve, .btn-deny").forEach((btn) => {
    btn.disabled = false;
  });
}

function clearPendingApprovalSubmits() {
  for (const timeoutId of pendingApprovalTimeouts.values()) {
    clearTimeout(timeoutId);
  }
  pendingApprovalTimeouts.clear();
  if (!approvalsTray) {
    return;
  }
  approvalsTray.querySelectorAll(".approval-card").forEach(unlockApprovalCard);
}

function updateOnlineState() {
  if (navigator.onLine) {
    offlineBanner.classList.add("hidden");
  } else {
    offlineBanner.classList.remove("hidden");
  }
}

window.addEventListener("online", updateOnlineState);
window.addEventListener("offline", updateOnlineState);
updateOnlineState();

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {
    // Non-fatal in non-HTTPS contexts
  });
}

function showLogin(errorText = "") {
  for (const timerId of approvalTimers.values()) {
    clearInterval(timerId);
  }
  approvalTimers.clear();
  for (const timeoutId of pendingApprovalTimeouts.values()) {
    clearTimeout(timeoutId);
  }
  pendingApprovalTimeouts.clear();
  streamingBubbles.clear();
  if (approvalsTray) {
    approvalsTray.textContent = "";
  }
  if (chatFeed) {
    chatFeed.textContent = "";
  }
  appView.classList.add("hidden");
  loginView.classList.remove("hidden");
  if (errorText) {
    loginError.textContent = errorText;
    loginError.classList.remove("hidden");
  } else {
    loginError.classList.add("hidden");
  }
}

function showApp() {
  loginView.classList.add("hidden");
  appView.classList.remove("hidden");
  hydratePendingApprovals();
  hydratePendingEscalations();
  checkRelayHealth().finally(() => connectWebSocket());
}

function setWsBadge(state, label) {
  wsStatus.className = `status-pill ${state}`;
  wsStatus.textContent = label;
}

function setSleepMode(isSleeping, queuedCount = 0) {
  laptopOnline = !isSleeping;
  if (isSleeping) {
    setWsBadge("sleeping", "Laptop Sleeping (Queued)");
    if (sleepBanner) {
      sleepBanner.textContent =
        queuedCount > 0
          ? `Laptop Sleeping (Queued) — ${queuedCount} pending sync on wake`
          : "Laptop Sleeping (Queued) — Edge AI chat & voice remain active";
      sleepBanner.classList.remove("hidden");
    }
  } else if (sleepBanner) {
    sleepBanner.classList.add("hidden");
  }
}

async function checkRelayHealth() {
  try {
    const res = await fetch("/api/health");
    if (!res.ok) {
      return;
    }
    const data = await res.json();
    if (data && data.laptop_online === false) {
      setSleepMode(true, Number(data.queued_count || 0));
    } else {
      setSleepMode(false, 0);
    }
  } catch {
    // Network offline banner handles browser disconnect
  }
}

function appendMessage(role, text, meta = role === "user" ? "You" : "Sushi", queued = false) {
  const wrapper = document.createElement("div");
  wrapper.className = `msg ${role}`;
  const metaEl = document.createElement("div");
  metaEl.className = "msg-meta";
  metaEl.textContent = meta;
  if (queued) {
    const badge = document.createElement("span");
    badge.className = "msg-badge queued";
    badge.textContent = "Queued for laptop wake";
    metaEl.appendChild(badge);
  }
  const bodyEl = document.createElement("div");
  bodyEl.className = "msg-body";
  bodyEl.textContent = text;
  wrapper.append(metaEl, bodyEl);
  chatFeed.appendChild(wrapper);
  chatFeed.scrollTop = chatFeed.scrollHeight;
  return { wrapper, metaEl, bodyEl };
}

function clearApprovalTimer(requestId) {
  const timerId = approvalTimers.get(requestId);
  if (timerId !== undefined) {
    clearInterval(timerId);
    approvalTimers.delete(requestId);
  }
  const submitTimer = pendingApprovalTimeouts.get(requestId);
  if (submitTimer !== undefined) {
    clearTimeout(submitTimer);
    pendingApprovalTimeouts.delete(requestId);
  }
}

function removeApprovalCard(requestId) {
  clearApprovalTimer(requestId);
  const card = document.getElementById(`approval-${requestId}`);
  if (card) {
    card.remove();
  }
}

function markApprovalExpired(requestId) {
  clearApprovalTimer(requestId);
  const card = document.getElementById(`approval-${requestId}`);
  if (!card) {
    return;
  }
  card.classList.add("expired");
  card.dataset.expired = "1";
  const countdownEl = card.querySelector(".approval-countdown");
  if (countdownEl) {
    countdownEl.textContent = "EXPIRED — FAIL-CLOSED (Not Executed)";
  }
  const actionsEl = card.querySelector(".approval-actions");
  if (actionsEl) {
    actionsEl.querySelectorAll(".btn-approve, .btn-deny").forEach((btn) => {
      btn.disabled = true;
    });
    if (!actionsEl.querySelector(".btn-dismiss")) {
      const dismissBtn = document.createElement("button");
      dismissBtn.type = "button";
      dismissBtn.className = "btn-dismiss";
      dismissBtn.textContent = "Dismiss";
      dismissBtn.addEventListener("click", () => removeApprovalCard(requestId));
      actionsEl.appendChild(dismissBtn);
    }
  }
}

function updateApprovalCountdown(card, requestId, expiresMs) {
  const countdownEl = card.querySelector(".approval-countdown");
  if (!countdownEl) {
    return;
  }
  if (!Number.isFinite(expiresMs)) {
    countdownEl.textContent = "Expires in 120s";
    return;
  }
  const remainingSec = Math.ceil((expiresMs - Date.now()) / 1000);
  if (remainingSec <= 0) {
    markApprovalExpired(requestId);
    return;
  }
  countdownEl.textContent = `Expires in ${remainingSec}s`;
}

async function hydratePendingApprovals() {
  try {
    const res = await fetch("/api/approvals");
    if (!res.ok) {
      return;
    }
    const data = await res.json();
    if (data && Array.isArray(data.approvals)) {
      data.approvals.forEach((ev) => renderApprovalCard(ev));
    }
  } catch {
    // Offline banner or WS reconnect will retry hydration
  }
}

function removeEscalationCard(ticketId) {
  clearApprovalTimer(`esc:${ticketId}`);
  const card = document.getElementById(`escalation-${ticketId}`);
  if (card) {
    card.remove();
  }
}

function markEscalationExpired(ticketId) {
  clearApprovalTimer(`esc:${ticketId}`);
  const card = document.getElementById(`escalation-${ticketId}`);
  if (!card) {
    return;
  }
  card.classList.add("expired");
  card.dataset.expired = "1";
  const countdownEl = card.querySelector(".escalation-countdown");
  if (countdownEl) {
    countdownEl.textContent = "EXPIRED — FAIL-CLOSED (Not Executed)";
  }
  card.querySelectorAll(".btn-retry-hint, .btn-take-over, .btn-abort").forEach((btn) => {
    btn.disabled = true;
  });
}

function updateEscalationCountdown(card, ticketId, expiresMs) {
  const countdownEl = card.querySelector(".escalation-countdown");
  if (!countdownEl) {
    return;
  }
  if (!Number.isFinite(expiresMs)) {
    countdownEl.textContent = "Expires in 120s";
    return;
  }
  const remainingSec = Math.ceil((expiresMs - Date.now()) / 1000);
  if (remainingSec <= 0) {
    markEscalationExpired(ticketId);
    return;
  }
  countdownEl.textContent = `Expires in ${remainingSec}s`;
}

async function hydratePendingEscalations() {
  try {
    const res = await fetch("/api/verifications/pending");
    if (!res.ok) {
      return;
    }
    const data = await res.json();
    if (data && Array.isArray(data.escalations)) {
      data.escalations.forEach((ev) => renderEscalationCard(ev));
    }
  } catch {
    // WS reconnect retries hydration
  }
}

async function sendEscalation(ticketId, decision, hint = "") {
  const card = document.getElementById(`escalation-${ticketId}`);
  if (card && (card.dataset.submitting === "1" || card.dataset.expired === "1")) {
    return;
  }
  if (card) {
    card.dataset.submitting = "1";
    card.querySelectorAll(".btn-retry-hint, .btn-take-over, .btn-abort").forEach((b) => {
      b.disabled = true;
    });
  }
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(
      JSON.stringify({
        type: "escalation_response",
        ticket_id: ticketId,
        decision,
        hint,
      })
    );
    return;
  }
  try {
    const res = await fetch(`/api/verifications/${encodeURIComponent(ticketId)}/respond`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision, hint }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: "Escalation response failed" }));
      appendMessage("error", err.detail || "Escalation response failed", "Verification");
      if (card) {
        delete card.dataset.submitting;
        card.querySelectorAll(".btn-retry-hint, .btn-take-over, .btn-abort").forEach((b) => {
          b.disabled = false;
        });
      }
      return;
    }
    const resolved = await res.json();
    if (resolved.decision === "expired") {
      markEscalationExpired(ticketId);
    } else {
      removeEscalationCard(ticketId);
    }
  } catch {
    appendMessage("error", "Unable to reach Sushi for escalation response.", "Verification");
  }
}

function renderEscalationCard(ev) {
  if (!ev || !ev.ticket_id || !approvalsTray) {
    return;
  }
  if (document.getElementById(`escalation-${ev.ticket_id}`)) {
    return;
  }
  const card = document.createElement("article");
  card.className = "escalation-card";
  card.id = `escalation-${ev.ticket_id}`;

  const header = document.createElement("div");
  header.className = "approval-header";
  const titleGroup = document.createElement("div");
  titleGroup.className = "approval-title-group";
  const badge = document.createElement("span");
  badge.className = "escalation-badge";
  badge.textContent = "VERIFICATION ESCALATED";
  const metaEl = document.createElement("span");
  metaEl.className = "approval-action";
  metaEl.textContent = `Attempt ${ev.attempt || 3} · Tier ${ev.tier_level || 1}`;
  titleGroup.append(badge, metaEl);

  const countdown = document.createElement("span");
  countdown.className = "escalation-countdown";
  header.append(titleGroup, countdown);

  const summary = document.createElement("p");
  summary.className = "approval-summary";
  summary.textContent = String(ev.reason || "Verification halted");

  const detailsEl = document.createElement("details");
  detailsEl.className = "approval-details";
  const detailsSummary = document.createElement("summary");
  detailsSummary.textContent = "Unmet criteria & assumptions";
  const detailsPre = document.createElement("pre");
  detailsPre.className = "approval-details-pre";
  detailsPre.textContent = JSON.stringify(
    {
      task_id: ev.task_id,
      confidence: ev.confidence,
      unmet_criteria: ev.unmet_criteria || [],
      weakest_assumptions: ev.weakest_assumptions || [],
    },
    null,
    2
  );
  detailsEl.append(detailsSummary, detailsPre);

  const hintLabel = document.createElement("label");
  hintLabel.className = "field-label";
  const hintId = `escalation-hint-${ev.ticket_id}`;
  hintLabel.htmlFor = hintId;
  hintLabel.textContent = "Optional retry hint";

  const hintInput = document.createElement("input");
  hintInput.id = hintId;
  hintInput.type = "text";
  hintInput.className = "escalation-hint-input";
  hintInput.placeholder = "Optional hint for Retry with Hint...";

  const actions = document.createElement("footer");
  actions.className = "escalation-actions";

  const retryBtn = document.createElement("button");
  retryBtn.type = "button";
  retryBtn.className = "btn-retry-hint";
  retryBtn.textContent = "Retry with Hint";
  retryBtn.addEventListener("click", () =>
    sendEscalation(ev.ticket_id, "retry_hint", hintInput.value.trim())
  );

  const takeOverBtn = document.createElement("button");
  takeOverBtn.type = "button";
  takeOverBtn.className = "btn-take-over";
  takeOverBtn.textContent = "Take Over";
  takeOverBtn.addEventListener("click", () => sendEscalation(ev.ticket_id, "take_over", ""));

  const abortBtn = document.createElement("button");
  abortBtn.type = "button";
  abortBtn.className = "btn-abort";
  abortBtn.textContent = "Abort";
  abortBtn.addEventListener("click", () => sendEscalation(ev.ticket_id, "abort", ""));

  actions.append(retryBtn, takeOverBtn, abortBtn);
  card.append(header, summary, detailsEl, hintLabel, hintInput, actions);
  approvalsTray.appendChild(card);

  const expiresMs = ev.expires_at ? Date.parse(ev.expires_at) : NaN;
  updateEscalationCountdown(card, ev.ticket_id, expiresMs);
  if (card.dataset.expired !== "1" && Number.isFinite(expiresMs)) {
    const timerId = setInterval(() => {
      if (!document.body.contains(card)) {
        clearApprovalTimer(`esc:${ev.ticket_id}`);
        return;
      }
      updateEscalationCountdown(card, ev.ticket_id, expiresMs);
    }, 1000);
    approvalTimers.set(`esc:${ev.ticket_id}`, timerId);
  }
  approvalsTray.focus();
}

function renderApprovalCard(ev) {
  if (!ev || !ev.request_id) {
    return;
  }
  if (document.getElementById(`approval-${ev.request_id}`)) {
    return;
  }
  const card = document.createElement("div");
  card.className = "approval-card";
  card.id = `approval-${ev.request_id}`;

  const header = document.createElement("div");
  header.className = "approval-header";

  const titleGroup = document.createElement("div");
  titleGroup.className = "approval-title-group";

  const badge = document.createElement("span");
  badge.className = "approval-badge";
  const tierLabel = String(ev.tier || "red").toUpperCase();
  badge.textContent = `${tierLabel} APPROVAL`;

  const actionEl = document.createElement("span");
  actionEl.className = "approval-action";
  actionEl.textContent = String(ev.action || "action");

  titleGroup.append(badge, actionEl);

  const countdown = document.createElement("span");
  countdown.className = "approval-countdown";

  header.append(titleGroup, countdown);

  const summary = document.createElement("p");
  summary.className = "approval-summary";
  summary.textContent = String(ev.summary || "");

  const detailsEl = document.createElement("details");
  detailsEl.className = "approval-details";
  const detailsSummary = document.createElement("summary");
  detailsSummary.textContent = "Target & details";
  const detailsPre = document.createElement("pre");
  detailsPre.className = "approval-details-pre";
  try {
    detailsPre.textContent = JSON.stringify(ev.details || {}, null, 2);
  } catch {
    detailsPre.textContent = String(ev.details || "");
  }
  detailsEl.append(detailsSummary, detailsPre);

  const actions = document.createElement("div");
  actions.className = "approval-actions";

  const approveBtn = document.createElement("button");
  approveBtn.type = "button";
  approveBtn.className = "btn-approve";
  approveBtn.textContent = "Approve";
  approveBtn.addEventListener("click", () => sendApproval(ev.request_id, "approve"));

  const denyBtn = document.createElement("button");
  denyBtn.type = "button";
  denyBtn.className = "btn-deny";
  denyBtn.textContent = "Deny";
  denyBtn.addEventListener("click", () => sendApproval(ev.request_id, "deny"));

  actions.append(approveBtn, denyBtn);
  card.append(header, summary, detailsEl, actions);
  approvalsTray.appendChild(card);

  const expiresMs = ev.expires_at ? Date.parse(ev.expires_at) : NaN;
  updateApprovalCountdown(card, ev.request_id, expiresMs);
  if (card.dataset.expired !== "1" && Number.isFinite(expiresMs)) {
    const timerId = setInterval(() => {
      if (!document.body.contains(card)) {
        clearApprovalTimer(ev.request_id);
        return;
      }
      updateApprovalCountdown(card, ev.request_id, expiresMs);
    }, 1000);
    approvalTimers.set(ev.request_id, timerId);
  }
  approvalsTray.focus();
}

async function sendApproval(requestId, decision) {
  const card = document.getElementById(`approval-${requestId}`);
  if (card && (card.dataset.submitting === "1" || card.dataset.expired === "1")) {
    return;
  }
  if (card) {
    card.dataset.submitting = "1";
  }
  const buttons = card ? Array.from(card.querySelectorAll(".btn-approve, .btn-deny")) : [];
  buttons.forEach((b) => {
    b.disabled = true;
  });
  if (ws && ws.readyState === WebSocket.OPEN) {
    const prevTimer = pendingApprovalTimeouts.get(requestId);
    if (prevTimer !== undefined) {
      clearTimeout(prevTimer);
    }
    const recoveryTimer = setTimeout(() => {
      pendingApprovalTimeouts.delete(requestId);
      const curCard = document.getElementById(`approval-${requestId}`);
      if (!curCard || curCard.dataset.expired === "1" || curCard.dataset.submitting !== "1") {
        return;
      }
      unlockApprovalCard(curCard);
      hydratePendingApprovals();
    }, 5000);
    pendingApprovalTimeouts.set(requestId, recoveryTimer);
    ws.send(
      JSON.stringify({
        type: "approval_response",
        request_id: requestId,
        decision,
      })
    );
    return;
  }
  try {
    const res = await fetch(`/api/approvals/${encodeURIComponent(requestId)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: "Approval request failed" }));
      appendMessage("error", err.detail || "Approval request failed", "Approval");
      unlockApprovalCard(card);
      return;
    }
    const resolved = await res.json();
    if (resolved.status === "expired") {
      markApprovalExpired(requestId);
    } else {
      removeApprovalCard(requestId);
    }
    appendMessage("assistant", `Action ${resolved.status}: ${requestId}`, "Audit");
  } catch {
    appendMessage("error", "Unable to reach Sushi to submit approval.", "Approval");
    unlockApprovalCard(card);
  }
}

function renderPrivacyBlockedCard(ev) {
  if (!ev || !approvalsTray) {
    return;
  }
  const cardId = `privacy-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`;
  const card = document.createElement("article");
  card.className = "privacy-card";
  card.id = cardId;

  const header = document.createElement("div");
  header.className = "approval-header";
  const badge = document.createElement("span");
  badge.className = "privacy-badge";
  badge.textContent = "PRIVACY GUARD BLOCKED";
  const cats = document.createElement("span");
  cats.className = "approval-action";
  cats.textContent = Array.isArray(ev.categories) ? ev.categories.join(", ") : "sensitive";
  header.append(badge, cats);

  const summary = document.createElement("p");
  summary.className = "approval-summary";
  summary.textContent =
    "Blocked sensitive data from public free-tier LLMs. Review redacted preview and retry safely:";

  const previewPre = document.createElement("pre");
  previewPre.className = "approval-details-pre";
  previewPre.textContent = String(ev.redacted_preview || "");

  const actions = document.createElement("div");
  actions.className = "approval-actions";

  const retryBtn = document.createElement("button");
  retryBtn.type = "button";
  retryBtn.className = "btn-approve";
  retryBtn.textContent = "Retry Redacted";
  retryBtn.addEventListener("click", () => {
    const redactedText = String(ev.redacted_preview || "").trim();
    card.remove();
    if (!redactedText) {
      appendMessage("error", "Nothing left after redaction.", "Privacy");
      return;
    }
    if (ws && ws.readyState === WebSocket.OPEN && laptopOnline) {
      appendMessage("user", redactedText);
      ws.send(
        JSON.stringify({
          type: "user_message",
          session_id: "default",
          text: redactedText,
          profile: profileSelect.value,
        })
      );
    } else {
      sendViaSseFallback(redactedText, profileSelect.value);
    }
  });

  const cancelBtn = document.createElement("button");
  cancelBtn.type = "button";
  cancelBtn.className = "btn-deny";
  cancelBtn.textContent = "Cancel";
  cancelBtn.addEventListener("click", () => card.remove());

  actions.append(retryBtn, cancelBtn);
  card.append(header, summary, previewPre, actions);
  approvalsTray.appendChild(card);
  approvalsTray.focus();
}

function connectWebSocket() {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    return;
  }
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  setWsBadge("connecting", "Connecting");
  ws = new WebSocket(`${proto}//${location.host}/ws`);

  ws.addEventListener("open", () => {
    reconnectDelay = 1000;
    setSleepMode(false, 0);
    setWsBadge("online", "Online");
    hydratePendingApprovals();
    hydratePendingEscalations();
  });

  ws.addEventListener("close", (event) => {
    clearPendingApprovalSubmits();
    if (laptopOnline) {
      setWsBadge("offline", "Disconnected");
    }
    if (event.code === 4401) {
      showLogin("Session expired. Please unlock again.");
      return;
    }
    if (event.code === 4429) {
      showLogin("Too many failed attempts. Wait 5 minutes before retrying.");
      return;
    }
    checkRelayHealth();
    setTimeout(() => {
      if (!appView.classList.contains("hidden")) {
        reconnectDelay = Math.min(reconnectDelay * 2, 15000);
        connectWebSocket();
      }
    }, reconnectDelay);
  });

  ws.addEventListener("message", (event) => {
    let data;
    try {
      data = JSON.parse(event.data);
    } catch {
      appendMessage("error", "Received malformed frame from server.", "Socket");
      return;
    }
    if (data.type === "relay_status") {
      if (data.laptop_online === false) {
        setSleepMode(true, Number(data.queued_count || 0));
      } else {
        setSleepMode(false, 0);
      }
    } else if (data.type === "assistant_chunk") {
      let bodyEl = streamingBubbles.get(data.message_id);
      if (!bodyEl) {
        bodyEl = appendMessage("assistant", "", `Sushi (${data.provider})`).bodyEl;
        streamingBubbles.set(data.message_id, bodyEl);
      }
      bodyEl.textContent += data.delta;
      chatFeed.scrollTop = chatFeed.scrollHeight;
    } else if (data.type === "assistant_done") {
      const bodyEl = streamingBubbles.get(data.message_id);
      if (bodyEl) {
        bodyEl.textContent = data.full_text;
        streamingBubbles.delete(data.message_id);
      } else {
        appendMessage("assistant", data.full_text, `Sushi (${data.provider})`);
      }
    } else if (data.type === "approval_request") {
      renderApprovalCard(data);
    } else if (data.type === "approval_resolved") {
      if (data.status === "expired") {
        markApprovalExpired(data.request_id);
      } else {
        removeApprovalCard(data.request_id);
      }
      appendMessage("assistant", `Action ${data.status}: ${data.request_id}`, "Audit");
    } else if (data.type === "verification_failed") {
      const reasons = Array.isArray(data.discrepancies) ? data.discrepancies.join("; ") : "";
      appendMessage(
        "error",
        `Verification ${data.status || "failed"} (${data.attempts_used || 1} attempt(s)): ${reasons || data.task_id}`,
        "Verification"
      );
    } else if (data.type === "verification_escalated") {
      renderEscalationCard(data);
    } else if (data.type === "escalation_resolved") {
      if (data.decision === "expired") {
        markEscalationExpired(data.ticket_id);
      } else {
        removeEscalationCard(data.ticket_id);
      }
      appendMessage("assistant", `Escalation ${data.decision}: ${data.ticket_id}`, "Verification");
    } else if (data.type === "user_control_changed") {
      appendMessage(
        "assistant",
        `Desktop control state: ${data.state} (${data.reason || "user"})`,
        "Control"
      );
    } else if (data.type === "privacy_blocked") {
      renderPrivacyBlockedCard(data);
    } else if (data.type === "skill_draft_proposed") {
      appendMessage(
        "assistant",
        `Learned skill draft '${data.skill_name}' passed security scan and awaits Red approval.`,
        "SkillDistiller"
      );
    } else if (data.type === "urgent_call_status") {
      appendMessage(
        "assistant",
        `Urgent alert (${data.tier}): ${data.status} [${data.alert_id}]`,
        "Alerts"
      );
    } else if (data.type === "morning_brief") {
      appendMessage("assistant", String(data.text || ""), "Morning Brief");
    } else if (data.type === "error") {
      if (data.details && data.details.message_id) {
        streamingBubbles.delete(data.details.message_id);
      } else {
        streamingBubbles.clear();
      }
      appendMessage("error", data.message || "Request error", "Error");
    }
  });
}

loginForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  loginError.classList.add("hidden");
  const secret = secretInput.value;
  try {
    const res = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ secret }),
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({ detail: "Login failed" }));
      showLogin(body.detail || "Invalid secret");
      return;
    }
    secretInput.value = "";
    showApp();
  } catch {
    showLogin("Network error reaching Sushi server.");
  }
});

logoutBtn.addEventListener("click", async () => {
  try {
    await fetch("/api/auth/logout", { method: "POST" });
  } catch {
    // Still lock the local UI even when offline
  }
  if (ws) {
    ws.close();
  }
  showLogin();
});

async function sendViaSseFallback(text, profile) {
  const idempotencyKey =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  const userBubble = appendMessage("user", text, "You", !laptopOnline);
  const res = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      session_id: "default",
      text,
      profile,
      idempotency_key: idempotencyKey,
    }),
  });
  if (res.status === 429) {
    appendMessage("error", "Offline queue is full (100 items max). Wake laptop to drain.", "Queue");
    return;
  }
  if (!res.ok || !res.body) {
    const err = await res.json().catch(() => ({ detail: "Chat request failed" }));
    appendMessage("error", err.detail || "Chat request failed", "Chat");
    return;
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let assistantEl = null;

  const handleSseBlock = (block) => {
    let eventName = "message";
    const dataLines = [];
    for (const line of block.split(/\r?\n/)) {
      if (line.startsWith("event:")) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trim());
      }
    }
    if (dataLines.length === 0) {
      return;
    }
    let parsed;
    try {
      parsed = JSON.parse(dataLines.join("\n"));
    } catch {
      return;
    }
    if (eventName === "queued") {
      setSleepMode(true);
      if (!userBubble.metaEl.querySelector(".msg-badge.queued")) {
        const badge = document.createElement("span");
        badge.className = "msg-badge queued";
        badge.textContent = "Queued for laptop wake";
        userBubble.metaEl.appendChild(badge);
      }
    } else if (eventName === "chunk") {
      if (!assistantEl) {
        assistantEl = appendMessage(
          "assistant",
          "",
          `Sushi (${parsed.provider || "relay"})`
        ).bodyEl;
      }
      assistantEl.textContent += parsed.delta || "";
      chatFeed.scrollTop = chatFeed.scrollHeight;
    } else if (eventName === "done") {
      if (assistantEl) {
        assistantEl.textContent = parsed.full_text || assistantEl.textContent;
      } else {
        appendMessage(
          "assistant",
          parsed.full_text || "",
          `Sushi (${parsed.provider || "relay"})`,
          Boolean(parsed.queued)
        );
      }
    } else if (eventName === "privacy_blocked") {
      renderPrivacyBlockedCard(parsed);
    } else if (eventName === "error") {
      appendMessage("error", parsed.message || "Sleep relay error", "Relay");
    }
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) {
      break;
    }
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split(/\r?\n\r?\n/);
    buffer = parts.pop() || "";
    for (const part of parts) {
      if (part.trim()) {
        handleSseBlock(part);
      }
    }
  }
  if (buffer.trim()) {
    handleSseBlock(buffer);
  }
}

composerForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = messageInput.value.trim();
  if (!text) {
    return;
  }
  messageInput.value = "";
  if (ws && ws.readyState === WebSocket.OPEN && laptopOnline) {
    appendMessage("user", text);
    ws.send(
      JSON.stringify({
        type: "user_message",
        session_id: "default",
        text,
        profile: profileSelect.value,
      })
    );
    return;
  }
  try {
    await sendViaSseFallback(text, profileSelect.value);
    hydratePendingApprovals();
  } catch {
    appendMessage("error", "Unable to reach Sushi or edge relay.", "Network");
  }
});

function filenameForMime(mime) {
  const low = (mime || "").toLowerCase();
  if (low.includes("mp4") || low.includes("aac")) {
    return "voice.m4a";
  }
  if (low.includes("ogg")) {
    return "voice.ogg";
  }
  if (low.includes("wav")) {
    return "voice.wav";
  }
  return "voice.webm";
}

function pickSupportedMime() {
  if (typeof MediaRecorder === "undefined") {
    return null;
  }
  if (typeof MediaRecorder.isTypeSupported !== "function") {
    return { mime: "", filename: "voice.m4a" };
  }
  const candidates = [
    ["audio/webm;codecs=opus", "voice.webm"],
    ["audio/mp4", "voice.m4a"],
    ["audio/ogg;codecs=opus", "voice.ogg"],
  ];
  for (const [mime, filename] of candidates) {
    if (MediaRecorder.isTypeSupported(mime)) {
      return { mime, filename };
    }
  }
  return { mime: "", filename: "voice.m4a" };
}

micBtn.addEventListener("click", async () => {
  if (mediaRecorder && mediaRecorder.state === "recording") {
    mediaRecorder.stop();
    micBtn.classList.remove("recording");
    return;
  }
  const picked = pickSupportedMime();
  if (!picked || !navigator.mediaDevices) {
    appendMessage("error", "Voice recording is unavailable in this browser.", "Voice");
    return;
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    audioChunks = [];
    mediaRecorder = picked.mime
      ? new MediaRecorder(stream, { mimeType: picked.mime })
      : new MediaRecorder(stream);
    mediaRecorder.addEventListener("dataavailable", (evt) => {
      if (evt.data.size > 0) {
        audioChunks.push(evt.data);
      }
    });
    mediaRecorder.addEventListener("stop", async () => {
      stream.getTracks().forEach((t) => t.stop());
      const actualMime = mediaRecorder.mimeType || picked.mime || "audio/mp4";
      const uploadName = picked.mime ? picked.filename : filenameForMime(actualMime);
      const blob = new Blob(audioChunks, { type: actualMime });
      if (blob.size === 0) {
        appendMessage("error", "No audio captured. Hold slightly longer.", "Voice");
        return;
      }
      const form = new FormData();
      form.append("file", blob, uploadName);
      micBtn.disabled = true;
      try {
        const res = await fetch("/api/voice", { method: "POST", body: form });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: "Voice upload failed" }));
          appendMessage("error", err.detail || "Voice upload failed", "Voice");
          return;
        }
        const data = await res.json();
        if (data.queued) {
          setSleepMode(true);
        }
        if (data.text) {
          messageInput.value = messageInput.value
            ? `${messageInput.value} ${data.text}`
            : data.text;
          messageInput.focus();
        }
      } catch {
        appendMessage("error", "Network error uploading voice note.", "Voice");
      } finally {
        micBtn.disabled = false;
      }
    });
    mediaRecorder.start();
    micBtn.classList.add("recording");
  } catch (err) {
    appendMessage("error", `Mic error: ${err.message || err}`, "Voice");
  }
});

(async function boot() {
  try {
    const res = await fetch("/api/auth/me");
    if (res.ok) {
      showApp();
    } else {
      showLogin();
    }
  } catch {
    showLogin();
  }
})();
