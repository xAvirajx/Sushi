"""Lightweight httpx Gmail REST connector (draft-only Amber default; send/delete Red)."""

from __future__ import annotations

import base64
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Any
from urllib.parse import quote

import httpx

from sushi.body.safety import ExecutionRequest, SafetyGate, SafetyTier
from sushi.connectors.google_oauth import ConnectorUnconfiguredError, GoogleOAuthClient
from sushi.core.config import SushiConfig
from sushi.core.redaction import redact_secrets
from sushi.verification.evidence import wrap_untrusted_block

logger = logging.getLogger(__name__)

GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
_GMAIL_RESOURCE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")


def _validate_gmail_id(raw_id: str, *, field: str) -> str:
    cleaned = raw_id.strip()
    if not _GMAIL_RESOURCE_ID_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid Gmail {field} identifier.")
    return quote(cleaned, safe="")


class GmailConnectorError(RuntimeError):
    """Raised when a Gmail REST call fails."""


@dataclass(frozen=True, slots=True)
class GmailMessage:
    """Normalized Gmail message with untrusted-evidence envelope for LLM context."""

    message_id: str
    thread_id: str
    sender: str
    subject: str
    snippet: str
    body_text: str
    labels: tuple[str, ...]
    safe_envelope: str


def _decode_b64_urlsafe(raw_data: str) -> str:
    if not raw_data:
        return ""
    padded = raw_data + "=" * (-len(raw_data) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace")
    except Exception:
        return ""


def _extract_body_text(payload: dict[str, Any]) -> str:
    body_obj = payload.get("body")
    if isinstance(body_obj, dict) and isinstance(body_obj.get("data"), str):
        decoded = _decode_b64_urlsafe(body_obj["data"])
        if decoded:
            return decoded
    parts = payload.get("parts")
    if isinstance(parts, list):
        for part in parts:
            if isinstance(part, dict) and part.get("mimeType") == "text/plain":
                p_body = part.get("body")
                if isinstance(p_body, dict) and isinstance(p_body.get("data"), str):
                    decoded = _decode_b64_urlsafe(p_body["data"])
                    if decoded:
                        return decoded
        for part in parts:
            if isinstance(part, dict):
                nested = _extract_body_text(part)
                if nested:
                    return nested
    return ""


class GmailConnector:
    """Async Gmail REST adapter enforcing draft-only Amber & Red send/delete SafetyGate."""

    def __init__(
        self,
        *,
        safety_gate: SafetyGate,
        oauth_client: GoogleOAuthClient | None = None,
        access_token_provider: Callable[[], Awaitable[str]] | None = None,
        http_client: httpx.AsyncClient | None = None,
        config: SushiConfig | None = None,
    ) -> None:
        self._safety_gate = safety_gate
        self._oauth = oauth_client
        self._token_provider = access_token_provider
        self._http_client = http_client
        self._owned_http_client: httpx.AsyncClient | None = None
        self._config = config

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is not None:
            return self._http_client
        if self._owned_http_client is None or self._owned_http_client.is_closed:
            self._owned_http_client = httpx.AsyncClient(timeout=20.0)
        return self._owned_http_client

    async def aclose(self) -> None:
        """Close the internally managed HTTP client pool if allocated."""
        if self._owned_http_client is not None and not self._owned_http_client.is_closed:
            await self._owned_http_client.aclose()
        self._owned_http_client = None

    @property
    def is_configured(self) -> bool:
        """Return True when OAuth or a custom token provider is available."""
        if self._token_provider is not None:
            return True
        return self._oauth is not None and self._oauth.is_configured

    async def _get_token(self) -> str:
        if self._token_provider is not None:
            return await self._token_provider()
        if self._oauth is not None:
            return await self._oauth.get_access_token()
        raise ConnectorUnconfiguredError("Gmail connector is not configured.")

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        token = await self._get_token()
        url = f"{GMAIL_API_BASE}{path}"
        headers = {"Authorization": f"Bearer {token}"}
        http = self._get_http_client()
        try:
            resp = await http.request(
                method, url, headers=headers, params=params, json=json_body, timeout=20.0
            )
        except httpx.HTTPError as exc:
            raise GmailConnectorError(
                redact_secrets(f"Gmail HTTP error: {exc}", config=self._config)
            ) from exc
        if resp.status_code >= 400:
            raise GmailConnectorError(
                redact_secrets(
                    f"Gmail API error ({resp.status_code}): {resp.text[:200]}",
                    config=self._config,
                )
            )
        if resp.status_code == 204 or not resp.content:
            return {}
        parsed = resp.json()
        return dict(parsed) if isinstance(parsed, dict) else {}

    def _to_message(self, raw: dict[str, Any]) -> GmailMessage:
        raw_payload = raw.get("payload")
        payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
        raw_headers = payload.get("headers")
        headers_raw: list[Any] = raw_headers if isinstance(raw_headers, list) else []
        hdr_map: dict[str, str] = {}
        for h in headers_raw:
            if isinstance(h, dict) and h.get("name"):
                hdr_map[str(h["name"]).lower()] = str(h.get("value", ""))
        sender = hdr_map.get("from", "")
        subject = hdr_map.get("subject", "")
        snippet = str(raw.get("snippet", ""))
        body_text = _extract_body_text(payload) or snippet
        msg_id = str(raw.get("id", ""))
        thread_id = str(raw.get("threadId", ""))
        labels = tuple(str(lbl) for lbl in (raw.get("labelIds") or ()))

        combined = f"From: {sender}\nSubject: {subject}\n\n{body_text}"
        safe_envelope = wrap_untrusted_block("gmail", combined)
        return GmailMessage(
            message_id=msg_id,
            thread_id=thread_id,
            sender=sender,
            subject=subject,
            snippet=snippet,
            body_text=body_text,
            labels=labels,
            safe_envelope=safe_envelope,
        )

    async def get_message(self, message_id: str, *, session_id: str = "default") -> GmailMessage:
        """Fetch a single Gmail message (Green tier) with untrusted envelope wrapping."""
        safe_id = _validate_gmail_id(message_id, field="message_id")
        req = ExecutionRequest(
            tool_name="gmail_read",
            tier_level=0,
            args={"message_id": safe_id},
            session_id=session_id,
            source="connector:gmail",
            summary=f"Read Gmail message {safe_id}",
        )
        res = await self._safety_gate.gate_and_execute(
            req,
            lambda: self._request_json("GET", f"/messages/{safe_id}"),
        )
        return self._to_message(dict(res.output or {}))

    async def search_messages(
        self,
        query: str = "",
        *,
        max_results: int = 10,
        session_id: str = "default",
    ) -> list[GmailMessage]:
        """Search/list Gmail messages (Green tier) and wrap bodies in untrusted-data tags."""
        req = ExecutionRequest(
            tool_name="gmail_read",
            tier_level=0,
            args={"query": query, "max_results": max_results},
            session_id=session_id,
            source="connector:gmail",
            summary=f"Search Gmail: {query[:60] or 'inbox'}",
        )

        async def _fetch() -> list[GmailMessage]:
            params: dict[str, Any] = {"maxResults": max(1, min(int(max_results), 50))}
            if query.strip():
                params["q"] = query.strip()
            listing = await self._request_json("GET", "/messages", params=params)
            items = listing.get("messages") or []
            out: list[GmailMessage] = []
            for item in items[: max_results]:
                if isinstance(item, dict) and item.get("id"):
                    safe_item_id = _validate_gmail_id(str(item["id"]), field="message_id")
                    detail = await self._request_json("GET", f"/messages/{safe_item_id}")
                    out.append(self._to_message(detail))
            return out

        res = await self._safety_gate.gate_and_execute(req, _fetch)
        return list(res.output or [])

    list_messages = search_messages

    async def modify_labels(
        self,
        message_id: str,
        *,
        add_labels: Sequence[str] = (),
        remove_labels: Sequence[str] = (),
        session_id: str = "default",
    ) -> dict[str, Any]:
        """Add or remove Gmail labels for triage (Amber/Yellow tier)."""
        safe_id = _validate_gmail_id(message_id, field="message_id")
        req = ExecutionRequest(
            tool_name="gmail_label",
            tier_level=0,
            args={
                "message_id": safe_id,
                "add_labels": list(add_labels),
                "remove_labels": list(remove_labels),
            },
            session_id=session_id,
            source="connector:gmail",
            summary=f"Modify Gmail labels on {safe_id}",
        )
        body = {
            "addLabelIds": list(add_labels),
            "removeLabelIds": list(remove_labels),
        }
        res = await self._safety_gate.gate_and_execute(
            req,
            lambda: self._request_json("POST", f"/messages/{safe_id}/modify", json_body=body),
        )
        return dict(res.output or {})

    @staticmethod
    def _encode_rfc2822(to: str, subject: str, body: str) -> str:
        msg = EmailMessage()
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii").rstrip("=")

    async def create_draft_reply(
        self,
        *,
        to: str,
        subject: str,
        body: str,
        thread_id: str | None = None,
        session_id: str = "default",
    ) -> dict[str, Any]:
        """Create a draft-only Gmail reply (Amber/Yellow tier; never auto-sends)."""
        safe_thread = _validate_gmail_id(thread_id, field="thread_id") if thread_id else ""
        req = ExecutionRequest(
            tool_name="gmail_draft",
            tier_level=0,
            args={"to": to, "subject": subject, "thread_id": safe_thread},
            session_id=session_id,
            source="connector:gmail",
            summary=f"Create Gmail draft to {to}",
        )
        raw_mime = self._encode_rfc2822(to, subject, body)
        msg_obj: dict[str, Any] = {"raw": raw_mime}
        if safe_thread:
            msg_obj["threadId"] = safe_thread
        res = await self._safety_gate.gate_and_execute(
            req,
            lambda: self._request_json("POST", "/drafts", json_body={"message": msg_obj}),
        )
        return dict(res.output or {})

    async def send_message(
        self,
        *,
        to: str,
        subject: str,
        body: str,
        thread_id: str | None = None,
        session_id: str = "default",
    ) -> dict[str, Any]:
        """Send an external email — strictly gated by Red-tier SafetyGate (`120s` fail-closed)."""
        safe_thread = _validate_gmail_id(thread_id, field="thread_id") if thread_id else ""
        req = ExecutionRequest(
            tool_name="gmail_send",
            tier_level=0,
            args={"to": to, "subject": subject, "thread_id": safe_thread},
            session_id=session_id,
            source="connector:gmail",
            summary=f"Send external email to {to}: {subject[:60]}",
        )
        raw_mime = self._encode_rfc2822(to, subject, body)
        msg_obj: dict[str, Any] = {"raw": raw_mime}
        if safe_thread:
            msg_obj["threadId"] = safe_thread
        res = await self._safety_gate.gate_and_execute(
            req,
            lambda: self._request_json("POST", "/messages/send", json_body=msg_obj),
            min_tier=SafetyTier.RED,
        )
        return dict(res.output or {})

    async def send_draft(self, draft_id: str, *, session_id: str = "default") -> dict[str, Any]:
        """Send an existing Gmail draft — strictly gated by Red-tier SafetyGate."""
        safe_draft_id = _validate_gmail_id(draft_id, field="draft_id")
        req = ExecutionRequest(
            tool_name="gmail_send",
            tier_level=0,
            args={"draft_id": safe_draft_id},
            session_id=session_id,
            source="connector:gmail",
            summary=f"Send Gmail draft {safe_draft_id}",
        )
        res = await self._safety_gate.gate_and_execute(
            req,
            lambda: self._request_json("POST", "/drafts/send", json_body={"id": safe_draft_id}),
            min_tier=SafetyTier.RED,
        )
        return dict(res.output or {})

    async def delete_message(
        self,
        message_id: str,
        *,
        permanent: bool = True,
        session_id: str = "default",
    ) -> bool:
        """Delete a Gmail message — permanent deletion requires Red-tier SafetyGate approval."""
        safe_id = _validate_gmail_id(message_id, field="message_id")
        if permanent:
            req = ExecutionRequest(
                tool_name="gmail_delete",
                tier_level=0,
                args={"message_id": safe_id, "permanent": True},
                session_id=session_id,
                source="connector:gmail",
                summary=f"Permanently delete Gmail message {safe_id}",
            )
            await self._safety_gate.gate_and_execute(
                req,
                lambda: self._request_json("DELETE", f"/messages/{safe_id}"),
                min_tier=SafetyTier.RED,
            )
            return True

        req = ExecutionRequest(
            tool_name="gmail_label",
            tier_level=0,
            args={"message_id": safe_id, "trash": True},
            session_id=session_id,
            source="connector:gmail",
            summary=f"Move Gmail message {safe_id} to Trash",
        )
        await self._safety_gate.gate_and_execute(
            req,
            lambda: self._request_json("POST", f"/messages/{safe_id}/trash"),
        )
        return True
