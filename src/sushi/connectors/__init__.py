"""Personal app connectors (Google OAuth2 DPAPI, Gmail, Calendar, GitHub CLI, Canva)."""

from __future__ import annotations

from sushi.connectors.calendar import CalendarConnector, CalendarEvent
from sushi.connectors.canva import register_canva_connector
from sushi.connectors.github_cli import GitHubCliConnector, GitHubCliResult
from sushi.connectors.gmail import GmailConnector, GmailMessage
from sushi.connectors.google_oauth import (
    ConnectorUnconfiguredError,
    GoogleOAuthClient,
    GoogleOAuthError,
    KeyringTokenStore,
    TokenStoreProtocol,
)
from sushi.connectors.render_api import RenderApiClient, RenderApiError

__all__ = [
    "CalendarConnector",
    "CalendarEvent",
    "ConnectorUnconfiguredError",
    "GitHubCliConnector",
    "GitHubCliResult",
    "GmailConnector",
    "GmailMessage",
    "GoogleOAuthClient",
    "GoogleOAuthError",
    "KeyringTokenStore",
    "RenderApiClient",
    "RenderApiError",
    "TokenStoreProtocol",
    "register_canva_connector",
]
