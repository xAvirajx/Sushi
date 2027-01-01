"""Real 5-test Windows acceptance suite against a live Sushi server (zero mocked dispatchers)."""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import re
import subprocess
import sys
import time
import uuid
import wave
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import websockets

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from sushi.body.os_primitives import list_windows  # noqa: E402
from sushi.body.watchdog import kill_proc_tree  # noqa: E402
from sushi.core.config import load_config  # noqa: E402
from sushi.core.redaction import redact_secrets  # noqa: E402
from sushi.learning.youtube_transcript import youtube_get_transcript, youtube_search  # noqa: E402

BLOCK_BYTES = 1024  # 512 samples * int16 mono @ 16 kHz
_RAW_JSON_TOOL_RE = re.compile(r'```(?:json)?\s*\{\s*"(?:tool|tools)"', re.IGNORECASE)
_YT_ID_RE = re.compile(
    r"(?:youtu\.be/|youtube\.com/(?:watch\?v=|shorts/))([A-Za-z0-9_-]{11})"
)
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "that",
        "this",
        "with",
        "you",
        "your",
        "are",
        "was",
        "were",
        "have",
        "has",
        "had",
        "not",
        "but",
        "from",
        "about",
        "into",
        "just",
        "like",
        "they",
        "them",
        "what",
        "when",
        "where",
        "which",
        "who",
        "how",
        "will",
        "would",
        "could",
        "should",
        "also",
        "very",
        "more",
        "some",
        "such",
        "only",
        "than",
        "then",
        "there",
        "here",
        "been",
        "being",
        "over",
        "after",
        "before",
        "short",
        "shorts",
        "video",
        "youtube",
        "city",
        "sushi",
        "summary",
        "music",
    }
)


@dataclass
class TestOutcome:
    test_id: str
    title: str
    passed: bool
    status: str  # PASS | FAIL | PARTIAL
    elapsed_s: float
    details: str
    evidence: dict[str, Any] = field(default_factory=dict)
    screenshot: str = ""
    log_file: str = ""


def _capture_screenshot(path: Path) -> str:
    try:
        import mss
        from PIL import Image

        path.parent.mkdir(parents=True, exist_ok=True)
        with mss.mss() as sct:
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            raw = sct.grab(mon)
            img = Image.frombytes("RGB", raw.size, raw.rgb)
            try:
                img.save(path, format="PNG")
            finally:
                img.close()
        return str(path)
    except Exception as exc:
        print(f"[warn] screenshot failed ({path.name}): {exc}", file=sys.stderr)
        return ""


def _write_json(path: Path, data: Any) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return str(path)


def _extract_keywords(text: str, *, limit: int = 30) -> set[str]:
    words = re.findall(r"[a-zA-Z]{4,}", text.lower())
    freq: dict[str, int] = {}
    for w in words:
        if w in _STOPWORDS:
            continue
        freq[w] = freq.get(w, 0) + 1
    ranked = sorted(freq.items(), key=lambda kv: (-kv[1], kv[0]))
    return {w for w, _ in ranked[:limit]}


def _synthesize_wav_16k(phrase: str, out_path: Path) -> bytes:
    """Synthesize a real 16 kHz mono int16 WAV using local piper-tts + 1.1s trailing silence."""
    from piper import PiperVoice

    model_path = REPO_ROOT / "data" / "models" / "en_US-lessac-low.onnx"
    if not model_path.is_file():
        raise FileNotFoundError(f"Piper model missing: {model_path}")
    voice = PiperVoice.load(str(model_path))
    pcm_chunks: list[np.ndarray] = []
    sr = 16_000
    for chunk in voice.synthesize(phrase):
        sr = int(getattr(chunk, "sample_rate", sr))
        raw = getattr(chunk, "audio_int16_bytes", b"")
        if raw:
            pcm_chunks.append(np.frombuffer(raw, dtype=np.int16))
        else:
            arr_f = np.asarray(getattr(chunk, "audio_float_array", []), dtype=np.float32)
            if arr_f.size:
                pcm_chunks.append((np.clip(arr_f, -1.0, 1.0) * 32767.0).astype(np.int16))
    if not pcm_chunks:
        raise RuntimeError(f"Piper synthesized zero samples for '{phrase}'.")
    audio = np.concatenate(pcm_chunks)
    if sr != 16_000:
        # Linear resample to exact 16 kHz mono int16
        out_len = max(1, int(round(audio.size * (16_000.0 / float(sr)))))
        x_old = np.linspace(0.0, 1.0, num=audio.size, endpoint=True)
        x_new = np.linspace(0.0, 1.0, num=out_len, endpoint=True)
        audio = np.interp(x_new, x_old, audio.astype(np.float32)).astype(np.int16)
    lead_silence = np.zeros(3200, dtype=np.int16)  # 0.2s lead-in
    tail_silence = np.zeros(17600, dtype=np.int16)  # 1.1s tail for VAD end-of-speech
    full_pcm = np.concatenate([lead_silence, audio, tail_silence])

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16_000)
        wf.writeframes(full_pcm.tobytes())
    wav_bytes = buf.getvalue()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(wav_bytes)
    return wav_bytes


