"""Plain-English consumer humanizer shared by modal, PWA card, pill, and voice."""

from __future__ import annotations

import ntpath
import posixpath
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

_CONTACT_INFO_PREFIX_RE = re.compile(r"^\s*contact\s+info\s+", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")
_RAW_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


def _clean_text(value: Any, *, max_len: int = 180) -> str:
    text = _WHITESPACE_RE.sub(" ", str(value or "")).strip()
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip() + "…"


def clean_contact_name(raw: Any) -> str:
    """Strip UIA accessibility prefixes like 'Contact info ' from chat contact names."""
    text = _clean_text(raw, max_len=80)
    return _CONTACT_INFO_PREFIX_RE.sub("", text).strip()


def _format_recipients(args: Mapping[str, Any]) -> str:
    raw = args.get("recipients")
    if isinstance(raw, str):
        items = [clean_contact_name(part) for part in raw.split(",")]
    elif isinstance(raw, (list, tuple)):
        items = [clean_contact_name(part) for part in raw]
    else:
        single = args.get("recipient") or args.get("to") or ""
        items = [clean_contact_name(single)] if single else []
    cleaned = [item for item in items if item]
    return ", ".join(cleaned)


def _split_file_and_location(raw_path: Any) -> tuple[str, str]:
    path_str = _clean_text(raw_path, max_len=240)
    if not path_str:
        return ("", "")
    if "\\" in path_str:
        folder, name = ntpath.split(path_str)
    else:
        folder, name = posixpath.split(path_str)
    return (name or path_str, folder or "workspace")


def _pretty_tool_title(tool_name: str) -> str:
    raw = str(tool_name or "").replace("_", " ").replace("-", " ")
    clean = _WHITESPACE_RE.sub(" ", raw).strip()
    if not clean:
        return "Confirm action?"
    if clean.lower() in {"action", "unknown"}:
        return "Confirm action?"
    titled = clean[0].upper() + clean[1:].lower()
    return titled if titled.endswith("?") else f"Allow {titled.lower()}?"


def _host_label(url: str) -> str:
    try:
        host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""
    if not host:
        return ""
    known = {
        "youtube.com": "YouTube",
        "youtu.be": "YouTube",
        "m.youtube.com": "YouTube",
        "github.com": "GitHub",
        "mail.google.com": "Gmail",
        "web.whatsapp.com": "WhatsApp",
        "open.spotify.com": "Spotify",
        "render.com": "Render",
        "google.com": "Google",
    }
    if host in known:
        return known[host]
    base = host.split(".")[0]
    return base.capitalize() if base else host


def format_remaining_ttl(seconds: float) -> str:
    """Format remaining seconds cleanly (e.g., '1m 50s' or '45s')."""
    total = max(0, int(round(float(seconds))))
    mins, secs = divmod(total, 60)
    if mins > 0:
        return f"{mins}m {secs}s" if secs else f"{mins}m"
    return f"{secs}s"


@dataclass(frozen=True, slots=True)
class HumanActionField:
    """Single clean consumer-facing key/value line inside a confirmation prompt."""

    label: str
    value: str

    def to_dict(self) -> dict[str, str]:
        return {"label": self.label, "value": self.value}


@dataclass(frozen=True, slots=True)
class HumanActionSummary:
    """Plain-English confirmation model shared across native modal, PWA, pill, and voice."""

    title: str
    summary: str
    fields: tuple[HumanActionField, ...]
    primary_label: str
    cancel_label: str = "Cancel"
    voice_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "summary": self.summary,
            "fields": [f.to_dict() for f in self.fields],
            "primary_label": self.primary_label,
            "cancel_label": self.cancel_label,
            "voice_text": self.voice_text or self.summary,
        }


