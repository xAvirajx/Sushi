"""TDD tests for Tier-0 instant Spotify playback (`fast_path.py` + `spotify_fast.py`)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from sushi.body.fast_path import FastPathRouter, OSHandlers
from sushi.body.safety import SafetyGate, SafetyTier
from sushi.body.spotify_fast import (
    PlaybackState,
    SpotifyFastController,
    SpotifyPlayResult,
    validate_spotify_uri,
)
from sushi.core.config import SushiConfig
from sushi.core.memory import MemoryStore
from sushi.core.router import LLMRouter
from sushi.server.app import create_app


def _make_memory(tmp_path: Path) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nTest", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)


@pytest.mark.parametrize(
    ("utterance", "expected_intent", "expected_query"),
    [
        ("Play Bby Wow", "spotify_play", "Bby Wow"),
        ("Play Bby Wow Song", "spotify_play", "Bby Wow"),
        ("play blinding lights on spotify", "spotify_play", "blinding lights"),
        ("Hey Sushi, play Kesariya by Arijit Singh!", "spotify_play", "Kesariya by Arijit Singh"),
        ("play the song Starboy on Spotify", "spotify_play", "Starboy"),
        ("pause", "media_pause", ""),
        ("pause music", "media_pause", ""),
        ("stop music", "media_pause", ""),
        ("resume", "media_resume", ""),
        ("resume spotify", "media_resume", ""),
        ("next track", "media_next", ""),
        ("next song", "media_next", ""),
        ("previous track", "media_previous", ""),
        ("previous song", "media_previous", ""),
    ],
)
async def test_fast_path_spotify_media_patterns_positive(
    tmp_path: Path,
    utterance: str,
    expected_intent: str,
    expected_query: str,
) -> None:
    """Tier-0 media utterances match in <50ms with zero LLM calls."""
    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        seen: list[tuple[str, str]] = []

        async def _play(q: str) -> str:
            seen.append(("play", q))
            return f"Playing: {q}"

        async def _ctrl(action: str) -> str:
            seen.append(("ctrl", action))
            return f"Media {action}."

        handlers = OSHandlers(
            spotify_play_fn=_play,
            media_control_fn=_ctrl,
        )
        router = FastPathRouter(safety_gate=gate, handlers=handlers)
        res = await router.handle(utterance)
        assert res.matched is True
        assert res.intent == expected_intent
        assert res.tier == SafetyTier.YELLOW
        assert res.latency_ms < 50.0
        if expected_intent == "spotify_play":
            assert seen == [("play", expected_query)]
        else:
            action_map = {
                "media_pause": "pause",
                "media_resume": "resume",
                "media_next": "next",
                "media_previous": "previous",
            }
            assert seen == [("ctrl", action_map[expected_intent])]
    finally:
        mem.close()


@pytest.mark.parametrize(
    "non_media",
    [
        "play a game of chess in python",
        "play chess",
        "play minecraft with friends",
        "play tic tac toe",
        "play valorant",
        "open spotify and play baby wow",
        "explain how to play guitar",
        "write a song about rain",
        "play around with the config",
    ],
)
async def test_fast_path_spotify_does_not_false_trigger_on_non_media(
    tmp_path: Path, non_media: str
) -> None:
    """Non-media sentences and compound desktop commands must fall through cleanly."""
    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        router = FastPathRouter(safety_gate=gate)
        res = await router.handle(non_media)
        assert res.matched is False, f"Unexpected fast-path match for: {non_media}"
    finally:
        mem.close()


def test_validate_spotify_uri_blocks_unsafe_schemes() -> None:
    """Only allowlisted spotify:track: and spotify:search: URIs may be launched."""
    assert validate_spotify_uri("spotify:track:4cOdK2wGLETKBW3PvgPWqT") == (
        "spotify:track:4cOdK2wGLETKBW3PvgPWqT"
    )
    assert validate_spotify_uri("spotify:search:bby%20wow") == "spotify:search:bby%20wow"
    with pytest.raises(ValueError):
        validate_spotify_uri("https://evil.example.com")
    with pytest.raises(ValueError):
        validate_spotify_uri("cmd.exe /c calc")
    with pytest.raises(ValueError):
        validate_spotify_uri("spotify:track:abc\nrm -rf")


async def test_spotify_path_a_web_api_and_auto_fallback_to_path_b() -> None:
    """Path A uses Spotify Web API; 403/404 in AUTO tier falls back seamlessly to Path B."""
    api_calls: list[tuple[str, str]] = []
    launched_uris: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        api_calls.append((request.method, url))
        if "accounts.spotify.com/api/token" in url:
            return httpx.Response(200, json={"access_token": "tok-123", "expires_in": 3600})
        if "api.spotify.com/v1/search" in url:
            return httpx.Response(
                200,
                json={
                    "tracks": {
                        "items": [
                            {
                                "uri": "spotify:track:1234567890abcdefghijkl",
                                "name": "Bby Wow",
                                "artists": [{"name": "Artist X"}],
                            }
                        ]
                    }
                },
            )
        if "api.spotify.com/v1/me/player/play" in url:
            if "fallback" in request.headers.get("x-test-mode", ""):
                return httpx.Response(403, json={"error": {"reason": "PREMIUM_REQUIRED"}})
            return httpx.Response(204)
        return httpx.Response(404)

    # 1. Premium Web API direct playback succeeds
    client_prem = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    ctrl_prem = SpotifyFastController(
        tier="PREMIUM",
        client_id="cid",
        client_secret="csec",
        refresh_token="rtok",
        http_client=client_prem,
        launch_uri_fn=lambda u: launched_uris.append(u),
    )
    res_prem = await ctrl_prem.play("Bby Wow")
    assert res_prem.ok is True
    assert res_prem.playing is True
    assert res_prem.mode == "web_api"
    assert "Bby Wow" in res_prem.title
    assert "Artist X" in res_prem.artist
    assert launched_uris == []

    # 2. AUTO tier on Free account (403) falls back to Path B using resolved track URI + GSMTC
    async def handler_free(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.spotify.com/v1/me/player/play" in url:
            return httpx.Response(403, json={"error": {"reason": "PREMIUM_REQUIRED"}})
        return await handler(request)

    gsmtc_states = [
        PlaybackState(status="Playing", title="Bby Wow", artist="Artist X", app_id="Spotify")
    ]
    client_auto = httpx.AsyncClient(transport=httpx.MockTransport(handler_free))
    ctrl_auto = SpotifyFastController(
        tier="AUTO",
        client_id="cid",
        client_secret="csec",
        refresh_token="rtok",
        http_client=client_auto,
        launch_uri_fn=lambda u: launched_uris.append(u),
        gsmtc_probe_fn=lambda: asyncio.sleep(0, result=gsmtc_states[0]),
        sleep_fn=lambda _s: asyncio.sleep(0),
    )
    res_auto = await ctrl_auto.play("Bby Wow")
    assert res_auto.ok is True
    assert res_auto.playing is True
    assert res_auto.mode == "uri_gsmtc"
    assert launched_uris == ["spotify:track:1234567890abcdefghijkl"]


async def test_spotify_path_b_gsmtc_verification_and_enter_nudge_and_honest_failure() -> None:
    """Path B verifies GSMTC Playing, nudges paused track, and never hallucinates."""
    launched: list[str] = []
    nudges: list[str] = []
    probe_idx = [0]
    states = [
        PlaybackState(status="Paused", title="Bby Wow", artist="Artist X", app_id="Spotify"),
        PlaybackState(status="Paused", title="Bby Wow", artist="Artist X", app_id="Spotify"),
        PlaybackState(status="Playing", title="Bby Wow", artist="Artist X", app_id="Spotify"),
    ]

    async def probe() -> PlaybackState | None:
        idx = min(probe_idx[0], len(states) - 1)
        probe_idx[0] += 1
        return states[idx]

    async def fake_resolve(_q: str) -> tuple[str | None, str, str]:
        return ("spotify:track:4cOdK2wGLETKBW3PvgPWqT", "Bby Wow", "Artist X")

    ctrl = SpotifyFastController(
        tier="FREE",
        resolve_track_fn=fake_resolve,
        launch_uri_fn=lambda u: launched.append(u),
        gsmtc_probe_fn=probe,
        gsmtc_control_fn=lambda _action: asyncio.sleep(0, result=False),
        nudge_playback_fn=lambda kind: nudges.append(kind) or True,
        sleep_fn=lambda _s: asyncio.sleep(0),
        verify_timeout_s=1.0,
        poll_interval_s=0.15,
    )
    res = await ctrl.play("Bby Wow")
    assert res.ok is True
    assert res.playing is True
    assert launched == ["spotify:track:4cOdK2wGLETKBW3PvgPWqT"]
    assert len(nudges) >= 1
    assert res.format_reply() == "Playing Bby Wow by Artist X on Spotify."

    # Offline / unresolved -> falls back to spotify:search:<query> and reports honestly
    launched.clear()
    ctrl_fail = SpotifyFastController(
        tier="FREE",
        resolve_track_fn=lambda _q: asyncio.sleep(0, result=(None, "", "")),
        launch_uri_fn=lambda u: launched.append(u),
        gsmtc_probe_fn=lambda: asyncio.sleep(
            0, result=PlaybackState(status="Stopped", title="", artist="", app_id="Spotify")
        ),
        gsmtc_control_fn=lambda _action: asyncio.sleep(0, result=False),
        nudge_playback_fn=lambda _kind: False,
        sleep_fn=lambda _s: asyncio.sleep(0),
        verify_timeout_s=0.3,
        poll_interval_s=0.15,
    )
    res_fail = await ctrl_fail.play("Bby Wow")
    assert res_fail.playing is False
    assert launched == ["spotify:search:Bby%20Wow"]
    reply_low = res_fail.format_reply().lower()
    assert "spotify:" not in reply_low
    assert "+" not in reply_low
    assert "couldn't start playback" in reply_low or "press play" in reply_low


async def test_spotify_control_uses_gsmtc_and_suppresses_synthetic_sendinput(
    tmp_path: Path,
) -> None:
    """Media control uses GSMTC directly and falls back cleanly without tripping USER_CONTROL."""
    from sushi.body.user_control import UserControlMonitor

    mem = _make_memory(tmp_path)
    try:
        actions: list[str] = []
        monitor = UserControlMonitor(
            memory=mem,
            get_cursor_pos_fn=lambda: (100, 100),
            get_last_input_ms_fn=lambda: 1000,
            get_async_key_state_fn=lambda _vk: 0,
            enable_ll_hooks=False,
        )
        ctrl = SpotifyFastController(
            tier="FREE",
            gsmtc_control_fn=lambda act: actions.append(act) or asyncio.sleep(0, result=True),
            user_control_monitor=monitor,
        )
        ev = monitor.start(task_id="spotify-ctrl-test")
        try:
            for act in ("pause", "resume", "next", "previous"):
                msg = await ctrl.control(act)
                assert act in msg.lower()
            assert actions == ["pause", "resume", "next", "previous"]
            assert ev.is_set() is False
            assert monitor.triggered_event is None
        finally:
            await monitor.stop()
    finally:
        mem.close()


async def test_spotify_nudge_handles_sendinput_uipi_failure_gracefully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If Win32 SendInput fails (e.g. UIPI), play() still reports ground-truth without crashing."""
    import sushi.body.spotify_fast as sf_mod
    from sushi.body.os_primitives import OSPrimitiveError

    def _fail_hotkey(_keys: str) -> str:
        raise OSPrimitiveError("SENDINPUT_FAILED", "blocked by UIPI")

    monkeypatch.setattr(sf_mod, "send_win32_hotkey", _fail_hotkey)
    monkeypatch.setattr(sf_mod, "focus_window_by_title", lambda _t: "Spotify")

    ctrl = SpotifyFastController(
        tier="FREE",
        resolve_track_fn=lambda _q: asyncio.sleep(
            0, result=("spotify:track:4cOdK2wGLETKBW3PvgPWqT", "Bby Wow", "Artist X")
        ),
        launch_uri_fn=lambda _u: None,
        gsmtc_probe_fn=lambda: asyncio.sleep(
            0,
            result=PlaybackState(
                status="Paused", title="Bby Wow", artist="Artist X", app_id="Spotify"
            ),
        ),
        gsmtc_control_fn=lambda _a: asyncio.sleep(0, result=False),
        sleep_fn=lambda _s: asyncio.sleep(0),
        verify_timeout_s=0.4,
        poll_interval_s=0.1,
    )
    res = await ctrl.play("Bby Wow")
    assert res.playing is False
    assert "spotify:" not in res.format_reply().lower()
    assert "couldn't start playback" in res.format_reply().lower()