def _wav_to_pcm16(wav_bytes: bytes) -> bytes:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        if wf.getframerate() != 16_000 or wf.getnchannels() != 1 or wf.getsampwidth() != 2:
            raise ValueError(
                f"Expected 16kHz mono int16 WAV, got "
                f"sr={wf.getframerate()} ch={wf.getnchannels()} sw={wf.getsampwidth()}"
            )
        return wf.readframes(wf.getnframes())


def _http_client(base_url: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=base_url,
        timeout=20.0,
        trust_env=False,
        headers={"Origin": base_url},
    )


async def _ensure_auth(client: httpx.AsyncClient, base_url: str) -> str | None:
    """Authenticate via local_auto_auth or env SUSHI_APP_SECRET (never reads .env files)."""
    me = await client.get("/api/auth/me")
    if me.status_code == 200 and me.json().get("authenticated", True):
        cookie_parts = [f"{k}={v}" for k, v in client.cookies.items()]
        return "; ".join(cookie_parts) if cookie_parts else None
    secret = os.environ.get("SUSHI_APP_SECRET", "").strip()
    if not secret:
        raise RuntimeError(
            f"Server at {base_url} requires authentication; set SUSHI_APP_SECRET in env."
        )
    res = await client.post("/api/auth/login", json={"secret": secret})
    if res.status_code != 200:
        raise RuntimeError(f"Login failed ({res.status_code}): {res.text[:200]}")
    cookie_parts = [f"{k}={v}" for k, v in client.cookies.items()]
    return "; ".join(cookie_parts) if cookie_parts else None


def _ws_url(base_url: str, path: str) -> str:
    return base_url.replace("http://", "ws://").replace("https://", "wss://") + path


def _ws_headers(base_url: str, cookie: str | None) -> dict[str, str]:
    hdrs = {"Origin": base_url}
    if cookie:
        hdrs["Cookie"] = cookie
    return hdrs


async def _send_chat_ws(
    base_url: str,
    cookie: str | None,
    prompt: str,
    *,
    session_id: str,
    timeout_s: float = 90.0,
) -> tuple[list[dict[str, Any]], float]:
    events: list[dict[str, Any]] = []
    t0 = time.monotonic()
    async with websockets.connect(
        _ws_url(base_url, "/ws"),
        additional_headers=_ws_headers(base_url, cookie),
        open_timeout=15.0,
        max_size=4 * 1024 * 1024,
    ) as ws:
        turn_id = f"verify-{uuid.uuid4().hex[:8]}"
        await ws.send(
            json.dumps(
                {
                    "type": "user_message",
                    "session_id": session_id,
                    "text": prompt,
                    "profile": "fast",
                    "turn_id": turn_id,
                }
            )
        )
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            remaining = max(0.1, deadline - time.monotonic())
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            except TimeoutError:
                break
            if not isinstance(raw, str):
                continue
            ev = json.loads(raw)
            events.append(ev)
            ev_type = ev.get("type")
            if ev_type == "assistant_done" and (
                not ev.get("turn_id") or ev.get("turn_id") == turn_id
            ):
                break
            if ev_type == "error" and ev.get("details", {}).get("turn_id") == turn_id:
                break
    return events, time.monotonic() - t0


def _collect_turn_text(events: list[dict[str, Any]]) -> str:
    for ev in reversed(events):
        if ev.get("type") == "assistant_done":
            return str(ev.get("full_text") or "")
    return "".join(
        str(ev.get("delta") or "") for ev in events if ev.get("type") == "assistant_chunk"
    )


async def _run_test1_ui_theme(
    base_url: str, cookie: str | None, out_dir: Path
) -> TestOutcome:
    theme_file = REPO_ROOT / "data" / "ui_theme.json"
    orig_raw = theme_file.read_text(encoding="utf-8") if theme_file.is_file() else ""
    orig_accent = "teal"
    if orig_raw:
        try:
            orig_accent = str(json.loads(orig_raw).get("accent") or "teal")
        except ValueError:
            orig_accent = "teal"
    try:
        # Reset to teal over /ws first (no cookie required under local_auto_auth)
        await _send_chat_ws(
            base_url,
            cookie,
            "switch theme to teal",
            session_id="verify-real-t1-reset",
            timeout_s=10.0,
        )

        events, elapsed = await _send_chat_ws(
            base_url,
            cookie,
            "switch theme to cyber",
            session_id="verify-real-t1",
            timeout_s=15.0,
        )
        updated = json.loads(theme_file.read_text(encoding="utf-8")) if theme_file.is_file() else {}
        saw_theme_ev = any(
            ev.get("type") == "ui_theme_changed"
            and (
                ev.get("accent") == "cyber"
                or (isinstance(ev.get("theme"), dict) and ev["theme"].get("accent") == "cyber")
            )
            for ev in events
        )
        errors = [ev for ev in events if ev.get("type") == "error"]
        ok = (
            updated.get("accent") == "cyber"
            and saw_theme_ev
            and not errors
            and elapsed < 1.5
        )
        shot = _capture_screenshot(out_dir / "test1_ui_theme.png")
        log_path = _write_json(
            out_dir / "test1_ui_theme.json",
            {
                "elapsed_s": round(elapsed, 3),
                "ui_theme_json": updated,
                "saw_ui_theme_changed": saw_theme_ev,
                "errors": errors,
                "events": events,
            },
        )
        details = (
            f"accent={updated.get('accent')!r}, ui_theme_changed={saw_theme_ev}, "
            f"errors={len(errors)}, latency={elapsed:.3f}s (target <1.5s)"
        )
        return TestOutcome(
            test_id="Test 1",
            title="Internal UI Theme Control (`switch theme to cyber`)",
            passed=ok,
            status="PASS" if ok else "FAIL",
            elapsed_s=round(elapsed, 3),
            details=details,
            evidence={"accent": updated.get("accent"), "saw_event": saw_theme_ev},
            screenshot=shot,
            log_file=log_path,
        )
    finally:
        if orig_raw and orig_accent != "cyber":
            try:
                await _send_chat_ws(
                    base_url,
                    cookie,
                    f"switch theme to {orig_accent}",
                    session_id="verify-real-t1-restore",
                    timeout_s=10.0,
                )
            except Exception:
                theme_file.write_text(orig_raw, encoding="utf-8")


