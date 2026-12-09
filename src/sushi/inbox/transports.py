"""Dedicated Agent Inbox transports: Gmail REST API, stdlib IMAP/SMTP, and Mailgun."""

from __future__ import annotations

import asyncio
import email
import hashlib
import hmac
import imaplib
import logging
import smtplib
import time
from collections.abc import Callable
from dataclasses import dataclass
from email.header import decode_header
from email.message import EmailMessage
from typing import Protocol

import httpx

from sushi.body.safety import SafetyGate
from sushi.connectors.gmail import GmailConnector
from sushi.connectors.google_oauth import GoogleOAuthClient, KeyringTokenStore, TokenStoreProtocol
from sushi.core.config import SushiConfig
from sushi.core.redaction import redact_secrets

logger = logging.getLogger(__name__)

KEYRING_SERVICE_INBOX_IMAP = "sushi.inbox.imap"
GMAIL_IMAP_HOST = "imap.gmail.com"
GMAIL_IMAP_PORT = 993
GMAIL_SMTP_HOST = "smtp.gmail.com"
GMAIL_SMTP_PORT = 465
MAILGUN_REPLAY_WINDOW_S = 300


class InboxError(RuntimeError):
    """Base structured exception for Dedicated Agent Inbox failures."""

    def __init__(self, error_code: str, message: str) -> None:
        self.error_code = error_code
        self.message = message
        super().__init__(f"[{error_code}] {message}")


class InboxUnconfiguredError(InboxError):
    """Raised when no Agent Inbox transport credentials are configured."""

    def __init__(self, message: str = "Agent Inbox transport is not configured.") -> None:
        super().__init__("INBOX_UNCONFIGURED", message)


class InboxAuthFailedError(InboxError):
    """Raised when Gmail/IMAP/SMTP authentication fails."""

    def __init__(self, message: str) -> None:
        super().__init__("INBOX_AUTH_FAILED", message)


class InboxSenderUntrustedError(InboxError):
    """Raised when an untrusted sender attempts a privileged action."""

    def __init__(self, message: str) -> None:
        super().__init__("INBOX_SENDER_UNTRUSTED", message)


class InboxPrivacyBlockedError(InboxError):
    """Raised when `PrivacyRouterGuard` blocks free-tier LLM triage."""

    def __init__(self, message: str) -> None:
        super().__init__("INBOX_PRIVACY_BLOCKED", message)


class InboxMailgunSignatureError(InboxError):
    """Raised when Mailgun webhook HMAC-SHA256 verification fails."""

    def __init__(self, message: str = "Invalid Mailgun webhook signature.") -> None:
        super().__init__("INBOX_MAILGUN_SIGNATURE_INVALID", message)


@dataclass(frozen=True, slots=True)
class InboundEmail:
    """Normalized inbound email payload before untrusted-envelope wrapping."""

    message_id: str
    sender: str
    subject: str
    body_text: str
    thread_id: str = ""
    imap_uid: str = ""
    received_at: str = ""


@dataclass(frozen=True, slots=True)
class DraftRef:
    """Reference to a staged reply draft."""

    draft_id: str
    provider: str


@dataclass(frozen=True, slots=True)
class SendRef:
    """Reference to a SafetyTier.RED-approved outbound email."""

    message_id: str
    provider: str


class InboxTransportProtocol(Protocol):
    """Unified ₹0 transport protocol for Gmail API, IMAP/SMTP, and Mailgun."""

    async def fetch_unread(self, *, limit: int = 20) -> list[InboundEmail]: ...

    async def mark_triaged(
        self, message_id: str, *, label: str, mark_seen: bool
    ) -> None: ...

    async def create_draft(
        self, to: str, subject: str, body: str, *, thread_id: str | None = None
    ) -> DraftRef: ...

    async def send_email(
        self, to: str, subject: str, body: str, *, thread_id: str | None = None
    ) -> SendRef: ...

    async def aclose(self) -> None: ...


def verify_mailgun_signature(
    timestamp: str,
    token: str,
    signature: str,
    *,
    signing_key: str,
    now: float | None = None,
    max_skew_s: int = MAILGUN_REPLAY_WINDOW_S,
) -> bool:
    """Verify Mailgun webhook HMAC-SHA256 signature with ±300s anti-replay window."""
    clean_key = signing_key.strip()
    if not clean_key or not timestamp.strip() or not token.strip() or not signature.strip():
        return False
    try:
        ts_val = int(timestamp.strip())
    except ValueError:
        return False
    current_ts = int(time.time() if now is None else now)
    if abs(current_ts - ts_val) > max_skew_s:
        return False
    expected = hmac.new(
        clean_key.encode("utf-8"),
        f"{timestamp.strip()}{token.strip()}".encode(),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(signature.strip().lower(), expected.lower())


def _decode_mime_header(raw_val: str | None) -> str:
    if not raw_val:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(raw_val):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts).strip()


