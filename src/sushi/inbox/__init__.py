"""Dedicated Agent Inbox (`sushi.<you>@gmail.com`) with untrusted fencing & RED send."""

from sushi.inbox.service import InboxService, InboxTriageResult, wrap_untrusted_email
from sushi.inbox.transports import (
    DraftRef,
    GmailApiInboxBackend,
    ImapSmtpInboxBackend,
    InboundEmail,
    InboxAuthFailedError,
    InboxError,
    InboxMailgunSignatureError,
    InboxPrivacyBlockedError,
    InboxSenderUntrustedError,
    InboxTransportProtocol,
    InboxUnconfiguredError,
    MailgunInboxBackend,
    SendRef,
    verify_mailgun_signature,
)

__all__ = [
    "DraftRef",
    "GmailApiInboxBackend",
    "ImapSmtpInboxBackend",
    "InboundEmail",
    "InboxAuthFailedError",
    "InboxError",
    "InboxMailgunSignatureError",
    "InboxPrivacyBlockedError",
    "InboxSenderUntrustedError",
    "InboxService",
    "InboxTransportProtocol",
    "InboxTriageResult",
    "InboxUnconfiguredError",
    "MailgunInboxBackend",
    "SendRef",
    "verify_mailgun_signature",
    "wrap_untrusted_email",
]