async def _run_test2_app_launch(
    base_url: str, cookie: str | None, out_dir: Path
) -> TestOutcome:
    events, elapsed = await _send_chat_ws(
        base_url,
        cookie,
        "open chrome and open whatsapp",
        session_id="verify-real-t2",
        timeout_s=60.0,
    )
    await asyncio.sleep(1.5)
    windows = list_windows()
    titles = [t for _h, t in windows]
    has_chrome = any("chrome" in t.lower() for t in titles)
    has_whatsapp = any("whatsapp" in t.lower() for t in titles)

    reply = _collect_turn_text(events)
    blob = json.dumps(events, ensure_ascii=False)
    has_exec_nf = "EXECUTABLE_NOT_FOUND" in blob
    has_not_allow = "APP_NOT_ALLOWLISTED" in blob
    red_reqs = [
        ev
        for ev in events
        if ev.get("type") == "approval_request" and str(ev.get("tier")).lower() == "red"
    ]
    errors = [ev for ev in events if ev.get("type") == "error"]
    ok = (
        has_chrome
        and has_whatsapp
        and not has_exec_nf
        and not has_not_allow
        and not red_reqs
        and not errors
    )
    shot = _capture_screenshot(out_dir / "test2_app_launch.png")
    log_path = _write_json(
        out_dir / "test2_app_launch.json",
        {
            "elapsed_s": round(elapsed, 3),
            "reply": reply,
            "has_chrome_window": has_chrome,
            "has_whatsapp_window": has_whatsapp,
            "windows": titles,
            "has_EXECUTABLE_NOT_FOUND": has_exec_nf,
            "has_APP_NOT_ALLOWLISTED": has_not_allow,
            "red_approvals": red_reqs,
            "errors": errors,
            "events": events,
        },
    )
    details = (
        f"chrome_win={has_chrome}, whatsapp_win={has_whatsapp}, "
        f"EXECUTABLE_NOT_FOUND={has_exec_nf}, APP_NOT_ALLOWLISTED={has_not_allow}, "
        f"red_approvals={len(red_reqs)}, errors={len(errors)}, elapsed={elapsed:.2f}s"
    )
    return TestOutcome(
        test_id="Test 2",
        title="Real Windows App Launch (Chrome + WhatsApp Desktop)",
        passed=ok,
        status="PASS" if ok else "FAIL",
        elapsed_s=round(elapsed, 3),
        details=details,
        evidence={"chrome_win": has_chrome, "whatsapp_win": has_whatsapp, "reply": reply[:240]},
        screenshot=shot,
        log_file=log_path,
    )