def test_ws_play_bby_wow_song_executes_tier0_with_zero_llm_calls(tmp_path: Path) -> None:
    """End-to-end /ws 'Play Bby Wow Song' runs via fast_path with zero LLM calls."""
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nSushi", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="test-secret-xyz",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, root_dir=tmp_path)
    mock_router = MagicMock(spec=LLMRouter)

    async def _fail_if_called(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("LLMRouter must NOT be called for Tier-0 Spotify play!")
        yield  # pragma: no cover

    mock_router.stream = _fail_if_called
    gate = SafetyGate(mem)

    async def _fake_play(query: str) -> str:
        return SpotifyPlayResult(
            ok=True,
            playing=True,
            title=query,
            artist="Verified Artist",
            uri="spotify:track:4cOdK2wGLETKBW3PvgPWqT",
            mode="uri_gsmtc",
            elapsed_ms=420.0,
        ).format_reply()

    fp = FastPathRouter(
        safety_gate=gate,
        handlers=OSHandlers(spotify_play_fn=_fake_play),
    )
    app = create_app(cfg, memory=mem, router=mock_router, fast_path=fp, safety_gate=gate)
    client = TestClient(app)
    try:
        assert client.post("/api/auth/login", json={"secret": "test-secret-xyz"}).status_code == 200
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
            ws.send_json(
                {
                    "type": "user_message",
                    "session_id": "sp-fast",
                    "text": "Play Bby Wow Song",
                }
            )
            frames: list[dict[str, Any]] = []
            for _ in range(10):
                ev = ws.receive_json()
                if ev.get("type") not in {"turn_stage", "thinking_delta"}:
                    frames.append(ev)
                if ev.get("type") == "turn_stage" and ev.get("stage") == "DONE":
                    break
            chunk, done = frames[0], frames[1]
            assert chunk["type"] == "assistant_chunk"
            assert chunk["provider"] == "fast_path"
            assert "Playing Bby Wow by Verified Artist on Spotify." in chunk["delta"]
            assert done["type"] == "assistant_done"
            assert done["provider"] == "fast_path"
    finally:
        mem.close()
