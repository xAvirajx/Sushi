"""Deterministic pre-dispatch Privacy & PII Router Guard for Project Sushi."""

from __future__ import annotations

import base64
import binascii
import json
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from sushi.core.redaction import (
    _EXTRA_TOKEN_PREFIX_RE,
    _URL_USERINFO_RE,
    REDACTED,
)

if TYPE_CHECKING:
    from sushi.core.router import ChatMessage

_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
_DYNAMIC_BLOCK_RE = re.compile(r"<dynamic_context>[\s\S]*?</dynamic_context>\s*", re.IGNORECASE)
_PRIVATE_TAG_RE = re.compile(r"\[private\]", re.IGNORECASE)
_GOOGLE_KEY_RE = re.compile(r"\bAIza\s*[0-9A-Za-z_-]{8,}\b")
_GROQ_KEY_RE = re.compile(r"\bgsk_\s*[0-9A-Za-z_-]{8,}\b")
_OPENAI_KEY_RE = re.compile(r"\bsk-(?:proj-|or-v1-)?\s*[0-9A-Za-z_-]{16,}\b")
_NVIDIA_KEY_RE = re.compile(r"\bnvapi-\s*[0-9A-Za-z_-]{8,}\b")
_AWS_KEY_RE = re.compile(r"\b(?:AKIA|ASIA|AROA|AIDA)[0-9A-Z]{16}\b")
_GITHUB_KEY_RE = re.compile(
    r"\b(?:(?:ghp|gho|ghu|ghs|ghr)_[0-9A-Za-z]{16,}|github_pat_[0-9A-Za-z_]{20,})\b"
)
_JWT_RE = re.compile(r"\beyJ[0-9A-Za-z_-]{8,}\.[0-9A-Za-z_-]{8,}\.[0-9A-Za-z_-]{8,}\b")
_ENV_KEY_RE = re.compile(
    r"(?i)(?:(?<=^)|(?<=[\s,;]))"
    r"([A-Za-z][A-Za-z0-9_]*(?:KEY|SECRET|TOKEN|PASS(?:WORD)?|PWD|AUTH|CREDENTIAL)[A-Za-z0-9_]*\s*=\s*['\"]?)"
    r"([^\s'\",;#]{4,})"
)
_BEARER_RE = re.compile(r"(?i)(\bBearer\s+)([A-Za-z0-9._~+/=-]{8,})")
_PEM_RE = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----[\s\S]*?-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"
    r"|-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"
)
_PASSWORD_RE = re.compile(
    r"(?i)\b((?:password|passwd|pwd|passcode|pin)\s*(?:[:=]|is)\s*['\"]?)([^\s'\",;]{4,})"
)
_INDIAN_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b", re.IGNORECASE)
_SPLIT_INDIAN_PAN_RE = re.compile(
    r"\b(?:[A-Za-z][\s\u200b-\u200d-]*){5}(?:[0-9][\s\u200b-\u200d-]*){4}[A-Za-z]\b"
)
_INDIAN_AADHAAR_RE = re.compile(r"\b[2-9][0-9]{3}[\s-]?[0-9]{4}[\s-]?[0-9]{4}\b")
_INDIAN_IFSC_RE = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b", re.IGNORECASE)
_BANK_ACCOUNT_RE = re.compile(
    r"(?i)\b((?:bank\s+)?(?:account\s*(?:no\.?|number|#)|a/c|acct)\s*(?:[:=#-]|\bis\b)\s*)(\d{9,18})\b"
)
_CARD_CANDIDATE_RE = re.compile(r"(?<![0-9a-fA-F])(?:\d(?:[ -]?\d){12,18})(?![0-9a-fA-F])")
_SYNTHETIC_NONCE_ATTR_RE = re.compile(
    r'<(?:task_context|untrusted_evidence)\s+nonce="([0-9a-fA-F]{8,64})"'
    r'(?:\s+source="[a-zA-Z0-9_.-]{1,32}")?>'
)
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_OPAQUE_TOKEN_RE = re.compile(r"\b[A-Za-z0-9_+/=-]{24,}\b")
_PCT_TOKEN_RE = re.compile(r"[^\s'\"<>]*%[0-9A-Fa-f]{2}[^\s'\"<>]*")
_B64_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/_-]{12,}={0,2}(?![A-Za-z0-9+/=_-])")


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


def _normalize_for_scan(text: str) -> str:
    nfkc = unicodedata.normalize("NFKC", text)
    return _ZERO_WIDTH_RE.sub("", nfkc)


def _try_decode_base64_utf8(token: str) -> str | None:
    if len(token) < 12 or token == REDACTED:
        return None
    pad = "=" * (-len(token) % 4)
    raw = (token + pad).encode("ascii", errors="ignore")
    for fn in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            decoded_bytes = fn(raw)
        except (binascii.Error, ValueError):
            continue
        if len(decoded_bytes) < 6:
            continue
        try:
            decoded = decoded_bytes.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if decoded and all(ch.isprintable() or ch in "\r\n\t" for ch in decoded):
            return decoded
    return None


