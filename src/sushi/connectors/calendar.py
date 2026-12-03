"""Lightweight httpx Google Calendar REST connector."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from sushi.body.safety import ExecutionRequest, SafetyGate, SafetyTier
from sushi.connectors.google_oauth import ConnectorUnconfiguredError, GoogleOAuthClient
from sushi.core.config import SushiConfig
from sushi.core.redaction import redact_secrets
from sushi.verification.evidence import wrap_untrusted_block

CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"


class CalendarConnectorError(RuntimeError):
    """Raised when a Google Calendar REST request fails."""


@dataclass(frozen=True, slots=True)
class CalendarEvent:
    """Normalized Google Calendar event with untrusted-evidence envelope."""

    event_id: str
    summary: str
    start: str
    end: str
    location: str
    description: str
    safe_envelope: str


class CalendarConnector:
    """Async Google Calendar REST adapter gated via SafetyGate."""

    def __init__(
        self,
        *,
        safety_gate: SafetyGate,
        oauth_client: GoogleOAuthClient | None = None,
        access_token_provider: Callable[[], Awaitable[str]] | None = None,
        http_client: httpx.AsyncClient | None = None,
        config: SushiConfig | None = None,
    ) -> None:
        self._safety_gate = safety_gate
        self._oauth = oauth_client
        self._token_provider = access_token_provider
        self._http_client = http_client
        self._owned_http_client: httpx.AsyncClient | None = None
        self._config = config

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
        """Return True when OAuth or a custom token provider is available."""
        if self._token_provider is not None:
            return True
        return self._oauth is not None and self._oauth.is_configured

    async def _get_token(self) -> str:
        if self._token_provider is not None:
            return await self._token_provider()
        if self._oauth is not None:
            return await self._oauth.get_access_token()
        raise ConnectorUnconfiguredError("Google Calendar connector is not configured.")

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        token = await self._get_token()
        url = f"{CALENDAR_API_BASE}{path}"
        headers = {"Authorization": f"Bearer {token}"}
        http = self._get_http_client()
        try:
            resp = await http.request(
                method, url, headers=headers, params=params, json=json_body, timeout=20.0
            )
        except httpx.HTTPError as exc:
            raise CalendarConnectorError(
                redact_secrets(f"Calendar HTTP error: {exc}", config=self._config)
            ) from exc
        if resp.status_code >= 400:
            raise CalendarConnectorError(
                redact_secrets(
                    f"Calendar API error ({resp.status_code}): {resp.text[:200]}",
                    config=self._config,
                )
            )
        if resp.status_code == 204 or not resp.content:
            return {}
        parsed = resp.json()
        return dict(parsed) if isinstance(parsed, dict) else {}

    def _to_event(self, raw: dict[str, Any]) -> CalendarEvent:
        raw_start = raw.get("start")
        raw_end = raw.get("end")
        start_obj: dict[str, Any] = raw_start if isinstance(raw_start, dict) else {}
        end_obj: dict[str, Any] = raw_end if isinstance(raw_end, dict) else {}
        summary = str(raw.get("summary", "(No title)"))
        start = str(start_obj.get("dateTime") or start_obj.get("date") or "")
        end = str(end_obj.get("dateTime") or end_obj.get("date") or "")
        location = str(raw.get("location", ""))
        description = str(raw.get("description", ""))
        safe_envelope = wrap_untrusted_block(
            "google_calendar",
            f"Summary: {summary}\nStart: {start}\nEnd: {end}\nLocation: {location}\n{description}",
        )
        return CalendarEvent(
            event_id=str(raw.get("id", "")),
            summary=summary,
            start=start,
            end=end,
            location=location,
            description=description,
            safe_envelope=safe_envelope,
        )

    async def list_upcoming_events(
        self,
        *,
        time_min: datetime | None = None,
        time_max: datetime | None = None,
        max_results: int = 10,
        calendar_id: str = "primary",
        session_id: str = "default",
    ) -> list[CalendarEvent]:
        """List upcoming calendar events (Green tier) for Morning Brief & schedule checks."""
        t_min = (time_min or datetime.now(UTC)).astimezone(UTC).isoformat()
        params: dict[str, Any] = {
            "timeMin": t_min,
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": max(1, min(int(max_results), 50)),
        }
        if time_max is not None:
            params["timeMax"] = time_max.astimezone(UTC).isoformat()

        req = ExecutionRequest(
            tool_name="calendar_read",
            tier_level=0,
            args={"calendar_id": calendar_id, "max_results": max_results},
            session_id=session_id,
            source="connector:calendar",
            summary=f"List upcoming events on {calendar_id}",
        )
        cal_path = f"/calendars/{quote(calendar_id, safe='')}/events"
        res = await self._safety_gate.gate_and_execute(
            req,
            lambda: self._request_json("GET", cal_path, params=params),
        )
        items = (res.output or {}).get("items") or []
        return [self._to_event(item) for item in items if isinstance(item, dict)]

    async def create_event(
        self,
        *,
        summary: str,
        start_iso: str,
        end_iso: str,
        description: str = "",
        location: str = "",
        attendees: Sequence[str] = (),
        calendar_id: str = "primary",
        session_id: str = "default",
    ) -> dict[str, Any]:
        """Create a calendar event (Amber/Yellow locally; Red when inviting external attendees)."""
        has_attendees = any(a.strip() for a in attendees)
        min_tier = SafetyTier.RED if has_attendees else SafetyTier.YELLOW
        req = ExecutionRequest(
            tool_name="calendar_write",
            tier_level=0,
            args={"summary": summary, "attendees": list(attendees)},
            session_id=session_id,
            source="connector:calendar",
            summary=f"Create calendar event '{summary}'",
        )
        body: dict[str, Any] = {
            "summary": summary,
            "start": {"dateTime": start_iso},
            "end": {"dateTime": end_iso},
        }
        if description:
            body["description"] = description
        if location:
            body["location"] = location
        if has_attendees:
            body["attendees"] = [{"email": a.strip()} for a in attendees if a.strip()]

        cal_path = f"/calendars/{quote(calendar_id, safe='')}/events"
        res = await self._safety_gate.gate_and_execute(
            req,
            lambda: self._request_json("POST", cal_path, json_body=body),
            min_tier=min_tier,
        )
        return dict(res.output or {})

    async def delete_event(
        self,
        event_id: str,
        *,
        calendar_id: str = "primary",
        session_id: str = "default",
    ) -> bool:
        """Delete a calendar event (Red-tier SafetyGate approval)."""
        req = ExecutionRequest(
            tool_name="calendar_delete",
            tier_level=0,
            args={"event_id": event_id, "calendar_id": calendar_id},
            session_id=session_id,
            source="connector:calendar",
            summary=f"Delete calendar event {event_id}",
        )
        cal_path = f"/calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}"
        await self._safety_gate.gate_and_execute(
            req,
            lambda: self._request_json("DELETE", cal_path),
            min_tier=SafetyTier.RED,
        )
        return True
