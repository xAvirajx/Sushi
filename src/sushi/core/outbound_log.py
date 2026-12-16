"""Bounded ring-buffer log of outbound model calls and masked visual thumbnails."""

from __future__ import annotations

import base64
import io
import threading
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sushi.core.redaction import redact_secrets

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
    ) -> dict[str, Any]:
        """Record an outbound model call with redacted summary and downscaled masked thumbnail."""
        clean_summary = redact_secrets(
            " ".join(str(prompt_summary or "").split())[:280],
            extra_secrets=self._secrets,
        )
        thumb = _downscale_thumbnail_data_url(image_bytes, image_format=image_format)
        clean_masked = tuple(str(m).strip() for m in masked_apps if str(m).strip())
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
