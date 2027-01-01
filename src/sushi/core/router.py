"""Verified late-2026 free LLM fallback router for Project Sushi."""

from __future__ import annotations

import asyncio
import contextvars
import email.utils
import json
import logging
import math
import random
import re
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

import httpx

from sushi.core.config import (
    DEFAULT_LMSTUDIO_BASE_URL,
    DEFAULT_OLLAMA_BASE_URL,
    BannedModelError,
    OverflowProviderConfig,
    SushiConfig,
    validate_model_allowed,
)
from sushi.core.privacy_guard import (
    CloudFallbackBlockedError,
    PrivacyBlockedError,
    PrivacyRouterGuard,
    is_azure_foundry_configured,
    is_cloud_provider,
    is_cloudflare_configured,
    is_local_llm_configured,
    is_loopback_http_url,
    is_own_server_configured,
)
from sushi.core.redaction import redact_secrets

if TYPE_CHECKING:
    from sushi.core.honeytoken import HoneytokenScanner

logger = logging.getLogger(__name__)

COOLDOWN_SECONDS = 60.0
GEMINI_429_RETRY_MIN_S = 3.0
GEMINI_429_RETRY_MAX_S = 8.0
LAST_RESORT_429_RETRY_MAX_S = 16.0
GROQ_QWEN_MAX_EST_TOKENS = 3200
GROQ_OLDER_TOOL_RESULT_MAX_CHARS = 300
GROQ_LATEST_TOOL_RESULT_MAX_CHARS = 2000
GROQ_OLDER_ASSISTANT_MAX_CHARS = 200
HIGHER_TPM_PROVIDERS: frozenset[str] = frozenset(
    {"gemini", "openrouter", "nvidia_nim", "openai"}
)
_RETRY_DELAY_RE = re.compile(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', re.IGNORECASE)
_RETRY_IN_TEXT_RE = re.compile(r"retry\s+in\s+(\d+(?:\.\d+)?)\s*s", re.IGNORECASE)
_DAILY_QUOTA_RE = re.compile(
    r"perday|per[\s_-]*day|daily[\s_-]*quota|requests[\s_-]*per[\s_-]*day",
    re.IGNORECASE,
)
_BURST_429_RE = re.compile(
    r"resource_exhausted|perminute|per[\s_-]*minute|rate[\s_-]*limit|\brpm\b|\btpm\b|"
    r"too\s+many\s+requests|burst",
    re.IGNORECASE,
)
_UNTRUSTED_BLOCK_RE = re.compile(
    r'<untrusted_evidence\b([^>]*)>\s*(.*?)\s*</untrusted_evidence>',
    re.DOTALL | re.IGNORECASE,
)
_ANTI_HALLUCINATION_PREFIX = "ANTI-HALLUCINATION CHECK:"
FAST_TTFB_TIMEOUT_SECONDS = 6.0
REASONING_TTFB_TIMEOUT_SECONDS = 12.0
FAST_TOTAL_STREAM_TIMEOUT_SECONDS = 25.0
REASONING_TOTAL_STREAM_TIMEOUT_SECONDS = 45.0
FAST_TIMEOUT_SECONDS = 20.0
REASONING_TIMEOUT_SECONDS = 45.0
FAST_RETRY_BACKOFF_MIN_S = 0.08
FAST_RETRY_BACKOFF_MAX_S = 0.28
ERGO_INPUT_USD_PER_1K = 0.001
ERGO_OUTPUT_USD_PER_1K = 0.004
_DATA_IMAGE_URI_RE = re.compile(r"data:image/[a-z0-9.+-]+;base64,", re.IGNORECASE)
_DATA_AUDIO_URI_RE = re.compile(r"data:audio/[a-z0-9.+-]+;base64,", re.IGNORECASE)
_THOUGHT_TAG_RE = re.compile(
    r"<(?:thought|think)\b[^>]*>.*?</(?:thought|think)>",
    re.DOTALL | re.IGNORECASE,
)
_THOUGHT_OPEN_TAGS = ("<thought", "<think")
_THOUGHT_CLOSE_TAGS = ("</thought>", "</think>")


def strip_thought_blocks(text: str) -> str:
    """Remove inline `<thought>...</thought>` / `<think>...</think>` blocks from prose."""
    if not text or "<" not in text:
        return text
    cleaned = _THOUGHT_TAG_RE.sub("", text)
    # Strip any trailing unclosed thought tag if the model cut off mid-thought
    low = cleaned.lower()
    for tag in _THOUGHT_OPEN_TAGS:
        idx = low.find(tag)
        if idx != -1 and (len(low) == idx + len(tag) or low[idx + len(tag)] in " >\n\r\t"):
            cleaned = cleaned[:idx]
            low = cleaned.lower()
    return cleaned


class StreamingThoughtStripper:
    """Stateful streaming filter removing `<thought>/<think>` blocks across chunk boundaries."""

    def __init__(self) -> None:
        self._buf = ""
        self._in_thought = False
        self._close_tag = ""

    def feed(self, delta: str) -> tuple[str, str]:
        """Return `(visible_text, stripped_thought_text)` emitted so far."""
        if not delta:
            return "", ""
        self._buf += delta
        visible_parts: list[str] = []
        thought_parts: list[str] = []
        while self._buf:
            low = self._buf.lower()
            if self._in_thought:
                end_idx = low.find(self._close_tag)
                if end_idx == -1:
                    keep = len(self._close_tag) - 1
                    if len(self._buf) > keep:
                        thought_parts.append(self._buf[:-keep])
                        self._buf = self._buf[-keep:]
                    break
                thought_parts.append(self._buf[:end_idx])
                self._buf = self._buf[end_idx + len(self._close_tag) :]
                self._in_thought = False
                self._close_tag = ""
                continue

            next_open = -1
            matched_tag = ""
            for tag in _THOUGHT_OPEN_TAGS:
                idx = low.find(tag)
                if idx != -1 and (next_open == -1 or idx < next_open):
                    next_open = idx
                    matched_tag = tag
            if next_open == -1:
                lt_idx = self._buf.rfind("<")
                if lt_idx != -1:
                    tail_low = low[lt_idx:]
                    if any(t.startswith(tail_low) for t in _THOUGHT_OPEN_TAGS):
                        visible_parts.append(self._buf[:lt_idx])
                        self._buf = self._buf[lt_idx:]
                        break
                visible_parts.append(self._buf)
                self._buf = ""
                break

            visible_parts.append(self._buf[:next_open])
            after_name = next_open + len(matched_tag)
            if after_name >= len(self._buf):
                self._buf = self._buf[next_open:]
                break
            gt_idx = self._buf.find(">", after_name)
            if gt_idx == -1:
                # Could be a tag with attributes still streaming, or plain '<think...' prose
                if self._buf[after_name] in " \t\r\n":
                    self._buf = self._buf[next_open:]
                    break
                # Not a <thought>/<think> tag (e.g. "<thinking_about>")
                visible_parts.append(self._buf[next_open:after_name])
                self._buf = self._buf[after_name:]
                continue
            self._in_thought = True
            self._close_tag = "</thought>" if matched_tag == "<thought" else "</think>"
            self._buf = self._buf[gt_idx + 1 :]
        return "".join(visible_parts), "".join(thought_parts)

    def flush(self) -> tuple[str, str]:
        """Flush buffered remainder at stream end without leaking open `<thought>` content."""
        rem = self._buf
        self._buf = ""
        if not rem:
            return "", ""
        if self._in_thought:
            self._in_thought = False
            self._close_tag = ""
            return "", rem
        low = rem.lower()
        if any(low.startswith(t) for t in _THOUGHT_OPEN_TAGS):
            return "", rem
        return rem, ""


def _content_char_len(content: Any) -> int:
    if isinstance(content, str):
        return len(content)
    return len(json.dumps(content, ensure_ascii=False, default=str))


def _detect_modalities(
    messages: Sequence[ChatMessage],
    *,
    requires_vision: bool = False,
    requires_audio: bool = False,
) -> tuple[bool, bool]:
    needs_vision = requires_vision
    needs_audio = requires_audio
    for msg in messages:
        if msg.has_image or msg.images:
            needs_vision = True
        if msg.has_audio:
            needs_audio = True
        raw: Any = msg.content
        if isinstance(raw, str):
            if _DATA_IMAGE_URI_RE.search(raw):
                needs_vision = True
            if _DATA_AUDIO_URI_RE.search(raw):
                needs_audio = True
        elif isinstance(raw, Sequence):
            for part in raw:
                if isinstance(part, dict):
                    ptype = str(part.get("type", "")).strip().lower()
                    if ptype in {"image", "image_url", "input_image"} or "image_url" in part:
                        needs_vision = True
                    if ptype in {"audio", "input_audio"} or "input_audio" in part:
                        needs_audio = True
                    text_part = part.get("text")
                    if isinstance(text_part, str):
                        if _DATA_IMAGE_URI_RE.search(text_part):
                            needs_vision = True
                        if _DATA_AUDIO_URI_RE.search(text_part):
                            needs_audio = True
    return needs_vision, needs_audio


def _safe_nonneg_int(val: Any) -> int:
    if isinstance(val, bool):
        return 0
    if isinstance(val, (int, float)):
        return int(val) if math.isfinite(val) and val > 0 else 0
    if isinstance(val, str):
        try:
            parsed = int(val.strip())
        except ValueError:
            return 0
        return parsed if parsed > 0 else 0
    return 0


def _extract_bedrock_tokens(
    usage: Any, messages: Sequence[ChatMessage], output_text: str, *, streamed_chars: int = 0
) -> tuple[int, int]:
    est_in = max(1, sum(_content_char_len(m.content) for m in messages) // 4)
    char_count = len(output_text) if output_text else streamed_chars
    est_out = max(1, char_count // 4) if char_count > 0 else 0
    in_tok = 0
    out_tok = 0
    if isinstance(usage, dict):
        in_tok = _safe_nonneg_int(usage.get("prompt_tokens")) or _safe_nonneg_int(
            usage.get("input_tokens")
        )
        out_tok = _safe_nonneg_int(usage.get("completion_tokens")) or _safe_nonneg_int(
            usage.get("output_tokens")
        )
    return (in_tok if in_tok > 0 else est_in, out_tok if out_tok > 0 else est_out)


@dataclass(frozen=True, slots=True)
class ProviderCapabilities:
    """Modalities supported by a provider."""

    supports_vision: bool = False
    supports_audio: bool = False


_PROVIDER_CAPABILITIES: dict[str, ProviderCapabilities] = {
    "gemini": ProviderCapabilities(supports_vision=True, supports_audio=True),
    "openrouter": ProviderCapabilities(supports_vision=True, supports_audio=False),
    "groq": ProviderCapabilities(supports_vision=False, supports_audio=False),
    "nvidia_nim": ProviderCapabilities(supports_vision=False, supports_audio=False),
    "cloudflare": ProviderCapabilities(supports_vision=False, supports_audio=False),
    "bedrock": ProviderCapabilities(supports_vision=False, supports_audio=False),
    "azure_foundry": ProviderCapabilities(supports_vision=False, supports_audio=False),
    "openai": ProviderCapabilities(supports_vision=True, supports_audio=False),
    "chatgpt_oauth": ProviderCapabilities(supports_vision=True, supports_audio=False),
    "anthropic": ProviderCapabilities(supports_vision=True, supports_audio=False),
    "ollama": ProviderCapabilities(supports_vision=False, supports_audio=False),
    "lmstudio": ProviderCapabilities(supports_vision=False, supports_audio=False),
    "own_server": ProviderCapabilities(supports_vision=False, supports_audio=False),
}


def get_provider_capabilities(provider: str) -> ProviderCapabilities:
    """Return declared multimodal capabilities for `provider`."""
    return _PROVIDER_CAPABILITIES.get(
        provider.strip().lower(),
        ProviderCapabilities(supports_vision=False, supports_audio=False),
    )


class TaskProfile(StrEnum):
    """Supported routing profiles."""

    FAST = "fast"
    REASONING = "reasoning"
    CRITIC = "critic"


class RouterError(RuntimeError):
    """Base error for LLM routing failures."""


@dataclass(frozen=True, slots=True)
class ProviderFailure:
    """Structured diagnostic record for a single provider attempt."""

    provider: str
    model: str
    status_code: int | None
    reason: str


class RouterExhaustedError(RouterError):
    """Raised when every configured provider in a profile chain fails."""

    def __init__(self, profile: TaskProfile, failures: Sequence[ProviderFailure]) -> None:
        self.profile = profile
        self.failures = tuple(
            ProviderFailure(
                provider=f.provider,
                model=f.model,
                status_code=f.status_code,
                reason=redact_secrets(f.reason),
            )
            for f in failures
        )
        summary = "; ".join(
            f"{f.provider}:{f.model}[{f.status_code or 'err'}]={f.reason}"
            for f in self.failures
        )
        super().__init__(
            redact_secrets(f"All providers exhausted for profile '{profile.value}': {summary}")
        )


class MidStreamError(RouterError):
    """Raised when a streaming response fails after already emitting tokens."""

    def __init__(self, provider: str, model: str, reason: str) -> None:
        self.provider = provider
        self.model = model
        self.reason = reason
        super().__init__(f"Mid-stream failure on {provider}:{model}: {reason}")


@dataclass(frozen=True, slots=True)
class ImagePart:
    """Bounded inline image payload attached to a multimodal `ChatMessage`."""

    mime_type: Literal["image/png", "image/jpeg"]
    data_b64: str
    detail: Literal["low", "high"] = "high"


@dataclass(frozen=True, slots=True)
class ChatMessage:
    """Normalized chat message across all providers."""

    role: str
    content: str
    has_image: bool = False
    has_audio: bool = False
    images: tuple[ImagePart, ...] = ()


@dataclass(frozen=True, slots=True)
class ToolCall:
    """Structured native function/tool invocation returned by an LLM provider."""

    name: str
    args: dict[str, Any]
    id: str = ""


@dataclass(frozen=True, slots=True)
class RouterResponse:
    """Completed non-streaming LLM response."""

    text: str
    provider: str
    model: str
    latency_ms: float
    tool_calls: tuple[ToolCall, ...] = ()


@dataclass(frozen=True, slots=True)
class ModelHealthResult:
    """Diagnostic result returned by 'Test this model' health checks."""

    ok: bool
    provider: str
    model: str
    latency_ms: float
    message: str
    banned: bool = False
    discovered_models: tuple[str, ...] = ()
    rate_limited: bool = False
    error_code: str = ""


@dataclass(frozen=True, slots=True)
class StreamChunk:
    """Single streamed text (and optional thinking / native tool_calls) delta."""

    delta: str
    provider: str
    model: str
    thinking_delta: str = ""
    tool_calls: tuple[ToolCall, ...] = ()


@dataclass(frozen=True, slots=True)
class _Candidate:
    provider: str
    model: str
    api_key: str
    extra: str = ""
    is_overflow: bool = False
    extra_headers: tuple[tuple[str, str], ...] = ()


class OverflowProviderRegistry:
    """Configurable ₹0 OpenAI-compatible overflow registry triggered only on Gemini 429."""

    def __init__(self, initial: Sequence[OverflowProviderConfig] = ()) -> None:
        self._specs: list[OverflowProviderConfig] = []
        for spec in initial:
            self.register(spec)

    def register(self, spec: OverflowProviderConfig) -> None:
        validate_model_allowed(spec.model, provider=spec.name)
        self._specs = [s for s in self._specs if s.name != spec.name]
        self._specs.append(spec)

    def unregister(self, name: str) -> bool:
        before = len(self._specs)
        self._specs = [s for s in self._specs if s.name != name]
        return len(self._specs) < before

    def list_enabled(self) -> list[OverflowProviderConfig]:
        return [s for s in self._specs if s.enabled]


class _CandidateAttemptError(Exception):
    """Internal control-flow exception wrapping a single candidate failure."""

    def __init__(
        self,
        *,
        status_code: int | None,
        reason: str,
        retryable_transient: bool = False,
        rate_limited: bool = False,
        retry_after_s: float | None = None,
        is_burst_429: bool = False,
    ) -> None:
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason
        self.retryable_transient = retryable_transient
        self.rate_limited = rate_limited
        self.retry_after_s = retry_after_s
        self.is_burst_429 = is_burst_429


def _parse_retry_after_seconds(
    headers: httpx.Headers | None,
    *,
    now_dt: datetime,
) -> float | None:
    if headers is None:
        return None
    raw = str(headers.get("retry-after") or "").strip()
    if not raw:
        return None
    try:
        secs = float(raw)
        if math.isfinite(secs):
            return max(0.0, secs)
    except ValueError:
        pass
    try:
        parsed_dt = email.utils.parsedate_to_datetime(raw)
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=UTC)
        delta = (parsed_dt - now_dt.astimezone(UTC)).total_seconds()
        return max(0.0, delta) if math.isfinite(delta) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _parse_body_retry_delay_seconds(raw_body: str) -> float | None:
    if not raw_body:
        return None
    m = _RETRY_DELAY_RE.search(raw_body)
    if m:
        with_val = float(m.group(1))
        return max(0.0, with_val) if math.isfinite(with_val) else None
    m2 = _RETRY_IN_TEXT_RE.search(raw_body)
    if m2:
        with_val = float(m2.group(1))
        return max(0.0, with_val) if math.isfinite(with_val) else None
    return None


def _estimate_request_tokens(body: dict[str, Any]) -> int:
    payload = {
        "messages": body.get("messages", []),
    }
    if "tools" in body:
        payload["tools"] = body["tools"]
    serialized = json.dumps(payload, ensure_ascii=False, default=str)
    return max(1, (len(serialized) + 3) // 4)


def _profile_timeout(profile: TaskProfile) -> float:
    return REASONING_TIMEOUT_SECONDS if profile == TaskProfile.REASONING else FAST_TIMEOUT_SECONDS


def _profile_ttfb_timeout(profile: TaskProfile) -> float:
    return (
        REASONING_TTFB_TIMEOUT_SECONDS
        if profile == TaskProfile.REASONING
        else FAST_TTFB_TIMEOUT_SECONDS
    )


def _profile_stream_total_timeout(profile: TaskProfile) -> float:
    return (
        REASONING_TOTAL_STREAM_TIMEOUT_SECONDS
        if profile == TaskProfile.REASONING
        else FAST_TOTAL_STREAM_TIMEOUT_SECONDS
    )


def _build_complete_timeout(profile: TaskProfile) -> httpx.Timeout:
    if profile == TaskProfile.REASONING:
        return httpx.Timeout(
            REASONING_TIMEOUT_SECONDS,
            connect=REASONING_TTFB_TIMEOUT_SECONDS,
            read=REASONING_TIMEOUT_SECONDS,
            write=REASONING_TTFB_TIMEOUT_SECONDS,
            pool=REASONING_TTFB_TIMEOUT_SECONDS,
        )
    ttfb = FAST_TTFB_TIMEOUT_SECONDS
    return httpx.Timeout(FAST_TIMEOUT_SECONDS, connect=ttfb, read=ttfb, write=ttfb, pool=ttfb)


def _build_stream_timeout(profile: TaskProfile) -> httpx.Timeout:
    ttfb = _profile_ttfb_timeout(profile)
    total = _profile_stream_total_timeout(profile)
    return httpx.Timeout(total, connect=ttfb, read=ttfb, write=ttfb, pool=ttfb)


def _openai_endpoint(provider: str) -> str:
    endpoints = {
        "groq": "https://api.groq.com/openai/v1/chat/completions",
        "openrouter": "https://openrouter.ai/api/v1/chat/completions",
        "nvidia_nim": "https://integrate.api.nvidia.com/v1/chat/completions",
        "openai": "https://api.openai.com/v1/chat/completions",
        "chatgpt_oauth": "https://api.openai.com/v1/chat/completions",
    }
    if provider not in endpoints:
        raise RouterError(f"Unsupported OpenAI-compatible provider '{provider}'.")
    return endpoints[provider]


def _normalize_chat_completions_url(base_url: str, default_url: str) -> str:
    """Normalize custom OpenAI-compatible base URLs without double `/v1/v1`."""
    cleaned = base_url.strip().rstrip("/")
    if not cleaned:
        return default_url
    while "/v1/v1" in cleaned:
        cleaned = cleaned.replace("/v1/v1", "/v1")
    if cleaned.endswith("/chat/completions"):
        return cleaned
    if cleaned.endswith("/v1"):
        return f"{cleaned}/chat/completions"
    return f"{cleaned}/v1/chat/completions"


_PROVIDER_DISPLAY_NAMES: dict[str, str] = {
    "gemini": "Gemini",
    "groq": "Groq",
    "openrouter": "OpenRouter",
    "nvidia_nim": "NVIDIA NIM",
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "ollama": "Ollama",
    "lmstudio": "LM Studio",
    "own_server": "Custom server",
}


def _humanize_health_error(
    provider: str,
    status_code: int | None,
    raw_reason: str,
) -> tuple[str, str]:
    """Convert raw HTTP/transport exceptions into clean user-facing messages."""
    label = _PROVIDER_DISPLAY_NAMES.get(provider, provider.replace("_", " ").title())
    low = (raw_reason or "").lower()
    if status_code in {401, 403} or (
        provider == "gemini"
        and status_code == 400
        and any(tok in low for tok in ("api_key_invalid", "api key not valid", "invalid api key"))
    ):
        return (
            "Invalid API key — please double-check and try again.",
            "invalid_api_key",
        )
    if status_code == 429 or "rate limit" in low or "quota" in low or "resource_exhausted" in low:
        return (
            "Key is valid (currently rate-limited on free tier — saved!)",
            "rate_limited",
        )
    if status_code == 404 or "404 page not found" in low or "not found" in low:
        return (
            f"Couldn't find that model on {label} — try leaving the model blank.",
            "model_not_found",
        )
    if any(
        tok in low
        for tok in ("readtimeout", "connecttimeout", "timeout", "timed out", "pooltimeout")
    ):
        return (
            f"{label} took too long to respond — please try again in a moment.",
            "timeout",
        )
    if any(tok in low for tok in ("connecterror", "network", "dns", "connection refused")):
        return (
            f"Couldn't reach {label} right now — check your internet connection.",
            "network_error",
        )
    if status_code is not None and 500 <= status_code < 600:
        return (
            f"{label} is temporarily busy — please try again shortly.",
            "provider_busy",
        )
    return (
        f"Couldn't verify your {label} key right now — please double-check and try again.",
        "verification_failed",
    )


def _select_live_nim_model(
    requested: str, live_models: Sequence[str]
) -> str:
    """Pick requested model if live, else the best allowed chat model on NVIDIA NIM."""
    req = requested.strip()
    if req and req in live_models:
        return req
    preferred = (
        "qwen/qwen2.5-72b-instruct",
        "meta/llama-3.1-70b-instruct",
        "meta/llama-3.1-8b-instruct",
        "nvidia/llama-3.1-nemotron-70b-instruct",
    )
    for slug in preferred:
        if slug in live_models:
            return slug
    for mid in live_models:
        low = mid.lower()
        if any(tok in low for tok in ("instruct", "chat", "qwen", "llama")):
            return mid
    return live_models[0] if live_models else req


def _extract_anthropic_text(payload: dict[str, Any]) -> str:
    content = payload.get("content")
    if not isinstance(content, list) or not content:
        raise _CandidateAttemptError(status_code=None, reason="Empty Anthropic content")
    texts = [
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ]
    return "".join(texts)


def _build_anthropic_body(
    messages: Sequence[ChatMessage],
    *,
    model: str,
    stream: bool,
    temperature: float,
    max_tokens: int | None,
) -> dict[str, Any]:
    system_parts: list[str] = []
    chat_msgs: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "system":
            system_parts.append(msg.content)
        else:
            role = "assistant" if msg.role == "assistant" else "user"
            chat_msgs.append({"role": role, "content": msg.content})
    body: dict[str, Any] = {
        "model": model,
        "messages": chat_msgs or [{"role": "user", "content": ""}],
        "max_tokens": max_tokens if max_tokens is not None else 1024,
        "temperature": temperature,
        "stream": stream,
    }
    if system_parts:
        body["system"] = "\n\n".join(system_parts)
    return body


def _normalize_tool_specs(tools: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize OpenAI-style or flat tool definitions to `{name, description, parameters}`."""
    normalized: list[dict[str, Any]] = []
    for raw in tools:
        if not isinstance(raw, dict):
            continue
        fn = raw.get("function") if raw.get("type") == "function" else None
        spec = fn if isinstance(fn, dict) else raw
        name = str(spec.get("name") or "").strip()
        if not name:
            continue
        description = str(spec.get("description") or "").strip()
        params = spec.get("parameters")
        if not isinstance(params, dict):
            params = {"type": "object", "properties": {}}
        normalized.append(
            {
                "name": name,
                "description": description,
                "parameters": params,
            }
        )
    return normalized


_GEMINI_SCHEMA_TYPE_MAP: dict[str, str] = {
    "object": "OBJECT",
    "string": "STRING",
    "integer": "INTEGER",
    "number": "NUMBER",
    "boolean": "BOOLEAN",
    "array": "ARRAY",
}


def _to_gemini_schema(node: Any) -> Any:
    if isinstance(node, list):
        return [_to_gemini_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for k, v in node.items():
        if k == "type" and isinstance(v, str):
            out[k] = _GEMINI_SCHEMA_TYPE_MAP.get(v.strip().lower(), v.upper())
        elif k == "properties" and isinstance(v, dict):
            out[k] = {pk: _to_gemini_schema(pv) for pk, pv in v.items()}
        elif k == "items":
            out[k] = _to_gemini_schema(v)
        elif k == "additionalProperties":
            continue
        else:
            out[k] = v
    return out


def _tools_to_gemini(tools: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Serialize tool definitions into Gemini REST `functionDeclarations`."""
    decls: list[dict[str, Any]] = []
    for spec in _normalize_tool_specs(tools):
        decl: dict[str, Any] = {
            "name": spec["name"],
            "description": spec["description"],
            "parameters": _to_gemini_schema(spec["parameters"]),
        }
        decls.append(decl)
    return [{"functionDeclarations": decls}] if decls else []


def _tools_to_openai(tools: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Serialize tool definitions into OpenAI chat completions `tools` payload."""
    return [
        {
            "type": "function",
            "function": {
                "name": spec["name"],
                "description": spec["description"],
                "parameters": spec["parameters"],
            },
        }
        for spec in _normalize_tool_specs(tools)
    ]


_DYNAMIC_CTX_RE = re.compile(r"<dynamic_context>.*?</dynamic_context>", re.DOTALL | re.I)
_TOOL_PROTOCOL_LINE_RE = re.compile(r"(?m)^-?\s*tool_protocol:.*(?:\n|$)")


def _strip_dynamic_context_for_intent(text: str) -> str:
    return _DYNAMIC_CTX_RE.sub("", text).lower()


def _clip_chars(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    suffix = "...[compacted]"
    if max_chars <= len(suffix):
        return text[:max_chars]
    return text[: max_chars - len(suffix)] + suffix


def _summarize_tool_outcome_line(item: dict[str, Any]) -> str:
    tool = str(item.get("tool") or "tool").strip()
    ok = bool(item.get("ok"))
    if not ok:
        code = str(item.get("error_code") or "ERROR").strip()
        err = " ".join(str(item.get("error") or "").split())[:60]
        return f"- {tool}: FAIL ({code})" + (f" {err}" if err else "")
    raw_out = item.get("output")
    parsed_out: Any = raw_out
    if isinstance(raw_out, str):
        stripped = raw_out.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                parsed_out = json.loads(stripped)
            except ValueError:
                parsed_out = raw_out
    if isinstance(parsed_out, dict):
        tx_raw = str(
            parsed_out.get("transcript_text") or parsed_out.get("transcript") or ""
        ).strip()
        if tx_raw:
            tx_clean = " ".join(tx_raw.split())[:800]
            tx_title = " ".join(str(parsed_out.get("title") or "").split())[:50]
            tx_url = str(parsed_out.get("url") or "")[:60]
            return f"- {tool}: ok title={tx_title} url={tx_url} transcript_text={tx_clean}"
        if "url" in parsed_out:
            return f"- {tool}: ok url={str(parsed_out['url'])[:70]}"
        if isinstance(parsed_out.get("items"), list):
            return f"- {tool}: ok ({len(parsed_out['items'])} items)"
        if isinstance(parsed_out.get("results"), list):
            return f"- {tool}: ok ({len(parsed_out['results'])} results)"
        summary_s = " ".join(str(parsed_out.get("title") or parsed_out.get("status") or "").split())
        if summary_s:
            return f"- {tool}: ok {summary_s[:60]}"
        return f"- {tool}: ok keys={','.join(list(parsed_out.keys())[:4])}"
    if isinstance(parsed_out, list):
        return f"- {tool}: ok ({len(parsed_out)} items)"
    flat = " ".join(str(parsed_out or "").split())[:60]
    return f"- {tool}: ok" + (f" {flat}" if flat else "")


def _summarize_older_tool_result(
    content: str, *, max_chars: int = GROQ_OLDER_TOOL_RESULT_MAX_CHARS
) -> str:
    match = _UNTRUSTED_BLOCK_RE.search(content)
    inner = match.group(2).strip() if match else content.strip()
    lines: list[str] = []
    if inner.startswith("[") or inner.startswith("{"):
        try:
            parsed = json.loads(inner)
            items = parsed if isinstance(parsed, list) else [parsed]
            for entry in items:
                if isinstance(entry, dict) and "tool" in entry:
                    lines.append(_summarize_tool_outcome_line(entry))
        except ValueError:
            lines = []
    if lines:
        summary = "[tool_result summary]\n" + "\n".join(lines)
        effective_cap = max(max_chars, 1050) if "transcript_text=" in summary else max_chars
        return _clip_chars(summary, effective_cap)
    flat = " ".join(inner.split())
    return _clip_chars(f"[tool_result summary] {flat}", max_chars)


def _cap_latest_tool_result(
    content: str, *, max_chars: int = GROQ_LATEST_TOOL_RESULT_MAX_CHARS
) -> str:
    if len(content) <= max_chars:
        return content
    match = _UNTRUSTED_BLOCK_RE.search(content)
    if match:
        attrs = match.group(1)
        body = match.group(2).strip()
        open_tag = f"<untrusted_evidence{attrs}>\n"
        close_tag = "\n</untrusted_evidence>"
        overhead = len(open_tag) + len(close_tag)
        if overhead < max_chars:
            clipped_body = _clip_chars(body, max_chars - overhead)
            return f"{open_tag}{clipped_body}{close_tag}"
    return _clip_chars(content, max_chars)


def _compact_openai_messages_for_groq(
    messages: Sequence[ChatMessage],
    *,
    strip_tool_protocol: bool = True,
) -> list[dict[str, Any]]:
    """Aggressively compact ReAct history for low-TPM providers (Groq)."""
    raw_out = _build_openai_messages(messages)
    last_tool_idx = -1
    for idx, item in enumerate(raw_out):
        role = item.get("role")
        content = item.get("content")
        if role in {"user", "tool"} and isinstance(content, str) and "tool_result" in content:
            last_tool_idx = idx

    if last_tool_idx < 0:
        for item in raw_out:
            content = item.get("content")
            if strip_tool_protocol and item.get("role") == "system" and isinstance(content, str):
                item["content"] = _TOOL_PROTOCOL_LINE_RE.sub("", content).strip()
        return raw_out

    user_goal_idx = -1
    for idx in range(last_tool_idx):
        item = raw_out[idx]
        content = item.get("content")
        if (
            item.get("role") == "user"
            and isinstance(content, str)
            and "tool_result" not in content
            and not content.lstrip().startswith(_ANTI_HALLUCINATION_PREFIX)
        ):
            user_goal_idx = idx

    compacted: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_out):
        role = item.get("role")
        content = item.get("content")
        if role == "system":
            if strip_tool_protocol and isinstance(content, str):
                item["content"] = _TOOL_PROTOCOL_LINE_RE.sub("", content).strip()
            compacted.append(item)
            continue
        if user_goal_idx >= 0 and idx < user_goal_idx:
            # Drop stale pre-goal conversational turns to stay under Groq's tight ITPM cap.
            continue
        if not isinstance(content, str):
            compacted.append(item)
            continue
        if idx == last_tool_idx:
            item["content"] = _cap_latest_tool_result(
                content, max_chars=GROQ_LATEST_TOOL_RESULT_MAX_CHARS
            )
            compacted.append(item)
            continue
        if idx < last_tool_idx:
            if role in {"user", "tool"} and "tool_result" in content:
                item["content"] = _summarize_older_tool_result(
                    content, max_chars=GROQ_OLDER_TOOL_RESULT_MAX_CHARS
                )
            elif role == "assistant":
                item["content"] = _clip_chars(
                    " ".join(content.split()), GROQ_OLDER_ASSISTANT_MAX_CHARS
                )
        compacted.append(item)
    return compacted


def _compact_openai_tool(spec: dict[str, Any]) -> dict[str, Any]:
    fn = spec["function"]
    raw_params = fn.get("parameters") or {}
    props: dict[str, Any] = {}
    for pk, pv in (raw_params.get("properties") or {}).items():
        if isinstance(pv, dict):
            entry: dict[str, Any] = {"type": pv.get("type", "string")}
            if "items" in pv:
                entry["items"] = pv["items"]
            props[pk] = entry
    params: dict[str, Any] = {"type": "object", "properties": props}
    if raw_params.get("required"):
        params["required"] = raw_params["required"]
    return {
        "type": "function",
        "function": {
            "name": fn["name"],
            "description": str(fn.get("description") or "")[:40],
            "parameters": params,
        },
    }


def _select_compact_openai_tools(
    messages: Sequence[ChatMessage],
    openai_tools: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Keep intent-relevant compact tool schemas for strict free-tier TPM caps (e.g. Groq)."""
    if len(openai_tools) <= 10:
        return [_compact_openai_tool(t) for t in openai_tools]
    user_chunks = [
        _strip_dynamic_context_for_intent(m.content)
        for m in messages[-4:]
        if m.role in {"user", "tool"} and "tool_result" not in m.content
    ]
    if not user_chunks:
        user_chunks = [
            _strip_dynamic_context_for_intent(m.content)
            for m in messages
            if m.role == "user" and "tool_result" not in m.content
        ][-1:]
    haystack = "\n".join(user_chunks)
    is_yt_or_web = any(
        kw in haystack
        for kw in ("youtube", "short", "video", "transcript", "watch", "channel")
    )
    has_gui_intent = any(
        kw in haystack
        for kw in (
            "whatsapp",
            "spotify",
            "notepad",
            "calculator",
            "calc",
            "window",
            "desktop",
            "hotkey",
            "clipboard",
            "volume",
            "mute",
            "shell",
            "powershell",
            "theme",
            "mode",
            "workspace",
            "file",
            "folder",
        )
    )
    if is_yt_or_web and not has_gui_intent:
        selected: set[str] = {
            "youtube_search",
            "youtube_get_transcript",
            "browser_open_url",
            "browser_dom_snapshot",
            "browser_click",
            "browser_type",
            "browser_get_page_info",
            "browser_list_tabs",
            "browser_close_tab",
            "none",
        }
        for t in openai_tools:
            t_name = str(t["function"]["name"])
            if t_name.lower() in haystack:
                selected.add(t_name)
        out = [_compact_openai_tool(t) for t in openai_tools if t["function"]["name"] in selected]
        return out or [_compact_openai_tool(t) for t in openai_tools[:10]]

    selected = {
        "launch_app",
        "focus_window",
        "list_windows",
        "desktop_observe",
        "wait",
        "click",
        "type_text",
        "paste_text",
        "hotkey",
        "press_key",
        "none",
    }
    if any(kw in haystack for kw in ("theme", "accent", "cyber", "dark", "light", "glass")):
        selected.add("set_ui_theme")
    if "mode" in haystack or "drive" in haystack or "guide" in haystack:
        selected.add("set_execution_mode")
    intent_groups: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
        (
            ("youtube", "short", "video", "transcript", "watch", "channel"),
            (
                "youtube_search",
                "youtube_get_transcript",
                "browser_open_url",
                "browser_dom_snapshot",
                "browser_click",
                "browser_type",
                "browser_get_page_info",
                "browser_list_tabs",
                "browser_close_tab",
            ),
        ),
        (
            ("browser", "web", "url", "http", "chrome", "edge", "tab", "search", "site", "page"),
            (
                "browser_open_url",
                "browser_dom_snapshot",
                "browser_click",
                "browser_type",
                "browser_get_page_info",
                "browser_list_tabs",
                "browser_close_tab",
            ),
        ),
        (("cdp",), ("browser_cdp",)),
        (
            ("whatsapp", "message", "send", "chat"),
            ("whatsapp_desktop_send",),
        ),
        (
            ("shell", "powershell", "cmd", "approval"),
            ("run_shell",),
        ),
        (("clipboard", "copy"), ("read_clipboard", "write_clipboard")),
        (
            ("git", "github", "pr ", "pull request", "branch", "commit", "push", "repo"),
            ("github_action",),
        ),
        (("render", "deploy", "hosting"), ("render_deploy",)),
        (("build", "agy", "antigravity", "code"), ("antigravity_build",)),
        (("orchestra", "workflow", "phase"), ("run_orchestra_workflow",)),
        (
            ("volume", "mute", "unmute", "sound", "audio"),
            ("get_volume", "set_volume", "mute", "unmute"),
        ),
        (
            ("workspace", "file", "folder", "create", "delete", "remove"),
            ("list_workspace", "create_workspace_item", "delete_file"),
        ),
        (("memory", "remember", "fact", "note"), ("memory_save",)),
        (
            ("wispr", "dictat", "clipboard"),
            ("wispr_summarize", "read_clipboard", "write_clipboard"),
        ),
    )
    for keywords, tool_names in intent_groups:
        if any(kw in haystack for kw in keywords):
            selected.update(tool_names)
    for t in openai_tools:
        t_name = str(t["function"]["name"])
        if t_name.lower() in haystack:
            selected.add(t_name)
    out = [_compact_openai_tool(t) for t in openai_tools if t["function"]["name"] in selected]
    return out or [_compact_openai_tool(t) for t in openai_tools[:14]]


def _parse_tool_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return dict(raw_args)
    if isinstance(raw_args, str):
        stripped = raw_args.strip()
        if not stripped:
            return {}
        try:
            parsed = json.loads(stripped)
            return dict(parsed) if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def _extract_gemini_parts(payload: dict[str, Any]) -> tuple[str, tuple[ToolCall, ...]]:
    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise _CandidateAttemptError(status_code=None, reason="Empty Gemini candidates")
    first = candidates[0]
    content = first.get("content") if isinstance(first, dict) else None
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        raise _CandidateAttemptError(
            status_code=None, reason="Malformed Gemini candidate content"
        )
    texts: list[str] = []
    calls: list[ToolCall] = []
    for idx, p in enumerate(parts):
        if not isinstance(p, dict):
            continue
        if isinstance(p.get("text"), str) and not p.get("thought"):
            texts.append(p["text"])
        fc = p.get("functionCall")
        if isinstance(fc, dict):
            name = str(fc.get("name") or "").strip()
            if name:
                calls.append(
                    ToolCall(
                        name=name,
                        args=_parse_tool_args(fc.get("args")),
                        id=str(fc.get("id") or f"gemini-{idx}"),
                    )
                )
    return "".join(texts), tuple(calls)


def _extract_gemini_text(payload: dict[str, Any]) -> str:
    return _extract_gemini_parts(payload)[0]


def _extract_openai_result(payload: dict[str, Any]) -> tuple[str, tuple[ToolCall, ...]]:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise _CandidateAttemptError(status_code=None, reason="Empty OpenAI-style choices")
    first = choices[0]
    msg = first.get("message") if isinstance(first, dict) else None
    if not isinstance(msg, dict):
        raise _CandidateAttemptError(status_code=None, reason="Missing message object")
    raw_content = msg.get("content")
    text = raw_content if isinstance(raw_content, str) else ""
    calls: list[ToolCall] = []
    raw_calls = msg.get("tool_calls")
    if isinstance(raw_calls, list):
        for idx, tc in enumerate(raw_calls):
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function")
            if not isinstance(fn, dict):
                continue
            name = str(fn.get("name") or "").strip()
            if name:
                calls.append(
                    ToolCall(
                        name=name,
                        args=_parse_tool_args(fn.get("arguments")),
                        id=str(tc.get("id") or f"call-{idx}"),
                    )
                )
    if not isinstance(raw_content, str) and not calls:
        raise _CandidateAttemptError(status_code=None, reason="Missing message content")
    return text, tuple(calls)


def _extract_openai_text(payload: dict[str, Any]) -> str:
    return _extract_openai_result(payload)[0]


def _extract_sse_gemini_tool_calls(data: dict[str, Any]) -> tuple[ToolCall, ...]:
    candidates = data.get("candidates")
    if (
        not isinstance(candidates, list)
        or not candidates
        or not isinstance(candidates[0], dict)
    ):
        return ()
    content = candidates[0].get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        return ()
    calls: list[ToolCall] = []
    for idx, p in enumerate(parts):
        if not isinstance(p, dict):
            continue
        fc = p.get("functionCall")
        if isinstance(fc, dict):
            name = str(fc.get("name") or "").strip()
            if name:
                calls.append(
                    ToolCall(
                        name=name,
                        args=_parse_tool_args(fc.get("args")),
                        id=str(fc.get("id") or f"gemini-{idx}"),
                    )
                )
    return tuple(calls)


def _accumulate_openai_sse_tool_calls(
    accum: dict[int, dict[str, str]], data: dict[str, Any]
) -> bool:
    """Merge OpenAI SSE `delta.tool_calls` fragments; return True if finish_reason=='tool_calls'."""
    choices = data.get("choices")
    if (
        not isinstance(choices, list)
        or not choices
        or not isinstance(choices[0], dict)
    ):
        return False
    first = choices[0]
    delta = first.get("delta")
    if isinstance(delta, dict):
        tc_list = delta.get("tool_calls")
        if isinstance(tc_list, list):
            for pos, tc in enumerate(tc_list):
                if not isinstance(tc, dict):
                    continue
                raw_idx = tc.get("index")
                idx = raw_idx if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) else pos
                slot = accum.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                tc_id = tc.get("id")
                if isinstance(tc_id, str) and tc_id:
                    slot["id"] = tc_id
                fn = tc.get("function")
                if isinstance(fn, dict):
                    fn_name = fn.get("name")
                    if isinstance(fn_name, str) and fn_name:
                        slot["name"] += fn_name
                    fn_args = fn.get("arguments")
                    if isinstance(fn_args, str):
                        slot["arguments"] += fn_args
    return str(first.get("finish_reason") or "").strip().lower() == "tool_calls"


def _flush_openai_sse_tool_calls(accum: dict[int, dict[str, str]]) -> tuple[ToolCall, ...]:
    if not accum:
        return ()
    calls: list[ToolCall] = []
    for idx in sorted(accum):
        slot = accum[idx]
        name = slot["name"].strip()
        if not name:
            continue
        calls.append(
            ToolCall(
                name=name,
                args=_parse_tool_args(slot["arguments"]),
                id=slot["id"] or f"call-{idx}",
            )
        )
    accum.clear()
    return tuple(calls)


def _extract_sse_deltas(provider: str, data: dict[str, Any]) -> tuple[str, str]:
    """Extract `(text_delta, thinking_delta)` from an SSE JSON payload."""
    if provider == "gemini":
        candidates = data.get("candidates")
        if (
            not isinstance(candidates, list)
            or not candidates
            or not isinstance(candidates[0], dict)
        ):
            return "", ""
        content = candidates[0].get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list):
            return "", ""
        text_parts: list[str] = []
        thought_parts: list[str] = []
        for p in parts:
            if not isinstance(p, dict) or not isinstance(p.get("text"), str):
                continue
            if p.get("thought") is True:
                thought_parts.append(p["text"])
            else:
                text_parts.append(p["text"])
        return "".join(text_parts), "".join(thought_parts)
    if provider == "cloudflare":
        response_val = data.get("response")
        return (response_val if isinstance(response_val, str) else ""), ""
    if provider == "anthropic":
        ev_type = data.get("type")
        if ev_type == "content_block_delta":
            delta_obj = data.get("delta")
            if isinstance(delta_obj, dict) and isinstance(delta_obj.get("text"), str):
                return delta_obj["text"], ""
        return "", ""
    choices = data.get("choices")
    if (
        not isinstance(choices, list)
        or not choices
        or not isinstance(choices[0], dict)
    ):
        return "", ""
    delta = choices[0].get("delta")
    if not isinstance(delta, dict):
        return "", ""
    content = delta.get("content")
    text_val = content if isinstance(content, str) else ""
    reasoning = delta.get("reasoning_content")
    if not isinstance(reasoning, str):
        reasoning = delta.get("reasoning")
    thought_val = reasoning if isinstance(reasoning, str) else ""
    return text_val, thought_val


def _extract_sse_delta(provider: str, data: dict[str, Any]) -> str:
    return _extract_sse_deltas(provider, data)[0]


def _build_gemini_body(messages: Sequence[ChatMessage]) -> dict[str, Any]:
    system_parts: list[dict[str, str]] = []
    contents: list[dict[str, Any]] = []
    seen_non_system = False
    for msg in messages:
        if msg.role == "system" and not seen_non_system:
            system_parts.append({"text": msg.content})
        else:
            seen_non_system = True
            gemini_role = "model" if msg.role == "assistant" else "user"
            parts: list[dict[str, Any]] = [{"text": msg.content}]
            for img in msg.images:
                parts.append(
                    {"inlineData": {"mimeType": img.mime_type, "data": img.data_b64}}
                )
            contents.append({"role": gemini_role, "parts": parts})
    body: dict[str, Any] = {"contents": contents or [{"role": "user", "parts": [{"text": ""}]}]}
    if system_parts:
        body["systemInstruction"] = {"parts": system_parts}
    return body


def _build_openai_messages(messages: Sequence[ChatMessage]) -> list[dict[str, Any]]:
    encoded: list[dict[str, Any]] = []
    for msg in messages:
        if not msg.images:
            encoded.append({"role": msg.role, "content": msg.content})
            continue
        content_parts: list[dict[str, Any]] = [{"type": "text", "text": msg.content}]
        for img in msg.images:
            content_parts.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{img.mime_type};base64,{img.data_b64}",
                        "detail": img.detail,
                    },
                }
            )
        encoded.append({"role": msg.role, "content": content_parts})
    return encoded


