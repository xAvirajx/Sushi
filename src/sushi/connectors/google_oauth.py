"""Google OAuth2 Desktop PKCE client backed by Windows Credential Manager (lazy keyring)."""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import time
from collections.abc import Sequence
from typing import Any, Protocol
from urllib.parse import urlencode

import httpx

from sushi.core.config import SushiConfig
from sushi.core.redaction import redact_secrets

logger = logging.getLogger(__name__)

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
KEYRING_SERVICE_GOOGLE = "sushi.google.oauth"
DEFAULT_GOOGLE_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/calendar",
)


class ConnectorUnconfiguredError(RuntimeError):
    """Raised when a personal connector is invoked without required credentials/config."""


class GoogleOAuthError(RuntimeError):
    """Raised when Google OAuth2 code exchange or token refresh fails."""


class TokenStoreProtocol(Protocol):
    """Secret token storage interface (Windows Credential Manager / mock in tests)."""

    def get_token(self, service: str, account: str) -> str | None: ...

    def set_token(self, service: str, account: str, secret: str) -> None: ...

    def delete_token(self, service: str, account: str) -> None: ...


class KeyringTokenStore:
    """DPAPI / OS keyring token store with strictly lazy `import keyring` (`0 MB` idle)."""

    def get_token(self, service: str, account: str) -> str | None:
        import keyring

        val = keyring.get_password(service, account)
        return str(val) if val else None

    def set_token(self, service: str, account: str, secret: str) -> None:
        import keyring

        keyring.set_password(service, account, secret)

    def delete_token(self, service: str, account: str) -> None:
        import keyring
        from keyring.errors import PasswordDeleteError

        try:
            keyring.delete_password(service, account)
        except PasswordDeleteError:
            logger.debug("google_oauth.delete_token_missing account=%s", account)


class GoogleOAuthClient:
    """Lightweight async Google OAuth2 Desktop PKCE client using `httpx`."""

    def __init__(
        self,
        *,
        client_id: str = "",
        client_secret: str = "",
        account: str = "default",
        token_store: TokenStoreProtocol | None = None,
        http_client: httpx.AsyncClient | None = None,
        config: SushiConfig | None = None,
        scopes: Sequence[str] = DEFAULT_GOOGLE_SCOPES,
    ) -> None:
        self._client_id = client_id.strip() or (
            config.google_oauth_client_id.strip() if config is not None else ""
        )
        self._client_secret = client_secret.strip()
        self._account = account.strip() or "default"
        self._token_store: TokenStoreProtocol = token_store or KeyringTokenStore()
        self._http_client = http_client
        self._owned_http_client: httpx.AsyncClient | None = None
        self._config = config
        self._scopes = tuple(scopes)
        self._access_token: str = ""
        self._expires_at: float = 0.0

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is not None:
            return self._http_client
        if self._owned_http_client is None or self._owned_http_client.is_closed:
            self._owned_http_client = httpx.AsyncClient(timeout=20.0)
        return self._owned_http_client

    async def aclose(self) -> None:
        """Close the internally managed HTTP client pool if allocated."""
        if self._owned_http_client is not None and not self._owned_http_client.is_closed:
            await self._owned_http_client.aclose()
        self._owned_http_client = None

    @property
    def is_configured(self) -> bool:
        """Return True when `client_id` and a stored refresh token exist (zero network I/O)."""
        if not self._client_id:
            return False
        try:
            return bool(self._token_store.get_token(KEYRING_SERVICE_GOOGLE, self._account))
        except Exception as exc:
            logger.warning("google_oauth.token_store_check_failed err=%s", exc)
            return False

    def build_authorize_url(
        self,
        *,
        redirect_uri: str = "http://127.0.0.1:8765/oauth2callback",
        state: str | None = None,
    ) -> tuple[str, str]:
        """Generate `(authorize_url, code_verifier)` for Desktop PKCE S256 flow."""
        if not self._client_id:
            raise ConnectorUnconfiguredError("GOOGLE_OAUTH_CLIENT_ID is not configured.")
        verifier = secrets.token_urlsafe(64)
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        params = {
            "client_id": self._client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(self._scopes),
            "access_type": "offline",
            "prompt": "consent",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state or secrets.token_urlsafe(16),
        }
        return f"{GOOGLE_AUTH_URL}?{urlencode(params)}", verifier

    async def exchange_code(
        self,
        *,
        code: str,
        code_verifier: str,
        redirect_uri: str = "http://127.0.0.1:8765/oauth2callback",
    ) -> str:
        """Exchange PKCE auth code for tokens and persist refresh token in OS Credential Manager."""
        if not self._client_id:
            raise ConnectorUnconfiguredError("GOOGLE_OAUTH_CLIENT_ID is not configured.")
        form: dict[str, str] = {
            "client_id": self._client_id,
            "code": code,
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
        if self._client_secret:
            form["client_secret"] = self._client_secret

        data = await self._post_token(form)
        access = str(data.get("access_token", "")).strip()
        refresh = str(data.get("refresh_token", "")).strip()
        if not access:
            raise GoogleOAuthError("Google OAuth token response missing access_token.")
        if refresh:
            self._token_store.set_token(KEYRING_SERVICE_GOOGLE, self._account, refresh)
        expires_in = int(data.get("expires_in", 3600) or 3600)
        self._access_token = access
        self._expires_at = time.monotonic() + max(60, expires_in - 60)
        return access

    async def get_access_token(self, *, force_refresh: bool = False) -> str:
        """Return a valid OAuth access token, refreshing via Credential Manager if expired."""
        if not force_refresh and self._access_token and time.monotonic() < self._expires_at:
            return self._access_token
        if not self._client_id:
            raise ConnectorUnconfiguredError("GOOGLE_OAUTH_CLIENT_ID is not configured.")
        refresh_token = self._token_store.get_token(KEYRING_SERVICE_GOOGLE, self._account)
        if not refresh_token:
            raise ConnectorUnconfiguredError(
                "No Google OAuth refresh token found in OS Credential Manager."
            )
        form: dict[str, str] = {
            "client_id": self._client_id,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
        if self._client_secret:
            form["client_secret"] = self._client_secret
        data = await self._post_token(form)
        access = str(data.get("access_token", "")).strip()
        if not access:
            raise GoogleOAuthError("Google OAuth refresh response missing access_token.")
        expires_in = int(data.get("expires_in", 3600) or 3600)
        self._access_token = access
        self._expires_at = time.monotonic() + max(60, expires_in - 60)
        return access

    def clear_tokens(self) -> None:
        """Delete cached access token and stored refresh token."""
        self._access_token = ""
        self._expires_at = 0.0
        self._token_store.delete_token(KEYRING_SERVICE_GOOGLE, self._account)

    async def _post_token(self, form: dict[str, str]) -> dict[str, Any]:
        http = self._get_http_client()
        try:
            resp = await http.post(GOOGLE_TOKEN_URL, data=form, timeout=20.0)
        except httpx.HTTPError as exc:
            msg = redact_secrets(f"Google OAuth HTTP error: {exc}", config=self._config)
            raise GoogleOAuthError(msg) from exc
        if resp.status_code >= 400:
            msg = redact_secrets(
                f"Google OAuth error ({resp.status_code}): {resp.text[:200]}",
                config=self._config,
            )
            raise GoogleOAuthError(msg)
        parsed = resp.json()
        if not isinstance(parsed, dict):
            raise GoogleOAuthError("Google OAuth token response is not a JSON object.")
        return parsed
