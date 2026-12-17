"""Red-first TDD tests for Issue 4 (Spotify resume, artist matching, GUI play, clean replies)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from sushi.body.spotify_fast import (
    PlaybackState,
    SpotifyFastController,
    SpotifyPlayResult,
    build_spotify_search_uri,
)


@pytest.mark.asyncio
async def test_spotify_resumes_matching_paused_track_without_searching() -> None:
    """When GSMTC already has matching paused track ('BbY WOW' for 'Baby Wow'), resume directly."""
    launched: list[str] = []
    controls: list[str] = []
    probes = iter(
        [
            PlaybackState(status="Paused", title="BbY WOW", artist="Artist X", app_id="Spotify"),
            PlaybackState(status="Playing", title="BbY WOW", artist="Artist X", app_id="Spotify"),
        ]
    )

    async def probe() -> PlaybackState | None:
        return next(
            probes,
            PlaybackState(status="Playing", title="BbY WOW", artist="Artist X", app_id="Spotify"),
        )

    async def control(act: str) -> bool:
        controls.append(act)
        return True

    async def _forbid_resolve(_q: str) -> tuple[str | None, str, str]:
        raise AssertionError("Should not search/resolve when paused GSMTC track already matches")

    ctrl = SpotifyFastController(
        tier="FREE",
        gsmtc_probe_fn=probe,
        gsmtc_control_fn=control,
        launch_uri_fn=lambda u: launched.append(u),
        resolve_track_fn=_forbid_resolve,
        sleep_fn=lambda _s: asyncio.sleep(0),
    )
    res = await ctrl.play("Baby Wow")
    assert res.ok is True
    assert res.playing is True
    assert controls == ["resume"]
    assert launched == []
    reply = res.format_reply()
    assert reply == "Resumed BbY WOW on Spotify."
    assert "spotify:" not in reply.lower()


@pytest.mark.asyncio
async def test_spotify_rejects_mismatched_artist_metadata_and_picks_matching_result() -> None:
    """iTunes top hit with wrong artist (Pharozen vs Karan Aujla) must never hijack user request."""
    launched: list[str] = []

    async def handler_mismatch(request: httpx.Request) -> httpx.Response:
        if "itunes.apple.com" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "trackName": (
                                "Admiring You - Private Pure Love Train "
                                "(Hakari Idle Death Gamble Theme) Jujutsu Kaisen "
                                "Fanmade [Instrumental Version]"
                            ),
                            "artistName": "Pharozen",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    ctrl = SpotifyFastController(
        tier="FREE",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler_mismatch)),
        launch_uri_fn=lambda u: launched.append(u),
        gsmtc_probe_fn=lambda: asyncio.sleep(
            0,
            result=PlaybackState(status="Opened", title="", artist="", app_id="Spotify"),
        ),
        nudge_playback_fn=lambda _k: False,
        sleep_fn=lambda _s: asyncio.sleep(0),
        verify_timeout_s=0.3,
        poll_interval_s=0.1,
    )
    res = await ctrl.play("Admiring You by Karan Aujla")
    assert "pharozen" not in res.title.lower()
    assert "jujutsu" not in res.title.lower()
    assert "+" not in res.uri
    assert launched and "+" not in launched[0]
    assert "Pharozen" not in launched[0]
    assert "Karan" in launched[0]

    # When multiple results return and result #2 matches Karan Aujla, pick #2 cleanly
    async def handler_multi(request: httpx.Request) -> httpx.Response:
        if "itunes.apple.com" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "trackName": "Admiring You - Private Pure Love Train",
                            "artistName": "Pharozen",
                        },
                        {
                            "trackName": "Admiring You",
                            "artistName": "Karan Aujla",
                        },
                    ]
                },
            )
        return httpx.Response(404)

    ctrl2 = SpotifyFastController(
        tier="FREE",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler_multi)),
        launch_uri_fn=lambda _u: None,
        gsmtc_probe_fn=lambda: asyncio.sleep(
            0,
            result=PlaybackState(
                status="Playing",
                title="Admiring You",
                artist="Karan Aujla",
                app_id="Spotify",
            ),
        ),
        sleep_fn=lambda _s: asyncio.sleep(0),
    )
    res2 = await ctrl2.play("Admiring You by Karan Aujla")
    assert res2.playing is True
    assert res2.title == "Admiring You"
    assert "Karan Aujla" in res2.artist
    assert res2.format_reply() == "Playing Admiring You by Karan Aujla on Spotify."


@pytest.mark.asyncio
async def test_spotify_gui_search_types_plain_text_without_plus_and_clicks_play(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Focuses Spotify, uses Ctrl+K + Ctrl+A + plain text (no +), and clicks Play."""
    import sushi.body.spotify_fast as sf_mod

    typed: list[str] = []
    hotkeys: list[str] = []
    clicks: list[tuple[int, int]] = []
    probes = iter(
        [
            PlaybackState(status="Opened", title="", artist="", app_id="Spotify"),
            PlaybackState(status="Opened", title="", artist="", app_id="Spotify"),
            PlaybackState(
                status="Playing", title="Admiring You", artist="Karan Aujla", app_id="Spotify"
            ),
        ]
    )

    monkeypatch.setattr(sf_mod, "_IS_WIN", True)
    monkeypatch.setattr(sf_mod, "focus_window_by_title", lambda _t: "Spotify Free")
    monkeypatch.setattr(sf_mod, "send_win32_hotkey", lambda k: hotkeys.append(k) or "ok")
    monkeypatch.setattr(sf_mod, "send_win32_text", lambda t: typed.append(t) or "ok")
    monkeypatch.setattr(
        sf_mod, "click_mouse_win32", lambda x, y, **_kw: clicks.append((x, y)) or "ok"
    )
    monkeypatch.setattr(sf_mod, "_find_spotify_play_button_coords", lambda: (420, 290))

    async def probe() -> PlaybackState | None:
        return next(
            probes,
            PlaybackState(
                status="Playing", title="Admiring You", artist="Karan Aujla", app_id="Spotify"
            ),
        )

    ctrl = SpotifyFastController(
        tier="FREE",
        gsmtc_probe_fn=probe,
        resolve_track_fn=lambda _q: asyncio.sleep(0, result=(None, "", "")),
        sleep_fn=lambda _s: asyncio.sleep(0),
        verify_timeout_s=1.0,
        poll_interval_s=0.1,
    )
    res = await ctrl.play("Admiring You by Karan Aujla")
    assert res.playing is True
    assert "ctrl+k" in hotkeys
    assert "ctrl+a" in hotkeys
    assert len(typed) == 1
    assert typed[0] == "Admiring You Karan Aujla"
    assert "+" not in typed[0] and "%20" not in typed[0]
    assert clicks == [(420, 290)]
    assert res.format_reply() == "Playing Admiring You by Karan Aujla on Spotify."