def _extract_args(args: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if not isinstance(args, Mapping):
        return {}
    nested = args.get("args")
    if isinstance(nested, Mapping) and len(args) <= 3:
        return nested
    return args


def humanize_action(
    tool_name: str,
    args: Mapping[str, Any] | None = None,
    *,
    fallback_summary: str = "",
) -> HumanActionSummary:
    """Convert a raw tool call and args into plain consumer English."""
    raw_tool = str(tool_name or "").strip().lower()
    data = _extract_args(args)

    if raw_tool in {"whatsapp_desktop_send", "whatsapp_send"}:
        to_val = _format_recipients(data) or "selected contact"
        msg_raw = data.get("message_preview") or data.get("message") or data.get("text") or ""
        msg_val = _clean_text(msg_raw, max_len=200)
        fields = [HumanActionField("To", to_val)]
        if msg_val:
            fields.append(HumanActionField("Message", f'"{msg_val}"'))
        summary = f"To {to_val}: \"{msg_val}\"" if msg_val else f"Send message to {to_val}"
        return HumanActionSummary(
            title="Send WhatsApp message?",
            summary=summary,
            fields=tuple(fields),
            primary_label="Send",
            cancel_label="Cancel",
            voice_text=f"Send a WhatsApp message to {to_val}?",
        )

    if raw_tool == "delete_file":
        filename, folder = _split_file_and_location(
            data.get("path") or data.get("file") or data.get("target") or ""
        )
        raw_desc = _clean_text(data.get("summary") or fallback_summary, max_len=180)
        if not filename and raw_desc:
            fields = [HumanActionField("File", raw_desc)]
            return HumanActionSummary(
                title="Delete file?",
                summary=raw_desc,
                fields=tuple(fields),
                primary_label="Delete",
                cancel_label="Cancel",
                voice_text=f"Confirm: {raw_desc}?",
            )
        fields = []
        if filename:
            fields.append(HumanActionField("File", filename))
        if folder:
            fields.append(HumanActionField("Location", folder))
        summary = (
            f"Delete {filename} from {folder}"
            if filename and folder
            else (f"Delete {filename}" if filename else "Delete the selected file")
        )
        return HumanActionSummary(
            title="Delete file?",
            summary=summary,
            fields=tuple(fields) or (HumanActionField("Target", "Selected file"),),
            primary_label="Delete",
            cancel_label="Cancel",
            voice_text=f"Delete {filename or 'this file'}?",
        )

    if raw_tool in {"run_shell", "shell", "powershell", "cmd"}:
        command = _clean_text(data.get("command") or data.get("cmd") or "", max_len=220)
        engine_raw = str(data.get("engine") or "").strip().lower()
        engine_map = {"powershell": "PowerShell", "pwsh": "PowerShell", "cmd": "Command Prompt"}
        fields = []
        if command:
            fields.append(HumanActionField("Command", command))
        if engine_raw in engine_map:
            fields.append(HumanActionField("Using", engine_map[engine_raw]))
        summary = command or "Run a system command on this PC"
        return HumanActionSummary(
            title="Run system command?",
            summary=summary,
            fields=tuple(fields) or (HumanActionField("Command", "System command"),),
            primary_label="Run",
            cancel_label="Cancel",
            voice_text="Run a system command on your computer?",
        )

    if raw_tool in {"gmail_send", "send_email", "email_send"}:
        to_val = _clean_text(data.get("to") or data.get("recipient") or "", max_len=120)
        subject_val = _clean_text(data.get("subject") or "", max_len=120)
        body_val = _clean_text(
            data.get("body") or data.get("message") or data.get("preview") or "",
            max_len=180,
        )
        fields = []
        if to_val:
            fields.append(HumanActionField("To", to_val))
        if subject_val:
            fields.append(HumanActionField("Subject", subject_val))
        if body_val:
            fields.append(HumanActionField("Message", f'"{body_val}"'))
        summary = (
            f"Email {to_val}: {subject_val}"
            if to_val and subject_val
            else (f"Email {to_val}" if to_val else "Send an email")
        )
        return HumanActionSummary(
            title="Send email?",
            summary=summary,
            fields=tuple(fields) or (HumanActionField("Action", "Send email"),),
            primary_label="Send",
            cancel_label="Cancel",
            voice_text=f"Send an email to {to_val or 'the recipient'}?",
        )

    if raw_tool == "github_action":
        sub = str(data.get("action") or "push").strip().lower()
        repo = _clean_text(data.get("repo") or "", max_len=120)
        branch = _clean_text(data.get("branch") or "", max_len=80)
        pr_title = _clean_text(data.get("title") or "", max_len=120)
        is_merge = "merge" in sub
        title = "Merge pull request?" if is_merge else "Publish changes?"
        primary = "Merge" if is_merge else "Publish"
        fields = []
        if repo:
            fields.append(HumanActionField("Repository", repo))
        if branch:
            fields.append(HumanActionField("Branch", branch))
        if pr_title:
            fields.append(HumanActionField("Title", pr_title))
        if not fields:
            fields.append(HumanActionField("Action", sub.replace("_", " ").capitalize()))
        summary = (
            f"{primary} changes to {repo}"
            if repo
            else f"{primary} repository changes"
        )
        return HumanActionSummary(
            title=title,
            summary=summary,
            fields=tuple(fields),
            primary_label=primary,
            cancel_label="Cancel",
            voice_text=f"{summary}?",
        )

    if raw_tool == "render_deploy":
        service = _clean_text(
            data.get("service_name") or data.get("service_id") or data.get("repo_url") or "",
            max_len=120,
        )
        branch = _clean_text(data.get("branch") or "", max_len=80)
        fields = []
        if service:
            fields.append(HumanActionField("Service", service))
        if branch:
            fields.append(HumanActionField("Branch", branch))
        if not fields:
            fields.append(HumanActionField("Service", "Your Render app"))
        summary = f"Deploy {service} live" if service else "Deploy your app live"
        return HumanActionSummary(
            title="Deploy app live?",
            summary=summary,
            fields=tuple(fields),
            primary_label="Deploy",
            cancel_label="Cancel",
            voice_text=f"{summary}?",
        )

    # Generic consumer-friendly fallback: clean title case + scalar key/value rows (never raw JSON)
    skip_keys = {"session_id", "nonce", "request_id", "tier_level", "dry_run_draft", "expires_at"}
    fields = []
    for key, val in data.items():
        if key in skip_keys or val is None:
            continue
        if isinstance(val, (dict, list, tuple)):
            if isinstance(val, (list, tuple)) and val and all(
                isinstance(x, (str, int, float)) for x in val
            ):
                rendered = _clean_text(", ".join(str(x) for x in val), max_len=140)
            else:
                continue
        else:
            rendered = _clean_text(val, max_len=140)
        if not rendered or rendered.lower() == "none" or _RAW_JSON_RE.search(rendered):
            continue
        lbl = key.replace("_", " ").strip().capitalize()
        fields.append(HumanActionField(lbl, rendered))
        if len(fields) >= 3:
            break

    clean_fb = _clean_text(fallback_summary, max_len=180)
    if clean_fb and ("{" in clean_fb or "Tier " in clean_fb or raw_tool and raw_tool in clean_fb):
        clean_fb = ""
    if not fields and clean_fb:
        fields.append(HumanActionField("Action", clean_fb))
    summary = clean_fb or (
        f"{fields[0].label}: {fields[0].value}" if fields else "Please confirm to continue."
    )
    return HumanActionSummary(
        title=_pretty_tool_title(raw_tool),
        summary=summary,
        fields=tuple(fields),
        primary_label="Allow",
        cancel_label="Cancel",
        voice_text=summary,
    )


def humanize_tool_status(
    tool_name: str,
    args: Mapping[str, Any] | None = None,
) -> str:
    """Return a short, friendly status phrase while Sushi runs a tool."""
    raw = str(tool_name or "").strip().lower()
    data = args if isinstance(args, Mapping) else {}

    if raw == "browser_open_url":
        host = _host_label(str(data.get("url") or ""))
        return f"Opening {host}…" if host else "Opening web page…"
    if raw in {"youtube_search", "youtube_get_transcript"}:
        return "Reading video summary…"
    if raw == "browser_close_tab":
        return "Closing temporary tab…"
    if raw == "browser_click":
        target = _clean_text(data.get("text") or data.get("label") or "", max_len=36)
        return f"Clicking {target}…" if target else "Clicking on the page…"
    if raw == "browser_type":
        return "Typing in the browser…"
    if raw in {"browser_dom_snapshot", "browser_get_page_info", "browser_screenshot"}:
        return "Reading the web page…"
    if raw in {"browser_list_tabs"}:
        return "Checking open tabs…"
    if raw == "whatsapp_desktop_send":
        to_val = _format_recipients(data)
        return f"Opening WhatsApp for {to_val}…" if to_val else "Opening WhatsApp…"
    if raw in {"desktop_observe", "get_desktop_state"}:
        return "Looking at your screen…"
    if raw == "launch_app":
        app = _clean_text(data.get("app") or "", max_len=28).capitalize()
        return f"Opening {app}…" if app else "Opening app…"
    if raw == "focus_window":
        win = _clean_text(data.get("title") or "", max_len=28)
        return f"Switching to {win}…" if win else "Switching windows…"
    if raw in {"click", "double_click", "right_click", "invoke"}:
        lbl = _clean_text(data.get("label") or "", max_len=28)
        return f"Clicking {lbl}…" if lbl else "Clicking button…"
    if raw in {"type", "type_text", "paste_text", "set_value"}:
        return "Typing for you…"
    if raw == "delete_file":
        name, _ = _split_file_and_location(data.get("path") or "")
        return f"Preparing to delete {name}…" if name else "Preparing file change…"
    if raw == "run_shell":
        return "Preparing command…"
    if raw == "wispr_summarize":
        return "Summarizing your note…"
    if raw in {"set_volume", "mute", "unmute", "get_volume"}:
        return "Adjusting sound…"
    if raw == "set_ui_theme":
        return "Updating your theme…"
    if raw == "wait":
        return "Waiting a moment…"
    if raw == "memory_save":
        return "Saving to memory…"
    return "Working on it…"


def humanize_error(raw_error: str) -> str:
    """Translate technical error codes into calm, helpful everyday English."""
    text = str(raw_error or "").strip()
    low = text.lower()
    if any(tok in low for tok in ("429", "itpm", "rate limit", "quota", "too many requests")):
        return "Sushi is busy right now. Try again in a moment or add a backup AI key in Settings."
    if "backgroundunsupported" in low or "patternunsupported" in low:
        return "That app needs Active Control to click there. Switch modes to let Sushi help."
    if "routerexhausted" in low or "all providers failed" in low:
        return "Couldn't reach an AI service right now. Check your internet or AI key in Settings."
    if "tool_budget_exceeded" in low:
        return (
            "I paused after doing many steps so I don't go too far. "
            "Ask me to continue if needed."
        )
    if "approval_timeout" in low or "expired" in low:
        return "That confirmation timed out, so nothing was changed."
    if "approval_denied" in low or "denied" in low:
        return "Cancelled — nothing was changed."
    if "user_control" in low or "takeover" in low:
        return "Paused — you have control."
    if "cdp" in low and ("unreachable" in low or "refused" in low):
        return "Couldn't connect to Chrome right now. Open Chrome and try again."
    if not text:
        return "Something went wrong. Please try again."
    # Strip raw stack-like prefixes if present
    cleaned = re.sub(r"^[A-Z][A-Z0-9_]{3,}:\s*", "", text).strip()
    return _clean_text(cleaned, max_len=180)


__all__ = [
    "HumanActionField",
    "HumanActionSummary",
    "clean_contact_name",
    "format_remaining_ttl",
    "humanize_action",
    "humanize_error",
    "humanize_tool_status",
]
