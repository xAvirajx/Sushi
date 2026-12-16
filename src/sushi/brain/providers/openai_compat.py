"""OpenAI-compatible streaming/JSON provider (OpenAI, OpenRouter, Ollama, LM Studio)."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Callable, Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import httpx

from sushi.brain.providers.base import (
    JsonCompletionResult,
    ProviderAuthError,
    ProviderError,
    ProviderMessage,
    ProviderOutputError,
    ProviderRateLimitError,
    ProviderStreamChunk,
    ProviderTelemetry,
    ensure_no_honeytokens,
    parse_json_object,
    safe_int,
    validate_provider_model,
)
from sushi.core.redaction import redact_secrets

if TYPE_CHECKING:
    from sushi.core.honeytoken import HoneytokenScanner

_FLAVOR_DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "ollama": "http://127.0.0.1:11434/v1",
    "lmstudio": "http://127.0.0.1:1234/v1",
}
_LOCAL_NO_AUTH_FLAVORS = frozenset({"ollama", "lmstudio"})


def _resolve_chat_completions_url(flavor: str, base_url: str) -> str:
    chosen = base_url.strip().rstrip("/") or _FLAVOR_DEFAULT_BASE_URLS.get(flavor, "")
    if not chosen:
        raise ValueError(
            f"OpenAICompatProvider flavor '{flavor}' requires an explicit http/https base_url."
        )
    parsed = urlparse(chosen)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Invalid OpenAI-compatible base_url '{chosen}'.")
    if chosen.endswith("/chat/completions"):
        return chosen
    return f"{chosen}/chat/completions"


def _encode_openai_messages(
    messages: Sequence[ProviderMessage],
    *,
    system_prompt: str = "",
) -> list[dict[str, Any]]:
    encoded: list[dict[str, Any]] = []
    if system_prompt.strip():
        encoded.append({"role": "system", "content": system_prompt.strip()})
    for msg in messages:
        if not msg.images:
            encoded.append({"role": msg.role, "content": msg.content})
            continue
        parts: list[dict[str, Any]] = [{"type": "text", "text": msg.content}]
        for img in msg.images:
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{img.mime_type};base64,{img.data_b64}",
                        "detail": img.detail,
                    },
                }
            )
        encoded.append({"role": msg.role, "content": parts})
    return encoded


class OpenAICompatProvider:
    """Unified OpenAI-compatible adapter for OpenAI, OpenRouter, Ollama, and LM Studio."""

    def __init__(
        self,
        *,
        flavor: str = "openai",
        model: str = "gpt-4.1-mini",
        base_url: str = "",
        api_key: str = "",
        supports_vision: bool = True,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] | None = None,
        timeout_s: float = 30.0,
        honeytoken_scanner: HoneytokenScanner | None = None,
    ) -> None:
        norm_flavor = flavor.strip().lower() or "openai_compat"
        self._flavor = norm_flavor
        self._model = validate_provider_model(model, norm_flavor)
        self._url = _resolve_chat_completions_url(norm_flavor, base_url)
        clean_key = api_key.strip()
        host = (urlparse(self._url).hostname or "").lower()
        is_loopback = host in {"127.0.0.1", "localhost", "::1"}
        if not clean_key and norm_flavor not in _LOCAL_NO_AUTH_FLAVORS and not is_loopback:
            raise ProviderAuthError(
                f"Provider '{norm_flavor}' requires an API key (env or Credential Manager).",
                provider=norm_flavor,
            )
        self._api_key = clean_key
        self._supports_vision = bool(supports_vision)
        self._owns_client = http_client is None
        self._client = http_client
        self._clock = clock or time.monotonic
        self._timeout_s = max(1.0, float(timeout_s))
        self._honeytoken_scanner = honeytoken_scanner
        self._secrets = (clean_key,) if clean_key else ()

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout_s)
        return self._client

    @property
    def name(self) -> str:
        return self._flavor

    @property
    def model(self) -> str:
        return self._model

    @property
    def supports_vision(self) -> bool:
        return self._supports_vision

    @property
    def endpoint_url(self) -> str:
        """Resolved `/chat/completions` endpoint URL."""
        return self._url

    def _headers(self) -> dict[str, str]:
        headers = {"content-type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _raise_http_error(self, status_code: int, text: str) -> None:
        if status_code == 429:
            raise ProviderRateLimitError(
                f"{self._flavor} rate limit exceeded (HTTP 429).",
                provider=self._flavor,
                status_code=429,
                secrets=self._secrets,
            )
        if status_code in {401, 403}:
            raise ProviderAuthError(
                f"{self._flavor} authentication failed (HTTP {status_code}).",
                provider=self._flavor,
                status_code=status_code,
                secrets=self._secrets,
            )
        snippet = redact_secrets(text[:200], extra_secrets=self._secrets)
        raise ProviderError(
            f"{self._flavor} HTTP {status_code}: {snippet}",
            provider=self._flavor,
            status_code=status_code,
            secrets=self._secrets,
        )

    async def stream(
        self,
        messages: Sequence[ProviderMessage],
        *,
        system_prompt: str = "",
        temperature: float = 0.1,
        max_tokens: int | None = None,
    ) -> AsyncIterator[ProviderStreamChunk]:
        ensure_no_honeytokens(messages, self._honeytoken_scanner)
        body: dict[str, Any] = {
            "model": self._model,
            "messages": _encode_openai_messages(messages, system_prompt=system_prompt),
            "temperature": temperature,
            "stream": True,
        }
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        if self._flavor in {"openai", "openrouter"}:
            body["stream_options"] = {"include_usage": True}

        started = self._clock()
        emitted_any = False
        ttfb_ms = 0.0
        in_tok = 0
        out_tok = 0
        total_tok = 0
        client = self._get_client()

        try:
            async with client.stream(
                "POST", self._url, headers=self._headers(), json=body, timeout=self._timeout_s
            ) as response:
                if response.status_code >= 400:
                    await response.aread()
                    self._raise_http_error(response.status_code, response.text)

                async for raw_line in response.aiter_lines():
                    stripped = raw_line.strip()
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

                    usage = parsed.get("usage")
                    if isinstance(usage, dict):
                        in_tok = safe_int(usage.get("prompt_tokens"))
                        out_tok = safe_int(usage.get("completion_tokens"))
                        total_tok = safe_int(usage.get("total_tokens")) or (in_tok + out_tok)

                    choices = parsed.get("choices")
                    if not isinstance(choices, list) or not choices:
                        continue
                    first = choices[0]
                    delta = first.get("delta") if isinstance(first, dict) else None
                    if not isinstance(delta, dict):
                        continue
                    text_chunk = delta.get("content")
                    think_chunk = delta.get("reasoning_content") or delta.get("reasoning")
                    text_str = text_chunk if isinstance(text_chunk, str) else ""
                    think_str = think_chunk if isinstance(think_chunk, str) else ""
                    if text_str or think_str:
                        if not emitted_any:
                            ttfb_ms = max(0.0, (self._clock() - started) * 1000.0)
                            emitted_any = True
                        yield ProviderStreamChunk(
                            delta=text_str,
                            provider=self.name,
                            model=self._model,
                            thinking_delta=think_str,
                        )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise ProviderError(
                f"{self._flavor} stream failed: {type(exc).__name__}: {exc}",
                provider=self._flavor,
                secrets=self._secrets,
            ) from exc

        latency_ms = max(0.0, (self._clock() - started) * 1000.0)
        yield ProviderStreamChunk(
            delta="",
            provider=self.name,
            model=self._model,
            done=True,
            telemetry=ProviderTelemetry(
                provider=self.name,
                model=self._model,
                input_tokens=in_tok,
                output_tokens=out_tok,
                total_tokens=total_tok or (in_tok + out_tok),
                ttfb_ms=ttfb_ms or latency_ms,
                latency_ms=latency_ms,
            ),
        )

    async def complete_json(
        self,
        messages: Sequence[ProviderMessage],
        *,
        json_schema: dict[str, Any],
        system_prompt: str = "",
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> JsonCompletionResult:
        ensure_no_honeytokens(messages, self._honeytoken_scanner)
        body: dict[str, Any] = {
            "model": self._model,
            "messages": _encode_openai_messages(messages, system_prompt=system_prompt),
            "temperature": temperature,
            "stream": False,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "sushi_output",
                    "strict": True,
                    "schema": json_schema,
                },
            },
        }
        if max_tokens is not None:
            body["max_tokens"] = max_tokens

        started = self._clock()
        client = self._get_client()
        try:
            response = await client.post(
                self._url, headers=self._headers(), json=body, timeout=self._timeout_s
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise ProviderError(
                f"{self._flavor} JSON request failed: {type(exc).__name__}: {exc}",
                provider=self._flavor,
                secrets=self._secrets,
            ) from exc

        if response.status_code >= 400:
            self._raise_http_error(response.status_code, response.text)

        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderOutputError(
                f"{self._flavor} returned invalid JSON envelope: {exc}",
                provider=self._flavor,
                secrets=self._secrets,
            ) from exc
        if not isinstance(payload, dict):
            raise ProviderOutputError(
                f"{self._flavor} envelope is not a JSON object.",
                provider=self._flavor,
                secrets=self._secrets,
            )

        choices = payload.get("choices")
        first = choices[0] if isinstance(choices, list) and choices else None
        msg = first.get("message") if isinstance(first, dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        raw_text = content if isinstance(content, str) else ""
        data = parse_json_object(raw_text, provider=self._flavor, secrets=self._secrets)

        raw_usage = payload.get("usage")
        usage = raw_usage if isinstance(raw_usage, dict) else {}
        in_tok = safe_int(usage.get("prompt_tokens"))
        out_tok = safe_int(usage.get("completion_tokens"))
        total_tok = safe_int(usage.get("total_tokens")) or (in_tok + out_tok)
        latency_ms = max(0.0, (self._clock() - started) * 1000.0)
        return JsonCompletionResult(
            data=data,
            raw_text=raw_text,
            telemetry=ProviderTelemetry(
                provider=self.name,
                model=self._model,
                input_tokens=in_tok,
                output_tokens=out_tok,
                total_tokens=total_tok,
                ttfb_ms=latency_ms,
                latency_ms=latency_ms,
            ),
        )

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None


__all__ = ["OpenAICompatProvider"]