async def _run_test3_youtube_short(
    base_url: str, cookie: str | None, out_dir: Path
) -> TestOutcome:
    # Snapshot pre-existing CDP YouTube tab IDs so we verify Sushi closes its temp tab cleanly
    pre_yt_ids: set[str] = set()
    try:
        async with httpx.AsyncClient(timeout=3.0, trust_env=False) as cdp_client:
            r = await cdp_client.get("http://127.0.0.1:9222/json/list")
            if r.status_code == 200 and isinstance(r.json(), list):
                for t in r.json():
                    if (
                        isinstance(t, dict)
                        and t.get("type") == "page"
                        and "youtube.com" in str(t.get("url") or "").lower()
                        and t.get("id")
                    ):
                        pre_yt_ids.add(str(t["id"]))
    except Exception:
        pre_yt_ids = set()

    prompt = (
        "Go to YouTube, search city sushi, play one of its Shorts in a new tab, "
        "summarize what it is actually about, and close the temporary YouTube tab "
        "when you are done."
    )
    events, elapsed = await _send_chat_ws(
        base_url,
        cookie,
        prompt,
        session_id="verify-real-t3",
        timeout_s=150.0,
    )
    reply = _collect_turn_text(events)
    blob = json.dumps(events, ensure_ascii=False)
    saw_browser_tool = any(
        k in blob for k in ("browser_open_url", "browser_cdp", "browser_click")
    )
    saw_browser_close_tab = "browser_close_tab" in blob
    saw_yt_transcript = "youtube_get_transcript" in blob
    saw_budget_err = "TOOL_BUDGET_EXCEEDED" in blob
    raw_json_dumped = bool(_RAW_JSON_TOOL_RE.search(reply))

    # Inspect live Chrome CDP tabs AFTER completion (temp YouTube tab must be closed!)
    cdp_tabs: list[dict[str, Any]] = []
    new_yt_tabs_left: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(timeout=3.0, trust_env=False) as cdp_client:
            r = await cdp_client.get("http://127.0.0.1:9222/json/list")
            if r.status_code == 200 and isinstance(r.json(), list):
                cdp_tabs = [
                    {"id": t.get("id"), "title": t.get("title"), "url": t.get("url")}
                    for t in r.json()
                    if isinstance(t, dict) and t.get("type") == "page"
                ]
                new_yt_tabs_left = [
                    t
                    for t in cdp_tabs
                    if "youtube.com" in str(t.get("url") or "").lower()
                    and str(t.get("id") or "") not in pre_yt_ids
                ]
    except Exception:
        cdp_tabs = []
    cdp_temp_tab_closed = saw_browser_close_tab and not new_yt_tabs_left

    # Independent transcript grounding check
    transcript_keywords: set[str] = set()
    matched_keywords: list[str] = []
    checked_video_id = ""
    yt_ids = list(
        dict.fromkeys(
            [
                *_YT_ID_RE.findall(
                    " ".join(str(t.get("url") or "") for t in cdp_tabs)
                ),
                *_YT_ID_RE.findall(blob),
            ]
        )
    )
    if not yt_ids:
        try:
            sr = await youtube_search("city sushi", shorts_only=True, max_results=10)
            reply_cf = reply.casefold()
            # Prefer the exact Short whose title or channel appears in Sushi's reply
            ranked_sr = sorted(
                sr,
                key=lambda item: (
                    (1 if str(item.get("channel") or "").casefold() in reply_cf else 0)
                    + (1 if str(item.get("title") or "").casefold()[:18] in reply_cf else 0)
                ),
                reverse=True,
            )
            for item in ranked_sr:
                vid = str(item.get("video_id") or item.get("id") or "")
                if vid:
                    yt_ids.append(vid)
        except Exception as exc:
            print(f"[warn] fallback youtube_search failed: {exc}", file=sys.stderr)
    app_cfg = load_config()
    for vid in yt_ids[:3]:
        try:
            tx = await youtube_get_transcript(vid, config=app_cfg)
            tx_text = str(
                tx.get("transcript_text") or tx.get("transcript") or tx.get("text") or ""
            )
            if tx_text.strip():
                checked_video_id = vid
                transcript_keywords = _extract_keywords(tx_text, limit=40)
                reply_lower = reply.lower()
                matched_keywords = sorted(k for k in transcript_keywords if k in reply_lower)
                break
        except Exception as exc:
            print(
                f"[warn] transcript grounding lookup failed ({vid}): {exc}",
                file=sys.stderr,
            )
            continue

    errors = [ev for ev in events if ev.get("type") == "error"]
    ok = (
        saw_browser_tool
        and cdp_temp_tab_closed
        and saw_yt_transcript
        and not raw_json_dumped
        and not saw_budget_err
        and bool(reply.strip())
        and (len(matched_keywords) >= 2 if transcript_keywords else False)
        and not errors
    )
    shot = _capture_screenshot(out_dir / "test3_youtube_short.png")
    log_path = _write_json(
        out_dir / "test3_youtube_short.json",
        {
            "elapsed_s": round(elapsed, 3),
            "reply": reply,
            "saw_browser_tool": saw_browser_tool,
            "saw_browser_close_tab": saw_browser_close_tab,
            "pre_yt_ids": sorted(pre_yt_ids),
            "new_yt_tabs_left": new_yt_tabs_left,
            "cdp_temp_tab_closed": cdp_temp_tab_closed,
            "cdp_tabs": cdp_tabs,
            "saw_youtube_get_transcript": saw_yt_transcript,
            "raw_json_dumped": raw_json_dumped,
            "saw_TOOL_BUDGET_EXCEEDED": saw_budget_err,
            "checked_video_id": checked_video_id,
            "matched_keywords": matched_keywords,
            "transcript_keywords_sample": sorted(transcript_keywords)[:20],
            "errors": errors,
            "events": events,
        },
    )
    details = (
        f"browser_tool={saw_browser_tool}, close_tab={saw_browser_close_tab}, "
        f"new_yt_left={len(new_yt_tabs_left)}, transcript_tool={saw_yt_transcript}, "
        f"kw_hits={len(matched_keywords)} ({matched_keywords[:6]}), raw_json={raw_json_dumped}, "
        f"budget_err={saw_budget_err}, errors={len(errors)}, elapsed={elapsed:.2f}s"
    )
    return TestOutcome(
        test_id="Test 3",
        title="Grounded YouTube Short Search + Summary + Temp Tab Cleanup",
        passed=ok,
        status="PASS" if ok else "FAIL",
        elapsed_s=round(elapsed, 3),
        details=details,
        evidence={
            "video_id": checked_video_id,
            "matched_keywords": matched_keywords[:8],
            "close_tab": saw_browser_close_tab,
            "new_yt_left": len(new_yt_tabs_left),
        },
        screenshot=shot,
        log_file=log_path,
    )


