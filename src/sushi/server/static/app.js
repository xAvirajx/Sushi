const loginView = document.getElementById("login-view");
const appView = document.getElementById("app-view");
const loginForm = document.getElementById("login-form");
const secretInput = document.getElementById("secret-input");
const loginError = document.getElementById("login-error");
const logoutBtn = document.getElementById("logout-btn");
const wsStatus = document.getElementById("ws-status");
const offlineBanner = document.getElementById("offline-banner");
const chatFeed = document.getElementById("chat-feed");
const approvalsTray = document.getElementById("approvals-tray");
const composerForm = document.getElementById("composer-form");
const messageInput = document.getElementById("message-input");
const profileSelect = document.getElementById("profile-select");
const micBtn = document.getElementById("mic-btn");

let ws = null;
let reconnectDelay = 1000;
let mediaRecorder = null;
let audioChunks = [];
const streamingBubbles = new Map();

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
  connectWebSocket();
}

function setWsBadge(state, label) {
  wsStatus.className = `status-pill ${state}`;
  wsStatus.textContent = label;
}

function appendMessage(role, text, meta = role === "user" ? "You" : "Sushi") {
  const wrapper = document.createElement("div");
  wrapper.className = `msg ${role}`;
  const metaEl = document.createElement("div");
  metaEl.className = "msg-meta";
  metaEl.textContent = meta;
  const bodyEl = document.createElement("div");
  bodyEl.className = "msg-body";
  bodyEl.textContent = text;
  wrapper.append(metaEl, bodyEl);
  chatFeed.appendChild(wrapper);
  chatFeed.scrollTop = chatFeed.scrollHeight;
  return bodyEl;
}

function renderApprovalCard(ev) {
  if (document.getElementById(`approval-${ev.request_id}`)) {
    return;
  }
  const card = document.createElement("div");
  card.className = "approval-card";
  card.id = `approval-${ev.request_id}`;

  const header = document.createElement("div");
  header.className = "approval-header";
  header.textContent = `${ev.tier.toUpperCase()} APPROVAL · ${ev.action}`;

  const summary = document.createElement("p");
  summary.className = "approval-summary";
  summary.textContent = ev.summary;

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
  card.append(header, summary, actions);
  approvalsTray.appendChild(card);
}

function sendApproval(requestId, decision) {
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    return;
  }
  ws.send(
    JSON.stringify({
      type: "approval_response",
      request_id: requestId,
      decision,
    })
  );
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
    setWsBadge("online", "Online");
  });

  ws.addEventListener("close", (event) => {
    setWsBadge("offline", "Disconnected");
    if (event.code === 4401) {
      showLogin("Session expired. Please unlock again.");
      return;
    }
    if (event.code === 4429) {
      showLogin("Too many failed attempts. Wait 5 minutes before retrying.");
      return;
    }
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
    if (data.type === "assistant_chunk") {
      let bodyEl = streamingBubbles.get(data.message_id);
      if (!bodyEl) {
        bodyEl = appendMessage("assistant", "", `Sushi (${data.provider})`);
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
      const card = document.getElementById(`approval-${data.request_id}`);
      if (card) {
        card.remove();
      }
      appendMessage("assistant", `Action ${data.status}: ${data.request_id}`, "Audit");
    } else if (data.type === "error") {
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

composerForm.addEventListener("submit", (e) => {
  e.preventDefault();
  const text = messageInput.value.trim();
  if (!text || !ws || ws.readyState !== WebSocket.OPEN) {
    return;
  }
  appendMessage("user", text);
  ws.send(
    JSON.stringify({
      type: "user_message",
      session_id: "default",
      text,
      profile: profileSelect.value,
    })
  );
  messageInput.value = "";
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
