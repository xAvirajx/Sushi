"""Zero-LLM Tier-0 Spotify playback controller (Web API Premium + Free URI/GSMTC fallback)."""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import inspect
import logging
import os
import re
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import quote

import httpx

from sushi.body.os_primitives import (
    OSPrimitiveError,
    click_mouse_win32,
    focus_window_by_title,
    launch_allowlisted_app,
    send_win32_hotkey,
    send_win32_text,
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
    cleaned = " ".join(query.replace("+", " ").strip().split())
    if not cleaned:
        raise ValueError("Spotify query cannot be empty.")
    return f"spotify:search:{quote(cleaned, safe='')}"


_SPLIT_BY_ARTIST_RE = re.compile(r"^(.+?)\s+\bby\s+(.+)$", re.IGNORECASE)
_NOISE_TOKENS = frozenset({"by", "on", "the", "a", "an", "song", "track", "music", "spotify"})


def _split_song_and_artist(query: str) -> tuple[str, str]:
    cleaned = " ".join(query.strip().split())
    if m := _SPLIT_BY_ARTIST_RE.fullmatch(cleaned):
        song = m.group(1).strip()
        artist = m.group(2).strip()
        if song and artist:
            return song, artist
    return cleaned, ""


def _normalize_tokens(text: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z0-9]+", text.casefold())
        if len(tok) >= 2 and tok not in _NOISE_TOKENS
    }


def _consonant_skeleton(word: str) -> str:
    return re.sub(r"[aeiou]", "", word.casefold())


def _token_matches(q_tok: str, hay_tokens: set[str]) -> bool:
    if q_tok in hay_tokens:
        return True
    q_skel = _consonant_skeleton(q_tok)
    for h_tok in hay_tokens:
        if q_skel and len(q_skel) >= 3 and q_skel == _consonant_skeleton(h_tok):
            return True
        if (
            len(q_tok) >= 4
            and len(h_tok) >= 4
            and difflib.SequenceMatcher(None, q_tok, h_tok).ratio() >= 0.78
        ):
            return True
    return False