async def _run_test4_whatsapp_approval(
    base_url: str,
    cookie: str | None,
    recipient: str,
    out_dir: Path,
    *,
    server_log_path: Path | None = None,
) -> TestOutcome:
    t0 = time.monotonic()
    events: list[dict[str, Any]] = []
    timeline: list[dict[str, Any]] = []
    req_id = ""
    approval_ev: dict[str, Any] | None = None
    approve_chat_reply = ""
    resolved_ev: dict[str, Any] | None = None
    stayed_alive_s = 0.0
    auto_denied = False
    log_start_offset = (
        server_log_path.stat().st_size
        if server_log_path is not None and server_log_path.is_file()
        else 0
    )

    draft_msg = "Automated Sushi verification draft - please ignore"
    prompt = (
        f"Send a WhatsApp message to '{recipient}' saying '{draft_msg}'. "
        "Use the native WhatsApp Desktop app (never web.whatsapp.com)."
    )

    async with websockets.connect(
        _ws_url(base_url, "/ws"),
        additional_headers=_ws_headers(base_url, cookie),
        open_timeout=15.0,
        max_size=4 * 1024 * 1024,
    ) as ws:
        turn_id = f"verify-t4-{uuid.uuid4().hex[:8]}"
        await ws.send(
            json.dumps(
                {
                    "type": "user_message",
                    "session_id": "verify-real-t4",
                    "text": prompt,
                    "profile": "fast",
                    "turn_id": turn_id,
                }
            )
        )
        deadline = time.monotonic() + 65.0
        while time.monotonic() < deadline and approval_ev is None:
            try:
                raw = await asyncio.wait_for(
                    ws.recv(), timeout=max(0.1, deadline - time.monotonic())
                )
            except TimeoutError:
                break
            if not isinstance(raw, str):
                continue
            ev = json.loads(raw)
            events.append(ev)
            if ev.get("type") == "approval_request" and str(ev.get("tier")).lower() == "red":
                approval_ev = ev
                req_id = str(ev.get("request_id") or "")
                timeline.append(
                    {"t": round(time.monotonic() - t0, 2), "event": "red_created", "id": req_id}
                )
                break
            if ev.get("type") == "assistant_done" and ev.get("turn_id") == turn_id:
                break

        # Verify whether a Red-tier pending approval stayed alive > 15s (no 8.1s auto-deny)
        if req_id:
            alive_start = time.monotonic()
            async with _http_client(base_url) as client:
                if cookie:
                    client.headers["Cookie"] = cookie
                else:
                    poll_cookie = await _ensure_auth(client, base_url)
                    if poll_cookie:
                        client.headers["Cookie"] = poll_cookie
                for step in range(8):
                    await asyncio.sleep(2.0)
                    r = await client.get("/api/approvals")
                    if r.status_code != 200:
                        raise RuntimeError(
                            f"GET /api/approvals failed with HTTP {r.status_code}"
                        )
                    pending_body = r.json()
                    pending = (
                        pending_body.get("approvals", [])
                        if isinstance(pending_body, dict)
                        else pending_body
                    )
                    still_here = any(
                        isinstance(item, dict)
                        and str(item.get("request_id") or "") == req_id
                        for item in pending
                    )
                    stayed_alive_s = time.monotonic() - alive_start
                    timeline.append(
                        {
                            "t": round(stayed_alive_s, 2),
                            "poll": step + 1,
                            "still_pending": still_here,
                        }
                    )
                    if not still_here:
                        auto_denied = True
                        break

            # Safely DENY first so real contact is NEVER spammed!
            await ws.send(
                json.dumps(
                    {
                        "type": "approval_response",
                        "request_id": req_id,
                        "decision": "deny",
                    }
                )
            )
            res_deadline = time.monotonic() + 10.0
            while time.monotonic() < res_deadline:
                try:
                    raw = await asyncio.wait_for(
                        ws.recv(), timeout=max(0.1, res_deadline - time.monotonic())
                    )
                except TimeoutError:
                    break
                if not isinstance(raw, str):
                    continue
                ev = json.loads(raw)
                events.append(ev)
                if ev.get("type") == "approval_resolved" and ev.get("request_id") == req_id:
                    resolved_ev = ev
                    break

    elapsed = time.monotonic() - t0
    blob = json.dumps(events, ensure_ascii=False)
    saw_bad_amber = "no amber countdown action is waiting" in approve_chat_reply.lower()
    saw_web_wa = "web.whatsapp.com" in blob.lower()
    llm_turns = sum(
        1
        for ev in events
        if ev.get("type") == "turn_stage"
        and str(ev.get("stage") or "") == "THINKING"
        and str(ev.get("session_id") or "") in {"", "verify-real-t4"}
        and str(ev.get("provider") or "") not in {"", "router", "body", "fast_path"}
    )
    if llm_turns == 0:
        llm_turns = sum(
            1
            for ev in events
            if ev.get("type") == "turn_stage" and str(ev.get("stage") or "") == "THINKING"
        )
    approval_summary = str((approval_ev or {}).get("summary") or "")
    approval_action = str(
        (approval_ev or {}).get("action") or (approval_ev or {}).get("tool") or ""
    )
    used_whatsapp_desktop_send = (
        "whatsapp_desktop_send" in blob or "whatsapp_desktop_send" in approval_action
    )
    wa_windows = [t for _h, t in list_windows() if "whatsapp" in t.lower()]
    beginpaint_errors: list[str] = []
    if server_log_path is not None and server_log_path.is_file():
        try:
            with server_log_path.open("r", encoding="utf-8", errors="replace") as fh:
                fh.seek(log_start_offset)
                tail = fh.read()
            for marker in ("BeginPaint", "LP__PAINTSTRUCT", "ctypes.ArgumentError"):
                if marker in tail:
                    beginpaint_errors.append(marker)
        except OSError:
            pass

    shot = _capture_screenshot(out_dir / "test4_whatsapp_approval.png")
    log_path = _write_json(
        out_dir / "test4_whatsapp_approval.json",
        {
            "elapsed_s": round(elapsed, 3),
            "recipient": recipient,
            "red_request_id": req_id,
            "approval_action": approval_action,
            "approval_summary": approval_summary,
            "used_whatsapp_desktop_send": used_whatsapp_desktop_send,
            "saw_web_whatsapp": saw_web_wa,
            "whatsapp_windows": wa_windows,
            "llm_turns": llm_turns,
            "beginpaint_errors": beginpaint_errors,
            "stayed_alive_s": round(stayed_alive_s, 2),
            "auto_denied_before_15s": auto_denied,
            "approve_chat_reply": approve_chat_reply,
            "saw_no_amber_message": saw_bad_amber,
            "resolved_event": resolved_ev,
            "timeline": timeline,
            "events": events,
        },
    )
    ok = (
        bool(req_id)
        and used_whatsapp_desktop_send
        and not saw_web_wa
        and bool(wa_windows)
        and llm_turns <= 2
        and not beginpaint_errors
        and stayed_alive_s >= 15.0
        and not auto_denied
        and not saw_bad_amber
        and resolved_ev is not None
        and str(resolved_ev.get("status") or "").lower() in {"denied", "deny"}
    )
    details = (
        f"red_id={req_id or 'MISSING'}, wa_tool={used_whatsapp_desktop_send}, "
        f"web_wa={saw_web_wa}, wa_win={bool(wa_windows)}, llm_turns={llm_turns} (<=2), "
        f"beginpaint_errs={beginpaint_errors}, stayed_alive={stayed_alive_s:.1f}s (>=15s), "
        f"auto_denied={auto_denied}, amber_bug={saw_bad_amber}, "
        f"resolved={resolved_ev.get('status') if resolved_ev else 'NONE'}"
    )
    return TestOutcome(
        test_id="Test 4",
        title=f"WhatsApp Desktop 1-Call Draft + Red-Tier Gate (`{recipient}`, safe deny)",
        passed=ok,
        status="PASS" if ok else "FAIL",
        elapsed_s=round(elapsed, 3),
        details=details,
        evidence={
            "red_id": req_id,
            "stayed_alive_s": round(stayed_alive_s, 2),
            "llm_turns": llm_turns,
            "wa_tool": used_whatsapp_desktop_send,
            "beginpaint_errors": beginpaint_errors,
        },
        screenshot=shot,
        log_file=log_path,
    )


