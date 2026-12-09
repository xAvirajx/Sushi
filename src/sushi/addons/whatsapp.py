"""Separate-identity WhatsApp add-on: Route 1 (Agent Platform) & Route 2 (Meta Cloud API)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from sushi.core.config import SushiConfig
from sushi.core.memory import ApprovalError, MemoryStore
from sushi.core.privacy_guard import PrivacyRouterGuard
from sushi.core.redaction import redact_secrets

logger = logging.getLogger(__name__)

META_GRAPH_API_BASE = "https://graph.facebook.com/v21.0"
_PHONE_DIGITS_RE = re.compile(r"\D+")


class WhatsAppError(RuntimeError):
    """Base error for WhatsApp add-on transports."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"[{code}] {message}")


class WhatsAppSignatureError(WhatsAppError):
    """Raised when Meta Cloud API `X-Hub-Signature-256` verification fails."""

    def __init__(self, message: str) -> None:
        super().__init__("WHATSAPP_SIGNATURE_INVALID", message)


class WhatsAppSenderForbiddenError(WhatsAppError):
    """Raised when inbound/outbound target is outside `WHATSAPP_ALLOWED_NUMBERS`."""

    def __init__(self, message: str) -> None:
        super().__init__("WHATSAPP_SENDER_FORBIDDEN", message)


class WhatsAppRouteUnavailableError(WhatsAppError):
    """Raised when configured WhatsApp route credentials or endpoint are missing."""

    def __init__(self, message: str) -> None:
        super().__init__("WHATSAPP_ROUTE_UNAVAILABLE", message)


@dataclass(frozen=True, slots=True)
class WhatsAppInboundEvent:
    """Normalized inbound WhatsApp message or interactive SafetyGate button reply."""

    wamid: str
    from_e164: str
    text: str = ""
    button_reply_id: str | None = None


class WhatsAppTransportProtocol(Protocol):
    """Unified contract across Route 1 (`agent_platform`) and Route 2 (`cloud_api`)."""

    async def poll_outbound(self) -> list[WhatsAppInboundEvent]: ...

    async def send_text(self, to_e164: str, body: str) -> str: ...

    async def send_approval_buttons(
        self,
        to_e164: str,
        request_id: str,
        summary: str,
    ) -> str: ...

    async def aclose(self) -> None: ...


def normalize_e164(raw: str) -> str:
    """Normalize phone strings into canonical `+<digits>` E.164 format."""
    digits = _PHONE_DIGITS_RE.sub("", raw.strip())
    return f"+{digits}" if digits else ""


def is_allowed_whatsapp_number(sender: str, allowed_numbers: tuple[str, ...]) -> bool:
    """Return True strictly when `sender` matches `WHATSAPP_ALLOWED_NUMBERS`."""
    norm_sender = normalize_e164(sender)
    if not norm_sender or not allowed_numbers:
        return False
    allowed_set = {normalize_e164(num) for num in allowed_numbers if normalize_e164(num)}
    return norm_sender in allowed_set