_RATE_LIMIT_LISTENER: contextvars.ContextVar[Callable[[dict[str, Any]], None] | None] = (
    contextvars.ContextVar("sushi_rate_limit_listener", default=None)
)


@contextmanager
def attach_rate_limit_listener(
    listener: Callable[[dict[str, Any]], None],
) -> Iterator[None]:
    """Attach a per-turn callback invoked when a provider returns HTTP 429."""
    token = _RATE_LIMIT_LISTENER.set(listener)
    try:
        yield
    finally:
        _RATE_LIMIT_LISTENER.reset(token)


def _emit_rate_limit_notice(
    *,
    provider: str,
    model: str,
    reason: str,
    retry_after_s: float | None = None,
) -> None:
    cb = _RATE_LIMIT_LISTENER.get()
    if cb is not None:
        cb(
            {
                "provider": provider,
                "model": model,
                "reason": reason[:160],
                "retry_after_s": retry_after_s,
            }
        )


class LLMRouter:
    """Verified late-2026 free-tier LLM router with cooldowns, retries, and banlist guard."""

    def __init__(
        self,
        config: SushiConfig,
        *,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        now_fn: Callable[[], datetime] | None = None,
        honeytoken_scanner: HoneytokenScanner | None = None,
    ) -> None:
        config.validate()
        self._config = config
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient()
        self._clock = clock or time.monotonic
        self._sleep = sleep_fn or asyncio.sleep
        self._now = now_fn or (lambda: datetime.now(UTC))
        self._cooldowns: dict[tuple[str, str], float] = {}
        self._gemini_429_cooldowns: dict[str, float] = {}
        self._overflow_registry = OverflowProviderRegistry(config.overflow_providers)
        self._privacy_guard = PrivacyRouterGuard()
        self._honeytoken_scanner = honeytoken_scanner
        self._budget_lock = threading.Lock()
        self._bedrock_day: str = self._current_utc_day()
        self._bedrock_input_tokens: int = 0
        self._bedrock_output_tokens: int = 0
        self._bedrock_spend_usd: float = 0.0
        self._bedrock_inflight_usd: float = 0.0

    @property
    def overflow_registry(self) -> OverflowProviderRegistry:
        """Configurable ₹0 OpenAI-compatible overflow provider registry."""
        return self._overflow_registry

    def _is_gemini_429_active(self, model: str) -> bool:
        until = self._gemini_429_cooldowns.get(model)
        if until is None:
            return False
        if self._clock() < until:
            return True
        self._gemini_429_cooldowns.pop(model, None)
        return False

    def _build_overflow_candidates(
        self,
        *,
        exclude_providers: Collection[str] | None = None,
        exclude_models: Collection[str] | None = None,
        requires_vision: bool = False,
        requires_audio: bool = False,
    ) -> list[_Candidate]:
        if requires_audio:
            return []
        excluded_provs = {p.strip().lower() for p in (exclude_providers or ()) if p.strip()}
        excluded_mods = {m.strip().lower() for m in (exclude_models or ()) if m.strip()}
        result: list[_Candidate] = []
        for spec in self._overflow_registry.list_enabled():
            if spec.name.lower() in excluded_provs or spec.model.lower() in excluded_mods:
                continue
            if requires_vision and not spec.supports_vision:
                continue
            if self._is_in_cooldown(spec.name, spec.model):
                continue
            validate_model_allowed(spec.model, provider=spec.name)
            result.append(
                _Candidate(
                    provider=spec.name,
                    model=spec.model,
                    api_key=spec.api_key,
                    extra=spec.base_url,
                    is_overflow=True,
                    extra_headers=spec.extra_headers,
                )
            )
        return result

    def set_honeytoken_scanner(self, scanner: HoneytokenScanner | None) -> None:
        """Attach or replace the pre-inference decoy honeytoken scanner."""
        self._honeytoken_scanner = scanner

    def _enforce_no_honeytokens(self, messages: Sequence[ChatMessage]) -> None:
        scanner = self._honeytoken_scanner
        if scanner is None or not messages:
            return
        hits = scanner.scan_value(messages)
        if not hits:
            return
        from sushi.body.safety import HoneytokenDetectedError

        logger.warning("router.honeytoken_blocked labels=%s", ",".join(hits))
        raise HoneytokenDetectedError(
            f"Pre-inference HoneytokenScanner blocked dispatch (labels={','.join(hits)})."
        )

    def _current_utc_day(self) -> str:
        return self._now().astimezone(UTC).date().isoformat()

    def _reset_bedrock_budget_if_new_day_unlocked(self) -> None:
        today = self._current_utc_day()
        if today != self._bedrock_day:
            self._bedrock_day = today
            self._bedrock_input_tokens = 0
            self._bedrock_output_tokens = 0
            self._bedrock_spend_usd = 0.0
            self._bedrock_inflight_usd = 0.0

    def _estimate_bedrock_input_cost(self, messages: Sequence[ChatMessage]) -> float:
        if not messages:
            return 0.0
        est_in = max(1, sum(_content_char_len(m.content) for m in messages) // 4)
        return (est_in / 1000.0) * ERGO_INPUT_USD_PER_1K

    def _bedrock_budget_available(self, messages: Sequence[ChatMessage] = ()) -> bool:
        with self._budget_lock:
            self._reset_bedrock_budget_if_new_day_unlocked()
            cfg = self._config
            if not cfg.bedrock_enabled or not cfg.aws_bearer_token_bedrock:
                return False
            if cfg.bedrock_daily_usd_cap <= 0.0:
                return False
            est_in = self._estimate_bedrock_input_cost(messages)
            return (
                self._bedrock_spend_usd + self._bedrock_inflight_usd + est_in
            ) < cfg.bedrock_daily_usd_cap

    def _reserve_bedrock_budget(
        self, messages: Sequence[ChatMessage], max_tokens: int | None
    ) -> float | None:
        with self._budget_lock:
            self._reset_bedrock_budget_if_new_day_unlocked()
            cfg = self._config
            if (
                not cfg.bedrock_enabled
                or not cfg.aws_bearer_token_bedrock
                or cfg.bedrock_daily_usd_cap <= 0.0
            ):
                return None
            est_in_cost = self._estimate_bedrock_input_cost(messages)
            remaining = cfg.bedrock_daily_usd_cap - (
                self._bedrock_spend_usd + self._bedrock_inflight_usd
            )
            if remaining <= 0.0 or est_in_cost >= remaining:
                return None
            eff_max = (
                max(1, cfg.ergo_max_tokens)
                if max_tokens is None
                else max(1, min(max_tokens, cfg.ergo_max_tokens))
            )
            worst_case = est_in_cost + (eff_max / 1000.0) * ERGO_OUTPUT_USD_PER_1K
            reserved = min(remaining, worst_case)
            self._bedrock_inflight_usd += reserved
            return reserved

    def _release_bedrock_reservation(self, reserved: float) -> None:
        with self._budget_lock:
            self._bedrock_inflight_usd = max(0.0, self._bedrock_inflight_usd - reserved)

    def _record_bedrock_usage(self, prompt_tokens: int, completion_tokens: int) -> None:
        with self._budget_lock:
            self._reset_bedrock_budget_if_new_day_unlocked()
            in_tok = max(0, prompt_tokens)
            out_tok = max(0, completion_tokens)
            self._bedrock_input_tokens += in_tok
            self._bedrock_output_tokens += out_tok
            self._bedrock_spend_usd += (
                (in_tok / 1000.0) * ERGO_INPUT_USD_PER_1K
                + (out_tok / 1000.0) * ERGO_OUTPUT_USD_PER_1K
            )

    @property
    def bedrock_usage(self) -> dict[str, Any]:
        """Return current UTC day Amazon Bedrock Ergo token and USD spend snapshot."""
        with self._budget_lock:
            self._reset_bedrock_budget_if_new_day_unlocked()
            return {
                "date": self._bedrock_day,
                "input_tokens": self._bedrock_input_tokens,
                "output_tokens": self._bedrock_output_tokens,
                "spend_usd": round(self._bedrock_spend_usd, 8),
                "daily_cap_usd": self._config.bedrock_daily_usd_cap,
            }

    async def aclose(self) -> None:
        """Close the owned HTTP client if created internally."""
        if self._owns_client:
            await self._client.aclose()

    def _is_in_cooldown(self, provider: str, model: str) -> bool:
        until = self._cooldowns.get((provider, model))
        if until is None:
            return False
        if self._clock() < until:
            return True
        self._cooldowns.pop((provider, model), None)
        return False

    def _mark_cooldown(self, provider: str, model: str) -> None:
        self._cooldowns[(provider, model)] = self._clock() + COOLDOWN_SECONDS

    def clear_provider_cooldown(self, provider: str) -> None:
        """Clear active cooldowns for `provider` (e.g. after saving a fresh BYOK key)."""
        norm = provider.strip().lower()
        for key in [k for k in self._cooldowns if k[0].lower() == norm]:
            self._cooldowns.pop(key, None)
        if norm == "gemini":
            self._gemini_429_cooldowns.clear()

    def _build_candidates(
        self,
        profile: TaskProfile,
        *,
        model_override: str | None = None,
        provider_override: str | None = None,
        exclude_providers: Collection[str] | None = None,
        exclude_models: Collection[str] | None = None,
        requires_vision: bool = False,
        requires_audio: bool = False,
        messages: Sequence[ChatMessage] = (),
        skip_cooldowns: bool = True,
    ) -> list[_Candidate]:
        cfg = self._config
        excluded_provs = {p.strip().lower() for p in (exclude_providers or ()) if p.strip()}
        excluded_mods = {m.strip().lower() for m in (exclude_models or ()) if m.strip()}

        def _is_excluded(provider: str, model: str) -> bool:
            if provider.lower() in excluded_provs or model.lower() in excluded_mods:
                return True
            caps = get_provider_capabilities(provider)
            if requires_vision and not caps.supports_vision:
                return True
            if requires_audio and not caps.supports_audio:
                return True
            return bool(
                provider.lower() == "bedrock" and not self._bedrock_budget_available(messages)
            )

        if provider_override is not None:
            prov_val = provider_override.strip().lower()
            validate_model_allowed(model_override or "", provider=prov_val)
            model_val = model_override or self._default_model_for_provider(prov_val)
            validate_model_allowed(model_val, provider=prov_val)
            key, extra = self._credentials_for(prov_val)
            if not key or _is_excluded(prov_val, model_val):
                return []
            if skip_cooldowns and self._is_in_cooldown(prov_val, model_val):
                return []
            return [_Candidate(provider=prov_val, model=model_val, api_key=key, extra=extra)]

        if model_override is not None:
            validate_model_allowed(model_override)
            prov_val = self._infer_provider(model_override)
            validate_model_allowed(model_override, provider=prov_val)
            key, extra = self._credentials_for(prov_val)
            if not key or _is_excluded(prov_val, model_override):
                return []
            if skip_cooldowns and self._is_in_cooldown(prov_val, model_override):
                return []
            return [_Candidate(provider=prov_val, model=model_override, api_key=key, extra=extra)]

        raw_chain: list[tuple[str, str]]
        if profile == TaskProfile.FAST:
            raw_chain = [
                ("gemini", cfg.primary_model),
                ("groq", cfg.groq_fast_model),
                ("groq", cfg.groq_critic_model),
                ("openrouter", cfg.openrouter_model),
                ("nvidia_nim", cfg.nvidia_nim_model),
                ("cloudflare", cfg.cloudflare_model),
                ("bedrock", cfg.ergo_model),
            ]
        elif profile == TaskProfile.REASONING:
            raw_chain = [
                ("gemini", cfg.reasoning_model),
                ("gemini", cfg.primary_model),
                ("groq", cfg.groq_fast_model),
                ("openrouter", cfg.openrouter_model),
                ("nvidia_nim", cfg.nvidia_nim_model),
                ("cloudflare", cfg.cloudflare_model),
                ("bedrock", cfg.ergo_model),
            ]
        else:  # CRITIC: strictly non-Gemini
            raw_chain = [
                ("groq", cfg.groq_critic_model),
                ("groq", cfg.groq_fast_model),
                ("openrouter", cfg.openrouter_model),
                ("nvidia_nim", cfg.nvidia_nim_model),
                ("cloudflare", cfg.cloudflare_model),
                ("bedrock", cfg.ergo_model),
            ]

        candidates: list[_Candidate] = []
        for provider, model in raw_chain:
            validate_model_allowed(model, provider=provider)
            if _is_excluded(provider, model):
                continue
            if skip_cooldowns and self._is_in_cooldown(provider, model):
                continue
            key, extra = self._credentials_for(provider)
            if key:
                candidates.append(
                    _Candidate(provider=provider, model=model, api_key=key, extra=extra)
                )
        return candidates

    def _default_model_for_provider(self, provider: str) -> str:
        cfg = self._config
        defaults = {
            "gemini": cfg.primary_model,
            "groq": cfg.groq_fast_model,
            "openrouter": cfg.openrouter_model,
            "nvidia_nim": cfg.nvidia_nim_model,
            "cloudflare": cfg.cloudflare_model,
            "bedrock": cfg.ergo_model,
            "azure_foundry": cfg.azure_foundry_model,
            "openai": cfg.openai_compat_model,
            "chatgpt_oauth": cfg.openai_compat_model,
            "anthropic": cfg.anthropic_model,
            "ollama": cfg.local_llm_model,
            "lmstudio": cfg.local_llm_model,
            "own_server": cfg.own_server_model,
        }
        if provider not in defaults:
            raise RouterError(f"Unsupported provider override '{provider}'.")
        return defaults[provider]

    def _infer_provider(self, model: str) -> str:
        cfg = self._config
        if cfg.local_llm_model and model == cfg.local_llm_model:
            return cfg.local_llm_backend.strip().lower() or "ollama"
        if cfg.own_server_model and model == cfg.own_server_model:
            return "own_server"
        if model == cfg.azure_foundry_model and is_azure_foundry_configured(
            cfg.azure_foundry_endpoint,
            cfg.azure_foundry_api_key,
        ):
            return "azure_foundry"
        if model == cfg.anthropic_model:
            return "anthropic"
        if model == cfg.openai_compat_model:
            if cfg.ai_mode.strip().lower() == "oauth":
                return "chatgpt_oauth"
            return "openai"
        if model == cfg.nvidia_nim_model:
            return "nvidia_nim"
        if model in {cfg.groq_fast_model, cfg.groq_critic_model}:
            return "groq"
        if model in {cfg.primary_model, cfg.reasoning_model}:
            return "gemini"
        if model == cfg.openrouter_model:
            return "openrouter"
        if model == cfg.cloudflare_model:
            return "cloudflare"
        if model == cfg.ergo_model:
            return "bedrock"

        low = model.lower()
        if "claude" in low:
            return "anthropic"
        if "gemini" in low:
            return "gemini"
        if "openrouter" in low:
            return "openrouter"
        if "ergo" in low or low.startswith("global.amazon."):
            return "bedrock"
        if low.startswith("@cf/"):
            return "cloudflare"
        if "nvidia" in low or "qwen2.5" in low:
            return "nvidia_nim"
        if "gpt-oss" in low or "qwen3.8" in low or "whisper" in low:
            return "groq"
        if "gpt-4o" in low or "azure" in low:
            return "azure_foundry"
        if "gpt-" in low or low.startswith("o3") or low.startswith("o4"):
            return "openai"
        raise RouterError(
            f"Cannot infer provider for model '{model}'; pass provider_override explicitly."
        )

    def _is_local_lock_active(self) -> bool:
        cfg = self._config
        return cfg.ai_mode.strip().lower() == "local" or bool(cfg.private_lock_local)

    def _local_base_url(self, backend: str | None = None) -> str:
        cfg = self._config
        norm_b = (backend or cfg.local_llm_backend or "ollama").strip().lower()
        raw = cfg.local_llm_base_url.strip().rstrip("/")
        if raw:
            return raw
        return DEFAULT_LMSTUDIO_BASE_URL if norm_b == "lmstudio" else DEFAULT_OLLAMA_BASE_URL

    def _credentials_for(self, provider: str) -> tuple[str, str]:
        cfg = self._config
        if provider == "gemini":
            return cfg.gemini_api_key, ""
        if provider == "groq":
            return cfg.groq_api_key, ""
        if provider == "openrouter":
            return cfg.openrouter_api_key, ""
        if provider == "nvidia_nim":
            return cfg.nvidia_nim_api_key, ""
        if provider == "openai":
            return cfg.openai_api_key, ""
        if provider == "chatgpt_oauth":
            return cfg.oauth_access_token, cfg.openai_compat_base_url.strip().rstrip("/")
        if provider == "anthropic":
            return cfg.anthropic_api_key, cfg.anthropic_base_url.strip().rstrip("/")
        if provider in {"ollama", "lmstudio"}:
            base = self._local_base_url(provider)
            if is_loopback_http_url(base) and cfg.local_llm_model.strip():
                return "local", base
            return "", ""
        if provider == "own_server":
            base = cfg.own_server_base_url.strip().rstrip("/")
            if is_own_server_configured(base, cfg.own_server_model):
                return (cfg.own_server_api_key.strip() or "no-key"), base
            return "", ""
        if provider == "cloudflare":
            if is_cloudflare_configured(cfg.cloudflare_account_id, cfg.cloudflare_api_token):
                return cfg.cloudflare_api_token.strip(), cfg.cloudflare_account_id.strip()
            return "", ""
        if provider == "bedrock":
            if cfg.bedrock_enabled and cfg.aws_bearer_token_bedrock:
                return cfg.aws_bearer_token_bedrock, cfg.bedrock_region.strip().lower()
            return "", ""
        if provider == "azure_foundry":
            endpoint = cfg.azure_foundry_endpoint.strip().rstrip("/")
            api_key = cfg.azure_foundry_api_key.strip()
            if is_azure_foundry_configured(endpoint, api_key):
                return api_key, endpoint
            return "", ""
        return "", ""

    def _select_candidates_with_privacy(
        self,
        profile: TaskProfile,
        *,
        model_override: str | None = None,
        provider_override: str | None = None,
        exclude_providers: Collection[str] | None = None,
        exclude_models: Collection[str] | None = None,
        requires_vision: bool = False,
        requires_audio: bool = False,
        messages: Sequence[ChatMessage] = (),
        skip_cooldowns: bool = True,
        allow_cloud_fallback: bool = False,
    ) -> list[_Candidate]:
        cfg = self._config
        cloud_approved = bool(allow_cloud_fallback or cfg.allow_cloud_fallback_from_local)
        local_lock = self._is_local_lock_active() and not cloud_approved
        local_backend = cfg.local_llm_backend.strip().lower() or "ollama"
        local_url = self._local_base_url(local_backend)
        local_ok = is_local_llm_configured(local_url, cfg.local_llm_model)
        own_url = cfg.own_server_base_url.strip().rstrip("/")
        own_loopback_ok = is_own_server_configured(own_url, cfg.own_server_model) and (
            is_loopback_http_url(own_url)
        )

        # Hard Privacy Lock: when local mode or private_lock_local is active, NEVER route
        # or silently fall back to any cloud provider without explicit user approval.
        if local_lock:
            allowed_local_providers: list[str] = []
            if local_ok:
                allowed_local_providers.append(local_backend)
            if own_loopback_ok:
                allowed_local_providers.append("own_server")

            if provider_override is not None:
                prov_norm = provider_override.strip().lower()
                own_ep = own_url if prov_norm == "own_server" else ""
                if is_cloud_provider(prov_norm, base_url=own_ep):
                    raise CloudFallbackBlockedError(
                        provider=prov_norm,
                        reason=(
                            f"Local/private mode is locked: blocked dispatch to cloud provider "
                            f"'{prov_norm}'. Approve cloud fallback or switch AI mode in Settings."
                        ),
                    )
                if prov_norm not in allowed_local_providers:
                    raise CloudFallbackBlockedError(
                        provider=prov_norm,
                        reason=(
                            f"Local model '{prov_norm}' is not configured. Start Ollama/LM Studio "
                            "and pick a model in Settings -> Your AI."
                        ),
                    )
            if model_override is not None:
                inferred = self._infer_provider(model_override)
                own_ep = own_url if inferred == "own_server" else ""
                if is_cloud_provider(inferred, base_url=own_ep):
                    raise CloudFallbackBlockedError(
                        provider=inferred,
                        reason=(
                            f"Local/private mode is locked: blocked model '{model_override}' on "
                            f"cloud provider '{inferred}'. Approve cloud fallback to proceed."
                        ),
                    )
            if not allowed_local_providers:
                raise CloudFallbackBlockedError(
                    reason=(
                        "Local/private mode is locked and no local model is configured. "
                        "Configure Ollama/LM Studio in Settings -> Your AI or explicitly allow "
                        "cloud fallback."
                    )
                )
            excluded_provs = {p.strip().lower() for p in (exclude_providers or ()) if p.strip()}
            excluded_mods = {m.strip().lower() for m in (exclude_models or ()) if m.strip()}
            locked_candidates: list[_Candidate] = []
            for prov in allowed_local_providers:
                if provider_override is not None and prov != provider_override.strip().lower():
                    continue
                model_val = (
                    model_override
                    if model_override is not None
                    else self._default_model_for_provider(prov)
                )
                validate_model_allowed(model_val, provider=prov)
                if prov in excluded_provs or model_val.lower() in excluded_mods:
                    continue
                key, extra = self._credentials_for(prov)
                if key:
                    if skip_cooldowns and self._is_in_cooldown(prov, model_val):
                        continue
                    locked_candidates.append(
                        _Candidate(provider=prov, model=model_val, api_key=key, extra=extra)
                    )
            if not locked_candidates:
                if skip_cooldowns:
                    all_local = self._select_candidates_with_privacy(
                        profile,
                        model_override=model_override,
                        provider_override=provider_override,
                        exclude_providers=exclude_providers,
                        exclude_models=exclude_models,
                        requires_vision=requires_vision,
                        requires_audio=requires_audio,
                        messages=messages,
                        skip_cooldowns=False,
                        allow_cloud_fallback=False,
                    )
                    if all_local:
                        return []
                raise CloudFallbackBlockedError(
                    reason=(
                        "Local/private mode is locked and no eligible local model is available. "
                        "No cloud fallback was attempted."
                    )
                )
            return locked_candidates

        if cfg.privacy_guard_enabled and messages:
            scan = self._privacy_guard.scan_messages(messages)
            if scan.sensitive:
                azure_ok = is_azure_foundry_configured(
                    cfg.azure_foundry_endpoint,
                    cfg.azure_foundry_api_key,
                )
                cf_ok = bool(
                    cfg.privacy_allow_cf
                    and is_cloudflare_configured(
                        cfg.cloudflare_account_id,
                        cfg.cloudflare_api_token,
                    )
                )
                allowed_private_providers: list[str] = []
                if local_ok:
                    allowed_private_providers.append(local_backend)
                if own_loopback_ok:
                    allowed_private_providers.append("own_server")
                if azure_ok:
                    allowed_private_providers.append("azure_foundry")
                if cf_ok:
                    allowed_private_providers.append("cloudflare")

                cats = ", ".join(scan.categories) if scan.categories else "sensitive"
                if not allowed_private_providers:
                    raise PrivacyBlockedError(
                        categories=scan.categories,
                        redacted_preview=scan.redacted_text,
                        message=(
                            f"PrivacyRouterGuard blocked dispatch (detected: {cats}): "
                            "no configured private provider (Azure AI Foundry or local model "
                            "is not configured). Configure a local model or Azure AI Foundry, "
                            "or retry with redacted text."
                        ),
                    )

                if provider_override is not None:
                    prov_norm = provider_override.strip().lower()
                    if prov_norm not in allowed_private_providers:
                        raise PrivacyBlockedError(
                            categories=scan.categories,
                            redacted_preview=scan.redacted_text,
                            message=(
                                f"PrivacyRouterGuard blocked dispatch to '{prov_norm}' "
                                f"(detected: {cats}): provider is not configured or disallowed."
                            ),
                        )
                if model_override is not None:
                    inferred = self._infer_provider(model_override)
                    if inferred not in allowed_private_providers:
                        raise PrivacyBlockedError(
                            categories=scan.categories,
                            redacted_preview=scan.redacted_text,
                        )

                excluded_provs = {
                    p.strip().lower() for p in (exclude_providers or ()) if p.strip()
                }
                excluded_mods = {
                    m.strip().lower() for m in (exclude_models or ()) if m.strip()
                }
                private_candidates: list[_Candidate] = []
                for prov in allowed_private_providers:
                    if provider_override is not None and prov != provider_override.strip().lower():
                        continue
                    model_val = (
                        model_override
                        if model_override is not None
                        else self._default_model_for_provider(prov)
                    )
                    validate_model_allowed(model_val, provider=prov)
                    if prov in excluded_provs or model_val.lower() in excluded_mods:
                        continue
                    caps = get_provider_capabilities(prov)
                    if (requires_vision and not caps.supports_vision) or (
                        requires_audio and not caps.supports_audio
                    ):
                        continue
                    key, extra = self._credentials_for(prov)
                    if key:
                        if skip_cooldowns and self._is_in_cooldown(prov, model_val):
                            continue
                        private_candidates.append(
                            _Candidate(provider=prov, model=model_val, api_key=key, extra=extra)
                        )
                if not private_candidates:
                    if skip_cooldowns:
                        all_private = self._select_candidates_with_privacy(
                            profile,
                            model_override=model_override,
                            provider_override=provider_override,
                            exclude_providers=exclude_providers,
                            exclude_models=exclude_models,
                            requires_vision=requires_vision,
                            requires_audio=requires_audio,
                            messages=messages,
                            skip_cooldowns=False,
                            allow_cloud_fallback=allow_cloud_fallback,
                        )
                        if all_private:
                            return []
                    raise PrivacyBlockedError(
                        categories=scan.categories,
                        redacted_preview=scan.redacted_text,
                    )
                return private_candidates

        # Explicit Phase 4 'Your AI' mode selection when no override is supplied
        mode = cfg.ai_mode.strip().lower()
        if provider_override is None and model_override is None and mode != "free_router":
            eff_provider = ""
            eff_model = ""
            if mode == "api_key":
                eff_provider = cfg.ai_provider.strip().lower()
                eff_model = cfg.ai_model.strip() or self._default_model_for_provider(eff_provider)
            elif mode == "oauth":
                eff_provider = "chatgpt_oauth"
                eff_model = cfg.ai_model.strip() or cfg.openai_compat_model
            elif mode == "own_server":
                eff_provider = "own_server"
                eff_model = cfg.own_server_model.strip()
            elif mode == "local":
                eff_provider = local_backend
                eff_model = cfg.local_llm_model.strip()
            if eff_provider and eff_model:
                validate_model_allowed(eff_model, provider=eff_provider)
                caps = get_provider_capabilities(eff_provider)
                if (requires_vision and not caps.supports_vision) or (
                    requires_audio and not caps.supports_audio
                ):
                    return []
                key, extra = self._credentials_for(eff_provider)
                if key:
                    if skip_cooldowns and self._is_in_cooldown(eff_provider, eff_model):
                        return []
                    return [
                        _Candidate(
                            provider=eff_provider, model=eff_model, api_key=key, extra=extra
                        )
                    ]
                return []

        return self._build_candidates(
            profile,
            model_override=model_override,
            provider_override=provider_override,
            exclude_providers=exclude_providers,
            exclude_models=exclude_models,
            requires_vision=requires_vision,
            requires_audio=requires_audio,
            messages=messages,
            skip_cooldowns=skip_cooldowns,
        )

    def _partition_active_candidates(
        self,
        profile: TaskProfile,
        *,
        model_override: str | None = None,
        provider_override: str | None = None,
        exclude_providers: Collection[str] | None = None,
        exclude_models: Collection[str] | None = None,
        requires_vision: bool = False,
        requires_audio: bool = False,
        messages: Sequence[ChatMessage] = (),
        allow_cloud_fallback: bool = False,
    ) -> tuple[list[_Candidate], list[ProviderFailure]]:
        all_candidates = self._select_candidates_with_privacy(
            profile,
            model_override=model_override,
            provider_override=provider_override,
            exclude_providers=exclude_providers,
            exclude_models=exclude_models,
            requires_vision=requires_vision,
            requires_audio=requires_audio,
            messages=messages,
            skip_cooldowns=False,
            allow_cloud_fallback=allow_cloud_fallback,
        )
        active: list[_Candidate] = []
        skipped_failures: list[ProviderFailure] = []
        for candidate in all_candidates:
            if self._is_in_cooldown(candidate.provider, candidate.model):
                skipped_failures.append(
                    ProviderFailure(
                        provider=candidate.provider,
                        model=candidate.model,
                        status_code=429,
                        reason="Skipped during active 60s provider health cooldown",
                    )
                )
            else:
                active.append(candidate)
        return active, skipped_failures

    def _build_request(
        self,
        candidate: _Candidate,
        messages: Sequence[ChatMessage],
        *,
        stream: bool,
        temperature: float,
        max_tokens: int | None,
        tools: Sequence[dict[str, Any]] | None = None,
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        needs_vision, needs_audio = _detect_modalities(messages)
        openai_tools = _tools_to_openai(tools) if tools else []
        if candidate.is_overflow:
            if needs_audio:
                raise RouterError(
                    f"Overflow provider '{candidate.provider}' does not support audio modality."
                )
            base = candidate.extra.rstrip("/")
            url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
            headers: dict[str, str] = {"content-type": "application/json"}
            if candidate.api_key:
                headers["Authorization"] = f"Bearer {candidate.api_key}"
            for k, v in candidate.extra_headers:
                headers[k] = v
            body: dict[str, Any] = {
                "model": candidate.model,
                "messages": _build_openai_messages(messages),
                "temperature": temperature,
                "stream": stream,
            }
            if max_tokens is not None:
                body["max_tokens"] = max_tokens
            if openai_tools:
                body["tools"] = openai_tools
                body["tool_choice"] = "auto"
            return url, headers, body

        caps = get_provider_capabilities(candidate.provider)
        if (needs_vision and not caps.supports_vision) or (
            needs_audio and not caps.supports_audio
        ):
            raise RouterError(
                f"Provider '{candidate.provider}' does not support requested multimodal modality."
            )

        if candidate.provider == "gemini":
            action = "streamGenerateContent?alt=sse" if stream else "generateContent"
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{candidate.model}:{action}"
            )
            headers = {"x-goog-api-key": candidate.api_key, "content-type": "application/json"}
            body = _build_gemini_body(messages)
            gen_cfg: dict[str, Any] = {"temperature": temperature}
            if max_tokens is not None:
                gen_cfg["maxOutputTokens"] = max_tokens
            body["generationConfig"] = gen_cfg
            if tools:
                gemini_tools = _tools_to_gemini(tools)
                if gemini_tools:
                    body["tools"] = gemini_tools
                    body["toolConfig"] = {"functionCallingConfig": {"mode": "AUTO"}}
            return url, headers, body

        if candidate.provider == "cloudflare":
            url = (
                f"https://api.cloudflare.com/client/v4/accounts/{candidate.extra}"
                f"/ai/run/{candidate.model}"
            )
            headers = {
                "Authorization": f"Bearer {candidate.api_key}",
                "content-type": "application/json",
            }
            body = {
                "messages": [{"role": m.role, "content": m.content} for m in messages],
                "stream": stream,
            }
            return url, headers, body

        if candidate.provider == "bedrock":
            effort = self._config.ergo_reasoning_effort.strip().lower()
            if effort not in {"low", "medium", "high"}:
                raise RouterError(
                    f"Unsupported Bedrock Ergo reasoning effort '{effort}'; "
                    "expected low, medium, or high (never 'none')."
                )
            region = candidate.extra or self._config.bedrock_region.strip().lower()
            url = f"https://bedrock-runtime.{region}.amazonaws.com/openai/v1/chat/completions"
            headers = {
                "Authorization": f"Bearer {candidate.api_key}",
                "content-type": "application/json",
            }
            capped_max = (
                max(1, self._config.ergo_max_tokens)
                if max_tokens is None
                else max(1, min(max_tokens, self._config.ergo_max_tokens))
            )
            body = {
                "model": candidate.model,
                "messages": [{"role": m.role, "content": m.content} for m in messages],
                "temperature": temperature,
                "stream": stream,
                "reasoning": {"effort": effort},
                "max_tokens": capped_max,
            }
            return url, headers, body

        if candidate.provider == "azure_foundry":
            base = candidate.extra.rstrip("/")
            url = (
                base
                if "chat/completions" in base
                else f"{base}/chat/completions"
            )
            headers = {
                "api-key": candidate.api_key,
                "Authorization": f"Bearer {candidate.api_key}",
                "content-type": "application/json",
            }
            body = {
                "model": candidate.model,
                "messages": _build_openai_messages(messages),
                "temperature": temperature,
                "stream": stream,
            }
            if max_tokens is not None:
                body["max_tokens"] = max_tokens
            if openai_tools:
                body["tools"] = openai_tools
                body["tool_choice"] = "auto"
            return url, headers, body

        if candidate.provider == "anthropic":
            base = (candidate.extra or "https://api.anthropic.com").rstrip("/")
            url = base if base.endswith("/v1/messages") else f"{base}/v1/messages"
            headers = {
                "x-api-key": candidate.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            }
            body = _build_anthropic_body(
                messages,
                model=candidate.model,
                stream=stream,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            return url, headers, body

        if candidate.provider in {"ollama", "lmstudio", "own_server"}:
            base = candidate.extra.rstrip("/")
            url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
            headers = {"content-type": "application/json"}
            if candidate.api_key and candidate.api_key not in {"local", "no-key"}:
                headers["Authorization"] = f"Bearer {candidate.api_key}"
            body = {
                "model": candidate.model,
                "messages": _build_openai_messages(messages),
                "temperature": temperature,
                "stream": stream,
            }
            if max_tokens is not None:
                body["max_tokens"] = max_tokens
            if openai_tools:
                body["tools"] = openai_tools
                body["tool_choice"] = "auto"
            return url, headers, body

        if candidate.provider == "chatgpt_oauth" and candidate.extra:
            base = candidate.extra.rstrip("/")
            url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        else:
            url = _openai_endpoint(candidate.provider)
        headers = {
            "Authorization": f"Bearer {candidate.api_key}",
            "content-type": "application/json",
        }
        has_tool_results = any(
            m.role in {"user", "tool"} and "tool_result" in m.content for m in messages
        )
        groq_msgs = (
            _compact_openai_messages_for_groq(
                messages, strip_tool_protocol=bool(openai_tools)
            )
            if candidate.provider == "groq" and (openai_tools or has_tool_results)
            else _build_openai_messages(messages)
        )
        body = {
            "model": candidate.model,
            "messages": groq_msgs,
            "temperature": temperature,
            "stream": stream,
        }
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        if openai_tools:
            body["tools"] = (
                _select_compact_openai_tools(messages, openai_tools)
                if candidate.provider == "groq"
                else openai_tools
            )
            body["tool_choice"] = "auto"
        return url, headers, body

    def _classify_http_error(self, response: httpx.Response) -> _CandidateAttemptError:
        status = response.status_code
        raw_body = response.text[:8192]
        snippet = redact_secrets(
            response.text[:240].strip() or f"HTTP {status}",
            config=self._config,
        )
        if status == 429:
            retry_after_s = _parse_retry_after_seconds(response.headers, now_dt=self._now())
            if retry_after_s is None:
                retry_after_s = _parse_body_retry_delay_seconds(raw_body)
            is_daily = bool(_DAILY_QUOTA_RE.search(raw_body))
            has_burst_signal = bool(_BURST_429_RE.search(raw_body)) or (
                retry_after_s is not None
            )
            is_burst = (
                not is_daily
                and has_burst_signal
                and (retry_after_s is None or retry_after_s <= GEMINI_429_RETRY_MAX_S)
            )
            return _CandidateAttemptError(
                status_code=status,
                reason=snippet,
                rate_limited=True,
                retry_after_s=retry_after_s,
                is_burst_429=is_burst,
            )
        if 500 <= status < 600:
            return _CandidateAttemptError(
                status_code=status, reason=snippet, retryable_transient=True
            )
        return _CandidateAttemptError(status_code=status, reason=snippet)

    def _gemini_429_retry_delay(self, err: _CandidateAttemptError) -> float:
        if err.retry_after_s is not None:
            return max(0.0, min(GEMINI_429_RETRY_MAX_S, err.retry_after_s))
        return min(
            GEMINI_429_RETRY_MAX_S,
            random.uniform(GEMINI_429_RETRY_MIN_S, 5.5),
        )

    @staticmethod
    def _last_resort_429_retry_delay(
        err: _CandidateAttemptError,
        *,
        has_fallback: bool,
        already_retried: bool,
    ) -> float | None:
        if (
            already_retried
            or has_fallback
            or not err.rate_limited
            or err.retry_after_s is None
            or not (0.0 < err.retry_after_s <= LAST_RESORT_429_RETRY_MAX_S)
        ):
            return None
        return min(LAST_RESORT_429_RETRY_MAX_S, err.retry_after_s + 0.5)

    def _groq_qwen_token_skip_estimate(
        self,
        candidate: _Candidate,
        body: dict[str, Any],
        remaining_candidates: Sequence[_Candidate],
        *,
        gemini_rate_limited: bool,
        overflow_appended: bool,
        exclude_providers: Collection[str] | None = None,
        exclude_models: Collection[str] | None = None,
        requires_vision: bool = False,
        requires_audio: bool = False,
    ) -> int | None:
        if candidate.provider != "groq" or "qwen3.8-27b" not in candidate.model.lower():
            return None
        est_tokens = _estimate_request_tokens(body)
        if est_tokens <= GROQ_QWEN_MAX_EST_TOKENS:
            return None
        has_higher_tpm = any(c.provider in HIGHER_TPM_PROVIDERS for c in remaining_candidates)
        if not has_higher_tpm and gemini_rate_limited and not overflow_appended:
            overflow = self._build_overflow_candidates(
                exclude_providers=exclude_providers,
                exclude_models=exclude_models,
                requires_vision=requires_vision,
                requires_audio=requires_audio,
            )
            has_higher_tpm = any(c.provider in HIGHER_TPM_PROVIDERS for c in overflow)
        return est_tokens if has_higher_tpm else None

    async def _call_once_result(
        self,
        candidate: _Candidate,
        messages: Sequence[ChatMessage],
        *,
        timeout: float | httpx.Timeout,
        temperature: float,
        max_tokens: int | None,
        tools: Sequence[dict[str, Any]] | None = None,
        prepared_request: tuple[str, dict[str, str], dict[str, Any]] | None = None,
    ) -> tuple[str, tuple[ToolCall, ...]]:
        url, headers, body = prepared_request or self._build_request(
            candidate,
            messages,
            stream=False,
            temperature=temperature,
            max_tokens=max_tokens,
            tools=tools,
        )
        try:
            response = await self._client.post(
                url, headers=headers, json=body, timeout=timeout
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise _CandidateAttemptError(
                status_code=None,
                reason=redact_secrets(
                    f"{type(exc).__name__}: {exc}",
                    config=self._config,
                ),
                retryable_transient=True,
            ) from exc

        if response.status_code >= 400:
            raise self._classify_http_error(response)

        try:
            payload = response.json()
        except ValueError as exc:
            raise _CandidateAttemptError(
                status_code=response.status_code, reason=f"Invalid JSON: {exc}"
            ) from exc

        if not isinstance(payload, dict):
            raise _CandidateAttemptError(
                status_code=response.status_code, reason="Unexpected JSON payload type"
            )

        tool_calls: tuple[ToolCall, ...] = ()
        if candidate.provider == "gemini":
            text, tool_calls = _extract_gemini_parts(payload)
        elif candidate.provider == "anthropic":
            text = _extract_anthropic_text(payload)
        elif candidate.provider == "cloudflare":
            result_obj = payload.get("result", {})
            text = str(result_obj.get("response", "")) if isinstance(result_obj, dict) else ""
        else:
            text, tool_calls = _extract_openai_result(payload)

        if not text and not tool_calls:
            raise _CandidateAttemptError(
                status_code=response.status_code, reason="Provider returned empty text"
            )
        if candidate.provider == "bedrock":
            in_tok, out_tok = _extract_bedrock_tokens(payload.get("usage"), messages, text)
            self._record_bedrock_usage(in_tok, out_tok)
        return text, tool_calls

    async def _call_once(
        self,
        candidate: _Candidate,
        messages: Sequence[ChatMessage],
        *,
        timeout: float | httpx.Timeout,
        temperature: float,
        max_tokens: int | None,
        tools: Sequence[dict[str, Any]] | None = None,
    ) -> str:
        text, _calls = await self._call_once_result(
            candidate,
            messages,
            timeout=timeout,
            temperature=temperature,
            max_tokens=max_tokens,
            tools=tools,
        )
        return text

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        profile: TaskProfile = TaskProfile.FAST,
        temperature: float = 0.3,
        max_tokens: int | None = None,
        model_override: str | None = None,
        provider_override: str | None = None,
        exclude_providers: Collection[str] | None = None,
        exclude_models: Collection[str] | None = None,
        requires_vision: bool = False,
        require_vision: bool = False,
        requires_audio: bool = False,
        allow_cloud_fallback: bool = False,
        tools: Sequence[dict[str, Any]] | None = None,
    ) -> RouterResponse:
        """Execute a non-streaming LLM request across the verified fallback chain."""
        self._enforce_no_honeytokens(messages)
        needs_vision, needs_audio = _detect_modalities(
            messages,
            requires_vision=(requires_vision or require_vision),
            requires_audio=requires_audio,
        )
        candidates, failures = self._partition_active_candidates(
            profile,
            model_override=model_override,
            provider_override=provider_override,
            exclude_providers=exclude_providers,
            exclude_models=exclude_models,
            requires_vision=needs_vision,
            requires_audio=needs_audio,
            messages=messages,
            allow_cloud_fallback=allow_cloud_fallback,
        )
        timeout = _build_complete_timeout(profile)
        allow_overflow = not (
            self._is_local_lock_active()
            and not (allow_cloud_fallback or self._config.allow_cloud_fallback_from_local)
        )
        gemini_rate_limited = allow_overflow and any(
            f.provider == "gemini" and self._is_gemini_429_active(f.model) for f in failures
        )
        overflow_appended = False
        if not candidates and gemini_rate_limited:
            candidates.extend(
                self._build_overflow_candidates(
                    exclude_providers=exclude_providers,
                    exclude_models=exclude_models,
                    requires_vision=needs_vision,
                    requires_audio=needs_audio,
                )
            )
            overflow_appended = True

        idx = 0
        while idx < len(candidates):
            candidate = candidates[idx]
            idx += 1
            has_fallback = idx < len(candidates) or (
                gemini_rate_limited
                and not overflow_appended
                and bool(self._overflow_registry.list_enabled())
            )
            reserved_budget: float | None = None
            if candidate.provider == "bedrock":
                reserved_budget = self._reserve_bedrock_budget(messages, max_tokens)
                if reserved_budget is None:
                    failures.append(
                        ProviderFailure(
                            provider=candidate.provider,
                            model=candidate.model,
                            status_code=429,
                            reason="Skipped: daily Amazon Bedrock USD cap reached or reserved",
                        )
                    )
                    continue

            prepared = self._build_request(
                candidate,
                messages,
                stream=False,
                temperature=temperature,
                max_tokens=max_tokens,
                tools=tools,
            )
            skip_est = self._groq_qwen_token_skip_estimate(
                candidate,
                prepared[2],
                candidates[idx:],
                gemini_rate_limited=gemini_rate_limited,
                overflow_appended=overflow_appended,
                exclude_providers=exclude_providers,
                exclude_models=exclude_models,
                requires_vision=needs_vision,
                requires_audio=needs_audio,
            )
            if skip_est is not None:
                logger.warning(
                    "router.groq_qwen_skipped_tpm model=%s est_tokens=%d limit=%d",
                    candidate.model,
                    skip_est,
                    GROQ_QWEN_MAX_EST_TOKENS,
                )
                failures.append(
                    ProviderFailure(
                        provider=candidate.provider,
                        model=candidate.model,
                        status_code=None,
                        reason=(
                            f"Skipped {candidate.model}: estimated {skip_est} tokens > "
                            f"{GROQ_QWEN_MAX_EST_TOKENS} TPM guard (higher-TPM fallback available)"
                        ),
                    )
                )
                if idx >= len(candidates) and gemini_rate_limited and not overflow_appended:
                    candidates.extend(
                        self._build_overflow_candidates(
                            exclude_providers=exclude_providers,
                            exclude_models=exclude_models,
                            requires_vision=needs_vision,
                            requires_audio=needs_audio,
                        )
                    )
                    overflow_appended = True
                continue

            try:
                max_transient_attempts = 1 if has_fallback else 2
                transient_attempt = 0
                burst_429_retried = False
                while True:
                    started = self._clock()
                    try:
                        text, tool_calls = await self._call_once_result(
                            candidate,
                            messages,
                            timeout=timeout,
                            temperature=temperature,
                            max_tokens=max_tokens,
                            tools=tools,
                            prepared_request=prepared,
                        )
                        latency_ms = max(0.0, (self._clock() - started) * 1000.0)
                        return RouterResponse(
                            text=text,
                            provider=candidate.provider,
                            model=candidate.model,
                            latency_ms=latency_ms,
                            tool_calls=tool_calls,
                        )
                    except _CandidateAttemptError as err:
                        if (
                            err.rate_limited
                            and err.is_burst_429
                            and not burst_429_retried
                            and (
                                candidate.provider == "gemini"
                                or (
                                    not has_fallback
                                    and err.retry_after_s is not None
                                    and err.retry_after_s <= GEMINI_429_RETRY_MAX_S
                                )
                            )
                        ):
                            burst_429_retried = True
                            delay_s = self._gemini_429_retry_delay(err)
                            logger.warning(
                                "router.burst_429_retry provider=%s model=%s delay_s=%.2f",
                                candidate.provider,
                                candidate.model,
                                delay_s,
                            )
                            await self._sleep(delay_s)
                            continue
                        last_resort_delay = self._last_resort_429_retry_delay(
                            err,
                            has_fallback=has_fallback,
                            already_retried=burst_429_retried,
                        )
                        if last_resort_delay is not None:
                            burst_429_retried = True
                            logger.warning(
                                "router.last_resort_429_retry provider=%s model=%s delay_s=%.2f",
                                candidate.provider,
                                candidate.model,
                                last_resort_delay,
                            )
                            await self._sleep(last_resort_delay)
                            continue
                        if err.rate_limited or err.retryable_transient:
                            self._mark_cooldown(candidate.provider, candidate.model)
                        if err.rate_limited:
                            if candidate.provider == "gemini":
                                gemini_rate_limited = True
                                self._gemini_429_cooldowns[candidate.model] = (
                                    self._clock() + COOLDOWN_SECONDS
                                )
                            logger.warning(
                                "router.rate_limited provider=%s model=%s burst=%s "
                                "retry_after=%s reason=%s",
                                candidate.provider,
                                candidate.model,
                                err.is_burst_429,
                                err.retry_after_s,
                                err.reason[:160],
                            )
                            failures.append(
                                ProviderFailure(
                                    provider=candidate.provider,
                                    model=candidate.model,
                                    status_code=err.status_code,
                                    reason=err.reason,
                                )
                            )
                            _emit_rate_limit_notice(
                                provider=candidate.provider,
                                model=candidate.model,
                                reason=err.reason,
                                retry_after_s=err.retry_after_s,
                            )
                            break
                        if (
                            err.retryable_transient
                            and transient_attempt + 1 < max_transient_attempts
                        ):
                            transient_attempt += 1
                            jitter = random.uniform(
                                FAST_RETRY_BACKOFF_MIN_S, FAST_RETRY_BACKOFF_MAX_S
                            )
                            await self._sleep(jitter)
                            continue
                        logger.warning(
                            "router.provider_failed provider=%s model=%s status=%s reason=%s",
                            candidate.provider,
                            candidate.model,
                            err.status_code,
                            err.reason,
                        )
                        failures.append(
                            ProviderFailure(
                                provider=candidate.provider,
                                model=candidate.model,
                                status_code=err.status_code,
                                reason=err.reason,
                            )
                        )
                        break
            finally:
                if reserved_budget is not None:
                    self._release_bedrock_reservation(reserved_budget)

            if idx >= len(candidates) and gemini_rate_limited and not overflow_appended:
                candidates.extend(
                    self._build_overflow_candidates(
                        exclude_providers=exclude_providers,
                        exclude_models=exclude_models,
                        requires_vision=needs_vision,
                        requires_audio=needs_audio,
                    )
                )
                overflow_appended = True

        if not failures:
            reason = (
                "All configured providers excluded by policy (self-grading guard)"
                if exclude_providers or exclude_models
                else "No API keys configured for any allowed provider"
            )
            failures.append(
                ProviderFailure(
                    provider="none",
                    model="none",
                    status_code=None,
                    reason=reason,
                )
            )
        raise RouterExhaustedError(profile, failures)

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        profile: TaskProfile = TaskProfile.FAST,
        temperature: float = 0.3,
        max_tokens: int | None = None,
        model_override: str | None = None,
        provider_override: str | None = None,
        requires_vision: bool = False,
        require_vision: bool = False,
        requires_audio: bool = False,
        allow_cloud_fallback: bool = False,
        tools: Sequence[dict[str, Any]] | None = None,
    ) -> AsyncIterator[StreamChunk]:
        """Stream LLM deltas and native tool calls; failover only before first emitted output."""
        self._enforce_no_honeytokens(messages)
        needs_vision, needs_audio = _detect_modalities(
            messages,
            requires_vision=(requires_vision or require_vision),
            requires_audio=requires_audio,
        )
        candidates, failures = self._partition_active_candidates(
            profile,
            model_override=model_override,
            provider_override=provider_override,
            requires_vision=needs_vision,
            requires_audio=needs_audio,
            messages=messages,
            allow_cloud_fallback=allow_cloud_fallback,
        )
        timeout = _build_stream_timeout(profile)
        total_stream_timeout = _profile_stream_total_timeout(profile)
        allow_overflow = not (
            self._is_local_lock_active()
            and not (allow_cloud_fallback or self._config.allow_cloud_fallback_from_local)
        )
        gemini_rate_limited = allow_overflow and any(
            f.provider == "gemini" and self._is_gemini_429_active(f.model) for f in failures
        )
        overflow_appended = False
        if not candidates and gemini_rate_limited:
            candidates.extend(
                self._build_overflow_candidates(
                    requires_vision=needs_vision,
                    requires_audio=needs_audio,
                )
            )
            overflow_appended = True

        idx = 0
        while idx < len(candidates):
            candidate = candidates[idx]
            idx += 1
            has_fallback = idx < len(candidates) or (
                gemini_rate_limited
                and not overflow_appended
                and bool(self._overflow_registry.list_enabled())
            )
            reserved_budget: float | None = None
            if candidate.provider == "bedrock":
                reserved_budget = self._reserve_bedrock_budget(messages, max_tokens)
                if reserved_budget is None:
                    failures.append(
                        ProviderFailure(
                            provider=candidate.provider,
                            model=candidate.model,
                            status_code=429,
                            reason="Skipped: daily Amazon Bedrock USD cap reached or reserved",
                        )
                    )
                    continue

            url, headers, body = self._build_request(
                candidate,
                messages,
                stream=True,
                temperature=temperature,
                max_tokens=max_tokens,
                tools=tools,
            )
            skip_est = self._groq_qwen_token_skip_estimate(
                candidate,
                body,
                candidates[idx:],
                gemini_rate_limited=gemini_rate_limited,
                overflow_appended=overflow_appended,
                requires_vision=needs_vision,
                requires_audio=needs_audio,
            )
            if skip_est is not None:
                logger.warning(
                    "router.groq_qwen_skipped_tpm model=%s est_tokens=%d limit=%d",
                    candidate.model,
                    skip_est,
                    GROQ_QWEN_MAX_EST_TOKENS,
                )
                failures.append(
                    ProviderFailure(
                        provider=candidate.provider,
                        model=candidate.model,
                        status_code=None,
                        reason=(
                            f"Skipped {candidate.model}: estimated {skip_est} tokens > "
                            f"{GROQ_QWEN_MAX_EST_TOKENS} TPM guard (higher-TPM fallback available)"
                        ),
                    )
                )
                if idx >= len(candidates) and gemini_rate_limited and not overflow_appended:
                    candidates.extend(
                        self._build_overflow_candidates(
                            requires_vision=needs_vision,
                            requires_audio=needs_audio,
                        )
                    )
                    overflow_appended = True
                continue

            try:
                max_transient_attempts = 1 if has_fallback else 2
                transient_attempt = 0
                burst_429_retried = False
                while True:
                    emitted_any = False
                    saw_http_200 = False
                    aborted_after_200 = False
                    streamed_chars = 0
                    reported_usage: Any = None
                    usage_recorded = False
                    openai_tc_accum: dict[int, dict[str, str]] = {}
                    try:
                        async with asyncio.timeout(total_stream_timeout):
                            async with self._client.stream(
                                "POST", url, headers=headers, json=body, timeout=timeout
                            ) as response:
                                if response.status_code >= 400:
                                    await response.aread()
                                    raise self._classify_http_error(response)
                                saw_http_200 = True

                                async for line in response.aiter_lines():
                                    stripped = line.strip()
                                    if not stripped or not stripped.startswith("data:"):
                                        continue
                                    raw_data = stripped[5:].strip()
                                    if raw_data == "[DONE]":
                                        break
                                    try:
                                        parsed = json.loads(raw_data)
                                    except ValueError:
                                        continue
                                    if not isinstance(parsed, dict):
                                        continue
                                    if isinstance(parsed.get("usage"), dict):
                                        reported_usage = parsed["usage"]
                                    delta, thought_delta = _extract_sse_deltas(
                                        candidate.provider, parsed
                                    )
                                    sse_tool_calls: tuple[ToolCall, ...] = ()
                                    if candidate.provider == "gemini":
                                        sse_tool_calls = _extract_sse_gemini_tool_calls(parsed)
                                    elif candidate.provider not in {"cloudflare", "anthropic"}:
                                        finished_tools = _accumulate_openai_sse_tool_calls(
                                            openai_tc_accum, parsed
                                        )
                                        if finished_tools:
                                            sse_tool_calls = _flush_openai_sse_tool_calls(
                                                openai_tc_accum
                                            )
                                    if delta or thought_delta or sse_tool_calls:
                                        if delta or sse_tool_calls:
                                            emitted_any = True
                                            streamed_chars += len(delta)
                                        yield StreamChunk(
                                            delta=delta,
                                            provider=candidate.provider,
                                            model=candidate.model,
                                            thinking_delta=thought_delta,
                                            tool_calls=sse_tool_calls,
                                        )
                                trailing_calls = _flush_openai_sse_tool_calls(openai_tc_accum)
                                if trailing_calls:
                                    emitted_any = True
                                    yield StreamChunk(
                                        delta="",
                                        provider=candidate.provider,
                                        model=candidate.model,
                                        tool_calls=trailing_calls,
                                    )
                        if emitted_any:
                            if candidate.provider == "bedrock":
                                in_tok, out_tok = _extract_bedrock_tokens(
                                    reported_usage, messages, "", streamed_chars=streamed_chars
                                )
                                self._record_bedrock_usage(in_tok, out_tok)
                                usage_recorded = True
                            return
                        raise _CandidateAttemptError(
                            status_code=200, reason="Stream ended with zero tokens"
                        )
                    except _CandidateAttemptError as err:
                        if (
                            err.rate_limited
                            and err.is_burst_429
                            and not burst_429_retried
                            and (
                                candidate.provider == "gemini"
                                or (
                                    not has_fallback
                                    and err.retry_after_s is not None
                                    and err.retry_after_s <= GEMINI_429_RETRY_MAX_S
                                )
                            )
                        ):
                            burst_429_retried = True
                            delay_s = self._gemini_429_retry_delay(err)
                            logger.warning(
                                "router.burst_429_retry provider=%s model=%s delay_s=%.2f",
                                candidate.provider,
                                candidate.model,
                                delay_s,
                            )
                            await self._sleep(delay_s)
                            continue
                        last_resort_delay = self._last_resort_429_retry_delay(
                            err,
                            has_fallback=has_fallback,
                            already_retried=burst_429_retried,
                        )
                        if last_resort_delay is not None:
                            burst_429_retried = True
                            logger.warning(
                                "router.last_resort_429_retry provider=%s model=%s delay_s=%.2f",
                                candidate.provider,
                                candidate.model,
                                last_resort_delay,
                            )
                            await self._sleep(last_resort_delay)
                            continue
                        if err.rate_limited or err.retryable_transient:
                            self._mark_cooldown(candidate.provider, candidate.model)
                        if err.rate_limited:
                            if candidate.provider == "gemini":
                                gemini_rate_limited = True
                                self._gemini_429_cooldowns[candidate.model] = (
                                    self._clock() + COOLDOWN_SECONDS
                                )
                            logger.warning(
                                "router.rate_limited provider=%s model=%s burst=%s "
                                "retry_after=%s reason=%s",
                                candidate.provider,
                                candidate.model,
                                err.is_burst_429,
                                err.retry_after_s,
                                err.reason[:160],
                            )
                            failures.append(
                                ProviderFailure(
                                    provider=candidate.provider,
                                    model=candidate.model,
                                    status_code=err.status_code,
                                    reason=err.reason,
                                )
                            )
                            _emit_rate_limit_notice(
                                provider=candidate.provider,
                                model=candidate.model,
                                reason=err.reason,
                                retry_after_s=err.retry_after_s,
                            )
                            break
                        if (
                            err.retryable_transient
                            and transient_attempt + 1 < max_transient_attempts
                        ):
                            transient_attempt += 1
                            await self._sleep(
                                random.uniform(FAST_RETRY_BACKOFF_MIN_S, FAST_RETRY_BACKOFF_MAX_S)
                            )
                            continue
                        failures.append(
                            ProviderFailure(
                                provider=candidate.provider,
                                model=candidate.model,
                                status_code=err.status_code,
                                reason=err.reason,
                            )
                        )
                        break
                    except (TimeoutError, httpx.TimeoutException, httpx.TransportError) as exc:
                        reason = redact_secrets(
                            f"{type(exc).__name__}: {exc}",
                            config=self._config,
                        )
                        if emitted_any:
                            aborted_after_200 = True
                            raise MidStreamError(
                                candidate.provider, candidate.model, reason
                            ) from exc
                        self._mark_cooldown(candidate.provider, candidate.model)
                        if transient_attempt + 1 < max_transient_attempts:
                            transient_attempt += 1
                            await self._sleep(
                                random.uniform(FAST_RETRY_BACKOFF_MIN_S, FAST_RETRY_BACKOFF_MAX_S)
                            )
                            continue
                        failures.append(
                            ProviderFailure(
                                provider=candidate.provider,
                                model=candidate.model,
                                status_code=None,
                                reason=reason,
                            )
                        )
                        break
                    except BaseException:
                        if saw_http_200:
                            aborted_after_200 = True
                        raise
                    finally:
                        if (
                            candidate.provider == "bedrock"
                            and not usage_recorded
                            and (emitted_any or aborted_after_200)
                        ):
                            in_tok, out_tok = _extract_bedrock_tokens(
                                reported_usage, messages, "", streamed_chars=streamed_chars
                            )
                            self._record_bedrock_usage(in_tok, out_tok)
                            usage_recorded = True
            finally:
                if reserved_budget is not None:
                    self._release_bedrock_reservation(reserved_budget)

            if idx >= len(candidates) and gemini_rate_limited and not overflow_appended:
                candidates.extend(
                    self._build_overflow_candidates(
                        requires_vision=needs_vision,
                        requires_audio=needs_audio,
                    )
                )
                overflow_appended = True

        if not failures:
            failures.append(
                ProviderFailure(
                    provider="none",
                    model="none",
                    status_code=None,
                    reason="No API keys configured for any allowed provider",
                )
            )
        raise RouterExhaustedError(profile, failures)

    async def list_local_models(
        self,
        *,
        backend: str = "ollama",
        base_url: str = "",
        timeout_s: float = 5.0,
    ) -> list[str]:
        """Probe a loopback Ollama or LM Studio server and return allowed model IDs."""
        norm_b = backend.strip().lower()
        if norm_b not in {"ollama", "lmstudio"}:
            raise ValueError(f"Unsupported local backend '{backend}'. Expected ollama or lmstudio.")
        eff_base = (
            base_url.strip().rstrip("/")
            if base_url.strip()
            else (DEFAULT_LMSTUDIO_BASE_URL if norm_b == "lmstudio" else DEFAULT_OLLAMA_BASE_URL)
        )
        if not is_loopback_http_url(eff_base):
            raise ValueError(
                "Local model endpoint must be a loopback http(s) URL "
                "(127.0.0.1, localhost, or ::1)."
            )
        models_url = eff_base if eff_base.endswith("/models") else f"{eff_base}/models"
        resp = await self._client.get(models_url, timeout=timeout_s)
        discovered: list[str] = []
        if resp.status_code == 200:
            payload = resp.json()
            if isinstance(payload, dict) and isinstance(payload.get("data"), list):
                for item in payload["data"]:
                    if isinstance(item, dict) and isinstance(item.get("id"), str):
                        discovered.append(item["id"].strip())
        elif norm_b == "ollama":
            root_base = eff_base[:-3] if eff_base.endswith("/v1") else eff_base
            tags_resp = await self._client.get(f"{root_base}/api/tags", timeout=timeout_s)
            if tags_resp.status_code == 200:
                payload = tags_resp.json()
                if isinstance(payload, dict) and isinstance(payload.get("models"), list):
                    for item in payload["models"]:
                        if isinstance(item, dict) and isinstance(item.get("name"), str):
                            discovered.append(item["name"].strip())
        allowed: list[str] = []
        for mid in discovered:
            if not mid or mid in allowed:
                continue
            try:
                validate_model_allowed(mid, provider=norm_b)
            except BannedModelError:
                continue
            allowed.append(mid)
        return allowed

    async def _probe_models_endpoint(
        self,
        *,
        provider: str,
        api_key: str,
        base_url: str,
        timeout: httpx.Timeout,
    ) -> tuple[str, list[str], int | None, str]:
        """Lightweight GET key/models check returning `(status, models, http_code, err)`."""
        norm_p = provider.strip().lower()
        if norm_p == "gemini":
            url = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1"
            headers = {"x-goog-api-key": api_key}
        elif norm_p == "nvidia_nim":
            clean_base = base_url.strip().rstrip("/")
            if clean_base:
                while "/v1/v1" in clean_base:
                    clean_base = clean_base.replace("/v1/v1", "/v1")
                if clean_base.endswith("/chat/completions"):
                    clean_base = clean_base[: -len("/chat/completions")]
                url = f"{clean_base}/models" if clean_base.endswith("/v1") else f"{clean_base}/v1/models"
            else:
                url = "https://integrate.api.nvidia.com/v1/models"
            headers = {"Authorization": f"Bearer {api_key}"}
        elif norm_p == "openrouter":
            url = "https://openrouter.ai/api/v1/auth/key"
            headers = {"Authorization": f"Bearer {api_key}"}
        elif norm_p == "groq":
            url = "https://api.groq.com/openai/v1/models"
            headers = {"Authorization": f"Bearer {api_key}"}
        elif norm_p in {"openai", "chatgpt_oauth"}:
            url = "https://api.openai.com/v1/models"
            headers = {"Authorization": f"Bearer {api_key}"}
        elif norm_p == "anthropic":
            anth_base = (base_url or "https://api.anthropic.com").rstrip("/")
            url = f"{anth_base}/v1/models"
            headers = {
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            }
        else:
            return "skip", [], None, ""

        try:
            resp = await self._client.get(url, headers=headers, timeout=timeout)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            return "error", [], None, f"{type(exc).__name__}: {exc}"

        if resp.status_code == 429:
            return "rate_limited", [], 429, "rate limited"
        if resp.status_code in {401, 403}:
            return "invalid_key", [], resp.status_code, resp.text[:200]
        if norm_p == "gemini" and resp.status_code == 400:
            body_low = resp.text[:400].lower()
            if any(
                tok in body_low
                for tok in ("api_key_invalid", "api key not valid", "invalid api key")
            ):
                return "invalid_key", [], 400, resp.text[:200]
            return "error", [], 400, resp.text[:200]
        if resp.status_code in {404, 405} and norm_p == "anthropic":
            return "skip", [], resp.status_code, ""
        if resp.status_code >= 400:
            return "error", [], resp.status_code, resp.text[:200]

        discovered: list[str] = []
        try:
            payload = resp.json()
        except ValueError:
            payload = {}
        if isinstance(payload, dict):
            raw_list = payload.get("data") or payload.get("models")
            if isinstance(raw_list, list):
                for item in raw_list:
                    if not isinstance(item, dict):
                        continue
                    raw_id = str(item.get("id") or item.get("name") or "").strip()
                    if norm_p == "gemini" and raw_id.startswith("models/"):
                        raw_id = raw_id[len("models/") :]
                    if not raw_id or raw_id in discovered:
                        continue
                    try:
                        validate_model_allowed(raw_id, provider=norm_p)
                    except BannedModelError:
                        continue
                    discovered.append(raw_id)
        return "ok", discovered, resp.status_code, ""

    async def check_model_health(
        self,
        *,
        provider: str,
        model: str = "",
        base_url: str = "",
        api_key: str = "",
        timeout_s: float = 20.0,
    ) -> ModelHealthResult:
        """Run a fast, resilient reachability & banlist check for 'Test this model'."""
        norm_p = provider.strip().lower() or "gemini"
        display_name = _PROVIDER_DISPLAY_NAMES.get(norm_p, norm_p.replace("_", " ").title())
        eff_timeout_s = max(20.0, float(timeout_s))
        http_timeout = httpx.Timeout(
            eff_timeout_s,
            connect=8.0,
            read=eff_timeout_s,
            write=8.0,
            pool=8.0,
        )
        eff_model = model.strip()
        if not eff_model:
            try:
                eff_model = self._default_model_for_provider(norm_p)
            except RouterError as exc:
                return ModelHealthResult(
                    ok=False,
                    provider=norm_p,
                    model="",
                    latency_ms=0.0,
                    message=redact_secrets(str(exc), config=self._config),
                    error_code="unsupported_provider",
                )
        try:
            validate_model_allowed(eff_model, provider=norm_p)
        except BannedModelError as exc:
            return ModelHealthResult(
                ok=False,
                provider=norm_p,
                model=eff_model,
                latency_ms=0.0,
                message=str(exc),
                banned=True,
                error_code="banned_model",
            )

        if norm_p in {"ollama", "lmstudio"}:
            eff_base = base_url.strip().rstrip("/") or self._local_base_url(norm_p)
            if not is_loopback_http_url(eff_base):
                return ModelHealthResult(
                    ok=False,
                    provider=norm_p,
                    model=eff_model,
                    latency_ms=0.0,
                    message="Local model URL must use loopback (127.0.0.1, localhost, or ::1).",
                    error_code="invalid_url",
                )
            eff_key = "local"
            eff_extra = eff_base
        elif norm_p == "own_server":
            eff_base = base_url.strip().rstrip("/") or self._config.own_server_base_url.strip()
            if not is_own_server_configured(eff_base, eff_model):
                return ModelHealthResult(
                    ok=False,
                    provider=norm_p,
                    model=eff_model,
                    latency_ms=0.0,
                    message="Own server URL must use https:// (or loopback http://) with a model.",
                    error_code="invalid_url",
                )
            eff_key = api_key.strip() or self._config.own_server_api_key.strip() or "no-key"
            eff_extra = eff_base
        else:
            stored_key, stored_extra = self._credentials_for(norm_p)
            eff_key = api_key.strip() or stored_key
            eff_extra = base_url.strip().rstrip("/") or stored_extra
            if not eff_key:
                return ModelHealthResult(
                    ok=False,
                    provider=norm_p,
                    model=eff_model,
                    latency_ms=0.0,
                    message=f"Paste a {display_name} API key first.",
                    error_code="missing_key",
                )

        started = self._clock()
        extra_secs = (api_key.strip(),) if api_key.strip() else ()
        discovered: tuple[str, ...] = ()
        fast_verified = False

        if norm_p in {"gemini", "nvidia_nim", "openrouter", "groq", "openai", "chatgpt_oauth", "anthropic"}:
            probe_status, live_models, probe_code, probe_err = (
                await self._probe_models_endpoint(
                    provider=norm_p,
                    api_key=eff_key,
                    base_url=eff_extra,
                    timeout=http_timeout,
                )
            )
            discovered = tuple(live_models)
            latency_ms = round(max(0.0, (self._clock() - started) * 1000.0), 1)
            if probe_status == "rate_limited":
                return ModelHealthResult(
                    ok=True,
                    provider=norm_p,
                    model=eff_model,
                    latency_ms=latency_ms,
                    message="Key is valid (currently rate-limited on free tier — saved!)",
                    discovered_models=discovered,
                    rate_limited=True,
                    error_code="rate_limited",
                )
            if probe_status == "invalid_key":
                msg, code = _humanize_health_error(norm_p, probe_code, probe_err)
                return ModelHealthResult(
                    ok=False,
                    provider=norm_p,
                    model=eff_model,
                    latency_ms=latency_ms,
                    message=msg,
                    error_code=code,
                )
            if probe_status == "ok":
                fast_verified = True
                if norm_p == "nvidia_nim" and live_models:
                    eff_model = _select_live_nim_model(eff_model, live_models)
                    # Normalize base URL if user supplied a custom NIM endpoint.
                    if eff_extra:
                        eff_extra = _normalize_chat_completions_url(
                            eff_extra,
                            "https://integrate.api.nvidia.com/v1/chat/completions",
                        )
            elif probe_status == "error":
                # Keep Gemini/NIM key checks helpful even if the models endpoint timed out.
                if norm_p != "gemini" and probe_code not in {404, 405}:
                    clean_err = redact_secrets(
                        probe_err, extra_secrets=extra_secs, config=self._config
                    )
                    msg, code = _humanize_health_error(norm_p, probe_code, clean_err)
                    return ModelHealthResult(
                        ok=False,
                        provider=norm_p,
                        model=eff_model,
                        latency_ms=latency_ms,
                        message=msg,
                        error_code=code,
                    )

        # Build generation probe fallback list (Gemini checks primary + gemini-2.5-flash).
        probe_models: list[str] = [eff_model]
        if norm_p == "gemini" and "gemini-2.5-flash" not in probe_models:
            probe_models.append("gemini-2.5-flash")

        last_err: _CandidateAttemptError | RouterError | None = None
        for probe_model in probe_models:
            candidate = _Candidate(
                provider=norm_p, model=probe_model, api_key=eff_key, extra=eff_extra
            )
            try:
                await self._call_once(
                    candidate,
                    [ChatMessage(role="user", content="ping")],
                    timeout=http_timeout,
                    temperature=0.0,
                    max_tokens=8,
                )
                latency_ms = round(max(0.0, (self._clock() - started) * 1000.0), 1)
                return ModelHealthResult(
                    ok=True,
                    provider=norm_p,
                    model=probe_model,
                    latency_ms=latency_ms,
                    message=f"Connected to {display_name} ({probe_model}) in {latency_ms:.0f} ms.",
                    discovered_models=discovered,
                )
            except _CandidateAttemptError as exc:
                last_err = exc
                if exc.rate_limited or exc.status_code == 429:
                    latency_ms = round(max(0.0, (self._clock() - started) * 1000.0), 1)
                    return ModelHealthResult(
                        ok=True,
                        provider=norm_p,
                        model=probe_model,
                        latency_ms=latency_ms,
                        message="Key is valid (currently rate-limited on free tier — saved!)",
                        discovered_models=discovered,
                        rate_limited=True,
                        error_code="rate_limited",
                    )
                if exc.status_code in {401, 403}:
                    break
                continue
            except RouterError as exc:
                last_err = exc
                break

        latency_ms = round(max(0.0, (self._clock() - started) * 1000.0), 1)
        if fast_verified:
            # Lightweight /models endpoint already proved the key is valid.
            if isinstance(last_err, _CandidateAttemptError) and last_err.status_code in {401, 403}:
                msg, code = _humanize_health_error(norm_p, last_err.status_code, last_err.reason)
                return ModelHealthResult(
                    ok=False,
                    provider=norm_p,
                    model=eff_model,
                    latency_ms=latency_ms,
                    message=msg,
                    discovered_models=discovered,
                    error_code=code,
                )
            return ModelHealthResult(
                ok=True,
                provider=norm_p,
                model=eff_model,
                latency_ms=latency_ms,
                message=f"Connected to {display_name} (key verified; model warmup pending).",
                discovered_models=discovered,
            )

        status_code = last_err.status_code if isinstance(last_err, _CandidateAttemptError) else None
        raw_err = redact_secrets(
            str(last_err or "verification failed"),
            extra_secrets=extra_secs,
            config=self._config,
        )
        msg, code = _humanize_health_error(norm_p, status_code, raw_err)
        return ModelHealthResult(
            ok=False,
            provider=norm_p,
            model=eff_model,
            latency_ms=latency_ms,
            message=msg,
            discovered_models=discovered,
            error_code=code,
        )
