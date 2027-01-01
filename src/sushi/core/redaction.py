"""Zero-dependency secret redaction, root logging filter, and child-env scrubbing."""

from __future__ import annotations

import logging
import os
import re
import threading
from collections.abc import Mapping, Sequence
from typing import Any

REDACTED = "[REDACTED]"
MIN_LITERAL_SECRET_LEN = 8

SAFE_CHILD_ENV_KEYS: frozenset[str] = frozenset(
    {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "TEMP",
        "TMP",
        "TMPDIR",
        "HOME",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "NO_PROXY",
        "no_proxy",
    }
)

_CONFIG_SECRET_ATTRS: tuple[str, ...] = (
    "app_secret",
    "gemini_api_key",
    "gemini_api_key_2",
    "gemini_api_key_3",
    "anthropic_api_key",
    "openai_api_key",
    "own_server_api_key",
    "oauth_access_token",
    "groq_api_key",
    "openrouter_api_key",
    "nvidia_nim_api_key",
    "cloudflare_api_token",
    "aws_bearer_token_bedrock",
    "relay_secret",
    "ntfy_topic",
    "local_trigger_secret",
    "twilio_auth_token",
    "callmebot_telegram_user",
    "azure_foundry_api_key",
    "split_secret",
    "whatsapp_agent_platform_token",
    "whatsapp_cloud_access_token",
    "whatsapp_app_secret",
    "whatsapp_verify_token",
    "mailgun_api_key",
    "mailgun_webhook_signing_key",
    "spotify_client_secret",
    "spotify_refresh_token",
    "render_api_key",
    "mcp_token",
)

_NTFY_URL_RE = re.compile(
    r"(https?://[^/\s\"'?#]*ntfy[^/\s\"'?#]*/)([^/\s\"'?#]+)",
    re.IGNORECASE,
)
_AUTH_BEARER_RE = re.compile(
    r"(?i)(['\"]?Authorization['\"]?\s*[:=]\s*['\"]?(?:Bearer|Basic)\s+)([^\s\"',;}]+)"
)
_BARE_BEARER_RE = re.compile(
    r"(?i)(\bBearer\s+)([A-Za-z0-9._~+/=-]{8,})"
)
_API_HEADER_RE = re.compile(
    r"(?i)(['\"]?(?:x-goog-api-key|x-api-key)['\"]?\s*[:=]\s*['\"]?)([^\s\"',;}]+)"
)
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:api_?key|key|token|secret|access_token)=)([^&\s\"'#]+)"
)
CALLMEBOT_PARAM_RE = re.compile(
    r"(?i)([?&](?:user|text)=)([^&\s\"'#]+)"
)
_KNOWN_TOKEN_PREFIX_RE = re.compile(
    r"\b(?:"
    r"AIza[0-9A-Za-z_-]{8,}"
    r"|gsk_[0-9A-Za-z_-]{8,}"
    r"|sk-or-v1-[0-9A-Za-z_-]{8,}"
    r"|nvapi-[0-9A-Za-z_-]{8,}"
    r"|ABSK[A-Za-z0-9+/=]{16,}"
    r"|sk-[0-9A-Za-z_-]{20,}"
    r")"
)
_PEM_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----[\s\S]*?-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"
    r"|-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"
)
_URL_USERINFO_RE = re.compile(
    r"((?:https?|postgres(?:ql)?|mysql|redis|mongodb(?:\+srv)?|amqp|ftp)://[^:\s/@]+:)([^@\s/]+)(@)",
    re.IGNORECASE,
)
_EXTRA_TOKEN_PREFIX_RE = re.compile(
    r"\b(?:"
    r"(?:ghp|gho|ghu|ghs|ghr)_[0-9A-Za-z]{16,}"
    r"|github_pat_[0-9A-Za-z_]{20,}"
    r"|(?:AKIA|ASIA|AROA|AIDA)[0-9A-Z]{16}"
    r"|xox[baprs]-[0-9A-Za-z-]{10,}"
    r"|eyJ[0-9A-Za-z_-]{8,}\.[0-9A-Za-z_-]{8,}\.[0-9A-Za-z_-]{8,}"
    r")\b"
)
_ENV_ASSIGN_SECRET_RE = re.compile(
    r"(?im)^(\s*(?:[A-Z][A-Z0-9_]*(?:KEY|SECRET|TOKEN|PASS(?:WORD)?|PWD|AUTH|CREDENTIAL)[A-Z0-9_]*|DATABASE_URL|REDIS_URL)\s*=\s*['\"]?)([^\r\n'\"#\s]+)"
)
_INLINE_CRED_RE = re.compile(
    r"(?i)\b((?:password|passwd|pwd|otp|passcode)\s*(?:[:=]|is)\s*['\"]?)([^\s'\",;]{4,})"
)