class PrivacyRouterGuard:
    """Sub-millisecond deterministic PII/secret classifier and redactor."""

    def _scan_plain(self, raw_text: str, *, include_opaque: bool = True) -> PrivacyScanResult:
        categories: list[str] = []

        def _add(cat: str) -> None:
            if cat not in categories:
                categories.append(cat)

        out = _normalize_for_scan(raw_text)
        explicit_private = False
        if _PRIVATE_TAG_RE.search(out):
            explicit_private = True
            _add("explicit_private_tag")
            out = _PRIVATE_TAG_RE.sub("", out)

        if _PEM_RE.search(out):
            _add("private_key")
            out = _PEM_RE.sub(REDACTED, out)

        if _URL_USERINFO_RE.search(out):
            _add("dsn_credential")
            out = _URL_USERINFO_RE.sub(rf"\1{REDACTED}\3", out)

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

        if _JWT_RE.search(out):
            _add("jwt_token")
            out = _JWT_RE.sub(REDACTED, out)
        elif _EXTRA_TOKEN_PREFIX_RE.search(out):
            _add("api_token")
            out = _EXTRA_TOKEN_PREFIX_RE.sub(REDACTED, out)

        if _BEARER_RE.search(out):
            _add("bearer_token")
            out = _BEARER_RE.sub(rf"\1{REDACTED}", out)

        if _PASSWORD_RE.search(out):
            _add("password")
            out = _PASSWORD_RE.sub(rf"\1{REDACTED}", out)

        if _ENV_KEY_RE.search(out):
            _add("env_secret")
            out = _ENV_KEY_RE.sub(rf"\1{REDACTED}", out)

        ignored_card_spans: list[tuple[int, int]] | None = None

        def _is_ignored_card_span(start: int, end: int) -> bool:
            nonlocal ignored_card_spans
            if ignored_card_spans is None:
                ignored_card_spans = [
                    *[m.span(1) for m in _SYNTHETIC_NONCE_ATTR_RE.finditer(out)],
                    *[m.span(0) for m in _UUID_RE.finditer(out)],
                ]
            return any(s <= start and end <= e for s, e in ignored_card_spans)

        def _replace_card(match: re.Match[str]) -> str:
            raw = match.group(0)
            digits = "".join(ch for ch in raw if ch.isdigit())
            if _is_valid_luhn(digits) and not _is_ignored_card_span(match.start(), match.end()):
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

        def _replace_split_pan(match: re.Match[str]) -> str:
            collapsed = re.sub(r"[\s\u200b-\u200d-]+", "", match.group(0))
            if _INDIAN_PAN_RE.fullmatch(collapsed):
                _add("indian_pan")
                return REDACTED
            return match.group(0)

        out = _SPLIT_INDIAN_PAN_RE.sub(_replace_split_pan, out)

        if _INDIAN_IFSC_RE.search(out):
            _add("indian_ifsc")
            out = _INDIAN_IFSC_RE.sub(REDACTED, out)

        if _INDIAN_AADHAAR_RE.search(out):
            _add("indian_aadhaar")
            out = _INDIAN_AADHAAR_RE.sub(REDACTED, out)

        if include_opaque:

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

        plain_res = self._scan_plain(text, include_opaque=False)
        categories = list(plain_res.categories)
        out = plain_res.redacted_text
        explicit_private = plain_res.explicit_private_tag

        def _merge(cats: Sequence[str]) -> None:
            for c in cats:
                if c not in categories:
                    categories.append(c)

        # URL percent-decoding scan: detect & redact encoded secrets before token entropy check
        if "%" in out:

            def _replace_pct(match: re.Match[str]) -> str:
                tok = match.group(0)
                decoded = unquote(tok)
                if decoded == tok:
                    return tok
                sub = self._scan_plain(decoded, include_opaque=True)
                if sub.sensitive:
                    _merge(sub.categories)
                    return REDACTED
                return tok

            out = _PCT_TOKEN_RE.sub(_replace_pct, out)

        # Base64-decoding scan: unwrap encoded credentials/PII before high-entropy replacement
        def _replace_b64(match: re.Match[str]) -> str:
            tok = match.group(0)
            decoded = _try_decode_base64_utf8(tok)
            if decoded is None:
                return tok
            sub = self._scan_plain(decoded, include_opaque=False)
            if sub.sensitive:
                _merge(sub.categories)
                return REDACTED
            return tok

        out = _B64_TOKEN_RE.sub(_replace_b64, out)

        # Final high-entropy opaque token check on remaining tokens
        def _replace_opaque_final(match: re.Match[str]) -> str:
            tok = match.group(0)
            if tok == REDACTED:
                return tok
            if _is_high_entropy_secret(tok):
                _merge(("high_entropy_secret",))
                return REDACTED
            return tok

        out = _OPAQUE_TOKEN_RE.sub(_replace_opaque_final, out)

        return PrivacyScanResult(
            sensitive=bool(categories),
            categories=tuple(categories),
            redacted_text=out,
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
                user_only = _DYNAMIC_BLOCK_RE.sub("", res.redacted_text).strip()
                if user_only:
                    redacted_parts.append(user_only)

        preview = "\n".join(redacted_parts)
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