def verify_meta_webhook_signature(
    raw_body: bytes,
    signature_header: str | None,
    *,
    app_secret: str,
) -> bool:
    """Verify Meta `X-Hub-Signature-256` (`sha256=<hex>`) over raw bytes before JSON parse."""
    if not app_secret or not signature_header:
        return False
    sig = signature_header.strip()
    if not sig.lower().startswith("sha256="):
        return False
    provided_hex = sig[7:].strip().lower()
    if len(provided_hex) != 64:
        return False
    expected_hex = hmac.new(
        app_secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(provided_hex, expected_hex)


def verify_webhook_challenge(
    *,
    mode: str | None,
    verify_token: str | None,
    challenge: str | None,
    expected_token: str,
) -> str | None:
    """Validate Meta `GET /api/webhooks/whatsapp` subscription verification challenge."""
    if not expected_token or mode != "subscribe" or not verify_token or not challenge:
        return None
    if not hmac.compare_digest(verify_token.encode("utf-8"), expected_token.encode("utf-8")):
        return None
    return challenge


class AgentPlatformWhatsAppTransport:
    """Route 1: $0 outbound HTTPS long-polling client (non-E2E; strict secret redaction)."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        http_client: httpx.AsyncClient | None = None,
        privacy_guard: PrivacyRouterGuard | None = None,
    ) -> None:
        self._config = config
        self._base_url = config.whatsapp_agent_platform_url.strip().rstrip("/")
        self._token = config.whatsapp_agent_platform_token.strip()
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(trust_env=False, timeout=30.0)
        self._privacy_guard = privacy_guard or PrivacyRouterGuard()

    @property
    def is_configured(self) -> bool:
        return bool(self._base_url and self._token)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }

    def _scrub_non_e2e_outbound(self, body: str) -> str:
        """Scrub secrets and redact sensitive PII before leaving non-E2E Route 1 transport."""
        redacted = redact_secrets(body, config=self._config)
        scan = self._privacy_guard.scan_text(redacted)
        if scan.sensitive:
            redacted = scan.redacted_text
        return redacted[:1500]

    async def poll_outbound(self) -> list[WhatsAppInboundEvent]:
        if not self.is_configured:
            raise WhatsAppRouteUnavailableError(
                "WHATSAPP_AGENT_PLATFORM_URL and WHATSAPP_AGENT_PLATFORM_TOKEN are required."
            )
        resp = await self._client.get(
            f"{self._base_url}/v1/poll",
            headers=self._headers(),
            timeout=25.0,
        )
        resp.raise_for_status()
        data = resp.json()
        events: list[WhatsAppInboundEvent] = []
        for raw in data.get("events", []):
            if not isinstance(raw, dict):
                continue
            wamid = str(raw.get("message_id") or raw.get("id") or "").strip()
            sender = normalize_e164(str(raw.get("from") or ""))
            if not wamid or not sender:
                continue
            events.append(
                WhatsAppInboundEvent(
                    wamid=wamid,
                    from_e164=sender,
                    text=str(raw.get("text") or ""),
                    button_reply_id=(
                        str(raw["button_reply_id"]) if raw.get("button_reply_id") else None
                    ),
                )
            )
        return events

    async def send_text(self, to_e164: str, body: str) -> str:
        if not self.is_configured:
            raise WhatsAppRouteUnavailableError(
                "WHATSAPP_AGENT_PLATFORM_URL and WHATSAPP_AGENT_PLATFORM_TOKEN are required."
            )
        norm_to = normalize_e164(to_e164)
        if not is_allowed_whatsapp_number(norm_to, self._config.parsed_whatsapp_allowed_numbers):
            raise WhatsAppSenderForbiddenError(
                f"Recipient '{norm_to}' is not in WHATSAPP_ALLOWED_NUMBERS."
            )
        safe_body = self._scrub_non_e2e_outbound(body)
        resp = await self._client.post(
            f"{self._base_url}/v1/messages",
            headers=self._headers(),
            json={"to": norm_to, "text": safe_body},
            timeout=15.0,
        )
        resp.raise_for_status()
        payload = resp.json()
        return str(payload.get("message_id") or "")

    async def send_approval_buttons(
        self,
        to_e164: str,
        request_id: str,
        summary: str,
    ) -> str:
        safe_summary = self._scrub_non_e2e_outbound(summary)[:200]
        if not self.is_configured:
            raise WhatsAppRouteUnavailableError(
                "WHATSAPP_AGENT_PLATFORM_URL and WHATSAPP_AGENT_PLATFORM_TOKEN are required."
            )
        norm_to = normalize_e164(to_e164)
        if not is_allowed_whatsapp_number(norm_to, self._config.parsed_whatsapp_allowed_numbers):
            raise WhatsAppSenderForbiddenError(
                f"Recipient '{norm_to}' is not in WHATSAPP_ALLOWED_NUMBERS."
            )
        resp = await self._client.post(
            f"{self._base_url}/v1/messages",
            headers=self._headers(),
            json={
                "to": norm_to,
                "text": f"Approval required: {safe_summary}",
                "buttons": [
                    {"id": f"approve:{request_id}", "title": "Approve"},
                    {"id": f"deny:{request_id}", "title": "Deny"},
                ],
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        payload = resp.json()
        return str(payload.get("message_id") or "")

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class MetaCloudApiTransport:
    """Route 2: Official Meta WhatsApp Business Cloud API transport."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._access_token = config.whatsapp_cloud_access_token.strip()
        self._phone_number_id = config.whatsapp_phone_number_id.strip()
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(trust_env=False, timeout=15.0)

    @property
    def is_configured(self) -> bool:
        return bool(self._access_token and self._phone_number_id)

    def _messages_url(self) -> str:
        return f"{META_GRAPH_API_BASE}/{self._phone_number_id}/messages"

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._access_token}",
            "Content-Type": "application/json",
        }

    async def poll_outbound(self) -> list[WhatsAppInboundEvent]:
        return []  # Route 2 receives events via signed webhook push

    async def send_text(self, to_e164: str, body: str) -> str:
        if not self.is_configured:
            raise WhatsAppRouteUnavailableError(
                "WHATSAPP_CLOUD_ACCESS_TOKEN and WHATSAPP_PHONE_NUMBER_ID are required."
            )
        norm_to = normalize_e164(to_e164)
        if not is_allowed_whatsapp_number(norm_to, self._config.parsed_whatsapp_allowed_numbers):
            raise WhatsAppSenderForbiddenError(
                f"Recipient '{norm_to}' is not in WHATSAPP_ALLOWED_NUMBERS."
            )
        safe_body = redact_secrets(body, config=self._config)[:4096]
        resp = await self._client.post(
            self._messages_url(),
            headers=self._headers(),
            json={
                "messaging_product": "whatsapp",
                "to": norm_to.lstrip("+"),
                "type": "text",
                "text": {"body": safe_body},
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        msgs = resp.json().get("messages") or []
        return str(msgs[0].get("id", "")) if msgs and isinstance(msgs[0], dict) else ""

    async def send_approval_buttons(
        self,
        to_e164: str,
        request_id: str,
        summary: str,
    ) -> str:
        if not self.is_configured:
            raise WhatsAppRouteUnavailableError(
                "WHATSAPP_CLOUD_ACCESS_TOKEN and WHATSAPP_PHONE_NUMBER_ID are required."
            )
        norm_to = normalize_e164(to_e164)
        if not is_allowed_whatsapp_number(norm_to, self._config.parsed_whatsapp_allowed_numbers):
            raise WhatsAppSenderForbiddenError(
                f"Recipient '{norm_to}' is not in WHATSAPP_ALLOWED_NUMBERS."
            )
        safe_summary = redact_secrets(summary, config=self._config)[:900]
        resp = await self._client.post(
            self._messages_url(),
            headers=self._headers(),
            json={
                "messaging_product": "whatsapp",
                "to": norm_to.lstrip("+"),
                "type": "interactive",
                "interactive": {
                    "type": "button",
                    "body": {"text": f"Sushi SafetyGate Approval:\n{safe_summary}"},
                    "action": {
                        "buttons": [
                            {
                                "type": "reply",
                                "reply": {"id": f"approve:{request_id}", "title": "Approve"},
                            },
                            {
                                "type": "reply",
                                "reply": {"id": f"deny:{request_id}", "title": "Deny"},
                            },
                        ]
                    },
                },
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        msgs = resp.json().get("messages") or []
        return str(msgs[0].get("id", "")) if msgs and isinstance(msgs[0], dict) else ""

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def extract_meta_webhook_events(payload: dict[str, Any]) -> list[WhatsAppInboundEvent]:
    """Extract normalized inbound events from a verified Meta Cloud API webhook payload."""
    events: list[WhatsAppInboundEvent] = []
    for entry in payload.get("entry") or []:
        if not isinstance(entry, dict):
            continue
        for change in entry.get("changes") or []:
            if not isinstance(change, dict):
                continue
            value = change.get("value") or {}
            if not isinstance(value, dict):
                continue
            for msg in value.get("messages") or []:
                if not isinstance(msg, dict):
                    continue
                wamid = str(msg.get("id") or "").strip()
                sender = normalize_e164(str(msg.get("from") or ""))
                if not wamid or not sender:
                    continue
                msg_type = str(msg.get("type") or "").lower()
                text_body = ""
                button_id: str | None = None
                if msg_type == "text":
                    text_obj = msg.get("text") or {}
                    if isinstance(text_obj, dict):
                        text_body = str(text_obj.get("body") or "")
                elif msg_type == "interactive":
                    inter = msg.get("interactive") or {}
                    if isinstance(inter, dict):
                        btn = inter.get("button_reply") or {}
                        if isinstance(btn, dict) and btn.get("id"):
                            button_id = str(btn["id"]).strip()
                events.append(
                    WhatsAppInboundEvent(
                        wamid=wamid,
                        from_e164=sender,
                        text=text_body,
                        button_reply_id=button_id,
                    )
                )
    return events


ApprovalResolver = Callable[[str, str], Awaitable[dict[str, Any]]]


class WhatsAppService:
    """Unified WhatsApp service managing Route 1 long-poll & Route 2 webhook approvals."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        memory: MemoryStore,
        transport: WhatsAppTransportProtocol | None = None,
        approval_resolver: ApprovalResolver | None = None,
        on_inbound_text: Callable[[WhatsAppInboundEvent], Awaitable[None]] | None = None,
        poll_idle_s: float = 0.25,
    ) -> None:
        self._config = config
        self._memory = memory
        self._transport = transport
        self._approval_resolver = approval_resolver
        self._on_inbound_text = on_inbound_text
        self._poll_idle_s = max(0.01, float(poll_idle_s))
        self._poll_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    @property
    def enabled(self) -> bool:
        return bool(self._config.whatsapp_enabled)

    def _ensure_transport(self) -> WhatsAppTransportProtocol | None:
        if self._transport is not None:
            return self._transport
        route = self._config.whatsapp_route.strip().lower()
        if route in {"agent_platform", "auto"} and (
            self._config.whatsapp_agent_platform_url.strip()
            and self._config.whatsapp_agent_platform_token.strip()
        ):
            self._transport = AgentPlatformWhatsAppTransport(config=self._config)
            return self._transport
        if route in {"cloud_api", "auto"} and (
            self._config.whatsapp_cloud_access_token.strip()
            and self._config.whatsapp_phone_number_id.strip()
        ):
            self._transport = MetaCloudApiTransport(config=self._config)
            return self._transport
        return None

    async def handle_inbound_event(self, event: WhatsAppInboundEvent) -> dict[str, Any]:
        """Enforce E.164 allowlist, `wamid` dedup, and `request_id`-bound Red approvals."""
        if not is_allowed_whatsapp_number(
            event.from_e164, self._config.parsed_whatsapp_allowed_numbers
        ):
            raise WhatsAppSenderForbiddenError(
                f"Sender '{event.from_e164}' is not in WHATSAPP_ALLOWED_NUMBERS."
            )
        if not self._memory.claim_trigger_dedup(f"wamid:{event.wamid}", source="whatsapp"):
            return {"status": "deduplicated", "wamid": event.wamid}

        if event.button_reply_id:
            parts = event.button_reply_id.split(":", 1)
            if len(parts) == 2 and parts[0].lower() in {"approve", "deny"}:
                decision = parts[0].lower()
                request_id = parts[1].strip()
                if self._approval_resolver is not None:
                    resolved = await self._approval_resolver(request_id, decision)
                    return {"status": "approval_resolved", "wamid": event.wamid, "event": resolved}
                try:
                    rec = self._memory.resolve_approval(request_id, decision=decision)
                except ApprovalError as exc:
                    return {
                        "status": "approval_failed",
                        "wamid": event.wamid,
                        "error": str(exc),
                    }
                return {
                    "status": "approval_resolved",
                    "wamid": event.wamid,
                    "request_id": rec.request_id,
                    "decision": decision,
                }

        if self._on_inbound_text is not None and event.text.strip():
            await self._on_inbound_text(event)
        return {"status": "processed", "wamid": event.wamid}

    async def process_meta_webhook(
        self,
        *,
        raw_body: bytes,
        signature_header: str | None,
    ) -> dict[str, int]:
        """Verify raw-byte HMAC BEFORE JSON parse, then process allowlisted/deduped events."""
        if not verify_meta_webhook_signature(
            raw_body,
            signature_header,
            app_secret=self._config.whatsapp_app_secret,
        ):
            raise WhatsAppSignatureError("Invalid or missing X-Hub-Signature-256 header.")
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise WhatsAppError("WHATSAPP_BAD_PAYLOAD", f"Invalid JSON payload: {exc}") from exc
        if not isinstance(payload, dict):
            raise WhatsAppError("WHATSAPP_BAD_PAYLOAD", "Webhook payload must be a JSON object.")

        processed = 0
        deduplicated = 0
        first_forbidden: WhatsAppSenderForbiddenError | None = None
        for ev in extract_meta_webhook_events(payload):
            try:
                res = await self.handle_inbound_event(ev)
            except WhatsAppSenderForbiddenError as exc:
                if first_forbidden is None:
                    first_forbidden = exc
                continue
            if res["status"] == "deduplicated":
                deduplicated += 1
            else:
                processed += 1
        if first_forbidden is not None:
            raise first_forbidden
        return {"processed": processed, "deduplicated": deduplicated}

    async def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            tx = self._ensure_transport()
            if tx is None:
                break
            try:
                events = await tx.poll_outbound()
                for ev in events:
                    try:
                        await self.handle_inbound_event(ev)
                    except WhatsAppSenderForbiddenError as exc:
                        logger.warning("whatsapp.poll_forbidden err=%s", exc)
                if not events:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(
                            self._stop_event.wait(),
                            timeout=self._poll_idle_s,
                        )
                else:
                    await asyncio.sleep(0)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "whatsapp.poll_error err=%s",
                    redact_secrets(str(exc), config=self._config),
                )
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)
                except TimeoutError:
                    continue

    def start(self) -> None:
        """Start Route 1 long-poll worker only when enabled and Route 1 is configured."""
        if not self.enabled or self._poll_task is not None:
            return
        route = self._config.whatsapp_route.strip().lower()
        if route not in {"agent_platform", "auto"}:
            return
        if not (
            self._config.whatsapp_agent_platform_url.strip()
            and self._config.whatsapp_agent_platform_token.strip()
        ):
            return
        self._stop_event.clear()
        self._poll_task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._poll_task is not None:
            self._poll_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._poll_task
            self._poll_task = None
        if self._transport is not None:
            await self._transport.aclose()
