"""Authenticated loopback HTTP IPC client for 127.0.0.1:8090 (`trust_env=False`)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class LoopbackIpcClient:
    """Bearer-authenticated loopback client to Sushi's FastAPI presence endpoints."""

    def __init__(
        self,
        *,
        app_secret: str,
        base_url: str = "http://127.0.0.1:8090",
        http_client: httpx.AsyncClient | None = None,
        timeout_s: float = 10.0,
    ) -> None:
        parsed = urlparse(base_url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "http" or host not in _LOOPBACK_HOSTS:
            raise ValueError(
                f"LoopbackIpcClient requires a loopback http:// URL, got '{base_url}'."
            )
        self._base_url = base_url.rstrip("/")
        self._app_secret = app_secret
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=self._base_url,
            timeout=timeout_s,
            trust_env=False,
        )

    def __repr__(self) -> str:
        return f"LoopbackIpcClient(base_url={self._base_url!r}, secret='***')"

    def _auth_headers(self) -> dict[str, str]:
        if not self._app_secret:
            return {}
        return {"Authorization": f"Bearer {self._app_secret}"}

    async def get_status(self) -> dict[str, Any]:
        """Fetch `/api/presence/status` using Bearer authentication."""
        resp = await self._client.get(
            f"{self._base_url}/api/presence/status",
            headers=self._auth_headers(),
        )
        resp.raise_for_status()
        return dict(resp.json())

    async def send_action(self, action: str, *, text: str = "") -> dict[str, Any]:
        """Invoke `/api/presence/action` on the loopback server."""
        payload: dict[str, Any] = {"action": action}
        if text:
            payload["text"] = text
        resp = await self._client.post(
            f"{self._base_url}/api/presence/action",
            headers=self._auth_headers(),
            json=payload,
        )
        resp.raise_for_status()
        return dict(resp.json())

    async def create_pairing_code(self) -> dict[str, Any]:
        """Request a single-use 6-digit pairing code via `/api/presence/pair/create`."""
        resp = await self._client.post(
            f"{self._base_url}/api/presence/pair/create",
            headers=self._auth_headers(),
        )
        resp.raise_for_status()
        return dict(resp.json())

    async def claim_pairing_code(self, code: str) -> dict[str, Any]:
        """Exchange a 6-digit pairing code via `/api/presence/pair/claim`."""
        resp = await self._client.post(
            f"{self._base_url}/api/presence/pair/claim",
            json={"code": code},
        )
        resp.raise_for_status()
        return dict(resp.json())

    async def aclose(self) -> None:
        """Close the owned `httpx.AsyncClient`."""
        if self._owns_client:
            await self._client.aclose()
