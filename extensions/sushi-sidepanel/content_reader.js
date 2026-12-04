/* ISOLATED-world DOM scrubber — runs strictly on explicit user gesture via scripting.executeScript */
(() => {
  "use strict";

  const MAX_CHARS = 16384;
  const SENSITIVE_AUTOCOMPLETE = new Set([
    "cc-number",
    "cc-exp",
    "cc-exp-month",
    "cc-exp-year",
    "cc-csc",
    "cc-name",
    "current-password",
    "new-password",
    "one-time-code",
  ]);

  let hasSensitiveForm = false;
  try {
    const inputs = document.querySelectorAll("input, textarea, iframe");
    for (const el of inputs) {
      const elTag = el.tagName ? el.tagName.toUpperCase() : "";
      if (elTag === "IFRAME") {
        const src = String(el.getAttribute("src") || "").trim();
        if (src && !src.startsWith("about:")) {
          try {
            const frameOrigin = new URL(src, window.location.href).origin;
            if (frameOrigin !== window.location.origin) {
              hasSensitiveForm = true;
              break;
            }
          } catch {
            hasSensitiveForm = true;
            break;
          }
        }
        continue;
      }
      const type = String(el.getAttribute("type") || "").toLowerCase();
      const ac = String(el.getAttribute("autocomplete") || "").toLowerCase();
      const hint = (
        String(el.getAttribute("name") || "") +
        " " +
        String(el.getAttribute("id") || "") +
        " " +
        String(el.getAttribute("placeholder") || "")
      ).toLowerCase();
      if (
        type === "password" ||
        SENSITIVE_AUTOCOMPLETE.has(ac) ||
        /\b(?:password|passcode|cardnumber|cvv|cvc|iban|routing)\b/.test(hint)
      ) {
        hasSensitiveForm = true;
        break;
      }
    }
  } catch {
    hasSensitiveForm = false;
  }

  function isHiddenNode(el) {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) {
      return false;
    }
    const tag = el.tagName ? el.tagName.toUpperCase() : "";
    if (
      tag === "SCRIPT" ||
      tag === "STYLE" ||
      tag === "NOSCRIPT" ||
      tag === "TEMPLATE" ||
      tag === "IFRAME" ||
      tag === "OBJECT" ||
      tag === "EMBED"
    ) {
      return true;
    }
    if (el.hasAttribute("hidden") || el.getAttribute("aria-hidden") === "true") {
      return true;
    }
    if (tag === "INPUT") {
      const inputType = String(el.getAttribute("type") || "").toLowerCase();
      const ac = String(el.getAttribute("autocomplete") || "").toLowerCase();
      if (inputType === "password" || inputType === "hidden" || SENSITIVE_AUTOCOMPLETE.has(ac)) {
        return true;
      }
    }
    try {
      const style = window.getComputedStyle(el);
      const fontSizePx = parseFloat(style.fontSize || "12");
      const clipVal = String(style.clipPath || style.clip || "").toLowerCase();
      if (
        style.display === "none" ||
        style.visibility === "hidden" ||
        parseFloat(style.opacity || "1") === 0 ||
        (!Number.isNaN(fontSizePx) && fontSizePx <= 1) ||
        clipVal.includes("inset(100%") ||
        clipVal.includes("inset(50%") ||
        clipVal.includes("rect(0")
      ) {
        return true;
      }
      const rect = el.getBoundingClientRect();
      if (rect && (rect.width <= 1 || rect.height <= 1) && tag !== "BR") {
        return true;
      }
      if (rect && (rect.right <= -2 || rect.bottom <= -2 || rect.left >= (window.innerWidth || 4096) + 2000)) {
        return true;
      }
    } catch {
      return false;
    }
    return false;
  }

  const chunks = [];
  let charCount = 0;

  try {
    const sel = window.getSelection ? String(window.getSelection() || "").trim() : "";
    if (sel) {
      const selLine = "[Selection] " + sel.slice(0, 2048);
      chunks.push(selLine);
      charCount += selLine.length + 1;
    }
  } catch {
    // ignore selection errors
  }

  const root = document.body || document.documentElement;
  if (root) {
    const walker = document.createTreeWalker(
      root,
      NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT,
      {
        acceptNode(node) {
          if (node.nodeType === Node.ELEMENT_NODE) {
            return isHiddenNode(node) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_SKIP;
          }
          if (node.nodeType === Node.TEXT_NODE) {
            const txt = (node.nodeValue || "").replace(/\s+/g, " ").trim();
            return txt ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
          }
          return NodeFilter.FILTER_REJECT;
        },
      }
    );

    let cur = walker.nextNode();
    while (cur && charCount < MAX_CHARS) {
      const text = (cur.nodeValue || "").replace(/\s+/g, " ").trim();
      if (text) {
        const remaining = MAX_CHARS - charCount;
        const slice = text.slice(0, remaining);
        chunks.push(slice);
        charCount += slice.length + 1;
      }
      cur = walker.nextNode();
    }
  }

  const combined = chunks.join("\n");
  const truncated = combined.length >= MAX_CHARS;

  return {
    origin: window.location ? String(window.location.origin || "") : "",
    url: window.location ? String(window.location.href || "") : "",
    title: String(document.title || ""),
    text_excerpt: combined.slice(0, MAX_CHARS),
    truncated: truncated,
    has_sensitive_form: hasSensitiveForm,
  };
})();
