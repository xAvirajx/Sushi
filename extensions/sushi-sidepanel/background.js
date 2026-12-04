/* Sushi MV3 Service Worker — Edge #142 resilient sidePanel + user-gesture tab reader */
"use strict";

function configureSidePanelBehavior() {
  if (chrome.sidePanel && typeof chrome.sidePanel.setPanelBehavior === "function") {
    chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});
  }
}

chrome.runtime.onInstalled.addListener(() => {
  configureSidePanelBehavior();
});

chrome.runtime.onStartup.addListener(() => {
  configureSidePanelBehavior();
});

configureSidePanelBehavior();

function notifyTabContextChange(tabId, url) {
  let origin = "";
  try {
    if (url) {
      origin = new URL(url).origin;
    }
  } catch {
    origin = "";
  }
  chrome.runtime
    .sendMessage({
      type: "TAB_CONTEXT_CHANGED",
      tabId: tabId,
      url: url || "",
      origin: origin,
    })
    .catch(() => {});
}

chrome.tabs.onActivated.addListener(async (activeInfo) => {
  try {
    const tab = await chrome.tabs.get(activeInfo.tabId);
    notifyTabContextChange(activeInfo.tabId, tab && tab.url ? tab.url : "");
  } catch {
    notifyTabContextChange(activeInfo.tabId, "");
  }
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (changeInfo.url || changeInfo.status === "complete") {
    notifyTabContextChange(tabId, (changeInfo.url || (tab && tab.url)) || "");
  }
});

function isAllowedBackendOrigin(rawUrl) {
  try {
    const parsed = new URL(rawUrl);
    if (
      (parsed.protocol === "http:" || parsed.protocol === "ws:") &&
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

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (!message || typeof message !== "object") {
    return false;
  }

  if (message.type === "VALIDATE_BACKEND_URL") {
    sendResponse({ ok: isAllowedBackendOrigin(String(message.url || "")) });
    return false;
  }

  if (message.type === "READ_ACTIVE_TAB") {
    (async () => {
      try {
        const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
        const activeTab = tabs && tabs[0];
        if (!activeTab || typeof activeTab.id !== "number") {
          sendResponse({ ok: false, error: "No active tab found." });
          return;
        }
        const tabUrl = String(activeTab.url || "");
        if (!tabUrl.startsWith("http://") && !tabUrl.startsWith("https://")) {
          sendResponse({
            ok: false,
            error: "Cannot read restricted browser page (" + tabUrl.split(":")[0] + ").",
          });
          return;
        }
        if (isAllowedBackendOrigin(tabUrl)) {
          sendResponse({
            ok: false,
            error: "Cannot script Sushi PWA control plane tab.",
          });
          return;
        }
        const results = await chrome.scripting.executeScript({
          target: { tabId: activeTab.id },
          files: ["content_reader.js"],
          world: "ISOLATED",
        });
        const payload = results && results[0] ? results[0].result : null;
        if (!payload) {
          sendResponse({ ok: false, error: "Active tab returned empty context." });
          return;
        }
        payload.tab_id = activeTab.id;
        sendResponse({ ok: true, payload: payload });
      } catch (err) {
        sendResponse({
          ok: false,
          error: err && err.message ? String(err.message) : "Failed to read active tab.",
        });
      }
    })();
    return true;
  }

  return false;
});
