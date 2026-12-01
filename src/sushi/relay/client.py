"""Signed HTTP client for polling and acknowledging the Cloudflare D1 relay queue."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from sushi.relay.middleware import sign_origin_headers


class RelayClientError(RuntimeError):
    """Raised when fetching or acknowledging relay queue items fails."""


@dataclass(frozen=True, slots=True)
class RelayQueueItem:
    """Single queued item returned by `GET /api/relay/queue`."""

    id: int
    idempotency_key: str
    session_id: str
    kind: str
    payload: dict[str, Any]
    created_at: int
    expires_at: int


class RelayClient:
    """Async client communicating with Cloudflare Worker `/api/relay/*` endpoints."""

    def __init__(
        self,
        *,
        relay_url: str,
        relay_secret: str,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        cleaned_url = relay_url.strip().rstrip("/")
        if not cleaned_url:
            raise ValueError("RelayClient requires a non-empty relay_url.")
        if not relay_secret:
            raise ValueError("RelayClient requires a non-empty relay_secret.")
        self._relay_url = cleaned_url
        self._relay_secret = relay_secret
        self._owns_client = http_client is None
        self._http = http_client or httpx.AsyncClient(timeout=timeout_seconds)
        self._clock = clock or time.time
        self._timeout = timeout_seconds

    async def aclose(self) -> None:
        """Close owned HTTP client resources."""
        if self._owns_client:
            await self._http.aclose()

    async def fetch_queue(self, *, limit: int = 50) -> list[RelayQueueItem]:
        """Fetch pending offline_queue rows ordered strictly by `id ASC`."""
        clamped_limit = max(1, min(100, limit))
        path_and_query = f"/api/relay/queue?limit={clamped_limit}"
        headers = sign_origin_headers(
            self._relay_secret,
            "GET",
            path_and_query,
            b"",
            timestamp=int(self._clock()),
        )
        try:
            res = await self._http.get(
                f"{self._relay_url}{path_and_query}",
                headers=headers,
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise RelayClientError(f"Failed to fetch relay queue: {exc}") from exc

        if res.status_code >= 400:
            raise RelayClientError(
                f"Relay queue HTTP {res.status_code}: {res.text[:200]}"
            )

        try:
            body = res.json()
        except ValueError as exc:
            raise RelayClientError(f"Invalid relay queue JSON: {exc}") from exc

        if not isinstance(body, dict) or not isinstance(body.get("items"), list):
            raise RelayClientError("Malformed relay queue response: missing 'items' list.")

        items: list[RelayQueueItem] = []
        for raw in body["items"]:
            if not isinstance(raw, dict):
                continue
            payload = raw.get("payload")
            payload_dict = dict(payload) if isinstance(payload, dict) else {}
            items.append(
                RelayQueueItem(
                    id=int(raw["id"]),
                    idempotency_key=str(raw["idempotency_key"]),
                    session_id=str(raw.get("session_id") or "default"),
                    kind=str(raw["kind"]),
                    payload=payload_dict,
                    created_at=int(raw.get("created_at") or 0),
                    expires_at=int(raw.get("expires_at") or 0),
                )
            )
        items.sort(key=lambda item: item.id)
        return items

    async def ack_items(self, ids: Sequence[int]) -> int:
        """Acknowledge committed queue IDs on the Cloudflare Worker."""
        clean_ids = [int(i) for i in ids if int(i) > 0]
        if not clean_ids:
            return 0
        body_bytes = json.dumps({"ids": clean_ids}).encode("utf-8")
        path_and_query = "/api/relay/ack"
        headers = {
            "Content-Type": "application/json",
            **sign_origin_headers(
                self._relay_secret,
                "POST",
                path_and_query,
                body_bytes,
                timestamp=int(self._clock()),
            ),
        }
        try:
            res = await self._http.post(
                f"{self._relay_url}{path_and_query}",
                content=body_bytes,
                headers=headers,
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise RelayClientError(f"Failed to acknowledge relay items: {exc}") from exc

        if res.status_code >= 400:
            raise RelayClientError(
                f"Relay ack HTTP {res.status_code}: {res.text[:200]}"
            )

        try:
            data = res.json()
        except ValueError as exc:
            raise RelayClientError(f"Invalid relay ack JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise RelayClientError("Malformed relay ack response.")
        return int(data.get("acked", 0))