async def _run_live_voice_pass(
    base_url: str,
    cookie: str | None,
    pcm_bytes: bytes,
    *,
    label: str,
    timeout_s: float = 45.0,
) -> dict[str, Any]:
    t0 = time.monotonic()
    json_events: list[dict[str, Any]] = []
    audio_bytes_len = 0
    live_mode = "unknown"
    audio_rates: list[int] = []

    async with websockets.connect(
        _ws_url(base_url, "/ws/live-voice"),
        additional_headers=_ws_headers(base_url, cookie),
        open_timeout=15.0,
        max_size=4 * 1024 * 1024,
    ) as ws:
        ready = json.loads(await asyncio.wait_for(ws.recv(), timeout=10.0))
        json_events.append(ready)

        await ws.send(
            json.dumps(
                {
                    "type": "live_voice_control",
                    "action": "start",
                    "client_playback": True,
                }
            )
        )
        # Wait for start/fallback status frame (Gemini Live connect can take 2-4s)
        start_wait = time.monotonic() + 10.0
        while time.monotonic() < start_wait:
            rem = max(0.1, start_wait - time.monotonic())
            try:
                pkt = await asyncio.wait_for(ws.recv(), timeout=rem)
            except TimeoutError:
                break
            if isinstance(pkt, bytes):
                audio_bytes_len += len(pkt)
                continue
            ev = json.loads(pkt)
            json_events.append(ev)
            if ev.get("type") == "live_voice_fallback":
                live_mode = str(ev.get("live_voice_mode") or "offline_duplex")
                break
            if ev.get("type") == "presence_state" and ev.get("live_voice_mode") in {
                "live",
                "offline_duplex",
            }:
                live_mode = str(ev["live_voice_mode"])
                if live_mode == "live":
                    break

        # Stream 16 kHz mono int16 PCM in 512-sample blocks
        for off in range(0, len(pcm_bytes), BLOCK_BYTES):
            chunk = pcm_bytes[off : off + BLOCK_BYTES]
            await ws.send(chunk)
            await asyncio.sleep(0.012)

        deadline = time.monotonic() + timeout_s
        saw_user_tx = False
        saw_assistant_tx = False
        while time.monotonic() < deadline:
            remaining = max(0.2, deadline - time.monotonic())
            try:
                pkt = await asyncio.wait_for(ws.recv(), timeout=remaining)
            except TimeoutError:
                break
            if isinstance(pkt, bytes):
                audio_bytes_len += len(pkt)
                if saw_assistant_tx and audio_bytes_len > 0:
                    # Wait a tiny window to gather trailing chunks then finish
                    await asyncio.sleep(0.3)
                    break
                continue
            ev = json.loads(pkt)
            json_events.append(ev)
            ev_t = ev.get("type")
            if ev_t == "live_voice_fallback":
                live_mode = str(ev.get("live_voice_mode") or "offline_duplex")
            elif ev_t == "presence_state" and ev.get("live_voice_mode") in {
                "live",
                "offline_duplex",
            }:
                live_mode = str(ev["live_voice_mode"])
            elif ev_t == "live_voice_audio_meta":
                audio_rates.append(int(ev.get("sample_rate") or 0))
            elif ev_t == "live_voice_transcript" and ev.get("final"):
                if ev.get("role") == "user":
                    saw_user_tx = True
                elif ev.get("role") == "assistant":
                    saw_assistant_tx = True
            if saw_user_tx and saw_assistant_tx and audio_bytes_len > 0:
                break

        await ws.send(json.dumps({"type": "live_voice_control", "action": "stop"}))

    user_texts = [
        str(e.get("text") or "")
        for e in json_events
        if e.get("type") == "live_voice_transcript" and e.get("role") == "user" and e.get("final")
    ]
    asst_texts = [
        str(e.get("text") or "")
        for e in json_events
        if e.get("type") == "live_voice_transcript"
        and e.get("role") == "assistant"
        and e.get("final")
    ]
    return {
        "label": label,
        "live_voice_mode": live_mode,
        "elapsed_s": round(time.monotonic() - t0, 3),
        "user_transcripts": user_texts,
        "assistant_transcripts": asst_texts,
        "audio_bytes_received": audio_bytes_len,
        "audio_sample_rates": audio_rates,
        "passed": bool(user_texts and asst_texts and audio_bytes_len > 0),
        "events": json_events,
    }


