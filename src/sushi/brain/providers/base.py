"""Shared `ModelProvider` protocol, normalized payloads, telemetry, and error types."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from sushi.core.config import validate_model_allowed
from sushi.core.redaction import redact_secrets

if TYPE_CHECKING:
    from sushi.core.honeytoken import HoneytokenScanner

_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*([\s\S]*?)\s*```$", re.IGNORECASE)


class ProviderError(RuntimeError):
    """Base error raised by Stage 16 provider adapters."""

    def __init__(
        self,
        message: str,
        *,
        provider: str = "",
        status_code: int | None = None,
        secrets: Sequence[str] = (),
    ) -> None:
        self.provider = provider
        self.status_code = status_code
        super().__init__(redact_secrets(message, extra_secrets=secrets))


class ProviderAuthError(ProviderError):
    """Raised fail-closed when required credentials are missing or rejected (401/403)."""


class ProviderRateLimitError(ProviderError):
    """Raised when provider quota or rate limit (429) is exhausted across all slots."""


class ProviderOutputError(ProviderError):
    """Raised when provider returns empty, malformed, or non-JSON structured output."""


@dataclass(frozen=True, slots=True)
class ProviderImage:
    """Normalized base64 image payload for multimodal provider calls."""

    mime_type: Literal["image/png", "image/jpeg", "image/webp"]
    data_b64: str
    detail: Literal["low", "high"] = "high"


@dataclass(frozen=True, slots=True)
class ProviderMessage:
    """Normalized chat turn shared across Gemini, Anthropic, OpenAI-compat, and Demo."""

    role: Literal["system", "user", "assistant"]
    content: str
    images: tuple[ProviderImage, ...] = ()


@dataclass(frozen=True, slots=True)
class ProviderTelemetry:
    """Token usage and latency telemetry recorded for each provider invocation."""

    provider: str
    model: str
    account: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    ttfb_ms: float = 0.0
    latency_ms: float = 0.0


@dataclass(frozen=True, slots=True)
class ProviderStreamChunk:
    """Single streamed delta (plus terminal telemetry when `done=True`)."""

    delta: str
    provider: str
    model: str
    thinking_delta: str = ""
    done: bool = False
    telemetry: ProviderTelemetry | None = None


@dataclass(frozen=True, slots=True)
class JsonCompletionResult:
    """Parsed JSON object output plus provider telemetry."""

    data: dict[str, Any]
    raw_text: str
    telemetry: ProviderTelemetry


@runtime_checkable
class ModelProvider(Protocol):
    """Async streaming + structured JSON protocol implemented by all brain providers."""

    @property
    def name(self) -> str:
        """Canonical provider identifier (e.g. `gemini`, `anthropic`, `openai`, `demo`)."""
        ...

    @property
    def model(self) -> str:
        """Configured model identifier."""
        ...

    @property
    def supports_vision(self) -> bool:
        """Whether this provider accepts `ProviderImage` inputs."""
        ...

    def stream(
        self,
        messages: Sequence[ProviderMessage],
        *,
        system_prompt: str = "",
        temperature: float = 0.1,
        max_tokens: int | None = None,
    ) -> AsyncIterator[ProviderStreamChunk]:
        """Yield incremental `ProviderStreamChunk` deltas and terminal telemetry."""
        ...

    async def complete_json(
        self,
        messages: Sequence[ProviderMessage],
        *,
        json_schema: dict[str, Any],
        system_prompt: str = "",
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> JsonCompletionResult:
        """Return a validated structured JSON object response matching `json_schema`."""
        ...

    async def aclose(self) -> None:
        """Release owned network or subprocess resources."""
        ...


def validate_provider_model(model: str, provider: str) -> str:
    """Normalize and validate `(provider, model)` against the Project Sushi banlist."""
    clean_model = model.strip()
    if not clean_model:
        raise ValueError(f"Model name cannot be empty for provider '{provider}'.")
    validate_model_allowed(clean_model, provider=provider)
    return clean_model


def strip_json_fences(raw_text: str) -> str:
    """Strip optional outer markdown code fences around JSON output."""
    cleaned = raw_text.strip()
    match = _JSON_FENCE_RE.fullmatch(cleaned)
    return match.group(1).strip() if match else cleaned


def parse_json_object(
    raw_text: str,
    *,
    provider: str,
    secrets: Sequence[str] = (),
) -> dict[str, Any]:
    """Strictly parse a JSON object string, raising `ProviderOutputError` on invalid data."""
    candidate = strip_json_fences(raw_text)
    if not candidate:
        raise ProviderOutputError(
            f"Provider '{provider}' returned empty JSON output.",
            provider=provider,
            secrets=secrets,
        )
    try:
        parsed = json.loads(candidate)
    except ValueError as exc:
        raise ProviderOutputError(
            f"Provider '{provider}' returned malformed JSON: {exc}",
            provider=provider,
            secrets=secrets,
        ) from exc
    if not isinstance(parsed, dict):
        raise ProviderOutputError(
            f"Provider '{provider}' JSON output must be an object, got {type(parsed).__name__}.",
            provider=provider,
            secrets=secrets,
        )
    return parsed


def ensure_no_honeytokens(
    messages: Sequence[ProviderMessage],
    scanner: HoneytokenScanner | None,
) -> None:
    """Fail closed if a decoy honeytoken is present in outbound messages."""
    if scanner is None or not messages:
        return
    hits = scanner.scan_value([(m.role, m.content) for m in messages])
    if hits:
        from sushi.safety.gate import HoneytokenDetectedError

        raise HoneytokenDetectedError(
            f"Pre-inference HoneytokenScanner blocked dispatch (labels={','.join(hits)})."
        )


def safe_int(value: Any) -> int:
    """Coerce non-negative integer usage values safely."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value) if value > 0 else 0
    return 0


__all__ = [
    "JsonCompletionResult",
    "ModelProvider",
    "ProviderAuthError",
    "ProviderError",
    "ProviderImage",
    "ProviderMessage",
    "ProviderOutputError",
    "ProviderRateLimitError",
    "ProviderStreamChunk",
    "ProviderTelemetry",
    "ensure_no_honeytokens",
    "parse_json_object",
    "safe_int",
    "strip_json_fences",
    "validate_provider_model",
]