def test_spotify_reply_formatting_has_zero_raw_uris_or_dev_jargon() -> None:
    """User-facing replies never contain raw spotify URIs, + signs, status=, or timings."""
    assert "+" not in build_spotify_search_uri("Admiring You by Karan Aujla")

    res_fail = SpotifyPlayResult(
        ok=False,
        playing=False,
        title="Admiring You by Karan Aujla",
        artist="",
        uri="spotify:search:Admiring%20You%20Karan%20Aujla",
        mode="uri_gsmtc",
        elapsed_ms=3010.0,
        status="Opened",
    )
    reply = res_fail.format_reply()
    assert "spotify:" not in reply.lower()
    assert "status=" not in reply.lower()
    assert "3.0s" not in reply.lower()
    assert "ms" not in reply.lower()
    assert "press play" in reply.lower() or "couldn't start" in reply.lower()


@pytest.mark.asyncio
async def test_fast_path_spotify_normalizes_plus_signs_in_query(tmp_path: Path) -> None:
    """FastPathRouter strips literal + signs before passing queries to SpotifyFastController."""
    from sushi.body.fast_path import FastPathRouter, OSHandlers
    from sushi.body.safety import SafetyGate
    from sushi.core.memory import MemoryStore

    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER", encoding="utf-8")
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)
    gate = SafetyGate(mem)
    seen_queries: list[str] = []

    async def _fake_play(query: str) -> str:
        seen_queries.append(query)
        return f"Playing {query} on Spotify."

    router = FastPathRouter(
        safety_gate=gate,
        handlers=OSHandlers(workspace_dir=tmp_path / "ws", spotify_play_fn=_fake_play),
    )
    try:
        res = await router.handle("play Admiring+You+by+Karan+Aujla on spotify")
        assert res.matched is True
        assert seen_queries == ["Admiring You by Karan Aujla"]
        assert "+" not in res.reply
    finally:
        gate.close()
        mem.close()


