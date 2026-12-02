"""Verified late-2026 free LLM fallback router for Project Sushi."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import httpx

from sushi.core.config import SushiConfig, validate_model_allowed

logger = logging.getLogger(__name__)

COOLDOWN_SECONDS = 60.0
FAST_TIMEOUT_SECONDS = 20.0
REASONING_TIMEOUT_SECONDS = 45.0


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
        self.failures = tuple(failures)
        summary = "; ".join(
            f"{f.provider}:{f.model}[{f.status_code or 'err'}]={f.reason}"
            for f in self.failures
        )
        super().__init__(f"All providers exhausted for profile '{profile.value}': {summary}")


class MidStreamError(RouterError):
    """Raised when a streaming response fails after already emitting tokens."""

    def __init__(self, provider: str, model: str, reason: str) -> None:
        self.provider = provider
        self.model = model
        self.reason = reason
        super().__init__(f"Mid-stream failure on {provider}:{model}: {reason}")


@dataclass(frozen=True, slots=True)
class ChatMessage:
    """Normalized chat message across all providers."""

    role: str
    content: str


@dataclass(frozen=True, slots=True)
class RouterResponse:
    """Completed non-streaming LLM response."""

    text: str
    provider: str
    model: str
    latency_ms: float


@dataclass(frozen=True, slots=True)
class StreamChunk:
    """Single streamed text delta."""

    delta: str
    provider: str
    model: str


@dataclass(frozen=True, slots=True)
class _Candidate:
    provider: str
    model: str
    api_key: str
    extra: str = ""


class _CandidateAttemptError(Exception):
    """Internal control-flow exception wrapping a single candidate failure."""

    def __init__(
        self,
        *,
        status_code: int | None,
        reason: str,
        retryable_transient: bool = False,
        rate_limited: bool = False,
    ) -> None:
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason
        self.retryable_transient = retryable_transient
        self.rate_limited = rate_limited


def _profile_timeout(profile: TaskProfile) -> float:
    return REASONING_TIMEOUT_SECONDS if profile == TaskProfile.REASONING else FAST_TIMEOUT_SECONDS


def _openai_endpoint(provider: str) -> str:
    endpoints = {
        "groq": "https://api.groq.com/openai/v1/chat/completions",
        "openrouter": "https://openrouter.ai/api/v1/chat/completions",
        "nvidia_nim": "https://integrate.api.nvidia.com/v1/chat/completions",
    }
    if provider not in endpoints:
        raise RouterError(f"Unsupported OpenAI-compatible provider '{provider}'.")
    return endpoints[provider]


def _extract_gemini_text(payload: dict[str, Any]) -> str:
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
    texts = [
        p["text"]
        for p in parts
        if isinstance(p, dict) and isinstance(p.get("text"), str)
    ]
    return "".join(texts)


def _extract_openai_text(payload: dict[str, Any]) -> str:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise _CandidateAttemptError(status_code=None, reason="Empty OpenAI-style choices")
    first = choices[0]
    msg = first.get("message") if isinstance(first, dict) else None
    content = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(content, str):
        raise _CandidateAttemptError(status_code=None, reason="Missing message content")
    return content


def _extract_sse_delta(provider: str, data: dict[str, Any]) -> str:
    if provider == "gemini":
        candidates = data.get("candidates")
        if (
            not isinstance(candidates, list)
            or not candidates
            or not isinstance(candidates[0], dict)
        ):
            return ""
        content = candidates[0].get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list):
            return ""
        return "".join(
            p["text"]
            for p in parts
            if isinstance(p, dict) and isinstance(p.get("text"), str)
        )
    if provider == "cloudflare":
        response_val = data.get("response")
        return response_val if isinstance(response_val, str) else ""
    choices = data.get("choices")
    if (
        not isinstance(choices, list)
        or not choices
        or not isinstance(choices[0], dict)
    ):
        return ""
    delta = choices[0].get("delta")
    content = delta.get("content") if isinstance(delta, dict) else None
    return content if isinstance(content, str) else ""


def _build_gemini_body(messages: Sequence[ChatMessage]) -> dict[str, Any]:
    system_parts: list[dict[str, str]] = []
    contents: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "system":
            system_parts.append({"text": msg.content})
        else:
            gemini_role = "model" if msg.role == "assistant" else "user"
            contents.append({"role": gemini_role, "parts": [{"text": msg.content}]})
    body: dict[str, Any] = {"contents": contents or [{"role": "user", "parts": [{"text": ""}]}]}
    if system_parts:
        body["systemInstruction"] = {"parts": system_parts}
    return body


class LLMRouter:
    """Verified late-2026 free-tier LLM router with cooldowns, retries, and banlist guard."""

    def __init__(
        self,
        config: SushiConfig,
        *,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        config.validate()
        self._config = config
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient()
        self._clock = clock or time.monotonic
        self._sleep = sleep_fn or asyncio.sleep
        self._cooldowns: dict[tuple[str, str], float] = {}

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

    def _build_candidates(
        self,
        profile: TaskProfile,
        *,
        model_override: str | None = None,
        provider_override: str | None = None,
        exclude_providers: Collection[str] | None = None,
        exclude_models: Collection[str] | None = None,
    ) -> list[_Candidate]:
        cfg = self._config
        excluded_provs = {p.strip().lower() for p in (exclude_providers or ()) if p.strip()}
        excluded_mods = {m.strip().lower() for m in (exclude_models or ()) if m.strip()}

        def _is_excluded(provider: str, model: str) -> bool:
            return provider.lower() in excluded_provs or model.lower() in excluded_mods

        if provider_override is not None:
            prov_val = provider_override.strip().lower()
            validate_model_allowed(model_override or "", provider=prov_val)
            model_val = model_override or self._default_model_for_provider(prov_val)
            validate_model_allowed(model_val, provider=prov_val)
            key, extra = self._credentials_for(prov_val)
            if not key or _is_excluded(prov_val, model_val):
                return []
            return [_Candidate(provider=prov_val, model=model_val, api_key=key, extra=extra)]

        if model_override is not None:
            validate_model_allowed(model_override)
            prov_val = self._infer_provider(model_override)
            validate_model_allowed(model_override, provider=prov_val)
            key, extra = self._credentials_for(prov_val)
            if not key or _is_excluded(prov_val, model_override):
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
            ]
        elif profile == TaskProfile.REASONING:
            raw_chain = [
                ("gemini", cfg.reasoning_model),
                ("gemini", cfg.primary_model),
                ("groq", cfg.groq_fast_model),
                ("openrouter", cfg.openrouter_model),
                ("nvidia_nim", cfg.nvidia_nim_model),
                ("cloudflare", cfg.cloudflare_model),
            ]
        else:  # CRITIC: strictly non-Gemini
            raw_chain = [
                ("groq", cfg.groq_critic_model),
                ("groq", cfg.groq_fast_model),
                ("openrouter", cfg.openrouter_model),
                ("nvidia_nim", cfg.nvidia_nim_model),
            ]

        candidates: list[_Candidate] = []
        for provider, model in raw_chain:
            validate_model_allowed(model, provider=provider)
            if _is_excluded(provider, model):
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
        }
        if provider not in defaults:
            raise RouterError(f"Unsupported provider override '{provider}'.")
        return defaults[provider]

    def _infer_provider(self, model: str) -> str:
        cfg = self._config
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

        low = model.lower()
        if "gemini" in low:
            return "gemini"
        if "openrouter" in low:
            return "openrouter"
        if low.startswith("@cf/"):
            return "cloudflare"
        if "nvidia" in low or "qwen2.5" in low:
            return "nvidia_nim"
        if "gpt-oss" in low or "qwen3.8" in low or "whisper" in low:
            return "groq"
        raise RouterError(
            f"Cannot infer provider for model '{model}'; pass provider_override explicitly."
        )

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
        if provider == "cloudflare":
            if cfg.cloudflare_account_id and cfg.cloudflare_api_token:
                return cfg.cloudflare_api_token, cfg.cloudflare_account_id
            return "", ""
        return "", ""

    def _build_request(
        self,
        candidate: _Candidate,
        messages: Sequence[ChatMessage],
        *,
        stream: bool,
        temperature: float,
        max_tokens: int | None,
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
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

        url = _openai_endpoint(candidate.provider)
        headers = {
            "Authorization": f"Bearer {candidate.api_key}",
            "content-type": "application/json",
        }
        body = {
            "model": candidate.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "temperature": temperature,
            "stream": stream,
        }
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        return url, headers, body

    def _classify_http_error(self, response: httpx.Response) -> _CandidateAttemptError:
        status = response.status_code
        snippet = response.text[:240].strip() or f"HTTP {status}"
        if status == 429:
            return _CandidateAttemptError(
                status_code=status, reason=snippet, rate_limited=True
            )
        if 500 <= status < 600:
            return _CandidateAttemptError(
                status_code=status, reason=snippet, retryable_transient=True
            )
        return _CandidateAttemptError(status_code=status, reason=snippet)

    async def _call_once(
        self,
        candidate: _Candidate,
        messages: Sequence[ChatMessage],
        *,
        timeout: float,
        temperature: float,
        max_tokens: int | None,
    ) -> str:
        url, headers, body = self._build_request(
            candidate,
            messages,
            stream=False,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        try:
            response = await self._client.post(
                url, headers=headers, json=body, timeout=timeout
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise _CandidateAttemptError(
                status_code=None,
                reason=f"{type(exc).__name__}: {exc}",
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

        if candidate.provider == "gemini":
            text = _extract_gemini_text(payload)
        elif candidate.provider == "cloudflare":
            result_obj = payload.get("result", {})
            text = str(result_obj.get("response", "")) if isinstance(result_obj, dict) else ""
        else:
            text = _extract_openai_text(payload)

        if not text:
            raise _CandidateAttemptError(
                status_code=response.status_code, reason="Provider returned empty text"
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
    ) -> RouterResponse:
        """Execute a non-streaming LLM request across the verified fallback chain."""
        candidates = self._build_candidates(
            profile,
            model_override=model_override,
            provider_override=provider_override,
            exclude_providers=exclude_providers,
            exclude_models=exclude_models,
        )
        timeout = _profile_timeout(profile)
        failures: list[ProviderFailure] = []

        for candidate in candidates:
            if self._is_in_cooldown(candidate.provider, candidate.model):
                failures.append(
                    ProviderFailure(
                        provider=candidate.provider,
                        model=candidate.model,
                        status_code=429,
                        reason="Skipped during active 60s 429 cooldown",
                    )
                )
                continue

            for attempt in range(2):
                started = self._clock()
                try:
                    text = await self._call_once(
                        candidate,
                        messages,
                        timeout=timeout,
                        temperature=temperature,
                        max_tokens=max_tokens,
                    )
                    latency_ms = max(0.0, (self._clock() - started) * 1000.0)
                    return RouterResponse(
                        text=text,
                        provider=candidate.provider,
                        model=candidate.model,
                        latency_ms=latency_ms,
                    )
                except _CandidateAttemptError as err:
                    if err.rate_limited:
                        self._mark_cooldown(candidate.provider, candidate.model)
                        logger.warning(
                            "router.rate_limited provider=%s model=%s",
                            candidate.provider,
                            candidate.model,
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
                    if err.retryable_transient and attempt == 0:
                        jitter = random.uniform(0.75, 1.25)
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
    ) -> AsyncIterator[StreamChunk]:
        """Stream LLM deltas, allowing failover only before the first emitted token."""
        candidates = self._build_candidates(
            profile,
            model_override=model_override,
            provider_override=provider_override,
        )
        timeout = _profile_timeout(profile)
        failures: list[ProviderFailure] = []

        for candidate in candidates:
            if self._is_in_cooldown(candidate.provider, candidate.model):
                failures.append(
                    ProviderFailure(
                        provider=candidate.provider,
                        model=candidate.model,
                        status_code=429,
                        reason="Skipped during active 60s 429 cooldown",
                    )
                )
                continue

            url, headers, body = self._build_request(
                candidate,
                messages,
                stream=True,
                temperature=temperature,
                max_tokens=max_tokens,
            )

            for attempt in range(2):
                emitted_any = False
                try:
                    async with self._client.stream(
                        "POST", url, headers=headers, json=body, timeout=timeout
                    ) as response:
                        if response.status_code >= 400:
                            await response.aread()
                            raise self._classify_http_error(response)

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
                            delta = _extract_sse_delta(candidate.provider, parsed)
                            if delta:
                                emitted_any = True
                                yield StreamChunk(
                                    delta=delta,
                                    provider=candidate.provider,
                                    model=candidate.model,
                                )
                    if emitted_any:
                        return
                    raise _CandidateAttemptError(
                        status_code=200, reason="Stream ended with zero tokens"
                    )
                except _CandidateAttemptError as err:
                    if err.rate_limited:
                        self._mark_cooldown(candidate.provider, candidate.model)
                        failures.append(
                            ProviderFailure(
                                provider=candidate.provider,
                                model=candidate.model,
                                status_code=err.status_code,
                                reason=err.reason,
                            )
                        )
                        break
                    if err.retryable_transient and attempt == 0:
                        await self._sleep(random.uniform(0.75, 1.25))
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
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    reason = f"{type(exc).__name__}: {exc}"
                    if emitted_any:
                        raise MidStreamError(candidate.provider, candidate.model, reason) from exc
                    if attempt == 0:
                        await self._sleep(random.uniform(0.75, 1.25))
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
