"""Zero-LLM Tier-0 Spotify playback controller (Web API Premium + Free URI/GSMTC fallback)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from sushi.body.os_primitives import (
    OSPrimitiveError,
    focus_window_by_title,
    send_win32_hotkey,
)
from sushi.body.user_control import UserControlMonitor

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"
_TRACK_URI_RE = re.compile(r"^spotify:track:[A-Za-z0-9]{10,40}$")
_SEARCH_URI_RE = re.compile(r"^spotify:search:[^\s\x00-\x1f\"'`<>|&;]+$")
_DEFAULT_RESOLVE_TIMEOUT_S = 0.75
_DEFAULT_VERIFY_TIMEOUT_S = 3.0
_DEFAULT_POLL_INTERVAL_S = 0.15


def validate_spotify_uri(uri: str) -> str:
    """Strictly validate an allowlisted `spotify:track:` or `spotify:search:` URI."""
    cleaned = uri.strip()
    if _TRACK_URI_RE.fullmatch(cleaned) or _SEARCH_URI_RE.fullmatch(cleaned):
        return cleaned
    raise ValueError(f"Rejected unsafe or unsupported Spotify URI: {uri!r}")


def build_spotify_search_uri(query: str) -> str:
    """Build a safe percent-encoded `spotify:search:` URI from a track query."""
    cleaned = " ".join(query.strip().split())
    if not cleaned:
        raise ValueError("Spotify query cannot be empty.")
    return f"spotify:search:{quote(cleaned, safe='')}"


def _normalize_tokens(text: str) -> set[str]:
    return {tok for tok in re.findall(r"[a-z0-9]+", text.casefold()) if len(tok) >= 2}


def _title_matches(query: str, title: str, artist: str) -> bool:
    q_clean = " ".join(query.strip().casefold().split())
    haystack = f"{title} {artist}".casefold()
    if not q_clean or not title.strip():
        return False
    if q_clean in haystack:
        return True
    q_tokens = _normalize_tokens(q_clean)
    h_tokens = _normalize_tokens(haystack)
    if not q_tokens or not h_tokens:
        return False
    overlap = len(q_tokens & h_tokens)
    return overlap >= max(1, (len(q_tokens) + 1) // 2)


@dataclass(frozen=True, slots=True)
class PlaybackState:
    """Observed Windows GSMTC media session state."""

    status: str
    title: str = ""
    artist: str = ""
    app_id: str = ""

    @property
    def is_playing(self) -> bool:
        return self.status.strip().casefold() == "playing"


@dataclass(frozen=True, slots=True)
class SpotifyPlayResult:
    """Ground-truth outcome from Tier-0 Spotify playback."""

    ok: bool
    playing: bool
    title: str
    artist: str
    uri: str
    mode: str
    elapsed_ms: float
    status: str = ""
    detail: str = ""

    def format_reply(self) -> str:
        """Format an honest, grounded user reply (never claims Playing unless verified)."""
        if self.playing:
            label = f"{self.title} — {self.artist}" if self.artist else self.title
            return f"Playing: {label} ({self.elapsed_ms:.0f} ms)."
        status_note = f"status={self.status}" if self.status else "no active playback"
        extra = f" — {self.detail}" if self.detail else ""
        return (
            f"Opened Spotify for '{self.title or self.uri}' ({self.uri}), "
            f"but playback could not be confirmed within 3.0s ({status_note}{extra})."
        )


def _default_launch_spotify_uri(uri: str) -> None:
    validated = validate_spotify_uri(uri)
    if not _IS_WIN:
        raise RuntimeError("Windows URI shell activation is only available on Windows.")
    startfile = getattr(os, "startfile", None)
    if not callable(startfile):
        raise RuntimeError("os.startfile is unavailable on this platform.")
    startfile(validated)


def _status_name(raw_status: Any) -> str:
    name = getattr(raw_status, "name", None)
    if isinstance(name, str) and name:
        return name.title()
    mapping = {
        0: "Closed",
        1: "Opened",
        2: "Changing",
        3: "Stopped",
        4: "Playing",
        5: "Paused",
    }
    try:
        return mapping.get(int(raw_status), str(raw_status))
    except (TypeError, ValueError):
        return str(raw_status)


async def _find_spotify_gsmtc_session() -> Any | None:
    try:
        import winrt.windows.media.control as wmc
    except ImportError:
        return None
    mgr = await wmc.GlobalSystemMediaTransportControlsSessionManager.request_async()
    sessions = list(mgr.get_sessions())
    for sess in sessions:
        app_id = str(getattr(sess, "source_app_user_model_id", "") or "")
        if "spotify" in app_id.casefold():
            return sess
    return mgr.get_current_session()


async def _default_gsmtc_probe() -> PlaybackState | None:
    if not _IS_WIN:
        return None
    try:
        sess = await _find_spotify_gsmtc_session()
        if sess is None:
            return None
        info = sess.get_playback_info()
        status = _status_name(getattr(info, "playback_status", ""))
        props = await sess.try_get_media_properties_async()
        title = str(getattr(props, "title", "") or "").strip() if props is not None else ""
        artist = str(getattr(props, "artist", "") or "").strip() if props is not None else ""
        app_id = str(getattr(sess, "source_app_user_model_id", "") or "")
        return PlaybackState(status=status, title=title, artist=artist, app_id=app_id)
    except Exception as exc:
        logger.debug("spotify_fast.gsmtc_probe_failed err=%s", exc)
        return None


async def _default_gsmtc_control(action: str) -> bool:
    if not _IS_WIN:
        return False
    try:
        sess = await _find_spotify_gsmtc_session()
        if sess is None:
            return False
        if action == "pause":
            return bool(await sess.try_pause_async())
        if action in {"resume", "play"}:
            return bool(await sess.try_play_async())
        if action == "next":
            return bool(await sess.try_skip_next_async())
        if action == "previous":
            return bool(await sess.try_skip_previous_async())
    except Exception as exc:
        logger.debug("spotify_fast.gsmtc_control_failed action=%s err=%s", action, exc)
    return False


class SpotifyFastController:
    """Two-mode zero-LLM Spotify controller supporting both Premium Web API and Free URI+GSMTC."""

    def __init__(
        self,
        *,
        tier: str = "auto",
        client_id: str = "",
        client_secret: str = "",
        refresh_token: str = "",
        http_client: httpx.AsyncClient | None = None,
        launch_uri_fn: Callable[[str], None] | None = None,
        resolve_track_fn: Callable[[str], Awaitable[tuple[str | None, str, str]]] | None = None,
        gsmtc_probe_fn: Callable[[], Awaitable[PlaybackState | None]] | None = None,
        gsmtc_control_fn: Callable[[str], Awaitable[bool]] | None = None,
        nudge_playback_fn: Callable[[str], bool] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        clock_fn: Callable[[], float] | None = None,
        user_control_monitor: UserControlMonitor | None = None,
        resolve_timeout_s: float = _DEFAULT_RESOLVE_TIMEOUT_S,
        verify_timeout_s: float = _DEFAULT_VERIFY_TIMEOUT_S,
        poll_interval_s: float = _DEFAULT_POLL_INTERVAL_S,
    ) -> None:
        self._tier = (tier or "auto").strip().lower()
        self._client_id = client_id.strip()
        self._client_secret = client_secret.strip()
        self._refresh_token = refresh_token.strip()
        self._owns_client = http_client is None
        self._http_client = http_client
        self._launch_uri_fn = launch_uri_fn or _default_launch_spotify_uri
        self._resolve_track_fn = resolve_track_fn
        self._gsmtc_probe_fn = gsmtc_probe_fn or _default_gsmtc_probe
        self._gsmtc_control_fn = gsmtc_control_fn or _default_gsmtc_control
        self._nudge_playback_fn = nudge_playback_fn
        self._sleep = sleep_fn or asyncio.sleep
        self._clock = clock_fn or time.perf_counter
        self._user_control_monitor = user_control_monitor
        self._resolve_timeout_s = max(0.1, float(resolve_timeout_s))
        self._verify_timeout_s = max(0.2, float(verify_timeout_s))
        self._poll_interval_s = max(0.05, float(poll_interval_s))

        self._access_token: str = ""
        self._token_expires_at: float = 0.0
        self._token_has_user_scope: bool = False

    def attach_user_control_monitor(self, monitor: UserControlMonitor) -> None:
        """Bind active `UserControlMonitor` for defense-in-depth synthetic suppression."""
        self._user_control_monitor = monitor

    async def aclose(self) -> None:
        """Close internally owned `httpx.AsyncClient` if allocated."""
        if self._owns_client and self._http_client is not None:
            await self._http_client.aclose()
            self._http_client = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._http_client is None:
            self._http_client = httpx.AsyncClient()
        return self._http_client

    @property
    def _has_client_creds(self) -> bool:
        return bool(self._client_id and self._client_secret)

    @property
    def _has_user_creds(self) -> bool:
        return bool(self._has_client_creds and self._refresh_token)

    async def _get_web_api_token(self, *, require_user_scope: bool) -> str | None:
        if require_user_scope and not self._has_user_creds:
            return None
        if not self._has_client_creds:
            return None
        now = self._clock()
        if (
            self._access_token
            and now < self._token_expires_at - 30.0
            and (not require_user_scope or self._token_has_user_scope)
        ):
            return self._access_token

        data: dict[str, str]
        if self._refresh_token:
            data = {"grant_type": "refresh_token", "refresh_token": self._refresh_token}
            has_user = True
        else:
            data = {"grant_type": "client_credentials"}
            has_user = False

        try:
            client = self._get_client()
            resp = await client.post(
                "https://accounts.spotify.com/api/token",
                data=data,
                auth=(self._client_id, self._client_secret),
                timeout=self._resolve_timeout_s,
            )
            if resp.status_code >= 400:
                logger.warning("spotify_fast.token_failed status=%s", resp.status_code)
                return None
            payload = resp.json()
            token = str(payload.get("access_token") or "")
            expires_in = float(payload.get("expires_in") or 3600.0)
            if not token:
                return None
            self._access_token = token
            self._token_expires_at = now + expires_in
            self._token_has_user_scope = has_user
            return token
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("spotify_fast.token_error err=%s", exc)
            return None

    async def _search_web_api(self, query: str) -> tuple[str | None, str, str]:
        token = await self._get_web_api_token(require_user_scope=False)
        if not token:
            return (None, "", "")
        try:
            client = self._get_client()
            resp = await client.get(
                "https://api.spotify.com/v1/search",
                params={"q": query, "type": "track", "limit": "1"},
                headers={"Authorization": f"Bearer {token}"},
                timeout=self._resolve_timeout_s,
            )
            if resp.status_code >= 400:
                return (None, "", "")
            items = resp.json().get("tracks", {}).get("items", [])
            if not items:
                return (None, "", "")
            top = items[0]
            uri = str(top.get("uri") or "")
            name = str(top.get("name") or "")
            artists = top.get("artists") or []
            artist = str(artists[0].get("name") or "") if artists else ""
            if uri:
                return (validate_spotify_uri(uri), name, artist)
        except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
            logger.debug("spotify_fast.web_search_failed err=%s", exc)
        return (None, "", "")

    async def _refine_query_metadata(self, query: str) -> tuple[str, str]:
        """Lightweight <800ms public metadata lookup to sharpen search text when offline/free."""
        try:
            client = self._get_client()
            resp = await client.get(
                "https://itunes.apple.com/search",
                params={"term": query, "media": "music", "entity": "song", "limit": "1"},
                timeout=self._resolve_timeout_s,
            )
            if resp.status_code == 200:
                results = resp.json().get("results", [])
                if results:
                    row = results[0]
                    title = str(row.get("trackName") or "").strip()
                    artist = str(row.get("artistName") or "").strip()
                    return (title, artist)
        except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
            logger.debug("spotify_fast.metadata_lookup_skipped err=%s", exc)
        return ("", "")

    async def _resolve_track_uri(self, query: str) -> tuple[str, str, str]:
        if self._resolve_track_fn is not None:
            try:
                async with asyncio.timeout(self._resolve_timeout_s):
                    uri, title, artist = await self._resolve_track_fn(query)
                if uri:
                    return (validate_spotify_uri(uri), title or query, artist)
            except (TimeoutError, ValueError, RuntimeError) as exc:
                logger.debug("spotify_fast.custom_resolver_fallback err=%s", exc)
            return (build_spotify_search_uri(query), query, "")

        if self._has_client_creds:
            uri, title, artist = await self._search_web_api(query)
            if uri:
                return (uri, title or query, artist)

        meta_title, meta_artist = await self._refine_query_metadata(query)
        search_text = f"{meta_title} {meta_artist}".strip() if meta_title else query
        return (build_spotify_search_uri(search_text), meta_title or query, meta_artist)

    async def _play_web_api(self, track_uri: str) -> tuple[bool, int, str]:
        token = await self._get_web_api_token(require_user_scope=True)
        if not token:
            return (False, 0, "missing_token")
        try:
            client = self._get_client()
            resp = await client.put(
                "https://api.spotify.com/v1/me/player/play",
                headers={"Authorization": f"Bearer {token}"},
                json={"uris": [track_uri]},
                timeout=1.5,
            )
            if 200 <= resp.status_code < 300:
                return (True, resp.status_code, "ok")
            return (False, resp.status_code, resp.text[:160])
        except httpx.HTTPError as exc:
            return (False, 0, str(exc))

    def _send_nudge_sync(self, kind: str) -> bool:
        if self._nudge_playback_fn is not None:
            return bool(self._nudge_playback_fn(kind))
        if not _IS_WIN:
            return False

        def _act() -> bool:
            try:
                if kind == "enter":
                    with contextlib.suppress(Exception):
                        focus_window_by_title("Spotify")
                    send_win32_hotkey("enter")
                    return True
                if kind == "media_play_pause":
                    send_win32_hotkey("media_play_pause")
                    return True
            except OSPrimitiveError as exc:
                logger.warning("spotify_fast.nudge_sendinput_failed kind=%s err=%s", kind, exc)
                return False
            return False

        mon = self._user_control_monitor
        if mon is not None:
            with mon.suppress_synthetic_input():
                return _act()
        return _act()

    async def _nudge_playback(self, kind: str) -> bool:
        if kind == "gsmtc_play":
            return await self._gsmtc_control_fn("resume")
        return await asyncio.to_thread(self._send_nudge_sync, kind)

    async def _launch_uri(self, uri: str) -> None:
        validated = validate_spotify_uri(uri)
        if self._launch_uri_fn is _default_launch_spotify_uri:
            await asyncio.to_thread(self._launch_uri_fn, validated)
        else:
            self._launch_uri_fn(validated)

    async def play(self, query: str) -> SpotifyPlayResult:
        """Play `query` via Web API (Premium) or Windows URI + GSMTC verification (Free)."""
        cleaned = " ".join(query.strip().split())
        if not cleaned:
            raise ValueError("Cannot play an empty song query.")
        started = self._clock()

        resolved_uri: str | None = None
        resolved_title = cleaned
        resolved_artist = ""

        # Path A: Spotify Web API when configured and tier allows Premium attempt
        if self._tier != "free" and self._has_user_creds:
            api_uri, api_title, api_artist = await self._search_web_api(cleaned)
            if api_uri:
                resolved_uri = api_uri
                resolved_title = api_title or cleaned
                resolved_artist = api_artist
                ok, status_code, detail = await self._play_web_api(api_uri)
                if ok:
                    elapsed_ms = max(0.0, (self._clock() - started) * 1000.0)
                    return SpotifyPlayResult(
                        ok=True,
                        playing=True,
                        title=resolved_title,
                        artist=resolved_artist,
                        uri=api_uri,
                        mode="web_api",
                        elapsed_ms=elapsed_ms,
                        status="Playing",
                    )
                if self._tier == "premium" and status_code not in (403, 404):
                    elapsed_ms = max(0.0, (self._clock() - started) * 1000.0)
                    return SpotifyPlayResult(
                        ok=False,
                        playing=False,
                        title=resolved_title,
                        artist=resolved_artist,
                        uri=api_uri,
                        mode="web_api",
                        elapsed_ms=elapsed_ms,
                        status=f"HTTP {status_code}",
                        detail=detail,
                    )

        # Path B: Zero-API-key / Free default (URI shell launch + GSMTC verification)
        if resolved_uri is None:
            resolved_uri, resolved_title, resolved_artist = await self._resolve_track_uri(cleaned)

        await self._launch_uri(resolved_uri)

        deadline = self._clock() + self._verify_timeout_s
        last_state: PlaybackState | None = None
        nudged_enter = False
        nudged_media = False
        poll_count = 0

        while True:
            state = await self._gsmtc_probe_fn()
            if state is not None:
                last_state = state
                if state.is_playing and (
                    _title_matches(cleaned, state.title, state.artist)
                    or _title_matches(resolved_title, state.title, state.artist)
                    or (resolved_uri.startswith("spotify:track:") and bool(state.title))
                ):
                    elapsed_ms = max(0.0, (self._clock() - started) * 1000.0)
                    return SpotifyPlayResult(
                        ok=True,
                        playing=True,
                        title=state.title or resolved_title,
                        artist=state.artist or resolved_artist,
                        uri=resolved_uri,
                        mode="uri_gsmtc",
                        elapsed_ms=elapsed_ms,
                        status=state.status,
                    )

            poll_count += 1
            if not nudged_enter and poll_count >= 2:
                nudged_enter = True
                if state is not None and (
                    _title_matches(cleaned, state.title, state.artist)
                    or _title_matches(resolved_title, state.title, state.artist)
                ):
                    if not await self._nudge_playback("gsmtc_play"):
                        await self._nudge_playback("enter")
                else:
                    await self._nudge_playback("enter")
            elif not nudged_media and poll_count >= 5:
                nudged_media = True
                await self._nudge_playback("media_play_pause")

            if self._clock() >= deadline or poll_count >= 24:
                break
            await self._sleep(self._poll_interval_s)

        elapsed_ms = max(0.0, (self._clock() - started) * 1000.0)
        return SpotifyPlayResult(
            ok=False,
            playing=False,
            title=(last_state.title if last_state and last_state.title else resolved_title),
            artist=(last_state.artist if last_state and last_state.artist else resolved_artist),
            uri=resolved_uri,
            mode="uri_gsmtc",
            elapsed_ms=elapsed_ms,
            status=last_state.status if last_state is not None else "Unavailable",
        )

    async def play_text(self, query: str) -> str:
        """Execute `play(query)` and return a grounded human-readable status message."""
        res = await self.play(query)
        return res.format_reply()

    async def control(self, action: str) -> str:
        """Execute `pause`, `resume`, `next`, or `previous` via Web API, GSMTC, or media keys."""
        norm = action.strip().lower()
        if norm not in {"pause", "resume", "next", "previous"}:
            raise ValueError(f"Unsupported media action: {action!r}")

        if self._tier != "free" and self._has_user_creds:
            token = await self._get_web_api_token(require_user_scope=True)
            if token:
                endpoint_map = {
                    "pause": ("PUT", "https://api.spotify.com/v1/me/player/pause"),
                    "resume": ("PUT", "https://api.spotify.com/v1/me/player/play"),
                    "next": ("POST", "https://api.spotify.com/v1/me/player/next"),
                    "previous": ("POST", "https://api.spotify.com/v1/me/player/previous"),
                }
                method, url = endpoint_map[norm]
                try:
                    resp = await self._get_client().request(
                        method,
                        url,
                        headers={"Authorization": f"Bearer {token}"},
                        timeout=1.5,
                    )
                    if 200 <= resp.status_code < 300:
                        return f"Spotify {norm} executed."
                except httpx.HTTPError as exc:
                    logger.debug("spotify_fast.web_control_fallback action=%s err=%s", norm, exc)

        if await self._gsmtc_control_fn(norm):
            return f"Media {norm} executed."

        key_map = {
            "pause": "media_play_pause",
            "resume": "media_play_pause",
            "next": "media_next",
            "previous": "media_prev",
        }

        def _send_media_key() -> None:
            mon = self._user_control_monitor
            if mon is not None:
                with mon.suppress_synthetic_input():
                    send_win32_hotkey(key_map[norm])
            else:
                send_win32_hotkey(key_map[norm])

        if _IS_WIN:
            try:
                await asyncio.to_thread(_send_media_key)
                return f"Media {norm} key sent."
            except OSPrimitiveError as exc:
                logger.warning("spotify_fast.media_key_failed action=%s err=%s", norm, exc)
                return f"Media {norm} unavailable ({exc.code})."
        return f"Media {norm} requested (no active Windows media session)."
