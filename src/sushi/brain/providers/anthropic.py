"""Anthropic Messages streaming API provider with vision and structured JSON tool output."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Callable, Sequence
from typing import TYPE_CHECKING, Any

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

DEFAULT_ANTHROPIC_BASE_URL = "https://api.anthropic.com"
ANTHROPIC_VERSION = "2023-06-01"


def _build_anthropic_messages(
    messages: Sequence[ProviderMessage],
    *,
    system_prompt: str = "",
) -> tuple[str, list[dict[str, Any]]]:
    sys_parts: list[str] = []
    if system_prompt.strip():
        sys_parts.append(system_prompt.strip())
    encoded: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "system":
            if msg.content.strip():
                sys_parts.append(msg.content.strip())
            continue
        role = "assistant" if msg.role == "assistant" else "user"
        if not msg.images:
            encoded.append({"role": role, "content": msg.content})
            continue
        blocks: list[dict[str, Any]] = []
        for img in msg.images:
            blocks.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": img.mime_type,
                        "data": img.data_b64,
                    },
                }
            )
        if msg.content:
            blocks.append({"type": "text", "text": msg.content})
        encoded.append({"role": role, "content": blocks})
    return "\n\n".join(sys_parts), encoded


class AnthropicProvider:
    """Async Anthropic Messages streaming & structured JSON provider with vision."""

    def __init__(
        self,
        *,
        model: str = "claude-sonnet-4-5",
        api_key: str,
        base_url: str = DEFAULT_ANTHROPIC_BASE_URL,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] | None = None,
        timeout_s: float = 30.0,
        default_max_tokens: int = 2048,
        honeytoken_scanner: HoneytokenScanner | None = None,
    ) -> None:
        clean_key = api_key.strip()
        if not clean_key:
            raise ProviderAuthError(
                "Anthropic API key is required "
                "(set ANTHROPIC_API_KEY or store via Credential Manager).",
                provider="anthropic",
            )
        self._model = validate_provider_model(model, "anthropic")
        self._api_key = clean_key
        self._base_url = base_url.rstrip("/")
        self._owns_client = http_client is None
        self._client = http_client
        self._clock = clock or time.monotonic
        self._timeout_s = max(1.0, float(timeout_s))
        self._default_max_tokens = max(64, int(default_max_tokens))
        self._honeytoken_scanner = honeytoken_scanner
        self._secrets = (clean_key,)

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout_s)
        return self._client

    @property
    def name(self) -> str:
        return "anthropic"

    @property
    def model(self) -> str:
        return self._model

    @property
    def supports_vision(self) -> bool:
        return True

    def _headers(self) -> dict[str, str]:
        return {
            "x-api-key": self._api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }

    def _raise_http_error(self, status_code: int, text: str) -> None:
        if status_code == 429:
            raise ProviderRateLimitError(
                "Anthropic rate limit exceeded (HTTP 429).",
                provider=self.name,
                status_code=429,
                secrets=self._secrets,
            )
        if status_code in {401, 403}:
            raise ProviderAuthError(
                f"Anthropic authentication failed (HTTP {status_code}).",
                provider=self.name,
                status_code=status_code,
                secrets=self._secrets,
            )
        snippet = redact_secrets(text[:200], extra_secrets=self._secrets)
        raise ProviderError(
            f"Anthropic HTTP {status_code}: {snippet}",
            provider=self.name,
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
        sys_text, encoded = _build_anthropic_messages(messages, system_prompt=system_prompt)
        body: dict[str, Any] = {
            "model": self._model,
            "messages": encoded,
            "max_tokens": max_tokens or self._default_max_tokens,
            "temperature": temperature,
            "stream": True,
        }
        if sys_text:
            body["system"] = sys_text

        url = f"{self._base_url}/v1/messages"
        started = self._clock()
        emitted_any = False
        ttfb_ms = 0.0
        in_tok = 0
        out_tok = 0
        client = self._get_client()

        try:
            async with client.stream(
                "POST", url, headers=self._headers(), json=body, timeout=self._timeout_s
            ) as response:
                if response.status_code >= 400:
                    await response.aread()
                    self._raise_http_error(response.status_code, response.text)

                async for raw_line in response.aiter_lines():
                    stripped = raw_line.strip()
                    if not stripped or not stripped.startswith("data:"):
                        continue
                    raw_data = stripped[5:].strip()
                    if not raw_data or raw_data == "[DONE]":
                        continue
                    try:
                        parsed = json.loads(raw_data)
                    except ValueError:
                        continue
                    if not isinstance(parsed, dict):
                        continue

                    ev_type = str(parsed.get("type") or "")
                    if ev_type == "message_start":
                        msg_obj = parsed.get("message")
                        if isinstance(msg_obj, dict) and isinstance(msg_obj.get("usage"), dict):
                            in_tok = safe_int(msg_obj["usage"].get("input_tokens"))
                    elif ev_type == "message_delta":
                        usage_obj = parsed.get("usage")
                        if isinstance(usage_obj, dict):
                            out_tok = safe_int(usage_obj.get("output_tokens"))
                    elif ev_type == "content_block_delta":
                        delta = parsed.get("delta")
                        if not isinstance(delta, dict):
                            continue
                        dtype = str(delta.get("type") or "")
                        if dtype == "text_delta":
                            text_chunk = delta.get("text")
                            if isinstance(text_chunk, str) and text_chunk:
                                if not emitted_any:
                                    ttfb_ms = max(0.0, (self._clock() - started) * 1000.0)
                                    emitted_any = True
                                yield ProviderStreamChunk(
                                    delta=text_chunk,
                                    provider=self.name,
                                    model=self._model,
                                )
                        elif dtype == "thinking_delta":
                            think_chunk = delta.get("thinking")
                            if isinstance(think_chunk, str) and think_chunk:
                                if not emitted_any:
                                    ttfb_ms = max(0.0, (self._clock() - started) * 1000.0)
                                    emitted_any = True
                                yield ProviderStreamChunk(
                                    delta="",
                                    provider=self.name,
                                    model=self._model,
                                    thinking_delta=think_chunk,
                                )
                    elif ev_type == "message_stop":
                        break
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise ProviderError(
                f"Anthropic stream failed: {type(exc).__name__}: {exc}",
                provider=self.name,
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
                total_tokens=in_tok + out_tok,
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
        sys_text, encoded = _build_anthropic_messages(messages, system_prompt=system_prompt)
        body: dict[str, Any] = {
            "model": self._model,
            "messages": encoded,
            "max_tokens": max_tokens or self._default_max_tokens,
            "temperature": temperature,
            "tools": [
                {
                    "name": "emit_structured_json",
                    "description": "Return the structured JSON response matching the schema.",
                    "input_schema": json_schema,
                }
            ],
            "tool_choice": {"type": "tool", "name": "emit_structured_json"},
        }
        if sys_text:
            body["system"] = sys_text

        url = f"{self._base_url}/v1/messages"
        started = self._clock()
        client = self._get_client()
        try:
            response = await client.post(
                url, headers=self._headers(), json=body, timeout=self._timeout_s
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise ProviderError(
                f"Anthropic JSON request failed: {type(exc).__name__}: {exc}",
                provider=self.name,
                secrets=self._secrets,
            ) from exc

        if response.status_code >= 400:
            self._raise_http_error(response.status_code, response.text)

        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderOutputError(
                f"Anthropic returned invalid JSON envelope: {exc}",
                provider=self.name,
                secrets=self._secrets,
            ) from exc
        if not isinstance(payload, dict):
            raise ProviderOutputError(
                "Anthropic envelope is not a JSON object.",
                provider=self.name,
                secrets=self._secrets,
            )

        content_blocks = payload.get("content")
        data: dict[str, Any] | None = None
        raw_text = ""
        if isinstance(content_blocks, list):
            for block in content_blocks:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use" and isinstance(block.get("input"), dict):
                    data = dict(block["input"])
                    raw_text = json.dumps(data)
                    break
                if block.get("type") == "text" and isinstance(block.get("text"), str):
                    raw_text += block["text"]

        if data is None:
            data = parse_json_object(raw_text, provider=self.name, secrets=self._secrets)

        raw_usage = payload.get("usage")
        usage = raw_usage if isinstance(raw_usage, dict) else {}
        in_tok = safe_int(usage.get("input_tokens"))
        out_tok = safe_int(usage.get("output_tokens"))
        latency_ms = max(0.0, (self._clock() - started) * 1000.0)
        return JsonCompletionResult(
            data=data,
            raw_text=raw_text,
            telemetry=ProviderTelemetry(
                provider=self.name,
                model=self._model,
                input_tokens=in_tok,
                output_tokens=out_tok,
                total_tokens=in_tok + out_tok,
                ttfb_ms=latency_ms,
                latency_ms=latency_ms,
            ),
        )

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None


__all__ = ["ANTHROPIC_VERSION", "AnthropicProvider", "DEFAULT_ANTHROPIC_BASE_URL"]
