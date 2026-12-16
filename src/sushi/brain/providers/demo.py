"""Deterministic scripted offline `ModelProvider` requiring zero keys or network."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

from sushi.brain.providers.base import (
    JsonCompletionResult,
    ProviderMessage,
    ProviderStreamChunk,
    ProviderTelemetry,
)


class DemoProvider:
    """Offline deterministic scripted streaming & structured-JSON provider."""

    def __init__(
        self,
        *,
        model: str = "sushi-demo-v1",
        scripts: Sequence[str] = ('done "Demo completed."\n',),
        json_responses: Sequence[dict[str, Any]] = ({"ok": True},),
        chunk_size: int = 16,
        chunk_delay_s: float = 0.0,
        json_delay_s: float = 0.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._model = model.strip() or "sushi-demo-v1"
        self._scripts = list(scripts) or ['done "Demo completed."\n']
        self._json_responses = [dict(r) for r in json_responses] or [{"ok": True}]
        self._chunk_size = max(1, int(chunk_size))
        self._chunk_delay_s = max(0.0, float(chunk_delay_s))
        self._json_delay_s = max(0.0, float(json_delay_s))
        self._clock = clock or time.monotonic
        self._stream_calls = 0
        self._json_calls = 0
        self.recorded_calls: list[dict[str, Any]] = []

    @property
    def name(self) -> str:
        return "demo"

    @property
    def model(self) -> str:
        return self._model

    @property
    def supports_vision(self) -> bool:
        return True

    async def stream(
        self,
        messages: Sequence[ProviderMessage],
        *,
        system_prompt: str = "",
        temperature: float = 0.1,
        max_tokens: int | None = None,
    ) -> AsyncIterator[ProviderStreamChunk]:
        del temperature, max_tokens
        started = self._clock()
        idx = min(self._stream_calls, len(self._scripts) - 1)
        self._stream_calls += 1
        script = self._scripts[idx]
        self.recorded_calls.append(
            {
                "kind": "stream",
                "system_prompt": system_prompt,
                "messages": list(messages),
                "script_index": idx,
            }
        )

        ttfb_ms = 0.0
        for offset in range(0, len(script), self._chunk_size):
            if self._chunk_delay_s > 0:
                await asyncio.sleep(self._chunk_delay_s)
            if offset == 0:
                ttfb_ms = max(0.0, (self._clock() - started) * 1000.0)
            yield ProviderStreamChunk(
                delta=script[offset : offset + self._chunk_size],
                provider=self.name,
                model=self._model,
            )

        in_tok = max(1, sum(len(m.content) for m in messages) // 4)
        out_tok = max(1, len(script) // 4)
        latency_ms = max(0.0, (self._clock() - started) * 1000.0)
        yield ProviderStreamChunk(
            delta="",
            provider=self.name,
            model=self._model,
            done=True,
            telemetry=ProviderTelemetry(
                provider=self.name,
                model=self._model,
                account="offline",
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
        del json_schema, temperature, max_tokens
        started = self._clock()
        if self._json_delay_s > 0:
            await asyncio.sleep(self._json_delay_s)
        idx = min(self._json_calls, len(self._json_responses) - 1)
        self._json_calls += 1
        payload = dict(self._json_responses[idx])
        self.recorded_calls.append(
            {
                "kind": "complete_json",
                "system_prompt": system_prompt,
                "messages": list(messages),
                "response_index": idx,
            }
        )
        raw_text = json.dumps(payload)
        in_tok = max(1, sum(len(m.content) for m in messages) // 4)
        out_tok = max(1, len(raw_text) // 4)
        latency_ms = max(0.0, (self._clock() - started) * 1000.0)
        return JsonCompletionResult(
            data=payload,
            raw_text=raw_text,
            telemetry=ProviderTelemetry(
                provider=self.name,
                model=self._model,
                account="offline",
                input_tokens=in_tok,
                output_tokens=out_tok,
                total_tokens=in_tok + out_tok,
                ttfb_ms=latency_ms,
                latency_ms=latency_ms,
            ),
        )

    async def aclose(self) -> None:
        return None


__all__ = ["DemoProvider"]