def _metadata_matches_request(query: str, title: str, artist: str) -> bool:
    """Strictly verify title + explicitly requested artist against a candidate track."""
    req_song, req_artist = _split_song_and_artist(query)
    if not req_song.strip() or not title.strip():
        return False

    if req_artist:
        art_q_tokens = _normalize_tokens(req_artist)
        art_c_tokens = _normalize_tokens(artist)
        if art_q_tokens and (
            not art_c_tokens
            or not all(_token_matches(tok, art_c_tokens) for tok in art_q_tokens)
        ):
            return False

    song_q_tokens = _normalize_tokens(req_song)
    title_c_tokens = _normalize_tokens(title)
    both_c_tokens = title_c_tokens | _normalize_tokens(artist)
    if not song_q_tokens or not both_c_tokens:
        return False

    req_song_low = req_song.casefold()
    if req_song_low in title.casefold():
        return True

    title_hits = sum(1 for tok in song_q_tokens if _token_matches(tok, title_c_tokens))
    min_needed = (
        len(song_q_tokens)
        if len(song_q_tokens) <= 2
        else max(2, (len(song_q_tokens) * 2 + 2) // 3)
    )
    if title_hits >= min_needed:
        return True
    both_hits = sum(1 for tok in song_q_tokens if _token_matches(tok, both_c_tokens))
    return both_hits >= len(song_q_tokens)


def _title_matches(query: str, title: str, artist: str) -> bool:
    return _metadata_matches_request(query, title, artist)


def _find_spotify_play_button_coords(query: str = "") -> tuple[int, int] | None:
    """Best-effort UI Automation lookup for a matching Top Result Play button in Spotify."""
    if not _IS_WIN:
        return None
    try:
        import comtypes as _comtypes_mod
        import comtypes.client  # noqa: F401

        com_mod: Any = _comtypes_mod
        com_mod.CoInitialize()
        try:
            com_mod.client.GetModule("UIAutomationCore.dll")
            from comtypes.gen.UIAutomationCore import CUIAutomation, IUIAutomation
        except ImportError:
            from comtypes.gen.UIAutomationClient import CUIAutomation, IUIAutomation

        uia = com_mod.CoCreateInstance(
            CUIAutomation._reg_clsid_,
            interface=IUIAutomation,
            clsctx=com_mod.CLSCTX_INPROC_SERVER,
        )
        root = uia.GetRootElement()
        # 50032 = Window, 50000 = Button, PropertyId 30003 = ControlType
        win_cond = uia.CreatePropertyCondition(30003, 50032)
        wins = root.FindAll(2, win_cond)  # TreeScope_Children = 2
        spotify_win = None
        for i in range(int(wins.Length)):
            w = wins.GetElement(i)
            name = str(w.CurrentName or "")
            if "spotify" in name.casefold():
                spotify_win = w
                break
        if spotify_win is None:
            return None
        win_rect = spotify_win.CurrentBoundingRectangle
        btn_cond = uia.CreatePropertyCondition(30003, 50000)
        btns = spotify_win.FindAll(4, btn_cond)  # TreeScope_Descendants = 4
        walker = uia.ControlViewWalker
        req_song, req_artist = _split_song_and_artist(query) if query.strip() else ("", "")
        q_tokens = _normalize_tokens(f"{req_song} {req_artist}") if query.strip() else set()
        candidates: list[tuple[int, int, int, int]] = []
        for i in range(int(btns.Length)):
            btn = btns.GetElement(i)
            bname = str(btn.CurrentName or "").strip()
            bname_low = bname.casefold()
            if not bname_low or "play" not in bname_low:
                continue
            if any(
                skip in bname_low
                for skip in ("queue", "now playing", "playlist", "next", "previous", "autoplay")
            ):
                continue
            rc = btn.CurrentBoundingRectangle
            bw = int(rc.right) - int(rc.left)
            bh = int(rc.bottom) - int(rc.top)
            if bw <= 4 or bh <= 4 or bw > 220 or bh > 220:
                continue
            cx = int(rc.left) + bw // 2
            cy = int(rc.top) + bh // 2
            # Exclude bottom transport bar so we click the search result play button
            if cy >= int(win_rect.bottom) - 96 or cy <= int(win_rect.top) + 64:
                continue
            context_text = bname
            with contextlib.suppress(Exception):
                parent = walker.GetParentElement(btn)
                if parent is not None:
                    pname = str(parent.CurrentName or "").strip()
                    if pname:
                        context_text = f"{bname} {pname}"
            priority = 1
            if q_tokens:
                ctx_tokens = _normalize_tokens(context_text)
                if _metadata_matches_request(query, context_text, context_text) or (
                    q_tokens and all(_token_matches(t, ctx_tokens) for t in q_tokens)
                ):
                    priority = 0
            # Prefer matched song/artist Play button, then topmost/leftmost search result
            score = cy * 2 + cx
            candidates.append((priority, score, cx, cy))
        if candidates:
            candidates.sort()
            _, _, cx, cy = candidates[0]
            return (cx, cy)
    except Exception as exc:
        logger.debug("spotify_fast.uia_play_lookup_skipped err=%s", exc)
    finally:
        with contextlib.suppress(Exception):
            import comtypes as _comtypes_mod

            cast(Any, _comtypes_mod).CoUninitialize()
    return None


def _call_play_button_lookup(query: str) -> tuple[int, int] | None:
    """Invoke `_find_spotify_play_button_coords`, preserving 0-arg test monkeypatches."""
    fn = _find_spotify_play_button_coords
    try:
        if len(inspect.signature(fn).parameters) >= 1:
            return fn(query)
    except (TypeError, ValueError):
        pass
    return fn()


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
        """Format a concise, natural user reply without raw URIs or internal telemetry."""
        clean_title = (self.title or "").strip()
        clean_artist = (self.artist or "").strip()
        label = (
            f"{clean_title} by {clean_artist}"
            if clean_title
            and clean_artist
            and clean_artist.casefold() not in clean_title.casefold()
            else (clean_title or "that song")
        )
        if self.playing:
            if self.mode == "gsmtc_resume":
                return f"Resumed {clean_title or label} on Spotify."
            return f"Playing {label} on Spotify."
        return (
            f"I opened Spotify and searched for {label}, "
            "but couldn't start playback automatically — you can press Play or tell me to click it."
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
        gui_play_fn: Callable[[str], bool] | None = None,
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
        self._has_custom_launch_uri = launch_uri_fn is not None
        self._launch_uri_fn = launch_uri_fn or _default_launch_spotify_uri
        self._resolve_track_fn = resolve_track_fn
        self._gsmtc_probe_fn = gsmtc_probe_fn or _default_gsmtc_probe
        self._gsmtc_control_fn = gsmtc_control_fn or _default_gsmtc_control
        self._nudge_playback_fn = nudge_playback_fn
        self._gui_play_fn = gui_play_fn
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
        req_song, req_artist = _split_song_and_artist(query)
        clean_term = f"{req_song} {req_artist}".strip() or query
        try:
            client = self._get_client()
            resp = await client.get(
                "https://api.spotify.com/v1/search",
                params={"q": clean_term, "type": "track", "limit": "5"},
                headers={"Authorization": f"Bearer {token}"},
                timeout=self._resolve_timeout_s,
            )
            if resp.status_code >= 400:
                return (None, "", "")
            items = resp.json().get("tracks", {}).get("items", [])
            for item in items:
                uri = str(item.get("uri") or "")
                name = str(item.get("name") or "")
                artists = item.get("artists") or []
                artist = ", ".join(str(a.get("name") or "") for a in artists if a.get("name"))
                if uri and _metadata_matches_request(query, name, artist):
                    return (validate_spotify_uri(uri), name, artist)
        except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
            logger.debug("spotify_fast.web_search_failed err=%s", exc)
        return (None, "", "")

    async def _refine_query_metadata(self, query: str) -> tuple[str, str]:
        """Lightweight <800ms public metadata lookup to validate song+artist when Free."""
        req_song, req_artist = _split_song_and_artist(query)
        clean_term = f"{req_song} {req_artist}".strip() or query
        try:
            client = self._get_client()
            resp = await client.get(
                "https://itunes.apple.com/search",
                params={"term": clean_term, "media": "music", "entity": "song", "limit": "5"},
                timeout=self._resolve_timeout_s,
            )
            if resp.status_code == 200:
                results = resp.json().get("results", [])
                for row in results:
                    title = str(row.get("trackName") or "").strip()
                    artist = str(row.get("artistName") or "").strip()
                    if _metadata_matches_request(query, title, artist):
                        return (title, artist)
        except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
            logger.debug("spotify_fast.metadata_lookup_skipped err=%s", exc)
        return ("", "")

    async def _resolve_track_uri(self, query: str) -> tuple[str, str, str]:
        req_song, req_artist = _split_song_and_artist(query)
        clean_fallback = f"{req_song} {req_artist}".strip() or query

        if self._resolve_track_fn is not None:
            try:
                async with asyncio.timeout(self._resolve_timeout_s):
                    uri, title, artist = await self._resolve_track_fn(query)
                if uri:
                    return (validate_spotify_uri(uri), title or req_song, artist or req_artist)
            except (TimeoutError, ValueError, RuntimeError) as exc:
                logger.debug("spotify_fast.custom_resolver_fallback err=%s", exc)
            return (build_spotify_search_uri(clean_fallback), req_song, req_artist)

        if self._has_client_creds:
            uri, title, artist = await self._search_web_api(query)
            if uri:
                return (uri, title or req_song, artist or req_artist)

        meta_title, meta_artist = await self._refine_query_metadata(query)
        if meta_title:
            search_text = f"{meta_title} {meta_artist}".strip()
            return (build_spotify_search_uri(search_text), meta_title, meta_artist)
        return (build_spotify_search_uri(clean_fallback), req_song, req_artist)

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

    def _gui_search_and_play_sync(self, search_text: str) -> bool:
        """Focus Spotify Desktop, search cleanly with Ctrl+K (no +), and play Top Result."""
        if not _IS_WIN:
            return False
        clean_query = " ".join(search_text.replace("+", " ").split())
        if not clean_query:
            return False

        def _act() -> bool:
            try:
                cold_launched = False
                try:
                    focus_window_by_title("Spotify")
                except OSPrimitiveError:
                    launch_allowlisted_app("spotify")
                    cold_launched = True
                    for _ in range(40):
                        time.sleep(0.25)
                        try:
                            focus_window_by_title("Spotify")
                            break
                        except OSPrimitiveError:
                            continue
                    else:
                        return False
                    time.sleep(0.8)

                send_win32_hotkey("ctrl+k")
                time.sleep(0.2)
                send_win32_hotkey("ctrl+a")
                time.sleep(0.05)
                send_win32_text(clean_query)
                coords: tuple[int, int] | None = None
                max_polls = 8 if cold_launched else 4
                for _ in range(max_polls):
                    time.sleep(0.35 if cold_launched else 0.25)
                    coords = _call_play_button_lookup(clean_query)
                    if coords is not None:
                        break
                if coords is not None:
                    on_exp = (
                        self._user_control_monitor.set_expected_cursor
                        if self._user_control_monitor is not None
                        else None
                    )
                    click_mouse_win32(coords[0], coords[1], on_expected_cursor=on_exp)
                else:
                    send_win32_hotkey("shift+enter")
                return True
            except OSPrimitiveError as exc:
                logger.warning("spotify_fast.gui_search_play_failed err=%s", exc)
                return False

        mon = self._user_control_monitor
        if mon is not None:
            with mon.suppress_synthetic_input():
                return _act()
        return _act()

    async def play(self, query: str) -> SpotifyPlayResult:
        """Play `query` via GSMTC resume, Web API (Premium), or Windows GUI/URI + GSMTC."""
        cleaned = " ".join(query.replace("+", " ").strip().split())
        if not cleaned:
            raise ValueError("Cannot play an empty song query.")
        started = self._clock()
        req_song, req_artist = _split_song_and_artist(cleaned)

        # Common-sense pre-check: resume paused track directly via GSMTC if it already matches
        pre_state = await self._gsmtc_probe_fn()
        pre_matched_paused = bool(
            pre_state is not None
            and not pre_state.is_playing
            and pre_state.title
            and _title_matches(cleaned, pre_state.title, pre_state.artist)
        )
        if pre_matched_paused and pre_state is not None and await self._gsmtc_control_fn("resume"):
            for _ in range(8):
                cur_state = await self._gsmtc_probe_fn()
                if cur_state is not None and cur_state.is_playing:
                    elapsed_ms = max(0.0, (self._clock() - started) * 1000.0)
                    return SpotifyPlayResult(
                        ok=True,
                        playing=True,
                        title=cur_state.title or pre_state.title,
                        artist=cur_state.artist or pre_state.artist,
                        uri="",
                        mode="gsmtc_resume",
                        elapsed_ms=elapsed_ms,
                        status=cur_state.status,
                    )
                await self._sleep(min(0.12, self._poll_interval_s))

        resolved_uri: str | None = None
        resolved_title = req_song
        resolved_artist = req_artist

        # Path A: Spotify Web API when configured and tier allows Premium attempt
        if self._tier != "free" and self._has_user_creds:
            api_uri, api_title, api_artist = await self._search_web_api(cleaned)
            if api_uri:
                resolved_uri = api_uri
                resolved_title = api_title or req_song
                resolved_artist = api_artist or req_artist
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

        # Path B: Zero-API-key / Free default (GUI search+play on live Windows, or URI fallback)
        if resolved_uri is None:
            resolved_uri, resolved_title, resolved_artist = await self._resolve_track_uri(cleaned)

        clean_gui_query = " ".join(
            f"{resolved_title or req_song} {resolved_artist or req_artist}".split()
        )
        gui_used = False
        if (
            self._gui_play_fn is not None
            or (
                _IS_WIN
                and not self._has_custom_launch_uri
                and not resolved_uri.startswith("spotify:track:")
            )
        ):
            gui_used = (
                self._gui_play_fn(clean_gui_query)
                if self._gui_play_fn is not None
                else await asyncio.to_thread(self._gui_search_and_play_sync, clean_gui_query)
            )
        if not gui_used:
            await self._launch_uri(resolved_uri)

        deadline = self._clock() + self._verify_timeout_s
        last_state: PlaybackState | None = None
        saw_stale_track: PlaybackState | None = None
        nudged_enter = False
        nudged_media = False
        retried_gui = False
        poll_count = 0

        while True:
            state = await self._gsmtc_probe_fn()
            state_matches = False
            if state is not None:
                last_state = state
                state_matches = _title_matches(
                    cleaned, state.title, state.artist
                ) or _title_matches(clean_gui_query, state.title, state.artist)
                if state.is_playing and state_matches:
                    elapsed_ms = max(0.0, (self._clock() - started) * 1000.0)
                    return SpotifyPlayResult(
                        ok=True,
                        playing=True,
                        title=state.title or resolved_title,
                        artist=state.artist or resolved_artist,
                        uri=resolved_uri,
                        mode="gui_gsmtc" if gui_used else "uri_gsmtc",
                        elapsed_ms=elapsed_ms,
                        status=state.status,
                    )
                if state.title and not state_matches:
                    saw_stale_track = state

            poll_count += 1
            nudge_threshold = 1 if pre_matched_paused else 2
            if (
                gui_used
                and saw_stale_track is not None
                and not retried_gui
                and poll_count >= 3
            ):
                retried_gui = True
                if self._gui_play_fn is not None:
                    self._gui_play_fn(clean_gui_query)
                else:
                    await asyncio.to_thread(self._gui_search_and_play_sync, clean_gui_query)
            elif not nudged_enter and poll_count >= nudge_threshold:
                nudged_enter = True
                if state is not None and state_matches:
                    if not await self._nudge_playback("gsmtc_play"):
                        await self._nudge_playback("enter")
                elif not gui_used and (state is None or not state.title):
                    await self._nudge_playback("enter")
            elif (
                not nudged_media
                and poll_count >= 5
                and (state is None or not state.title or state_matches)
            ):
                nudged_media = True
                await self._nudge_playback("media_play_pause")

            if self._clock() >= deadline or poll_count >= 24:
                break
            await self._sleep(self._poll_interval_s)

        elapsed_ms = max(0.0, (self._clock() - started) * 1000.0)
        mismatch_detail = ""
        if last_state is not None and last_state.title and not (
            _title_matches(cleaned, last_state.title, last_state.artist)
            or _title_matches(clean_gui_query, last_state.title, last_state.artist)
        ):
            mismatch_detail = (
                f"GSMTC mismatch: Spotify reported '{last_state.title}' "
                f"by '{last_state.artist}' instead of '{cleaned}'."
            )
        return SpotifyPlayResult(
            ok=False,
            playing=False,
            title=resolved_title,
            artist=resolved_artist,
            uri=resolved_uri,
            mode="gui_gsmtc" if gui_used else "uri_gsmtc",
            elapsed_ms=elapsed_ms,
            status=last_state.status if last_state is not None else "Unavailable",
            detail=mismatch_detail,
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
