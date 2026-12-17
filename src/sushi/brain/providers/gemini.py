"""Google Gemini API provider with 3-account `agy` quota rotation and optional CLI fallback."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import re
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast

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
from sushi.core.redaction import redact_secrets, scrub_child_env

if TYPE_CHECKING:
    from sushi.config.keyring_store import CredentialKeyringStore
    from sushi.core.honeytoken import HoneytokenScanner

logger = logging.getLogger(__name__)

DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_COOLDOWN_S = 60.0
_AGY_QUOTA_RE = re.compile(
    r"\b(?:resource_exhausted|quota[\s_-]*(?:exceeded|exhausted|limit|reached|depleted)"
    r"|too\s+many\s+requests|insufficient[\s_-]*quota|credits?[\s_-]*exhausted"
    r"|(?:http|status|code)[\s:=]*429)\b"
    r"|\b429\b",
    re.IGNORECASE,
)
_AGY_AUTH_RE = re.compile(
    r"\b(?:unauthenticated|invalid_grant|not\s+logged\s+in|login\s+required"
    r"|authentication[\s_-]*(?:error|failed|required)|(?:http|status|code)[\s:=]*401)\b",
    re.IGNORECASE,
)


class AgyFailoverProtocol(Protocol):
    """Contract matching `scripts/agy_accounts.py` for 3-account `agy` failover."""

    def get_ordered_accounts(self) -> list[str]: ...

    def is_account_in_quota_cooldown(self, name: str) -> bool: ...

    def use_account(self, name: str) -> Any: ...

    def mark_account_quota_exhausted(
        self, name: str, retry_after_s: float, reason: str = ""
    ) -> float: ...

    def clear_account_quota_exhausted(self, name: str) -> None: ...


def _load_default_agy_failover() -> AgyFailoverProtocol | None:
    """Lazily load `scripts/agy_accounts.py` only on Windows when saved profiles exist."""
    if sys.platform != "win32":
        return None
    manifest_path = Path.home() / ".gemini" / "agy-profiles" / "manifest.json"
    if not manifest_path.is_file():
        return None
    script_path = Path(__file__).resolve().parents[4] / "scripts" / "agy_accounts.py"
    if not script_path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("sushi_agy_accounts", script_path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return cast(AgyFailoverProtocol, mod)


@dataclass(frozen=True, slots=True)
class AgyAccountSlot:
    """Single Gemini/`agy` credential slot participating in 3-account quota rotation."""

    account: str
    api_key: str = ""


def _build_gemini_payload(
    messages: Sequence[ProviderMessage],
    *,
    system_prompt: str = "",
    temperature: float = 0.1,
    max_tokens: int | None = None,
    json_schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    system_parts: list[dict[str, str]] = []
    if system_prompt.strip():
        system_parts.append({"text": system_prompt.strip()})

    contents: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "system":
            if msg.content.strip():
                system_parts.append({"text": msg.content})
            continue
        role = "model" if msg.role == "assistant" else "user"
        parts: list[dict[str, Any]] = []
        if msg.content:
            parts.append({"text": msg.content})
        for img in msg.images:
            parts.append({"inlineData": {"mimeType": img.mime_type, "data": img.data_b64}})
        if not parts:
            parts.append({"text": ""})
        contents.append({"role": role, "parts": parts})

    gen_cfg: dict[str, Any] = {"temperature": temperature}
    if max_tokens is not None:
        gen_cfg["maxOutputTokens"] = max_tokens
    if json_schema is not None:
        gen_cfg["responseMimeType"] = "application/json"
        gen_cfg["responseSchema"] = json_schema

    body: dict[str, Any] = {
        "contents": contents or [{"role": "user", "parts": [{"text": ""}]}],
        "generationConfig": gen_cfg,
    }
    if system_parts:
        body["systemInstruction"] = {"parts": system_parts}
    return body


def _extract_gemini_parts(payload: dict[str, Any]) -> tuple[str, str]:
    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return "", ""
    first = candidates[0]
    if not isinstance(first, dict):
        return "", ""
    content = first.get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        return "", ""
    texts: list[str] = []
    thoughts: list[str] = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        txt = part.get("text")
        if not isinstance(txt, str):
            continue
        if part.get("thought") is True:
            thoughts.append(txt)
        else:
            texts.append(txt)
    return "".join(texts), "".join(thoughts)


def _extract_usage(payload: dict[str, Any]) -> tuple[int, int, int]:
    meta = payload.get("usageMetadata")
    if not isinstance(meta, dict):
        return 0, 0, 0
    in_tok = safe_int(meta.get("promptTokenCount"))
    out_tok = safe_int(meta.get("candidatesTokenCount"))
    total_tok = safe_int(meta.get("totalTokenCount")) or (in_tok + out_tok)
    return in_tok, out_tok, total_tok


class GeminiProvider:
    """Async Gemini streaming/JSON provider with 3-account `agy` failover & cooldown rotation."""

    def __init__(
        self,
        *,
        model: str = "gemini-4-hydrogen",
        api_keys: Sequence[str] = (),
        account_names: Sequence[str] = ("acct1", "acct2", "acct3"),
        keyring_store: CredentialKeyringStore | None = None,
        base_url: str = DEFAULT_GEMINI_BASE_URL,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] | None = None,
        cooldown_s: float = DEFAULT_COOLDOWN_S,
        timeout_s: float = 30.0,
        use_agy_cli: bool = False,
        use_agy_profiles: bool = False,
        agy_bin: str = "agy",
        agy_failover: AgyFailoverProtocol | None = None,
        honeytoken_scanner: HoneytokenScanner | None = None,
    ) -> None:
        self._model = validate_provider_model(model, "gemini")
        self._base_url = base_url.rstrip("/")
        self._owns_client = http_client is None
        self._client = http_client
        self._clock = clock or time.monotonic
        self._cooldown_s = max(1.0, float(cooldown_s))
        self._timeout_s = max(1.0, float(timeout_s))
        self._use_agy_cli = bool(use_agy_cli)
        self._agy_bin = agy_bin.strip() or "agy"
        self._agy_failover: AgyFailoverProtocol | None = agy_failover
        if (
            self._agy_failover is None
            and self._use_agy_cli
            and use_agy_profiles
        ):
            self._agy_failover = _load_default_agy_failover()
        self._honeytoken_scanner = honeytoken_scanner
        self._cooldowns: dict[str, float] = {}
        self._slots = self._resolve_slots(api_keys, account_names, keyring_store)
        self._secrets = tuple(s.api_key for s in self._slots if s.api_key)

    def _resolve_slots(
        self,
        api_keys: Sequence[str],
        account_names: Sequence[str],
        keyring_store: CredentialKeyringStore | None,
    ) -> tuple[AgyAccountSlot, ...]:
        cleaned_names = [n.strip() for n in account_names if n.strip()]
        if not cleaned_names:
            cleaned_names = ["acct1", "acct2", "acct3"]

        slots: list[AgyAccountSlot] = []
        # Isolate explicit `agy` CLI/OAuth routing from GEMINI_API_KEY / API-key slots
        if self._use_agy_cli:
            if self._agy_failover is not None:
                ordered = [
                    a.strip()
                    for a in self._agy_failover.get_ordered_accounts()
                    if a.strip()
                ]
                if ordered:
                    cleaned_names = ordered
            for acct in cleaned_names[:3]:
                slots.append(AgyAccountSlot(account=acct, api_key=""))
            return tuple(slots)

        cleaned_keys = [k.strip() for k in api_keys if k and k.strip()]
        if cleaned_keys:
            for idx, key in enumerate(cleaned_keys[:3]):
                acct = cleaned_names[idx] if idx < len(cleaned_names) else f"acct{idx + 1}"
                slots.append(AgyAccountSlot(account=acct, api_key=key))
            return tuple(slots)

        if keyring_store is not None:
            for acct in cleaned_names[:3]:
                kr_key = keyring_store.get_api_key("gemini", account=acct)
                if not kr_key:
                    kr_key = keyring_store.get_api_key("agy", account=acct)
                if kr_key:
                    slots.append(AgyAccountSlot(account=acct, api_key=kr_key))
            if not slots:
                default_key = keyring_store.get_api_key("gemini") or keyring_store.get_api_key(
                    "agy"
                )
                if default_key:
                    slots.append(AgyAccountSlot(account="default", api_key=default_key))

        return tuple(slots)

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout_s)
        return self._client

    @property
    def name(self) -> str:
        return "gemini"

    @property
    def model(self) -> str:
        return self._model

    @property
    def supports_vision(self) -> bool:
        return True

    @property
    def slots(self) -> tuple[AgyAccountSlot, ...]:
        """Configured account slots in rotation order."""
        return self._slots

    def _is_slot_cooled(self, account: str) -> bool:
        if (
            self._agy_failover is not None
            and not self._secrets
            and self._agy_failover.is_account_in_quota_cooldown(account)
        ):
            return True
        until = self._cooldowns.get(account)
        if until is None:
            return False
        if self._clock() < until:
            return True
        self._cooldowns.pop(account, None)
        return False

    def _mark_slot_cooldown(self, account: str, *, reason: str = "429") -> None:
        self._cooldowns[account] = self._clock() + self._cooldown_s
        if self._agy_failover is not None and not self._secrets:
            self._agy_failover.mark_account_quota_exhausted(
                account, self._cooldown_s, reason=reason
            )

    def _active_slots(self) -> list[AgyAccountSlot]:
        if not self._slots:
            raise ProviderAuthError(
                "No Gemini API keys or `agy` account slots configured.",
                provider=self.name,
            )
        active = [s for s in self._slots if not self._is_slot_cooled(s.account)]
        if not active:
            raise ProviderRateLimitError(
                "All configured Gemini/agy account slots are in 429 quota cooldown.",
                provider=self.name,
                status_code=429,
                secrets=self._secrets,
            )
        return active

    async def _run_agy_cli_once(
        self,
        slot: AgyAccountSlot,
        messages: Sequence[ProviderMessage],
        *,
        system_prompt: str,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        from sushi.bridge.antigravity import resolve_agy_executable

        exe = resolve_agy_executable(self._agy_bin)
        prompt_parts: list[str] = []
        if system_prompt.strip():
            prompt_parts.append(f"[System]\n{system_prompt.strip()}")
        for msg in messages:
            prompt_parts.append(f"[{msg.role}]\n{msg.content}")
        if json_schema is not None:
            prompt_parts.append(
                f"Respond ONLY with valid JSON matching schema: {json.dumps(json_schema)}"
            )
        full_prompt = "\n\n".join(prompt_parts)
        if self._agy_failover is not None:
            await asyncio.to_thread(self._agy_failover.use_account, slot.account)
        env = scrub_child_env(extra_allowed={"AGY_ACCOUNT": slot.account})

        def _invoke() -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [exe, "-p", full_prompt, "--output-format", "text"],
                shell=False,
                env=env,
                capture_output=True,
                text=True,
                timeout=self._timeout_s,
                check=False,
            )

        try:
            proc = await asyncio.to_thread(_invoke)
        except subprocess.TimeoutExpired as exc:
            raise ProviderError(
                f"agy CLI timed out after {self._timeout_s:.1f}s for account '{slot.account}'.",
                provider=self.name,
            ) from exc
        combined = f"{proc.stdout}\n{proc.stderr}"
        if proc.returncode != 0:
            if _AGY_QUOTA_RE.search(combined):
                self._mark_slot_cooldown(slot.account, reason=combined[:200])
                raise ProviderRateLimitError(
                    f"agy account '{slot.account}' quota exhausted.",
                    provider=self.name,
                    status_code=429,
                )
            if _AGY_AUTH_RE.search(combined):
                raise ProviderAuthError(
                    f"agy account '{slot.account}' authentication failed.",
                    provider=self.name,
                    status_code=401,
                )
            raise ProviderError(
                f"agy CLI exited {proc.returncode}: {proc.stderr.strip()[:200]}",
                provider=self.name,
            )
        if self._agy_failover is not None:
            self._agy_failover.clear_account_quota_exhausted(slot.account)
        return proc.stdout

    async def stream(
        self,
        messages: Sequence[ProviderMessage],
        *,
        system_prompt: str = "",
        temperature: float = 0.1,
        max_tokens: int | None = None,
    ) -> AsyncIterator[ProviderStreamChunk]:
        ensure_no_honeytokens(messages, self._honeytoken_scanner)
        slots = self._active_slots()
        payload = _build_gemini_payload(
            messages,
            system_prompt=system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        url = f"{self._base_url}/models/{self._model}:streamGenerateContent?alt=sse"
        last_rate_limit: ProviderRateLimitError | None = None

        for slot in slots:
            started = self._clock()
            if self._use_agy_cli:
                try:
                    text = await self._run_agy_cli_once(
                        slot, messages, system_prompt=system_prompt
                    )
                except ProviderRateLimitError as exc:
                    last_rate_limit = exc
                    continue
                elapsed_ms = max(0.0, (self._clock() - started) * 1000.0)
                if text:
                    yield ProviderStreamChunk(delta=text, provider=self.name, model=self._model)
                yield ProviderStreamChunk(
                    delta="",
                    provider=self.name,
                    model=self._model,
                    done=True,
                    telemetry=ProviderTelemetry(
                        provider=self.name,
                        model=self._model,
                        account=slot.account,
                        ttfb_ms=elapsed_ms,
                        latency_ms=elapsed_ms,
                    ),
                )
                return

            headers = {"x-goog-api-key": slot.api_key, "content-type": "application/json"}
            client = self._get_client()
            emitted_any = False
            ttfb_ms = 0.0
            in_tok = 0
            out_tok = 0
            total_tok = 0
            retry_next_slot = False

            try:
                async with client.stream(
                    "POST", url, headers=headers, json=payload, timeout=self._timeout_s
                ) as response:
                    if response.status_code == 429:
                        await response.aread()
                        self._mark_slot_cooldown(slot.account)
                        logger.warning("gemini.slot_429_rotate account=%s", slot.account)
                        last_rate_limit = ProviderRateLimitError(
                            f"Gemini quota exceeded on slot '{slot.account}'.",
                            provider=self.name,
                            status_code=429,
                            secrets=self._secrets,
                        )
                        retry_next_slot = True
                    elif response.status_code in {401, 403}:
                        await response.aread()
                        raise ProviderAuthError(
                            f"Gemini authentication failed ({response.status_code}) "
                            f"on slot '{slot.account}'.",
                            provider=self.name,
                            status_code=response.status_code,
                            secrets=self._secrets,
                        )
                    elif response.status_code >= 400:
                        await response.aread()
                        snippet = redact_secrets(response.text[:200], extra_secrets=self._secrets)
                        raise ProviderError(
                            f"Gemini HTTP {response.status_code}: {snippet}",
                            provider=self.name,
                            status_code=response.status_code,
                            secrets=self._secrets,
                        )
                    else:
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
                            u_in, u_out, u_tot = _extract_usage(parsed)
                            if u_in or u_out or u_tot:
                                in_tok, out_tok, total_tok = u_in, u_out, u_tot
                            text_delta, thought_delta = _extract_gemini_parts(parsed)
                            if text_delta or thought_delta:
                                if not emitted_any:
                                    ttfb_ms = max(0.0, (self._clock() - started) * 1000.0)
                                    emitted_any = True
                                yield ProviderStreamChunk(
                                    delta=text_delta,
                                    provider=self.name,
                                    model=self._model,
                                    thinking_delta=thought_delta,
                                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if emitted_any:
                    raise ProviderError(
                        f"Gemini stream interrupted: {type(exc).__name__}",
                        provider=self.name,
                        secrets=self._secrets,
                    ) from exc
                raise ProviderError(
                    f"Gemini transport failed: {type(exc).__name__}: {exc}",
                    provider=self.name,
                    secrets=self._secrets,
                ) from exc

            if retry_next_slot:
                continue

            latency_ms = max(0.0, (self._clock() - started) * 1000.0)
            yield ProviderStreamChunk(
                delta="",
                provider=self.name,
                model=self._model,
                done=True,
                telemetry=ProviderTelemetry(
                    provider=self.name,
                    model=self._model,
                    account=slot.account,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    total_tokens=total_tok,
                    ttfb_ms=ttfb_ms or latency_ms,
                    latency_ms=latency_ms,
                ),
            )
            return

        assert last_rate_limit is not None
        raise last_rate_limit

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
        slots = self._active_slots()
        payload = _build_gemini_payload(
            messages,
            system_prompt=system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            json_schema=json_schema,
        )
        url = f"{self._base_url}/models/{self._model}:generateContent"
        last_rate_limit: ProviderRateLimitError | None = None

        for slot in slots:
            started = self._clock()
            if self._use_agy_cli:
                try:
                    raw = await self._run_agy_cli_once(
                        slot, messages, system_prompt=system_prompt, json_schema=json_schema
                    )
                except ProviderRateLimitError as exc:
                    last_rate_limit = exc
                    continue
                latency_ms = max(0.0, (self._clock() - started) * 1000.0)
                data = parse_json_object(raw, provider=self.name, secrets=self._secrets)
                return JsonCompletionResult(
                    data=data,
                    raw_text=raw,
                    telemetry=ProviderTelemetry(
                        provider=self.name,
                        model=self._model,
                        account=slot.account,
                        ttfb_ms=latency_ms,
                        latency_ms=latency_ms,
                    ),
                )

            headers = {"x-goog-api-key": slot.api_key, "content-type": "application/json"}
            client = self._get_client()
            try:
                response = await client.post(
                    url, headers=headers, json=payload, timeout=self._timeout_s
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                raise ProviderError(
                    f"Gemini JSON request failed: {type(exc).__name__}: {exc}",
                    provider=self.name,
                    secrets=self._secrets,
                ) from exc

            if response.status_code == 429:
                self._mark_slot_cooldown(slot.account)
                last_rate_limit = ProviderRateLimitError(
                    f"Gemini quota exceeded on slot '{slot.account}'.",
                    provider=self.name,
                    status_code=429,
                    secrets=self._secrets,
                )
                continue
            if response.status_code in {401, 403}:
                raise ProviderAuthError(
                    f"Gemini authentication failed ({response.status_code}) "
                    f"on slot '{slot.account}'.",
                    provider=self.name,
                    status_code=response.status_code,
                    secrets=self._secrets,
                )
            if response.status_code >= 400:
                snippet = redact_secrets(response.text[:200], extra_secrets=self._secrets)
                raise ProviderError(
                    f"Gemini HTTP {response.status_code}: {snippet}",
                    provider=self.name,
                    status_code=response.status_code,
                    secrets=self._secrets,
                )

            try:
                body = response.json()
            except ValueError as exc:
                raise ProviderOutputError(
                    f"Gemini returned invalid JSON response envelope: {exc}",
                    provider=self.name,
                    secrets=self._secrets,
                ) from exc
            if not isinstance(body, dict):
                raise ProviderOutputError(
                    "Gemini response envelope is not a JSON object.",
                    provider=self.name,
                    secrets=self._secrets,
                )
            raw_text, _ = _extract_gemini_parts(body)
            data = parse_json_object(raw_text, provider=self.name, secrets=self._secrets)
            in_tok, out_tok, total_tok = _extract_usage(body)
            latency_ms = max(0.0, (self._clock() - started) * 1000.0)
            return JsonCompletionResult(
                data=data,
                raw_text=raw_text,
                telemetry=ProviderTelemetry(
                    provider=self.name,
                    model=self._model,
                    account=slot.account,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    total_tokens=total_tok,
                    ttfb_ms=latency_ms,
                    latency_ms=latency_ms,
                ),
            )

        assert last_rate_limit is not None
        raise last_rate_limit

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None


__all__ = ["AgyAccountSlot", "DEFAULT_GEMINI_BASE_URL", "GeminiProvider"]
