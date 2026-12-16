"""Secure Windows Credential Manager API-key helper (strictly lazy `import keyring`)."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Protocol

logger = logging.getLogger(__name__)

DEFAULT_KEYRING_SERVICE = "sushi.providers.api_keys"
_SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")


class KeyringBackendProtocol(Protocol):
    """OS credential backend interface (`keyring` or in-memory test double)."""

    def get_password(self, service: str, account: str) -> str | None: ...

    def set_password(self, service: str, account: str, secret: str) -> None: ...

    def delete_password(self, service: str, account: str) -> None: ...


class WindowsKeyringBackend:
    """DPAPI / Windows Credential Manager backend with strictly lazy `import keyring`."""

    def get_password(self, service: str, account: str) -> str | None:
        import keyring

        value = keyring.get_password(service, account)
        return str(value) if value else None

    def set_password(self, service: str, account: str, secret: str) -> None:
        import keyring

        keyring.set_password(service, account, secret)

    def delete_password(self, service: str, account: str) -> None:
        import keyring
        from keyring.errors import PasswordDeleteError

        try:
            keyring.delete_password(service, account)
        except PasswordDeleteError:
            logger.debug("keyring_store.delete_missing account=%s", account)


def _normalize_slug(raw: str, *, field_name: str) -> str:
    cleaned = raw.strip().lower()
    if not cleaned or not _SAFE_SLUG_RE.fullmatch(cleaned):
        raise ValueError(
            f"Invalid {field_name} identifier '{raw}'; expected 1-64 chars of [a-z0-9_.-]."
        )
    return cleaned


class CredentialKeyringStore:
    """Stores and retrieves third-party LLM provider API keys via Windows Credential Manager."""

    def __init__(
        self,
        *,
        service_name: str = DEFAULT_KEYRING_SERVICE,
        backend: KeyringBackendProtocol | None = None,
    ) -> None:
        clean_service = service_name.strip()
        if not clean_service or any(ch.isspace() for ch in clean_service):
            raise ValueError("service_name must be a non-empty identifier without whitespace.")
        self._service_name = clean_service
        self._backend: KeyringBackendProtocol = backend or WindowsKeyringBackend()

    def __repr__(self) -> str:
        return f"CredentialKeyringStore(service_name={self._service_name!r})"

    @staticmethod
    def _account_key(provider: str, account: str) -> str:
        norm_provider = _normalize_slug(provider, field_name="provider")
        norm_account = _normalize_slug(account or "default", field_name="account")
        return f"{norm_provider}:{norm_account}"

    def get_api_key(self, provider: str, *, account: str = "default") -> str | None:
        """Read a provider API key from Credential Manager, returning `None` if absent."""
        key = self._account_key(provider, account)
        try:
            val = self._backend.get_password(self._service_name, key)
        except Exception as exc:
            logger.warning("keyring_store.read_failed key=%s err=%s", key, type(exc).__name__)
            return None
        cleaned = val.strip() if isinstance(val, str) else ""
        return cleaned or None

    def set_api_key(self, provider: str, api_key: str, *, account: str = "default") -> None:
        """Persist a non-empty provider API key into Credential Manager (never logged)."""
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("API key cannot be empty.")
        key = self._account_key(provider, account)
        self._backend.set_password(self._service_name, key, api_key.strip())

    def delete_api_key(self, provider: str, *, account: str = "default") -> None:
        """Delete a stored provider API key from Credential Manager."""
        key = self._account_key(provider, account)
        self._backend.delete_password(self._service_name, key)

    def has_api_key(self, provider: str, *, account: str = "default") -> bool:
        """Return True when a non-empty key exists for `(provider, account)`."""
        return self.get_api_key(provider, account=account) is not None

    def resolve_api_key(
        self,
        provider: str,
        *,
        env_value: str = "",
        account: str = "default",
    ) -> str:
        """Return explicit `env_value` if present, else fall back to Credential Manager."""
        explicit = env_value.strip()
        if explicit:
            return explicit
        return self.get_api_key(provider, account=account) or ""

    def list_configured_accounts(
        self,
        provider: str,
        *,
        accounts: Sequence[str] = ("default", "acct1", "acct2", "acct3"),
    ) -> tuple[str, ...]:
        """Return account labels that have non-empty keys stored (without exposing secrets)."""
        configured: list[str] = []
        for acct in accounts:
            norm_acct = _normalize_slug(acct, field_name="account")
            if norm_acct not in configured and self.has_api_key(provider, account=norm_acct):
                configured.append(norm_acct)
        return tuple(configured)


__all__ = [
    "DEFAULT_KEYRING_SERVICE",
    "CredentialKeyringStore",
    "KeyringBackendProtocol",
    "WindowsKeyringBackend",
]