def _extract_plain_body(msg: email.message.Message) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and not part.get_filename():
                payload = part.get_payload(decode=True)
                if isinstance(payload, bytes):
                    charset = part.get_content_charset() or "utf-8"
                    return payload.decode(charset, errors="replace")
        return ""
    payload = msg.get_payload(decode=True)
    if isinstance(payload, bytes):
        charset = msg.get_content_charset() or "utf-8"
        return payload.decode(charset, errors="replace")
    return str(msg.get_payload() or "")


class GmailApiInboxBackend(InboxTransportProtocol):
    """Gmail REST API adapter dedicated to `account='agent_inbox'`."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        safety_gate: SafetyGate,
        token_store: TokenStoreProtocol | None = None,
        gmail_connector: GmailConnector | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._oauth = GoogleOAuthClient(
            config=config,
            account="agent_inbox",
            token_store=token_store,
            http_client=http_client,
        )
        self._gmail = gmail_connector or GmailConnector(
            safety_gate=safety_gate,
            oauth_client=self._oauth,
            http_client=http_client,
            config=config,
        )

    @property
    def oauth_account(self) -> str:
        """Return isolated keyring account key (`agent_inbox`)."""
        return "agent_inbox"

    @property
    def is_configured(self) -> bool:
        """Return True when `agent_inbox` OAuth refresh token exists."""
        return self._gmail.is_configured

    async def fetch_unread(self, *, limit: int = 20) -> list[InboundEmail]:
        msgs = await self._gmail.search_messages(
            "is:unread", max_results=limit, session_id="agent_inbox"
        )
        return [
            InboundEmail(
                message_id=m.message_id,
                sender=m.sender,
                subject=m.subject,
                body_text=m.body_text or m.snippet,
                thread_id=m.thread_id,
            )
            for m in msgs
        ]

    async def mark_triaged(
        self, message_id: str, *, label: str, mark_seen: bool
    ) -> None:
        add_labels = (label,) if label else ()
        remove_labels = ("UNREAD",) if mark_seen else ()
        await self._gmail.modify_labels(
            message_id,
            add_labels=add_labels,
            remove_labels=remove_labels,
            session_id="agent_inbox",
        )

    async def create_draft(
        self, to: str, subject: str, body: str, *, thread_id: str | None = None
    ) -> DraftRef:
        raw = await self._gmail.create_draft_reply(
            to=to,
            subject=subject,
            body=body,
            thread_id=thread_id,
            session_id="agent_inbox",
        )
        return DraftRef(draft_id=str(raw.get("id") or "gmail-draft"), provider="gmail_api")

    async def send_email(
        self, to: str, subject: str, body: str, *, thread_id: str | None = None
    ) -> SendRef:
        raw = await self._gmail.send_message(
            to=to,
            subject=subject,
            body=body,
            thread_id=thread_id,
            session_id="agent_inbox",
        )
        return SendRef(message_id=str(raw.get("id") or "gmail-sent"), provider="gmail_api")

    async def aclose(self) -> None:
        await self._gmail.aclose()
        await self._oauth.aclose()


class ImapSmtpInboxBackend(InboxTransportProtocol):
    """Stdlib `imaplib.IMAP4_SSL` + `smtplib.SMTP_SSL` backend using DPAPI App Password."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        token_store: TokenStoreProtocol | None = None,
        imap_factory: Callable[[str, int], imaplib.IMAP4_SSL] | None = None,
        smtp_factory: Callable[[str, int], smtplib.SMTP_SSL] | None = None,
        imap_host: str = GMAIL_IMAP_HOST,
        imap_port: int = GMAIL_IMAP_PORT,
        smtp_host: str = GMAIL_SMTP_HOST,
        smtp_port: int = GMAIL_SMTP_PORT,
    ) -> None:
        self._config = config
        self._email = config.inbox_email.strip()
        self._token_store: TokenStoreProtocol = token_store or KeyringTokenStore()
        self._imap_factory = imap_factory or imaplib.IMAP4_SSL
        self._smtp_factory = smtp_factory or smtplib.SMTP_SSL
        self._imap_host = imap_host
        self._imap_port = imap_port
        self._smtp_host = smtp_host
        self._smtp_port = smtp_port
        self._uid_map: dict[str, str] = {}

    def _get_app_password(self) -> str:
        if not self._email:
            raise InboxUnconfiguredError("SUSHI_INBOX_EMAIL is not configured.")
        secret = self._token_store.get_token(KEYRING_SERVICE_INBOX_IMAP, self._email)
        if not secret:
            raise InboxUnconfiguredError(
                f"No DPAPI keyring App Password stored for '{self._email}'."
            )
        return secret

    @property
    def is_configured(self) -> bool:
        """Return True when inbox email and keyring App Password are both present."""
        if not self._email:
            return False
        try:
            return bool(self._token_store.get_token(KEYRING_SERVICE_INBOX_IMAP, self._email))
        except Exception as exc:
            logger.warning("inbox.imap_keyring_check_failed err=%s", exc)
            return False

    def _fetch_unread_sync(self, limit: int) -> list[InboundEmail]:
        password = self._get_app_password()
        conn = self._imap_factory(self._imap_host, self._imap_port)
        try:
            conn.login(self._email, password)
            conn.select("INBOX")
            status, data = conn.uid("search", None, "UNSEEN")  # type: ignore[arg-type]
            if status != "OK" or not data or not data[0]:
                return []
            uids = data[0].split()[-max(1, limit) :]
            results: list[InboundEmail] = []
            for raw_uid in uids:
                uid_str = raw_uid.decode("ascii", errors="ignore")
                f_status, msg_data = conn.uid(
                    "fetch", uid_str, "(BODY.PEEK[])"
                )
                if f_status != "OK" or not msg_data:
                    continue
                raw_bytes = b""
                for part in msg_data:
                    if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], bytes):
                        raw_bytes = part[1]
                        break
                if not raw_bytes:
                    continue
                parsed = email.message_from_bytes(raw_bytes)
                msg_id = _decode_mime_header(parsed.get("Message-ID")) or f"imap-uid-{uid_str}"
                self._uid_map[msg_id] = uid_str
                results.append(
                    InboundEmail(
                        message_id=msg_id,
                        sender=_decode_mime_header(parsed.get("From")),
                        subject=_decode_mime_header(parsed.get("Subject")),
                        body_text=_extract_plain_body(parsed),
                        thread_id=_decode_mime_header(parsed.get("In-Reply-To")),
                        imap_uid=uid_str,
                        received_at=_decode_mime_header(parsed.get("Date")),
                    )
                )
            return results
        except imaplib.IMAP4.error as exc:
            raise InboxAuthFailedError(
                redact_secrets(f"IMAP fetch failed: {exc}", config=self._config)
            ) from exc
        finally:
            try:
                conn.logout()
            except Exception as exc:
                logger.debug("inbox.imap_logout_ignored err=%s", exc)

    async def fetch_unread(self, *, limit: int = 20) -> list[InboundEmail]:
        return await asyncio.to_thread(self._fetch_unread_sync, limit)

    def _mark_triaged_sync(self, message_id: str, label: str, mark_seen: bool) -> None:
        if not mark_seen and not label:
            return
        uid_str = self._uid_map.get(message_id)
        if not uid_str:
            return
        password = self._get_app_password()
        conn = self._imap_factory(self._imap_host, self._imap_port)
        try:
            conn.login(self._email, password)
            conn.select("INBOX")
            if mark_seen:
                conn.uid("store", uid_str, "+FLAGS.SILENT", r"(\Seen)")
        except imaplib.IMAP4.error as exc:
            raise InboxAuthFailedError(
                redact_secrets(f"IMAP mark_triaged failed: {exc}", config=self._config)
            ) from exc
        finally:
            try:
                conn.logout()
            except Exception as exc:
                logger.debug("inbox.imap_logout_ignored err=%s", exc)

    async def mark_triaged(
        self, message_id: str, *, label: str, mark_seen: bool
    ) -> None:
        await asyncio.to_thread(self._mark_triaged_sync, message_id, label, mark_seen)

    def _create_draft_sync(
        self, to: str, subject: str, body: str, thread_id: str | None
    ) -> DraftRef:
        password = self._get_app_password()
        msg = EmailMessage()
        msg["From"] = self._email
        msg["To"] = to
        msg["Subject"] = subject
        if thread_id:
            msg["In-Reply-To"] = thread_id
        msg.set_content(body)
        conn = self._imap_factory(self._imap_host, self._imap_port)
        try:
            conn.login(self._email, password)
            conn.append(
                '"[Gmail]/Drafts"',
                r"(\Draft)",
                imaplib.Time2Internaldate(time.time()),
                msg.as_bytes(),
            )
            return DraftRef(draft_id=f"imap-draft-{int(time.time())}", provider="imap")
        except imaplib.IMAP4.error as exc:
            raise InboxAuthFailedError(
                redact_secrets(f"IMAP draft append failed: {exc}", config=self._config)
            ) from exc
        finally:
            try:
                conn.logout()
            except Exception as exc:
                logger.debug("inbox.imap_logout_ignored err=%s", exc)

    async def create_draft(
        self, to: str, subject: str, body: str, *, thread_id: str | None = None
    ) -> DraftRef:
        return await asyncio.to_thread(self._create_draft_sync, to, subject, body, thread_id)

    def _send_email_sync(
        self, to: str, subject: str, body: str, thread_id: str | None
    ) -> SendRef:
        password = self._get_app_password()
        msg = EmailMessage()
        msg["From"] = self._email
        msg["To"] = to
        msg["Subject"] = subject
        if thread_id:
            msg["In-Reply-To"] = thread_id
        msg.set_content(body)
        with self._smtp_factory(self._smtp_host, self._smtp_port) as smtp:
            smtp.login(self._email, password)
            smtp.send_message(msg)
        return SendRef(message_id=f"smtp-{int(time.time())}", provider="smtp")

    async def send_email(
        self, to: str, subject: str, body: str, *, thread_id: str | None = None
    ) -> SendRef:
        return await asyncio.to_thread(self._send_email_sync, to, subject, body, thread_id)

    async def aclose(self) -> None:
        return None


