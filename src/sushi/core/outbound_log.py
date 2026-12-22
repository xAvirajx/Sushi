"""Bounded ring-buffer log of outbound model calls and masked visual thumbnails."""

from __future__ import annotations

import base64
import io
import threading
from collections import Counter, deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sushi.core.config import is_immutable_exclude_app, normalize_app_process_name
from sushi.core.redaction import redact_secrets

_PROVIDER_DISPLAY_NAMES: dict[str, str] = {
    "gemini": "Gemini",
    "groq": "Groq",
    "openrouter": "OpenRouter",
    "nvidia_nim": "NVIDIA NIM",
    "nvidia": "NVIDIA NIM",
    "cloudflare": "Cloudflare",
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "ollama": "Local (Ollama)",
    "lm_studio": "Local (LM Studio)",
    "local": "Local",
    "own_server": "Own Server",
    "demo": "Local Demo",
}

_LOCAL_PROVIDERS: frozenset[str] = frozenset({"ollama", "lm_studio", "local", "demo"})
_FIRST_PARTY_PROVIDERS: frozenset[str] = frozenset(
    {"gemini", "groq", "openrouter", "nvidia_nim", "nvidia", "cloudflare", "openai", "anthropic"}
)

DEFAULT_MAX_OUTBOUND_ENTRIES = 50
_THUMB_MAX_W = 240
_THUMB_MAX_H = 135


def _downscale_thumbnail_data_url(
    image_bytes: bytes | None,
    image_format: str = "png",
) -> str | None:
    """Create a small base64 data URL thumbnail of the exact masked outbound frame."""
    if not image_bytes:
        return None
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as img:
            rgb = img.convert("RGB")
            rgb.thumbnail((_THUMB_MAX_W, _THUMB_MAX_H), Image.Resampling.BILINEAR)
            buf = io.BytesIO()
            fmt = image_format.strip().lower()
            if fmt in {"jpeg", "jpg"}:
                rgb.save(buf, format="JPEG", quality=70)
                mime = "image/jpeg"
            else:
                rgb.save(buf, format="PNG")
                mime = "image/png"
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            return f"data:{mime};base64,{b64}"
    except Exception:
        return None