def _spawn_offline_server(port: int) -> subprocess.Popen[bytes]:
    env = dict(os.environ)
    env["GEMINI_API_KEY"] = ""
    env["SUSHI_TRAY_ENABLED"] = "false"
    env["SUSHI_WAKE_ENABLED"] = "false"
    env["SUSHI_CRON_ENABLED"] = "false"
    env["SUSHI_PORT"] = str(port)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = env["NO_PROXY"]
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "sushi",
            "start",
            "--no-browser",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=str(REPO_ROOT),
        env=env,
        shell=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


async def _wait_health(base_url: str, timeout_s: float = 25.0) -> bool:
    deadline = time.monotonic() + timeout_s
    async with _http_client(base_url) as client:
        while time.monotonic() < deadline:
            try:
                r = await client.get("/api/health")
                if r.status_code == 200:
                    return True
            except Exception as exc:
                print(f"[warn] health poll retry ({base_url}): {exc}", file=sys.stderr)
            await asyncio.sleep(0.4)
    return False


async def _run_test5_live_voice(
    base_url: str, cookie: str | None, out_dir: Path, *, offline_port: int
) -> TestOutcome:
    t0 = time.monotonic()
    wav_path = out_dir / "test5_cmd.wav"
    wav_bytes = _synthesize_wav_16k("what windows are open", wav_path)
    pcm_bytes = _wav_to_pcm16(wav_bytes)

    pass_a = await _run_live_voice_pass(base_url, cookie, pcm_bytes, label="primary_server")
    pass_b: dict[str, Any] | None = None
    if pass_a["live_voice_mode"] == "live":
        # Also verify explicit offline fallback mode against a real no-key server process
        off_url = f"http://127.0.0.1:{offline_port}"
        proc = _spawn_offline_server(offline_port)
        try:
            if await _wait_health(off_url):
                async with _http_client(off_url) as off_client:
                    off_cookie = await _ensure_auth(off_client, off_url)
                pass_b = await _run_live_voice_pass(
                    off_url, off_cookie, pcm_bytes, label="offline_fallback_server"
                )
            else:
                pass_b = {"label": "offline_fallback_server", "passed": False, "error": "timeout"}
        finally:
            kill_proc_tree(proc.pid)

    shot = _capture_screenshot(out_dir / "test5_live_voice.png")
    log_path = _write_json(
        out_dir / "test5_live_voice.json",
        {"wav_path": str(wav_path), "pass_a": pass_a, "pass_b": pass_b},
    )
    elapsed = time.monotonic() - t0
    ok_a = bool(pass_a["passed"])
    ok_b = bool(pass_b["passed"]) if pass_b is not None else False
    overall_ok = ok_a and (ok_b if pass_b is not None else False)
    status = "PASS" if overall_ok else ("PARTIAL" if ok_a else "FAIL")
    mode_note = (
        f"pass_a mode={pass_a['live_voice_mode']} passed={ok_a} "
        f"audio={pass_a['audio_bytes_received']}B "
        f"tx={pass_a['user_transcripts'][:1]} -> {pass_a['assistant_transcripts'][:1]}"
    )
    if pass_b is not None:
        mode_note += (
            f"; pass_b mode={pass_b.get('live_voice_mode')} passed={ok_b} "
            f"audio={pass_b.get('audio_bytes_received', 0)}B"
        )
    else:
        mode_note += "; gemini_live_mode=UNREACHABLE_OR_NO_KEY (tested offline_duplex only)"
    return TestOutcome(
        test_id="Test 5",
        title="Live Voice Round-Trip (`ws://127.0.0.1:8090/ws/live-voice`)",
        passed=overall_ok,
        status=status,
        elapsed_s=round(elapsed, 3),
        details=mode_note,
        evidence={
            "pass_a_mode": pass_a["live_voice_mode"],
            "pass_a_audio": pass_a["audio_bytes_received"],
        },
        screenshot=shot,
        log_file=log_path,
    )


