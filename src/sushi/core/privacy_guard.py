"""Deterministic pre-dispatch Privacy & PII Router Guard for Project Sushi."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sushi.core.redaction import REDACTED

if TYPE_CHECKING:
    from sushi.core.router import ChatMessage

_PRIVATE_TAG_RE = re.compile(r"\[private\]", re.IGNORECASE)
_GOOGLE_KEY_RE = re.compile(r"\bAIza[0-9A-Za-z_-]{8,}\b")
_GROQ_KEY_RE = re.compile(r"\bgsk_[0-9A-Za-z_-]{8,}\b")
_OPENAI_KEY_RE = re.compile(r"\bsk-(?:proj-|or-v1-)?[0-9A-Za-z_-]{16,}\b")
_NVIDIA_KEY_RE = re.compile(r"\bnvapi-[0-9A-Za-z_-]{8,}\b")
_AWS_KEY_RE = re.compile(r"\b(?:AKIA|ASIA|AROA|AIDA)[0-9A-Z]{16}\b")
_GITHUB_KEY_RE = re.compile(
    r"\b(?:(?:ghp|gho|ghu|ghs|ghr)_[0-9A-Za-z]{16,}|github_pat_[0-9A-Za-z_]{20,})\b"
)
_BEARER_RE = re.compile(r"(?i)(\bBearer\s+)([A-Za-z0-9._~+/=-]{8,})")
_PEM_RE = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----[\s\S]*?-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"
    r"|-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"
)
_PASSWORD_RE = re.compile(
    r"(?i)\b((?:password|passwd|pwd|passcode|pin)\s*(?:[:=]|is)\s*['\"]?)([^\s'\",;]{4,})"
)
_INDIAN_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_INDIAN_AADHAAR_RE = re.compile(r"\b[2-9][0-9]{3}[\s-]?[0-9]{4}[\s-]?[0-9]{4}\b")
_INDIAN_IFSC_RE = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")
_BANK_ACCOUNT_RE = re.compile(
    r"(?i)\b((?:bank\s+)?(?:account\s*(?:no\.?|number|#)|a/c|acct)\s*(?:[:=#-]|\bis\b)\s*)(\d{9,18})\b"
)
_CARD_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_OPAQUE_TOKEN_RE = re.compile(r"\b[A-Za-z0-9_+/=-]{24,}\b")


def _is_valid_luhn(digits: str) -> bool:
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    total = 0
    reverse_digits = digits[::-1]
    for idx, ch in enumerate(reverse_digits):
        n = ord(ch) - 48
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _shannon_entropy(text: str) -> float:
    if not text:
        return 0.0
    counts = Counter(text)
    length = len(text)
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


def _is_high_entropy_secret(token: str) -> bool:
    if len(token) < 24 or len(token) > 256:
        return False
    has_upper = any("A" <= c <= "Z" for c in token)
    has_lower = any("a" <= c <= "z" for c in token)
    has_digit = any("0" <= c <= "9" for c in token)
    if sum((has_upper, has_lower, has_digit)) < 3:
        return False
    return _shannon_entropy(token) >= 4.0


class PrivacyBlockedError(RuntimeError):
    """Raised fail-closed when sensitive content cannot leave to public free-tier endpoints."""

    def __init__(
        self,
        *,
        categories: Sequence[str],
        redacted_preview: str,
        message: str | None = None,
    ) -> None:
        self.categories = tuple(categories)
        self.redacted_preview = redacted_preview
        cats = ", ".join(self.categories) if self.categories else "sensitive"
        super().__init__(
            message
            or (
                f"PrivacyRouterGuard blocked free-tier dispatch (detected: {cats}). "
                "Configure Azure AI Foundry or retry with redacted text."
            )
        )


@dataclass(frozen=True, slots=True)
class PrivacyScanResult:
    """Result of scanning prompt text or messages for secrets, PII, or `[private]` tags."""

    sensitive: bool
    categories: tuple[str, ...]
    redacted_text: str
    explicit_private_tag: bool = False


class PrivacyRouterGuard:
    """Sub-millisecond deterministic PII/secret classifier and redactor."""

    def scan_text(self, text: Any) -> PrivacyScanResult:
        """Scan `text` (or structured content parts) for secrets, PII, and `[private]` tags."""
        if not text:
            return PrivacyScanResult(
                sensitive=False,
                categories=(),
                redacted_text="" if text is None else str(text),
                explicit_private_tag=False,
            )
        if not isinstance(text, str):
            text = json.dumps(text, ensure_ascii=False, default=str)

        categories: list[str] = []

        def _add(cat: str) -> None:
            if cat not in categories:
                categories.append(cat)

        out = text
        explicit_private = False
        if _PRIVATE_TAG_RE.search(out):
            explicit_private = True
            _add("explicit_private_tag")
            out = _PRIVATE_TAG_RE.sub("", out)

        if _PEM_RE.search(out):
            _add("private_key")
            out = _PEM_RE.sub(REDACTED, out)

        for pattern, cat in (
            (_GOOGLE_KEY_RE, "api_key_google"),
            (_GROQ_KEY_RE, "api_key_groq"),
            (_OPENAI_KEY_RE, "api_key_openai"),
            (_NVIDIA_KEY_RE, "api_key_nvidia"),
            (_AWS_KEY_RE, "aws_access_key"),
            (_GITHUB_KEY_RE, "github_token"),
        ):
            if pattern.search(out):
                _add(cat)
                out = pattern.sub(REDACTED, out)

        if _BEARER_RE.search(out):
            _add("bearer_token")
            out = _BEARER_RE.sub(rf"\1{REDACTED}", out)

        if _PASSWORD_RE.search(out):
            _add("password")
            out = _PASSWORD_RE.sub(rf"\1{REDACTED}", out)

        def _replace_card(match: re.Match[str]) -> str:
            raw = match.group(0)
            digits = "".join(ch for ch in raw if ch.isdigit())
            if _is_valid_luhn(digits):
                _add("credit_card")
                return REDACTED
            return raw

        out = _CARD_CANDIDATE_RE.sub(_replace_card, out)

        if _BANK_ACCOUNT_RE.search(out):
            _add("bank_account")
            out = _BANK_ACCOUNT_RE.sub(rf"\1{REDACTED}", out)

        if _INDIAN_PAN_RE.search(out):
            _add("indian_pan")
            out = _INDIAN_PAN_RE.sub(REDACTED, out)

        if _INDIAN_IFSC_RE.search(out):
            _add("indian_ifsc")
            out = _INDIAN_IFSC_RE.sub(REDACTED, out)

        if _INDIAN_AADHAAR_RE.search(out):
            _add("indian_aadhaar")
            out = _INDIAN_AADHAAR_RE.sub(REDACTED, out)

        def _replace_opaque(match: re.Match[str]) -> str:
            tok = match.group(0)
            if tok == REDACTED:
                return tok
            if _is_high_entropy_secret(tok):
                _add("high_entropy_secret")
                return REDACTED
            return tok

        out = _OPAQUE_TOKEN_RE.sub(_replace_opaque, out)

        cleaned_redacted = " ".join(out.split()) if explicit_private else out
        return PrivacyScanResult(
            sensitive=bool(categories),
            categories=tuple(categories),
            redacted_text=cleaned_redacted,
            explicit_private_tag=explicit_private,
        )

    def scan_messages(self, messages: Sequence[ChatMessage]) -> PrivacyScanResult:
        """Scan messages for secrets, financial/PII patterns, and `[private]` tags."""
        all_cats: list[str] = []
        redacted_parts: list[str] = []
        explicit_private = False

        for msg in messages:
            res = self.scan_text(msg.content)
            if res.explicit_private_tag:
                explicit_private = True
            for cat in res.categories:
                if cat not in all_cats:
                    all_cats.append(cat)
            if msg.role == "user":
                redacted_parts.append(res.redacted_text)

        preview = "\n".join(part for part in redacted_parts if part)
        return PrivacyScanResult(
            sensitive=bool(all_cats),
            categories=tuple(all_cats),
            redacted_text=preview,
            explicit_private_tag=explicit_private,
        )

    def redact_messages(self, messages: Sequence[ChatMessage]) -> list[ChatMessage]:
        """Return a new list of `ChatMessage` objects with all sensitive tokens scrubbed."""
        from sushi.core.router import ChatMessage as _ChatMessage

        out: list[ChatMessage] = []
        for msg in messages:
            res = self.scan_text(msg.content)
            out.append(
                _ChatMessage(
                    role=msg.role,
                    content=res.redacted_text,
                    has_image=msg.has_image,
                    has_audio=msg.has_audio,
                    images=msg.images,
                )
            )
        return out