_EXCEPTION_FORMATTER = logging.Formatter()
_FILTER_LOCK = threading.RLock()
_INSTALLED_FILTER: SecretRedactionFilter | None = None


def collect_configured_secrets(config: Any) -> tuple[str, ...]:
    """Extract configured runtime secret strings (`len >= 8`) from a config-like object."""
    if config is None:
        return ()
    seen: list[str] = []
    for attr in _CONFIG_SECRET_ATTRS:
        raw = getattr(config, attr, "")
        if isinstance(raw, str):
            cleaned = raw.strip()
            if len(cleaned) >= MIN_LITERAL_SECRET_LEN and cleaned not in seen:
                seen.append(cleaned)
    return tuple(seen)


def _gather_secrets(
    extra_secrets: Sequence[str] = (),
    config: Any | None = None,
) -> tuple[str, ...]:
    merged: list[str] = list(collect_configured_secrets(config))
    for item in extra_secrets:
        if isinstance(item, str):
            cleaned = item.strip()
            if len(cleaned) >= MIN_LITERAL_SECRET_LEN and cleaned not in merged:
                merged.append(cleaned)
    merged.sort(key=len, reverse=True)
    return tuple(merged)


def redact_secrets(
    text: str,
    *,
    extra_secrets: Sequence[str] = (),
    config: Any | None = None,
) -> str:
    """Scrub configured secrets, ntfy topic URLs, Bearer/query tokens, and key prefixes."""
    if not text:
        return text

    out = text

    if config is not None:
        topic = str(getattr(config, "ntfy_topic", "") or "").strip()
        server = str(getattr(config, "ntfy_server", "") or "").strip().rstrip("/")
        if topic and server:
            out = out.replace(f"{server}/{topic}", f"{server}/{REDACTED}")

    out = _NTFY_URL_RE.sub(rf"\1{REDACTED}", out)
    out = _URL_USERINFO_RE.sub(rf"\1{REDACTED}\3", out)
    out = _AUTH_BEARER_RE.sub(rf"\1{REDACTED}", out)
    out = _BARE_BEARER_RE.sub(rf"\1{REDACTED}", out)
    out = _API_HEADER_RE.sub(rf"\1{REDACTED}", out)
    out = _QUERY_SECRET_RE.sub(rf"\1{REDACTED}", out)
    if "callmebot.com" in out.lower():
        out = CALLMEBOT_PARAM_RE.sub(rf"\1{REDACTED}", out)
    out = _PEM_PRIVATE_KEY_RE.sub(REDACTED, out)
    out = _ENV_ASSIGN_SECRET_RE.sub(rf"\1{REDACTED}", out)
    out = _INLINE_CRED_RE.sub(rf"\1{REDACTED}", out)
    out = _KNOWN_TOKEN_PREFIX_RE.sub(REDACTED, out)
    out = _EXTRA_TOKEN_PREFIX_RE.sub(REDACTED, out)

    for secret in _gather_secrets(extra_secrets=extra_secrets, config=config):
        if secret in out:
            out = out.replace(secret, REDACTED)

    return out


def redact_value(
    value: Any,
    *,
    extra_secrets: Sequence[str] = (),
    config: Any | None = None,
) -> Any:
    """Recursively redact secrets inside nested strings, dicts, lists, and tuples."""
    if isinstance(value, str):
        return redact_secrets(value, extra_secrets=extra_secrets, config=config)
    if isinstance(value, dict):
        return {
            k: redact_value(v, extra_secrets=extra_secrets, config=config)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact_value(item, extra_secrets=extra_secrets, config=config) for item in value]
    if isinstance(value, tuple):
        return tuple(
            redact_value(item, extra_secrets=extra_secrets, config=config) for item in value
        )
    return value