class MailgunInboxBackend(InboxTransportProtocol):
    """Strictly opt-in Mailgun HTTP send + webhook adapter (`0 MB` idle when disabled)."""

    def __init__(
        self,
        *,
        config: SushiConfig,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._api_key = config.mailgun_api_key.strip()
        self._domain = config.mailgun_domain.strip()
        self._signing_key = config.mailgun_webhook_signing_key.strip()
        self._http_client = http_client
        self._owned_client: httpx.AsyncClient | None = None

    @property
    def is_configured(self) -> bool:
        """Return True when Mailgun API key & domain (or webhook key) are configured."""
        return bool((self._api_key and self._domain) or self._signing_key)

    def _client(self) -> httpx.AsyncClient:
        if self._http_client is not None:
            return self._http_client
        if self._owned_client is None or self._owned_client.is_closed:
            self._owned_client = httpx.AsyncClient(timeout=20.0, trust_env=False)
        return self._owned_client

    async def fetch_unread(self, *, limit: int = 20) -> list[InboundEmail]:
        del limit
        return []

    async def mark_triaged(
        self, message_id: str, *, label: str, mark_seen: bool
    ) -> None:
        del message_id, label, mark_seen
        return None

    async def create_draft(
        self, to: str, subject: str, body: str, *, thread_id: str | None = None
    ) -> DraftRef:
        del to, subject, body, thread_id
        return DraftRef(draft_id=f"mailgun-local-draft-{int(time.time())}", provider="mailgun")

    async def send_email(
        self, to: str, subject: str, body: str, *, thread_id: str | None = None
    ) -> SendRef:
        if not (self._api_key and self._domain):
            raise InboxUnconfiguredError("MAILGUN_API_KEY and MAILGUN_DOMAIN are required.")
        from_addr = self._config.inbox_email.strip() or f"sushi@{self._domain}"
        data: dict[str, str] = {
            "from": from_addr,
            "to": to,
            "subject": subject,
            "text": body,
        }
        if thread_id:
            data["h:In-Reply-To"] = thread_id
        url = f"https://api.mailgun.net/v3/{self._domain}/messages"
        resp = await self._client().post(url, auth=("api", self._api_key), data=data)
        if resp.status_code >= 400:
            raise InboxAuthFailedError(
                redact_secrets(
                    f"Mailgun send failed HTTP {resp.status_code}: {resp.text[:200]}",
                    config=self._config,
                )
            )
        payload = resp.json()
        return SendRef(message_id=str(payload.get("id") or "mailgun-sent"), provider="mailgun")

    async def aclose(self) -> None:
        if self._owned_client is not None and not self._owned_client.is_closed:
            await self._owned_client.aclose()
        self._owned_client = None