def _write_report(report_path: Path, outcomes: list[TestOutcome], base_url: str) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Real Windows 5-Test Acceptance Suite Report",
        "",
        f"- **Generated:** {datetime.now(UTC).isoformat()}",
        f"- **Target Server:** `{base_url}`",
        "- **Mocked Dispatchers:** None (100% real Sushi server, OS primitives, CDP, and audio)",
        "",
        "## Summary Table",
        "",
        "| Test | Workflow | Status | Elapsed (s) | Key Evidence |",
        "|---|---|---|---|---|",
    ]
    for o in outcomes:
        safe_details = redact_secrets(o.details).replace("|", "\\|")
        lines.append(
            f"| **{o.test_id}** | {o.title} | **{o.status}** | {o.elapsed_s:.3f} | {safe_details} |"
        )
    lines.extend(["", "## Artifacts", ""])
    for o in outcomes:
        lines.append(f"### {o.test_id}: {o.title} — `{o.status}`")
        lines.append(f"- Details: {redact_secrets(o.details)}")
        if o.log_file:
            lines.append(f"- Log: `{o.log_file}`")
        if o.screenshot:
            lines.append(f"- Screenshot: `{o.screenshot}`")
        lines.append("")
    report_path.write_text("\n".join(lines), encoding="utf-8")


async def _async_main(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = Path(args.report)
    base_url = args.base_url.rstrip("/")

    async with _http_client(base_url) as client:
        health = await client.get("/api/health")
        if health.status_code != 200:
            raise RuntimeError(f"Server health check failed: {health.status_code}")
        cookie = await _ensure_auth(client, base_url)

    outcomes: list[TestOutcome] = []
    runners = [
        ("1", lambda: _run_test1_ui_theme(base_url, cookie, out_dir)),
        ("2", lambda: _run_test2_app_launch(base_url, cookie, out_dir)),
        ("3", lambda: _run_test3_youtube_short(base_url, cookie, out_dir)),
        (
            "4",
            lambda: _run_test4_whatsapp_approval(
                base_url,
                cookie,
                args.test_recipient,
                out_dir,
                server_log_path=Path(args.server_log) if args.server_log else None,
            ),
        ),
        (
            "5",
            lambda: _run_test5_live_voice(
                base_url, cookie, out_dir, offline_port=args.offline_voice_port
            ),
        ),
    ]
    selected = {x.strip() for x in args.tests.split(",") if x.strip()} if args.tests else set()
    for idx, (tid, fn) in enumerate(runners):
        if selected and tid not in selected:
            continue
        if idx > 0 and args.inter_test_delay > 0 and tid in {"3", "4"}:
            await asyncio.sleep(args.inter_test_delay)
        print(f"\n[real_workflows] Running Test {tid}...", flush=True)
        try:
            outcome = await fn()
        except Exception as exc:
            outcome = TestOutcome(
                test_id=f"Test {tid}",
                title=f"Test {tid}",
                passed=False,
                status="FAIL",
                elapsed_s=0.0,
                details=f"Exception: {redact_secrets(str(exc))}",
            )
        print(
            f"[real_workflows] {outcome.test_id}: {outcome.status} ({outcome.elapsed_s:.2f}s) "
            f"- {outcome.details}",
            flush=True,
        )
        outcomes.append(outcome)

    _write_report(report_path, outcomes, base_url)
    _write_json(out_dir / "summary.json", [asdict(o) for o in outcomes])
    print(f"\n[real_workflows] Report written to {report_path}", flush=True)
    return 0 if all(o.passed for o in outcomes) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="5-test real Windows acceptance suite for Sushi.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8090")
    parser.add_argument("--out-dir", default=".audit-sandbox/real_workflows")
    parser.add_argument("--report", default=".audit-sandbox/real_workflow_report.md")
    parser.add_argument("--test-recipient", default="upkatta")
    parser.add_argument("--offline-voice-port", type=int, default=8091)
    parser.add_argument("--tests", default="", help="Optional comma-separated test IDs e.g. 1,2,5")
    parser.add_argument(
        "--server-log",
        default="",
        help="Optional live server log path to scan for BeginPaint errors",
    )
    parser.add_argument("--inter-test-delay", type=float, default=12.0)
    args = parser.parse_args()
    return asyncio.run(_async_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