@pytest.mark.asyncio
async def test_def13_spotify_cold_launch_waits_for_uia_results_and_never_accepts_stale_track(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DEF-13: Cold launch waits for matched UIA result instead of blind shift+enter."""
    import sushi.body.spotify_fast as sf_mod

    focus_calls = 0
    lookup_calls = 0
    hotkeys: list[str] = []
    clicks: list[tuple[int, int]] = []
    nudges: list[str] = []

    def _focus(_title: str) -> str:
        nonlocal focus_calls
        focus_calls += 1
        if focus_calls == 1:
            raise sf_mod.OSPrimitiveError("WINDOW_NOT_FOUND", "Spotify not open yet")
        return "Spotify"

    def _lookup_play(query: str = "") -> tuple[int, int] | None:
        nonlocal lookup_calls
        lookup_calls += 1
        # Simulate Spotify cold UI taking 2 UIA polls before search result Play button appears
        if lookup_calls < 3:
            return None
        return (510, 320)

    probes = iter(
        [
            # Pre-check: paused stale track from prior session
            PlaybackState(
                status="Paused", title="Unforgettable", artist="French Montana", app_id="Spotify"
            ),
            # Post-action poll 1: stale track briefly seen before matched click takes effect
            PlaybackState(
                status="Playing", title="Unforgettable", artist="French Montana", app_id="Spotify"
            ),
            # Post-action poll 2: requested track playing
            PlaybackState(
                status="Playing", title="Admiring You", artist="Karan Aujla", app_id="Spotify"
            ),
        ]
    )

    monkeypatch.setattr(sf_mod, "_IS_WIN", True)
    monkeypatch.setattr(sf_mod, "launch_allowlisted_app", lambda _app: "Launched spotify")
    monkeypatch.setattr(sf_mod, "focus_window_by_title", _focus)
    monkeypatch.setattr(sf_mod, "send_win32_hotkey", lambda k: hotkeys.append(k) or "ok")
    monkeypatch.setattr(sf_mod, "send_win32_text", lambda _t: "ok")
    monkeypatch.setattr(
        sf_mod, "click_mouse_win32", lambda x, y, **_kw: clicks.append((x, y)) or "ok"
    )
    monkeypatch.setattr(sf_mod, "_find_spotify_play_button_coords", _lookup_play)
    monkeypatch.setattr(sf_mod.time, "sleep", lambda _s: None)

    ctrl = SpotifyFastController(
        tier="FREE",
        gsmtc_probe_fn=lambda: asyncio.sleep(
            0,
            result=next(
                probes,
                PlaybackState(
                    status="Playing", title="Admiring You", artist="Karan Aujla", app_id="Spotify"
                ),
            ),
        ),
        resolve_track_fn=lambda _q: asyncio.sleep(0, result=(None, "", "")),
        nudge_playback_fn=lambda k: nudges.append(k) or False,
        sleep_fn=lambda _s: asyncio.sleep(0),
        verify_timeout_s=1.0,
        poll_interval_s=0.05,
    )
    res = await ctrl.play("Admiring You by Karan Aujla")
    assert res.ok is True
    assert res.playing is True
    assert res.title == "Admiring You"
    assert clicks == [(510, 320)]
    assert "shift+enter" not in hotkeys
    assert "media_play_pause" not in nudges

    # If GSMTC remains stuck on stale track, play() must fail cleanly with diagnostic detail
    lookup_calls = 0
    focus_calls = 0
    ctrl_stale = SpotifyFastController(
        tier="FREE",
        gsmtc_probe_fn=lambda: asyncio.sleep(
            0,
            result=PlaybackState(
                status="Playing", title="Unforgettable", artist="French Montana", app_id="Spotify"
            ),
        ),
        resolve_track_fn=lambda _q: asyncio.sleep(0, result=(None, "", "")),
        nudge_playback_fn=lambda k: nudges.append(k) or False,
        sleep_fn=lambda _s: asyncio.sleep(0),
        verify_timeout_s=0.25,
        poll_interval_s=0.05,
    )
    res_stale = await ctrl_stale.play("Admiring You by Karan Aujla")
    assert res_stale.ok is False
    assert res_stale.playing is False
    assert "Unforgettable" in res_stale.detail or "mismatch" in res_stale.detail.lower()