@dataclass(frozen=True, slots=True)
class OutboundLogEntry:
    """Immutable audit record for a single outbound model invocation."""

    seq: int
    timestamp: str
    provider: str
    model: str
    role: str
    execution_mode: str
    private_mode: bool
    private_app_hwnd: int | None
    masked_apps: tuple[str, ...]
    uia_control_count: int
    redacted_password_count: int
    prompt_summary: str
    thumbnail_data_url: str | None = None
    source_app: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize entry for `GET /api/outbound-log` JSON response."""
        return {
            "seq": self.seq,
            "timestamp": self.timestamp,
            "provider": self.provider,
            "model": self.model,
            "role": self.role,
            "execution_mode": self.execution_mode,
            "private_mode": self.private_mode,
            "private_app_hwnd": self.private_app_hwnd,
            "masked_apps": list(self.masked_apps),
            "uia_control_count": self.uia_control_count,
            "redacted_password_count": self.redacted_password_count,
            "prompt_summary": self.prompt_summary,
            "thumbnail_data_url": self.thumbnail_data_url,
            "source_app": self.source_app,
        }


class OutboundPayloadLog:
    """Thread-safe bounded ring buffer keeping the last `50` outbound model calls."""

    def __init__(
        self,
        *,
        max_entries: int = DEFAULT_MAX_OUTBOUND_ENTRIES,
        secrets: Sequence[str] = (),
    ) -> None:
        self._max_entries = max(1, int(max_entries))
        self._entries: deque[OutboundLogEntry] = deque(maxlen=self._max_entries)
        self._secrets = tuple(s for s in secrets if s)
        self._seq = 0
        self._lock = threading.Lock()

    @property
    def max_entries(self) -> int:
        """Maximum retained entries in the ring buffer."""
        return self._max_entries

    def record(
        self,
        *,
        provider: str,
        model: str,
        role: str,
        execution_mode: str,
        private_mode: bool = False,
        private_app_hwnd: int | None = None,
        masked_apps: Sequence[str] = (),
        uia_control_count: int = 0,
        redacted_password_count: int = 0,
        prompt_summary: str = "",
        image_bytes: bytes | None = None,
        image_format: str = "png",
        source_app: str = "",
    ) -> dict[str, Any]:
        """Record an outbound model call with redacted summary and downscaled masked thumbnail."""
        clean_summary = redact_secrets(
            " ".join(str(prompt_summary or "").split())[:280],
            extra_secrets=self._secrets,
        )
        thumb = _downscale_thumbnail_data_url(image_bytes, image_format=image_format)
        clean_masked = tuple(str(m).strip() for m in masked_apps if str(m).strip())
        clean_source = normalize_app_process_name(source_app) if source_app else ""
        with self._lock:
            self._seq += 1
            entry = OutboundLogEntry(
                seq=self._seq,
                timestamp=datetime.now(UTC).isoformat(),
                provider=str(provider or "").strip(),
                model=str(model or "").strip(),
                role=str(role or "planner").strip(),
                execution_mode=str(execution_mode or "background").strip(),
                private_mode=bool(private_mode),
                private_app_hwnd=int(private_app_hwnd) if private_app_hwnd else None,
                masked_apps=clean_masked,
                uia_control_count=max(0, int(uia_control_count)),
                redacted_password_count=max(0, int(redacted_password_count)),
                prompt_summary=clean_summary,
                thumbnail_data_url=thumb,
                source_app=clean_source,
            )
            self._entries.appendleft(entry)
            return entry.to_dict()

    def list_entries(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        """Return newest-first serialized outbound call entries."""
        with self._lock:
            items = list(self._entries)
        if limit is not None:
            items = items[: max(0, int(limit))]
        return [item.to_dict() for item in items]

    def clear(self) -> None:
        """Clear all logged entries."""
        with self._lock:
            self._entries.clear()


def _format_provider_label(raw_provider: str) -> str:
    key = str(raw_provider or "").strip().lower()
    if key in _PROVIDER_DISPLAY_NAMES:
        return _PROVIDER_DISPLAY_NAMES[key]
    return raw_provider.strip().title() if raw_provider.strip() else "Unknown"


def build_plain_digest(
    entries: Sequence[dict[str, Any]],
    *,
    period: str = "today",
) -> dict[str, Any]:
    """Build a plain-English daily 'what left my PC' digest over OutboundPayloadLog entries."""
    total_calls = len(entries)
    screenshot_count = 0
    local_count = 0
    third_party_count = 0
    redacted_passwords = 0
    provider_counts: Counter[str] = Counter()
    app_counts: Counter[str] = Counter()
    app_screenshots: Counter[str] = Counter()
    thumbnails: list[dict[str, Any]] = []

    for entry in entries:
        raw_provider = str(entry.get("provider") or "").strip().lower()
        provider_label = _format_provider_label(raw_provider)
        thumb = str(entry.get("thumbnail_data_url") or "")
        has_thumb = thumb.startswith("data:image/")
        if has_thumb:
            screenshot_count += 1
        if raw_provider in _LOCAL_PROVIDERS:
            local_count += 1
        else:
            provider_counts[provider_label] += 1
            if raw_provider and raw_provider not in _FIRST_PARTY_PROVIDERS:
                third_party_count += 1
        redacted_passwords += max(0, int(entry.get("redacted_password_count") or 0))
        source_app = normalize_app_process_name(str(entry.get("source_app") or ""))
        if source_app:
            app_counts[source_app] += 1
            if has_thumb:
                app_screenshots[source_app] += 1
        if has_thumb and len(thumbnails) < 12:
            thumbnails.append(
                {
                    "seq": entry.get("seq"),
                    "timestamp": str(entry.get("timestamp") or ""),
                    "provider_label": provider_label,
                    "source_app": source_app,
                    "blockable": bool(source_app and not is_immutable_exclude_app(source_app)),
                    "thumbnail_data_url": thumb,
                    "prompt_summary": str(entry.get("prompt_summary") or ""),
                }
            )

    if total_calls == 0:
        headline = f"Nothing left your PC {period}."
    else:
        cloud_calls = total_calls - local_count
        if cloud_calls == 0:
            headline = f"All {total_calls} prompts stayed local on your PC {period}."
        else:
            primary_provider = provider_counts.most_common(1)[0][0]
            shot_word = "screenshot" if screenshot_count == 1 else "screenshots"
            text_count = max(0, cloud_calls - screenshot_count)
            parts: list[str] = []
            if screenshot_count > 0:
                parts.append(f"{screenshot_count} {shot_word}")
            if text_count > 0:
                prompt_word = "text prompt" if text_count == 1 else "text prompts"
                parts.append(f"{text_count} {prompt_word}")
            sent_desc = " and ".join(parts) if parts else f"{cloud_calls} calls"
            headline = (
                f"Sent {sent_desc} to {primary_provider}, "
                f"{third_party_count} to third parties."
            )

    app_breakdown = [
        {
            "process_name": app_name,
            "count": count,
            "screenshots": app_screenshots.get(app_name, 0),
            "blockable": not is_immutable_exclude_app(app_name),
        }
        for app_name, count in app_counts.most_common()
    ]

    return {
        "period": period,
        "headline": headline,
        "total_calls": total_calls,
        "local_calls": local_count,
        "cloud_calls": max(0, total_calls - local_count),
        "screenshot_count": screenshot_count,
        "third_party_count": third_party_count,
        "redacted_password_count": redacted_passwords,
        "provider_breakdown": [
            {"provider": name, "count": count} for name, count in provider_counts.most_common()
        ],
        "app_breakdown": app_breakdown,
        "thumbnails": thumbnails,
    }