def scrub_child_env(
    environ: Mapping[str, str] | None = None,
    *,
    extra_allowed: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return a minimal safe environment dict stripping SUSHI_*, API keys, and loader vars."""
    source = os.environ if environ is None else environ
    scrubbed = {
        k: v
        for k, v in source.items()
        if k in SAFE_CHILD_ENV_KEYS and isinstance(v, str) and "\x00" not in v
    }
    if extra_allowed:
        for k, v in extra_allowed.items():
            if isinstance(v, str) and "\x00" not in v:
                scrubbed[k] = v
    return scrubbed


class SecretRedactionFilter(logging.Filter):
    """Stdlib `logging.Filter` scrubbing secrets from log messages, args, and exceptions."""

    def __init__(
        self,
        secrets: Sequence[str] = (),
        *,
        config: Any | None = None,
    ) -> None:
        super().__init__()
        self._lock = threading.RLock()
        self._secrets: list[str] = []
        self._configs: list[Any] = []
        self.configure(extra_secrets=secrets, config=config)

    def configure(
        self,
        *,
        config: Any | None = None,
        extra_secrets: Sequence[str] = (),
    ) -> None:
        """Register additional runtime config or secret strings on this filter."""
        with self._lock:
            if config is not None and config not in self._configs:
                self._configs.append(config)
            for item in extra_secrets:
                if isinstance(item, str):
                    cleaned = item.strip()
                    if len(cleaned) >= MIN_LITERAL_SECRET_LEN and cleaned not in self._secrets:
                        self._secrets.append(cleaned)

    def _scrub_text(self, text: str) -> str:
        with self._lock:
            configs = tuple(self._configs)
            extras = list(self._secrets)
        out = text
        for cfg in configs:
            out = redact_secrets(out, extra_secrets=extras, config=cfg)
        if not configs:
            out = redact_secrets(out, extra_secrets=extras)
        return out

    def _scrub_args(self, args: Any) -> Any:
        if isinstance(args, str):
            return self._scrub_text(args)
        if isinstance(args, tuple):
            return tuple(self._scrub_args(item) for item in args)
        if isinstance(args, list):
            return [self._scrub_args(item) for item in args]
        if isinstance(args, dict):
            return {k: self._scrub_args(v) for k, v in args.items()}
        return args

    def filter(self, record: logging.LogRecord) -> bool:
        """Scrub record msg/args (plus boundary-spanning secrets), stack_info, and exc_info."""
        orig_msg = record.msg
        scrubbed_msg = (
            self._scrub_text(orig_msg)
            if isinstance(orig_msg, str)
            else self._scrub_text(str(orig_msg))
        )
        scrubbed_args = self._scrub_args(record.args) if record.args else record.args
        record.msg = scrubbed_msg
        record.args = scrubbed_args

        is_uvicorn_access = (
            record.name == "uvicorn.access"
            and isinstance(scrubbed_args, tuple)
            and len(scrubbed_args) == 5
        )
        if scrubbed_args and not is_uvicorn_access:
            try:
                pre_render = scrubbed_msg % scrubbed_args
            except (TypeError, ValueError):
                pre_render = ""
            if pre_render:
                post_render = self._scrub_text(pre_render)
                if post_render != pre_render:
                    record.msg = post_render
                    record.args = None

        if record.stack_info:
            record.stack_info = self._scrub_text(str(record.stack_info))
        if record.exc_info and not record.exc_text:
            record.exc_text = self._scrub_text(
                _EXCEPTION_FORMATTER.formatException(record.exc_info)
            )
        return True


def install_root_redaction_filter(
    config: Any | None = None,
    *,
    extra_secrets: Sequence[str] = (),
) -> SecretRedactionFilter:
    """Attach (or update) a single `SecretRedactionFilter` on root, uvicorn, and fastapi loggers."""
    global _INSTALLED_FILTER
    with _FILTER_LOCK:
        if _INSTALLED_FILTER is None:
            _INSTALLED_FILTER = SecretRedactionFilter(extra_secrets, config=config)
        else:
            _INSTALLED_FILTER.configure(config=config, extra_secrets=extra_secrets)

        targets: list[logging.Logger] = [
            logging.getLogger(),
            logging.getLogger("uvicorn"),
            logging.getLogger("uvicorn.error"),
            logging.getLogger("uvicorn.access"),
            logging.getLogger("fastapi"),
            logging.getLogger("httpx"),
            logging.getLogger("httpcore"),
        ]
        for target_logger in targets:
            if _INSTALLED_FILTER not in target_logger.filters:
                target_logger.addFilter(_INSTALLED_FILTER)
            for handler in target_logger.handlers:
                if _INSTALLED_FILTER not in handler.filters:
                    handler.addFilter(_INSTALLED_FILTER)
        return _INSTALLED_FILTER
