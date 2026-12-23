const loginView = document.getElementById("login-view");
const appView = document.getElementById("app-view");
const loginForm = document.getElementById("login-form");
const secretInput = document.getElementById("secret-input");
const loginError = document.getElementById("login-error");
const logoutBtn = document.getElementById("logout-btn");
const wsStatus = document.getElementById("ws-status");
const offlineBanner = document.getElementById("offline-banner");
const sleepBanner = document.getElementById("sleep-banner");
const userControlBanner = document.getElementById("user-control-banner");
const priorityAlertsStrip = document.getElementById("priority-alerts-strip");
const streamLockBadge = document.getElementById("stream-lock-badge");
const streamConductorState = document.getElementById("stream-conductor-state");
const chatFeed = document.getElementById("chat-feed");
const approvalsTray = document.getElementById("approvals-tray");
const composerForm = document.getElementById("composer-form");
const messageInput = document.getElementById("message-input");
const profileSelect = document.getElementById("profile-select");
const micBtn = document.getElementById("mic-btn");
const pLockVerifyBtn = document.getElementById("p-lock-verify");
const pLockCriticalBtn = document.getElementById("p-lock-critical");
const pLockDryRunBtn = document.getElementById("p-lock-dryrun");
const rhinoClearBtn = document.getElementById("rhino-clear-btn");

let ws = null;
let reconnectDelay = 1000;
let laptopOnline = true;
let mediaRecorder = null;
let audioChunks = [];
const streamingBubbles = new Map();
const turnTraces = new Map();
const approvalTimers = new Map();
const pendingApprovalTimeouts = new Map();

const MAX_MOUNTED_BLOCKS = 30;
let opBlockSeq = 0;
const archivedBlocks = [];
let streamAutoFollow = true;
let pausedBufferedCount = 0;
let pausedTimestamp = "";
const pendingChunkDeltas = new Map();
let chunkRafId = null;
let briefUnreadCount = 0;
let orchestraUnreadCount = 0;
let activeOrchestraRunId = "";
let activeOrchestraAttempt = 1;
let activeOrchestraMaxAttempts = 3;
let lastActiveOrchestraStage = "research";
let activeInspectorTab = "orchestra";
let activeOpsSubtab = "roster";
let selectedInboxMessageId = "";
let chordPendingG = false;
let chordTimer = null;
let liveVoiceWs = null;
let liveVoiceActive = false;
let liveVoiceMode = "off";
let liveVoiceOutputCtx = null;
let liveVoiceOutputSampleRate = 24000;
let liveVoiceNextPlayTime = 0;
let liveVoiceOutputSources = [];
let skydiveActive = false;
let skydiveState = "IDLE";
let skydiveInputMode = "voice";
let skydiveSilentOverlay = false;
let liveVoiceMicActive = false;
let liveVoiceScreenShare = false;
let liveVoiceStream = null;
let liveVoiceAudioCtx = null;
let liveVoiceSourceNode = null;
let liveVoiceWorkletNode = null;
let liveVoiceScriptNode = null;
let liveVoiceAnalyser = null;
let liveVoiceTimeDomainBuf = null;
let voiceCanvasRafId = null;
let voiceCanvasLastDrawMs = 0;
const voiceRollingRms = new Array(64).fill(0);
const rssSparkHistory = [];
let rssTargetMb = 1024;
let rssMaxMb = 1536;
let missionClockTimerId = null;
let missionStartMs = 0;
let pLockVerify = false;
let pLockCritical = false;
let pLockDryRun = false;
let peekOverlayOpen = false;
let lastPeekReturnEl = null;
let hinglishHoldTimer = null;
let bargeCutFlashTimer = null;
const MAX_VOICE_LOG_ENTRIES = 40;
let voiceOverlayActive = false;
let voiceFadeTimer = null;
const voiceControlMap = new Map();
let cockpitControlsApi = null;
let activeTurnId = "";
let sessionContextChars = 0;
let sessionOutputTokens = 0;
let sessionTotalCostInr = 0;
let lastTurnLatencyMs = 0;
let workspaceDrawerOpen = false;
let liveLyricsProvisionalEl = null;
let manualBarExpanded = false;
let barDismissedToCompact = false;

function hasActiveBarContent() {
  const hasMessages = Boolean(chatFeed && chatFeed.children && chatFeed.children.length > 0);
  const hasApprovals = Boolean(approvalsTray && approvalsTray.children && approvalsTray.children.length > 0);
  const lyricsPanel = document.getElementById("live-lyrics-panel");
  const hasLyrics = Boolean(lyricsPanel && lyricsPanel.classList && !lyricsPanel.classList.contains("hidden"));
  const hudGrid = document.getElementById("hud-tile-grid");
  const hasHud = Boolean(hudGrid && hudGrid.classList && !hudGrid.classList.contains("hidden"));
  return hasMessages || hasApprovals || hasLyrics || hasHud;
}

function toggleClass(el, cls, force) {
  if (!el || !el.classList) {
    return;
  }
  if (typeof el.classList.toggle === "function") {
    el.classList.toggle(cls, force);
  } else if (force) {
    el.classList.add(cls);
  } else {
    el.classList.remove(cls);
  }
}

function syncBarExpandState(opts = {}) {
  const useTransition = Boolean(opts && opts.useTransition);
  const shouldExpand = Boolean(manualBarExpanded || (!barDismissedToCompact && hasActiveBarContent()));
  const applyDom = () => {
    if (appView) {
      toggleClass(appView, "is-compact", !shouldExpand);
      if (appView.dataset) {
        appView.dataset.barState = shouldExpand ? "expanded" : "compact";
      }
    }
    const expandRegion = document.getElementById("bar-expand-region");
    if (expandRegion) {
      toggleClass(expandRegion, "hidden", !shouldExpand);
    }
    const expandedControls = document.getElementById("expanded-bar-controls");
    if (expandedControls) {
      toggleClass(expandedControls, "hidden", !shouldExpand);
    }
    const expandBtn = document.getElementById("bar-expand-btn");
    if (expandBtn && typeof expandBtn.setAttribute === "function") {
      expandBtn.setAttribute("aria-expanded", shouldExpand ? "true" : "false");
    }
  };
  if (
    useTransition &&
    typeof document !== "undefined" &&
    typeof document.startViewTransition === "function" &&
    !prefersReducedMotion()
  ) {
    try {
      document.startViewTransition(applyDom);
      return;
    } catch {
      // Fallback to direct DOM update
    }
  }
  applyDom();
}

function prefersReducedMotion() {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

function animateSpring(el, keyframes, options = {}) {
  if (!el || typeof el.animate !== "function" || prefersReducedMotion()) {
    return null;
  }
  try {
    return el.animate(keyframes, {
      duration: options.duration || 280,
      easing: options.easing || "cubic-bezier(0.22, 1, 0.36, 1)",
      fill: options.fill || "none",
    });
  } catch {
    return null;
  }
}

function formatCompactCount(val) {
  const n = Math.max(0, Number(val) || 0);
  if (n >= 1000) {
    return `${(n / 1000).toFixed(1)}k`;
  }
  return String(Math.round(n));
}

function updateTelemetryMeter(metrics = {}) {
  const pill = document.getElementById("telemetry-meter-pill");
  if (!pill) {
    return;
  }
  const ctxTok = Number.isFinite(Number(metrics.context_tokens))
    ? Math.max(0, Math.round(Number(metrics.context_tokens)))
    : Math.max(0, Math.round(sessionContextChars / 4));
  const outTok = Number.isFinite(Number(metrics.output_tokens))
    ? Math.max(0, Math.round(Number(metrics.output_tokens)))
    : sessionOutputTokens;
  if (Number.isFinite(Number(metrics.output_tokens))) {
    sessionOutputTokens = Math.max(sessionOutputTokens, outTok);
  }
  if (Number.isFinite(Number(metrics.cost_inr))) {
    sessionTotalCostInr = Math.max(0, Number(metrics.cost_inr));
  }
  if (Number.isFinite(Number(metrics.latency_ms))) {
    lastTurnLatencyMs = Math.max(0, Math.round(Number(metrics.latency_ms)));
  }
  const costStr = sessionTotalCostInr > 0 ? `₹${sessionTotalCostInr.toFixed(2)}` : "₹0";
  pill.textContent = `${formatCompactCount(ctxTok)} ctx · ${formatCompactCount(sessionOutputTokens)} tok · ${costStr} · ${lastTurnLatencyMs}ms`;
}

function syncContextualStopButton(isTurnBusy = Boolean(activeTurnId)) {
  const emergencyBtn = document.getElementById("emergency-stop-btn");
  if (!emergencyBtn) {
    return;
  }
  const activeVoiceOrSky = Boolean(
    isTurnBusy ||
      liveVoiceActive ||
      skydiveActive ||
      (micBtn && micBtn.classList && micBtn.classList.contains("recording"))
  );
  emergencyBtn.classList.toggle("hidden", !activeVoiceOrSky);
}

function syncTurnActivityUi(stage, turnId = "") {
  const stageUpper = String(stage || "IDLE").toUpperCase();
  const isBusy = stageUpper === "ROUTING" || stageUpper === "THINKING" || stageUpper === "ACTING" || stageUpper === "VERIFYING";
  if (isBusy && turnId) {
    activeTurnId = String(turnId);
  } else if (stageUpper === "DONE" || stageUpper === "ERROR" || stageUpper === "IDLE") {
    activeTurnId = "";
  }
  const stagePill = document.getElementById("active-stage-pill");
  const stageText = document.getElementById("active-stage-text");
  if (stagePill && stageText) {
    stagePill.classList.remove("is-thinking", "is-acting", "is-done", "is-error");
    if (stageUpper === "ROUTING" || stageUpper === "THINKING") {
      stagePill.classList.add("is-thinking");
      stageText.textContent = stageUpper === "ROUTING" ? "Starting" : "Thinking";
    } else if (stageUpper === "ACTING" || stageUpper === "VERIFYING") {
      stagePill.classList.add("is-acting");
      stageText.textContent = stageUpper === "ACTING" ? "Working" : "Checking";
    } else if (stageUpper === "DONE") {
      stagePill.classList.add("is-done");
      stageText.textContent = "Ready";
    } else if (stageUpper === "ERROR") {
      stagePill.classList.add("is-error");
      stageText.textContent = "Stopped";
    } else {
      stageText.textContent = "Ready";
    }
  }
  const stopBtn = document.getElementById("turn-stop-btn");
  if (stopBtn) {
    stopBtn.classList.toggle("hidden", !isBusy);
  }
  syncContextualStopButton(isBusy);
}

function syncDrawerUnreadDot() {
  const dot = document.getElementById("drawer-unread-dot");
  if (dot) {
    dot.classList.toggle("hidden", briefUnreadCount === 0 && orchestraUnreadCount === 0);
  }
}

const UI_ACCENT_LABELS = {
  teal: "Teal",
  rust: "Rust",
  obsidian: "Obsidian",
  cobalt: "Cobalt",
  sage: "Sage",
  cyber: "Cyber",
};

const UI_ACCENT_META_COLORS = {
  teal: "#0A1A1E",
  rust: "#1C100C",
  obsidian: "#0F1115",
  cobalt: "#0B1426",
  sage: "#0C1A14",
  cyber: "#0A0C1C",
};

const ACCENT_SUGGESTIONS = {
  teal: "rust",
  rust: "cobalt",
  obsidian: "sage",
  cobalt: "rust",
  sage: "cyber",
  cyber: "teal",
};

function pickAlternativeAccent(activeAccent) {
  const key = String(activeAccent || "teal").toLowerCase();
  const preferred = ACCENT_SUGGESTIONS[key];
  if (preferred && preferred !== key && UI_ACCENT_LABELS[preferred]) {
    return preferred;
  }
  const fallback = Object.keys(UI_ACCENT_LABELS).find((name) => name !== key);
  return fallback || "cobalt";
}

let currentUiTheme = {
  accent: "teal",
  appearance: "dark",
  reduce_transparency: false,
};

let developerMode = false;

function isDeveloperMode() {
  return Boolean(developerMode);
}

function humanizeToolStatusJs(rawLine) {
  const clean = String(rawLine || "").replace(/^\s*•\s*/, "").trim();
  const match = clean.match(/^Running\s+([a-z0-9_:-]+)/i) || clean.match(/^Acting:\s*([a-z0-9_:-]+)/i);
  const tool = (match ? match[1] : clean).toLowerCase();
  if (tool.includes("browser_open_url")) return "Opening YouTube…";
  if (tool.includes("youtube_search") || tool.includes("youtube_get_transcript")) return "Reading video summary…";
  if (tool.includes("browser_close_tab")) return "Closing temporary tab…";
  if (tool.includes("whatsapp_desktop_send")) return "Opening WhatsApp…";
  if (tool.includes("desktop_observe") || tool.includes("get_desktop_state")) return "Looking at your screen…";
  if (tool.includes("browser_click")) return "Clicking on the page…";
  if (tool.includes("browser_type")) return "Typing in the browser…";
  if (tool.includes("browser_dom_snapshot") || tool.includes("browser_get_page_info") || tool.includes("browser_screenshot")) {
    return "Reading the web page…";
  }
  if (tool.includes("launch_app")) return "Opening app…";
  if (tool.includes("focus_window")) return "Switching windows…";
  if (tool.includes("delete_file")) return "Preparing file change…";
  if (tool.includes("run_shell")) return "Preparing command…";
  if (tool.includes("wispr_summarize")) return "Summarizing your note…";
  if (tool.includes("memory_save")) return "Saving to memory…";
  if (tool.includes("wait")) return "Waiting a moment…";
  if (clean.includes("…")) return clean;
  return "Working on it…";
}

function humanizeErrorJs(rawMsg) {
  if (isDeveloperMode()) return String(rawMsg || "Request error");
  const text = String(rawMsg || "").trim();
  const low = text.toLowerCase();
  if (low.includes("429") || low.includes("itpm") || low.includes("rate limit") || low.includes("quota")) {
    return "Sushi is busy right now. Try again in a moment or add a backup AI key in Settings.";
  }
  if (low.includes("backgroundunsupported") || low.includes("patternunsupported")) {
    return "That app needs Active Control to click there. Switch modes to let Sushi help.";
  }
  if (low.includes("routerexhausted") || low.includes("all providers failed")) {
    return "Couldn't reach an AI service right now. Check your internet or AI key in Settings.";
  }
  if (low.includes("tool_budget_exceeded")) {
    return "I paused after doing many steps so I don't go too far. Ask me to continue if needed.";
  }
  if (low.includes("approval_timeout") || low.includes("expired")) {
    return "That confirmation timed out, so nothing was changed.";
  }
  if (low.includes("user_control") || low.includes("takeover")) {
    return "Paused — you have control.";
  }
  if (!text) return "Something went wrong. Please try again.";
  return text.replace(/^[A-Z][A-Z0-9_]{3,}:\s*/, "").trim();
}

function formatRemainingTtlJs(seconds) {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  if (mins > 0) return secs > 0 ? `${mins}m ${secs}s` : `${mins}m`;
  return `${secs}s`;
}

function humanizeActionFallback(action, details, fallbackSummary) {
  const act = String(action || "").trim().toLowerCase();
  const src = (details && typeof details === "object" && details.args && typeof details.args === "object")
    ? details.args
    : ((details && typeof details === "object") ? details : {});
  const cleanRecipient = (r) => String(r || "").replace(/^\s*contact\s+info\s+/i, "").trim();

  if (act === "whatsapp_desktop_send" || act === "whatsapp_send") {
    const rawRec = src.recipients;
    const toVal = Array.isArray(rawRec)
      ? rawRec.map(cleanRecipient).filter(Boolean).join(", ")
      : cleanRecipient(rawRec || src.recipient || src.to || "selected contact");
    const msgVal = String(src.message_preview || src.message || src.text || "").replace(/\s+/g, " ").trim().slice(0, 200);
    const fields = [{ label: "To", value: toVal || "selected contact" }];
    if (msgVal) fields.push({ label: "Message", value: `"${msgVal}"` });
    return {
      title: "Send WhatsApp message?",
      summary: msgVal ? `To ${toVal}: "${msgVal}"` : `Send message to ${toVal}`,
      fields,
      primary_label: "Send",
      cancel_label: "Cancel",
    };
  }
  if (act === "delete_file") {
    const p = String(src.path || src.file || "").trim();
    const parts = p.split(/[\\/]/).filter(Boolean);
    const file = parts.length ? parts[parts.length - 1] : p;
    const folder = parts.length > 1 ? parts.slice(0, -1).join("/") : "workspace";
    const fields = [];
    if (file) fields.push({ label: "File", value: file });
    if (folder) fields.push({ label: "Location", value: folder });
    return {
      title: "Delete file?",
      summary: file ? `Delete ${file} from ${folder}` : "Delete the selected file",
      fields,
      primary_label: "Delete",
      cancel_label: "Cancel",
    };
  }
  if (act === "run_shell" || act === "shell") {
    const cmd = String(src.command || src.cmd || "").trim();
    return {
      title: "Run system command?",
      summary: cmd || "Run a system command on this PC",
      fields: cmd ? [{ label: "Command", value: cmd }] : [],
      primary_label: "Run",
      cancel_label: "Cancel",
    };
  }
  if (act === "gmail_send" || act === "send_email") {
    const fields = [];
    if (src.to) fields.push({ label: "To", value: String(src.to) });
    if (src.subject) fields.push({ label: "Subject", value: String(src.subject) });
    if (src.body || src.message) fields.push({ label: "Message", value: `"${String(src.body || src.message).slice(0, 180)}"` });
    return { title: "Send email?", summary: "Send an email", fields, primary_label: "Send", cancel_label: "Cancel" };
  }
  if (act === "github_action") {
    const isMerge = String(src.action || "").toLowerCase().includes("merge");
    const fields = [];
    if (src.repo) fields.push({ label: "Repository", value: String(src.repo) });
    if (src.branch) fields.push({ label: "Branch", value: String(src.branch) });
    return {
      title: isMerge ? "Merge pull request?" : "Publish changes?",
      summary: src.repo ? `Update ${src.repo}` : "Publish repository changes",
      fields,
      primary_label: isMerge ? "Merge" : "Publish",
      cancel_label: "Cancel",
    };
  }
  if (act === "render_deploy") {
    const svc = String(src.service_name || src.service_id || "Your app");
    return {
      title: "Deploy app live?",
      summary: `Deploy ${svc} live`,
      fields: [{ label: "Service", value: svc }],
      primary_label: "Deploy",
      cancel_label: "Cancel",
    };
  }
  const cleanFb = String(fallbackSummary || "").replace(/^Tier\s+\d+\s+/i, "").trim();
  const safeSum = cleanFb && !cleanFb.includes("{") && !cleanFb.includes("None") ? cleanFb : "Please confirm to continue.";
  const pretty = act ? act.replace(/_/g, " ").trim() : "";
  return {
    title: pretty ? `Confirm ${pretty}?` : "Confirm action?",
    summary: safeSum,
    fields: [],
    primary_label: "Allow",
    cancel_label: "Cancel",
  };
}

function applyDeveloperMode(enabled, opts = {}) {
  developerMode = Boolean(enabled);
  const root = document.documentElement;
  if (root) {
    if (typeof root.setAttribute === "function") {
      root.setAttribute("data-developer-mode", developerMode ? "true" : "false");
    }
    if (root.dataset) {
      root.dataset.developerMode = developerMode ? "true" : "false";
    }
  }
  if (!opts || opts.persist !== false) {
    safeWriteLocalPref("sushi_developer_mode", developerMode ? "1" : "0");
  }
  const toggle = document.getElementById("developer-mode-toggle");
  if (toggle) {
    toggle.checked = developerMode;
  }
  if (typeof document.querySelectorAll === "function") {
    document.querySelectorAll(".tool-step-pill").forEach((pill) => {
      const raw = pill.dataset && pill.dataset.rawTool ? pill.dataset.rawTool : pill.textContent;
      if (pill.dataset && !pill.dataset.rawTool) pill.dataset.rawTool = raw;
      pill.textContent = developerMode ? raw : humanizeToolStatusJs(raw);
    });
  }
}

function hydrateDeveloperMode() {
  const saved = safeReadLocalPref("sushi_developer_mode");
  applyDeveloperMode(saved === "1", { persist: false });
}

function safeReadLocalPref(key) {
  try {
    return typeof localStorage !== "undefined" ? localStorage.getItem(key) : null;
  } catch {
    return null;
  }
}

function safeWriteLocalPref(key, value) {
  try {
    if (typeof localStorage !== "undefined") {
      localStorage.setItem(key, String(value));
    }
  } catch {
    // Ignore storage restrictions
  }
}

function applyUiTheme(patch = {}, opts = {}) {
  const persist = Boolean(opts && opts.persist);
  const rawAccent = String(patch.accent || currentUiTheme.accent || "teal").toLowerCase();
  const nextAccent = UI_ACCENT_LABELS[rawAccent] ? rawAccent : "teal";
  const nextAppearance = patch.appearance === "light" || patch.appearance === "dark"
    ? patch.appearance
    : (patch.theme === "light" || patch.theme === "dark" ? patch.theme : currentUiTheme.appearance);
  const nextRt = typeof patch.reduce_transparency === "boolean"
    ? patch.reduce_transparency
    : Boolean(currentUiTheme.reduce_transparency);

  currentUiTheme = {
    accent: nextAccent,
    appearance: nextAppearance,
    reduce_transparency: nextRt,
  };

  const root = document.documentElement;
  if (root) {
    if (typeof root.setAttribute === "function") {
      root.setAttribute("data-accent", nextAccent);
      root.setAttribute("data-theme", nextAppearance);
      root.setAttribute("data-reduce-transparency", nextRt ? "true" : "false");
    }
    if (root.dataset) {
      root.dataset.accent = nextAccent;
      root.dataset.theme = nextAppearance;
      root.dataset.reduceTransparency = nextRt ? "true" : "false";
    }
  }

  safeWriteLocalPref("sushi_accent", nextAccent);
  safeWriteLocalPref("sushi_theme", nextAppearance);
  safeWriteLocalPref("sushi_reduce_transparency", nextRt ? "1" : "0");

  if (typeof document.querySelector === "function") {
    const metaTheme = document.querySelector('meta[name="theme-color"]');
    if (metaTheme && typeof metaTheme.setAttribute === "function") {
      const hex = nextAppearance === "light"
        ? "#F4FBFA"
        : (UI_ACCENT_META_COLORS[nextAccent] || "#0A1A1E");
      metaTheme.setAttribute("content", hex);
    }
  }

  const swatchLabel = document.getElementById("theme-swatch-label");
  if (swatchLabel) {
    swatchLabel.textContent = UI_ACCENT_LABELS[nextAccent];
  }
  const welcomeHint = document.getElementById("welcome-hero-hint");
  if (welcomeHint) {
    const suggested = pickAlternativeAccent(nextAccent);
    welcomeHint.textContent = `Speak naturally, type a quick command, or try saying “switch theme to ${suggested}”.`;
  }
  if (typeof document.querySelectorAll === "function") {
    document.querySelectorAll("[data-accent-choice]").forEach((btn) => {
      const match = btn.dataset && btn.dataset.accentChoice === nextAccent;
      btn.classList.toggle("is-selected", Boolean(match));
      if (typeof btn.setAttribute === "function") {
        btn.setAttribute("aria-pressed", match ? "true" : "false");
      }
    });
  }

  const themeBtn = document.getElementById("theme-toggle-btn");
  if (themeBtn) {
    themeBtn.textContent = nextAppearance === "light" ? "Light" : "Dark";
    themeBtn.setAttribute("aria-pressed", nextAppearance === "light" ? "true" : "false");
  }

  for (const rtId of ["reduce-transparency-toggle", "popover-rt-btn"]) {
    const rtBtn = document.getElementById(rtId);
    if (rtBtn) {
      rtBtn.textContent = nextRt ? "Reduced" : "Full Glass";
      rtBtn.classList.toggle("is-active", nextRt);
      rtBtn.setAttribute("aria-pressed", nextRt ? "true" : "false");
    }
  }

  if (voiceOverlayActive) {
    renderVoiceNumbers();
  }
  if (activeInspectorTab === "voice") {
    drawVoiceRmsFrame(!liveVoiceActive && !liveVoiceMicActive);
  }
  drawWatchdogRssSparkline();

  if (persist && typeof fetch === "function") {
    fetch("/api/ui/theme", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(currentUiTheme),
    }).catch(() => {});
  }
}

async function hydrateUiTheme() {
  if (typeof fetch !== "function") {
    return;
  }
  try {
    const res = await fetch("/api/ui/theme", { credentials: "same-origin" });
    if (!res.ok) {
      return;
    }
    const data = await res.json();
    if (data && data.accent) {
      applyUiTheme(data, { persist: false });
    }
  } catch {
    // Non-fatal offline
  }
}

async function hydrateActionSpeed() {
  const sel = document.getElementById("action-speed-select");
  if (!sel || typeof fetch !== "function") {
    return;
  }
  try {
    const res = await fetch("/api/settings/action-speed", { credentials: "same-origin" });
    if (!res.ok) {
      return;
    }
    const data = await res.json();
    if (data && data.action_speed) {
      sel.value = String(data.action_speed);
    }
  } catch {
    // Ignore when unauthenticated
  }
}

async function hydrateStartupSettings() {
  const scSel = document.getElementById("settings-shortcut-select");
  const loginChk = document.getElementById("start-at-login-toggle");
  const updReadout = document.getElementById("update-status-readout");
  if (typeof fetch !== "function") {
    return;
  }
  try {
    const res = await fetch("/api/settings/startup", { credentials: "same-origin" });
    if (res.ok) {
      const data = await res.json();
      if (scSel && data.hold_to_talk_shortcut) {
        scSel.value = String(data.hold_to_talk_shortcut);
      }
      if (loginChk) {
        loginChk.checked = Boolean(data.start_at_login);
      }
    }
  } catch {
    // Ignore when unauthenticated
  }
  if (updReadout) {
    try {
      const uRes = await fetch("/api/updates/status", { credentials: "same-origin" });
      if (uRes.ok) {
        const uData = await uRes.json();
        if (uData.staged && uData.version) {
          updReadout.textContent = `v${uData.version} ready — installs on quit`;
        } else if (uData.current_version) {
          updReadout.textContent = `v${uData.current_version} · Quit-only updates`;
        }
      }
    } catch {
      // Ignore transient error
    }
  }
}

function updateLiveLyrics(role, text, isFinal) {
  const panel = document.getElementById("live-lyrics-panel");
  const linesEl = document.getElementById("live-lyrics-lines");
  const modeLbl = document.getElementById("live-lyrics-mode-label");
  if (!panel || !linesEl) {
    return;
  }
  const clean = String(text || "").trim();
  if (!clean) {
    return;
  }
  panel.classList.remove("hidden");
  barDismissedToCompact = false;
  syncBarExpandState();
  panel.classList.toggle("is-speaking", role === "assistant");
  if (modeLbl) {
    modeLbl.textContent = role === "assistant" ? "Sushi Speaking" : "Live Jarvis · Listening";
  }
  if (!isFinal) {
    if (!liveLyricsProvisionalEl) {
      linesEl.querySelectorAll(".lyrics-line").forEach((node) => {
        node.classList.remove("is-active");
        node.classList.add("is-past");
      });
      liveLyricsProvisionalEl = document.createElement("div");
      liveLyricsProvisionalEl.className = "lyrics-line is-active";
      linesEl.appendChild(liveLyricsProvisionalEl);
    }
    liveLyricsProvisionalEl.textContent = clean;
  } else {
    if (liveLyricsProvisionalEl) {
      liveLyricsProvisionalEl.textContent = clean;
      liveLyricsProvisionalEl = null;
    } else {
      linesEl.querySelectorAll(".lyrics-line").forEach((node) => {
        node.classList.remove("is-active");
        node.classList.add("is-past");
      });
      const line = document.createElement("div");
      line.className = "lyrics-line is-active";
      line.textContent = clean;
      linesEl.appendChild(line);
      animateSpring(line, [
        { opacity: 0.25, transform: "translateY(10px) scale(0.96)" },
        { opacity: 1, transform: "translateY(0) scale(1)" },
      ]);
    }
  }
  while (linesEl.children.length > 3 && linesEl.firstElementChild) {
    linesEl.firstElementChild.remove();
  }
}

function updateLiveWaveformBars(normLevel) {
  const container = document.getElementById("live-waveform-bars");
  if (!container) {
    return;
  }
  const active = Number(normLevel) > 0.02;
  if (container.classList) {
    container.classList.toggle("is-active", active);
  }
  if (typeof container.setAttribute === "function") {
    container.setAttribute("data-active", active ? "true" : "false");
  }
  const bars = container.querySelectorAll("span, .wave-bar");
  const weights = [0.55, 0.85, 1.0, 0.8, 0.5, 0.7, 0.9, 0.6];
  bars.forEach((bar, idx) => {
    const level = Math.max(0, Math.min(8, Math.round(normLevel * 8 * (weights[idx] || 0.7))));
    if (bar.dataset) {
      bar.dataset.amp = String(level);
    } else if (typeof bar.setAttribute === "function") {
      bar.setAttribute("data-amp", String(level));
    }
  });
}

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
  pendingChunkDeltas.clear();
  if (chunkRafId !== null && typeof cancelAnimationFrame === "function") {
    cancelAnimationFrame(chunkRafId);
  }
  chunkRafId = null;
  streamingBubbles.clear();
  archivedBlocks.length = 0;
  opBlockSeq = 0;
  briefUnreadCount = 0;
  orchestraUnreadCount = 0;
  syncDrawerUnreadDot();
  activeTurnId = "";
  sessionContextChars = 0;
  sessionOutputTokens = 0;
  sessionTotalCostInr = 0;
  lastTurnLatencyMs = 0;
  updateTelemetryMeter();
  syncTurnActivityUi("IDLE", "");
  liveLyricsProvisionalEl = null;
  activeOrchestraRunId = "";
  pausedBufferedCount = 0;
  pausedTimestamp = "";
  stopMissionClock(true);
  resetPLockFlags();
  closePeekOverlay();
  stopTaskInboxPolling();
  cleanupLiveVoiceResources();
  if (approvalsTray) {
    approvalsTray.textContent = "";
  }
  if (priorityAlertsStrip) {
    priorityAlertsStrip.textContent = "";
  }
  if (userControlBanner) {
    userControlBanner.textContent = "";
    userControlBanner.classList.add("hidden");
  }
  if (chatFeed) {
    chatFeed.textContent = "";
  }
  appView.classList.add("hidden");
  if (setupView) {
    setupView.classList.add("hidden");
  }
  loginView.classList.remove("hidden");
  if (errorText) {
    loginError.textContent = errorText;
    loginError.classList.remove("hidden");
  } else {
    loginError.classList.add("hidden");
  }
}

const setupView = document.getElementById("setup-view");
const SETUP_STEP_ORDER = ["welcome", "mic_test", "dry_run", "pick_ai", "shortcut", "practice", "ready"];
let pendingPracticeCommand = "";

function renderSetupStep(stepName) {
  const idx = Math.max(0, SETUP_STEP_ORDER.indexOf(stepName));
  const resolved = SETUP_STEP_ORDER[idx];
  const progressLabel = document.getElementById("setup-progress-label");
  if (progressLabel) {
    progressLabel.textContent = `Step ${idx + 1} of ${SETUP_STEP_ORDER.length}`;
  }
  const stepIds = {
    welcome: "setup-step-welcome",
    mic_test: "setup-step-mic",
    dry_run: "setup-step-dryrun",
    pick_ai: "setup-step-ai",
    shortcut: "setup-step-shortcut",
    practice: "setup-step-practice",
    ready: "setup-step-ready",
  };
  for (const [key, domId] of Object.entries(stepIds)) {
    const node = document.getElementById(domId);
    if (node) {
      node.classList.toggle("hidden", key !== resolved);
    }
  }
}

async function persistSetupState(patch) {
  try {
    await fetch("/api/setup/state", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
  } catch {
    // Ignore transient errors while saving setup progress
  }
}

function showSetup(initialState = {}) {
  loginView.classList.add("hidden");
  appView.classList.add("hidden");
  if (!setupView) {
    showApp();
    return;
  }
  setupView.classList.remove("hidden");
  const shortcutSel = document.getElementById("setup-shortcut-select");
  if (shortcutSel && initialState.hold_to_talk_shortcut) {
    shortcutSel.value = initialState.hold_to_talk_shortcut;
  }
  renderSetupStep(initialState.setup_step || "welcome");
}

function showApp() {
  loginView.classList.add("hidden");
  if (setupView) {
    setupView.classList.add("hidden");
  }
  appView.classList.remove("hidden");
  syncBarExpandState();
  hydrateUiTheme();
  hydrateDeveloperMode();
  hydrateActionSpeed();
  hydrateStartupSettings();
  hydratePendingApprovals();
  hydratePendingEscalations();
  hydratePresenceStatus();
  hydrateFocusGuard();
  hydrateTrustRules();
  hydrateYourAiSettings();
  hydrateByokProviders({ autoPromptIfEmpty: true });
  hydratePendingPlans();
  hydrateLanguageSettings();
  hydratePhoneAccess();
  hydrateTipsAndSpeed();
  hydrateSessions().then(() => loadSessionMessages(activeSessionId));
  startTaskInboxPolling();
  checkRelayHealth().finally(() => connectWebSocket());
  if (pendingPracticeCommand && messageInput) {
    messageInput.value = pendingPracticeCommand;
    pendingPracticeCommand = "";
  }
}

function setWsBadge(state, label) {
  wsStatus.className = `status-pill ${state}`;
  wsStatus.textContent = label;
  if (typeof wsStatus.setAttribute === "function") {
    wsStatus.setAttribute("title", label);
    wsStatus.setAttribute("aria-label", label);
  }
  const flagWs = document.getElementById("flag-ws");
  const flagWsBin = document.getElementById("flag-ws-bin");
  if (flagWs) {
    flagWs.classList.toggle("is-active", state === "online");
  }
  if (flagWsBin) {
    flagWsBin.classList.toggle("is-active", state === "online");
  }
  const linkDatum = document.getElementById("cockpit-link-datum");
  if (linkDatum) {
    linkDatum.classList.remove("is-offline", "is-caution");
    if (state === "online") {
      linkDatum.textContent = "WS OK";
    } else if (state === "sleeping") {
      linkDatum.textContent = "SLEEP";
      linkDatum.classList.add("is-caution");
    } else if (state === "offline") {
      linkDatum.textContent = "OFFLINE";
      linkDatum.classList.add("is-offline");
    } else {
      linkDatum.textContent = "WAIT";
      linkDatum.classList.add("is-caution");
    }
  }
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

function drawWatchdogRssSparkline() {
  const canvas = document.getElementById("watchdog-rss-canvas");
  if (!canvas || typeof canvas.getContext !== "function") {
    return;
  }
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    return;
  }
  const w = Number(canvas.width) || 120;
  const h = Number(canvas.height) || 20;
  let bgCol = "#1F1B17";
  let lineCol = "#7AC98E";
  let refCol = "rgba(234, 177, 67, 0.55)";
  if (typeof getComputedStyle === "function" && document.documentElement) {
    try {
      const cs = getComputedStyle(document.documentElement);
      bgCol = cs.getPropertyValue("--bg-deck").trim() || bgCol;
      lineCol = cs.getPropertyValue("--signal-nominal").trim() || lineCol;
      refCol = cs.getPropertyValue("--signal-caution").trim() || refCol;
    } catch {
      // Use defaults
    }
  }
  ctx.fillStyle = bgCol;
  ctx.fillRect(0, 0, w, h);

  // Target reference line (default 1024 MiB) against hard watchdog cap (default 1536 MiB)
  const safeMax = Number.isFinite(rssMaxMb) && rssMaxMb > 0 ? rssMaxMb : 1536;
  const safeTarget = Number.isFinite(rssTargetMb) && rssTargetMb > 0 ? Math.min(safeMax, rssTargetMb) : 1024;
  const refY = Math.floor(h - (safeTarget / safeMax) * (h - 4) - 2) + 0.5;
  ctx.save();
  ctx.strokeStyle = refCol;
  ctx.lineWidth = 1;
  if (typeof ctx.setLineDash === "function") {
    ctx.setLineDash([2, 2]);
  }
  ctx.beginPath();
  ctx.moveTo(0, refY);
  ctx.lineTo(w, refY);
  ctx.stroke();
  if (typeof ctx.setLineDash === "function") {
    ctx.setLineDash([]);
  }

  if (rssSparkHistory.length > 0) {
    const latest = rssSparkHistory[rssSparkHistory.length - 1];
    const strokeCol = latest > safeTarget ? refCol : lineCol;
    ctx.strokeStyle = strokeCol;
    ctx.fillStyle = strokeCol;
    ctx.lineWidth = 1.5;
    const n = rssSparkHistory.length;
    if (n === 1) {
      const clamped = Math.max(0, Math.min(safeMax, rssSparkHistory[0]));
      const y = Math.round(h - 2 - (clamped / safeMax) * (h - 4));
      ctx.beginPath();
      ctx.moveTo(2, y);
      ctx.lineTo(w - 2, y);
      ctx.stroke();
      ctx.fillRect(w - 6, y - 2, 4, 4);
    } else {
      ctx.beginPath();
      for (let i = 0; i < n; i++) {
        const x = Math.round((i / (n - 1)) * (w - 4)) + 2;
        const clamped = Math.max(0, Math.min(safeMax, rssSparkHistory[i]));
        const y = Math.round(h - 2 - (clamped / safeMax) * (h - 4));
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.stroke();
    }
  }
  ctx.restore();
}

function updateTelemetryStrip(data) {
  const rssEl = document.getElementById("telemetry-rss");
  const cockpitRssEl = document.getElementById("cockpit-rss-datum");
  const modeEl = document.getElementById("telemetry-mode");
  const tasksEl = document.getElementById("telemetry-tasks");
  if (data && Number.isFinite(Number(data.target_ram_mb)) && Number(data.target_ram_mb) > 0) {
    rssTargetMb = Number(data.target_ram_mb);
  }
  if (data && Number.isFinite(Number(data.max_ram_mb)) && Number(data.max_ram_mb) > 0) {
    rssMaxMb = Number(data.max_ram_mb);
  }
  if (data && Number.isFinite(Number(data.rss_mb))) {
    const val = Number(data.rss_mb);
    if (rssEl) {
      rssEl.textContent = `RSS ${val.toFixed(1)} MB`;
    }
    if (cockpitRssEl) {
      cockpitRssEl.textContent = `${val.toFixed(1)} MB`;
    }
    rssSparkHistory.push(val);
    if (rssSparkHistory.length > 32) {
      rssSparkHistory.shift();
    }
    drawWatchdogRssSparkline();
  }
  if (modeEl && data && data.mode) {
    modeEl.textContent = `MODE: ${String(data.mode).toUpperCase()}`;
  }
  if (tasksEl && data) {
    const tasks = Number.isFinite(Number(data.asyncio_tasks)) ? Number(data.asyncio_tasks) : 0;
    const queued = Number.isFinite(Number(data.queued_count)) ? Number(data.queued_count) : 0;
    tasksEl.textContent = `TASKS: ${tasks} · QUEUE: ${queued}`;
  }
}

async function checkRelayHealth() {
  let data = null;
  try {
    const res = await fetch("/api/health");
    if (!res.ok) {
      return;
    }
    data = await res.json();
  } catch {
    // Network offline banner handles browser disconnect
    return;
  }
  updateTelemetryStrip(data);
  if (data && data.laptop_online === false) {
    setSleepMode(true, Number(data.queued_count || 0));
  } else {
    setSleepMode(false, 0);
  }
}

function formatClockTime() {
  const now = new Date();
  const hh = String(now.getHours()).padStart(2, "0");
  const mm = String(now.getMinutes()).padStart(2, "0");
  const ss = String(now.getSeconds()).padStart(2, "0");
  return `${hh}:${mm}:${ss}`;
}

function renderMissionClock(elapsedMs) {
  const clockEl = document.getElementById("cockpit-mission-clock");
  if (!clockEl) {
    return;
  }
  const totalSec = Math.max(0, elapsedMs / 1000);
  const mins = Math.floor(totalSec / 60);
  const secs = Math.floor(totalSec % 60);
  const tenths = Math.floor((totalSec * 10) % 10);
  clockEl.textContent = `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}.${tenths}`;
}

function startMissionClock() {
  if (missionClockTimerId !== null) {
    return;
  }
  missionStartMs = Date.now();
  renderMissionClock(0);
  missionClockTimerId = setInterval(() => {
    renderMissionClock(Date.now() - missionStartMs);
  }, 100);
}

function stopMissionClock(resetZero = false) {
  if (missionClockTimerId !== null) {
    clearInterval(missionClockTimerId);
    missionClockTimerId = null;
  }
  if (resetZero) {
    renderMissionClock(0);
  }
}

function syncPyramidTier(tierKey) {
  const bar = document.getElementById("pyramid-step-bar");
  if (!bar) {
    return;
  }
  const target = String(tierKey || "T1").toUpperCase();
  bar.querySelectorAll(".pyramid-step").forEach((step) => {
    step.classList.toggle("is-active", String(step.dataset.tier || "").toUpperCase() === target);
  });
}

function syncTp7RecordLamp() {
  const lamp = document.getElementById("tp7-rec-lamp");
  const badge = document.getElementById("tp7-mode-badge");
  const isRec = Boolean(
    liveVoiceActive ||
      liveVoiceMicActive ||
      (mediaRecorder && mediaRecorder.state === "recording")
  );
  if (lamp) {
    lamp.classList.toggle("is-hot", isRec);
  }
  if (badge) {
    const oneShotActive = Boolean(mediaRecorder && mediaRecorder.state === "recording");
    badge.textContent = liveVoiceActive ? "Live Voice" : (oneShotActive ? "One-Shot" : "Command");
    badge.classList.toggle("is-dict", isRec);
  }
}

function updateGlanceStrip(committedText, provisionalText, stageName) {
  const committedEl = document.getElementById("transcript-committed");
  const provisionalEl = document.getElementById("transcript-provisional");
  if (committedEl && committedText) {
    committedEl.textContent = String(committedText);
  }
  if (provisionalEl && provisionalText) {
    provisionalEl.textContent = String(provisionalText);
  }
  if (stageName) {
    const target = String(stageName).toUpperCase();
    if (target === "PLAN") {
      syncPyramidTier(profileSelect && profileSelect.value === "reasoning" ? "T2" : "T1");
      startMissionClock();
    } else if (target === "VERIFY") {
      syncPyramidTier("T3");
      startMissionClock();
    } else if (target === "GATE" || target === "USER_CONTROL") {
      syncPyramidTier("T4");
    } else if (target === "IDLE") {
      syncPyramidTier("T1");
      stopMissionClock(false);
    }
    const stageStrip = document.getElementById("stage-tracker-strip");
    if (stageStrip) {
      let matched = false;
      stageStrip.querySelectorAll(".stage-pill").forEach((pill) => {
        if (pill.textContent.trim().toUpperCase() === target) {
          pill.classList.add("is-active");
          matched = true;
        } else {
          pill.classList.remove("is-active");
        }
      });
      if (!matched && target === "USER_CONTROL") {
        let ucPill = stageStrip.querySelector(".stage-pill.stage-uc");
        if (!ucPill) {
          ucPill = document.createElement("span");
          ucPill.className = "stage-pill stage-uc is-active";
          ucPill.textContent = "USER_CONTROL";
          stageStrip.appendChild(ucPill);
        } else {
          ucPill.classList.add("is-active");
        }
      }
    }
  }
}

function renderTimeConductorBar() {
  const conductorBar = document.getElementById("stream-conductor-bar");
  if (conductorBar) {
    conductorBar.classList.toggle("is-paused", !streamAutoFollow);
    conductorBar.classList.toggle("is-quiet", streamAutoFollow);
  }
  if (streamConductorState) {
    if (streamAutoFollow) {
      streamConductorState.textContent = "● LIVE STREAM";
      streamConductorState.classList.remove("is-paused");
    } else {
      const ts = pausedTimestamp || formatClockTime();
      streamConductorState.textContent = `■ INSPECT PAUSED @ ${ts} (+${pausedBufferedCount} buffered)`;
      streamConductorState.classList.add("is-paused");
    }
  }
  if (!streamLockBadge) {
    return;
  }
  if (streamAutoFollow) {
    streamLockBadge.textContent = "LIVE";
    streamLockBadge.classList.remove("is-paused");
    streamLockBadge.classList.add("is-live");
  } else {
    streamLockBadge.textContent = "SNAP LIVE";
    streamLockBadge.classList.remove("is-live");
    streamLockBadge.classList.add("is-paused");
  }
}

function setStreamLockState(autoFollow) {
  const next = Boolean(autoFollow);
  if (!next && streamAutoFollow) {
    pausedTimestamp = formatClockTime();
    pausedBufferedCount = 0;
  } else if (next) {
    pausedBufferedCount = 0;
    pausedTimestamp = "";
  }
  streamAutoFollow = next;
  renderTimeConductorBar();
}

function scrollFeedToBottom() {
  if (!chatFeed || !streamAutoFollow) {
    return;
  }
  chatFeed.scrollTop = chatFeed.scrollHeight;
  const last = chatFeed.lastElementChild;
  if (last && typeof last.scrollIntoView === "function") {
    last.scrollIntoView({ block: "end", behavior: "auto" });
  }
}

if (chatFeed && typeof chatFeed.addEventListener === "function") {
  chatFeed.addEventListener("scroll", () => {
    const distFromBottom = chatFeed.scrollHeight - chatFeed.scrollTop - (chatFeed.clientHeight || 0);
    setStreamLockState(distFromBottom <= 24);
  });
}

if (streamLockBadge && typeof streamLockBadge.addEventListener === "function") {
  streamLockBadge.addEventListener("click", () => {
    setStreamLockState(true);
    if (chatFeed) {
      chatFeed.scrollTop = chatFeed.scrollHeight;
    }
  });
}

function resolveBlockRoleBadge(role, meta, queued) {
  if (queued) {
    return "QUEUED";
  }
  if (role === "user") {
    return "USER";
  }
  if (role === "error") {
    return "SYSTEM";
  }
  const low = String(meta || "").toLowerCase();
  if (low.includes("fast_path")) {
    return "FAST_PATH";
  }
  if (low.includes("body")) {
    return "BODY";
  }
  if (low.includes("reasoning")) {
    return "REASONING";
  }
  if (low.includes("fast")) {
    return "FAST";
  }
  if (!meta || low === "sushi") {
    return "SYSTEM";
  }
  return String(meta).toUpperCase();
}

function applyBlockTextAndTools(wrapper, bodyEl, toolsEl, text, provider) {
  const raw = String(text || "");
  const isBody = provider === "body" || (wrapper && wrapper.dataset.provider === "body");
  if (!isBody || !toolsEl) {
    bodyEl.textContent = raw;
    return;
  }
  const lines = raw.split(/\r?\n/);
  const toolLines = [];
  const bodyLines = [];
  for (const line of lines) {
    if (/^\s*•\s*Running\s+.+/.test(line)) {
      toolLines.push(line.replace(/^\s*•\s*/, "").trim());
    } else {
      bodyLines.push(line);
    }
  }
  if (toolLines.length > 0) {
    toolsEl.textContent = "";
    for (const tl of toolLines) {
      const pill = document.createElement("span");
      pill.className = "tool-step-pill";
      if (pill.dataset) {
        pill.dataset.rawTool = tl;
      }
      pill.textContent = isDeveloperMode() ? tl : humanizeToolStatusJs(tl);
      toolsEl.appendChild(pill);
      updateGlanceStrip(null, tl, "PLAN");
    }
    toolsEl.classList.remove("hidden");
  } else if (toolsEl.children.length > 0) {
    toolsEl.classList.remove("hidden");
  } else {
    toolsEl.textContent = "";
    toolsEl.classList.add("hidden");
  }
  bodyEl.textContent = bodyLines.join("\n").trimStart();
}

function updateLoadEarlierButton() {
  if (!chatFeed) {
    return;
  }
  let btn = chatFeed.querySelector(".load-earlier-btn");
  if (archivedBlocks.length === 0) {
    if (btn) {
      btn.remove();
    }
    return;
  }
  if (!btn) {
    btn = document.createElement("button");
    btn.type = "button";
    btn.className = "load-earlier-btn";
    btn.addEventListener("click", () => {
      const batch = archivedBlocks.splice(Math.max(0, archivedBlocks.length - 15), 15);
      for (let i = batch.length - 1; i >= 0; i--) {
        if (typeof chatFeed.prepend === "function") {
          chatFeed.prepend(batch[i]);
        } else {
          chatFeed.appendChild(batch[i]);
        }
      }
      updateLoadEarlierButton();
    });
    if (typeof chatFeed.prepend === "function") {
      chatFeed.prepend(btn);
    } else {
      chatFeed.appendChild(btn);
    }
  }
  btn.textContent = `LOAD EARLIER BLOCKS (${archivedBlocks.length})`;
}

function enforceBoundedFeedWindow() {
  if (!chatFeed) {
    return;
  }
  const mounted = Array.from(chatFeed.querySelectorAll(".op-block"));
  while (mounted.length > MAX_MOUNTED_BLOCKS) {
    const oldest = mounted.shift();
    if (!oldest) {
      break;
    }
    oldest.remove();
    archivedBlocks.push(oldest);
  }
  updateLoadEarlierButton();
}

function copyTextSafe(text, btnEl) {
  const val = String(text || "");
  const markCopied = () => {
    if (!btnEl) {
      return;
    }
    btnEl.textContent = "COPIED";
    setTimeout(() => {
      btnEl.textContent = "Copy";
    }, 1200);
  };
  if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
    navigator.clipboard.writeText(val).then(markCopied).catch(() => {});
  } else {
    markCopied();
  }
}

function openPeekOverlay(wrapper) {
  const overlay = document.getElementById("peek-overlay");
  const metaEl = document.getElementById("peek-meta");
  const bodyEl = document.getElementById("peek-body");
  if (!overlay || !bodyEl || !wrapper) {
    return;
  }
  lastPeekReturnEl = wrapper;
  const seq = wrapper.querySelector(".op-seq");
  const role = wrapper.querySelector(".op-role-badge");
  const time = wrapper.querySelector(".op-time");
  const blockBody = wrapper.querySelector(".op-block-body");
  if (metaEl) {
    const parts = [
      seq ? seq.textContent : "",
      role ? role.textContent : "",
      time ? time.textContent : "",
    ].filter(Boolean);
    metaEl.textContent = parts.join(" · ");
  }
  bodyEl.textContent = blockBody ? blockBody.textContent : "";
  overlay.classList.remove("hidden");
  peekOverlayOpen = true;
  const closeBtn = document.getElementById("peek-close-btn");
  if (closeBtn && typeof closeBtn.focus === "function") {
    closeBtn.focus();
  }
}

function closePeekOverlay() {
  peekOverlayOpen = false;
  const overlay = document.getElementById("peek-overlay");
  if (!overlay || overlay.classList.contains("hidden")) {
    return;
  }
  overlay.classList.add("hidden");
  if (lastPeekReturnEl && typeof lastPeekReturnEl.focus === "function") {
    lastPeekReturnEl.focus();
  }
  lastPeekReturnEl = null;
}

function formatStatusSummary(status, summary, action) {
  const sLow = String(status || "").trim().toLowerCase();
  const verb =
    sLow === "approved" || sLow === "approve"
      ? "Approved"
      : sLow === "denied" || sLow === "deny"
        ? "Denied"
        : sLow === "expired"
          ? "Expired"
          : sLow === "cancelled" || sLow === "canceled"
            ? "Cancelled"
            : sLow
              ? sLow.charAt(0).toUpperCase() + sLow.slice(1)
              : "Updated";
  const rawSummary = String(summary || "").trim();
  const cleanSummary =
    rawSummary && !rawSummary.includes("{") && !rawSummary.includes("None")
      ? rawSummary.replace(/^Tier\s+\d+\s+/i, "").trim()
      : "";
  const cleanAction = String(action || "").replace(/_/g, " ").trim();
  const label = cleanSummary || cleanAction;
  return label ? `${verb}: ${label}` : verb;
}

function appendStatusPill(text, meta = "Status") {
  const created = appendMessage("assistant", text, meta);
  if (created && created.wrapper && created.wrapper.classList) {
    created.wrapper.classList.add("msg-status-pill");
  }
  return created;
}

function appendMessage(role, text, meta = role === "user" ? "You" : "Sushi", queued = false) {
  const wrapper = document.createElement("article");
  wrapper.className = `msg ${role} op-block`;
  wrapper.tabIndex = 0;
  opBlockSeq += 1;
  const roleBadgeText = resolveBlockRoleBadge(role, meta, queued);
  if (roleBadgeText === "BODY") {
    wrapper.dataset.provider = "body";
  }

  const head = document.createElement("header");
  head.className = "op-block-head";

  const metaEl = document.createElement("div");
  metaEl.className = "op-block-meta-left";

  const badgeEl = document.createElement("span");
  badgeEl.className = "op-role-badge";
  badgeEl.textContent = role === "user" ? "You" : role === "error" ? "Notice" : "Sushi";

  const routeEl = document.createElement("span");
  routeEl.className = "op-route-tag";
  const prettyRoute = roleBadgeText.startsWith("SUSHI (")
    ? roleBadgeText.slice(7, -1)
    : roleBadgeText === "SYSTEM"
      ? "Local"
      : roleBadgeText;
  routeEl.textContent = prettyRoute;

  const timeEl = document.createElement("span");
  timeEl.className = "op-time";
  timeEl.textContent = formatClockTime();

  if (role === "user") {
    metaEl.append(badgeEl, timeEl);
  } else {
    metaEl.append(badgeEl, routeEl, timeEl);
  }

  if (queued) {
    const qBadge = document.createElement("span");
    qBadge.className = "msg-badge queued";
    qBadge.textContent = "Queued for laptop wake";
    metaEl.appendChild(qBadge);
  }

  const actionsEl = document.createElement("div");
  actionsEl.className = "op-block-actions";

  const bodyEl = document.createElement("div");
  bodyEl.className = "msg-body op-block-body";

  const toolsEl = document.createElement("div");
  toolsEl.className = "op-tools-list hidden";

  const thinkingSlot = document.createElement("div");
  thinkingSlot.className = "op-thinking-slot hidden";

  const peekBtn = document.createElement("button");
  peekBtn.type = "button";
  peekBtn.className = "op-action-btn op-peek-btn";
  peekBtn.textContent = "Peek";
  peekBtn.addEventListener("click", () => openPeekOverlay(wrapper));

  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "op-action-btn op-copy-btn";
  copyBtn.textContent = "Copy";
  copyBtn.addEventListener("click", () => copyTextSafe(bodyEl.textContent, copyBtn));

  const collapseBtn = document.createElement("button");
  collapseBtn.type = "button";
  collapseBtn.className = "op-action-btn op-collapse-btn";
  collapseBtn.textContent = "Collapse";
  collapseBtn.addEventListener("click", () => {
    const collapsed = wrapper.classList.toggle("is-collapsed");
    collapseBtn.textContent = collapsed ? "Expand" : "Collapse";
  });

  actionsEl.append(peekBtn, copyBtn, collapseBtn);
  head.append(metaEl, actionsEl);

  applyBlockTextAndTools(wrapper, bodyEl, toolsEl, text, wrapper.dataset.provider || "");
  wrapper.append(head, thinkingSlot, toolsEl, bodyEl);
  wrapper.addEventListener("keydown", (e) => {
    if (e.key === " " && document.activeElement === wrapper) {
      e.preventDefault();
      openPeekOverlay(wrapper);
    }
  });
  chatFeed.appendChild(wrapper);
  barDismissedToCompact = false;
  syncBarExpandState();
  animateSpring(wrapper, [
    { opacity: 0, transform: "translateY(10px) scale(0.985)" },
    { opacity: 1, transform: "translateY(0) scale(1)" },
  ]);
  if (text) {
    sessionContextChars += String(text).length;
    updateTelemetryMeter();
  }
  enforceBoundedFeedWindow();
  if (!streamAutoFollow) {
    pausedBufferedCount += 1;
    renderTimeConductorBar();
  }
  scrollFeedToBottom();

  if (role === "user" && text) {
    updateGlanceStrip(`USER: ${String(text).slice(0, 120)}`, "Processing turn...", "PLAN");
  } else if (role === "assistant" && text) {
    updateGlanceStrip(`SUSHI (${roleBadgeText}): ${String(text).slice(0, 120)}`, "Turn complete", "IDLE");
  }

  return { wrapper, metaEl, bodyEl, toolsEl, badgeEl, thinkingSlot };
}

function getOrCreateTurnTrace(turnId, providerHint = "router") {
  const key = String(turnId || "");
  if (!key) {
    return null;
  }
  let trace = turnTraces.get(key);
  if (trace) {
    return trace;
  }
  let item = streamingBubbles.get(key);
  if (!item) {
    const created = appendMessage("assistant", "", `Sushi (${providerHint || "router"})`);
    item = {
      wrapper: created.wrapper,
      bodyEl: created.bodyEl,
      toolsEl: created.toolsEl,
      thinkingSlot: created.thinkingSlot,
      provider: providerHint || "",
      rawText: "",
    };
    streamingBubbles.set(key, item);
  }
  const slot = item.thinkingSlot || item.wrapper.querySelector(".op-thinking-slot");
  if (!slot) {
    return null;
  }
  slot.classList.remove("hidden");

  const strip = document.createElement("section");
  strip.className = "thinking-strip is-collapsed";
  strip.classList.add("is-collapsed");
  strip.dataset.turnId = key;

  const stripHead = document.createElement("div");
  stripHead.className = "thinking-strip-head";

  const meta = document.createElement("div");
  meta.className = "thinking-strip-meta";

  const stagePill = document.createElement("span");
  stagePill.className = "thinking-stage-pill";
  stagePill.textContent = "ROUTING";

  const tierBadge = document.createElement("span");
  tierBadge.className = "thinking-tier-badge";
  tierBadge.textContent = "T0";

  const timerEl = document.createElement("span");
  timerEl.className = "thinking-timer";
  timerEl.textContent = "0.0s";

  const summaryEl = document.createElement("span");
  summaryEl.className = "thinking-summary";
  summaryEl.textContent = "Routing...";

  meta.append(stagePill, tierBadge, timerEl, summaryEl);

  const actions = document.createElement("div");
  actions.className = "thinking-strip-actions";

  const stopBtn = document.createElement("button");
  stopBtn.type = "button";
  stopBtn.className = "op-action-btn thinking-stop-btn";
  stopBtn.textContent = "Stop";
  stopBtn.addEventListener("click", async () => {
    stopBtn.disabled = true;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "turn_abort", turn_id: key }));
      return;
    }
    try {
      await fetch(`/api/turns/${encodeURIComponent(key)}/abort`, {
        method: "POST",
        credentials: "same-origin",
      });
    } catch {
      // Ignore abort network error if already closed
    }
  });

  const toggleBtn = document.createElement("button");
  toggleBtn.type = "button";
  toggleBtn.className = "op-action-btn thinking-toggle-btn";
  toggleBtn.textContent = "Thinking";
  toggleBtn.addEventListener("click", () => {
    const collapsed = strip.classList.toggle("is-collapsed");
    toggleBtn.textContent = collapsed ? "Thinking" : "Hide";
  });

  actions.append(stopBtn, toggleBtn);
  stripHead.append(meta, actions);

  const logEl = document.createElement("div");
  logEl.className = "thinking-trace-log";

  strip.append(stripHead, logEl);
  slot.textContent = "";
  slot.appendChild(strip);

  const startedAt = Date.now();
  const timerId = setInterval(() => {
    const sec = Math.max(0, (Date.now() - startedAt) / 1000);
    timerEl.textContent = `${sec.toFixed(1)}s`;
  }, 200);

  trace = {
    turnId: key,
    strip,
    stagePill,
    tierBadge,
    timerEl,
    summaryEl,
    stopBtn,
    toggleBtn,
    logEl,
    startedAt,
    timerId,
    steps: 0,
    streamEl: null,
    tier: "T0",
    provider: providerHint || "router",
    finished: false,
  };
  turnTraces.set(key, trace);
  return trace;
}

function stopTraceTimer(trace) {
  if (trace && trace.timerId !== null) {
    clearInterval(trace.timerId);
    trace.timerId = null;
  }
}

function handleTurnStageEvent(ev) {
  const turnId = String(ev.turn_id || "");
  const trace = getOrCreateTurnTrace(turnId, String(ev.provider || "router"));
  if (!trace) {
    return;
  }
  const stage = String(ev.stage || "THINKING").toUpperCase();
  const label = String(ev.label || stage);
  const tier = String(ev.tier || trace.tier || "T1");
  const provider = String(ev.provider || trace.provider || "local");
  const elapsedMs = Number(ev.elapsed_ms);
  const elapsedSec = Number.isFinite(elapsedMs)
    ? Math.max(0, elapsedMs / 1000)
    : Math.max(0, (Date.now() - trace.startedAt) / 1000);

  trace.tier = tier;
  trace.provider = provider;
  trace.stagePill.textContent = stage;
  trace.tierBadge.textContent = `${tier} · ${provider}`;
  trace.timerEl.textContent = `${elapsedSec.toFixed(1)}s`;
  syncTurnActivityUi(stage, turnId);
  if (Number.isFinite(elapsedMs)) {
    updateTelemetryMeter({ latency_ms: elapsedMs });
  }

  const friendlyLabel = String(ev.human_label || "").trim()
    || (stage === "ROUTING" || stage === "THINKING"
      ? "Thinking…"
      : (stage === "VERIFYING" ? "Checking result…" : humanizeToolStatusJs(label)));

  if (stage === "DONE" || stage === "ERROR") {
    trace.finished = true;
    stopTraceTimer(trace);
    trace.stopBtn.classList.add("hidden");
    trace.strip.classList.toggle("is-done", stage === "DONE");
    trace.strip.classList.toggle("is-error", stage === "ERROR");
    trace.strip.classList.add("is-collapsed");
    trace.toggleBtn.textContent = isDeveloperMode() ? "Thinking" : "Details";
    const stepText = `${trace.steps} step${trace.steps === 1 ? "" : "s"}`;
    if (stage === "DONE") {
      trace.summaryEl.textContent = isDeveloperMode()
        ? `Thought & acted in ${elapsedSec.toFixed(1)}s · ${tier} · ${stepText}`
        : `Done in ${elapsedSec.toFixed(1)}s`;
      updateGlanceStrip(null, "Turn complete", "IDLE");
    } else {
      trace.summaryEl.textContent = isDeveloperMode()
        ? `${label} (${elapsedSec.toFixed(1)}s · ${tier})`
        : humanizeErrorJs(label);
      updateGlanceStrip(null, isDeveloperMode() ? label : humanizeErrorJs(label), "ERROR");
    }
    if (turnTraces.size > MAX_MOUNTED_BLOCKS) {
      for (const [oldId, oldTrace] of turnTraces.entries()) {
        if (oldTrace.finished && oldId !== turnId) {
          turnTraces.delete(oldId);
        }
        if (turnTraces.size <= MAX_MOUNTED_BLOCKS) {
          break;
        }
      }
    }
    return;
  }

  const shownLabel = isDeveloperMode() ? label : friendlyLabel;
  trace.summaryEl.textContent = shownLabel;
  updateGlanceStrip(null, shownLabel, stage);
}

function handleThinkingDeltaEvent(ev) {
  const turnId = String(ev.turn_id || "");
  const text = String(ev.text || "");
  if (!text) {
    return;
  }
  const trace = getOrCreateTurnTrace(turnId);
  if (!trace) {
    return;
  }
  trace.steps += 1;
  if (!trace.streamEl) {
    const line = document.createElement("div");
    line.className = "thinking-trace-line is-active";
    line.textContent = text;
    trace.logEl.appendChild(line);
    trace.streamEl = line;
  } else {
    trace.streamEl.textContent += text;
  }
  trace.logEl.scrollTop = trace.logEl.scrollHeight;
}

function flushChunkQueue() {
  if (chunkRafId !== null && typeof cancelAnimationFrame === "function") {
    cancelAnimationFrame(chunkRafId);
  }
  chunkRafId = null;
  if (pendingChunkDeltas.size === 0) {
    return;
  }
  for (const [messageId, entry] of pendingChunkDeltas.entries()) {
    let item = streamingBubbles.get(messageId);
    if (!item) {
      const created = appendMessage("assistant", "", `Sushi (${entry.provider || "local"})`);
      item = {
        wrapper: created.wrapper,
        bodyEl: created.bodyEl,
        toolsEl: created.toolsEl,
        thinkingSlot: created.thinkingSlot,
        provider: entry.provider || "",
        rawText: "",
      };
      streamingBubbles.set(messageId, item);
    }
    if (entry.provider === "body") {
      item.provider = "body";
      item.wrapper.dataset.provider = "body";
    }
    item.rawText += entry.delta;
    applyBlockTextAndTools(item.wrapper, item.bodyEl, item.toolsEl, item.rawText, item.provider);
  }
  pendingChunkDeltas.clear();
  scrollFeedToBottom();
}

function enqueueAssistantChunk(messageId, delta, provider) {
  const existing = pendingChunkDeltas.get(messageId);
  if (existing) {
    existing.delta += String(delta || "");
    if (provider === "body" || (provider && !existing.provider)) {
      existing.provider = provider;
    }
  } else {
    pendingChunkDeltas.set(messageId, {
      delta: String(delta || ""),
      provider: provider || "",
    });
  }
  if (typeof requestAnimationFrame === "function") {
    if (chunkRafId === null) {
      chunkRafId = requestAnimationFrame(flushChunkQueue);
    }
  } else {
    flushChunkQueue();
  }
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
  syncBarExpandState();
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
    countdownEl.textContent = isDeveloperMode()
      ? "EXPIRED — FAIL-CLOSED (Not Executed)"
      : "Expired — nothing was changed";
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
  countdownEl.textContent = `Expires in ${formatRemainingTtlJs(remainingSec)}`;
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
  syncBarExpandState();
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
  const confSpan = document.createElement("span");
  confSpan.className = "escalation-confidence";
  const confVal = Number(ev.confidence);
  confSpan.textContent = Number.isFinite(confVal) ? `CONF ${Math.round(confVal * 100)}%` : "CONF --%";
  const rightGroup = document.createElement("div");
  rightGroup.className = "approval-title-group";
  rightGroup.append(confSpan, countdown);
  header.append(titleGroup, rightGroup);

  const summary = document.createElement("p");
  summary.className = "approval-summary";
  summary.textContent = String(ev.reason || "Verification halted");

  const makeListDetails = (label, items) => {
    const det = document.createElement("details");
    det.className = "approval-details";
    const sum = document.createElement("summary");
    const arr = Array.isArray(items) ? items : [];
    sum.textContent = `${label} (${arr.length})`;
    const ul = document.createElement("ul");
    ul.className = "brief-list";
    if (arr.length === 0) {
      const li = document.createElement("li");
      li.textContent = "None reported";
      ul.appendChild(li);
    } else {
      for (const item of arr) {
        const li = document.createElement("li");
        li.textContent = String(item);
        ul.appendChild(li);
      }
    }
    det.append(sum, ul);
    return det;
  };

  const criteriaDetails = makeListDetails("Unmet criteria", ev.unmet_criteria);
  const assumptionsDetails = makeListDetails("Weakest assumptions", ev.weakest_assumptions);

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
  card.append(header, summary, criteriaDetails, assumptionsDetails, hintLabel, hintInput, actions);
  approvalsTray.appendChild(card);
  barDismissedToCompact = false;
  syncBarExpandState();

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
  const human = (ev.human && typeof ev.human === "object" && ev.human.title)
    ? ev.human
    : humanizeActionFallback(ev.action, ev.details, ev.summary);

  const card = document.createElement("div");
  card.className = "approval-card";
  card.id = `approval-${ev.request_id}`;

  const header = document.createElement("div");
  header.className = "approval-header";

  const titleGroup = document.createElement("div");
  titleGroup.className = "approval-title-group";

  const badge = document.createElement("span");
  badge.className = "approval-badge is-dev-only";
  const tierLabel = String(ev.tier || "red").toUpperCase();
  badge.textContent = `${tierLabel} APPROVAL`;

  const actionEl = document.createElement("h3");
  actionEl.className = "approval-action approval-title-heading";
  actionEl.textContent = String(human.title || "Confirm action?");

  titleGroup.append(actionEl, badge);

  const countdown = document.createElement("span");
  countdown.className = "approval-countdown";

  header.append(titleGroup, countdown);

  const fields = Array.isArray(human.fields) ? human.fields : [];
  let bodyNode;
  if (fields.length > 0) {
    const fieldsWrap = document.createElement("div");
    fieldsWrap.className = "approval-fields";
    for (const f of fields.slice(0, 3)) {
      const row = document.createElement("div");
      row.className = "approval-field-row";
      const lbl = document.createElement("span");
      lbl.className = "approval-field-label";
      lbl.textContent = `${String(f.label || "")}:`;
      const val = document.createElement("span");
      val.className = "approval-field-value";
      val.textContent = String(f.value || "");
      row.append(lbl, val);
      fieldsWrap.appendChild(row);
    }
    bodyNode = fieldsWrap;
  } else {
    const summary = document.createElement("p");
    summary.className = "approval-summary";
    summary.textContent = String(human.summary || "Please confirm to continue.");
    bodyNode = summary;
  }

  const detailsEl = document.createElement("details");
  detailsEl.className = "approval-details";
  const detailsSummary = document.createElement("summary");
  detailsSummary.textContent = "Technical details";
  const detailsPre = document.createElement("pre");
  detailsPre.className = "approval-details-pre";
  try {
    detailsPre.textContent = JSON.stringify(
      { request_id: ev.request_id, action: ev.action, details: ev.details || {} },
      null,
      2
    );
  } catch {
    detailsPre.textContent = String(ev.details || "");
  }
  detailsEl.append(detailsSummary, detailsPre);

  const actions = document.createElement("div");
  actions.className = "approval-actions";

  const approveBtn = document.createElement("button");
  approveBtn.type = "button";
  approveBtn.className = "btn-approve";
  approveBtn.textContent = String(human.primary_label || "Allow");
  approveBtn.addEventListener("click", () => sendApproval(ev.request_id, "approve"));

  const denyBtn = document.createElement("button");
  denyBtn.type = "button";
  denyBtn.className = "btn-deny";
  denyBtn.textContent = String(human.cancel_label || "Cancel");
  denyBtn.addEventListener("click", () => sendApproval(ev.request_id, "deny"));

  actions.append(approveBtn, denyBtn);
  card.append(header, bodyNode, actions, detailsEl);
  approvalsTray.appendChild(card);
  barDismissedToCompact = false;
  syncBarExpandState();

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
    const cardSummary =
      card && card.querySelector ? card.querySelector(".approval-summary")?.textContent || "" : "";
    const cardAction =
      card && card.querySelector ? card.querySelector(".approval-action")?.textContent || "" : "";
    if (resolved.status === "expired") {
      markApprovalExpired(requestId);
    } else {
      removeApprovalCard(requestId);
    }
    appendStatusPill(
      formatStatusSummary(resolved.status, resolved.summary || cardSummary, resolved.action || cardAction),
      "Status"
    );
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
    if (skydiveActive && ws && ws.readyState === WebSocket.OPEN && laptopOnline) {
    appendMessage("user", text, "Skydive");
    ws.send(JSON.stringify({ type: "skydive_text", text }));
    return;
  }
  if (skydiveActive && liveVoiceWs && liveVoiceWs.readyState === WebSocket.OPEN) {
    appendMessage("user", text, "Skydive");
    liveVoiceWs.send(JSON.stringify({ type: "skydive_text", text }));
    return;
  }
  if (ws && ws.readyState === WebSocket.OPEN && laptopOnline) {
      appendMessage("user", redactedText);
      ws.send(
        JSON.stringify({
          type: "user_message",
          session_id: activeSessionId,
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

function bumpBriefUnread() {
  if (activeInspectorTab === "brief" && workspaceDrawerOpen) {
    return;
  }
  briefUnreadCount += 1;
  const badge = document.getElementById("brief-unread-badge");
  if (badge) {
    badge.textContent = String(briefUnreadCount);
    badge.classList.remove("hidden");
  }
  syncDrawerUnreadDot();
}

function clearBriefUnread() {
  briefUnreadCount = 0;
  const badge = document.getElementById("brief-unread-badge");
  if (badge) {
    badge.textContent = "0";
    badge.classList.add("hidden");
  }
  syncDrawerUnreadDot();
}

function bumpOrchestraUnread() {
  if (activeInspectorTab === "orchestra" && workspaceDrawerOpen) {
    return;
  }
  orchestraUnreadCount += 1;
  const badge = document.getElementById("orchestra-unread-badge");
  if (badge) {
    badge.textContent = String(orchestraUnreadCount);
    badge.classList.remove("hidden");
  }
  syncDrawerUnreadDot();
}

function clearOrchestraUnread() {
  orchestraUnreadCount = 0;
  const badge = document.getElementById("orchestra-unread-badge");
  if (badge) {
    badge.textContent = "0";
    badge.classList.add("hidden");
  }
  syncDrawerUnreadDot();
}

const ORCHESTRA_STAGES = [
  "research",
  "awaiting_grill",
  "scaffold",
  "build",
  "visual_qa",
];

const ORCHESTRA_STAGE_CLASSES = [
  "stage-pending",
  "stage-active",
  "stage-waiting",
  "stage-done",
  "stage-failed",
  "stage-circuit-open",
];

function formatOrchestraStageLabel(stage) {
  const s = String(stage || "idle").toLowerCase();
  if (s === "research") return "RESEARCH";
  if (s === "awaiting_grill") return "GRILL";
  if (s === "scaffold") return "SCAFFOLD";
  if (s === "build") return "BUILD";
  if (s === "visual_qa") return "VISUAL QA";
  if (s === "completed") return "COMPLETED";
  if (s === "circuit_open") return "CIRCUIT OPEN";
  if (s === "failed") return "FAILED";
  return s.toUpperCase();
}

function syncOrchestraStageTracker(stage, attempt, maxAttempts, runId) {
  const normStage = String(stage || "idle").toLowerCase();
  const att = Number.isFinite(Number(attempt)) && Number(attempt) > 0 ? Number(attempt) : 1;
  const maxAtt =
    Number.isFinite(Number(maxAttempts)) && Number(maxAttempts) > 0 ? Number(maxAttempts) : 3;
  activeOrchestraAttempt = att;
  activeOrchestraMaxAttempts = maxAtt;
  if (runId) {
    activeOrchestraRunId = String(runId);
  }
  if (ORCHESTRA_STAGES.includes(normStage)) {
    lastActiveOrchestraStage = normStage;
  }

  const runIdEl = document.getElementById("orchestra-run-id-display");
  if (runIdEl) {
    runIdEl.textContent = `RUN: ${activeOrchestraRunId || "--"}`;
  }
  const attemptEl = document.getElementById("orchestra-attempt-display");
  if (attemptEl) {
    attemptEl.textContent = `ATTEMPT ${att}/${maxAtt}`;
  }
  const statusBadge = document.getElementById("orchestra-status-badge");
  if (statusBadge) {
    statusBadge.textContent = formatOrchestraStageLabel(normStage);
  }
  const orchMetaEl = document.getElementById("orchestra-meta");
  if (orchMetaEl) {
    const oldRail = orchMetaEl.querySelector(".houdini-flag-rail");
    if (oldRail) {
      oldRail.remove();
    }
  }

  const rail = document.getElementById("orchestra-stage-rail");
  if (rail) {
    const activeIdx = ORCHESTRA_STAGES.indexOf(normStage);
    const failIdx = ORCHESTRA_STAGES.indexOf(lastActiveOrchestraStage);
    rail.querySelectorAll(".orch-stage-cell").forEach((cell, idx) => {
      for (const cls of ORCHESTRA_STAGE_CLASSES) {
        cell.classList.remove(cls);
      }
      if (normStage === "completed") {
        cell.classList.add("stage-done");
      } else if (normStage === "circuit_open") {
        cell.classList.add(idx < 4 ? "stage-done" : "stage-circuit-open");
      } else if (normStage === "failed") {
        const targetFail = failIdx >= 0 ? failIdx : 0;
        if (idx < targetFail) {
          cell.classList.add("stage-done");
        } else if (idx === targetFail) {
          cell.classList.add("stage-failed");
        } else {
          cell.classList.add("stage-pending");
        }
      } else if (activeIdx >= 0) {
        if (idx < activeIdx) {
          cell.classList.add("stage-done");
        } else if (idx === activeIdx) {
          cell.classList.add(normStage === "awaiting_grill" ? "stage-waiting" : "stage-active");
        } else {
          cell.classList.add("stage-pending");
        }
      } else {
        cell.classList.add("stage-pending");
      }
    });
  }

  const syncPill = document.getElementById("stage-orch-sync");
  if (syncPill) {
    for (const cls of ORCHESTRA_STAGE_CLASSES) {
      syncPill.classList.remove(cls);
    }
    syncPill.classList.remove("hidden");
    syncPill.textContent = `ORCH · ${formatOrchestraStageLabel(normStage)} · ${att}/${maxAtt}`;
    if (normStage === "awaiting_grill") {
      syncPill.classList.add("stage-waiting");
    } else if (normStage === "completed") {
      syncPill.classList.add("stage-done");
    } else if (normStage === "failed") {
      syncPill.classList.add("stage-failed");
    } else if (normStage === "circuit_open") {
      syncPill.classList.add("stage-circuit-open");
    } else {
      syncPill.classList.add("stage-active");
    }
  }

  let glanceStage = "PLAN";
  if (normStage === "awaiting_grill") {
    glanceStage = "GATE";
  } else if (normStage === "visual_qa") {
    glanceStage = "VERIFY";
  } else if (normStage === "completed" || normStage === "failed" || normStage === "circuit_open") {
    glanceStage = "IDLE";
  }
  updateGlanceStrip(null, null, glanceStage);
}

function showOrchestraBanner(text, showRefresh = true) {
  const banner = document.getElementById("orchestra-banner");
  const textEl = document.getElementById("orchestra-banner-text");
  const refreshBtn = document.getElementById("orchestra-refresh-run-btn");
  if (textEl) {
    textEl.textContent = String(text || "");
  }
  if (refreshBtn) {
    if (showRefresh) {
      refreshBtn.classList.remove("hidden");
    } else {
      refreshBtn.classList.add("hidden");
    }
  }
  if (banner) {
    banner.classList.remove("hidden");
  }
}

function hideOrchestraBanner() {
  const banner = document.getElementById("orchestra-banner");
  if (banner) {
    banner.classList.add("hidden");
  }
}

function hideOrchestraOutcomes() {
  const vqa = document.getElementById("orchestra-visual-qa");
  const failed = document.getElementById("orchestra-failed-card");
  const circuit = document.getElementById("orchestra-circuit-card");
  if (vqa) vqa.classList.add("hidden");
  if (failed) failed.classList.add("hidden");
  if (circuit) circuit.classList.add("hidden");
}

function populateGrillPanel(runId, researchSummary, questions) {
  if (runId) {
    activeOrchestraRunId = String(runId);
  }
  const panel = document.getElementById("orchestra-grill-panel");
  const summaryEl = document.getElementById("orchestra-research-summary");
  const listEl = document.getElementById("orchestra-grill-questions");
  const errEl = document.getElementById("orchestra-grill-error");
  const resumeBtn = document.getElementById("orchestra-resume-btn");
  if (!panel || !listEl) {
    return;
  }
  if (summaryEl) {
    summaryEl.textContent = String(researchSummary || "Research stage completed.");
  }
  if (errEl) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }
  if (resumeBtn) {
    resumeBtn.disabled = false;
  }
  listEl.textContent = "";
  const items = Array.isArray(questions) ? questions : [];
  items.forEach((q, idx) => {
    let key = `q${idx}`;
    let promptText = `Question ${idx + 1}`;
    let defaultVal = "";
    let options = null;
    if (typeof q === "string") {
      promptText = q;
    } else if (q && typeof q === "object") {
      key = String(q.key || q.id || `q${idx}`);
      promptText = String(q.prompt || q.question || q.label || key);
      if (q.default !== undefined && q.default !== null) {
        defaultVal = String(q.default);
      }
      if (Array.isArray(q.options) && q.options.length > 0) {
        options = q.options;
      }
    }
    const field = document.createElement("div");
    field.className = "orch-grill-field";
    const lbl = document.createElement("label");
    lbl.className = "field-label";
    const inputId = `orch-grill-q-${idx}`;
    lbl.htmlFor = inputId;
    lbl.textContent = promptText;

    let ctrl;
    if (options) {
      ctrl = document.createElement("select");
      for (const optVal of options) {
        const opt = document.createElement("option");
        opt.value = String(optVal);
        opt.textContent = String(optVal);
        ctrl.appendChild(opt);
      }
      if (defaultVal) {
        ctrl.value = defaultVal;
      }
    } else {
      ctrl = document.createElement("input");
      ctrl.type = "text";
      ctrl.placeholder = "Enter decision...";
      ctrl.value = defaultVal;
    }
    ctrl.id = inputId;
    ctrl.className = "orch-input";
    ctrl.dataset.grillKey = key;
    field.append(lbl, ctrl);
    listEl.appendChild(field);
  });
  panel.classList.remove("hidden");
}

function showOrchestraVisualQa(runId, beforePath, afterPath, attempt) {
  hideOrchestraOutcomes();
  const grillPanel = document.getElementById("orchestra-grill-panel");
  if (grillPanel) {
    grillPanel.classList.add("hidden");
  }
  const panel = document.getElementById("orchestra-visual-qa");
  if (!panel) {
    return;
  }
  const summaryEl = document.getElementById("orch-vqa-summary");
  if (summaryEl) {
    summaryEl.textContent = `Run ${runId} completed in ${attempt || 1} attempt(s).`;
  }
  const beforeImg = document.getElementById("orch-vqa-before-img");
  const beforeCap = document.getElementById("orch-vqa-before-caption");
  const afterImg = document.getElementById("orch-vqa-after-img");
  const afterCap = document.getElementById("orch-vqa-after-caption");
  if (beforeImg) {
    beforeImg.src = beforePath
      ? `/api/orchestra/runs/${encodeURIComponent(runId)}/artifacts/before`
      : "";
  }
  if (beforeCap) {
    beforeCap.textContent = beforePath ? String(beforePath) : "before.png (not recorded)";
  }
  if (afterImg) {
    afterImg.src = afterPath
      ? `/api/orchestra/runs/${encodeURIComponent(runId)}/artifacts/after`
      : "";
  }
  if (afterCap) {
    afterCap.textContent = afterPath ? String(afterPath) : "after.png (not recorded)";
  }
  panel.classList.remove("hidden");
}

function showOrchestraFailed(runId, attempt, errorCode) {
  hideOrchestraOutcomes();
  const grillPanel = document.getElementById("orchestra-grill-panel");
  if (grillPanel) {
    grillPanel.classList.add("hidden");
  }
  const card = document.getElementById("orchestra-failed-card");
  if (!card) {
    return;
  }
  const attemptEl = document.getElementById("orch-failed-attempt");
  const codeEl = document.getElementById("orch-failed-code");
  if (attemptEl) {
    attemptEl.textContent = `ATTEMPT ${attempt || 1}`;
  }
  if (codeEl) {
    codeEl.textContent = `${errorCode || "ORCHESTRA_FAILED"} (${runId || ""})`;
  }
  card.classList.remove("hidden");
}

function showOrchestraCircuitOpen(runId, attempt, discrepancies) {
  hideOrchestraOutcomes();
  const grillPanel = document.getElementById("orchestra-grill-panel");
  if (grillPanel) {
    grillPanel.classList.add("hidden");
  }
  const card = document.getElementById("orchestra-circuit-card");
  if (!card) {
    return;
  }
  const attEl = document.getElementById("orch-circuit-attempt");
  const listEl = document.getElementById("orch-circuit-discrepancies");
  if (attEl) {
    attEl.textContent = `ATTEMPT ${attempt || 3} · ${runId || ""}`;
  }
  if (listEl) {
    listEl.textContent = "";
    const items = Array.isArray(discrepancies) ? discrepancies : [];
    if (items.length === 0) {
      const li = document.createElement("li");
      li.textContent = "Bounded repair attempts exhausted without PASS verdict.";
      listEl.appendChild(li);
    } else {
      for (const item of items) {
        const li = document.createElement("li");
        li.textContent = String(item);
        listEl.appendChild(li);
      }
    }
  }
  card.classList.remove("hidden");
}

function hydrateOrchestraRun(state) {
  if (!state || !state.run_id) {
    return;
  }
  hideOrchestraBanner();
  activeOrchestraRunId = String(state.run_id);
  const runInput = document.getElementById("orchestra-run-id-input");
  if (runInput && !runInput.value) {
    runInput.value = activeOrchestraRunId;
  }
  const stage = String(state.stage || "research").toLowerCase();
  const attempt = Number(state.attempt || 1);
  const maxAttempts = Number(state.max_attempts || 3);
  syncOrchestraStageTracker(stage, attempt, maxAttempts, activeOrchestraRunId);
  hideOrchestraOutcomes();
  const grillPanel = document.getElementById("orchestra-grill-panel");
  if (stage === "awaiting_grill") {
    populateGrillPanel(activeOrchestraRunId, state.research_summary, state.grill_questions);
  } else if (grillPanel) {
    grillPanel.classList.add("hidden");
  }
  if (stage === "completed") {
    showOrchestraVisualQa(
      activeOrchestraRunId,
      state.before_png_path,
      state.after_png_path,
      attempt
    );
  } else if (stage === "failed") {
    showOrchestraFailed(activeOrchestraRunId, attempt, state.error_code);
  } else if (stage === "circuit_open") {
    showOrchestraCircuitOpen(activeOrchestraRunId, attempt, []);
  }
}

async function fetchAndHydrateOrchestraRun(runId) {
  const cleanId = String(runId || "").trim();
  if (!cleanId) {
    showOrchestraBanner("Enter a run ID to load or refresh.", false);
    return;
  }
  try {
    const res = await fetch(`/api/orchestra/runs/${encodeURIComponent(cleanId)}`, {
      credentials: "same-origin",
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: `HTTP ${res.status}` }));
      showOrchestraBanner(err.detail || `Run '${cleanId}' not found.`, false);
      return;
    }
    const state = await res.json();
    hydrateOrchestraRun(state);
  } catch {
    showOrchestraBanner("Network error loading Orchestra run.", false);
  }
}

function initOrchestraCockpit() {
  const launchForm = document.getElementById("orchestra-launch-form");
  const lookupForm = document.getElementById("orchestra-lookup-form");
  const refreshBtn = document.getElementById("orchestra-refresh-run-btn");
  const resumeBtn = document.getElementById("orchestra-resume-btn");
  const beforeBtn = document.getElementById("orch-vqa-before-btn");
  const afterBtn = document.getElementById("orch-vqa-after-btn");
  const sideBtn = document.getElementById("orch-vqa-side-btn");
  const vqaGrid = document.getElementById("orch-vqa-grid");

  if (launchForm) {
    launchForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      hideOrchestraBanner();
      const goalEl = document.getElementById("orchestra-goal");
      const wsEl = document.getElementById("orchestra-workspace");
      const critEl = document.getElementById("orchestra-critical");
      const cdpEl = document.getElementById("orchestra-cdp-fallback");
      const ovwEl = document.getElementById("orchestra-overwrite");
      const startBtn = document.getElementById("orchestra-start-btn");
      const goal = goalEl ? String(goalEl.value || "").trim() : "";
      const workspaceRoot = wsEl ? String(wsEl.value || "").trim() : "";
      if (!goal || !workspaceRoot) {
        showOrchestraBanner("Goal and workspace root are required.", false);
        return;
      }
      const idemKey = `sushi-orch-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
      if (startBtn) startBtn.disabled = true;
      try {
        const res = await fetch("/api/orchestra/runs", {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/json",
            "Idempotency-Key": idemKey,
          },
          body: JSON.stringify({
            goal,
            workspace_root: workspaceRoot,
            session_id: activeSessionId,
            critical: Boolean(critEl && critEl.checked),
            allow_cdp_fallback: Boolean(cdpEl && cdpEl.checked),
            overwrite_existing: Boolean(ovwEl && ovwEl.checked),
          }),
        });
        if (res.status === 409) {
          showOrchestraBanner("Orchestra run already active", true);
          return;
        }
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: `Launch failed (${res.status})` }));
          showOrchestraBanner(err.detail || `Launch failed (${res.status})`, false);
          return;
        }
        const state = await res.json();
        hydrateOrchestraRun(state);
      } catch {
        showOrchestraBanner("Network error launching Orchestra run.", false);
      } finally {
        if (startBtn) startBtn.disabled = false;
      }
    });
  }

  if (lookupForm) {
    lookupForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const runInput = document.getElementById("orchestra-run-id-input");
      fetchAndHydrateOrchestraRun(runInput ? runInput.value : "");
    });
  }

  if (refreshBtn) {
    refreshBtn.addEventListener("click", () => {
      const runInput = document.getElementById("orchestra-run-id-input");
      const targetId = activeOrchestraRunId || (runInput ? runInput.value : "");
      fetchAndHydrateOrchestraRun(targetId);
    });
  }

  if (resumeBtn) {
    resumeBtn.addEventListener("click", async () => {
      if (!activeOrchestraRunId) {
        return;
      }
      const listEl = document.getElementById("orchestra-grill-questions");
      const errEl = document.getElementById("orchestra-grill-error");
      const critEl = document.getElementById("orchestra-critical");
      const ovwEl = document.getElementById("orchestra-overwrite");
      const answers = {};
      if (listEl) {
        listEl.querySelectorAll("input, textarea, select").forEach((ctrl) => {
          const key = ctrl.dataset && ctrl.dataset.grillKey ? ctrl.dataset.grillKey : "";
          if (key) {
            answers[key] = String(ctrl.value || "").trim();
          }
        });
      }
      if (errEl) {
        errEl.textContent = "";
        errEl.classList.add("hidden");
      }
      resumeBtn.disabled = true;
      try {
        const res = await fetch(
          `/api/orchestra/runs/${encodeURIComponent(activeOrchestraRunId)}/resume`,
          {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              answers,
              overwrite_existing: Boolean(ovwEl && ovwEl.checked),
              critical: Boolean(critEl && critEl.checked),
            }),
          }
        );
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: `Resume failed (${res.status})` }));
          if (errEl) {
            errEl.textContent = err.detail || `Resume failed (${res.status})`;
            errEl.classList.remove("hidden");
          }
          resumeBtn.disabled = false;
          return;
        }
        const state = await res.json();
        hydrateOrchestraRun(state);
      } catch {
        if (errEl) {
          errEl.textContent = "Network error resuming Orchestra run.";
          errEl.classList.remove("hidden");
        }
        resumeBtn.disabled = false;
      }
    });
  }

  const setVqaMode = (mode) => {
    if (!vqaGrid) {
      return;
    }
    vqaGrid.classList.remove("mode-before", "mode-after", "mode-side-by-side");
    vqaGrid.classList.add(`mode-${mode}`);
    if (beforeBtn) beforeBtn.classList.toggle("is-selected", mode === "before");
    if (afterBtn) afterBtn.classList.toggle("is-selected", mode === "after");
    if (sideBtn) sideBtn.classList.toggle("is-selected", mode === "side-by-side");
  };
  if (beforeBtn) beforeBtn.addEventListener("click", () => setVqaMode("before"));
  if (afterBtn) afterBtn.addEventListener("click", () => setVqaMode("after"));
  if (sideBtn) sideBtn.addEventListener("click", () => setVqaMode("side-by-side"));
}

function downsampleFloat32ToInt16(float32Samples, inputSampleRate, targetRate = 16000) {
  if (!float32Samples || float32Samples.length === 0) {
    return new Int16Array(0);
  }
  const inRate = Number(inputSampleRate) > 0 ? Number(inputSampleRate) : 48000;
  const ratio = inRate / targetRate;
  if (ratio <= 1.001 && ratio >= 0.999) {
    const out = new Int16Array(float32Samples.length);
    for (let i = 0; i < float32Samples.length; i++) {
      const c = Math.max(-1, Math.min(1, float32Samples[i]));
      out[i] = c < 0 ? Math.round(c * 32768) : Math.round(c * 32767);
    }
    return out;
  }
  const outLen = Math.max(1, Math.floor(float32Samples.length / ratio));
  const out = new Int16Array(outLen);
  for (let i = 0; i < outLen; i++) {
    const pos = i * ratio;
    const idx0 = Math.floor(pos);
    const idx1 = Math.min(float32Samples.length - 1, idx0 + 1);
    const frac = pos - idx0;
    const sample = float32Samples[idx0] * (1 - frac) + float32Samples[idx1] * frac;
    const c = Math.max(-1, Math.min(1, sample));
    out[i] = c < 0 ? Math.round(c * 32768) : Math.round(c * 32767);
  }
  return out;
}

function updateHinglishHoldTicks(litCount, holdMs = 650) {
  const ticksEl = document.getElementById("hinglish-hold-ticks");
  const flagHinglish = document.getElementById("flag-hinglish");
  if (!ticksEl) {
    return;
  }
  if (hinglishHoldTimer !== null) {
    clearTimeout(hinglishHoldTimer);
    hinglishHoldTimer = null;
  }
  const ticks = Array.from(ticksEl.querySelectorAll(".hold-tick"));
  const clamped = Math.max(0, Math.min(ticks.length, Number(litCount) || 0));
  ticks.forEach((tick, idx) => {
    tick.classList.toggle("is-lit", idx < clamped);
  });
  if (flagHinglish) {
    flagHinglish.classList.toggle("is-active", clamped > 0);
  }
  if (clamped > 0 && holdMs > 0) {
    hinglishHoldTimer = setTimeout(() => {
      hinglishHoldTimer = null;
      ticks.forEach((tick) => tick.classList.remove("is-lit"));
      if (flagHinglish) {
        flagHinglish.classList.remove("is-active");
      }
    }, holdMs);
  }
}

function appendVoiceLogEntry(role, text, offline) {
  const logEl = document.getElementById("voice-transcript-log");
  if (!logEl || !text) {
    return;
  }
  const entry = document.createElement("div");
  const normRole = role === "user" ? "user" : "assistant";
  entry.className = `voice-log-entry role-${normRole}`;
  const meta = document.createElement("span");
  meta.className = "voice-log-meta";
  meta.textContent = `${normRole.toUpperCase()}${offline ? " · OFFLINE" : ""} · ${formatClockTime()}`;
  const body = document.createElement("span");
  body.className = "voice-log-text";
  body.textContent = String(text);
  entry.append(meta, body);
  logEl.appendChild(entry);
  while (logEl.children.length > MAX_VOICE_LOG_ENTRIES) {
    const first = logEl.children[0];
    if (first && typeof first.remove === "function") {
      first.remove();
    } else {
      break;
    }
  }
  logEl.scrollTop = logEl.scrollHeight;
}

function showLiveVoiceError(message) {
  const errEl = document.getElementById("live-voice-error-banner");
  if (!errEl) {
    return;
  }
  if (!message) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
    return;
  }
  errEl.textContent = String(message);
  errEl.classList.remove("hidden");
}

function applyPresenceStatus(status) {
  if (!status || typeof status !== "object") {
    return;
  }
  const stateStr = String(status.state || "idle").toLowerCase();
  if (typeof status.live_voice_mode === "string" && status.live_voice_mode) {
    liveVoiceMode = status.live_voice_mode;
  }
  if (typeof status.live_voice_active === "boolean") {
    liveVoiceActive = status.live_voice_active;
  } else if (typeof status.live_voice === "boolean") {
    liveVoiceActive = status.live_voice;
  }
  if (!liveVoiceActive) {
    liveVoiceMode = "off";
  } else if (liveVoiceMode === "off") {
    liveVoiceMode = "live";
  }
  if (typeof status.screen_share_active === "boolean") {
    liveVoiceScreenShare = status.screen_share_active;
  } else if (typeof status.screen_share === "boolean") {
    liveVoiceScreenShare = status.screen_share;
  }

  if (status.ui_theme && typeof status.ui_theme === "object") {
    applyUiTheme(status.ui_theme, { persist: false });
  }

  const stateBadge = document.getElementById("presence-state-badge");
  if (stateBadge) {
    const prettyState = stateStr.replace(/_/g, " ");
    stateBadge.textContent = `State: ${prettyState.charAt(0).toUpperCase()}${prettyState.slice(1)}`;
    stateBadge.classList.remove("is-listening", "is-speaking", "is-thinking", "is-alert");
    if (stateStr === "listening") stateBadge.classList.add("is-listening");
    else if (stateStr === "speaking") stateBadge.classList.add("is-speaking");
    else if (stateStr === "thinking") stateBadge.classList.add("is-thinking");
    else if (stateStr === "approval_needed" || stateStr === "offline_error") {
      stateBadge.classList.add("is-alert");
    }
  }

  const workerBadge = document.getElementById("presence-worker-badge");
  if (workerBadge && status.active_speech_worker !== undefined) {
    workerBadge.textContent = `Worker: ${String(status.active_speech_worker || "none")}`;
  }

  const wakeBadge = document.getElementById("presence-wake-badge");
  if (wakeBadge && status.hey_sushi_loaded !== undefined) {
    const loaded = Boolean(status.hey_sushi_loaded);
    wakeBadge.textContent = loaded ? "Wake model ready" : "Wake model absent";
    wakeBadge.classList.toggle("is-nominal", loaded);
    wakeBadge.classList.toggle("is-alert", !loaded);
  }

  const micDeviceBadge = document.getElementById("voice-mic-device-badge");
  if (micDeviceBadge && status.mic_device) {
    micDeviceBadge.textContent = `Mic: ${String(status.mic_device).slice(0, 26)}`;
  }

  const clapBadge = document.getElementById("voice-clap-badge");
  if (clapBadge && status.wake_enabled !== undefined) {
    const armed = Boolean(status.double_clap_armed !== undefined ? status.double_clap_armed : status.wake_enabled);
    const pMin = Number.isFinite(Number(status.clap_peak_min)) ? Number(status.clap_peak_min).toFixed(2) : "0.08";
    const rMin = Number.isFinite(Number(status.clap_rms_ratio)) ? Number(status.clap_rms_ratio).toFixed(1) : "5.0";
    clapBadge.textContent = `Double-clap: ${armed ? "On" : "Off"} (${pMin}/${rMin}x)`;
    clapBadge.classList.toggle("is-nominal", armed);
    clapBadge.classList.toggle("is-alert", !armed);
  }

  const modeBadge = document.getElementById("voice-mode-badge");
  const isOneShotRec = Boolean(mediaRecorder && mediaRecorder.state === "recording");
  const modeStr = String(status.voice_mode || (liveVoiceActive ? "live_duplex" : (isOneShotRec ? "one_shot" : "idle")));
  if (modeBadge) {
    if (modeStr === "live_duplex" || liveVoiceActive) {
      modeBadge.textContent = liveVoiceMode === "offline_duplex" ? "Live (Offline)" : "Live Voice";
      modeBadge.classList.add("is-speaking");
      modeBadge.classList.remove("is-listening");
    } else if (modeStr === "one_shot" || isOneShotRec) {
      modeBadge.textContent = "One-Shot";
      modeBadge.classList.add("is-listening");
      modeBadge.classList.remove("is-speaking");
    } else {
      modeBadge.textContent = "Ready";
      modeBadge.classList.remove("is-listening", "is-speaking");
    }
  }

  const ttsStatusBadge = document.getElementById("tts-status-badge");
  if (ttsStatusBadge && typeof status.tts_muted === "boolean") {
    ttsStatusBadge.textContent = status.tts_muted ? "Voice muted" : "Voice on";
    ttsStatusBadge.classList.toggle("is-alert", status.tts_muted);
    ttsStatusBadge.classList.toggle("is-nominal", !status.tts_muted);
  }

  const speakTextBtn = document.getElementById("speak-text-toggle-btn");
  if (speakTextBtn && typeof status.speak_text_replies === "boolean") {
    speakTextBtn.classList.toggle("is-active", status.speak_text_replies);
    speakTextBtn.setAttribute("aria-pressed", status.speak_text_replies ? "true" : "false");
  }

  const oneShotBtn = document.getElementById("one-shot-mic-btn");
  if (oneShotBtn) {
    oneShotBtn.classList.toggle("is-active", isOneShotRec);
    oneShotBtn.setAttribute("aria-pressed", isOneShotRec ? "true" : "false");
  }

  const rssBadge = document.getElementById("presence-rss-badge");
  if (rssBadge && Number.isFinite(Number(status.tree_rss_mb))) {
    rssBadge.textContent = `TREE RSS ${Number(status.tree_rss_mb).toFixed(1)} MB`;
  }

  const lvBtn = document.getElementById("live-voice-toggle-btn");
  if (lvBtn) {
    const active = Boolean(liveVoiceActive || (liveVoiceWs && liveVoiceWs.readyState === WebSocket.OPEN));
    lvBtn.classList.toggle("is-active", active);
    lvBtn.setAttribute("aria-pressed", active ? "true" : "false");
  }

  const ssBtn = document.getElementById("screen-share-toggle-btn");
  if (ssBtn) {
    ssBtn.classList.toggle("is-active", liveVoiceScreenShare);
    ssBtn.setAttribute("aria-pressed", liveVoiceScreenShare ? "true" : "false");
  }

  const wakeBtn = document.getElementById("wake-toggle-btn");
  if (wakeBtn && typeof status.wake_enabled === "boolean") {
    wakeBtn.classList.toggle("is-active", status.wake_enabled);
    wakeBtn.setAttribute("aria-pressed", status.wake_enabled ? "true" : "false");
  }

  const muteBtn = document.getElementById("mute-tts-btn");
  if (muteBtn && typeof status.tts_muted === "boolean") {
    muteBtn.classList.toggle("is-active", status.tts_muted);
    muteBtn.setAttribute("aria-pressed", status.tts_muted ? "true" : "false");
  }

  const flagVad = document.getElementById("flag-vad");
  if (flagVad) {
    flagVad.classList.toggle("is-active", Boolean(liveVoiceActive || liveVoiceMicActive));
  }

  const segSwitch = document.getElementById("voice-mode-switch");
  const segOneShot = document.getElementById("mode-one-shot-btn");
  const segLive = document.getElementById("mode-live-jarvis-btn");
  const dockLiveBtn = document.getElementById("dock-live-btn");
  const isLive = Boolean(liveVoiceActive || (liveVoiceWs && liveVoiceWs.readyState === WebSocket.OPEN));
  const modeAttr = isLive ? "live" : (isOneShotRec || modeStr === "one_shot") ? "one_shot" : "idle";
  if (segSwitch) {
    if (segSwitch.dataset) segSwitch.dataset.mode = modeAttr;
    else if (typeof segSwitch.setAttribute === "function") segSwitch.setAttribute("data-mode", modeAttr);
  }
  if (segOneShot) {
    segOneShot.setAttribute("aria-pressed", modeAttr === "one_shot" ? "true" : "false");
  }
  if (segLive) {
    segLive.setAttribute("aria-pressed", modeAttr === "live" ? "true" : "false");
  }
  if (dockLiveBtn) {
    dockLiveBtn.setAttribute("aria-pressed", modeAttr === "live" ? "true" : "false");
    dockLiveBtn.classList.toggle("is-active", modeAttr === "live");
  }
  if (
    typeof status.skydive_active === "boolean" ||
    status.skydive_state !== undefined ||
    status.skydive_input_mode !== undefined ||
    typeof status.skydive_silent_overlay === "boolean"
  ) {
    applySkydiveState(status);
  }
  const lyricsPanel = document.getElementById("live-lyrics-panel");
  if (lyricsPanel) {
    if (isLive || skydiveActive) {
      lyricsPanel.classList.remove("hidden");
    } else if (!liveLyricsProvisionalEl && lyricsPanel.dataset && lyricsPanel.dataset.pinned !== "1") {
      lyricsPanel.classList.add("hidden");
      updateLiveWaveformBars(0);
    }
  }
  syncTp7RecordLamp();
  syncVoiceCanvasLoop();

  const execSwitch = document.getElementById("exec-mode-switch");
  const execMode = String(status.execution_mode || "").toLowerCase();
  if (execSwitch && execMode) {
    if (execSwitch.dataset) execSwitch.dataset.execMode = execMode;
    const modeMap = [
      ["exec-mode-bg-btn", "background"],
      ["exec-mode-guide-btn", "guide"],
      ["exec-mode-dryrun-btn", "dry_run"],
      ["exec-mode-drive-btn", "drive"],
    ];
    for (const [btnId, modeKey] of modeMap) {
      const btnEl = document.getElementById(btnId);
      if (!btnEl) continue;
      const active = modeKey === execMode;
      btnEl.classList.toggle("is-active", active);
      btnEl.setAttribute("aria-pressed", active ? "true" : "false");
    }
  }

  const privBtn = document.getElementById("private-mode-btn");
  if (privBtn && typeof status.private_mode === "boolean") {
    const privOn = status.private_mode;
    privBtn.classList.toggle("is-active", privOn);
    privBtn.setAttribute("aria-pressed", privOn ? "true" : "false");
    const appTitle = status.private_app_title ? String(status.private_app_title).slice(0, 18) : "";
    const privText = privOn ? (appTitle ? `Private: ${appTitle}` : "Private on") : "Private";
    const privLbl = document.getElementById("private-mode-label");
    if (privLbl) {
      privLbl.textContent = privText;
    } else {
      privBtn.textContent = privText;
    }
    if (typeof privBtn.setAttribute === "function") {
      privBtn.setAttribute("aria-label", privText);
      privBtn.setAttribute("title", privText);
    }
  }
  syncContextualStopButton();
  if (status.user_control_active === false) {
    if (userControlBanner) {
      userControlBanner.classList.add("hidden");
    }
    const stageTextEl = document.getElementById("active-stage-text");
    if (!activeTurnId && stageTextEl && stageTextEl.textContent === "Stopped") {
      syncTurnActivityUi("IDLE", "");
    }
  }
}

async function hydratePresenceStatus() {
  try {
    const res = await fetch("/api/presence/status", { credentials: "same-origin" });
    if (!res.ok) {
      return;
    }
    const data = await res.json();
    applyPresenceStatus(data);
  } catch {
    // Non-fatal offline
  }
}

async function postPresenceAction(action, text = "") {
  showLiveVoiceError("");
  try {
    const bodyPayload = text ? { action, text } : { action };
    const res = await fetch("/api/presence/action", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(bodyPayload),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: `Action '${action}' failed (${res.status})` }));
      showLiveVoiceError(err.detail || `Action '${action}' failed`);
      return null;
    }
    const data = await res.json();
    applyPresenceStatus(data);
    return data;
  } catch {
    showLiveVoiceError("Network error dispatching presence action.");
    return null;
  }
}

function applySkydiveState(payload) {
  if (!payload || typeof payload !== "object") {
    return;
  }
  if (typeof payload.skydive_active === "boolean") {
    skydiveActive = payload.skydive_active;
  }
  if (payload.skydive_state !== undefined) {
    skydiveState = String(payload.skydive_state || "IDLE").toUpperCase();
  } else if (payload.type === "skydive_state" && payload.state !== undefined) {
    skydiveState = String(payload.state || "IDLE").toUpperCase();
  }
  if (payload.skydive_input_mode !== undefined) {
    skydiveInputMode = String(payload.skydive_input_mode || "voice").toLowerCase();
  } else if (payload.input_mode !== undefined) {
    skydiveInputMode = String(payload.input_mode || "voice").toLowerCase();
  }
  if (typeof payload.skydive_silent_overlay === "boolean") {
    skydiveSilentOverlay = payload.skydive_silent_overlay;
  } else if (typeof payload.silent_overlay_reply === "boolean") {
    skydiveSilentOverlay = payload.silent_overlay_reply;
  }

  const skyBtn = document.getElementById("skydive-toggle-btn");
  if (skyBtn) {
    skyBtn.classList.toggle("is-active", skydiveActive);
    skyBtn.setAttribute("aria-pressed", skydiveActive ? "true" : "false");
  }
  const controlsBar = document.getElementById("skydive-controls-bar");
  if (controlsBar) {
    controlsBar.classList.toggle("hidden", !skydiveActive);
  }
  const inputBtn = document.getElementById("skydive-input-mode-btn");
  if (inputBtn) {
    const isText = skydiveInputMode === "text";
    inputBtn.textContent = isText ? "Input: Text" : "Input: Voice";
    inputBtn.classList.toggle("is-active", isText);
    inputBtn.setAttribute("aria-pressed", isText ? "true" : "false");
  }
  const silentBtn = document.getElementById("skydive-silent-overlay-btn");
  if (silentBtn) {
    silentBtn.classList.toggle("is-active", skydiveSilentOverlay);
    silentBtn.setAttribute("aria-pressed", skydiveSilentOverlay ? "true" : "false");
  }
  if (messageInput) {
    messageInput.placeholder = skydiveActive
      ? (skydiveInputMode === "text"
          ? "Steer Skydive in text (Alt+D for Voice)..."
          : "Skydive Voice active — type to steer anytime (Alt+D)...")
      : "Message Sushi...";
  }

  const lyricsPanel = document.getElementById("live-lyrics-panel");
  const modeLbl = document.getElementById("live-lyrics-mode-label");
  if (lyricsPanel) {
    if (skydiveActive) {
      lyricsPanel.classList.remove("hidden");
      if (modeLbl) {
        modeLbl.textContent = `Skydive · ${skydiveInputMode === "text" ? "Text" : "Voice"}`;
      }
    } else if (!liveVoiceActive) {
      if (modeLbl) modeLbl.textContent = "Live Jarvis";
    }
  }
  if (!skydiveActive) {
    const ovCard = document.getElementById("skydive-overlay-card");
    if (ovCard) ovCard.classList.add("hidden");
  }

  const stagePill = document.getElementById("active-stage-pill");
  const stageText = document.getElementById("active-stage-text");
  if (stagePill && stageText && (skydiveActive || String(skydiveState).startsWith("SKYDIVE_") || payload.type === "skydive_state")) {
    stagePill.classList.remove("is-thinking", "is-acting", "is-done", "is-error");
    if (skydiveState === "SKYDIVE_WATCHING") {
      stagePill.classList.add("is-thinking");
      stageText.textContent = "Skydive · Watching";
    } else if (skydiveState === "SKYDIVE_ACTING") {
      stagePill.classList.add("is-acting");
      stageText.textContent = "Skydive · Acting";
    } else if (skydiveState === "SKYDIVE_COACHING") {
      stagePill.classList.add("is-acting");
      stageText.textContent = "Skydive · Coaching";
    } else if (skydiveState === "SKYDIVE_RESUMING") {
      stagePill.classList.add("is-thinking");
      stageText.textContent = "Skydive · Resuming";
    } else if (!skydiveActive) {
      stageText.textContent = "Ready";
    }
  }
}

function handleSkydiveOverlay(data) {
  const card = document.getElementById("skydive-overlay-card");
  const textEl = document.getElementById("skydive-overlay-text");
  if (!card || !textEl || !data) {
    return;
  }
  const act = String(data.action || "");
  if (act === "clear_overlay") {
    textEl.textContent = "";
    card.classList.add("hidden");
    return;
  }
  if (act === "show_overlay_text" && data.text) {
    textEl.textContent = String(data.text);
    card.classList.remove("hidden");
    return;
  }
  if (act === "annotate_screen") {
    const lbl = data.label ? String(data.label) : `${String(data.kind || "highlight")} overlay`;
    textEl.textContent = lbl;
    card.classList.remove("hidden");
  }
}

function sendSkydiveControl(action) {
  const act = String(action || "").trim().toLowerCase();
  if (!act) return;
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: "skydive_control", action: act }));
    return;
  }
  if (liveVoiceWs && liveVoiceWs.readyState === WebSocket.OPEN) {
    liveVoiceWs.send(JSON.stringify({ type: "skydive_control", action: act }));
    return;
  }
  if (act === "toggle" || act === "start" || act === "stop") {
    postPresenceAction(act === "toggle" ? "toggle_skydive" : `${act}_skydive`);
  } else if (act === "toggle_input_mode") {
    postPresenceAction("toggle_skydive_input_mode");
  } else if (act === "toggle_silent_overlay") {
    postPresenceAction("toggle_skydive_silent_overlay");
  }
}

function toggleSkydiveMode() {
  sendSkydiveControl("toggle");
}

function toggleSkydiveInputMode() {
  sendSkydiveControl("toggle_input_mode");
}

function toggleSkydiveSilentOverlay() {
  sendSkydiveControl("toggle_silent_overlay");
}

function handleLiveVoiceEvent(data) {
  if (!data || typeof data !== "object") {
    return;
  }
  const evType = data.type;
  if (evType === "presence_state") {
    applyPresenceStatus(data);
  } else if (evType === "live_voice_ready") {
    const readyMode = String(data.live_voice_mode || "live");
    liveVoiceMode = readyMode === "off" ? "live" : readyMode;
    liveVoiceActive = true;
    showLiveVoiceError("");
    const fallbackBanner = document.getElementById("live-voice-fallback-banner");
    if (fallbackBanner && liveVoiceMode !== "offline_duplex") {
      fallbackBanner.classList.add("hidden");
    }
    applyPresenceStatus({
      state: "listening",
      live_voice: true,
      live_voice_mode: liveVoiceMode,
      screen_share: Boolean(data.screen_share),
    });
  } else if (evType === "live_voice_audio_meta") {
    const sr = Number(data.sample_rate);
    if (Number.isFinite(sr) && sr >= 8000 && sr <= 48000) {
      liveVoiceOutputSampleRate = sr;
    }
  } else if (evType === "live_voice_transcript") {
    const role = String(data.role || "user");
    const txt = String(data.text || "");
    const isFinal = Boolean(data.final);
    const isOffline = Boolean(data.offline);
    if (isFinal) {
      const prefix = `${role === "user" ? "YOU" : "SUSHI"}${isOffline ? " [OFFLINE]" : ""}: `;
      updateGlanceStrip(`${prefix}${txt}`, "Buffer synced", "IDLE");
      updateHinglishHoldTicks(0, 0);
      appendVoiceLogEntry(role, txt, isOffline);
      updateLiveLyrics(role, txt, true);
    } else {
      updateGlanceStrip(null, txt, "PLAN");
      const segs = Math.max(1, Math.min(5, Math.ceil(txt.trim().length / 10)));
      updateHinglishHoldTicks(segs, 650);
      updateLiveLyrics(role, txt, false);
    }
  } else if (evType === "live_voice_fallback") {
    const offlineDuplex = Boolean(data.offline_duplex || data.live_voice_mode === "offline_duplex");
    liveVoiceMode = offlineDuplex ? "offline_duplex" : "off";
    liveVoiceActive = offlineDuplex;
    liveVoiceScreenShare = false;
    const banner = document.getElementById("live-voice-fallback-banner");
    if (banner) {
      const mode = String(data.mode || "local_whisper_piper");
      const reason = String(data.reason || "Live session unavailable");
      banner.textContent = `OFFLINE FALLBACK: ${mode} — ${reason}`;
      banner.classList.remove("hidden");
    }
    applyPresenceStatus({
      state: offlineDuplex ? "listening" : "idle",
      live_voice: offlineDuplex,
      live_voice_mode: liveVoiceMode,
      screen_share: false,
    });
  } else if (evType === "barge_in") {
    stopLiveOutputPlayback();
    const ms = Math.round(Number(data.flushed_ms || 0));
    const readout = document.getElementById("live-voice-barge-readout");
    if (readout) {
      readout.textContent = `INTERRUPTED · ${ms} ms`;
      readout.classList.add("is-interrupted");
    }
    updateGlanceStrip(null, `INTERRUPTED (${ms} ms flushed)`, "IDLE");
  } else if (data.type === "skydive_state") {
    applySkydiveState(data);
  } else if (data.type === "skydive_overlay") {
    handleSkydiveOverlay(data);
  } else if (evType === "error" && (data.code === "live_voice_error" || data.code === "VISION_PRIVACY_BLOCKED" || data.code === "skydive_error")) {
    const errMsg = data.message || "Live voice error";
    showLiveVoiceError(errMsg);
    if (data.code === "skydive_error") {
      updateGlanceStrip(errMsg, errMsg, "ERROR");
      const card = document.getElementById("skydive-overlay-card");
      const textEl = document.getElementById("skydive-overlay-text");
      if (card && textEl) {
        textEl.textContent = errMsg;
        card.classList.remove("hidden");
      }
    }
    if (data.code === "VISION_PRIVACY_BLOCKED") {
      applyPresenceStatus({ screen_share: false });
    }
  }
}

function stopVoiceCanvasLoop() {
  if (voiceCanvasRafId !== null && typeof cancelAnimationFrame === "function") {
    cancelAnimationFrame(voiceCanvasRafId);
  }
  voiceCanvasRafId = null;
}

function drawVoiceRmsFrame(isStaticResting = false) {
  const canvas = document.getElementById("voice-rms-canvas");
  if (!canvas || typeof canvas.getContext !== "function") {
    return;
  }
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    return;
  }
  const w = Number(canvas.width) || 400;
  const h = Number(canvas.height) || 120;

  const isLightTheme = Boolean(
    document.documentElement && document.documentElement.dataset && document.documentElement.dataset.theme === "light"
  );
  let bgCol = isLightTheme ? "#f4fbfa" : "#0b1e23";
  let gridCol = isLightTheme ? "rgba(13, 148, 136, 0.22)" : "rgba(45, 212, 191, 0.22)";
  let threshCol = isLightTheme ? "#b45309" : "#fbbf24";
  let waveCol = isLightTheme ? "#047857" : "#34d399";
  let meterCol = isLightTheme ? "#0d9488" : "#2dd4bf";
  let traceInk = isLightTheme ? "#1D1915" : "#2DD4BF";
  let labelInk = isLightTheme ? "#426b72" : "#8fc3bd";
  if (typeof getComputedStyle === "function" && document.documentElement) {
    try {
      const cs = getComputedStyle(document.documentElement);
      bgCol = cs.getPropertyValue("--glass-scrim").trim() || bgCol;
      gridCol = cs.getPropertyValue("--glass-border").trim() || gridCol;
      threshCol = cs.getPropertyValue("--warn").trim() || threshCol;
      waveCol = cs.getPropertyValue("--ok").trim() || waveCol;
      meterCol = cs.getPropertyValue("--accent-bright").trim() || meterCol;
      traceInk = isLightTheme ? "#1D1915" : (cs.getPropertyValue("--ink").trim() || traceInk);
      labelInk = cs.getPropertyValue("--ink-muted").trim() || labelInk;
    } catch {
      // Use calibrated polarity defaults
    }
  }

  ctx.fillStyle = bgCol;
  ctx.fillRect(0, 0, w, h);

  const plotLeft = 36;
  const plotRight = w - 14;
  const plotW = Math.max(40, plotRight - plotLeft);
  const midX = Math.floor(plotLeft + plotW / 2) + 0.5;
  const midY = Math.floor(h / 2) + 0.5;

  // Tektronix 10x8 micro-grid graticule with +0.5 physical-pixel centering & center-axis ticks
  ctx.save();
  ctx.strokeStyle = gridCol;
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (let gx = 0; gx <= 10; gx++) {
    const x = Math.floor(plotLeft + (plotW * gx) / 10) + 0.5;
    ctx.moveTo(x, 0);
    ctx.lineTo(x, h);
    ctx.moveTo(x, midY - 3);
    ctx.lineTo(x, midY + 3);
  }
  for (let gy = 0; gy <= 8; gy++) {
    const y = Math.floor((h * gy) / 8) + 0.5;
    ctx.moveTo(plotLeft, y);
    ctx.lineTo(plotRight, y);
    ctx.moveTo(midX - 3, y);
    ctx.lineTo(midX + 3, y);
  }
  ctx.stroke();

  const threshY = Math.floor(h * 0.72) + 0.5;
  // Calibrated left-edge dBFS markers
  ctx.fillStyle = labelInk;
  ctx.font = "9px monospace";
  const dbMarks = [
    ["0dB", 10],
    ["-12", Math.round(h * 0.27)],
    ["-24", Math.round(h * 0.43)],
    ["-40", Math.round(h * 0.58)],
    ["-55", Math.round(threshY + 3)],
  ];
  for (const [txt, yPos] of dbMarks) {
    ctx.fillText(txt, 2, yPos);
  }

  // Crisp -55 dBFS whisper threshold line + right-edge TRIG tag
  ctx.strokeStyle = threshCol;
  if (typeof ctx.setLineDash === "function") {
    ctx.setLineDash([4, 4]);
  }
  ctx.beginPath();
  ctx.moveTo(plotLeft, threshY);
  ctx.lineTo(plotRight, threshY);
  ctx.stroke();
  if (typeof ctx.setLineDash === "function") {
    ctx.setLineDash([]);
  }
  ctx.fillStyle = threshCol;
  ctx.fillText("TRIG", Math.max(plotLeft + 4, plotRight - 28), Math.max(10, threshY - 3));

  // Compute waveform & RMS
  let rms = 0;
  ctx.strokeStyle = waveCol;
  ctx.lineWidth = 1.25;
  ctx.beginPath();

  if (!isStaticResting && liveVoiceAnalyser && liveVoiceTimeDomainBuf) {
    if (typeof liveVoiceAnalyser.getFloatTimeDomainData === "function") {
      liveVoiceAnalyser.getFloatTimeDomainData(liveVoiceTimeDomainBuf);
      const len = liveVoiceTimeDomainBuf.length;
      let sumSq = 0;
      const step = Math.max(1, Math.floor(len / plotW));
      for (let px = 0; px < plotW; px++) {
        const sample = liveVoiceTimeDomainBuf[Math.min(len - 1, px * step)] || 0;
        sumSq += sample * sample;
        const y = midY + sample * (h * 0.36);
        if (px === 0) ctx.moveTo(plotLeft + px, y);
        else ctx.lineTo(plotLeft + px, y);
      }
      rms = Math.sqrt(sumSq / Math.max(1, plotW));
    }
  } else {
    const amp = isStaticResting ? 0 : liveVoiceActive ? 5 : 0;
    const phase = Date.now() / 160;
    for (let px = 0; px < plotW; px += 4) {
      const y = midY + (amp > 0 ? Math.sin(px * 0.08 + phase) * amp : 0);
      if (px === 0) ctx.moveTo(plotLeft + px, y);
      else ctx.lineTo(plotLeft + px, y);
    }
    rms = liveVoiceActive ? 0.002 : 0;
  }
  ctx.stroke();

  // Single-stroke 2D 500 ms rolling amplitude polyline (64-sample ring buffer)
  const rmsDb = 20 * Math.log10(Math.max(rms, 1e-5));
  const normLevel = Math.max(0, Math.min(1, (rmsDb + 80) / 80));
  updateLiveWaveformBars(isStaticResting ? 0 : normLevel);
  voiceRollingRms.shift();
  voiceRollingRms.push(normLevel);

  ctx.strokeStyle = traceInk;
  ctx.lineWidth = 1.75;
  ctx.beginPath();
  for (let i = 0; i < voiceRollingRms.length; i++) {
    const rx = plotLeft + (i / (voiceRollingRms.length - 1)) * plotW;
    const ry = h - 5 - voiceRollingRms[i] * (h - 12);
    if (i === 0) ctx.moveTo(rx, ry);
    else ctx.lineTo(rx, ry);
  }
  ctx.stroke();

  // Right-edge RMS bar
  const barH = Math.round(normLevel * (h - 8));
  ctx.fillStyle = meterCol;
  ctx.fillRect(w - 9, h - 4 - barH, 6, barH);
  ctx.restore();

  const whisperCue = document.getElementById("whisper-gain-cue");
  const flagClap = document.getElementById("flag-clap");
  const inWhisperBand = !isStaticResting && (liveVoiceActive || liveVoiceMicActive) && rmsDb < -55;
  if (whisperCue) {
    whisperCue.classList.toggle("is-active", inWhisperBand);
  }
  if (flagClap) {
    flagClap.classList.toggle("is-active", inWhisperBand);
  }
}

function syncVoiceCanvasLoop() {
  const lyricsPanel = document.getElementById("live-lyrics-panel");
  const lyricsVisible = Boolean(lyricsPanel && !lyricsPanel.classList.contains("hidden"));
  const canRun =
    (activeInspectorTab === "voice" || lyricsVisible) &&
    (!document || !document.hidden) &&
    (liveVoiceActive || liveVoiceMicActive);

  if (!canRun) {
    stopVoiceCanvasLoop();
    return;
  }
  if (voiceCanvasRafId !== null || typeof requestAnimationFrame !== "function") {
    return;
  }
  const tick = (now) => {
    const stillLyrics = Boolean(lyricsPanel && !lyricsPanel.classList.contains("hidden"));
    const stillRun =
      (activeInspectorTab === "voice" || stillLyrics) &&
      (!document || !document.hidden) &&
      (liveVoiceActive || liveVoiceMicActive);
    if (!stillRun) {
      voiceCanvasRafId = null;
      return;
    }
    const ts = typeof now === "number" ? now : Date.now();
    if (ts - voiceCanvasLastDrawMs >= 33.4) {
      voiceCanvasLastDrawMs = ts;
      drawVoiceRmsFrame(false);
    }
    voiceCanvasRafId = requestAnimationFrame(tick);
  };
  voiceCanvasRafId = requestAnimationFrame(tick);
}

function stopLiveMicCapture() {
  liveVoiceMicActive = false;
  if (liveVoiceWorkletNode) {
    try {
      liveVoiceWorkletNode.port.onmessage = null;
      liveVoiceWorkletNode.disconnect();
    } catch {
      // Ignore disconnect errors
    }
    liveVoiceWorkletNode = null;
  }
  if (liveVoiceScriptNode) {
    try {
      liveVoiceScriptNode.onaudioprocess = null;
      liveVoiceScriptNode.disconnect();
    } catch {
      // Ignore disconnect errors
    }
    liveVoiceScriptNode = null;
  }
  if (liveVoiceSourceNode) {
    try {
      liveVoiceSourceNode.disconnect();
    } catch {
      // Ignore disconnect errors
    }
    liveVoiceSourceNode = null;
  }
  if (liveVoiceAnalyser) {
    try {
      liveVoiceAnalyser.disconnect();
    } catch {
      // Ignore disconnect errors
    }
    liveVoiceAnalyser = null;
  }
  liveVoiceTimeDomainBuf = null;
  if (liveVoiceWs && liveVoiceWs.readyState === WebSocket.OPEN) {
    try {
      liveVoiceWs.send(JSON.stringify({ type: "mic_lease", action: "release" }));
    } catch {
      // Ignore socket send errors
    }
  }
  if (liveVoiceStream) {
    try {
      liveVoiceStream.getTracks().forEach((t) => t.stop());
    } catch {
      // Ignore track stop errors
    }
    liveVoiceStream = null;
  }
  if (liveVoiceAudioCtx) {
    try {
      liveVoiceAudioCtx.close();
    } catch {
      // Ignore close errors
    }
    liveVoiceAudioCtx = null;
  }
  syncVoiceCanvasLoop();
}

async function startLiveMicCapture() {
  if (
    liveVoiceMicActive ||
    typeof navigator === "undefined" ||
    !navigator.mediaDevices ||
    typeof navigator.mediaDevices.getUserMedia !== "function"
  ) {
    return;
  }
  const AudioCtx =
    typeof AudioContext !== "undefined"
      ? AudioContext
      : typeof webkitAudioContext !== "undefined"
        ? webkitAudioContext
        : null;
  if (!AudioCtx) {
    return;
  }
  try {
    if (liveVoiceWs && liveVoiceWs.readyState === WebSocket.OPEN) {
      liveVoiceWs.send(JSON.stringify({ type: "mic_lease", action: "acquire" }));
    }
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const ctx = new AudioCtx();
    const source = ctx.createMediaStreamSource(stream);
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 256;
    source.connect(analyser);

    liveVoiceStream = stream;
    liveVoiceAudioCtx = ctx;
    liveVoiceSourceNode = source;
    liveVoiceAnalyser = analyser;
    liveVoiceTimeDomainBuf = new Float32Array(analyser.fftSize);
    liveVoiceMicActive = true;

    const forwardPcmBuffer = (buf) => {
      if (liveVoiceWs && liveVoiceWs.readyState === WebSocket.OPEN && buf && buf.byteLength > 0) {
        liveVoiceWs.send(buf);
      }
    };

    if (ctx.audioWorklet && typeof ctx.audioWorklet.addModule === "function" && typeof AudioWorkletNode !== "undefined") {
      try {
        await ctx.audioWorklet.addModule("/static/pcm-worklet.js");
        const workletNode = new AudioWorkletNode(ctx, "sushi-pcm16-processor");
        workletNode.port.onmessage = (evt) => {
          if (evt && evt.data instanceof ArrayBuffer) {
            forwardPcmBuffer(evt.data);
          }
        };
        source.connect(workletNode);
        liveVoiceWorkletNode = workletNode;
        syncVoiceCanvasLoop();
        return;
      } catch {
        // Fallback cleanly to ScriptProcessorNode if AudioWorklet module fails
      }
    }

    if (typeof ctx.createScriptProcessor === "function") {
      const scriptNode = ctx.createScriptProcessor(2048, 1, 1);
      scriptNode.onaudioprocess = (evt) => {
        const input = evt.inputBuffer ? evt.inputBuffer.getChannelData(0) : null;
        if (!input) {
          return;
        }
        const pcm = downsampleFloat32ToInt16(input, ctx.sampleRate || 48000, 16000);
        if (pcm.byteLength > 0) {
          forwardPcmBuffer(pcm.buffer);
        }
      };
      source.connect(scriptNode);
      scriptNode.connect(ctx.destination);
      liveVoiceScriptNode = scriptNode;
    }
    syncVoiceCanvasLoop();
  } catch (err) {
    showLiveVoiceError(`Mic unavailable: ${err && err.message ? err.message : err}`);
  }
}

function stopLiveOutputPlayback() {
  for (const src of liveVoiceOutputSources) {
    try {
      src.onended = null;
      src.stop();
      src.disconnect();
    } catch {
      // Ignore already-stopped audio nodes
    }
  }
  liveVoiceOutputSources = [];
  liveVoiceNextPlayTime = 0;
}

function playLiveOutputPcm(buffer, sampleRate) {
  if (!(buffer instanceof ArrayBuffer) || buffer.byteLength < 2) {
    return;
  }
  const AudioCtx =
    typeof AudioContext !== "undefined"
      ? AudioContext
      : typeof webkitAudioContext !== "undefined"
        ? webkitAudioContext
        : null;
  if (!AudioCtx) {
    return;
  }
  try {
    if (!liveVoiceOutputCtx || liveVoiceOutputCtx.state === "closed") {
      liveVoiceOutputCtx = new AudioCtx();
      liveVoiceNextPlayTime = 0;
    }
    const ctx = liveVoiceOutputCtx;
    if (ctx.state === "suspended" && typeof ctx.resume === "function") {
      ctx.resume().catch(() => {});
    }
    const sr = Number.isFinite(Number(sampleRate)) && Number(sampleRate) >= 8000
      ? Number(sampleRate)
      : (liveVoiceOutputSampleRate || 24000);
    const evenBytes = buffer.byteLength - (buffer.byteLength % 2);
    const view = new Int16Array(buffer, 0, evenBytes / 2);
    if (view.length === 0) {
      return;
    }
    const audioBuf = ctx.createBuffer(1, view.length, sr);
    const channel = audioBuf.getChannelData(0);
    for (let i = 0; i < view.length; i++) {
      channel[i] = view[i] / 32768.0;
    }
    const src = ctx.createBufferSource();
    src.buffer = audioBuf;
    src.connect(ctx.destination);
    const startAt = Math.max(ctx.currentTime + 0.02, liveVoiceNextPlayTime);
    liveVoiceNextPlayTime = startAt + audioBuf.duration;
    liveVoiceOutputSources.push(src);
    src.onended = () => {
      liveVoiceOutputSources = liveVoiceOutputSources.filter((node) => node !== src);
      try {
        src.disconnect();
      } catch {
        // Ignore disconnect error
      }
    };
    src.start(startAt);
  } catch {
    // Ignore Web Audio playback errors in restricted/headless contexts
  }
}

function cleanupLiveVoiceResources() {
  stopVoiceCanvasLoop();
  stopLiveMicCapture();
  stopLiveOutputPlayback();
  if (liveVoiceOutputCtx) {
    try {
      liveVoiceOutputCtx.close();
    } catch {
      // Ignore close error
    }
    liveVoiceOutputCtx = null;
  }
  liveVoiceActive = false;
  liveVoiceMode = "off";
  liveVoiceScreenShare = false;
  if (hinglishHoldTimer !== null) {
    clearTimeout(hinglishHoldTimer);
    hinglishHoldTimer = null;
  }
  if (bargeCutFlashTimer !== null) {
    clearTimeout(bargeCutFlashTimer);
    bargeCutFlashTimer = null;
  }
  if (liveVoiceWs) {
    try {
      if (liveVoiceWs.readyState === WebSocket.OPEN) {
        liveVoiceWs.send(JSON.stringify({ type: "live_voice_control", action: "stop" }));
      }
      liveVoiceWs.close();
    } catch {
      // Ignore socket close error
    }
    liveVoiceWs = null;
  }
}

function startLiveVoiceSession() {
  showLiveVoiceError("");
  if (mediaRecorder && mediaRecorder.state === "recording") {
    mediaRecorder.stop();
    if (micBtn) micBtn.classList.remove("recording");
  }
  if (liveVoiceWs && (liveVoiceWs.readyState === WebSocket.OPEN || liveVoiceWs.readyState === WebSocket.CONNECTING)) {
    if (liveVoiceWs.readyState === WebSocket.OPEN) {
      liveVoiceWs.send(JSON.stringify({ type: "live_voice_control", action: "start", client_playback: true }));
      startLiveMicCapture();
    }
    return;
  }
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const sock = new WebSocket(`${proto}//${location.host}/ws/live-voice`);
  sock.binaryType = "arraybuffer";
  liveVoiceWs = sock;

  sock.addEventListener("open", () => {
    sock.send(JSON.stringify({ type: "live_voice_control", action: "start", client_playback: true }));
    startLiveMicCapture();
  });

  sock.addEventListener("message", (event) => {
    if (event.data instanceof ArrayBuffer) {
      playLiveOutputPcm(event.data, liveVoiceOutputSampleRate);
      return;
    }
    let payload;
    try {
      payload = JSON.parse(event.data);
    } catch {
      return;
    }
    handleLiveVoiceEvent(payload);
  });

  sock.addEventListener("close", () => {
    if (liveVoiceWs === sock) {
      liveVoiceWs = null;
    }
    stopLiveMicCapture();
    stopLiveOutputPlayback();
    liveVoiceActive = false;
    liveVoiceMode = "off";
    applyPresenceStatus({ state: "idle", live_voice: false, live_voice_mode: "off", screen_share: false });
  });
}

function toggleLiveVoice() {
  const isRunning = Boolean(
    liveVoiceActive || (liveVoiceWs && liveVoiceWs.readyState === WebSocket.OPEN)
  );
  if (isRunning) {
    cleanupLiveVoiceResources();
    applyPresenceStatus({ state: "idle", live_voice: false, screen_share: false });
  } else {
    startLiveVoiceSession();
  }
}

function triggerBargeIn() {
  showLiveVoiceError("");
  const btn = document.getElementById("barge-in-btn");
  if (btn) {
    if (bargeCutFlashTimer !== null) {
      clearTimeout(bargeCutFlashTimer);
    }
    btn.classList.add("is-cut");
    btn.textContent = "CUT";
    bargeCutFlashTimer = setTimeout(() => {
      bargeCutFlashTimer = null;
      btn.classList.remove("is-cut");
      btn.textContent = "STOP AUDIO / BARGE-IN";
    }, 150);
  }
  const frame = JSON.stringify({ type: "live_voice_control", action: "barge_in" });
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(frame);
  }
  if (liveVoiceWs && liveVoiceWs.readyState === WebSocket.OPEN) {
    liveVoiceWs.send(frame);
  }
  postPresenceAction("stop_speaking");
}

function toggleScreenShare() {
  showLiveVoiceError("");
  const nextAction = liveVoiceScreenShare ? "screen_share_off" : "screen_share_on";
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: "live_voice_control", action: nextAction }));
    return;
  }
  if (liveVoiceWs && liveVoiceWs.readyState === WebSocket.OPEN) {
    liveVoiceWs.send(JSON.stringify({ type: "live_voice_control", action: nextAction }));
    return;
  }
  postPresenceAction("toggle_screen_share");
}

function initLiveVoiceDeck() {
  const liveBtn = document.getElementById("live-voice-toggle-btn");
  const oneShotBtn = document.getElementById("one-shot-mic-btn");
  const bargeBtn = document.getElementById("barge-in-btn");
  const ssBtn = document.getElementById("screen-share-toggle-btn");
  const wakeBtn = document.getElementById("wake-toggle-btn");
  const muteBtn = document.getElementById("mute-tts-btn");
  const speakTextBtn = document.getElementById("speak-text-toggle-btn");
  const micTestBtn = document.getElementById("mic-test-btn");
  const textForm = document.getElementById("live-voice-text-form");
  const textInput = document.getElementById("live-voice-text-input");

  if (liveBtn) liveBtn.addEventListener("click", toggleLiveVoice);
  if (oneShotBtn && micBtn) oneShotBtn.addEventListener("click", () => micBtn.click());
  if (bargeBtn) bargeBtn.addEventListener("click", triggerBargeIn);
  if (ssBtn) ssBtn.addEventListener("click", toggleScreenShare);
  if (wakeBtn) wakeBtn.addEventListener("click", () => postPresenceAction("toggle_wake"));
  if (muteBtn) muteBtn.addEventListener("click", () => postPresenceAction("mute_tts"));
  if (speakTextBtn) {
    speakTextBtn.addEventListener("click", () => postPresenceAction("toggle_speak_text_replies"));
  }
  if (micTestBtn) {
    micTestBtn.addEventListener("click", async () => {
      const outEl = document.getElementById("voice-mic-test-readout");
      if (outEl) outEl.textContent = "Probing microphone...";
      micTestBtn.disabled = true;
      try {
        const res = await fetch("/api/voice/mic-test", {
          method: "POST",
          credentials: "same-origin",
        });
        const probe = await res.json().catch(() => ({}));
        if (outEl) {
          outEl.textContent = probe.ok
            ? `${probe.device_name || "Mic"} · ${probe.native_rate || 16000}Hz · RMS ${probe.rms} · Peak ${probe.peak} · SNR ${probe.snr_ratio}x`
            : `Mic probe failed: ${probe.error || "unavailable"}`;
        }
        hydratePresenceStatus();
      } catch {
        if (outEl) outEl.textContent = "Mic probe network error.";
      } finally {
        micTestBtn.disabled = false;
      }
    });
  }

  if (textForm) {
    textForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const val = textInput ? String(textInput.value || "").trim() : "";
      if (!val) {
        return;
      }
      if (!liveVoiceWs || liveVoiceWs.readyState !== WebSocket.OPEN) {
        showLiveVoiceError("Connect LIVE VOICE before injecting a text turn.");
        return;
      }
      liveVoiceWs.send(JSON.stringify({ type: "text", text: val }));
      if (textInput) {
        textInput.value = "";
      }
    });
  }

  if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
    document.addEventListener("visibilitychange", syncVoiceCanvasLoop);
  }
  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("beforeunload", cleanupLiveVoiceResources);
  }
}

function appendBriefCard(card) {
  const listEl = document.getElementById("brief-cards-list") || document.getElementById("pane-brief");
  if (!listEl || !card) {
    return;
  }
  const placeholder = listEl.querySelector(".pane-placeholder");
  if (placeholder) {
    placeholder.remove();
  }
  if (typeof listEl.prepend === "function") {
    listEl.prepend(card);
  } else {
    listEl.appendChild(card);
  }
  bumpBriefUnread();
}

function addPriorityBanner(text, onDismiss) {
  if (!priorityAlertsStrip) {
    return null;
  }
  const banner = document.createElement("div");
  banner.className = "priority-alert-banner";
  const span = document.createElement("span");
  span.textContent = text;
  const dismissBtn = document.createElement("button");
  dismissBtn.type = "button";
  dismissBtn.className = "op-action-btn";
  dismissBtn.textContent = "Dismiss";
  dismissBtn.addEventListener("click", () => {
    banner.remove();
    if (typeof onDismiss === "function") {
      onDismiss();
    }
  });
  banner.append(span, dismissBtn);
  priorityAlertsStrip.appendChild(banner);
  return banner;
}

function renderProactiveDiskWarning(ev) {
  const path = String(ev.path || "");
  const freeMb = Number.isFinite(Number(ev.free_mb)) ? Number(ev.free_mb).toFixed(1) : "--";
  const freePct = Number.isFinite(Number(ev.free_pct)) ? Number(ev.free_pct).toFixed(1) : "--";
  const msg = String(ev.message || "Low disk space detected");

  const card = document.createElement("article");
  card.className = "brief-card tone-caution";

  const head = document.createElement("div");
  head.className = "brief-card-head";
  const badge = document.createElement("span");
  badge.className = "brief-card-badge";
  badge.textContent = "DISK WARNING";
  const timeEl = document.createElement("span");
  timeEl.className = "brief-card-time";
  timeEl.textContent = `${freeMb} MB (${freePct}%)`;
  head.append(badge, timeEl);

  const body = document.createElement("p");
  body.className = "brief-card-body";
  body.textContent = `${path ? path + " — " : ""}${msg}`;

  const actions = document.createElement("div");
  actions.className = "brief-actions";
  const dismissBtn = document.createElement("button");
  dismissBtn.type = "button";
  dismissBtn.className = "brief-btn";
  dismissBtn.textContent = "Dismiss";
  dismissBtn.addEventListener("click", () => card.remove());
  actions.appendChild(dismissBtn);

  card.append(head, body, actions);
  appendBriefCard(card);
  addPriorityBanner(`DISK WARNING (${path}): ${freeMb} MB (${freePct}%) — ${msg}`);
  appendMessage("assistant", `Disk warning (${path}): ${freeMb} MB (${freePct}%) — ${msg}`, "Proactive");
}

function renderProactiveDebugOffer(ev) {
  const lang = String(ev.language || "unknown");
  const excerpt = String(ev.excerpt || "");
  const ts = String(ev.timestamp || formatClockTime());

  const card = document.createElement("article");
  card.className = "brief-card tone-focus";

  const head = document.createElement("div");
  head.className = "brief-card-head";
  const badge = document.createElement("span");
  badge.className = "brief-card-badge";
  badge.textContent = `DEBUG · ${lang.toUpperCase()}`;
  const timeEl = document.createElement("span");
  timeEl.className = "brief-card-time";
  timeEl.textContent = ts;
  head.append(badge, timeEl);

  const pre = document.createElement("pre");
  pre.className = "brief-excerpt";
  pre.textContent = excerpt;

  const actions = document.createElement("div");
  actions.className = "brief-actions";

  const debugBtn = document.createElement("button");
  debugBtn.type = "button";
  debugBtn.className = "brief-btn primary";
  debugBtn.textContent = "Debug This";
  debugBtn.addEventListener("click", () => {
    if (messageInput) {
      messageInput.value = `Debug this ${lang} traceback:\n${excerpt}`;
      messageInput.focus();
    }
    if (cockpitControlsApi && typeof cockpitControlsApi.setMobileView === "function") {
      cockpitControlsApi.setMobileView("stream");
    }
  });

  const dismissBtn = document.createElement("button");
  dismissBtn.type = "button";
  dismissBtn.className = "brief-btn";
  dismissBtn.textContent = "Dismiss";
  dismissBtn.addEventListener("click", () => card.remove());

  actions.append(debugBtn, dismissBtn);
  card.append(head, pre, actions);
  appendBriefCard(card);
}

function renderMorningBriefCard(ev) {
  const card = document.createElement("article");
  card.className = "brief-card tone-nominal";

  const head = document.createElement("div");
  head.className = "brief-card-head";
  const badge = document.createElement("span");
  badge.className = "brief-card-badge";
  badge.textContent = "MORNING BRIEF";
  const timeEl = document.createElement("span");
  timeEl.className = "brief-card-time";
  timeEl.textContent = String(ev.generated_at || formatClockTime());
  head.append(badge, timeEl);

  const metrics = document.createElement("div");
  metrics.className = "brief-metrics-grid";
  const cells = [
    ["EVENTS", ev.event_count ?? 0],
    ["EMAILS", ev.email_count ?? 0],
    ["APPROVALS", ev.pending_approvals_count ?? 0],
    ["BUFFERED", ev.buffered_replies_count ?? 0],
    ["RSS MB", Number.isFinite(Number(ev.rss_mb)) ? Number(ev.rss_mb).toFixed(1) : "--"],
  ];
  for (const [label, val] of cells) {
    const cell = document.createElement("div");
    cell.className = "brief-metric-cell";
    const lbl = document.createElement("span");
    lbl.className = "brief-metric-label";
    lbl.textContent = label;
    const v = document.createElement("span");
    v.className = "brief-metric-val";
    v.textContent = String(val);
    cell.append(lbl, v);
    metrics.appendChild(cell);
  }

  const body = document.createElement("p");
  body.className = "brief-card-body";
  body.textContent = String(ev.text || "");

  card.append(head, metrics, body);
  appendBriefCard(card);
  appendMessage("assistant", String(ev.text || ""), "Morning Brief");
}

function renderUrgentCallStatusCard(ev) {
  const alertId = String(ev.alert_id || "unknown");
  const tier = String(ev.tier || "ntfy");
  const status = String(ev.status || "dispatched");

  const card = document.createElement("article");
  card.className = "brief-card tone-alert";

  const head = document.createElement("div");
  head.className = "brief-card-head";
  const badge = document.createElement("span");
  badge.className = "brief-card-badge";
  badge.textContent = `URGENT · ${tier.toUpperCase()}`;
  const statusEl = document.createElement("span");
  statusEl.className = "brief-card-time";
  statusEl.textContent = status.toUpperCase();
  head.append(badge, statusEl);

  const body = document.createElement("p");
  body.className = "brief-card-body";
  body.textContent = `Alert ID: ${alertId} · Channel: ${tier} · Status: ${status}`;

  const errEl = document.createElement("p");
  errEl.className = "brief-error-text hidden";

  const actions = document.createElement("div");
  actions.className = "brief-actions";
  const ackBtn = document.createElement("button");
  ackBtn.type = "button";
  ackBtn.className = "brief-btn primary";
  ackBtn.textContent = "Acknowledge";
  ackBtn.addEventListener("click", async () => {
    ackBtn.disabled = true;
    errEl.classList.add("hidden");
    try {
      const res = await fetch(`/api/alerts/${encodeURIComponent(alertId)}/ack`, {
        method: "POST",
        credentials: "same-origin",
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: "Acknowledge failed" }));
        errEl.textContent = err.detail || "Acknowledge failed";
        errEl.classList.remove("hidden");
        ackBtn.disabled = false;
        return;
      }
      statusEl.textContent = "ACKNOWLEDGED";
      ackBtn.textContent = "Acknowledged";
    } catch {
      errEl.textContent = "Network error acknowledging alert.";
      errEl.classList.remove("hidden");
      ackBtn.disabled = false;
    }
  });
  actions.appendChild(ackBtn);

  card.append(head, body, errEl, actions);
  appendBriefCard(card);
  addPriorityBanner(`URGENT ALERT (${tier}): ${status} [${alertId}]`);
  appendMessage("assistant", `Urgent alert (${tier}): ${status} [${alertId}]`, "Alerts");
}

function renderSkillDraftProposedCard(ev) {
  const skillName = String(ev.skill_name || "unnamed");
  const desc = String(ev.description || "");
  const draftId = String(ev.draft_id || "");
  const requestId = String(ev.request_id || "");
  const scanPassed = Boolean(ev.scan_passed);

  const card = document.createElement("article");
  card.className = scanPassed ? "brief-card tone-nominal" : "brief-card tone-alert";

  const head = document.createElement("div");
  head.className = "brief-card-head";
  const badge = document.createElement("span");
  badge.className = "brief-card-badge";
  badge.textContent = scanPassed ? "SKILL DRAFT · SCAN PASS" : "SKILL DRAFT · SCAN FAIL";
  const idEl = document.createElement("span");
  idEl.className = "brief-card-time";
  idEl.textContent = draftId;
  head.append(badge, idEl);

  const body = document.createElement("p");
  body.className = "brief-card-body";
  body.textContent = `${skillName}: ${desc}`;

  const actions = document.createElement("div");
  actions.className = "brief-actions";
  const jumpBtn = document.createElement("button");
  jumpBtn.type = "button";
  jumpBtn.className = "brief-btn primary";
  jumpBtn.textContent = "Jump to Approval";
  jumpBtn.addEventListener("click", () => {
    const targetCard = requestId ? document.getElementById(`approval-${requestId}`) : null;
    if (targetCard && typeof targetCard.focus === "function") {
      targetCard.focus();
    } else if (approvalsTray) {
      approvalsTray.focus();
    }
  });
  actions.appendChild(jumpBtn);

  card.append(head, body, actions);
  appendBriefCard(card);
  appendMessage(
    "assistant",
    `Learned skill draft '${skillName}' (${scanPassed ? "SCAN PASS" : "SCAN FAIL"}) awaits Red approval.`,
    "SkillDistiller"
  );
}

function renderUserControlBanner(ev) {
  if (!userControlBanner) {
    return;
  }
  const state = String(ev.state || "active");
  const stateLow = state.toLowerCase();
  const reason = String(ev.reason || "user");
  if (stateLow === "resumed" || stateLow === "cleared" || stateLow === "idle") {
    userControlBanner.classList.add("hidden");
    userControlBanner.textContent = "";
    updateGlanceStrip("Automation resumed", reason, "IDLE");
    return;
  }
  const extra = [];
  if (ev.delta_px !== undefined && ev.delta_px !== null) {
    extra.push(`delta=${ev.delta_px}px`);
  }
  if (ev.task_id) {
    extra.push(`task=${ev.task_id}`);
  }
  userControlBanner.textContent = "";
  const label = document.createElement("span");
  label.textContent = `Paused — you took control (${reason})${extra.length ? " · " + extra.join(" ") : ""}`;
  const resumeBtn = document.createElement("button");
  resumeBtn.type = "button";
  resumeBtn.className = "op-action-btn";
  resumeBtn.textContent = "Resume";
  resumeBtn.addEventListener("click", async () => {
    resumeBtn.disabled = true;
    const res = await postPresenceAction("resume");
    if (res && res.resumed) {
      userControlBanner.classList.add("hidden");
      updateGlanceStrip("Automation resumed", "Explicit resume", "IDLE");
    } else {
      resumeBtn.disabled = false;
    }
  });
  const dismissBtn = document.createElement("button");
  dismissBtn.type = "button";
  dismissBtn.className = "op-action-btn";
  dismissBtn.textContent = "Dismiss";
  dismissBtn.addEventListener("click", () => {
    userControlBanner.classList.add("hidden");
    updateGlanceStrip(null, "User control dismissed", "IDLE");
  });
  userControlBanner.append(label, resumeBtn, dismissBtn);
  userControlBanner.classList.remove("hidden");
  updateGlanceStrip(`Paused (${reason})`, "Automation paused for user input", "USER_CONTROL");
  appendStatusPill(
    reason && reason !== "user" ? `Paused (${reason})` : "Paused — you took control",
    "Status"
  );
}

function renderVerificationFailedCard(ev) {
  const taskId = String(ev.task_id || "unknown");
  const status = String(ev.status || "failed");
  const attempts = ev.attempts_used || 1;
  const safetyTier = String(ev.safety_tier || "green").toUpperCase();
  const escalated = Boolean(ev.escalated_ntfy);
  const discrepancies = Array.isArray(ev.discrepancies) ? ev.discrepancies : [];

  const card = document.createElement("article");
  card.className = "brief-card tone-alert";

  const head = document.createElement("div");
  head.className = "brief-card-head";
  const badge = document.createElement("span");
  badge.className = "brief-card-badge";
  badge.textContent = `VERIFY ${status.toUpperCase()} · ${safetyTier}`;
  const meta = document.createElement("span");
  meta.className = "brief-card-time";
  meta.textContent = `${taskId} · ${attempts} attempt(s)${escalated ? " · NTFY" : ""}`;
  head.append(badge, meta);

  const ul = document.createElement("ul");
  ul.className = "brief-list";
  if (discrepancies.length === 0) {
    const li = document.createElement("li");
    li.textContent = "No discrepancy details provided.";
    ul.appendChild(li);
  } else {
    for (const d of discrepancies) {
      const li = document.createElement("li");
      li.textContent = String(d);
      ul.appendChild(li);
    }
  }

  card.append(head, ul);
  appendBriefCard(card);
  updateGlanceStrip(`VERIFY FAILED (${taskId})`, `${discrepancies.length} discrepancy item(s)`, "VERIFY");
  appendMessage(
    "error",
    `Verification ${status} (${attempts} attempt(s), ${safetyTier}): ${discrepancies.join("; ") || taskId}`,
    "Verification"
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
    setSleepMode(false, 0);
    setWsBadge("online", "Online");
    hydratePendingApprovals();
    hydratePendingEscalations();
    hydratePresenceStatus();
  });

  ws.addEventListener("close", (event) => {
    clearPendingApprovalSubmits();
    for (const trace of turnTraces.values()) {
      stopTraceTimer(trace);
    }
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
    } else if (data.type === "turn_stage") {
      handleTurnStageEvent(data);
    } else if (data.type === "thinking_delta") {
      handleThinkingDeltaEvent(data);
    } else if (data.type === "assistant_chunk") {
      enqueueAssistantChunk(data.message_id, data.delta, data.provider);
    } else if (data.type === "assistant_done") {
      if (pendingChunkDeltas.has(data.message_id)) {
        flushChunkQueue();
      }
      if (data.metrics) {
        updateTelemetryMeter(data.metrics);
      } else if (data.full_text) {
        sessionContextChars += String(data.full_text).length;
        sessionOutputTokens += Math.max(1, Math.round(String(data.full_text).length / 4));
        updateTelemetryMeter();
      }
      syncTurnActivityUi("DONE", "");
      const item = streamingBubbles.get(data.message_id);
      if (item) {
        applyBlockTextAndTools(
          item.wrapper,
          item.bodyEl,
          item.toolsEl,
          data.full_text,
          data.provider || item.provider
        );
        streamingBubbles.delete(data.message_id);
        updateGlanceStrip(
          `SUSHI (${String(data.provider || item.provider || "local").toUpperCase()}): ${String(data.full_text || "").slice(0, 120)}`,
          "Turn complete",
          "IDLE"
        );
        scrollFeedToBottom();
      } else {
        appendMessage("assistant", data.full_text, `Sushi (${data.provider})`);
      }
    } else if (
      data.type === "approval_request"
      || data.type === "gui_confirmation_required"
    ) {
      renderApprovalCard(data);
    } else if (data.type === "approval_resolved") {
      const cardEl = document.getElementById(`approval-${data.request_id}`);
      const cardSummary =
        cardEl && cardEl.querySelector ? cardEl.querySelector(".approval-summary")?.textContent || "" : "";
      const cardAction =
        cardEl && cardEl.querySelector ? cardEl.querySelector(".approval-action")?.textContent || "" : "";
      if (data.status === "expired") {
        markApprovalExpired(data.request_id);
      } else {
        removeApprovalCard(data.request_id);
      }
      appendStatusPill(
        formatStatusSummary(data.status, data.summary || cardSummary, data.action || cardAction),
        "Status"
      );
    } else if (data.type === "verification_failed") {
      renderVerificationFailedCard(data);
    } else if (data.type === "verification_escalated") {
      renderEscalationCard(data);
    } else if (data.type === "escalation_resolved") {
      if (data.decision === "expired") {
        markEscalationExpired(data.ticket_id);
      } else {
        removeEscalationCard(data.ticket_id);
      }
      appendStatusPill(formatStatusSummary(data.decision, "Verification update", ""), "Status");
    } else if (data.type === "user_control_changed") {
      renderUserControlBanner(data);
    } else if (data.type === "privacy_blocked") {
      renderPrivacyBlockedCard(data);
    } else if (data.type === "skill_draft_proposed") {
      renderSkillDraftProposedCard(data);
    } else if (data.type === "urgent_call_status") {
      renderUrgentCallStatusCard(data);
    } else if (data.type === "morning_brief") {
      renderMorningBriefCard(data);
    } else if (data.type === "voice_numbers") {
      if (cockpitControlsApi && typeof cockpitControlsApi.toggleVoiceNumbers === "function") {
        cockpitControlsApi.toggleVoiceNumbers(Boolean(data.enabled));
      }
    } else if (data.type === "voice_number_click") {
      if (cockpitControlsApi && typeof cockpitControlsApi.activateVoiceNumber === "function") {
        cockpitControlsApi.activateVoiceNumber(Number(data.number));
      }
    } else if (data.type === "language_updated") {
      if (data.ui_language) {
        applyUiLanguage(String(data.ui_language));
      }
      const uiSel = document.getElementById("settings-ui-language-select");
      if (uiSel && data.ui_language) uiSel.value = String(data.ui_language);
      const voiceSel = document.getElementById("settings-voice-language-select");
      if (voiceSel && data.voice_language) voiceSel.value = String(data.voice_language);
    } else if (data.type === "proactive_disk_warning") {
      renderProactiveDiskWarning(data);
    } else if (data.type === "proactive_debug_offer") {
      renderProactiveDebugOffer(data);
    } else if (data.type === "proactive_clipboard_chips") {
      renderClipboardChips(data);
    } else if (data.type === "correction_learn_prompt") {
      renderCorrectionLearnCard(data);
    } else if (data.type === "watch_recorder_state") {
      renderWatchRecorderBar(data);
    } else if (data.type === "plan_created" || data.type === "plan_updated") {
      if (data.plan) renderEditablePlanCard(data.plan);
    } else if (data.type === "plan_confirmed" || data.type === "plan_cancelled") {
      if (data.plan && activeEditablePlan && activeEditablePlan.plan_id === data.plan.plan_id) {
        hideEditablePlanCard();
      }
    } else if (data.type === "speaker_rejected") {
      const spStatus = document.getElementById("bar-undo-status");
      if (spStatus) {
        spStatus.textContent = "Ignored voice command — speaker did not match enrolled voiceprint.";
        spStatus.classList.remove("hidden");
      }
    } else if (data.type === "orchestra_stage_changed") {
      syncOrchestraStageTracker(
        data.stage,
        data.attempt,
        activeOrchestraMaxAttempts,
        data.run_id
      );
    } else if (data.type === "orchestra_grill_prompt") {
      syncOrchestraStageTracker(
        "awaiting_grill",
        data.attempt || activeOrchestraAttempt,
        activeOrchestraMaxAttempts,
        data.run_id
      );
      populateGrillPanel(data.run_id, data.research_summary, data.questions);
      bumpOrchestraUnread();
    } else if (data.type === "orchestra_completed") {
      syncOrchestraStageTracker(
        "completed",
        data.attempt || activeOrchestraAttempt,
        activeOrchestraMaxAttempts,
        data.run_id
      );
      showOrchestraVisualQa(
        data.run_id,
        data.before_png_path,
        data.after_png_path,
        data.attempt
      );
    } else if (data.type === "orchestra_failed") {
      syncOrchestraStageTracker(
        "failed",
        data.attempt || activeOrchestraAttempt,
        activeOrchestraMaxAttempts,
        data.run_id
      );
      showOrchestraFailed(data.run_id, data.attempt, data.error_code);
    } else if (data.type === "provider_rate_limit") {
      showRateLimitBanner(data);
    } else if (data.type === "orchestra_circuit_open") {
      syncOrchestraStageTracker(
        "circuit_open",
        data.attempt || activeOrchestraAttempt,
        activeOrchestraMaxAttempts,
        data.run_id
      );
      showOrchestraCircuitOpen(data.run_id, data.attempt, data.discrepancies);
      bumpOrchestraUnread();
    } else if (
      data.type === "presence_state" ||
      data.type === "live_voice_ready" ||
      data.type === "live_voice_transcript" ||
      data.type === "live_voice_fallback" ||
      data.type === "barge_in" ||
      data.type === "skydive_state" ||
      data.type === "skydive_overlay"
    ) {
      handleLiveVoiceEvent(data);
    } else if (data.type === "ui_theme_changed") {
      applyUiTheme(data, { persist: false });
    } else if (data.type === "emergency_stop") {
      syncTurnActivityUi("IDLE", "");
      renderUserControlBanner({ state: "paused", reason: data.reason || "Stopped" });
      hydratePresenceStatus();
    } else if (data.type === "error") {
      if (data.code === "live_voice_error" || data.code === "VISION_PRIVACY_BLOCKED" || data.code === "skydive_error") {
        handleLiveVoiceEvent(data);
        return;
      }
      if (data.details && data.details.message_id) {
        pendingChunkDeltas.delete(data.details.message_id);
        streamingBubbles.delete(data.details.message_id);
      } else {
        pendingChunkDeltas.clear();
        streamingBubbles.clear();
      }
      appendMessage("error", humanizeErrorJs(data.message || "Request error"), "Notice");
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

async function sendViaSseFallback(text, profile, flags = {}) {
  const idempotencyKey =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  const userBubble = appendMessage("user", text, "You", !laptopOnline);
  const res = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      session_id: activeSessionId,
      text,
      profile,
      idempotency_key: idempotencyKey,
      verify: Boolean(flags.verify),
      critical: Boolean(flags.critical),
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
    } else if (eventName === "turn_stage") {
      handleTurnStageEvent(parsed);
    } else if (eventName === "thinking_delta") {
      handleThinkingDeltaEvent(parsed);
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
      if (parsed.metrics) {
        updateTelemetryMeter(parsed.metrics);
      } else if (parsed.full_text) {
        sessionContextChars += String(parsed.full_text).length;
        sessionOutputTokens += Math.max(1, Math.round(String(parsed.full_text).length / 4));
        updateTelemetryMeter();
      }
      syncTurnActivityUi("DONE", "");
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

function syncPLockButtons() {
  if (pLockVerifyBtn) {
    pLockVerifyBtn.classList.toggle("is-locked", pLockVerify);
    pLockVerifyBtn.setAttribute("aria-pressed", pLockVerify ? "true" : "false");
  }
  if (pLockCriticalBtn) {
    pLockCriticalBtn.classList.toggle("is-locked", pLockCritical);
    pLockCriticalBtn.setAttribute("aria-pressed", pLockCritical ? "true" : "false");
  }
  if (pLockDryRunBtn) {
    pLockDryRunBtn.classList.toggle("is-locked", pLockDryRun);
    pLockDryRunBtn.setAttribute("aria-pressed", pLockDryRun ? "true" : "false");
  }
}

function resetPLockFlags() {
  pLockVerify = false;
  pLockCritical = false;
  pLockDryRun = false;
  syncPLockButtons();
}

composerForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const rawText = messageInput.value.trim();
  if (!rawText) {
    return;
  }
  const useVerify = pLockVerify;
  const useCritical = pLockCritical;
  const text = pLockDryRun && !rawText.startsWith("[DRY-RUN]") ? `[DRY-RUN] ${rawText}` : rawText;
  messageInput.value = "";
  messageInput.rows = 1;
  resetPLockFlags();
  if (userControlBanner) {
    userControlBanner.classList.add("hidden");
  }
  const stEl = document.getElementById("active-stage-text");
  if (!activeTurnId && stEl && stEl.textContent === "Stopped") {
    syncTurnActivityUi("IDLE", "");
  }
  if (skydiveActive && ws && ws.readyState === WebSocket.OPEN && laptopOnline) {
    appendMessage("user", text, "Skydive");
    ws.send(JSON.stringify({ type: "skydive_text", text }));
    return;
  }
  if (skydiveActive && liveVoiceWs && liveVoiceWs.readyState === WebSocket.OPEN) {
    appendMessage("user", text, "Skydive");
    liveVoiceWs.send(JSON.stringify({ type: "skydive_text", text }));
    return;
  }
  if (ws && ws.readyState === WebSocket.OPEN && laptopOnline) {
    const turnId =
      typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
        ? crypto.randomUUID()
        : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
    appendMessage("user", text);
    ws.send(
      JSON.stringify({
        type: "user_message",
        turn_id: turnId,
        session_id: activeSessionId,
        text,
        profile: profileSelect.value,
        verify: useVerify,
        critical: useCritical,
      })
    );
    return;
  }
  try {
    await sendViaSseFallback(text, profileSelect.value, { verify: useVerify, critical: useCritical });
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
    syncTp7RecordLamp();
    return;
  }
  if (liveVoiceActive || (liveVoiceWs && liveVoiceWs.readyState === WebSocket.OPEN)) {
    cleanupLiveVoiceResources();
  }
  const picked = pickSupportedMime();
  if (!picked || !navigator.mediaDevices) {
    appendMessage("error", "Voice recording is unavailable in this browser.", "Voice");
    return;
  }
  try {
    postPresenceAction("start_one_shot");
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
      syncTp7RecordLamp();
      stream.getTracks().forEach((t) => t.stop());
      const actualMime = mediaRecorder.mimeType || picked.mime || "audio/mp4";
      const uploadName = picked.mime ? picked.filename : filenameForMime(actualMime);
      const blob = new Blob(audioChunks, { type: actualMime });
      if (blob.size === 0) {
        postPresenceAction("stop_one_shot");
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
        postPresenceAction("stop_one_shot");
      }
    });
    mediaRecorder.start();
    micBtn.classList.add("recording");
    syncTp7RecordLamp();
    applyPresenceStatus({ voice_mode: "one_shot" });
  } catch (err) {
    postPresenceAction("stop_one_shot");
    appendMessage("error", `Mic error: ${err.message || err}`, "Voice");
  }
});

function initCockpitShellControls() {
  const rootEl = document.documentElement;
  const themeToggleBtn = document.getElementById("theme-toggle-btn");
  const hudToggleBtn = document.getElementById("hud-toggle-btn");
  const voiceNumsBtn = document.getElementById("voice-nums-btn");
  const paletteOpenBtn = document.getElementById("palette-open-btn");
  const inspectorTabsEl = document.getElementById("inspector-tabs");
  const pilotPanel = document.getElementById("pilot-panel");
  const mobileNav = document.getElementById("mobile-nav");
  const workspaceDrawer = document.getElementById("workspace-drawer");
  const workspaceDrawerBtn = document.getElementById("workspace-drawer-btn");
  const workspaceDrawerCloseBtn = document.getElementById("workspace-drawer-close-btn");
  const workspaceDrawerScrim = document.getElementById("workspace-drawer-scrim");
  const commandPalette = document.getElementById("command-palette");
  const paletteInput = document.getElementById("palette-input");
  const paletteList = document.getElementById("palette-list");

  function openWorkspaceDrawer(tabName = "") {
    if (tabName) {
      activateInspectorTab(tabName);
    }
    workspaceDrawerOpen = true;
    if (appView) {
      appView.classList.add("drawer-open");
    }
    if (workspaceDrawer) {
      workspaceDrawer.classList.remove("is-closed");
      workspaceDrawer.classList.add("is-open");
      workspaceDrawer.setAttribute("aria-hidden", "false");
    }
    if (workspaceDrawerScrim) {
      workspaceDrawerScrim.classList.remove("hidden");
    }
    const barExpandBtn = document.getElementById("bar-expand-btn");
  if (barExpandBtn) {
    barExpandBtn.addEventListener("click", () => {
      const currentlyCompact = appView ? appView.classList.contains("is-compact") : !manualBarExpanded;
      if (currentlyCompact) {
        manualBarExpanded = true;
        barDismissedToCompact = false;
      } else {
        manualBarExpanded = false;
        barDismissedToCompact = true;
      }
      syncBarExpandState({ useTransition: true });
    });
  }
  const barCollapseBtn = document.getElementById("bar-collapse-btn");
  if (barCollapseBtn) {
    barCollapseBtn.addEventListener("click", () => {
      manualBarExpanded = false;
      barDismissedToCompact = true;
      syncBarExpandState({ useTransition: true });
    });
  }
  if (workspaceDrawerBtn) {
      workspaceDrawerBtn.setAttribute("aria-expanded", "true");
    }
    if (activeInspectorTab === "brief") {
      clearBriefUnread();
    } else if (activeInspectorTab === "orchestra") {
      clearOrchestraUnread();
    }
    hydrateTrustRules();
    hydrateYourAiSettings();
  }

  function closeWorkspaceDrawer() {
    workspaceDrawerOpen = false;
    if (appView) {
      appView.classList.remove("drawer-open");
    }
    if (workspaceDrawer) {
      workspaceDrawer.classList.remove("is-open");
      workspaceDrawer.classList.add("is-closed");
      workspaceDrawer.setAttribute("aria-hidden", "true");
    }
    if (workspaceDrawerScrim) {
      workspaceDrawerScrim.classList.add("hidden");
    }
    const barExpandBtn = document.getElementById("bar-expand-btn");
  if (barExpandBtn) {
    barExpandBtn.addEventListener("click", () => {
      const currentlyCompact = appView ? appView.classList.contains("is-compact") : !manualBarExpanded;
      if (currentlyCompact) {
        manualBarExpanded = true;
        barDismissedToCompact = false;
      } else {
        manualBarExpanded = false;
        barDismissedToCompact = true;
      }
      syncBarExpandState({ useTransition: true });
    });
  }
  const barCollapseBtn = document.getElementById("bar-collapse-btn");
  if (barCollapseBtn) {
    barCollapseBtn.addEventListener("click", () => {
      manualBarExpanded = false;
      barDismissedToCompact = true;
      syncBarExpandState({ useTransition: true });
    });
  }
  if (workspaceDrawerBtn) {
      workspaceDrawerBtn.setAttribute("aria-expanded", "false");
    }
  }

  function toggleWorkspaceDrawer() {
    if (workspaceDrawerOpen) {
      closeWorkspaceDrawer();
    } else {
      openWorkspaceDrawer();
    }
  }

  const TAB_NAMES = ["orchestra", "voice", "brief", "memory", "ops", "system"];
  const PALETTE_GROUPS = ["ACTIONS", "MISSIONS", "MEMORY", "SYSTEM"];

  function readStorage(key) {
    try {
      return typeof localStorage !== "undefined" ? localStorage.getItem(key) : null;
    } catch {
      return null;
    }
  }

  function writeStorage(key, val) {
    try {
      if (typeof localStorage !== "undefined") {
        localStorage.setItem(key, val);
      }
    } catch {
      // Ignore storage failures in restricted contexts
    }
  }

  function applyTheme(theme) {
    applyUiTheme({ appearance: theme === "light" ? "light" : "dark" }, { persist: false });
  }

  function toggleTheme() {
    const cur = rootEl && rootEl.dataset ? rootEl.dataset.theme : currentUiTheme.appearance;
    applyUiTheme({ appearance: cur === "light" ? "dark" : "light" }, { persist: true });
  }

  function renderHudTiles() {
    const grid = document.getElementById("hud-tile-grid");
    if (!grid) {
      return;
    }
    grid.textContent = "";
    const tiles = [
      { num: "1", label: "Focus Stream", sub: "Desk input", tone: "", run: () => { applyRegister("desk"); setMobileView("stream"); if (messageInput) messageInput.focus(); } },
      { num: "2", label: "Live Voice", sub: "Duplex 16kHz", tone: "is-nominal", run: () => { activateInspectorTab("voice"); toggleLiveVoice(); } },
      { num: "3", label: "Barge-In Stop", sub: "Cut audio now", tone: "is-alert", run: () => triggerBargeIn() },
      { num: "4", label: "Orchestra", sub: "5-stage DAG", tone: "", run: () => { applyRegister("desk"); activateInspectorTab("orchestra"); setMobileView("inspector"); } },
      { num: "5", label: "Morning Brief", sub: "Alerts & brief", tone: "is-caution", run: () => { applyRegister("desk"); activateInspectorTab("brief"); setMobileView("inspector"); } },
      { num: "6", label: "Memory S10", sub: "Tier-3 & FTS5", tone: "", run: () => { applyRegister("desk"); activateInspectorTab("memory"); setMobileView("inspector"); } },
      { num: "7", label: "Ops Roster", sub: "Teammates", tone: "", run: () => { applyRegister("desk"); activeOpsSubtab = "roster"; activateInspectorTab("ops"); setMobileView("inspector"); } },
      { num: "8", label: "Agent Inbox", sub: "Draft triage", tone: "", run: () => { applyRegister("desk"); activeOpsSubtab = "inbox"; activateInspectorTab("ops"); setMobileView("inspector"); } },
      { num: "9", label: "Cron Buffer", sub: "7-min delay", tone: "", run: () => { applyRegister("desk"); activeOpsSubtab = "cron"; activateInspectorTab("ops"); setMobileView("inspector"); } },
      { num: "10", label: "System S14", sub: "Hooks & audit", tone: "", run: () => { applyRegister("desk"); activateInspectorTab("system"); setMobileView("inspector"); } },
      { num: "11", label: "Flip Polarity", sub: "Dark / Bone", tone: "is-caution", run: () => toggleTheme() },
      { num: "12", label: "Exit HUD", sub: "2 ft Desk view", tone: "is-nominal", run: () => applyRegister("desk") },
    ];
    for (const t of tiles.slice(0, 12)) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = t.tone ? `hud-tile ${t.tone}` : "hud-tile";
      const numEl = document.createElement("span");
      numEl.className = "hud-tile-num";
      numEl.textContent = t.num;
      const lblEl = document.createElement("span");
      lblEl.className = "hud-tile-label";
      lblEl.textContent = t.label;
      const subEl = document.createElement("span");
      subEl.className = "hud-tile-sub";
      subEl.textContent = t.sub;
      btn.append(numEl, lblEl, subEl);
      btn.addEventListener("click", t.run);
      grid.appendChild(btn);
    }
  }

  function applyRegister(register) {
    const next = register === "hud" ? "hud" : "desk";
    if (rootEl && rootEl.dataset) {
      rootEl.dataset.register = next;
    }
    if (hudToggleBtn) {
      hudToggleBtn.textContent = next === "hud" ? "Voice HUD" : "Desk";
      hudToggleBtn.setAttribute("aria-pressed", next === "hud" ? "true" : "false");
    }
    const hudGrid = document.getElementById("hud-tile-grid");
    if (hudGrid) {
      if (next === "hud") {
        renderHudTiles();
        hudGrid.classList.remove("hidden");
        barDismissedToCompact = false;
      } else {
        hudGrid.classList.add("hidden");
      }
      syncBarExpandState();
    }
    if (voiceOverlayActive) {
      renderVoiceNumbers();
    }
    if (activeInspectorTab === "voice") {
      drawVoiceRmsFrame(!liveVoiceActive && !liveVoiceMicActive);
    }
  }

  function toggleRegister() {
    const cur = rootEl && rootEl.dataset ? rootEl.dataset.register : "desk";
    applyRegister(cur === "hud" ? "desk" : "hud");
  }

  function activateInspectorTab(tabName) {
    if (!TAB_NAMES.includes(tabName)) {
      return;
    }
    activeInspectorTab = tabName;
    if (tabName === "brief") {
      clearBriefUnread();
    } else if (tabName === "orchestra") {
      clearOrchestraUnread();
    } else if (tabName === "memory") {
      hydrateMemoryOverview();
      searchMemoryFts("");
      hydrateDayJournal();
      hydrateFileRoots();
    } else if (tabName === "ops") {
      activateOpsSubtab(activeOpsSubtab);
      hydratePlaybooks();
    } else if (tabName === "system") {
      hydrateSystemAudit();
    }
    if (inspectorTabsEl) {
      inspectorTabsEl.querySelectorAll(".inspector-tab").forEach((btn) => {
        const active = btn.dataset.tab === tabName;
        if (active) {
          btn.classList.add("is-active");
        } else {
          btn.classList.remove("is-active");
        }
        btn.setAttribute("aria-selected", active ? "true" : "false");
      });
    }
    for (const name of TAB_NAMES) {
      const pane = document.getElementById(`pane-${name}`);
      if (!pane) {
        continue;
      }
      if (name === tabName) {
        pane.classList.remove("hidden");
      } else {
        pane.classList.add("hidden");
      }
    }
    if (tabName === "voice") {
      drawVoiceRmsFrame(true);
    }
    syncVoiceCanvasLoop();
    if (voiceOverlayActive) {
      renderVoiceNumbers();
    }
  }

  function setMobileView(viewName) {
    const showInspector = viewName === "inspector";
    if (showInspector) {
      openWorkspaceDrawer();
    } else {
      closeWorkspaceDrawer();
    }
    if (pilotPanel) {
      if (showInspector) {
        pilotPanel.classList.add("mobile-inspector");
      } else {
        pilotPanel.classList.remove("mobile-inspector");
      }
    }
    if (mobileNav) {
      mobileNav.querySelectorAll(".mobile-nav-btn").forEach((btn) => {
        const active = btn.dataset.mobileView === (showInspector ? "inspector" : "stream");
        if (active) {
          btn.classList.add("is-active");
        } else {
          btn.classList.remove("is-active");
        }
      });
    }
  }

  function clearVoiceNumbers() {
    if (voiceFadeTimer !== null) {
      clearTimeout(voiceFadeTimer);
      voiceFadeTimer = null;
    }
    voiceControlMap.clear();
    if (appView && typeof appView.querySelectorAll === "function") {
      appView.querySelectorAll(".voice-num-badge").forEach((b) => b.remove());
    }
  }

  function scheduleVoiceFade() {
    if (voiceFadeTimer !== null) {
      clearTimeout(voiceFadeTimer);
      voiceFadeTimer = null;
    }
    if (!voiceOverlayActive || !appView || typeof appView.querySelectorAll !== "function") {
      return;
    }
    appView.querySelectorAll(".voice-num-badge").forEach((b) => b.classList.remove("is-faded"));
    voiceFadeTimer = setTimeout(() => {
      if (!voiceOverlayActive || !appView) {
        return;
      }
      appView.querySelectorAll(".voice-num-badge").forEach((b) => b.classList.add("is-faded"));
    }, 8000);
  }

  function isControlVisible(el) {
    if (!el || el.disabled) {
      return false;
    }
    let cur = el;
    while (cur && cur !== appView) {
      if (cur.classList && cur.classList.contains("hidden")) {
        return false;
      }
      cur = cur.parentNode;
    }
    if (typeof el.getBoundingClientRect === "function") {
      const rect = el.getBoundingClientRect();
      if (!rect || rect.width <= 0 || rect.height <= 0) {
        return false;
      }
    }
    return true;
  }

  function renderVoiceNumbers() {
    clearVoiceNumbers();
    if (!voiceOverlayActive || !appView || typeof appView.querySelectorAll !== "function") {
      return;
    }
    const candidates = Array.from(appView.querySelectorAll("button, select, input, textarea"));
    let num = 0;
    for (const el of candidates) {
      if (num >= 25) {
        break;
      }
      if (!isControlVisible(el)) {
        continue;
      }
      num += 1;
      voiceControlMap.set(num, el);
      const badge = document.createElement("span");
      badge.className = "voice-num-badge";
      badge.textContent = String(num);
      const tag = String(el.tagName || "").toUpperCase();
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
        badge.classList.add("is-inline");
        if (el.parentNode) {
          if (typeof el.parentNode.insertBefore === "function") {
            el.parentNode.insertBefore(badge, el.nextSibling || null);
          } else if (typeof el.parentNode.appendChild === "function") {
            el.parentNode.appendChild(badge);
          }
        }
      } else {
        if (el.classList) {
          el.classList.add("voice-num-anchor");
        }
        el.appendChild(badge);
      }
    }
    scheduleVoiceFade();
  }

  function toggleVoiceNumbers(forceState) {
    voiceOverlayActive = typeof forceState === "boolean" ? forceState : !voiceOverlayActive;
    if (voiceNumsBtn) {
      voiceNumsBtn.setAttribute("aria-pressed", voiceOverlayActive ? "true" : "false");
    }
    if (voiceOverlayActive) {
      renderVoiceNumbers();
    } else {
      clearVoiceNumbers();
    }
  }

  function activateVoiceNumber(num) {
    if (!Number.isInteger(num) || num < 1 || num > 25) {
      return false;
    }
    if (!voiceOverlayActive) {
      toggleVoiceNumbers(true);
    }
    const target = voiceControlMap.get(num);
    if (!target) {
      return false;
    }
    const tag = String(target.tagName || "").toUpperCase();
    if (typeof target.focus === "function") {
      target.focus();
    }
    if (tag !== "INPUT" && tag !== "TEXTAREA" && tag !== "SELECT" && typeof target.click === "function") {
      target.click();
    }
    scheduleVoiceFade();
    return true;
  }

  function triggerEmergencyStop() {
    fetch("/api/emergency-stop", {
      method: "POST",
      credentials: "same-origin",
    }).catch(() => {});
    triggerBargeIn();
    syncTurnActivityUi("IDLE", "");
    hydratePresenceStatus();
  }

  const paletteCommands = [
    {
      id: "cmd-theme-teal",
      group: "ACTIONS",
      label: "Switch Liquid Glass Tint: Deep Oceanic Teal",
      alias: "theme teal",
      shortcut: "",
      run: () => applyUiTheme({ accent: "teal" }, { persist: true }),
    },
    {
      id: "cmd-theme-rust",
      group: "ACTIONS",
      label: "Switch Liquid Glass Tint: Burnished Copper Rust",
      alias: "theme rust",
      shortcut: "",
      run: () => applyUiTheme({ accent: "rust" }, { persist: true }),
    },
    {
      id: "cmd-theme-obsidian",
      group: "ACTIONS",
      label: "Switch Liquid Glass Tint: Smoked Obsidian",
      alias: "theme obsidian",
      shortcut: "",
      run: () => applyUiTheme({ accent: "obsidian" }, { persist: true }),
    },
    {
      id: "cmd-theme-cobalt",
      group: "ACTIONS",
      label: "Switch Liquid Glass Tint: Electric Sapphire",
      alias: "theme cobalt",
      shortcut: "",
      run: () => applyUiTheme({ accent: "cobalt" }, { persist: true }),
    },
    {
      id: "cmd-theme-sage",
      group: "ACTIONS",
      label: "Switch Liquid Glass Tint: Botanical Mist Sage",
      alias: "theme sage",
      shortcut: "",
      run: () => applyUiTheme({ accent: "sage" }, { persist: true }),
    },
    {
      id: "cmd-mode-background",
      group: "ACTIONS",
      label: "Switch Mode: Quiet",
      alias: "mode quiet background",
      shortcut: "",
      run: () => postPresenceAction("set_execution_mode", "background"),
    },
    {
      id: "cmd-mode-guide",
      group: "ACTIONS",
      label: "Switch Mode: Guide Me",
      alias: "mode guide me",
      shortcut: "",
      run: () => postPresenceAction("set_execution_mode", "guide"),
    },
    {
      id: "cmd-mode-dry-run",
      group: "ACTIONS",
      label: "Switch Mode: Preview Only",
      alias: "mode preview only dry-run",
      shortcut: "",
      run: () => postPresenceAction("set_execution_mode", "dry_run"),
    },
    {
      id: "cmd-mode-drive",
      group: "ACTIONS",
      label: "Switch Mode: Active Control",
      alias: "mode active control drive",
      shortcut: "",
      run: () => postPresenceAction("set_execution_mode", "drive"),
    },
    {
      id: "cmd-toggle-private-mode",
      group: "ACTIONS",
      label: "Toggle Private Mode",
      alias: "private",
      shortcut: "",
      run: () => postPresenceAction("toggle_private_mode"),
    },
    {
      id: "cmd-emergency-stop",
      group: "ACTIONS",
      label: "Emergency STOP",
      alias: "emergency stop",
      shortcut: "",
      run: () => triggerEmergencyStop(),
    },
    {
      id: "cmd-focus-composer",
      group: "ACTIONS",
      label: "Focus Message Composer",
      alias: "compose",
      shortcut: "/",
      run: () => {
        setMobileView("stream");
        if (messageInput) {
          messageInput.focus();
        }
      },
    },
    {
      id: "cmd-refresh-health",
      group: "ACTIONS",
      label: "Refresh Relay & Watchdog Health",
      alias: "health",
      shortcut: "",
      run: () => {
        checkRelayHealth();
      },
    },
    {
      id: "cmd-toggle-live-voice",
      group: "ACTIONS",
      label: "Toggle Live Voice",
      alias: "voice",
      shortcut: "G V",
      run: () => {
        activateInspectorTab("voice");
        setMobileView("inspector");
        toggleLiveVoice();
      },
    },
    {
      id: "cmd-toggle-skydive",
      group: "ACTIONS",
      label: "Toggle Skydive Mode (Live Vision+Audio)",
      alias: "skydive",
      shortcut: "Ctrl+Alt+V",
      run: () => toggleSkydiveMode(),
    },
    {
      id: "cmd-toggle-skydive-input",
      group: "ACTIONS",
      label: "Switch Skydive Voice / Text Input",
      alias: "steer",
      shortcut: "Alt+D",
      run: () => toggleSkydiveInputMode(),
    },
    {
      id: "cmd-toggle-skydive-silent",
      group: "ACTIONS",
      label: "Toggle Skydive Silent Text-Overlay Reply",
      alias: "silent",
      shortcut: "",
      run: () => toggleSkydiveSilentOverlay(),
    },
    {
      id: "cmd-barge-in",
      group: "ACTIONS",
      label: "Barge-In / Stop Audio",
      alias: "stop",
      shortcut: "",
      run: () => {
        triggerBargeIn();
      },
    },
    {
      id: "cmd-toggle-screen-share",
      group: "ACTIONS",
      label: "Toggle 1 FPS Screen Share",
      alias: "share",
      shortcut: "",
      run: () => {
        toggleScreenShare();
      },
    },
    {
      id: "cmd-launch-orchestra",
      group: "MISSIONS",
      label: "Launch Orchestra Run",
      alias: "orch",
      shortcut: "G O",
      run: () => {
        activateInspectorTab("orchestra");
        setMobileView("inspector");
        const goalEl = document.getElementById("orchestra-goal");
        if (goalEl && typeof goalEl.focus === "function") {
          goalEl.focus();
        }
      },
    },
    {
      id: "cmd-tab-orchestra",
      group: "MISSIONS",
      label: "Inspector: Orchestra DAG",
      alias: "dag",
      shortcut: "G O",
      run: () => {
        activateInspectorTab("orchestra");
        setMobileView("inspector");
      },
    },
    {
      id: "cmd-tab-voice",
      group: "MISSIONS",
      label: "Inspector: Live Voice DSP",
      alias: "dsp",
      shortcut: "G V",
      run: () => {
        activateInspectorTab("voice");
        setMobileView("inspector");
      },
    },
    {
      id: "cmd-tab-brief",
      group: "MISSIONS",
      label: "Inspector: Morning Brief",
      alias: "brief",
      shortcut: "G B",
      run: () => {
        activateInspectorTab("brief");
        setMobileView("inspector");
      },
    },
    {
      id: "cmd-tab-roster",
      group: "MISSIONS",
      label: "Open Roster (Teammates)",
      alias: "roster",
      shortcut: "G R",
      run: () => {
        activeOpsSubtab = "roster";
        activateInspectorTab("ops");
        setMobileView("inspector");
      },
    },
    {
      id: "cmd-tab-inbox",
      group: "MISSIONS",
      label: "Open Agent Inbox",
      alias: "inbox",
      shortcut: "G I",
      run: () => {
        activeOpsSubtab = "inbox";
        activateInspectorTab("ops");
        setMobileView("inspector");
      },
    },
    {
      id: "cmd-tab-cron",
      group: "MISSIONS",
      label: "Open Cron & Buffer",
      alias: "cron",
      shortcut: "G C",
      run: () => {
        activeOpsSubtab = "cron";
        activateInspectorTab("ops");
        setMobileView("inspector");
      },
    },
    {
      id: "cmd-tab-memory",
      group: "MEMORY",
      label: "Open Memory Inspector (S10)",
      alias: "memory",
      shortcut: "G M",
      run: () => {
        activateInspectorTab("memory");
        setMobileView("inspector");
      },
    },
    {
      id: "cmd-tab-system",
      group: "SYSTEM",
      label: "Open System & Hooks Audit (S14)",
      alias: "system",
      shortcut: "G S",
      run: () => {
        activateInspectorTab("system");
        setMobileView("inspector");
      },
    },
    {
      id: "cmd-open-outbound-log",
      group: "SYSTEM",
      label: "Open Outbound Payload Log",
      alias: "outbound",
      shortcut: "",
      run: () => {
        activateInspectorTab("system");
        setMobileView("inspector");
        hydrateOutboundLog();
        const panel = document.getElementById("outbound-log-panel");
        if (panel && typeof panel.scrollIntoView === "function") {
          panel.scrollIntoView({ block: "nearest" });
        }
      },
    },
    {
      id: "cmd-toggle-theme",
      group: "SYSTEM",
      label: "Switch Polarity (Espresso Dark / Warm Bone Light)",
      alias: "theme",
      shortcut: "Alt+T",
      run: () => toggleTheme(),
    },
    {
      id: "cmd-toggle-hud",
      group: "SYSTEM",
      label: "Toggle Lean-Back Voice HUD Register",
      alias: "hud",
      shortcut: "Ctrl+Shift+H",
      run: () => toggleRegister(),
    },
    {
      id: "cmd-toggle-voice-nums",
      group: "SYSTEM",
      label: "Toggle Voice Numbers (1–25)",
      alias: "nums",
      shortcut: "Alt+N",
      run: () => toggleVoiceNumbers(),
    },
    {
      id: "cmd-undo-action",
      group: "SYSTEM",
      label: "Undo Last Action",
      alias: "undo",
      shortcut: "Ctrl+Shift+Z",
      run: () => triggerUndoAction(),
    },
    {
      id: "cmd-toggle-focus-guard",
      group: "SYSTEM",
      label: "Toggle Focus Guard",
      alias: "focus",
      shortcut: "",
      run: () => toggleFocusGuard(),
    },
    {
      id: "cmd-screen-region-actions",
      group: "SYSTEM",
      label: "Open Screen-Region Actions",
      alias: "region",
      shortcut: "Ctrl+Alt+C",
      run: () => openRegionActionPanel(),
    },
    {
      id: "cmd-lock-session",
      group: "SYSTEM",
      label: "Lock Sushi Session",
      alias: "lock",
      shortcut: "",
      run: () => {
        if (logoutBtn && typeof logoutBtn.click === "function") {
          logoutBtn.click();
        }
      },
    },
  ];

  let filteredCommands = [];
  let selectedIndex = 0;

  function updatePaletteSelection() {
    if (!paletteList || !paletteInput) {
      return;
    }
    const items = Array.from(paletteList.querySelectorAll(".palette-item"));
    items.forEach((btn, idx) => {
      if (idx === selectedIndex) {
        btn.classList.add("is-selected");
        btn.setAttribute("aria-selected", "true");
        paletteInput.setAttribute("aria-activedescendant", btn.id);
      } else {
        btn.classList.remove("is-selected");
        btn.setAttribute("aria-selected", "false");
      }
    });
    if (items.length === 0) {
      paletteInput.setAttribute("aria-activedescendant", "");
    }
  }

  function renderPaletteList(queryText) {
    if (!paletteList) {
      return;
    }
    const q = String(queryText || "").trim().toLowerCase();
    filteredCommands = paletteCommands.filter(
      (cmd) =>
        !q ||
        cmd.label.toLowerCase().includes(q) ||
        cmd.group.toLowerCase().includes(q) ||
        (cmd.alias && cmd.alias.toLowerCase().includes(q))
    );
    paletteList.textContent = "";
    selectedIndex = 0;

    for (const groupName of PALETTE_GROUPS) {
      const groupItems = filteredCommands.filter((c) => c.group === groupName);
      if (groupItems.length === 0) {
        continue;
      }
      const groupHeader = document.createElement("div");
      groupHeader.className = "palette-group-label";
      groupHeader.textContent = groupName;
      paletteList.appendChild(groupHeader);

      for (const cmd of groupItems) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.id = cmd.id;
        btn.className = "palette-item";
        btn.setAttribute("role", "option");
        const labelSpan = document.createElement("span");
        labelSpan.textContent = cmd.label;
        const rightSpan = document.createElement("span");
        rightSpan.className = "palette-item-right";
        if (cmd.alias) {
          const aliasSpan = document.createElement("span");
          aliasSpan.className = "palette-voice-alias";
          aliasSpan.textContent = `"${cmd.alias}"`;
          rightSpan.appendChild(aliasSpan);
        }
        if (cmd.shortcut) {
          const keySpan = document.createElement("kbd");
          keySpan.className = "palette-keycap";
          keySpan.textContent = cmd.shortcut;
          rightSpan.appendChild(keySpan);
        }
        btn.append(labelSpan, rightSpan);
        btn.addEventListener("click", () => {
          closePalette();
          cmd.run();
        });
        paletteList.appendChild(btn);
      }
    }
    updatePaletteSelection();
  }

  function openPalette() {
    if (!commandPalette || !paletteInput) {
      return;
    }
    commandPalette.classList.remove("hidden");
    paletteInput.value = "";
    renderPaletteList("");
    paletteInput.focus();
  }

  function closePalette() {
    if (!commandPalette) {
      return;
    }
    commandPalette.classList.add("hidden");
  }

  applyUiTheme({
    accent: readStorage("sushi_accent") || "teal",
    appearance: readStorage("sushi_theme") || "dark",
    reduce_transparency: readStorage("sushi_reduce_transparency") === "1",
  }, { persist: false });
  applyRegister("desk");

  const themeSwatchBtn = document.getElementById("theme-swatch-btn");
  const themePopover = document.getElementById("theme-popover");
  if (themeSwatchBtn && themePopover) {
    themeSwatchBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = themePopover.classList.contains("hidden");
      themePopover.classList.toggle("hidden", !willOpen);
      themeSwatchBtn.setAttribute("aria-expanded", willOpen ? "true" : "false");
    });
    if (typeof document.addEventListener === "function") {
      document.addEventListener("click", (e) => {
        if (
          !themePopover.classList.contains("hidden") &&
          !themePopover.contains(e.target) &&
          e.target !== themeSwatchBtn &&
          !themeSwatchBtn.contains(e.target)
        ) {
          themePopover.classList.add("hidden");
          themeSwatchBtn.setAttribute("aria-expanded", "false");
        }
      });
    }
  }
  if (typeof document.querySelectorAll === "function") {
    document.querySelectorAll("[data-accent-choice]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const chosen = btn.dataset ? btn.dataset.accentChoice : "teal";
        applyUiTheme({ accent: chosen }, { persist: true });
        if (themePopover && themeSwatchBtn) {
          themePopover.classList.add("hidden");
          themeSwatchBtn.setAttribute("aria-expanded", "false");
        }
      });
    });
  }
  for (const rtId of ["reduce-transparency-toggle", "popover-rt-btn"]) {
    const rtBtn = document.getElementById(rtId);
    if (rtBtn) {
      rtBtn.addEventListener("click", () => {
        applyUiTheme({ reduce_transparency: !currentUiTheme.reduce_transparency }, { persist: true });
      });
    }
  }
  const actionSpeedSel = document.getElementById("action-speed-select");
  if (actionSpeedSel) {
    actionSpeedSel.addEventListener("change", () => {
      fetch("/api/settings/action-speed", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ speed: String(actionSpeedSel.value || "normal") }),
      }).catch(() => {});
    });
  }
  const settingsShortcutSel = document.getElementById("settings-shortcut-select");
  if (settingsShortcutSel) {
    settingsShortcutSel.addEventListener("change", () => {
      fetch("/api/settings/startup", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ hold_to_talk_shortcut: String(settingsShortcutSel.value || "ctrl+space") }),
      }).catch(() => {});
    });
  }
  const startLoginToggle = document.getElementById("start-at-login-toggle");
  if (startLoginToggle) {
    startLoginToggle.addEventListener("change", () => {
      fetch("/api/settings/startup", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ start_at_login: Boolean(startLoginToggle.checked) }),
      }).catch(() => {});
    });
  }
  const devModeToggle = document.getElementById("developer-mode-toggle");
  if (devModeToggle) {
    devModeToggle.addEventListener("change", () => {
      applyDeveloperMode(Boolean(devModeToggle.checked), { persist: true });
    });
  }
  const checkUpdatesBtn = document.getElementById("check-updates-btn");
  if (checkUpdatesBtn) {
    checkUpdatesBtn.addEventListener("click", async () => {
      const readout = document.getElementById("update-status-readout");
      if (readout) {
        readout.textContent = "Checking for updates…";
      }
      try {
        const res = await fetch("/api/updates/check", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        });
        const data = await res.json().catch(() => ({}));
        if (readout) {
          if (data.staged && data.version) {
            readout.textContent = `v${data.version} ready — installs when you quit`;
          } else if (data.status === "no_feed_configured") {
            readout.textContent = `v${data.current_version || "1.0.0"} · Up to date`;
          } else {
            readout.textContent = res.ok ? `v${data.version || "1.0.0"} · Up to date` : "Update check failed";
          }
        }
      } catch {
        if (readout) {
          readout.textContent = "Update check failed";
        }
      }
    });
  }

  if (themeToggleBtn) {
    themeToggleBtn.addEventListener("click", toggleTheme);
  }
  if (hudToggleBtn) {
    hudToggleBtn.addEventListener("click", toggleRegister);
  }
  if (voiceNumsBtn) {
    voiceNumsBtn.addEventListener("click", () => {
      toggleVoiceNumbers();
      postPresenceAction(voiceOverlayActive ? "show_voice_numbers" : "hide_voice_numbers");
    });
  }
  if (paletteOpenBtn) {
    paletteOpenBtn.addEventListener("click", openPalette);
  }
  const barExpandBtn = document.getElementById("bar-expand-btn");
  if (barExpandBtn) {
    barExpandBtn.addEventListener("click", () => {
      const currentlyCompact = appView ? appView.classList.contains("is-compact") : !manualBarExpanded;
      if (currentlyCompact) {
        manualBarExpanded = true;
        barDismissedToCompact = false;
      } else {
        manualBarExpanded = false;
        barDismissedToCompact = true;
      }
      syncBarExpandState({ useTransition: true });
    });
  }
  const barCollapseBtn = document.getElementById("bar-collapse-btn");
  if (barCollapseBtn) {
    barCollapseBtn.addEventListener("click", () => {
      manualBarExpanded = false;
      barDismissedToCompact = true;
      syncBarExpandState({ useTransition: true });
    });
  }
  if (workspaceDrawerBtn) {
    workspaceDrawerBtn.addEventListener("click", toggleWorkspaceDrawer);
  }
  if (workspaceDrawerCloseBtn) {
    workspaceDrawerCloseBtn.addEventListener("click", closeWorkspaceDrawer);
  }
  if (workspaceDrawerScrim) {
    workspaceDrawerScrim.addEventListener("click", closeWorkspaceDrawer);
  }
  const modeOneShotBtn = document.getElementById("mode-one-shot-btn");
  if (modeOneShotBtn && micBtn) {
    modeOneShotBtn.addEventListener("click", () => micBtn.click());
  }
  const modeLiveBtn = document.getElementById("mode-live-jarvis-btn");
  if (modeLiveBtn) {
    modeLiveBtn.addEventListener("click", () => toggleLiveVoice());
  }
  const dockLiveBtn = document.getElementById("dock-live-btn");
  if (dockLiveBtn) {
    dockLiveBtn.addEventListener("click", () => toggleLiveVoice());
  }
  const skydiveToggleBtn = document.getElementById("skydive-toggle-btn");
  if (skydiveToggleBtn) {
    skydiveToggleBtn.addEventListener("click", () => toggleSkydiveMode());
  }
  const skydiveInputBtn = document.getElementById("skydive-input-mode-btn");
  if (skydiveInputBtn) {
    skydiveInputBtn.addEventListener("click", () => toggleSkydiveInputMode());
  }
  const skydiveSilentBtn = document.getElementById("skydive-silent-overlay-btn");
  if (skydiveSilentBtn) {
    skydiveSilentBtn.addEventListener("click", () => toggleSkydiveSilentOverlay());
  }
  const circleSearchBtn = document.getElementById("circle-search-btn");
  if (circleSearchBtn) {
    circleSearchBtn.addEventListener("click", () => {
      postPresenceAction("circle_search");
    });
  }
  const execModeBtns = [
    ["exec-mode-bg-btn", "background"],
    ["exec-mode-guide-btn", "guide"],
    ["exec-mode-dryrun-btn", "dry_run"],
    ["exec-mode-drive-btn", "drive"],
  ];
  for (const [btnId, modeVal] of execModeBtns) {
    const btnEl = document.getElementById(btnId);
    if (btnEl) {
      btnEl.addEventListener("click", () => {
        postPresenceAction("set_execution_mode", modeVal);
      });
    }
  }
  const privModeBtn = document.getElementById("private-mode-btn");
  if (privModeBtn) {
    privModeBtn.addEventListener("click", () => {
      postPresenceAction("toggle_private_mode");
    });
  }
  const emergencyStopBtn = document.getElementById("emergency-stop-btn");
  if (emergencyStopBtn) {
    emergencyStopBtn.addEventListener("click", () => {
      triggerEmergencyStop();
    });
  }
  const turnStopBtn = document.getElementById("turn-stop-btn");
  if (turnStopBtn) {
    turnStopBtn.addEventListener("click", async () => {
      const tid = activeTurnId;
      if (tid) {
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: "turn_abort", turn_id: tid }));
        } else {
          await fetch(`/api/turns/${encodeURIComponent(tid)}/abort`, {
            method: "POST",
            credentials: "same-origin",
          }).catch(() => {});
        }
      }
      triggerBargeIn();
      syncTurnActivityUi("IDLE", "");
    });
  }
  if (messageInput && typeof messageInput.addEventListener === "function") {
    messageInput.addEventListener("input", () => {
      const val = String(messageInput.value || "");
      const lineCount = Math.min(6, Math.max(1, val.split("\n").length + Math.floor(val.length / 84)));
      messageInput.rows = lineCount;
    });
    messageInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault();
        if (composerForm && typeof composerForm.requestSubmit === "function") {
          composerForm.requestSubmit();
        } else if (composerForm && typeof composerForm.dispatchEvent === "function") {
          composerForm.dispatchEvent(new Event("submit", { cancelable: true }));
        }
      }
    });
  }
  if (pLockVerifyBtn) {
    pLockVerifyBtn.addEventListener("click", () => {
      pLockVerify = !pLockVerify;
      syncPLockButtons();
    });
  }
  if (pLockCriticalBtn) {
    pLockCriticalBtn.addEventListener("click", () => {
      pLockCritical = !pLockCritical;
      syncPLockButtons();
    });
  }
  if (pLockDryRunBtn) {
    pLockDryRunBtn.addEventListener("click", () => {
      pLockDryRun = !pLockDryRun;
      syncPLockButtons();
    });
  }
  if (rhinoClearBtn) {
    rhinoClearBtn.addEventListener("click", () => {
      if (messageInput) {
        messageInput.value = "";
        messageInput.rows = 1;
      }
      if (chatFeed) {
        chatFeed.textContent = "";
      }
      archivedBlocks.length = 0;
      streamingBubbles.clear();
      manualBarExpanded = false;
      barDismissedToCompact = false;
      resetPLockFlags();
      syncBarExpandState({ useTransition: true });
      if (messageInput && typeof messageInput.focus === "function") {
        messageInput.focus();
      }
    });
  }
  const peekOverlay = document.getElementById("peek-overlay");
  const peekCloseBtn = document.getElementById("peek-close-btn");
  if (peekCloseBtn) {
    peekCloseBtn.addEventListener("click", closePeekOverlay);
  }
  if (peekOverlay) {
    peekOverlay.addEventListener("click", (e) => {
      if (e.target === peekOverlay) {
        closePeekOverlay();
      }
    });
  }
  const introBlock = chatFeed && typeof chatFeed.querySelector === "function" ? chatFeed.querySelector(".intro-msg") : null;
  const introPeekBtn = introBlock && typeof introBlock.querySelector === "function" ? introBlock.querySelector(".op-peek-btn") : null;
  if (introPeekBtn && introBlock) {
    introPeekBtn.addEventListener("click", () => openPeekOverlay(introBlock));
    introBlock.addEventListener("keydown", (e) => {
      if (e.key === " " && document.activeElement === introBlock) {
        e.preventDefault();
        openPeekOverlay(introBlock);
      }
    });
  }
  if (inspectorTabsEl) {
    inspectorTabsEl.addEventListener("click", (e) => {
      const btn = e.target && e.target.closest ? e.target.closest(".inspector-tab") : null;
      if (btn && btn.dataset && btn.dataset.tab) {
        activateInspectorTab(btn.dataset.tab);
      }
    });
  }
  if (mobileNav) {
    mobileNav.addEventListener("click", (e) => {
      const btn = e.target && e.target.closest ? e.target.closest(".mobile-nav-btn") : null;
      if (btn && btn.dataset && btn.dataset.mobileView) {
        setMobileView(btn.dataset.mobileView);
      }
    });
  }
  if (commandPalette) {
    commandPalette.addEventListener("click", (e) => {
      if (e.target === commandPalette) {
        closePalette();
      }
    });
  }
  if (paletteInput) {
    paletteInput.addEventListener("input", () => {
      renderPaletteList(paletteInput.value);
    });
    paletteInput.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (filteredCommands.length > 0) {
          selectedIndex = (selectedIndex + 1) % filteredCommands.length;
          updatePaletteSelection();
        }
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        if (filteredCommands.length > 0) {
          selectedIndex = (selectedIndex - 1 + filteredCommands.length) % filteredCommands.length;
          updatePaletteSelection();
        }
      } else if (e.key === "Enter") {
        e.preventDefault();
        const numMatch = /^#(\d{1,2})$/.exec(String(paletteInput.value || "").trim());
        if (numMatch) {
          const n = Number(numMatch[1]);
          closePalette();
          activateVoiceNumber(n);
          return;
        }
        const chosen = filteredCommands[selectedIndex];
        if (chosen) {
          closePalette();
          chosen.run();
        }
      } else if (e.key === "Tab") {
        e.preventDefault();
        if (filteredCommands.length > 0) {
          const curGroup = filteredCommands[selectedIndex] ? filteredCommands[selectedIndex].group : "";
          const nextIdx = filteredCommands.findIndex((c, idx) => idx > selectedIndex && c.group !== curGroup);
          selectedIndex = nextIdx >= 0 ? nextIdx : 0;
          updatePaletteSelection();
        }
      } else if (e.key === "Escape") {
        e.preventDefault();
        closePalette();
      }
    });
  }

  if (typeof document.addEventListener === "function") {
    const refreshVoiceActivity = () => {
      if (voiceOverlayActive) {
        scheduleVoiceFade();
      }
    };
    document.addEventListener("pointerdown", refreshVoiceActivity);
    document.addEventListener("keydown", (e) => {
      refreshVoiceActivity();
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        if (commandPalette && !commandPalette.classList.contains("hidden")) {
          closePalette();
        } else {
          openPalette();
        }
      } else if (e.altKey && e.key.toLowerCase() === "t") {
        e.preventDefault();
        toggleTheme();
      } else if (e.altKey && e.key.toLowerCase() === "d") {
        e.preventDefault();
        toggleSkydiveInputMode();
      } else if (e.ctrlKey && e.altKey && e.key.toLowerCase() === "v") {
        e.preventDefault();
        toggleSkydiveMode();
      } else if (e.altKey && e.key.toLowerCase() === "n") {
        e.preventDefault();
        toggleVoiceNumbers();
      } else if (e.altKey && /^[1-9]$/.test(e.key)) {
        e.preventDefault();
        activateVoiceNumber(Number(e.key));
      } else if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === "h") {
        e.preventDefault();
        toggleRegister();
      } else if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "z") {
        e.preventDefault();
        triggerUndoAction();
      } else if (e.ctrlKey && e.altKey && e.key.toLowerCase() === "c") {
        e.preventDefault();
        openRegionActionPanel();
      } else if (e.key === "Escape" && peekOverlayOpen) {
        e.preventDefault();
        closePeekOverlay();
      } else if (e.key === " " && peekOverlayOpen) {
        e.preventDefault();
        closePeekOverlay();
      } else if (e.key === "Escape" && regionPanelOpen) {
        e.preventDefault();
        closeRegionActionPanel();
      } else if (e.key === "Escape" && commandPalette && !commandPalette.classList.contains("hidden")) {
        e.preventDefault();
        closePalette();
      } else if (e.key === "Escape" && workspaceDrawerOpen) {
        e.preventDefault();
        closeWorkspaceDrawer();
      } else if (!e.ctrlKey && !e.metaKey && !e.altKey) {
        const activeTag =
          document && document.activeElement
            ? String(document.activeElement.tagName || "").toUpperCase()
            : "";
        const inField = activeTag === "INPUT" || activeTag === "TEXTAREA" || activeTag === "SELECT";
        const palOpen = commandPalette && !commandPalette.classList.contains("hidden");
        if (!inField && !palOpen) {
          const k = String(e.key || "").toLowerCase();
          if (chordPendingG) {
            chordPendingG = false;
            if (chordTimer !== null) {
              clearTimeout(chordTimer);
              chordTimer = null;
            }
            if (k === "o") {
              activateInspectorTab("orchestra");
              setMobileView("inspector");
            } else if (k === "v") {
              activateInspectorTab("voice");
              setMobileView("inspector");
            } else if (k === "b") {
              activateInspectorTab("brief");
              setMobileView("inspector");
            } else if (k === "m") {
              activateInspectorTab("memory");
              setMobileView("inspector");
            } else if (k === "r") {
              activeOpsSubtab = "roster";
              activateInspectorTab("ops");
              setMobileView("inspector");
            } else if (k === "i") {
              activeOpsSubtab = "inbox";
              activateInspectorTab("ops");
              setMobileView("inspector");
            } else if (k === "c") {
              activeOpsSubtab = "cron";
              activateInspectorTab("ops");
              setMobileView("inspector");
            } else if (k === "s") {
              activateInspectorTab("system");
              setMobileView("inspector");
            }
          } else if (k === "g") {
            chordPendingG = true;
            if (chordTimer !== null) clearTimeout(chordTimer);
            chordTimer = setTimeout(() => {
              chordPendingG = false;
              chordTimer = null;
            }, 1000);
          }
        }
      }
    });
  }

  cockpitControlsApi = {
    setMobileView,
    activateInspectorTab,
    toggleVoiceNumbers,
    activateVoiceNumber,
    refreshVoiceNumbers: () => {
      if (voiceOverlayActive) renderVoiceNumbers();
    },
  };
}

initCockpitShellControls();
initOrchestraCockpit();
initLiveVoiceDeck();
initMemoryControlCenter();
initOpsControlCenter();
initSystemAuditControlCenter();
initPhase6aControls();

let activeRegionId = "";
let regionPanelOpen = false;

function setUndoStatus(text, isError = false) {
  const statusEl = document.getElementById("bar-undo-status");
  if (!statusEl) {
    return;
  }
  statusEl.textContent = String(text || "");
  toggleClass(statusEl, "hidden", !text);
  toggleClass(statusEl, "is-error", Boolean(isError));
}

async function triggerUndoAction(actionId = "") {
  setUndoStatus("Undoing…", false);
  try {
    const payload = actionId ? { action_id: actionId } : {};
    const res = await fetch("/api/undo", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.ok === false) {
      const msg = data.message || data.detail || `Undo failed (${res.status})`;
      setUndoStatus(msg, true);
      return data;
    }
    const okMsg = data.message || "Last action undone.";
    setUndoStatus(okMsg, false);
    return data;
  } catch {
    setUndoStatus("Network error running undo.", true);
    return null;
  }
}

function formatFocusReasonLabel(reason) {
  const norm = String(reason || "").trim().toLowerCase();
  if (!norm) return "";
  if (norm === "active_call") return "In Call";
  if (norm === "presentation") return "Presenting";
  if (norm === "fullscreen") return "Fullscreen";
  if (norm === "quiet_time") return "Quiet Hours";
  if (norm === "manual") return "Manual";
  return norm.replace(/_/g, " ");
}

function applyFocusGuardState(data) {
  if (!data || typeof data !== "object" || typeof data.is_quiet === "undefined") {
    return;
  }
  const btn = document.getElementById("bar-focus-btn");
  const labelEl = document.getElementById("bar-focus-label");
  const badgeEl = document.getElementById("bar-focus-badge");
  const isQuiet = Boolean(data.is_quiet);
  const reasonLabel = formatFocusReasonLabel(data.reason);
  const queued = Number(data.queued_count || 0);
  if (btn) {
    btn.setAttribute("aria-pressed", isQuiet ? "true" : "false");
    toggleClass(btn, "is-quiet-active", isQuiet);
  }
  if (labelEl) {
    labelEl.textContent = isQuiet
      ? (reasonLabel ? `Quiet (${reasonLabel})` : "Quiet On")
      : "Focus Guard";
  }
  if (badgeEl) {
    badgeEl.textContent = String(queued);
    toggleClass(badgeEl, "hidden", queued <= 0);
  }
}

async function hydrateFocusGuard() {
  try {
    const res = await fetch("/api/focus-guard", { credentials: "same-origin" });
    if (!res.ok) return;
    const data = await res.json().catch(() => ({}));
    applyFocusGuardState(data);
  } catch {
    // Non-fatal when offline
  }
}

async function toggleFocusGuard() {
  try {
    const res = await fetch("/api/focus-guard", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "toggle" }),
    });
    if (!res.ok) return null;
    const data = await res.json().catch(() => ({}));
    applyFocusGuardState(data);
    return data;
  } catch {
    return null;
  }
}

function isRegionPanelOpen() {
  return regionPanelOpen;
}

function renderRegionChips(chips) {
  const bar = document.getElementById("region-chips-bar");
  if (!bar || !Array.isArray(chips) || chips.length === 0) {
    return;
  }
  bar.textContent = "";
  for (const chip of chips) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "glass-pill-btn region-chip-btn";
    if (chip.requires_safety_gate) {
      btn.classList.add("is-safety-gated");
    }
    const actionId = String(chip.action_id || "");
    btn.setAttribute("data-region-action", actionId);
    btn.textContent = String(chip.label || actionId || "");
    btn.addEventListener("click", () => {
      dispatchRegionChipAction(actionId);
    });
    bar.appendChild(btn);
  }
}

async function hydrateRegionChips() {
  try {
    const res = await fetch("/api/region/chips", { credentials: "same-origin" });
    if (!res.ok) return;
    const data = await res.json().catch(() => ({}));
    if (Array.isArray(data.chips) && data.chips.length > 0) {
      renderRegionChips(data.chips);
    }
  } catch {
    // Keep built-in fallback chips
  }
}

function openRegionActionPanel() {
  const panel = document.getElementById("region-action-panel");
  const triggerBtn = document.getElementById("bar-region-btn");
  regionPanelOpen = true;
  if (panel) {
    panel.classList.remove("hidden");
  }
  if (triggerBtn) {
    triggerBtn.setAttribute("aria-expanded", "true");
  }
  hydrateRegionChips();
}

function closeRegionActionPanel() {
  const panel = document.getElementById("region-action-panel");
  const triggerBtn = document.getElementById("bar-region-btn");
  regionPanelOpen = false;
  if (panel) {
    panel.classList.add("hidden");
  }
  if (triggerBtn) {
    triggerBtn.setAttribute("aria-expanded", "false");
  }
}

function readRegionBoxCoords() {
  const readNum = (id, fallback) => {
    const el = document.getElementById(id);
    const val = el ? Number(el.value) : NaN;
    return Number.isFinite(val) ? val : fallback;
  };
  return {
    x1: readNum("region-x1", 0),
    y1: readNum("region-y1", 0),
    x2: readNum("region-x2", 640),
    y2: readNum("region-y2", 360),
    dpi_scale:
      typeof window !== "undefined" && Number.isFinite(window.devicePixelRatio) && window.devicePixelRatio > 0
        ? window.devicePixelRatio
        : 1.0,
    coords_are_logical: true,
  };
}

function setRegionStatus(text, isError = false) {
  const el = document.getElementById("region-status-line");
  if (!el) return;
  el.textContent = String(text || "");
  toggleClass(el, "error-text", Boolean(isError));
}

async function captureScreenRegion() {
  setRegionStatus("Capturing selected region…", false);
  const coords = readRegionBoxCoords();
  try {
    const res = await fetch("/api/region/capture", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(coords),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      activeRegionId = "";
      setRegionStatus(data.detail || data.message || `Capture blocked (${res.status})`, true);
      return null;
    }
    activeRegionId = String(data.region_id || "");
    const bbox = data.descriptor && Array.isArray(data.descriptor.bbox)
      ? data.descriptor.bbox.join(", ")
      : "";
    setRegionStatus(bbox ? `Captured region (${bbox})` : "Region captured.", false);
    return data;
  } catch {
    setRegionStatus("Network error capturing region.", true);
    return null;
  }
}

async function dispatchRegionChipAction(actionId) {
  const normAction = String(actionId || "").trim().toLowerCase();
  if (!normAction) return null;
  const promptEl = document.getElementById("region-prompt-input");
  const langEl = document.getElementById("region-lang-input");
  const resultEl = document.getElementById("region-result-box");
  const promptVal = promptEl ? String(promptEl.value || "").trim() : "";
  const langVal = langEl ? String(langEl.value || "").trim() : "";
  if (normAction === "ask" && !promptVal) {
    setRegionStatus("Enter a question before running Ask.", true);
    if (promptEl && typeof promptEl.focus === "function") {
      promptEl.focus();
    }
    return null;
  }
  if (!activeRegionId) {
    const captured = await captureScreenRegion();
    if (!captured || !activeRegionId) {
      return null;
    }
  }
  setRegionStatus(`Running ${normAction}…`, false);
  try {
    const res = await fetch("/api/region/action", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        region_id: activeRegionId,
        action_id: normAction,
        prompt: promptVal || null,
        target_language: langVal || null,
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.ok === false) {
      const errMsg = data.detail || data.message || `Region action failed (${res.status})`;
      setRegionStatus(errMsg, true);
      return data;
    }
    setRegionStatus(data.message || `Completed ${normAction}.`, false);
    if (resultEl) {
      resultEl.textContent = String(data.text || data.message || "");
      toggleClass(resultEl, "hidden", !resultEl.textContent);
    }
    return data;
  } catch {
    setRegionStatus("Network error dispatching region action.", true);
    return null;
  }
}

const TRUST_LEVEL_LABELS = {
  never_capture: "Never Capture",
  never_act: "Never Act",
  always_ask: "Always Ask",
  normal: "Normal",
};

function setTrustRuleError(msg) {
  const errEl = document.getElementById("trust-rule-error");
  if (!errEl) return;
  errEl.textContent = String(msg || "");
  toggleClass(errEl, "hidden", !msg);
}

function renderTrustRules(data) {
  if (!data || typeof data !== "object") return;
  const immList = document.getElementById("trust-immutable-list");
  if (immList && Array.isArray(data.immutable_apps) && data.immutable_apps.length > 0) {
    immList.textContent = "";
    for (const appName of data.immutable_apps) {
      const badge = document.createElement("span");
      badge.className = "glass-badge trust-locked-badge";
      badge.textContent = `${String(appName)} · Locked`;
      immList.appendChild(badge);
    }
  }
  const listEl = document.getElementById("trust-rules-list");
  if (!listEl || !Array.isArray(data.rules)) return;
  listEl.textContent = "";
  for (const rule of data.rules) {
    const row = document.createElement("div");
    row.className = "trust-rule-row";
    const meta = document.createElement("div");
    meta.className = "trust-rule-meta";
    const titleEl = document.createElement("span");
    titleEl.className = "trust-rule-title";
    const procLabel = String(rule.process_name || "").trim();
    const patLabel = String(rule.title_pattern || "").trim();
    titleEl.textContent = [procLabel, patLabel].filter(Boolean).join(" · ") || String(rule.rule_id || "Rule");
    const lvlEl = document.createElement("span");
    lvlEl.className = "trust-rule-level";
    const rawLevel = String(rule.trust_level || "normal").toLowerCase();
    lvlEl.textContent = TRUST_LEVEL_LABELS[rawLevel] || rawLevel;
    meta.appendChild(titleEl);
    meta.appendChild(lvlEl);
    row.appendChild(meta);

    if (rule.locked) {
      const lockBadge = document.createElement("span");
      lockBadge.className = "glass-badge trust-locked-badge";
      lockBadge.textContent = "Locked";
      row.appendChild(lockBadge);
    } else {
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "glass-pill-btn subtle-btn";
      const ruleId = String(rule.rule_id || "");
      delBtn.setAttribute("data-delete-rule-id", ruleId);
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", () => {
        deleteTrustRule(ruleId);
      });
      row.appendChild(delBtn);
    }
    listEl.appendChild(row);
  }
}

async function hydrateTrustRules() {
  try {
    const res = await fetch("/api/trust-rules", { credentials: "same-origin" });
    if (!res.ok) return;
    const data = await res.json().catch(() => ({}));
    renderTrustRules(data);
  } catch {
    // Non-fatal when offline
  }
}

async function saveTrustRule() {
  setTrustRuleError("");
  const procEl = document.getElementById("trust-process-input");
  const titleEl = document.getElementById("trust-title-input");
  const levelEl = document.getElementById("trust-level-select");
  const processName = procEl ? String(procEl.value || "").trim() : "";
  const titlePattern = titleEl ? String(titleEl.value || "").trim() : "";
  const trustLevel = levelEl ? String(levelEl.value || "normal").trim() : "normal";
  if (!processName && !titlePattern) {
    setTrustRuleError("Enter an app executable or window title pattern.");
    return null;
  }
  try {
    const res = await fetch("/api/trust-rules", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        process_name: processName,
        title_pattern: titlePattern,
        trust_level: trustLevel,
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      setTrustRuleError(data.detail || data.message || `Could not save trust rule (${res.status})`);
      return null;
    }
    if (procEl) procEl.value = "";
    if (titleEl) titleEl.value = "";
    await hydrateTrustRules();
    return data;
  } catch {
    setTrustRuleError("Network error saving trust rule.");
    return null;
  }
}

async function deleteTrustRule(ruleId) {
  const cleanId = String(ruleId || "").trim();
  if (!cleanId) return;
  setTrustRuleError("");
  try {
    const res = await fetch(`/api/trust-rules/${encodeURIComponent(cleanId)}`, {
      method: "DELETE",
      credentials: "same-origin",
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      setTrustRuleError(data.detail || `Could not delete trust rule (${res.status})`);
      return;
    }
    await hydrateTrustRules();
  } catch {
    setTrustRuleError("Network error deleting trust rule.");
  }
}

function initPhase6aControls() {
  const undoBtn = document.getElementById("bar-undo-btn");
  if (undoBtn) {
    undoBtn.addEventListener("click", () => {
      triggerUndoAction();
    });
  }
  const focusBtn = document.getElementById("bar-focus-btn");
  if (focusBtn) {
    focusBtn.addEventListener("click", () => {
      toggleFocusGuard();
    });
  }
  const regionBtn = document.getElementById("bar-region-btn");
  if (regionBtn) {
    regionBtn.addEventListener("click", () => {
      if (isRegionPanelOpen()) {
        closeRegionActionPanel();
      } else {
        openRegionActionPanel();
      }
    });
  }
  const regionCloseBtn = document.getElementById("region-panel-close-btn");
  if (regionCloseBtn) {
    regionCloseBtn.addEventListener("click", closeRegionActionPanel);
  }
  const regionCapBtn = document.getElementById("region-capture-btn");
  if (regionCapBtn) {
    regionCapBtn.addEventListener("click", () => {
      captureScreenRegion();
    });
  }
  const chipsBar = document.getElementById("region-chips-bar");
  if (chipsBar && typeof chipsBar.querySelectorAll === "function") {
    for (const chipBtn of chipsBar.querySelectorAll("[data-region-action]")) {
      const actionId = chipBtn.getAttribute("data-region-action");
      if (actionId) {
        chipBtn.addEventListener("click", () => {
          dispatchRegionChipAction(actionId);
        });
      }
    }
  }
  const trustRefreshBtn = document.getElementById("trust-rules-refresh-btn");
  if (trustRefreshBtn) {
    trustRefreshBtn.addEventListener("click", () => {
      hydrateTrustRules();
    });
  }
  const trustForm = document.getElementById("trust-rule-form");
  if (trustForm) {
    trustForm.addEventListener("submit", (e) => {
      if (e && typeof e.preventDefault === "function") {
        e.preventDefault();
      }
      saveTrustRule();
    });
  }
  const aiModeGroup = document.getElementById("ai-mode-group");
  if (aiModeGroup && typeof aiModeGroup.querySelectorAll === "function") {
    for (const modeBtn of aiModeGroup.querySelectorAll("[data-ai-mode]")) {
      const mVal = modeBtn.getAttribute("data-ai-mode");
      if (mVal) {
        modeBtn.addEventListener("click", () => {
          selectYourAiMode(mVal);
        });
      }
    }
  }
  const aiSaveBtn = document.getElementById("ai-save-btn");
  if (aiSaveBtn) {
    aiSaveBtn.addEventListener("click", () => {
      saveYourAiSettings();
    });
  }
  const aiTestBtn = document.getElementById("ai-test-model-btn");
  if (aiTestBtn) {
    aiTestBtn.addEventListener("click", () => {
      testYourAiModel();
    });
  }
  const aiDetectBtn = document.getElementById("ai-local-detect-btn");
  if (aiDetectBtn) {
    aiDetectBtn.addEventListener("click", () => {
      detectLocalModels();
    });
  }
  const aiLocalSelect = document.getElementById("ai-local-model-select");
  if (aiLocalSelect) {
    aiLocalSelect.addEventListener("change", () => {
      const localInput = document.getElementById("ai-local-model-input");
      if (localInput && aiLocalSelect.value) {
        localInput.value = aiLocalSelect.value;
      }
    });
  }
  const aiOauthDisconnectBtn = document.getElementById("ai-oauth-disconnect-btn");
  if (aiOauthDisconnectBtn) {
    aiOauthDisconnectBtn.addEventListener("click", () => {
      disconnectYourAiOauth();
    });
  }
  for (const formId of ["ai-apikey-panel", "ai-oauth-panel", "ai-own-panel"]) {
    const formEl = document.getElementById(formId);
    if (formEl && formEl.tagName === "FORM") {
      formEl.addEventListener("submit", (ev) => {
        ev.preventDefault();
        saveYourAiSettings();
      });
    }
  }
}

let activeYourAiMode = "free_router";

const AI_MODE_BADGES = {
  free_router: "Free Router · Default",
  api_key: "API Key",
  oauth: "ChatGPT Sign-In",
  local: "Local Only · Locked",
  own_server: "Own Server",
};

function setYourAiError(msg) {
  const errEl = document.getElementById("ai-settings-error");
  if (!errEl) {
    return;
  }
  const clean = String(msg || "").trim();
  errEl.textContent = clean;
  toggleClass(errEl, "hidden", !clean);
}

function setYourAiHealth(msg, ok) {
  const el = document.getElementById("ai-health-status");
  if (!el) {
    return;
  }
  const clean = String(msg || "").trim();
  el.textContent = clean;
  toggleClass(el, "hidden", !clean);
  toggleClass(el, "is-ok", Boolean(clean && ok === true));
  toggleClass(el, "is-error", Boolean(clean && ok === false));
}

function selectYourAiMode(mode) {
  const validModes = ["free_router", "api_key", "oauth", "local", "own_server"];
  const norm = validModes.includes(mode) ? mode : "free_router";
  activeYourAiMode = norm;
  const group = document.getElementById("ai-mode-group");
  if (group && typeof group.querySelectorAll === "function") {
    for (const btn of group.querySelectorAll("[data-ai-mode]")) {
      const selected = btn.getAttribute("data-ai-mode") === norm;
      toggleClass(btn, "is-selected", selected);
      btn.setAttribute("aria-pressed", selected ? "true" : "false");
    }
  }
  const panelMap = {
    api_key: "ai-apikey-panel",
    oauth: "ai-oauth-panel",
    local: "ai-local-panel",
    own_server: "ai-own-panel",
  };
  for (const [m, panelId] of Object.entries(panelMap)) {
    const panel = document.getElementById(panelId);
    if (panel) {
      toggleClass(panel, "hidden", m !== norm);
    }
  }
  const badge = document.getElementById("ai-active-badge");
  if (badge) {
    const lockChk = document.getElementById("ai-private-lock-toggle");
    const baseLabel = AI_MODE_BADGES[norm] || "Free Router · Default";
    badge.textContent = lockChk && lockChk.checked && norm !== "local"
      ? `${baseLabel} · Local Lock`
      : baseLabel;
  }
}

function applyYourAiSnapshot(data) {
  if (!data || typeof data !== "object") {
    return;
  }
  const lockChk = document.getElementById("ai-private-lock-toggle");
  if (lockChk) {
    lockChk.checked = Boolean(data.private_lock_local);
  }
  const provSel = document.getElementById("ai-provider-select");
  if (provSel && data.ai_provider && data.ai_provider !== "free_router") {
    provSel.value = String(data.ai_provider);
  }
  const modelInput = document.getElementById("ai-model-input");
  if (modelInput && typeof data.ai_model === "string") {
    modelInput.value = data.ai_model;
  }
  const localBackend = document.getElementById("ai-local-backend-select");
  if (localBackend && data.local_llm_backend) {
    localBackend.value = String(data.local_llm_backend);
  }
  const localUrl = document.getElementById("ai-local-url-input");
  if (localUrl && typeof data.local_llm_base_url === "string") {
    localUrl.value = data.local_llm_base_url;
  }
  const localModel = document.getElementById("ai-local-model-input");
  if (localModel && typeof data.local_llm_model === "string") {
    localModel.value = data.local_llm_model;
  }
  const ownUrl = document.getElementById("ai-own-url-input");
  if (ownUrl && typeof data.own_server_base_url === "string") {
    ownUrl.value = data.own_server_base_url;
  }
  const ownModel = document.getElementById("ai-own-model-input");
  if (ownModel && typeof data.own_server_model === "string") {
    ownModel.value = data.own_server_model;
  }
  const oauthStatus = document.getElementById("ai-oauth-status");
  if (oauthStatus) {
    oauthStatus.textContent = data.has_oauth_token
      ? "Connected. Token stored in Windows Credential Manager."
      : "Not connected. Sign-in tokens stay in Windows Credential Manager only.";
  }
  selectYourAiMode(String(data.ai_mode || "free_router"));
}

async function hydrateYourAiSettings() {
  if (typeof fetch !== "function" || !document.getElementById("your-ai-settings")) {
    return null;
  }
  try {
    const res = await fetch("/api/settings/ai", { credentials: "same-origin" });
    if (!res.ok) {
      return null;
    }
    const data = await res.json();
    applyYourAiSnapshot(data);
    return data;
  } catch {
    return null;
  }
}

async function saveYourAiSettings() {
  setYourAiError("");
  if (typeof fetch !== "function") {
    return null;
  }
  const payload = {
    ai_mode: activeYourAiMode,
    private_lock_local: Boolean(document.getElementById("ai-private-lock-toggle")?.checked),
  };
  if (activeYourAiMode === "api_key") {
    payload.ai_provider = document.getElementById("ai-provider-select")?.value || "gemini";
    payload.ai_model = (document.getElementById("ai-model-input")?.value || "").trim();
    const rawKey = (document.getElementById("ai-apikey-input")?.value || "").trim();
    if (rawKey) {
      payload.api_key = rawKey;
    }
  } else if (activeYourAiMode === "oauth") {
    const rawTok = (document.getElementById("ai-oauth-token-input")?.value || "").trim();
    if (rawTok) {
      payload.oauth_token = rawTok;
    }
  } else if (activeYourAiMode === "local") {
    payload.local_llm_backend = document.getElementById("ai-local-backend-select")?.value || "ollama";
    const lUrl = (document.getElementById("ai-local-url-input")?.value || "").trim();
    if (lUrl) {
      payload.local_llm_base_url = lUrl;
    }
    payload.local_llm_model = (document.getElementById("ai-local-model-input")?.value || "").trim();
  } else if (activeYourAiMode === "own_server") {
    const oUrl = (document.getElementById("ai-own-url-input")?.value || "").trim();
    if (oUrl) {
      payload.own_server_base_url = oUrl;
    }
    payload.own_server_model = (document.getElementById("ai-own-model-input")?.value || "").trim();
    const oKey = (document.getElementById("ai-own-key-input")?.value || "").trim();
    if (oKey) {
      payload.own_server_api_key = oKey;
    }
  }
  try {
    const res = await fetch("/api/settings/ai", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      setYourAiError(data.detail || `Could not save AI settings (${res.status})`);
      return null;
    }
    for (const secId of ["ai-apikey-input", "ai-oauth-token-input", "ai-own-key-input"]) {
      const inp = document.getElementById(secId);
      if (inp) {
        inp.value = "";
      }
    }
    applyYourAiSnapshot(data);
    setYourAiHealth("Saved AI settings securely.", true);
    return data;
  } catch {
    setYourAiError("Network error saving AI settings.");
    return null;
  }
}

async function detectLocalModels() {
  setYourAiError("");
  const backend = document.getElementById("ai-local-backend-select")?.value || "ollama";
  const baseUrl = (document.getElementById("ai-local-url-input")?.value || "").trim();
  const qs = new URLSearchParams({ backend });
  if (baseUrl) {
    qs.set("base_url", baseUrl);
  }
  try {
    const res = await fetch(`/api/settings/ai/local-models?${qs.toString()}`, {
      credentials: "same-origin",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) {
      setYourAiError(data.detail || data.error || "Could not detect local models.");
      return null;
    }
    const sel = document.getElementById("ai-local-model-select");
    const models = Array.isArray(data.models) ? data.models : [];
    if (sel) {
      sel.textContent = "";
      for (const modelId of models) {
        const opt = document.createElement("option");
        opt.value = String(modelId);
        opt.textContent = String(modelId);
        sel.appendChild(opt);
      }
      toggleClass(sel, "hidden", models.length === 0);
    }
    const inputEl = document.getElementById("ai-local-model-input");
    if (inputEl && !inputEl.value && models.length > 0) {
      inputEl.value = String(models[0]);
    }
    setYourAiHealth(`Found ${models.length} allowed local model(s).`, true);
    return data;
  } catch {
    setYourAiError("Network error probing local model server.");
    return null;
  }
}

async function testYourAiModel() {
  setYourAiError("");
  setYourAiHealth("Testing model...", null);
  const body = {};
  if (activeYourAiMode === "api_key") {
    body.provider = document.getElementById("ai-provider-select")?.value || "gemini";
    body.model = (document.getElementById("ai-model-input")?.value || "").trim();
    const rawKey = (document.getElementById("ai-apikey-input")?.value || "").trim();
    if (rawKey) {
      body.api_key = rawKey;
    }
  } else if (activeYourAiMode === "oauth") {
    body.provider = "chatgpt_oauth";
    const rawTok = (document.getElementById("ai-oauth-token-input")?.value || "").trim();
    if (rawTok) {
      body.api_key = rawTok;
    }
  } else if (activeYourAiMode === "local") {
    body.provider = document.getElementById("ai-local-backend-select")?.value || "ollama";
    body.model = (document.getElementById("ai-local-model-input")?.value || "").trim();
    const lUrl = (document.getElementById("ai-local-url-input")?.value || "").trim();
    if (lUrl) {
      body.base_url = lUrl;
    }
  } else if (activeYourAiMode === "own_server") {
    body.provider = "own_server";
    body.model = (document.getElementById("ai-own-model-input")?.value || "").trim();
    const oUrl = (document.getElementById("ai-own-url-input")?.value || "").trim();
    if (oUrl) {
      body.base_url = oUrl;
    }
    const oKey = (document.getElementById("ai-own-key-input")?.value || "").trim();
    if (oKey) {
      body.api_key = oKey;
    }
  } else {
    body.provider = "gemini";
  }
  try {
    const res = await fetch("/api/settings/ai/health", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      setYourAiHealth(data.detail || `Health check failed (${res.status})`, false);
      return null;
    }
    const msg = data.message || (data.ok ? "Model reachable." : "Model check failed.");
    setYourAiHealth(msg, Boolean(data.ok));
    return data;
  } catch {
    setYourAiHealth("Network error testing model.", false);
    return null;
  }
}

async function disconnectYourAiOauth() {
  setYourAiError("");
  try {
    const res = await fetch("/api/settings/ai/oauth/disconnect", {
      method: "POST",
      credentials: "same-origin",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      setYourAiError(data.detail || "Could not disconnect sign-in.");
      return null;
    }
    applyYourAiSnapshot(data);
    setYourAiHealth("Disconnected sign-in token from Windows Credential Manager.", true);
    return data;
  } catch {
    setYourAiError("Network error disconnecting sign-in.");
    return null;
  }
}

function makeProgressBar(pct, isOverflow) {
  const bar = document.createElement("progress");
  bar.max = 100;
  const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
  bar.value = clamped;
  bar.className = "cc-cap-meter";
  if (isOverflow) {
    bar.classList.add("is-overflow");
  } else if (clamped >= 80) {
    bar.classList.add("is-caution");
  }
  return bar;
}

function renderMemoryOverview(data) {
  const listEl = document.getElementById("memory-tier3-list");
  const notesBadge = document.getElementById("memory-notes-badge");
  const entitiesBadge = document.getElementById("memory-entities-badge");
  const edgesBadge = document.getElementById("memory-edges-badge");
  const vecBadge = document.getElementById("memory-vec-badge");
  if (notesBadge && data) {
    const cnt = Number.isFinite(Number(data.knowledge_notes_count))
      ? Number(data.knowledge_notes_count)
      : 0;
    notesBadge.textContent = `NOTES: ${cnt}`;
  }
  const gs = data && data.graph_stats && typeof data.graph_stats === "object"
    ? data.graph_stats
    : null;
  if (entitiesBadge) {
    const entCnt = gs && Number.isFinite(Number(gs.entities_count))
      ? Number(gs.entities_count)
      : 0;
    entitiesBadge.textContent = `ENTITIES: ${entCnt}`;
  }
  if (edgesBadge) {
    const actCnt = gs && Number.isFinite(Number(gs.active_edges_count))
      ? Number(gs.active_edges_count)
      : 0;
    const supCnt = gs && Number.isFinite(Number(gs.superseded_edges_count))
      ? Number(gs.superseded_edges_count)
      : 0;
    edgesBadge.textContent = `EDGES: ${actCnt} active · ${supCnt} superseded`;
  }
  if (vecBadge) {
    if (!gs) {
      vecBadge.textContent = "VEC: --";
    } else if (gs.vec_enabled) {
      const vecCnt = Number.isFinite(Number(gs.vectors_count)) ? Number(gs.vectors_count) : 0;
      const backend = String(gs.embedding_backend || gs.vector_health || "ready").toUpperCase();
      vecBadge.textContent = `VEC: ${backend} (${vecCnt})`;
    } else {
      vecBadge.textContent = "VEC: FTS+GRAPH";
    }
  }
  if (!listEl) {
    return;
  }
  listEl.textContent = "";
  const files = data && Array.isArray(data.files) ? data.files : [];
  if (files.length === 0) {
    const empty = document.createElement("p");
    empty.className = "pane-placeholder";
    empty.textContent = "No Tier-3 Markdown memory files found.";
    listEl.appendChild(empty);
    return;
  }
  for (const f of files) {
    const overflow = Boolean(f.overflow);
    const pct = Number(f.utilization_pct || 0);
    const card = document.createElement("article");
    card.className = "cc-microfiche-card";
    if (overflow) card.classList.add("is-overflow");
    else if (pct >= 80) card.classList.add("is-caution");

    const head = document.createElement("div");
    head.className = "cc-microfiche-head";
    const title = document.createElement("span");
    title.className = "brief-card-badge";
    title.textContent = `${String(f.name || "")}${f.read_only ? " · READ-ONLY" : ""}`;

    const metrics = document.createElement("span");
    metrics.className = "mono";
    if (overflow) {
      const sentinel = document.createElement("span");
      sentinel.className = "cc-overflow-sentinel";
      sentinel.textContent = `**** OVERFLOW (${f.chars}/${f.cap_chars} ch · ${f.lines}L)`;
      metrics.appendChild(sentinel);
    } else {
      metrics.textContent = `${f.chars}/${f.cap_chars} ch (${pct.toFixed(1)}%) · ${f.lines}L`;
    }
    head.append(title, metrics);

    const meter = makeProgressBar(pct, overflow);
    const excerpt = document.createElement("pre");
    excerpt.className = "brief-excerpt";
    excerpt.textContent = String(f.excerpt || "(empty)");

    card.append(head, meter, excerpt);
    listEl.appendChild(card);
  }
}

async function hydrateMemoryOverview() {
  try {
    const res = await fetch("/api/memory/overview", { credentials: "same-origin" });
    if (!res.ok) return;
    const data = await res.json();
    renderMemoryOverview(data);
  } catch {
    // Non-fatal offline
  }
}

function renderMemorySearchResults(data) {
  const wrap = document.getElementById("memory-search-results");
  if (!wrap) return;
  wrap.textContent = "";
  const hits = data && Array.isArray(data.hits) ? data.hits.slice(0, 50) : [];
  if (hits.length === 0) {
    const empty = document.createElement("p");
    empty.className = "pane-placeholder";
    empty.textContent = "No SQLite WAL/FTS5 matches.";
    wrap.appendChild(empty);
    return;
  }
  const table = document.createElement("table");
  table.className = "cc-table";
  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  for (const col of ["Src", "Title", "Snippet"]) {
    const th = document.createElement("th");
    th.textContent = col;
    headRow.appendChild(th);
  }
  thead.appendChild(headRow);
  const tbody = document.createElement("tbody");
  for (const h of hits) {
    const tr = document.createElement("tr");
    const tdSrc = document.createElement("td");
    tdSrc.textContent = String(h.source || "");
    const tdTitle = document.createElement("td");
    tdTitle.textContent = String(h.title || "");
    const tdSnip = document.createElement("td");
    tdSnip.textContent = String(h.snippet || "");
    tr.append(tdSrc, tdTitle, tdSnip);
    tbody.appendChild(tr);
  }
  table.append(thead, tbody);
  wrap.appendChild(table);
}

async function searchMemoryFts(query) {
  try {
    const qVal = encodeURIComponent(String(query || ""));
    const res = await fetch(`/api/memory/search?q=${qVal}&limit=25`, {
      credentials: "same-origin",
    });
    if (!res.ok) return;
    const data = await res.json();
    renderMemorySearchResults(data);
  } catch {
    // Non-fatal offline
  }
}

function initMemoryControlCenter() {
  const refreshBtn = document.getElementById("memory-refresh-btn");
  const searchForm = document.getElementById("memory-search-form");
  const searchInput = document.getElementById("memory-search-input");
  const proposeToggle = document.getElementById("memory-propose-toggle-btn");
  const proposeForm = document.getElementById("memory-propose-form");
  const proposeTarget = document.getElementById("memory-propose-target");
  const proposeReason = document.getElementById("memory-propose-reason");
  const proposeContent = document.getElementById("memory-propose-content");
  const proposeSubmit = document.getElementById("memory-propose-submit-btn");
  const proposeStatus = document.getElementById("memory-propose-status");
  const proposeError = document.getElementById("memory-propose-error");

  if (refreshBtn) {
    refreshBtn.addEventListener("click", () => {
      hydrateMemoryOverview();
      searchMemoryFts(searchInput ? searchInput.value : "");
    });
  }
  if (searchForm) {
    searchForm.addEventListener("submit", (e) => {
      e.preventDefault();
      searchMemoryFts(searchInput ? searchInput.value : "");
    });
  }
  if (proposeToggle && proposeForm) {
    proposeToggle.addEventListener("click", () => {
      const opening = proposeForm.classList.contains("hidden");
      proposeForm.classList.toggle("hidden", !opening);
      proposeToggle.setAttribute("aria-expanded", opening ? "true" : "false");
    });
  }
  if (proposeForm) {
    proposeForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (proposeStatus) proposeStatus.classList.add("hidden");
      if (proposeError) proposeError.classList.add("hidden");
      const targetFile = proposeTarget ? String(proposeTarget.value || "MEMORY.md") : "MEMORY.md";
      const reason = proposeReason ? String(proposeReason.value || "").trim() : "";
      const content = proposeContent ? String(proposeContent.value || "") : "";
      if (!reason || !content.trim()) {
        return;
      }
      if (proposeSubmit) proposeSubmit.disabled = true;
      try {
        const res = await fetch("/api/memory/propose", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ target_file: targetFile, content, reason }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: `Proposal failed (${res.status})` }));
          if (proposeError) {
            proposeError.textContent = err.detail || "Memory proposal rejected";
            proposeError.classList.remove("hidden");
          }
          return;
        }
        const data = await res.json();
        if (data && data.approval) {
          renderApprovalCard(data.approval);
        } else {
          hydratePendingApprovals();
        }
        if (proposeStatus) {
          proposeStatus.textContent = `Queued Red approval (${data.request_id}) in Approvals Tray.`;
          proposeStatus.classList.remove("hidden");
        }
        if (proposeReason) proposeReason.value = "";
        if (proposeContent) proposeContent.value = "";
      } catch {
        if (proposeError) {
          proposeError.textContent = "Network error submitting memory write proposal.";
          proposeError.classList.remove("hidden");
        }
      } finally {
        if (proposeSubmit) proposeSubmit.disabled = false;
      }
    });
  }
}

function renderSystemAudit(data) {
  if (!data || typeof data !== "object") return;

  const postureEl = document.getElementById("system-security-posture");
  if (postureEl && data.security_posture) {
    postureEl.textContent = "";
    const sp = data.security_posture;
    const pills = [
      [`SKILLS LOCK: ${sp.pinned_skills_count || 0} PINNED`, sp.skills_lock_present ? "is-nominal" : "is-alert"],
      [`MEM WRITE APPROVAL: ${sp.memory_write_approval ? "LOCKED" : "OPEN"}`, sp.memory_write_approval ? "is-nominal" : "is-alert"],
      [`SKILLS WRITE APPROVAL: ${sp.skills_write_approval ? "LOCKED" : "OPEN"}`, sp.skills_write_approval ? "is-nominal" : "is-alert"],
      [`CSP: STRICT LOCAL`, "is-nominal"],
      [`SHELL=FALSE`, "is-nominal"],
    ];
    for (const [label, cls] of pills) {
      const badge = document.createElement("span");
      badge.className = `voice-stat-badge ${cls}`;
      badge.textContent = label;
      postureEl.appendChild(badge);
    }
  }

  const addonsEl = document.getElementById("system-addons-strip");
  if (addonsEl && data.addons) {
    addonsEl.textContent = "";
    const ad = data.addons;
    const sr = ad.split_rpc || {};
    const wa = ad.whatsapp || {};
    const wg = ad.webcam_gestures || {};
    const badges = [
      [
        `SPLIT RPC: ${sr.enabled ? (sr.online ? "ONLINE" : "ENABLED") : "OFF"} · OUTBOX ${sr.outbox_count || 0}`,
        sr.enabled ? "is-nominal" : "",
      ],
      [`WHATSAPP: ${wa.enabled ? String(wa.route || "ON").toUpperCase() : "OFF"}`, wa.enabled ? "is-nominal" : ""],
      [
        `GESTURES ${Math.round(Number(wg.max_duration_s || 180))}s: ${wg.active ? `${wg.active_remaining_s}s` : wg.enabled ? "STANDBY" : "OFF"}`,
        wg.active ? "is-listening" : "",
      ],
    ];
    for (const [label, cls] of badges) {
      const span = document.createElement("span");
      span.className = cls ? `voice-stat-badge ${cls}` : "voice-stat-badge";
      span.textContent = label;
      addonsEl.appendChild(span);
    }
  }

  const agentsEl = document.getElementById("system-agents-ledger");
  if (agentsEl && data.agents_md) {
    agentsEl.textContent = "";
    const am = data.agents_md;
    const linePct = am.line_cap > 0 ? (am.line_count / am.line_cap) * 100 : 0;
    const bytePct = am.byte_cap > 0 ? (am.byte_count / am.byte_cap) * 100 : 0;
    const lineOverflow = am.line_count > am.line_cap;
    const byteOverflow = am.byte_count > am.byte_cap;

    const lineRow = document.createElement("div");
    lineRow.className = "cc-meter-row";
    const lineLabelRow = document.createElement("div");
    lineLabelRow.className = "cc-meter-label-row";
    const lLeft = document.createElement("span");
    lLeft.textContent = "AGENTS.md LINES (60 cap)";
    const lRight = document.createElement("span");
    if (lineOverflow) {
      lRight.className = "cc-overflow-sentinel";
      lRight.textContent = `**** ${am.line_count} / ${am.line_cap}`;
    } else {
      lRight.textContent = `${am.line_count} / ${am.line_cap}`;
    }
    lineLabelRow.append(lLeft, lRight);
    lineRow.append(lineLabelRow, makeProgressBar(linePct, lineOverflow));

    const byteRow = document.createElement("div");
    byteRow.className = "cc-meter-row";
    const byteLabelRow = document.createElement("div");
    byteLabelRow.className = "cc-meter-label-row";
    const bLeft = document.createElement("span");
    bLeft.textContent = "ANTIGRAVITY CEILING (24,000 B)";
    const bRight = document.createElement("span");
    if (byteOverflow) {
      bRight.className = "cc-overflow-sentinel";
      bRight.textContent = `**** ${am.byte_count} / ${am.byte_cap}`;
    } else {
      bRight.textContent = `${am.byte_count} / ${am.byte_cap} B`;
    }
    byteLabelRow.append(bLeft, bRight);
    byteRow.append(byteLabelRow, makeProgressBar(bytePct, byteOverflow));

    const pre = document.createElement("pre");
    pre.className = "brief-excerpt";
    pre.textContent = Array.isArray(am.lines) && am.lines.length > 0
      ? am.lines.join("\n")
      : "AGENTS.md not found.";

    agentsEl.append(lineRow, byteRow, pre);
  }

  const hooksEl = document.getElementById("system-hooks-table");
  if (hooksEl) {
    hooksEl.textContent = "";
    const hooks = Array.isArray(data.hooks) ? data.hooks : [];
    if (hooks.length === 0) {
      const p = document.createElement("p");
      p.className = "pane-placeholder";
      p.textContent = "No .agents/hooks.json entries.";
      hooksEl.appendChild(p);
    } else {
      const table = document.createElement("table");
      table.className = "cc-table";
      const thead = document.createElement("thead");
      const htr = document.createElement("tr");
      for (const col of ["Event", "Matcher", "Hook"]) {
        const th = document.createElement("th");
        th.textContent = col;
        htr.appendChild(th);
      }
      thead.appendChild(htr);
      const tbody = document.createElement("tbody");
      for (const hk of hooks) {
        const tr = document.createElement("tr");
        const cells = [
          [hk.event, true],
          [hk.matcher, false],
          [hk.command, true],
        ];
        for (const [val, nowrap] of cells) {
          const td = document.createElement("td");
          if (nowrap) td.className = "cc-cell-nowrap";
          td.textContent = String(val || "");
          tr.appendChild(td);
        }
        tbody.appendChild(tr);
      }
      table.append(thead, tbody);
      hooksEl.appendChild(table);
    }
  }

  const oauthEl = document.getElementById("system-oauth-pills");
  const mcpEl = document.getElementById("system-mcp-list");
  const hub = data.mcp_hub || {};
  if (oauthEl && hub.oauth_dpapi) {
    oauthEl.textContent = "";
    const od = hub.oauth_dpapi;
    const pills = [
      [`GOOGLE OAUTH CLIENT: ${od.google_oauth_client_configured ? "SET" : "UNSET"}`, od.google_oauth_client_configured ? "is-nominal" : ""],
      [`GOOGLE OAUTH TOKEN: ${od.google_oauth_authenticated ? "AUTHED" : "NONE"}`, od.google_oauth_authenticated ? "is-nominal" : ""],
      [`DPAPI KEYRING: ${od.dpapi_keyring_available ? "READY" : "MISSING"}`, od.dpapi_keyring_available ? "is-nominal" : ""],
    ];
    for (const [label, cls] of pills) {
      const span = document.createElement("span");
      span.className = cls ? `voice-stat-badge ${cls}` : "voice-stat-badge";
      span.textContent = label;
      oauthEl.appendChild(span);
    }
  }
  if (mcpEl) {
    mcpEl.textContent = "";
    const srvs = Array.isArray(hub.servers) ? hub.servers : [];
    if (srvs.length === 0) {
      const p = document.createElement("p");
      p.className = "pane-placeholder";
      p.textContent = "No MCP Hub servers registered (0 MB idle).";
      mcpEl.appendChild(p);
    } else {
      for (const srv of srvs) {
        const card = document.createElement("article");
        card.className = "cc-microfiche-card";
        const head = document.createElement("div");
        head.className = "cc-microfiche-head";
        const nameEl = document.createElement("span");
        nameEl.className = "brief-card-badge";
        nameEl.textContent = `${String(srv.name || "")} (${String(srv.transport || "").toUpperCase()})`;
        const stEl = document.createElement("span");
        stEl.className = "mono";
        stEl.textContent = `${srv.connected ? "CONNECTED" : "IDLE"} · ${srv.tool_count || 0} tools`;
        head.append(nameEl, stEl);
        const toolsP = document.createElement("p");
        toolsP.className = "brief-card-body mono";
        toolsP.textContent = Array.isArray(srv.tool_names) && srv.tool_names.length > 0
          ? srv.tool_names.join(", ")
          : "Deferred discovery on first call";
        card.append(head, toolsP);
        mcpEl.appendChild(card);
      }
    }
  }
}

function renderOutboundDigest(digest) {
  const headlineEl = document.getElementById("outbound-digest-headline");
  const metaEl = document.getElementById("outbound-digest-meta");
  const appsEl = document.getElementById("outbound-digest-apps");
  const thumbsEl = document.getElementById("outbound-digest-thumbs");
  if (!digest) return;
  if (headlineEl) {
    headlineEl.textContent = String(digest.headline || "Nothing left your PC today.");
  }
  if (metaEl) {
    const shots = Number(digest.screenshot_count || 0);
    const maskedPwd = Number(digest.redacted_password_count || 0);
    const thirdParty = Number(digest.third_party_count || 0);
    metaEl.textContent = `Calls: ${Number(digest.total_calls || 0)} | Screenshots: ${shots} | Third-party: ${thirdParty} | Passwords hidden: ${maskedPwd}`;
  }
  if (appsEl) {
    appsEl.textContent = "";
    const apps = Array.isArray(digest.app_breakdown) ? digest.app_breakdown : [];
    for (const item of apps) {
      const procName = String(item.process_name || "");
      if (!procName) continue;
      const row = document.createElement("div");
      row.className = "outbound-digest-app-row";
      const label = document.createElement("span");
      label.textContent = `${procName} (${Number(item.count || 0)} calls, ${Number(item.screenshots || 0)} screenshots)`;
      row.appendChild(label);
      if (item.blockable) {
        const blockBtn = document.createElement("button");
        blockBtn.type = "button";
        blockBtn.className = "glass-pill-btn subtle-btn";
        blockBtn.textContent = "Block this app";
        blockBtn.addEventListener("click", async () => {
          blockBtn.disabled = true;
          const ok = await blockAppFromDigest(procName);
          if (ok) {
            blockBtn.textContent = "Blocked";
          } else {
            blockBtn.disabled = false;
          }
        });
        row.appendChild(blockBtn);
      }
      appsEl.appendChild(row);
    }
  }
  if (thumbsEl) {
    thumbsEl.textContent = "";
    const thumbs = Array.isArray(digest.thumbnails) ? digest.thumbnails : [];
    for (const t of thumbs) {
      const url = String(t.thumbnail_data_url || "");
      if (!url.startsWith("data:image/")) continue;
      const img = document.createElement("img");
      img.className = "outbound-thumb";
      img.alt = t.source_app ? `Screenshot from ${String(t.source_app)}` : "Masked outbound screenshot";
      img.src = url;
      thumbsEl.appendChild(img);
    }
  }
}

async function blockAppFromDigest(processName) {
  try {
    const res = await fetch("/api/outbound-log/block-app", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ process_name: processName }),
    });
    if (!res.ok) return false;
    await hydrateTrustRules();
    await hydrateOutboundLog();
    return true;
  } catch {
    return false;
  }
}

let clipboardChipTimer = null;
let activeCorrectionPromptId = "";
let pendingWatchGoal = "";

function renderClipboardChips(ev) {
  const bar = document.getElementById("clipboard-chips-bar");
  if (!bar) return;
  const chips = Array.isArray(ev && ev.chips) ? ev.chips : [];
  if (chips.length === 0) {
    bar.classList.add("hidden");
    return;
  }
  if (clipboardChipTimer) {
    clearTimeout(clipboardChipTimer);
    clipboardChipTimer = null;
  }
  bar.textContent = "";
  for (const chip of chips) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "clipboard-chip-btn";
    btn.textContent = String(chip.label || chip.id || "");
    btn.addEventListener("click", () => {
      if (messageInput && chip.prompt) {
        messageInput.value = String(chip.prompt);
        messageInput.focus();
      }
      bar.classList.add("hidden");
    });
    bar.appendChild(btn);
  }
  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "icon-close-btn";
  closeBtn.setAttribute("aria-label", "Dismiss clipboard suggestions");
  closeBtn.textContent = "×";
  closeBtn.addEventListener("click", () => bar.classList.add("hidden"));
  bar.appendChild(closeBtn);
  bar.classList.remove("hidden");

  const dismissMs = Math.max(2000, Number((ev && ev.auto_dismiss_ms) || 12000));
  clipboardChipTimer = setTimeout(() => {
    bar.classList.add("hidden");
    clipboardChipTimer = null;
  }, dismissMs);
}

function renderCorrectionLearnCard(ev) {
  const card = document.getElementById("correction-learn-card");
  const titleEl = document.getElementById("correction-learn-title");
  const summaryEl = document.getElementById("correction-learn-summary");
  const noteInput = document.getElementById("correction-learn-note");
  if (!card) return;
  activeCorrectionPromptId = String((ev && ev.prompt_id) || "");
  if (titleEl) {
    titleEl.textContent = String((ev && ev.question) || "Remember this for next time?");
  }
  if (summaryEl) {
    summaryEl.textContent = String((ev && ev.summary) || "");
  }
  if (noteInput) {
    noteInput.value = String((ev && ev.manual_note) || "");
  }
  card.classList.remove("hidden");
}

async function decideCorrectionPrompt(decision) {
  const card = document.getElementById("correction-learn-card");
  const noteInput = document.getElementById("correction-learn-note");
  if (!activeCorrectionPromptId) {
    if (card) card.classList.add("hidden");
    return;
  }
  const payload = {
    prompt_id: activeCorrectionPromptId,
    decision,
    note: noteInput ? noteInput.value.trim() : "",
  };
  try {
    const res = await fetch("/api/learning/corrections/decide", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (res.ok && card) {
      card.classList.add("hidden");
      activeCorrectionPromptId = "";
      hydratePendingApprovals();
    }
  } catch {
    // Non-fatal offline
  }
}

function renderWatchRecorderBar(ev) {
  const bar = document.getElementById("watch-recorder-bar");
  const labelEl = document.getElementById("watch-recorder-label");
  const stepsEl = document.getElementById("watch-recorder-steps");
  const startBtn = document.getElementById("watch-start-confirm-btn");
  const stopBtn = document.getElementById("watch-stop-save-btn");
  if (!bar) return;
  if (ev && ev.consent_required) {
    pendingWatchGoal = String(ev.goal || "demonstrated workflow");
    if (labelEl) labelEl.textContent = `Watch "${pendingWatchGoal}" once?`;
    if (stepsEl) stepsEl.textContent = "0 steps";
    if (startBtn) startBtn.classList.remove("hidden");
    if (stopBtn) stopBtn.classList.add("hidden");
    bar.classList.remove("hidden");
    return;
  }
  if (ev && ev.recording) {
    if (labelEl) labelEl.textContent = `Watching: ${String(ev.goal || "workflow")}`;
    if (stepsEl) stepsEl.textContent = `${Number(ev.step_count || 0)} steps`;
    if (startBtn) startBtn.classList.add("hidden");
    if (stopBtn) stopBtn.classList.remove("hidden");
    bar.classList.remove("hidden");
    return;
  }
  bar.classList.add("hidden");
  pendingWatchGoal = "";
}

function initPhase6BLearningControls() {
  const dismissBtn = document.getElementById("correction-dismiss-btn");
  if (dismissBtn) {
    dismissBtn.addEventListener("click", () => decideCorrectionPrompt("dismiss"));
  }
  const saveMemBtn = document.getElementById("correction-save-memory-btn");
  if (saveMemBtn) {
    saveMemBtn.addEventListener("click", () => decideCorrectionPrompt("remember_memory"));
  }
  const saveSkillBtn = document.getElementById("correction-save-skill-btn");
  if (saveSkillBtn) {
    saveSkillBtn.addEventListener("click", () => decideCorrectionPrompt("remember_skill"));
  }
  const watchStartBtn = document.getElementById("watch-start-confirm-btn");
  if (watchStartBtn) {
    watchStartBtn.addEventListener("click", async () => {
      try {
        const res = await fetch("/api/learning/watch/start", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ goal: pendingWatchGoal || "demonstrated workflow", consent: true }),
        });
        if (res.ok) {
          const st = await res.json();
          renderWatchRecorderBar(st);
        }
      } catch {
        // Non-fatal offline
      }
    });
  }
  const watchStopBtn = document.getElementById("watch-stop-save-btn");
  if (watchStopBtn) {
    watchStopBtn.addEventListener("click", async () => {
      try {
        const res = await fetch("/api/learning/watch/stop", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ save: true }),
        });
        if (res.ok) {
          const data = await res.json();
          renderWatchRecorderBar(data);
          hydratePendingApprovals();
        }
      } catch {
        // Non-fatal offline
      }
    });
  }
  const watchCancelBtn = document.getElementById("watch-cancel-btn");
  if (watchCancelBtn) {
    watchCancelBtn.addEventListener("click", async () => {
      try {
        await fetch("/api/learning/watch/stop", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ save: false }),
        });
      } catch {
        // Non-fatal offline
      }
      renderWatchRecorderBar({ recording: false });
    });
  }
}

initPhase6BLearningControls();

function renderOutboundLog(data) {
  if (data && data.digest) {
    renderOutboundDigest(data.digest);
  }
  const listEl = document.getElementById("outbound-log-list");
  const countEl = document.getElementById("outbound-log-count-badge");
  const entries = Array.isArray(data && data.entries) ? data.entries : [];
  if (countEl) {
    countEl.textContent = `${entries.length} / ${(data && data.max_entries) || 50}`;
  }
  if (!listEl) return;
  listEl.textContent = "";
  if (entries.length === 0) {
    const emptyP = document.createElement("p");
    emptyP.className = "brief-card-body mono";
    emptyP.textContent = "No outbound model calls recorded yet in this session.";
    listEl.appendChild(emptyP);
    return;
  }
  for (const entry of entries) {
    const card = document.createElement("article");
    card.className = "outbound-log-card";
    const row = document.createElement("div");
    row.className = "outbound-log-row";
    const infoCol = document.createElement("div");
    infoCol.className = "cc-stack";

    const meta = document.createElement("div");
    meta.className = "outbound-log-meta";
    const masked = Array.isArray(entry.masked_apps) && entry.masked_apps.length > 0
      ? `masked:[${entry.masked_apps.join(",")}]`
      : "masked:none";
    const privTag = entry.private_mode ? "PRIV:ON" : "PRIV:OFF";
    meta.textContent = `#${entry.seq || ""} ${String(entry.timestamp || "")} · ${String(entry.provider || "")}/${String(entry.model || "")} [${String(entry.role || "planner")}] · ${String(entry.execution_mode || "background")} · ${privTag} · ${masked} · UIA:${Number(entry.uia_control_count || 0)} pwd_redacted:${Number(entry.redacted_password_count || 0)}`;

    const summary = document.createElement("p");
    summary.className = "brief-card-body mono";
    summary.textContent = String(entry.prompt_summary || "");
    infoCol.append(meta, summary);
    row.appendChild(infoCol);

    const thumbUrl = String(entry.thumbnail_data_url || "");
    if (thumbUrl.startsWith("data:image/")) {
      const img = document.createElement("img");
      img.className = "outbound-thumb";
      img.alt = "Masked outbound thumbnail";
      img.src = thumbUrl;
      row.appendChild(img);
    }
    card.appendChild(row);
    listEl.appendChild(card);
  }
}

async function hydrateOutboundLog() {
  try {
    const res = await fetch("/api/outbound-log?limit=50", { credentials: "same-origin" });
    if (!res.ok) return;
    const data = await res.json();
    renderOutboundLog(data);
  } catch {
    // Non-fatal offline
  }
}

async function hydrateSystemAudit() {
  hydrateOutboundLog();
  try {
    const res = await fetch("/api/system/audit", { credentials: "same-origin" });
    if (!res.ok) return;
    const data = await res.json();
    renderSystemAudit(data);
  } catch {
    // Non-fatal offline
  }
}

function initSystemAuditControlCenter() {
  const refreshBtn = document.getElementById("system-audit-refresh-btn");
  if (refreshBtn) {
    refreshBtn.addEventListener("click", () => {
      hydrateSystemAudit();
    });
  }
  const outboundRefreshBtn = document.getElementById("outbound-log-refresh-btn");
  if (outboundRefreshBtn) {
    outboundRefreshBtn.addEventListener("click", () => {
      hydrateOutboundLog();
    });
  }
}

function activateOpsSubtab(subName) {
  const allowed = ["roster", "inbox", "cron"];
  const next = allowed.includes(subName) ? subName : "roster";
  activeOpsSubtab = next;
  const subtabsEl = document.getElementById("ops-subtabs");
  if (subtabsEl) {
    subtabsEl.querySelectorAll(".cc-subtab").forEach((btn) => {
      const active = btn.dataset && btn.dataset.opsSub === next;
      btn.classList.toggle("is-active", Boolean(active));
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
  }
  for (const name of allowed) {
    const sec = document.getElementById(`ops-section-${name}`);
    if (sec) {
      sec.classList.toggle("hidden", name !== next);
    }
  }
  if (next === "roster") {
    hydrateRosterStatus();
  } else if (next === "inbox") {
    hydrateInboxMessages();
  } else if (next === "cron") {
    hydrateCronStatus();
  }
  if (voiceOverlayActive && cockpitControlsApi && typeof cockpitControlsApi.refreshVoiceNumbers === "function") {
    cockpitControlsApi.refreshVoiceNumbers();
  }
}

function renderRosterStatus(data) {
  if (!data || typeof data !== "object") return;
  const profileSelectEl = document.getElementById("roster-profile-select");
  const roleEl = document.getElementById("roster-profile-role");
  const profiles = Array.isArray(data.profiles) ? data.profiles : [];
  if (profileSelectEl && roleEl && profiles.length > 0) {
    const cur = String(profileSelectEl.value || "researcher");
    const matched = profiles.find((p) => p.name === cur);
    if (matched) {
      roleEl.textContent = `${matched.role || ""} (${matched.read_only ? "READ-ONLY" : "WRITER"} · ${String(matched.model_tier || "").toUpperCase()})`;
    }
  }

  const locksEl = document.getElementById("roster-locks-list");
  if (locksEl) {
    locksEl.textContent = "";
    const locks = Array.isArray(data.active_locks) ? data.active_locks : [];
    if (locks.length === 0) {
      const p = document.createElement("p");
      p.className = "pane-placeholder";
      p.textContent = "No active directory write locks.";
      locksEl.appendChild(p);
    } else {
      for (const lk of locks) {
        const row = document.createElement("div");
        row.className = "voice-stat-badge is-alert";
        row.textContent = `LOCKED: ${String(lk.path || "")} (${String(lk.workspace || "")})`;
        locksEl.appendChild(row);
      }
    }
  }

  const runsEl = document.getElementById("roster-recent-runs");
  if (runsEl) {
    runsEl.textContent = "";
    const runs = Array.isArray(data.recent_runs) ? data.recent_runs : [];
    if (runs.length === 0) {
      const p = document.createElement("p");
      p.className = "pane-placeholder";
      p.textContent = "No recent roster runs.";
      runsEl.appendChild(p);
    } else {
      const table = document.createElement("table");
      table.className = "cc-table";
      const thead = document.createElement("thead");
      const htr = document.createElement("tr");
      for (const col of ["Profile", "Tier", "Provider", "When"]) {
        const th = document.createElement("th");
        th.textContent = col;
        htr.appendChild(th);
      }
      thead.appendChild(htr);
      const tbody = document.createElement("tbody");
      for (const r of runs) {
        const tr = document.createElement("tr");
        for (const v of [r.profile, r.model_tier, r.provider, r.created_at]) {
          const td = document.createElement("td");
          td.textContent = String(v || "");
          tr.appendChild(td);
        }
        tbody.appendChild(tr);
      }
      table.append(thead, tbody);
      runsEl.appendChild(table);
    }
  }
}

async function hydrateRosterStatus() {
  try {
    const res = await fetch("/api/roster/status", { credentials: "same-origin" });
    if (!res.ok) return;
    const data = await res.json();
    renderRosterStatus(data);
  } catch {
    // Non-fatal offline
  }
}

function renderInboxMessages(data) {
  const statusBadge = document.getElementById("inbox-status-badge");
  if (statusBadge && data) {
    statusBadge.textContent = data.inbox_enabled
      ? data.transport_configured
        ? "INBOX: READY"
        : "INBOX: UNCONFIGURED"
      : "INBOX: OFF";
    statusBadge.classList.toggle("is-nominal", Boolean(data.inbox_enabled && data.transport_configured));
  }
  const wrap = document.getElementById("inbox-messages-table");
  if (!wrap) return;
  wrap.textContent = "";
  const msgs = data && Array.isArray(data.messages) ? data.messages : [];
  if (msgs.length === 0) {
    const p = document.createElement("p");
    p.className = "pane-placeholder";
    p.textContent = "No triaged Agent Inbox messages.";
    wrap.appendChild(p);
    return;
  }
  const table = document.createElement("table");
  table.className = "cc-table";
  const thead = document.createElement("thead");
  const htr = document.createElement("tr");
  for (const col of ["Class", "Sender", "Subject", "Status"]) {
    const th = document.createElement("th");
    th.textContent = col;
    htr.appendChild(th);
  }
  thead.appendChild(htr);
  const tbody = document.createElement("tbody");

  const inspectorCard = document.getElementById("inbox-inspector-card");
  const detailMeta = document.getElementById("inbox-detail-meta");
  const draftPreview = document.getElementById("inbox-draft-preview");
  const reqSendBtn = document.getElementById("inbox-request-send-btn");
  const sendStatus = document.getElementById("inbox-send-status");
  const sendError = document.getElementById("inbox-send-error");

  for (const msg of msgs) {
    const tr = document.createElement("tr");
    tr.className = "cc-row-clickable";
    if (msg.message_id === selectedInboxMessageId) {
      tr.classList.add("is-selected");
    }
    for (const val of [msg.classification, msg.sender, msg.subject, msg.status]) {
      const td = document.createElement("td");
      td.textContent = String(val || "");
      tr.appendChild(td);
    }
    tr.addEventListener("click", () => {
      selectedInboxMessageId = String(msg.message_id || "");
      tbody.querySelectorAll("tr").forEach((r) => r.classList.remove("is-selected"));
      tr.classList.add("is-selected");
      if (inspectorCard) inspectorCard.classList.remove("hidden");
      if (detailMeta) detailMeta.textContent = `${msg.sender} · ${msg.status}`;
      if (draftPreview) {
        draftPreview.textContent = msg.draft_preview
          ? String(msg.draft_preview)
          : msg.privacy_blocked
            ? "[PRIVACY BLOCKED — quarantined locally]"
            : "(No reply draft staged for this message)";
      }
      if (reqSendBtn) {
        reqSendBtn.disabled = !msg.draft_id || Boolean(msg.privacy_blocked);
      }
      if (sendStatus) sendStatus.classList.add("hidden");
      if (sendError) sendError.classList.add("hidden");
    });
    tbody.appendChild(tr);
  }
  table.append(thead, tbody);
  wrap.appendChild(table);
}

async function hydrateInboxMessages() {
  try {
    const res = await fetch("/api/inbox/messages", { credentials: "same-origin" });
    if (!res.ok) return;
    const data = await res.json();
    renderInboxMessages(data);
  } catch {
    // Non-fatal offline
  }
}

function renderCronStatus(data) {
  if (!data || typeof data !== "object") return;
  const winBadge = document.getElementById("cron-buffer-window-badge");
  if (winBadge) {
    winBadge.textContent = `BUFFER: ${Number(data.reply_buffer_minutes || 7)}m`;
  }
  const jobsWrap = document.getElementById("cron-jobs-table");
  if (jobsWrap) {
    jobsWrap.textContent = "";
    const jobs = Array.isArray(data.jobs) ? data.jobs : [];
    if (jobs.length === 0) {
      const p = document.createElement("p");
      p.className = "pane-placeholder";
      p.textContent = "No personal cron jobs registered.";
      jobsWrap.appendChild(p);
    } else {
      const table = document.createElement("table");
      table.className = "cc-table";
      const thead = document.createElement("thead");
      const htr = document.createElement("tr");
      for (const col of ["Job", "Schedule", "Next Run", "Status"]) {
        const th = document.createElement("th");
        th.textContent = col;
        htr.appendChild(th);
      }
      thead.appendChild(htr);
      const tbody = document.createElement("tbody");
      for (const j of jobs) {
        const tr = document.createElement("tr");
        const cells = [
          [j.name || j.job_id, false],
          [j.schedule, true],
          [j.next_run_at, false],
          [j.last_status, true],
        ];
        for (const [val, nowrap] of cells) {
          const td = document.createElement("td");
          if (nowrap) td.className = "cc-cell-nowrap";
          td.textContent = String(val || "");
          tr.appendChild(td);
        }
        tbody.appendChild(tr);
      }
      table.append(thead, tbody);
      jobsWrap.appendChild(table);
    }
  }

  const bufList = document.getElementById("cron-reply-buffer-list");
  if (bufList) {
    bufList.textContent = "";
    const items = Array.isArray(data.reply_buffer) ? data.reply_buffer : [];
    if (items.length === 0) {
      const p = document.createElement("p");
      p.className = "pane-placeholder";
      p.textContent = "7-minute reply buffer queue is empty.";
      bufList.appendChild(p);
    } else {
      for (const item of items) {
        const card = document.createElement("article");
        card.className = "cc-buffer-card";
        const head = document.createElement("div");
        head.className = "brief-card-head";
        const badge = document.createElement("span");
        badge.className = "brief-card-badge";
        badge.textContent = `BUFFERED · ${String(item.target || "")}`;
        const sendsEl = document.createElement("span");
        sendsEl.className = "brief-card-time";
        sendsEl.textContent = `Sends at ${String(item.sends_at || "")}`;
        head.append(badge, sendsEl);

        const body = document.createElement("p");
        body.className = "brief-card-body";
        body.textContent = `${String(item.subject || "")}\n${String(item.preview || "")}`.trim();

        const actions = document.createElement("div");
        actions.className = "brief-actions";
        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "brief-btn";
        cancelBtn.textContent = "Cancel";
        cancelBtn.addEventListener("click", async () => {
          cancelBtn.disabled = true;
          try {
            const res = await fetch(
              `/api/cron/reply-buffer/${encodeURIComponent(item.reply_id)}/cancel`,
              { method: "POST", credentials: "same-origin" }
            );
            if (res.ok) {
              card.remove();
              hydrateCronStatus();
              return;
            }
          } catch {
            // Re-enable on transient error
          }
          cancelBtn.disabled = false;
        });
        actions.appendChild(cancelBtn);
        card.append(head, body, actions);
        bufList.appendChild(card);
      }
    }
  }
}

async function hydrateCronStatus() {
  try {
    const res = await fetch("/api/cron/status", { credentials: "same-origin" });
    if (!res.ok) return;
    const data = await res.json();
    renderCronStatus(data);
  } catch {
    // Non-fatal offline
  }
}

function initOpsControlCenter() {
  const subtabsEl = document.getElementById("ops-subtabs");
  if (subtabsEl) {
    subtabsEl.addEventListener("click", (e) => {
      const btn = e.target && e.target.closest ? e.target.closest(".cc-subtab") : null;
      if (btn && btn.dataset && btn.dataset.opsSub) {
        activateOpsSubtab(btn.dataset.opsSub);
      }
    });
  }

  const rosterRefreshBtn = document.getElementById("roster-refresh-btn");
  if (rosterRefreshBtn) {
    rosterRefreshBtn.addEventListener("click", () => hydrateRosterStatus());
  }
  const rosterForm = document.getElementById("roster-form");
  const rosterProfile = document.getElementById("roster-profile-select");
  const rosterGoal = document.getElementById("roster-goal-input");
  const rosterWorkspace = document.getElementById("roster-workspace-input");
  const rosterTargets = document.getElementById("roster-targets-input");
  const rosterLaunchBtn = document.getElementById("roster-launch-btn");
  const rosterConflict = document.getElementById("roster-conflict-banner");
  const rosterErr = document.getElementById("roster-error-banner");
  const rosterResult = document.getElementById("roster-result-box");

  if (rosterProfile) {
    rosterProfile.addEventListener("change", () => hydrateRosterStatus());
  }
  if (rosterForm) {
    rosterForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (rosterConflict) rosterConflict.classList.add("hidden");
      if (rosterErr) rosterErr.classList.add("hidden");
      const profile = rosterProfile ? String(rosterProfile.value || "researcher") : "researcher";
      const goal = rosterGoal ? String(rosterGoal.value || "").trim() : "";
      const workspaceRoot = rosterWorkspace ? String(rosterWorkspace.value || "").trim() : "";
      const rawTargets = rosterTargets ? String(rosterTargets.value || "") : "";
      const targetPaths = rawTargets
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      if (!goal || !workspaceRoot) return;
      if (rosterLaunchBtn) rosterLaunchBtn.disabled = true;
      try {
        const res = await fetch("/api/roster/runs", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            profile,
            goal,
            workspace_root: workspaceRoot,
            target_paths: targetPaths,
          }),
        });
        if (res.status === 409) {
          const err = await res.json().catch(() => ({ detail: "Directory lock conflict." }));
          if (rosterConflict) {
            rosterConflict.textContent = `409 LOCK CONFLICT: ${err.detail || "Directory locked"}`;
            rosterConflict.classList.remove("hidden");
          }
          return;
        }
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: `Run failed (${res.status})` }));
          if (rosterErr) {
            rosterErr.textContent = err.detail || "Roster run failed";
            rosterErr.classList.remove("hidden");
          }
          return;
        }
        const data = await res.json();
        if (rosterResult) {
          rosterResult.textContent = `[${data.profile_name} · ${data.provider}/${data.model}]\n${data.output || ""}`;
          rosterResult.classList.remove("hidden");
        }
        hydrateRosterStatus();
      } catch {
        if (rosterErr) {
          rosterErr.textContent = "Network error dispatching roster run.";
          rosterErr.classList.remove("hidden");
        }
      } finally {
        if (rosterLaunchBtn) rosterLaunchBtn.disabled = false;
      }
    });
  }

  const inboxRefreshBtn = document.getElementById("inbox-refresh-btn");
  if (inboxRefreshBtn) {
    inboxRefreshBtn.addEventListener("click", () => hydrateInboxMessages());
  }
  const reqSendBtn = document.getElementById("inbox-request-send-btn");
  if (reqSendBtn) {
    reqSendBtn.addEventListener("click", async () => {
      if (!selectedInboxMessageId) return;
      const sendStatus = document.getElementById("inbox-send-status");
      const sendError = document.getElementById("inbox-send-error");
      if (sendStatus) sendStatus.classList.add("hidden");
      if (sendError) sendError.classList.add("hidden");
      reqSendBtn.disabled = true;
      try {
        const res = await fetch(
          `/api/inbox/messages/${encodeURIComponent(selectedInboxMessageId)}/request-send`,
          { method: "POST", credentials: "same-origin" }
        );
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: `Send request failed (${res.status})` }));
          if (sendError) {
            sendError.textContent = err.detail || "Could not request Red-tier send";
            sendError.classList.remove("hidden");
          }
          reqSendBtn.disabled = false;
          return;
        }
        const data = await res.json();
        if (data && data.approval) {
          renderApprovalCard(data.approval);
        } else {
          hydratePendingApprovals();
        }
        if (sendStatus) {
          sendStatus.textContent = `Red-tier send approval (${data.request_id}) queued in Approvals Tray.`;
          sendStatus.classList.remove("hidden");
        }
        hydrateInboxMessages();
      } catch {
        if (sendError) {
          sendError.textContent = "Network error requesting Red-tier send.";
          sendError.classList.remove("hidden");
        }
        reqSendBtn.disabled = false;
      }
    });
  }

  const cronRefreshBtn = document.getElementById("cron-refresh-btn");
  if (cronRefreshBtn) {
    cronRefreshBtn.addEventListener("click", () => hydrateCronStatus());
  }
}

(function initMobileBanner() {
  const banner = document.getElementById("mobile-switch-banner");
  const dismissBtn = document.getElementById("dismiss-mobile-banner-btn");
  if (!banner) return;
  try {
    if (
      window.matchMedia &&
      window.matchMedia("(max-width: 767px)").matches &&
      sessionStorage.getItem("sushi_desktop_view") !== "1"
    ) {
      banner.classList.remove("hidden");
    }
  } catch {
    // ignore storage/media errors
  }
  if (dismissBtn) {
    dismissBtn.addEventListener("click", () => {
      banner.classList.add("hidden");
      try {
        sessionStorage.setItem("sushi_desktop_view", "1");
      } catch {
        // ignore storage errors
      }
    });
  }
})();

(function initSetupWizard() {
  if (!setupView) return;
  const goTo = async (stepName, extraPatch = {}) => {
    renderSetupStep(stepName);
    await persistSetupState({ setup_step: stepName, ...extraPatch });
  };
  const finishSetup = async () => {
    await persistSetupState({ setup_complete: true, setup_step: "ready" });
    showApp();
  };

  const startBtn = document.getElementById("setup-start-btn");
  if (startBtn) {
    startBtn.addEventListener("click", () => goTo("mic_test"));
  }
  const skipBtn = document.getElementById("setup-skip-btn");
  if (skipBtn) {
    skipBtn.addEventListener("click", () => finishSetup());
  }
  const micTestBtn = document.getElementById("setup-mic-test-btn");
  const micStatus = document.getElementById("setup-mic-status");
  if (micTestBtn) {
    micTestBtn.addEventListener("click", async () => {
      if (micStatus) {
        micStatus.textContent = "Listening for 2 seconds...";
      }
      try {
        const res = await fetch("/api/voice/mic-test", { method: "POST" });
        const data = await res.json().catch(() => ({}));
        if (micStatus) {
          micStatus.textContent = res.ok
            ? data.detail || "Mic check complete."
            : data.detail || "Mic test unavailable on this device.";
        }
      } catch {
        if (micStatus) {
          micStatus.textContent = "Could not reach mic test endpoint.";
        }
      }
    });
  }
  const micNextBtn = document.getElementById("setup-mic-next-btn");
  if (micNextBtn) {
    micNextBtn.addEventListener("click", () => goTo("dry_run"));
  }

  const dryRunResult = document.getElementById("setup-dryrun-result");
  const runSetupDryRun = async (command) => {
    if (dryRunResult) {
      dryRunResult.classList.remove("hidden");
      dryRunResult.textContent = "Running preview...";
    }
    try {
      const res = await fetch("/api/setup/dry-run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ command }),
      });
      const data = await res.json().catch(() => ({}));
      if (dryRunResult) {
        dryRunResult.textContent = res.ok
          ? `${data.reply || "Done"} (${data.latency_ms ?? 0} ms)`
          : data.detail || "Preview failed.";
      }
    } catch {
      if (dryRunResult) {
        dryRunResult.textContent = "Preview failed.";
      }
    }
  };
  const dryStatusBtn = document.getElementById("setup-dryrun-status-btn");
  if (dryStatusBtn) {
    dryStatusBtn.addEventListener("click", () => runSetupDryRun("system status"));
  }
  const dryScrollBtn = document.getElementById("setup-dryrun-scroll-btn");
  if (dryScrollBtn) {
    dryScrollBtn.addEventListener("click", () => runSetupDryRun("scroll down"));
  }
  const dryNextBtn = document.getElementById("setup-dryrun-next-btn");
  if (dryNextBtn) {
    dryNextBtn.addEventListener("click", () => goTo("pick_ai"));
  }

  const aiStatus = document.getElementById("setup-ai-status");
  const aiFreeBtn = document.getElementById("setup-ai-free-btn");
  if (aiFreeBtn) {
    aiFreeBtn.addEventListener("click", async () => {
      if (aiStatus) {
        aiStatus.classList.remove("hidden");
        aiStatus.textContent = "Selected free Sushi router.";
      }
      await goTo("shortcut", {
        ai_provider_ref: {
          mode: "free_router",
          provider: "free_router",
          keyring_account: "default",
        },
      });
    });
  }
  const aiForm = document.getElementById("setup-ai-key-form");
  const aiProviderSel = document.getElementById("setup-ai-provider-select");
  const aiKeyInput = document.getElementById("setup-ai-key-input");
  if (aiForm) {
    aiForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const provider = aiProviderSel ? aiProviderSel.value : "gemini";
      const apiKey = aiKeyInput ? aiKeyInput.value.trim() : "";
      if (!apiKey) {
        if (aiStatus) {
          aiStatus.classList.remove("hidden");
          aiStatus.textContent = "Paste an API key first, or use the free router.";
        }
        return;
      }
      try {
        const res = await fetch("/api/setup/provider-key", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ provider, api_key: apiKey, account: "default" }),
        });
        if (aiKeyInput) {
          aiKeyInput.value = "";
        }
        if (aiStatus) {
          aiStatus.classList.remove("hidden");
          aiStatus.textContent = res.ok
            ? `Saved ${provider} key to Windows Credential Manager.`
            : "Could not save key.";
        }
      } catch {
        if (aiStatus) {
          aiStatus.classList.remove("hidden");
          aiStatus.textContent = "Could not save key.";
        }
      }
    });
  }
  const aiNextBtn = document.getElementById("setup-ai-next-btn");
  if (aiNextBtn) {
    aiNextBtn.addEventListener("click", () => goTo("shortcut"));
  }

  const shortcutNextBtn = document.getElementById("setup-shortcut-next-btn");
  const shortcutSel = document.getElementById("setup-shortcut-select");
  if (shortcutNextBtn) {
    shortcutNextBtn.addEventListener("click", () =>
      goTo("practice", {
        hold_to_talk_shortcut: shortcutSel ? shortcutSel.value : "ctrl+space",
      })
    );
  }

  const practiceList = document.getElementById("setup-practice-list");
  if (practiceList) {
    practiceList.addEventListener("click", async (e) => {
      const btn = e.target && typeof e.target.closest === "function"
        ? e.target.closest("[data-practice-cmd]")
        : null;
      if (!btn) return;
      pendingPracticeCommand = btn.getAttribute("data-practice-cmd") || "";
      await finishSetup();
    });
  }
  const practiceNextBtn = document.getElementById("setup-practice-next-btn");
  if (practiceNextBtn) {
    practiceNextBtn.addEventListener("click", () => goTo("ready"));
  }
  const finishBtn = document.getElementById("setup-finish-btn");
  if (finishBtn) {
    finishBtn.addEventListener("click", () => finishSetup());
  }
})();

const I18N_MESSAGES = {
  en: {
    htmlLang: "en",
    placeholder: "Ask Sushi anything…",
    numbersBtn: "Numbers",
    micAria: "Speak command",
    voiceOn: "Voice on",
    voiceMuted: "Voice muted",
  },
  hi: {
    htmlLang: "hi",
    placeholder: "सुशी से कुछ भी पूछें…",
    numbersBtn: "नंबर",
    micAria: "आवाज़ से बोलें",
    voiceOn: "आवाज़ चालू",
    voiceMuted: "आवाज़ बंद",
  },
  hinglish: {
    htmlLang: "en-IN",
    placeholder: "Sushi se kuch bhi poocho…",
    numbersBtn: "Numbers",
    micAria: "Bolo (mic)",
    voiceOn: "Voice chalu",
    voiceMuted: "Voice mute",
  },
};

function applyUiLanguage(lang) {
  const key = Object.prototype.hasOwnProperty.call(I18N_MESSAGES, lang) ? lang : "en";
  const dict = I18N_MESSAGES[key];
  if (document.documentElement) {
    document.documentElement.setAttribute("lang", dict.htmlLang);
  }
  const msgInput = document.getElementById("message-input");
  if (msgInput) {
    msgInput.setAttribute("placeholder", dict.placeholder);
  }
  const numsBtn = document.getElementById("voice-nums-btn");
  if (numsBtn) {
    numsBtn.textContent = dict.numbersBtn;
  }
  const micBtnEl = document.getElementById("mic-btn");
  if (micBtnEl) {
    micBtnEl.setAttribute("aria-label", dict.micAria);
  }
}

function initLanguageSettings() {
  const uiSel = document.getElementById("settings-ui-language-select");
  const voiceSel = document.getElementById("settings-voice-language-select");
  if (!uiSel && !voiceSel) return;

  async function saveLanguage() {
    const body = {};
    if (uiSel) body.ui_language = uiSel.value;
    if (voiceSel) body.voice_language = voiceSel.value;
    if (body.ui_language) applyUiLanguage(body.ui_language);
    try {
      await fetch("/api/settings/language", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
    } catch {
      // Offline / unauthenticated — keep local UI choice
    }
  }

  if (uiSel) uiSel.addEventListener("change", saveLanguage);
  if (voiceSel) voiceSel.addEventListener("change", saveLanguage);
}

function hydrateLanguageSettings() {
  const uiSel = document.getElementById("settings-ui-language-select");
  const voiceSel = document.getElementById("settings-voice-language-select");
  if (!uiSel && !voiceSel) return;

  fetch("/api/settings/language", { credentials: "same-origin" })
    .then((r) => (r.ok ? r.json() : null))
    .then((data) => {
      if (!data) return;
      if (uiSel && data.ui_language) {
        uiSel.value = String(data.ui_language);
        applyUiLanguage(String(data.ui_language));
      }
      if (voiceSel && data.voice_language) {
        voiceSel.value = String(data.voice_language);
      }
    })
    .catch(() => {});
}

initLanguageSettings();

// ── Phase 7: Background Task Inbox, Day Journal, Playbooks & Local File Search ──
const TASK_INBOX_POLL_MS = 15000;
let taskInboxPollTimer = null;
let taskInboxAuthenticated = false;
let taskInboxExpanded = false;
let lastMatchedFilePaths = [];

function createPhase7Badge(text, variant = "") {
  const badge = document.createElement("span");
  badge.className = "glass-badge";
  if (variant === "warn") badge.classList.add("phase7-badge-warn");
  if (variant === "danger") badge.classList.add("phase7-badge-danger");
  badge.textContent = String(text || "");
  return badge;
}

function setPhase7Status(id, message) {
  const el = document.getElementById(id);
  if (el) {
    el.textContent = String(message || "");
  }
}

function renderTaskInbox(data) {
  const stack = document.getElementById("task-inbox-card-stack");
  const summaryEl = document.getElementById("task-inbox-summary");
  const toggleBtn = document.getElementById("task-inbox-toggle-btn");
  const listEl = document.getElementById("task-inbox-list");
  if (!stack) return;

  const cards = Array.isArray(data && data.cards) ? data.cards : [];
  const activeCount = Number(data && data.active_count ? data.active_count : 0);
  const summaryText = String((data && data.summary_text) || "All quiet");

  if (summaryEl) {
    summaryEl.textContent = summaryText;
  }

  if (listEl) {
    listEl.textContent = "";
    if (cards.length === 0) {
      const empty = document.createElement("p");
      empty.className = "phase7-row-meta";
      empty.textContent = "No background tasks running right now.";
      listEl.appendChild(empty);
    } else {
      for (const card of cards) {
        const row = document.createElement("article");
        row.className = "task-inbox-card";
        row.setAttribute("role", "listitem");

        const top = document.createElement("div");
        top.className = "task-inbox-card-top";
        const title = document.createElement("span");
        title.className = "task-inbox-card-title";
        title.textContent = String(card.title || "Background task");
        const chips = document.createElement("div");
        chips.className = "task-inbox-chips";
        const sourceBadge = createPhase7Badge(card.source || "task");
        const statusText = String(card.status || "queued");
        const statusVariant = statusText === "failed"
          ? "danger"
          : (statusText === "waiting" || statusText === "locked") ? "warn" : "";
        const statusBadge = createPhase7Badge(statusText, statusVariant);
        chips.append(sourceBadge, statusBadge);
        top.append(title, chips);
        row.appendChild(top);

        if (card.detail) {
          const detail = document.createElement("p");
          detail.className = "task-inbox-card-detail";
          detail.textContent = String(card.detail);
          row.appendChild(detail);
        }

        if (typeof card.progress === "number" && Number.isFinite(card.progress)) {
          const clamped = Math.max(0, Math.min(1, card.progress));
          const pct = Math.round(clamped * 100);
          const prog = document.createElement("progress");
          prog.className = "task-inbox-progress";
          prog.setAttribute("max", "100");
          prog.setAttribute("value", String(pct));
          row.appendChild(prog);
        }

        listEl.appendChild(row);
      }
    }
    listEl.classList.toggle("hidden", !taskInboxExpanded);
  }

  if (toggleBtn) {
    toggleBtn.setAttribute("aria-expanded", taskInboxExpanded ? "true" : "false");
    toggleBtn.textContent = taskInboxExpanded ? "Hide" : "Details";
  }

  stack.classList.toggle("hidden", activeCount === 0 && !taskInboxExpanded);
}

async function hydrateTaskInbox() {
  if (!taskInboxAuthenticated || document.hidden) return;
  try {
    const res = await fetch("/api/task-inbox?limit=8", { credentials: "same-origin" });
    if (!res.ok) return;
    const data = await res.json();
    renderTaskInbox(data);
  } catch {
    // Keep last calm state when temporarily offline
  }
}

function stopTaskInboxPolling() {
  taskInboxAuthenticated = false;
  taskInboxExpanded = false;
  if (taskInboxPollTimer !== null) {
    clearInterval(taskInboxPollTimer);
    taskInboxPollTimer = null;
  }
  const stack = document.getElementById("task-inbox-card-stack");
  const listEl = document.getElementById("task-inbox-list");
  if (stack) stack.classList.add("hidden");
  if (listEl) listEl.classList.add("hidden");
}

function startTaskInboxPolling() {
  stopTaskInboxPolling();
  taskInboxAuthenticated = true;
  hydrateTaskInbox();
  taskInboxPollTimer = setInterval(() => {
    if (!document.hidden && taskInboxAuthenticated) {
      hydrateTaskInbox();
    }
  }, TASK_INBOX_POLL_MS);
}

function renderJournalEntries(entries, headerText = "") {
  const listEl = document.getElementById("journal-results-list");
  if (!listEl) return;
  listEl.textContent = "";
  if (headerText) {
    const hdr = document.createElement("p");
    hdr.className = "phase7-row-meta";
    hdr.textContent = headerText;
    listEl.appendChild(hdr);
  }
  const rows = Array.isArray(entries) ? entries : [];
  if (rows.length === 0) {
    const empty = document.createElement("p");
    empty.className = "phase7-row-meta";
    empty.textContent = "No journal entries found yet.";
    listEl.appendChild(empty);
    return;
  }
  for (const entry of rows) {
    const card = document.createElement("article");
    card.className = "phase7-row";
    const head = document.createElement("div");
    head.className = "phase7-row-head";
    const title = document.createElement("span");
    title.className = "phase7-row-title";
    title.textContent = String(entry.title || "Note");
    const actions = document.createElement("div");
    actions.className = "task-inbox-chips";
    actions.appendChild(createPhase7Badge(entry.kind || "note"));
    if (entry.id !== undefined && entry.id !== null) {
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "glass-pill-btn subtle-btn";
      delBtn.textContent = "Delete";
      delBtn.setAttribute("data-journal-delete-id", String(entry.id));
      delBtn.addEventListener("click", async () => {
        try {
          const res = await fetch(`/api/journal/entries/${encodeURIComponent(entry.id)}`, {
            method: "DELETE",
            credentials: "same-origin",
          });
          if (res.ok) {
            card.remove();
            setPhase7Status("journal-status-line", "Entry removed.");
          }
        } catch {
          setPhase7Status("journal-status-line", "Could not delete entry.");
        }
      });
      actions.appendChild(delBtn);
    }
    head.append(title, actions);
    card.appendChild(head);
    if (entry.summary) {
      const body = document.createElement("p");
      body.className = "phase7-row-body";
      body.textContent = String(entry.summary);
      card.appendChild(body);
    }
    const meta = document.createElement("span");
    meta.className = "phase7-row-meta";
    meta.textContent = [entry.app_name, entry.ts].filter(Boolean).join(" · ");
    card.appendChild(meta);
    listEl.appendChild(card);
  }
}

async function hydrateDayJournal() {
  try {
    const [statusRes, entriesRes] = await Promise.all([
      fetch("/api/journal/status", { credentials: "same-origin" }),
      fetch("/api/journal/entries?limit=15", { credentials: "same-origin" }),
    ]);
    const toggleEl = document.getElementById("journal-optin-toggle");
    if (statusRes.ok && toggleEl) {
      const st = await statusRes.json();
      toggleEl.checked = Boolean(st && st.enabled);
    }
    if (entriesRes.ok) {
      const data = await entriesRes.json();
      renderJournalEntries(data && data.entries);
    }
  } catch {
    // Non-fatal offline
  }
}

function renderPlaybooks(data) {
  const pbList = document.getElementById("playbooks-list");
  const propList = document.getElementById("playbook-proposals-list");
  const playbooks = Array.isArray(data && data.playbooks) ? data.playbooks : [];
  const proposals = Array.isArray(data && data.proposals) ? data.proposals : [];

  if (pbList) {
    pbList.textContent = "";
    if (playbooks.length === 0) {
      const empty = document.createElement("p");
      empty.className = "phase7-row-meta";
      empty.textContent = "No playbooks available.";
      pbList.appendChild(empty);
    } else {
      for (const pb of playbooks) {
        const pbId = String(pb.id || "");
        const row = document.createElement("article");
        row.className = "phase7-row";
        const head = document.createElement("div");
        head.className = "phase7-row-head";
        const title = document.createElement("span");
        title.className = "phase7-row-title";
        title.textContent = String(pb.name || pbId);
        const badges = document.createElement("div");
        badges.className = "task-inbox-chips";
        const risk = String(pb.risk_tier || "amber");
        badges.appendChild(createPhase7Badge(pb.app || "Windows"));
        badges.appendChild(createPhase7Badge(risk, risk === "red" ? "danger" : risk === "amber" ? "warn" : ""));
        if (pb.enabled) {
          badges.appendChild(createPhase7Badge("enabled"));
        }
        head.append(title, badges);
        row.appendChild(head);

        if (pb.description) {
          const desc = document.createElement("p");
          desc.className = "phase7-row-body";
          desc.textContent = String(pb.description);
          row.appendChild(desc);
        }

        const actions = document.createElement("div");
        actions.className = "phase7-actions-row";
        const runPlaybookAction = async (actionName, okLabel) => {
          try {
            const res = await fetch(
              `/api/playbooks/${encodeURIComponent(pbId)}/${actionName}`,
              { method: "POST", credentials: "same-origin" }
            );
            const payload = await res.json().catch(() => ({}));
            if (!res.ok) {
              setPhase7Status("playbooks-status-line", payload.detail || `Could not run ${actionName}.`);
              return;
            }
            const detailMsg = (payload.self_test && payload.self_test.message)
              ? payload.self_test.message
              : (payload.message || "");
            if (actionName === "enable" && payload.enabled === false) {
              setPhase7Status(
                "playbooks-status-line",
                detailMsg || `Could not enable ${pb.name || pbId}. Dry-run check did not pass.`
              );
              hydratePlaybooks();
              return;
            }
            if (actionName === "self-test" && payload.ok === false) {
              setPhase7Status(
                "playbooks-status-line",
                detailMsg || `Self-test needs attention for ${pb.name || pbId}.`
              );
              hydratePlaybooks();
              return;
            }
            setPhase7Status("playbooks-status-line", detailMsg || okLabel);
            hydratePlaybooks();
          } catch {
            setPhase7Status("playbooks-status-line", `Could not run ${actionName}.`);
          }
        };

        const enableBtn = document.createElement("button");
        enableBtn.type = "button";
        enableBtn.className = "glass-pill-btn subtle-btn";
        enableBtn.textContent = "Enable";
        enableBtn.setAttribute("data-playbook-action", "enable");
        enableBtn.setAttribute("data-playbook-id", pbId);
        enableBtn.addEventListener("click", () => runPlaybookAction("enable", `Enabled ${pb.name || pbId}.`));

        const testBtn = document.createElement("button");
        testBtn.type = "button";
        testBtn.className = "glass-pill-btn subtle-btn";
        testBtn.textContent = "Self-test";
        testBtn.setAttribute("data-playbook-action", "self-test");
        testBtn.setAttribute("data-playbook-id", pbId);
        testBtn.addEventListener("click", () => runPlaybookAction("self-test", `Self-test complete for ${pb.name || pbId}.`));

        const disableBtn = document.createElement("button");
        disableBtn.type = "button";
        disableBtn.className = "glass-pill-btn subtle-btn";
        disableBtn.textContent = "Disable";
        disableBtn.setAttribute("data-playbook-action", "disable");
        disableBtn.setAttribute("data-playbook-id", pbId);
        disableBtn.addEventListener("click", () => runPlaybookAction("disable", `Disabled ${pb.name || pbId}.`));

        actions.append(enableBtn, testBtn, disableBtn);
        row.appendChild(actions);
        pbList.appendChild(row);
      }
    }
  }

  if (propList) {
    propList.textContent = "";
    const pending = proposals.filter((p) => !p.status || p.status === "pending_red_approval");
    if (pending.length === 0) {
      const empty = document.createElement("p");
      empty.className = "phase7-row-meta";
      empty.textContent = "No repair suggestions waiting.";
      propList.appendChild(empty);
    } else {
      for (const prop of pending) {
        const propId = String(prop.proposal_id || "");
        const card = document.createElement("article");
        card.className = "phase7-row";
        const head = document.createElement("div");
        head.className = "phase7-row-head";
        const title = document.createElement("span");
        title.className = "phase7-row-title";
        title.textContent = `${String(prop.playbook_id || "Playbook")} · ${String(prop.step_id || "step")}`;
        head.append(title, createPhase7Badge("needs approval", "danger"));
        card.appendChild(head);

        const body = document.createElement("p");
        body.className = "phase7-row-body";
        body.textContent = String(prop.reason || "Updated control suggested.");
        card.appendChild(body);

        const actions = document.createElement("div");
        actions.className = "phase7-actions-row";
        const decide = async (approved) => {
          try {
            const res = await fetch(
              `/api/playbooks/proposals/${encodeURIComponent(propId)}/decide`,
              {
                method: "POST",
                credentials: "same-origin",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ approved }),
              }
            );
            const payload = await res.json().catch(() => ({}));
            if (!res.ok) {
              setPhase7Status("playbooks-status-line", payload.detail || "Could not save decision.");
              return;
            }
            setPhase7Status("playbooks-status-line", approved ? "Repair approved and applied." : "Repair rejected.");
            hydratePlaybooks();
          } catch {
            setPhase7Status("playbooks-status-line", "Could not reach Sushi server.");
          }
        };

        const approveBtn = document.createElement("button");
        approveBtn.type = "button";
        approveBtn.className = "glass-pill-btn";
        approveBtn.textContent = "Approve repair";
        approveBtn.setAttribute("data-proposal-decision", "approve");
        approveBtn.setAttribute("data-proposal-id", propId);
        approveBtn.addEventListener("click", () => decide(true));

        const rejectBtn = document.createElement("button");
        rejectBtn.type = "button";
        rejectBtn.className = "glass-pill-btn subtle-btn";
        rejectBtn.textContent = "Reject";
        rejectBtn.setAttribute("data-proposal-decision", "reject");
        rejectBtn.setAttribute("data-proposal-id", propId);
        rejectBtn.addEventListener("click", () => decide(false));

        actions.append(approveBtn, rejectBtn);
        card.appendChild(actions);
        propList.appendChild(card);
      }
    }
  }
}

async function hydratePlaybooks() {
  try {
    const res = await fetch("/api/playbooks", { credentials: "same-origin" });
    if (!res.ok) return;
    const data = await res.json();
    renderPlaybooks(data);
  } catch {
    // Non-fatal offline
  }
}

function renderFileRoots(roots) {
  const listEl = document.getElementById("file-roots-list");
  if (!listEl) return;
  listEl.textContent = "";
  const rows = Array.isArray(roots) ? roots : [];
  if (rows.length === 0) {
    const empty = document.createElement("p");
    empty.className = "phase7-row-meta";
    empty.textContent = "No folders allowed yet.";
    listEl.appendChild(empty);
    return;
  }
  for (const root of rows) {
    const rootId = String(root.root_id || root.id || "");
    const card = document.createElement("article");
    card.className = "phase7-row";
    const head = document.createElement("div");
    head.className = "phase7-row-head";
    const label = document.createElement("span");
    label.className = "phase7-row-title";
    label.textContent = String(root.label || root.root_path || "Folder");
    const rmBtn = document.createElement("button");
    rmBtn.type = "button";
    rmBtn.className = "glass-pill-btn subtle-btn";
    rmBtn.textContent = "Remove";
    rmBtn.setAttribute("data-file-root-remove-id", rootId);
    rmBtn.addEventListener("click", async () => {
      try {
        const res = await fetch(`/api/files/roots/${encodeURIComponent(rootId)}`, {
          method: "DELETE",
          credentials: "same-origin",
        });
        if (res.ok) {
          setPhase7Status("file-status-line", "Folder removed from search.");
          hydrateFileRoots();
        }
      } catch {
        setPhase7Status("file-status-line", "Could not remove folder.");
      }
    });
    head.append(label, rmBtn);
    const meta = document.createElement("span");
    meta.className = "phase7-row-meta";
    meta.textContent = String(root.root_path || "");
    card.append(head, meta);
    listEl.appendChild(card);
  }
}

async function hydrateFileRoots() {
  try {
    const res = await fetch("/api/files/roots", { credentials: "same-origin" });
    if (!res.ok) return;
    const data = await res.json();
    renderFileRoots(data && data.roots);
  } catch {
    // Non-fatal offline
  }
}

function renderFileResults(items, answerText = "") {
  const resultsEl = document.getElementById("file-ask-results");
  if (!resultsEl) return;
  resultsEl.textContent = "";
  const rows = Array.isArray(items) ? items : [];
  lastMatchedFilePaths = rows.map((r) => String(r.path || "")).filter(Boolean);

  if (answerText) {
    const ans = document.createElement("div");
    ans.className = "phase7-answer-card";
    ans.textContent = String(answerText);
    resultsEl.appendChild(ans);
  }

  if (rows.length === 0 && !answerText) {
    const empty = document.createElement("p");
    empty.className = "phase7-row-meta";
    empty.textContent = "No matching files found.";
    resultsEl.appendChild(empty);
    return;
  }

  for (const hit of rows) {
    const card = document.createElement("article");
    card.className = "phase7-row";
    const title = document.createElement("span");
    title.className = "phase7-row-title";
    title.textContent = String(hit.filename || hit.path || "File");
    const body = document.createElement("p");
    body.className = "phase7-row-body";
    body.textContent = String(hit.snippet || "");
    const meta = document.createElement("span");
    meta.className = "phase7-row-meta";
    meta.textContent = [hit.root_label, hit.path].filter(Boolean).join(" · ");
    card.append(title, body, meta);
    resultsEl.appendChild(card);
  }
}

function initPhase7UiControls() {
  // Background Task Inbox controls
  const inboxToggleBtn = document.getElementById("task-inbox-toggle-btn");
  if (inboxToggleBtn) {
    inboxToggleBtn.addEventListener("click", () => {
      taskInboxExpanded = !taskInboxExpanded;
      const listEl = document.getElementById("task-inbox-list");
      const stack = document.getElementById("task-inbox-card-stack");
      if (listEl) listEl.classList.toggle("hidden", !taskInboxExpanded);
      inboxToggleBtn.setAttribute("aria-expanded", taskInboxExpanded ? "true" : "false");
      inboxToggleBtn.textContent = taskInboxExpanded ? "Hide" : "Details";
      if (stack && taskInboxExpanded) stack.classList.remove("hidden");
    });
  }
  const inboxRefreshBtn = document.getElementById("task-inbox-refresh-btn");
  if (inboxRefreshBtn) {
    inboxRefreshBtn.addEventListener("click", () => hydrateTaskInbox());
  }
  if (typeof document.addEventListener === "function") {
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && taskInboxAuthenticated) {
        hydrateTaskInbox();
      }
    });
  }
  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("beforeunload", stopTaskInboxPolling);
  }

  // Day Journal controls
  const journalToggle = document.getElementById("journal-optin-toggle");
  if (journalToggle) {
    journalToggle.addEventListener("change", async () => {
      try {
        const res = await fetch("/api/journal/toggle", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: Boolean(journalToggle.checked) }),
        });
        if (res.ok) {
          const st = await res.json();
          setPhase7Status(
            "journal-status-line",
            st.enabled ? "Daily summaries turned on." : "Daily summaries turned off."
          );
        }
      } catch {
        setPhase7Status("journal-status-line", "Could not update journal setting.");
      }
    });
  }
  const journalRecallBtn = document.getElementById("journal-recall-btn");
  const journalRecallInput = document.getElementById("journal-recall-input");
  if (journalRecallBtn) {
    journalRecallBtn.addEventListener("click", async () => {
      const q = journalRecallInput ? String(journalRecallInput.value || "").trim() : "";
      try {
        const res = await fetch(
          `/api/journal/recall?q=${encodeURIComponent(q)}&limit=10`,
          { credentials: "same-origin" }
        );
        if (res.ok) {
          const data = await res.json();
          const winLabel = data && data.window && data.window.label ? `Showing ${data.window.label}` : "";
          renderJournalEntries(data && data.entries, winLabel);
        }
      } catch {
        setPhase7Status("journal-status-line", "Could not search journal.");
      }
    });
  }
  const journalMilestoneBtn = document.getElementById("journal-milestone-btn");
  const journalMilestoneInput = document.getElementById("journal-milestone-input");
  if (journalMilestoneBtn) {
    journalMilestoneBtn.addEventListener("click", async () => {
      const title = journalMilestoneInput ? String(journalMilestoneInput.value || "").trim() : "";
      if (!title) return;
      try {
        const res = await fetch("/api/journal/milestone", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ title, summary: "", app_name: "" }),
        });
        if (res.ok) {
          if (journalMilestoneInput) journalMilestoneInput.value = "";
          setPhase7Status("journal-status-line", "Milestone saved.");
          hydrateDayJournal();
        }
      } catch {
        setPhase7Status("journal-status-line", "Could not save milestone.");
      }
    });
  }
  const journalSyncBtn = document.getElementById("journal-sync-btn");
  if (journalSyncBtn) {
    journalSyncBtn.addEventListener("click", async () => {
      try {
        const res = await fetch("/api/journal/sync-outbound", {
          method: "POST",
          credentials: "same-origin",
        });
        if (res.ok) {
          const data = await res.json();
          setPhase7Status("journal-status-line", `Synced ${Number(data.synced || 0)} entries.`);
          hydrateDayJournal();
        }
      } catch {
        setPhase7Status("journal-status-line", "Could not sync outbound log.");
      }
    });
  }
  const journalClearBtn = document.getElementById("journal-clear-btn");
  if (journalClearBtn) {
    journalClearBtn.addEventListener("click", async () => {
      try {
        const res = await fetch("/api/journal/entries", {
          method: "DELETE",
          credentials: "same-origin",
        });
        if (res.ok) {
          renderJournalEntries([]);
          setPhase7Status("journal-status-line", "Journal cleared.");
        }
      } catch {
        setPhase7Status("journal-status-line", "Could not clear journal.");
      }
    });
  }

  // Playbook Library controls
  const playbooksRefreshBtn = document.getElementById("playbooks-refresh-btn");
  if (playbooksRefreshBtn) {
    playbooksRefreshBtn.addEventListener("click", () => hydratePlaybooks());
  }

  // Local File Ask & Search controls
  const fileAddBtn = document.getElementById("file-root-add-btn");
  const filePathInput = document.getElementById("file-root-path-input");
  const fileLabelInput = document.getElementById("file-root-label-input");
  const fileConsentBox = document.getElementById("file-root-consent-checkbox");
  if (fileAddBtn) {
    fileAddBtn.addEventListener("click", async () => {
      const folderPath = filePathInput ? String(filePathInput.value || "").trim() : "";
      const label = fileLabelInput ? String(fileLabelInput.value || "").trim() : "";
      const consented = Boolean(fileConsentBox && fileConsentBox.checked);
      if (!consented) {
        setPhase7Status("file-status-line", "Check the permission box before adding a folder.");
        return;
      }
      if (!folderPath) {
        setPhase7Status("file-status-line", "Enter a folder path first.");
        return;
      }
      try {
        const res = await fetch("/api/files/roots", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            path: folderPath,
            label: label || null,
            consent_granted: true,
          }),
        });
        const payload = await res.json().catch(() => ({}));
        if (!res.ok) {
          setPhase7Status("file-status-line", payload.detail || "Could not add folder.");
          return;
        }
        if (filePathInput) filePathInput.value = "";
        if (fileLabelInput) fileLabelInput.value = "";
        if (fileConsentBox) fileConsentBox.checked = false;
        setPhase7Status("file-status-line", "Folder allowed for search.");
        hydrateFileRoots();
      } catch {
        setPhase7Status("file-status-line", "Could not add folder.");
      }
    });
  }

  const fileIndexBtn = document.getElementById("file-index-btn");
  if (fileIndexBtn) {
    fileIndexBtn.addEventListener("click", async () => {
      setPhase7Status("file-status-line", "Indexing allowed folders...");
      try {
        const res = await fetch("/api/files/index", {
          method: "POST",
          credentials: "same-origin",
        });
        if (res.ok) {
          const stats = await res.json();
          const indexedCount = Number(stats.files_indexed || 0);
          const skippedCount = Number(stats.files_skipped_unchanged || 0);
          setPhase7Status(
            "file-status-line",
            `Indexed ${indexedCount} files (${skippedCount} unchanged).`
          );
        }
      } catch {
        setPhase7Status("file-status-line", "Could not index folders.");
      }
    });
  }

  const fileAskInput = document.getElementById("file-ask-input");
  const fileSearchBtn = document.getElementById("file-search-btn");
  if (fileSearchBtn) {
    fileSearchBtn.addEventListener("click", async () => {
      const q = fileAskInput ? String(fileAskInput.value || "").trim() : "";
      if (!q) return;
      try {
        const res = await fetch(
          `/api/files/search?q=${encodeURIComponent(q)}&limit=10`,
          { credentials: "same-origin" }
        );
        if (res.ok) {
          const data = await res.json();
          renderFileResults(data && data.hits);
        }
      } catch {
        setPhase7Status("file-status-line", "Could not search files.");
      }
    });
  }

  const fileAskBtn = document.getElementById("file-ask-btn");
  if (fileAskBtn) {
    fileAskBtn.addEventListener("click", async () => {
      const question = fileAskInput ? String(fileAskInput.value || "").trim() : "";
      if (!question) return;
      try {
        const res = await fetch("/api/files/ask", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ question, limit: 5 }),
        });
        if (res.ok) {
          const data = await res.json();
          renderFileResults(data && data.citations, data && data.answer);
        }
      } catch {
        setPhase7Status("file-status-line", "Could not answer from local files.");
      }
    });
  }

  const fileDraftForm = document.getElementById("file-draft-handoff-form");
  const fileDraftTo = document.getElementById("file-draft-to-input");
  const fileDraftSubject = document.getElementById("file-draft-subject-input");
  if (fileDraftForm) {
    fileDraftForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const to = fileDraftTo ? String(fileDraftTo.value || "").trim() : "";
      const subject = fileDraftSubject ? String(fileDraftSubject.value || "").trim() : "";
      if (!to || !subject) {
        setPhase7Status("file-status-line", "Enter recipient and subject first.");
        return;
      }
      if (lastMatchedFilePaths.length === 0) {
        setPhase7Status("file-status-line", "Search or ask for a file first.");
        return;
      }
      try {
        const res = await fetch("/api/files/draft-handoff", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            file_paths: lastMatchedFilePaths,
            to,
            subject,
            body: `Sharing matched files: ${lastMatchedFilePaths.join(", ")}`,
          }),
        });
        const payload = await res.json().catch(() => ({}));
        if (!res.ok) {
          setPhase7Status("file-status-line", payload.detail || "Could not save email draft.");
          return;
        }
        setPhase7Status("file-status-line", "Email draft saved (not sent).");
      } catch {
        setPhase7Status("file-status-line", "Could not save email draft.");
      }
    });
  }
}

initPhase7UiControls();

// ── Phase 8 (#14): Editable Multi-Step Plan Card ──────────────────────────
let activeEditablePlan = null;

function setPlanStatusLine(message) {
  const line = document.getElementById("plan-editor-status");
  if (!line) return;
  if (!message) {
    line.textContent = "";
    line.classList.add("hidden");
    return;
  }
  line.textContent = message;
  line.classList.remove("hidden");
}

function hideEditablePlanCard() {
  activeEditablePlan = null;
  const card = document.getElementById("plan-editor-card");
  if (card) card.classList.add("hidden");
  setPlanStatusLine("");
  if (typeof syncBarExpandState === "function") syncBarExpandState();
}

async function submitPlanStepsOrder(planId, orderedIds) {
  try {
    const res = await fetch(`/api/plans/${encodeURIComponent(planId)}/steps`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ordered_step_ids: orderedIds }),
    });
    const payload = await res.json().catch(() => ({}));
    if (!res.ok) {
      setPlanStatusLine(payload.detail || "Could not update plan steps.");
      return;
    }
    renderEditablePlanCard(payload);
  } catch {
    setPlanStatusLine("Could not reach server to update plan.");
  }
}

function renderEditablePlanCard(plan) {
  const card = document.getElementById("plan-editor-card");
  const kindEl = document.getElementById("plan-editor-kind");
  const titleEl = document.getElementById("plan-editor-title");
  const countEl = document.getElementById("plan-editor-count");
  const listEl = document.getElementById("plan-steps-list");
  const confirmBtn = document.getElementById("plan-confirm-btn");
  if (!card || !listEl || !plan || plan.status !== "draft") {
    hideEditablePlanCard();
    return;
  }
  activeEditablePlan = plan;
  const steps = Array.isArray(plan.steps) ? plan.steps : [];
  if (kindEl) kindEl.textContent = plan.kind === "orchestra" ? "Orchestra" : "Take over";
  if (titleEl) titleEl.textContent = String(plan.title || "Review steps");
  if (countEl) countEl.textContent = `${steps.length} ${steps.length === 1 ? "step" : "steps"}`;
  if (confirmBtn) confirmBtn.disabled = steps.length === 0;
  setPlanStatusLine(
    steps.length === 0 ? "All steps removed. Cancel or add steps before starting." : ""
  );

  listEl.replaceChildren();
  steps.forEach((step, idx) => {
    const li = document.createElement("li");
    li.className = "plan-step-row";
    li.dataset.stepId = String(step.step_id || "");

    const main = document.createElement("div");
    main.className = "plan-step-main";

    const num = document.createElement("span");
    num.className = "plan-step-index";
    num.textContent = String(idx + 1);

    const risk = document.createElement("span");
    const tier = String(step.tier || "yellow").toLowerCase();
    risk.className = `plan-step-risk is-${tier === "red" || tier === "green" ? tier : "yellow"}`;
    risk.setAttribute("aria-label", `${tier} risk`);

    const label = document.createElement("span");
    label.className = "plan-step-title";
    label.textContent = String(step.title || "Step");

    main.append(num, risk, label);

    const ctrls = document.createElement("div");
    ctrls.className = "plan-step-controls";

    const upBtn = document.createElement("button");
    upBtn.type = "button";
    upBtn.className = "plan-step-btn";
    upBtn.textContent = "↑";
    upBtn.setAttribute("aria-label", `Move step ${idx + 1} up`);
    upBtn.disabled = idx === 0;
    upBtn.addEventListener("click", () => {
      const ids = steps.map((s) => s.step_id);
      if (idx <= 0) return;
      const tmp = ids[idx - 1];
      ids[idx - 1] = ids[idx];
      ids[idx] = tmp;
      submitPlanStepsOrder(plan.plan_id, ids);
    });

    const downBtn = document.createElement("button");
    downBtn.type = "button";
    downBtn.className = "plan-step-btn";
    downBtn.textContent = "↓";
    downBtn.setAttribute("aria-label", `Move step ${idx + 1} down`);
    downBtn.disabled = idx === steps.length - 1;
    downBtn.addEventListener("click", () => {
      const ids = steps.map((s) => s.step_id);
      if (idx >= ids.length - 1) return;
      const tmp = ids[idx + 1];
      ids[idx + 1] = ids[idx];
      ids[idx] = tmp;
      submitPlanStepsOrder(plan.plan_id, ids);
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "plan-step-btn is-remove";
    delBtn.textContent = "×";
    delBtn.setAttribute("aria-label", `Remove step ${idx + 1}`);
    delBtn.addEventListener("click", () => {
      const ids = steps.filter((_, i) => i !== idx).map((s) => s.step_id);
      submitPlanStepsOrder(plan.plan_id, ids);
    });

    ctrls.append(upBtn, downBtn, delBtn);
    li.append(main, ctrls);
    listEl.appendChild(li);
  });

  card.classList.remove("hidden");
  if (typeof syncBarExpandState === "function") syncBarExpandState();
}

async function hydratePendingPlans() {
  try {
    const res = await fetch("/api/plans/pending");
    if (!res.ok) return;
    const data = await res.json().catch(() => ({}));
    const plans = Array.isArray(data.plans) ? data.plans : [];
    if (plans.length > 0) renderEditablePlanCard(plans[plans.length - 1]);
  } catch {
    // Non-fatal offline boot
  }
}

(function initPlanEditorControls() {
  const confirmBtn = document.getElementById("plan-confirm-btn");
  const cancelBtn = document.getElementById("plan-cancel-btn");
  if (confirmBtn) {
    confirmBtn.addEventListener("click", async () => {
      if (!activeEditablePlan) return;
      confirmBtn.disabled = true;
      try {
        const res = await fetch(
          `/api/plans/${encodeURIComponent(activeEditablePlan.plan_id)}/confirm`,
          { method: "POST" }
        );
        const payload = await res.json().catch(() => ({}));
        if (!res.ok) {
          setPlanStatusLine(payload.detail || "Could not start plan.");
          confirmBtn.disabled = false;
          return;
        }
        hideEditablePlanCard();
      } catch {
        setPlanStatusLine("Could not reach server to start plan.");
        confirmBtn.disabled = false;
      }
    });
  }
  if (cancelBtn) {
    cancelBtn.addEventListener("click", async () => {
      if (!activeEditablePlan) {
        hideEditablePlanCard();
        return;
      }
      try {
        await fetch(
          `/api/plans/${encodeURIComponent(activeEditablePlan.plan_id)}/cancel`,
          { method: "POST" }
        );
      } catch {
        // Still dismiss locally
      }
      hideEditablePlanCard();
    });
  }
})();

function showRateLimitBanner(payload) {
  const banner = document.getElementById("rate-limit-banner");
  const textEl = document.getElementById("rate-limit-banner-text");
  if (!banner || !textEl) return;
  if (isDeveloperMode()) {
    const limited = String(payload?.rate_limited_provider || "LLM provider");
    const fallback = String(payload?.fallback_provider || "");
    textEl.textContent = String(
      payload?.message
        || (fallback && fallback !== limited
          ? `${limited} hit its rate limit — switched to backup provider ${fallback}.`
          : `${limited} hit its rate limit. Add a free backup key in Settings.`)
    );
  } else {
    const hasBackup = payload?.fallback_provider && payload.fallback_provider !== payload?.rate_limited_provider;
    textEl.textContent = hasBackup
      ? "Sushi switched to a backup AI so you can keep going."
      : "Sushi is busy right now. Try again shortly or add a backup key in Settings.";
  }
  banner.classList.remove("hidden");
}

function setSafeExternalHref(linkEl, rawUrl) {
  if (!linkEl || !rawUrl) return;
  try {
    const parsed = new URL(String(rawUrl));
    if (parsed.protocol === "https:") {
      linkEl.setAttribute("href", parsed.toString());
    }
  } catch {
    // Ignore malformed URLs
  }
}

function openByokModal() {
  const modal = document.getElementById("byok-setup-modal");
  if (!modal) return;
  modal.classList.remove("hidden");
  hydrateByokProviders({ autoPromptIfEmpty: false });
}

function closeByokModal() {
  const modal = document.getElementById("byok-setup-modal");
  if (!modal) return;
  modal.classList.add("hidden");
  try {
    sessionStorage.setItem("sushi_byok_dismissed", "1");
  } catch {
    // Ignore storage unavailability
  }
}

const BYOK_PROVIDER_LABELS = {
  gemini: "Gemini",
  groq: "Groq",
  openrouter: "OpenRouter",
  nvidia_nim: "NVIDIA NIM",
  openai: "OpenAI",
  anthropic: "Anthropic",
};

function humanizeByokError(rawMessage, statusCode = 0) {
  const low = String(rawMessage || "").toLowerCase();
  if (statusCode === 401 || statusCode === 403 || low.includes("invalid api key") || low.includes("api_key_invalid")) {
    return "Invalid API key — please double-check and try again.";
  }
  if (statusCode === 429 || low.includes("rate-limit") || low.includes("rate limit") || low.includes("quota")) {
    return "Saved (provider temporarily busy — ready when quota resets)";
  }
  if (statusCode === 404 || low.includes("404 page not found") || low.includes("not found")) {
    return "Couldn't reach that model endpoint — try saving without testing or leave the model blank.";
  }
  if (low.includes("readtimeout") || low.includes("connecttimeout") || low.includes("timeout") || low.includes("timed out")) {
    return "Provider took too long to respond — try again or click Save without testing.";
  }
  if (low.includes("connecterror") || low.includes("network") || low.includes("failed to fetch")) {
    return "Couldn't reach the provider right now — check your internet connection.";
  }
  if (rawMessage && !/timeout:|exception|traceback|error:/i.test(rawMessage)) {
    return String(rawMessage);
  }
  return "Invalid API key — please double-check and try again.";
}

async function saveByokKeyWithoutTest(provider, apiKey, inputEl, statusEl) {
  if (!statusEl) return;
  statusEl.classList.remove("hidden");
  if (!apiKey) {
    statusEl.textContent = "Paste an API key first.";
    return;
  }
  const label = BYOK_PROVIDER_LABELS[provider] || provider;
  try {
    const saveRes = await fetch("/api/setup/providers", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider, api_key: apiKey }),
    });
    const saveData = await saveRes.json().catch(() => ({}));
    if (!saveRes.ok) {
      statusEl.textContent = humanizeByokError(saveData.detail || "", saveRes.status);
      return;
    }
    if (inputEl) inputEl.value = "";
    statusEl.textContent = `Key saved for ${label} (not tested yet).`;
    renderByokProvidersSnapshot(saveData);
  } catch {
    statusEl.textContent = "Couldn't save your key right now — please try again.";
  }
}

function renderByokProvidersSnapshot(data) {
  const chainEl = document.getElementById("byok-chain-status");
  const geminiBadge = document.getElementById("byok-gemini-badge");
  const geminiLink = document.getElementById("byok-gemini-portal-link");
  const backupList = document.getElementById("byok-backup-list");
  const providers = Array.isArray(data?.providers) ? data.providers : [];
  if (chainEl) {
    if (data?.any_configured) {
      const fb = Array.isArray(data.fallback) && data.fallback.length > 0
        ? ` · Fallback: ${data.fallback.join(" → ")}`
        : " · No backup key yet";
      chainEl.textContent = `Primary: ${data.primary || "—"}${fb}`;
    } else {
      chainEl.textContent = "No API key configured yet — add a free Gemini key below to get started.";
    }
  }
  const gemini = providers.find((p) => p.provider === "gemini");
  if (gemini) {
    if (geminiBadge) {
      geminiBadge.textContent = gemini.configured
        ? `Configured · ····${gemini.last4} (${gemini.source})`
        : "Not set";
    }
    setSafeExternalHref(geminiLink, gemini.key_portal_url);
  }
  if (!backupList) return;
  backupList.textContent = "";
  for (const spec of providers) {
    if (spec.provider === "gemini") continue;
    const row = document.createElement("div");
    row.className = "byok-provider-row";

    const header = document.createElement("div");
    header.className = "row-between";
    const titleWrap = document.createElement("div");
    const nameEl = document.createElement("strong");
    nameEl.textContent = `${spec.label} `;
    const tierTag = document.createElement("span");
    tierTag.className = "pref-hint";
    tierTag.textContent = spec.tier === "paid_optional" ? "(optional paid)" : "(free tier)";
    titleWrap.append(nameEl, tierTag);
    const badge = document.createElement("span");
    badge.className = "glass-badge";
    badge.textContent = spec.configured
      ? `····${spec.last4} (${spec.source})`
      : "Not set";
    header.append(titleWrap, badge);

    const form = document.createElement("form");
    form.className = "byok-inline-form";
    const inp = document.createElement("input");
    inp.type = "password";
    inp.autocomplete = "off";
    inp.placeholder = `Paste ${spec.label} key`;
    const saveBtn = document.createElement("button");
    saveBtn.type = "submit";
    saveBtn.className = "glass-pill-btn subtle-btn btn-compact";
    saveBtn.textContent = "Test & Save";
    const skipBtn = document.createElement("button");
    skipBtn.type = "button";
    skipBtn.className = "glass-pill-btn subtle-btn btn-compact byok-save-skip-btn";
    skipBtn.textContent = "Save without testing";
    const statusEl = document.createElement("p");
    statusEl.className = "readout-line hidden";
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      testAndSaveByokKey(spec.provider, inp.value.trim(), inp, statusEl);
    });
    skipBtn.addEventListener("click", () => {
      saveByokKeyWithoutTest(spec.provider, inp.value.trim(), inp, statusEl);
    });
    form.append(inp, saveBtn, skipBtn);
    if (spec.configured && spec.source === "keyring") {
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "glass-pill-btn subtle-btn btn-compact";
      delBtn.textContent = "Remove";
      delBtn.addEventListener("click", () => deleteByokKey(spec.provider, statusEl));
      form.appendChild(delBtn);
    }
    row.append(header, form, statusEl);
    backupList.appendChild(row);
  }
}

async function testAndSaveByokKey(provider, apiKey, inputEl, statusEl) {
  if (!statusEl) return;
  statusEl.classList.remove("hidden");
  if (!apiKey) {
    statusEl.textContent = "Paste an API key first.";
    return;
  }
  const label = BYOK_PROVIDER_LABELS[provider] || provider;
  statusEl.textContent = `Checking ${label} key…`;
  try {
    const testRes = await fetch("/api/setup/providers/test", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider, api_key: apiKey }),
    });
    const testData = await testRes.json().catch(() => ({}));
    const isRateLimited = Boolean(
      testRes.status === 429 || testData.rate_limited || testData.error_code === "rate_limited"
    );
    if (!isRateLimited && (!testRes.ok || !testData.ok)) {
      statusEl.textContent = humanizeByokError(
        testData.error || testData.message || testData.detail || "",
        testRes.status
      );
      return;
    }
    const saveRes = await fetch("/api/setup/providers", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider, api_key: apiKey }),
    });
    const saveData = await saveRes.json().catch(() => ({}));
    if (!saveRes.ok) {
      statusEl.textContent = humanizeByokError(saveData.detail || "", saveRes.status);
      return;
    }
    if (inputEl) inputEl.value = "";
    statusEl.textContent = isRateLimited
      ? "Saved (provider temporarily busy — ready when quota resets)"
      : `Key saved! Connected to ${label}`;
    renderByokProvidersSnapshot(saveData);
  } catch {
    statusEl.textContent = "Couldn't reach the provider right now — you can click Save without testing.";
  }
}

async function deleteByokKey(provider, statusEl) {
  try {
    const res = await fetch(`/api/setup/providers/${encodeURIComponent(provider)}`, {
      method: "DELETE",
      credentials: "same-origin",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (statusEl) {
        statusEl.classList.remove("hidden");
        statusEl.textContent = data.detail || "Could not remove key.";
      }
      return;
    }
    renderByokProvidersSnapshot(data);
  } catch {
    if (statusEl) {
      statusEl.classList.remove("hidden");
      statusEl.textContent = "Network error removing key.";
    }
  }
}

async function hydrateByokProviders(options = {}) {
  if (typeof fetch !== "function" || !document.getElementById("byok-setup-modal")) {
    return null;
  }
  try {
    const res = await fetch("/api/setup/providers", { credentials: "same-origin" });
    if (!res.ok) return null;
    const data = await res.json().catch(() => null);
    if (!data) return null;
    renderByokProvidersSnapshot(data);
    if (options.autoPromptIfEmpty && !data.any_configured) {
      let dismissed = false;
      try {
        dismissed = sessionStorage.getItem("sushi_byok_dismissed") === "1";
      } catch {
        dismissed = false;
      }
      if (!dismissed) {
        const modal = document.getElementById("byok-setup-modal");
        if (modal) modal.classList.remove("hidden");
      }
    }
    return data;
  } catch {
    return null;
  }
}

(function initByokSetupUi() {
  const openBtn = document.getElementById("open-byok-setup-btn");
  if (openBtn) openBtn.addEventListener("click", openByokModal);
  const closeBtn = document.getElementById("byok-close-btn");
  if (closeBtn) closeBtn.addEventListener("click", closeByokModal);
  const rlSettingsBtn = document.getElementById("rate-limit-open-settings-btn");
  if (rlSettingsBtn) rlSettingsBtn.addEventListener("click", openByokModal);
  const rlDismissBtn = document.getElementById("rate-limit-dismiss-btn");
  if (rlDismissBtn) {
    rlDismissBtn.addEventListener("click", () => {
      const banner = document.getElementById("rate-limit-banner");
      if (banner) banner.classList.add("hidden");
    });
  }
  const gemForm = document.getElementById("byok-gemini-form");
  if (gemForm) {
    gemForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const inp = document.getElementById("byok-gemini-key-input");
      const statusEl = document.getElementById("byok-gemini-status");
      testAndSaveByokKey("gemini", inp ? inp.value.trim() : "", inp, statusEl);
    });
  }
  const gemSkipBtn = document.getElementById("byok-gemini-save-skip-btn");
  if (gemSkipBtn) {
    gemSkipBtn.addEventListener("click", () => {
      const inp = document.getElementById("byok-gemini-key-input");
      const statusEl = document.getElementById("byok-gemini-status");
      saveByokKeyWithoutTest("gemini", inp ? inp.value.trim() : "", inp, statusEl);
    });
  }
})();

// ── Slice 6.4: Persistent Multi-Chat Sessions ──────────────────────────────
let activeSessionId = (() => {
  try {
    return localStorage.getItem("sushi_active_session_id") || "default";
  } catch {
    return "default";
  }
})();

function setActiveSessionId(sid) {
  activeSessionId = String(sid || "default").trim() || "default";
  try {
    localStorage.setItem("sushi_active_session_id", activeSessionId);
  } catch {
    // Ignore storage unavailability
  }
  const sel = document.getElementById("session-select");
  if (sel && Array.from(sel.options).some((o) => o.value === activeSessionId)) {
    sel.value = activeSessionId;
  }
}

async function hydrateSessions() {
  const sel = document.getElementById("session-select");
  if (!sel || typeof fetch !== "function") return;
  try {
    const res = await fetch("/api/sessions?limit=30", { credentials: "same-origin" });
    if (!res.ok) return;
    const data = await res.json().catch(() => ({}));
    const sessions = Array.isArray(data.sessions) ? data.sessions : [];
    sel.textContent = "";
    const seen = new Set();
    for (const s of sessions) {
      const sid = String(s.id || "");
      if (!sid || seen.has(sid)) continue;
      seen.add(sid);
      const opt = document.createElement("option");
      opt.value = sid;
      const title = String(s.title || sid).slice(0, 40);
      opt.textContent = title;
      sel.appendChild(opt);
    }
    if (!seen.has(activeSessionId)) {
      const curOpt = document.createElement("option");
      curOpt.value = activeSessionId;
      curOpt.textContent = activeSessionId === "default" ? "Main Chat" : "Current Chat";
      sel.insertBefore(curOpt, sel.firstChild);
    }
    sel.value = activeSessionId;
  } catch {
    // Keep existing dropdown option
  }
}

async function loadSessionMessages(sid) {
  if (!chatFeed || typeof fetch !== "function") return;
  const target = String(sid || activeSessionId || "default");
  try {
    const res = await fetch(
      `/api/sessions/${encodeURIComponent(target)}/messages?limit=100`,
      { credentials: "same-origin" }
    );
    if (!res.ok) return;
    const data = await res.json().catch(() => ({}));
    const msgs = Array.isArray(data.messages) ? data.messages : [];
    chatFeed.textContent = "";
    for (const m of msgs) {
      const role = m.role === "user" ? "user" : "assistant";
      appendMessage(role, String(m.content || ""));
    }
    if (msgs.length > 0 && typeof syncBarExpandState === "function") {
      syncBarExpandState();
    }
  } catch {
    // Ignore transient hydration error
  }
}

async function startNewChat() {
  try {
    const res = await fetch("/api/sessions", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: "New Chat" }),
    });
    const data = res.ok ? await res.json().catch(() => null) : null;
    const nextId = data && data.id ? String(data.id) : `chat-${Date.now().toString(36)}`;
    setActiveSessionId(nextId);
  } catch {
    setActiveSessionId(`chat-${Date.now().toString(36)}`);
  }
  if (chatFeed) chatFeed.textContent = "";
  await hydrateSessions();
  if (messageInput && typeof messageInput.focus === "function") {
    messageInput.focus();
  }
}

async function deleteCurrentChat() {
  const victim = activeSessionId;
  if (!victim) return;
  try {
    await fetch(`/api/sessions/${encodeURIComponent(victim)}`, {
      method: "DELETE",
      credentials: "same-origin",
    });
  } catch {
    // Fall through to starting clean chat
  }
  setActiveSessionId("default");
  if (chatFeed) chatFeed.textContent = "";
  await hydrateSessions();
  await loadSessionMessages(activeSessionId);
}

(function initSessionBarUi() {
  const newBtn = document.getElementById("new-chat-btn");
  if (newBtn) newBtn.addEventListener("click", () => startNewChat());
  const delBtn = document.getElementById("delete-chat-btn");
  if (delBtn) delBtn.addEventListener("click", () => deleteCurrentChat());
  const sel = document.getElementById("session-select");
  if (sel) {
    sel.addEventListener("change", async () => {
      setActiveSessionId(sel.value);
      await loadSessionMessages(activeSessionId);
    });
  }
})();

// ── Slice 6.2: Phone Access (Tailscale Private Link + QR) ──────────────────
function renderPhoneAccess(data) {
  const badge = document.getElementById("phone-access-badge");
  const linkInp = document.getElementById("phone-link-input");
  const qrImg = document.getElementById("phone-qr-img");
  const pairCode = document.getElementById("phone-pair-code");
  const statusEl = document.getElementById("phone-access-status");
  if (badge) {
    badge.textContent = data && data.connected ? "Connected" : "Setup Needed";
    badge.classList.toggle("is-online", Boolean(data && data.connected));
  }
  if (linkInp) {
    linkInp.value = String((data && data.phone_url) || "");
  }
  if (pairCode) {
    pairCode.textContent = String((data && data.pairing_code) || "------");
  }
  if (qrImg) {
    const uri = String((data && data.qr_data_uri) || "");
    if (uri.startsWith("data:image/png;base64,")) {
      qrImg.src = uri;
      qrImg.classList.remove("hidden");
    } else {
      qrImg.classList.add("hidden");
    }
  }
  if (statusEl && data && data.note) {
    statusEl.textContent = String(data.note);
    statusEl.classList.remove("hidden");
  }
}

async function hydratePhoneAccess(refresh = false) {
  if (typeof fetch !== "function" || !document.getElementById("phone-access-settings")) {
    return;
  }
  try {
    const url = refresh ? "/api/setup/phone-access?refresh=true" : "/api/setup/phone-access";
    const res = await fetch(url, { credentials: "same-origin" });
    if (!res.ok) return;
    const data = await res.json().catch(() => null);
    if (data) renderPhoneAccess(data);
  } catch {
    // Ignore transient network error
  }
}

(function initPhoneAccessUi() {
  const copyBtn = document.getElementById("phone-link-copy-btn");
  const linkInp = document.getElementById("phone-link-input");
  const statusEl = document.getElementById("phone-access-status");
  if (copyBtn && linkInp) {
    copyBtn.addEventListener("click", async () => {
      try {
        if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
          await navigator.clipboard.writeText(linkInp.value);
        } else {
          linkInp.select();
          document.execCommand("copy");
        }
        if (statusEl) {
          statusEl.textContent = "Copied your personal phone link!";
          statusEl.classList.remove("hidden");
        }
      } catch {
        if (statusEl) {
          statusEl.textContent = "Select the link above and press Ctrl+C.";
          statusEl.classList.remove("hidden");
        }
      }
    });
  }
  const refreshBtn = document.getElementById("phone-qr-refresh-btn");
  if (refreshBtn) {
    refreshBtn.addEventListener("click", () => hydratePhoneAccess(true));
  }
  const enableBtn = document.getElementById("phone-enable-serve-btn");
  if (enableBtn) {
    enableBtn.addEventListener("click", async () => {
      enableBtn.disabled = true;
      if (statusEl) {
        statusEl.textContent = "Enabling private Tailscale phone link…";
        statusEl.classList.remove("hidden");
      }
      try {
        const res = await fetch("/api/setup/phone-access/enable-serve", {
          method: "POST",
          credentials: "same-origin",
        });
        const data = await res.json().catch(() => ({}));
        if (statusEl) {
          statusEl.textContent = String(
            data.message || data.detail || (res.ok ? "Private phone link is ready!" : "Couldn't enable Tailscale Serve yet.")
          );
          statusEl.classList.remove("hidden");
        }
        if (res.ok) renderPhoneAccess(data);
      } catch {
        if (statusEl) {
          statusEl.textContent = "Couldn't reach Sushi right now — please try again.";
          statusEl.classList.remove("hidden");
        }
      } finally {
        enableBtn.disabled = false;
      }
    });
  }
})();

// ── Slice 6.5: Tips & Speed Controls ───────────────────────────────────────
async function hydrateTipsAndSpeed() {
  const respSel = document.getElementById("response-speed-select");
  const curSel = document.getElementById("tips-cursor-speed-select");
  const custInp = document.getElementById("custom-instructions-input");
  if ((!respSel && !curSel && !custInp) || typeof fetch !== "function") return;
  try {
    const res = await fetch("/api/settings/tips-and-speed", { credentials: "same-origin" });
    if (!res.ok) return;
    const data = await res.json().catch(() => ({}));
    if (respSel && data.response_speed) respSel.value = String(data.response_speed);
    if (curSel && data.action_speed) curSel.value = String(data.action_speed);
    const mainActionSel = document.getElementById("action-speed-select");
    if (mainActionSel && data.action_speed) mainActionSel.value = String(data.action_speed);
    if (custInp && typeof data.custom_instructions === "string") {
      custInp.value = data.custom_instructions;
    }
  } catch {
    // Ignore transient hydration error
  }
}

(function initTipsAndSpeedUi() {
  const respSel = document.getElementById("response-speed-select");
  const curSel = document.getElementById("tips-cursor-speed-select");
  const custInp = document.getElementById("custom-instructions-input");
  const saveBtn = document.getElementById("tips-speed-save-btn");
  const statusEl = document.getElementById("tips-speed-status");
  if (!respSel && !curSel && !custInp && !saveBtn) return;

  const saveAll = async () => {
    const payload = {};
    if (respSel) payload.response_speed = respSel.value;
    if (curSel) payload.action_speed = curSel.value;
    if (custInp) payload.custom_instructions = custInp.value;
    try {
      const res = await fetch("/api/settings/tips-and-speed", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        if (statusEl) {
          statusEl.textContent = "Couldn't save preferences.";
          statusEl.classList.remove("hidden");
        }
        return;
      }
      const data = await res.json().catch(() => ({}));
      const mainActionSel = document.getElementById("action-speed-select");
      if (mainActionSel && data.action_speed) {
        mainActionSel.value = String(data.action_speed);
      }
      if (statusEl) {
        statusEl.textContent = "Preferences saved.";
        statusEl.classList.remove("hidden");
      }
    } catch {
      if (statusEl) {
        statusEl.textContent = "Network error saving preferences.";
        statusEl.classList.remove("hidden");
      }
    }
  };

  if (respSel) respSel.addEventListener("change", saveAll);
  if (curSel) curSel.addEventListener("change", saveAll);
  if (saveBtn) saveBtn.addEventListener("click", saveAll);
})();

(async function boot() {
  try {
    const res = await fetch("/api/auth/me");
    if (!res.ok) {
      showLogin();
      return;
    }
    const authData = await res.json().catch(() => ({}));
    if (authData && authData.authenticated === false) {
      showLogin();
      return;
    }
    const params =
      typeof window !== "undefined" && window.location
        ? new URLSearchParams(window.location.search)
        : null;
    const openByok = Boolean(params && params.get("byok") === "1");
    const forceSetup = Boolean(params && params.get("setup") === "1");
    if (openByok) {
      showApp();
      if (typeof openByokModal === "function") {
        openByokModal();
      }
      return;
    }
    if (((authData && authData.setup_complete === false) || forceSetup) && setupView) {
      const setupRes = await fetch("/api/setup/state");
      const setupState = setupRes.ok ? await setupRes.json().catch(() => ({})) : {};
      showSetup(setupState);
      return;
    }
    showApp();
  } catch {
    showLogin();
  }
})();
