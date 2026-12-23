"""Zero-bloat, SSRF-safe YouTube transcript fetcher for `fabric-youtube-transcript`."""

from __future__ import annotations

import asyncio
import contextlib
import html
import ipaddress
import json
import logging
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlparse

import httpx

from sushi.body.os_primitives import resolve_safe_executable
from sushi.core.config import SushiConfig
from sushi.core.redaction import redact_secrets, scrub_child_env
from sushi.verification.evidence import sanitize_untrusted_text, wrap_untrusted_block

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"
_CREATE_NO_WINDOW = 0x08000000 if _IS_WIN else 0
GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
DEFAULT_MAX_AUDIO_SECONDS = 180.0
_MAX_AUDIO_FILE_BYTES = 25 * 1024 * 1024
_INITIAL_DATA_RE = re.compile(
    r"var\s+ytInitialData\s*=\s*(\{.+?\})\s*;\s*</script>",
    re.DOTALL,
)

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_MAX_WATCH_HTML_BYTES = 2_000_000
_MAX_TIMEDTEXT_XML_BYTES = 512_000
_XML_DTD_RE = re.compile(r"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_PLAYER_RESP_RE = re.compile(
    r"ytInitialPlayerResponse\s*=\s*(\{.+?\})\s*;\s*(?:var\s|</script>)",
    re.DOTALL,
)
_ALLOWED_YOUTUBE_HOSTS = frozenset(
    {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}
)
_ALLOWED_CAPTION_HOSTS = frozenset({"www.youtube.com", "youtube.com", "video.google.com"})


class TranscriptValidationError(ValueError):
    """Raised when a URL fails strict YouTube HTTPS / SSRF validation."""


class TranscriptExtractionError(RuntimeError):
    """Raised when all grounded YouTube transcript extraction tiers fail."""


CommandRunner = Callable[..., Awaitable[tuple[int, str, str]]]


def _validate_https_host(url: str, *, allowed_hosts: frozenset[str], label: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() != "https":
        raise TranscriptValidationError(f"Only https:// {label} URLs are permitted.")
    if parsed.username is not None or parsed.password is not None:
        raise TranscriptValidationError(f"{label} URL must not contain userinfo.")
    if parsed.port not in (None, 443):
        raise TranscriptValidationError(f"{label} URL must use default HTTPS port 443.")
    host = (parsed.hostname or "").lower()
    if not host or host not in allowed_hosts:
        raise TranscriptValidationError(f"Host '{host}' is not an allowed {label} domain.")
    try:
        ipaddress.ip_address(host)
        raise TranscriptValidationError("Raw IP literals are forbidden.")
    except ValueError:
        pass
    return host


def extract_video_id(url: str) -> str:
    """Validate an HTTPS YouTube URL (blocking SSRF/private hosts) and return the 11-char ID."""
    raw = url.strip()
    host = _validate_https_host(raw, allowed_hosts=_ALLOWED_YOUTUBE_HOSTS, label="YouTube")
    parsed = urlparse(raw)

    video_id = ""
    if host == "youtu.be":
        video_id = parsed.path.lstrip("/").split("/", 1)[0]
    else:
        qs = parse_qs(parsed.query)
        if "v" in qs and qs["v"]:
            video_id = qs["v"][0]
        elif parsed.path.startswith("/shorts/"):
            video_id = parsed.path.split("/shorts/", 1)[1].split("/", 1)[0]

    if not _VIDEO_ID_RE.fullmatch(video_id):
        raise TranscriptValidationError("Could not extract a valid 11-character YouTube video ID.")
    return video_id


async def fetch_youtube_transcript(
    url: str,
    *,
    lang: str = "en",
    client: httpx.AsyncClient | None = None,
    timeout: float = 15.0,
) -> str:
    """Fetch, size-cap, DTD-check, and sanitize YouTube timedtext XML captions."""
    video_id = extract_video_id(url)
    watch_url = f"https://www.youtube.com/watch?v={video_id}"
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=timeout, follow_redirects=False)
    try:
        resp = await http.get(watch_url, timeout=timeout)
        resp.raise_for_status()
        if len(resp.content) > _MAX_WATCH_HTML_BYTES:
            raise TranscriptValidationError("YouTube watch page exceeded byte cap.")
        m = _PLAYER_RESP_RE.search(resp.text)
        if not m:
            raise TranscriptValidationError("YouTube player caption metadata not found.")
        try:
            player_json = json.loads(m.group(1))
        except ValueError as exc:
            raise TranscriptValidationError("Malformed YouTube player metadata.") from exc

        tracks = (
            player_json.get("captions", {})
            .get("playerCaptionsTracklistRenderer", {})
            .get("captionTracks", [])
        )
        if not isinstance(tracks, list) or not tracks:
            raise TranscriptValidationError("No caption tracks available for video.")

        chosen_url = ""
        for track in tracks:
            if isinstance(track, dict) and str(track.get("languageCode", "")).startswith(lang):
                chosen_url = str(track.get("baseUrl", ""))
                break
        if not chosen_url and isinstance(tracks[0], dict):
            chosen_url = str(tracks[0].get("baseUrl", ""))

        try:
            _validate_https_host(
                chosen_url, allowed_hosts=_ALLOWED_CAPTION_HOSTS, label="Caption track"
            )
        except TranscriptValidationError as exc:
            raise TranscriptValidationError("Caption track URL failed origin validation.") from exc

        cap_resp = await http.get(chosen_url, timeout=timeout)
        cap_resp.raise_for_status()
        if len(cap_resp.content) > _MAX_TIMEDTEXT_XML_BYTES:
            raise TranscriptValidationError("YouTube caption XML exceeded size cap.")
        xml_text = cap_resp.text
        if _XML_DTD_RE.search(xml_text):
            raise TranscriptValidationError("Caption XML DTD/ENTITY declarations are forbidden.")
        root = ET.fromstring(xml_text)
        parts = [
            " ".join(html.unescape(elem.text or "").split())
            for elem in root.findall(".//text")
            if elem.text and elem.text.strip()
        ]
        raw_transcript = " ".join(p for p in parts if p)
        return sanitize_untrusted_text(raw_transcript)
    finally:
        if owns_client:
            await http.aclose()


async def fetch_youtube_transcript_envelope(
    url: str,
    *,
    lang: str = "en",
    client: httpx.AsyncClient | None = None,
    timeout: float = 15.0,
) -> str:
    """Fetch YouTube captions and wrap output in a nonce-tagged `<untrusted_evidence>` envelope."""
    clean = await fetch_youtube_transcript(url, lang=lang, client=client, timeout=timeout)
    return wrap_untrusted_block("youtube.transcript", clean, max_chars=8000)


def resolve_media_binary(name: str) -> str | None:
    """Resolve `yt-dlp` or `ffmpeg` safely without CWD hijack."""
    candidates = [name, f"{name}.exe"] if _IS_WIN and not name.endswith(".exe") else [name]
    bundled_roots = (
        Path(sys.executable).resolve().parent.parent,
        Path(__file__).resolve().parents[3],
    )
    for root in bundled_roots:
        bin_dir = root / "bin"
        if not bin_dir.is_dir():
            continue
        for cand in candidates:
            bundled = bin_dir / cand
            if bundled.is_file():
                return str(bundled)
    for cand in candidates:
        hit = resolve_safe_executable(cand)
        if hit:
            return hit
    if _IS_WIN:
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            la = Path(local_app)
            patterns = (
                f"Programs/Python/Python*/Scripts/{name}.exe",
                f"Microsoft/WinGet/Links/{name}.exe",
                f"Microsoft/WinGet/Packages/**/{name}.exe",
            )
            for pat in patterns:
                for match in sorted(la.glob(pat), reverse=True):
                    if match.is_file():
                        return str(match)
        user_prof = os.environ.get("USERPROFILE", "").strip()
        if user_prof:
            for rel in (
                f".local/bin/{name}.exe",
                f"scoop/shims/{name}.exe",
            ):
                p = Path(user_prof) / rel
                if p.is_file():
                    return str(p)
    return None


async def _default_media_runner(
    argv: list[str], *, timeout: float = 60.0
) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=scrub_child_env(),
        creationflags=_CREATE_NO_WINDOW,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except BaseException:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        raise
    return (
        int(proc.returncode or 0),
        stdout_b.decode("utf-8", errors="replace"),
        stderr_b.decode("utf-8", errors="replace"),
    )


def normalize_video_id_and_url(url_or_id: str) -> tuple[str, str]:
    """Accept an 11-char video ID or validated HTTPS YouTube URL."""
    raw = url_or_id.strip()
    if _VIDEO_ID_RE.fullmatch(raw):
        return raw, f"https://www.youtube.com/watch?v={raw}"
    vid = extract_video_id(raw)
    canonical = (
        f"https://www.youtube.com/shorts/{vid}"
        if "/shorts/" in raw.lower()
        else f"https://www.youtube.com/watch?v={vid}"
    )
    return vid, canonical


def _parse_yt_dlp_entry(raw: dict[str, Any]) -> dict[str, Any] | None:
    vid = str(raw.get("id") or "").strip()
    if not _VIDEO_ID_RE.fullmatch(vid):
        return None
    raw_url = str(raw.get("url") or raw.get("webpage_url") or "").strip()
    duration_raw = raw.get("duration")
    duration: float | None = None
    if isinstance(duration_raw, (int, float)) and not isinstance(duration_raw, bool):
        duration = float(duration_raw)
    is_short = "/shorts/" in raw_url.lower() or (duration is not None and 0 < duration <= 180.0)
    url = (
        raw_url
        if raw_url.startswith("https://")
        else (
            f"https://www.youtube.com/shorts/{vid}"
            if is_short
            else f"https://www.youtube.com/watch?v={vid}"
        )
    )
    return {
        "video_id": vid,
        "title": sanitize_untrusted_text(str(raw.get("title") or "").strip())[:200],
        "channel": sanitize_untrusted_text(
            str(raw.get("channel") or raw.get("uploader") or "").strip()
        )[:120],
        "url": url,
        "is_short": bool(is_short),
        "duration": duration,
    }


def _extract_results_from_initial_data(
    data: dict[str, Any], *, shorts_only: bool, max_results: int
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _visit(node: Any) -> None:
        if len(found) >= max_results:
            return
        if isinstance(node, list):
            for item in node:
                _visit(item)
                if len(found) >= max_results:
                    return
            return
        if not isinstance(node, dict):
            return
        if "shortsLockupViewModel" in node and isinstance(node["shortsLockupViewModel"], dict):
            vm = node["shortsLockupViewModel"]
            on_tap = vm.get("onTap", {})
            reel_ep = (
                on_tap.get("innertubeCommand", {}).get("reelWatchEndpoint", {})
                if isinstance(on_tap, dict)
                else {}
            )
            vid = str(reel_ep.get("videoId") or "").strip()
            if _VIDEO_ID_RE.fullmatch(vid) and vid not in seen:
                seen.add(vid)
                overlay_meta = vm.get("overlayMetadata", {})
                title = (
                    overlay_meta.get("primaryText", {}).get("content", "")
                    if isinstance(overlay_meta, dict)
                    else ""
                )
                found.append(
                    {
                        "video_id": vid,
                        "title": sanitize_untrusted_text(str(title).strip())[:200],
                        "channel": "",
                        "url": f"https://www.youtube.com/shorts/{vid}",
                        "is_short": True,
                        "duration": None,
                    }
                )
                return
        if "reelItemRenderer" in node and isinstance(node["reelItemRenderer"], dict):
            rr = node["reelItemRenderer"]
            vid = str(rr.get("videoId") or "").strip()
            if _VIDEO_ID_RE.fullmatch(vid) and vid not in seen:
                seen.add(vid)
                headline = rr.get("headline", {}).get("simpleText", "")
                found.append(
                    {
                        "video_id": vid,
                        "title": sanitize_untrusted_text(str(headline).strip())[:200],
                        "channel": "",
                        "url": f"https://www.youtube.com/shorts/{vid}",
                        "is_short": True,
                        "duration": None,
                    }
                )
                return
        if not shorts_only and "videoRenderer" in node and isinstance(node["videoRenderer"], dict):
            vr = node["videoRenderer"]
            vid = str(vr.get("videoId") or "").strip()
            if _VIDEO_ID_RE.fullmatch(vid) and vid not in seen:
                seen.add(vid)
                runs = vr.get("title", {}).get("runs", [])
                title = runs[0].get("text", "") if runs and isinstance(runs[0], dict) else ""
                ch_runs = vr.get("ownerText", {}).get("runs", [])
                channel = (
                    ch_runs[0].get("text", "") if ch_runs and isinstance(ch_runs[0], dict) else ""
                )
                dur_text = str(vr.get("lengthText", {}).get("simpleText") or "")
                found.append(
                    {
                        "video_id": vid,
                        "title": sanitize_untrusted_text(str(title).strip())[:200],
                        "channel": sanitize_untrusted_text(str(channel).strip())[:120],
                        "url": f"https://www.youtube.com/watch?v={vid}",
                        "is_short": False,
                        "duration": dur_text or None,
                    }
                )
                return
        for v in node.values():
            if isinstance(v, (dict, list)):
                _visit(v)
                if len(found) >= max_results:
                    return

    _visit(data)
    return found


async def youtube_search(
    query: str,
    *,
    shorts_only: bool = False,
    max_results: int = 5,
    runner: CommandRunner | None = None,
    client: httpx.AsyncClient | None = None,
    timeout: float = 25.0,
) -> list[dict[str, Any]]:
    """Search real YouTube videos/Shorts via `yt-dlp --flat-playlist --dump-json` or `httpx`."""
    cleaned_q = query.strip()
    if not cleaned_q:
        raise TranscriptValidationError("YouTube search query cannot be empty.")
    limit = max(1, min(int(max_results), 15))
    yt_dlp = None if runner is None else "yt-dlp"
    if runner is None:
        yt_dlp = resolve_media_binary("yt-dlp")

    exec_fn = runner or _default_media_runner
    if yt_dlp:
        fetch_n = max(limit * 3, 12) if shorts_only else max(limit, 5)
        search_spec = (
            f"ytsearch{fetch_n}:{cleaned_q} #shorts"
            if shorts_only
            else f"ytsearch{fetch_n}:{cleaned_q}"
        )
        code, stdout_s, stderr_s = await exec_fn(
            [
                yt_dlp,
                "--flat-playlist",
                "--dump-json",
                "--no-warnings",
                "--skip-download",
                search_spec,
            ],
            timeout=timeout,
        )
        if code == 0 and stdout_s.strip():
            results: list[dict[str, Any]] = []
            for line in stdout_s.splitlines():
                line_s = line.strip()
                if not line_s.startswith("{"):
                    continue
                try:
                    raw = json.loads(line_s)
                except ValueError:
                    continue
                if not isinstance(raw, dict):
                    continue
                parsed = _parse_yt_dlp_entry(raw)
                if parsed is None:
                    continue
                if shorts_only and not parsed["is_short"]:
                    continue
                results.append(parsed)
                if len(results) >= limit:
                    break
            if results:
                return results
        else:
            logger.debug(
                "youtube.search_yt_dlp_fallback code=%d err=%s", code, stderr_s[:200]
            )

    # Pure httpx fallback (works even if yt-dlp is absent or returned no Shorts hits)
    search_q = f"{cleaned_q} #shorts" if shorts_only else cleaned_q
    search_url = f"https://www.youtube.com/results?search_query={quote_plus(search_q)}"
    if shorts_only:
        search_url += "&sp=EgIYAQ%253D%253D"
    owns_client = client is None
    http = client or httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/132.0"},
    )
    try:
        resp = await http.get(search_url, timeout=timeout)
        resp.raise_for_status()
        m = _INITIAL_DATA_RE.search(resp.text)
        if not m:
            return []
        try:
            init_data = json.loads(m.group(1))
        except ValueError:
            return []
        return _extract_results_from_initial_data(
            init_data, shorts_only=shorts_only, max_results=limit
        )
    finally:
        if owns_client:
            await http.aclose()


async def _fetch_watch_metadata(
    video_id: str,
    *,
    client: httpx.AsyncClient | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    watch_url = f"https://www.youtube.com/watch?v={video_id}"
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=timeout, follow_redirects=False)
    try:
        resp = await http.get(watch_url, timeout=timeout)
        resp.raise_for_status()
        if len(resp.content) > _MAX_WATCH_HTML_BYTES:
            return {"title": "", "channel": "", "duration": None}
        m = _PLAYER_RESP_RE.search(resp.text)
        if not m:
            return {"title": "", "channel": "", "duration": None}
        player_json = json.loads(m.group(1))
        vd = player_json.get("videoDetails", {}) if isinstance(player_json, dict) else {}
        if not isinstance(vd, dict):
            return {"title": "", "channel": "", "duration": None}
        dur_val: float | None = None
        if vd.get("lengthSeconds"):
            with contextlib.suppress(ValueError, TypeError):
                dur_val = float(vd["lengthSeconds"])
        return {
            "title": sanitize_untrusted_text(str(vd.get("title") or "").strip())[:200],
            "channel": sanitize_untrusted_text(str(vd.get("author") or "").strip())[:120],
            "duration": dur_val,
        }
    except Exception:
        return {"title": "", "channel": "", "duration": None}
    finally:
        if owns_client:
            await http.aclose()


async def _transcribe_wav_groq(
    wav_path: Path,
    *,
    config: SushiConfig,
    client: httpx.AsyncClient | None = None,
    timeout: float = 45.0,
) -> str:
    api_key = config.groq_api_key.strip()
    if not api_key:
        raise RuntimeError("GROQ_API_KEY not configured.")
    raw_bytes = wav_path.read_bytes()
    if not raw_bytes or len(raw_bytes) > _MAX_AUDIO_FILE_BYTES:
        raise RuntimeError("WAV audio empty or exceeds 25 MB Groq Whisper limit.")
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=timeout)
    try:
        resp = await http.post(
            GROQ_STT_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            data={"model": config.groq_stt_model or "whisper-large-v3"},
            files={"file": ("audio.wav", raw_bytes, "audio/wav")},
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
        text = str(payload.get("text") or "").strip()
        if not text:
            raise RuntimeError("Groq Whisper returned empty transcript.")
        return sanitize_untrusted_text(text)
    finally:
        if owns_client:
            await http.aclose()


def _transcribe_wav_local_whisper_sync(wav_path: Path, *, model_name: str = "tiny.en") -> str:
    from faster_whisper import WhisperModel

    from sushi.voice.stt_worker import _patch_pyav_open_compat

    _patch_pyav_open_compat()
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    segments, _info = model.transcribe(str(wav_path), beam_size=1, vad_filter=True)
    text = " ".join(seg.text.strip() for seg in segments if getattr(seg, "text", "").strip())
    if not text.strip():
        raise RuntimeError("local faster-whisper returned empty transcript.")
    return sanitize_untrusted_text(text.strip())


async def youtube_get_transcript(
    url_or_id: str,
    *,
    lang: str = "en",
    config: SushiConfig | None = None,
    client: httpx.AsyncClient | None = None,
    runner: CommandRunner | None = None,
    groq_transcribe_fn: Callable[[Path], Awaitable[str]] | None = None,
    local_whisper_fn: Callable[[Path], str] | None = None,
    max_audio_seconds: float = DEFAULT_MAX_AUDIO_SECONDS,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """3-tier transcript pipeline: timedtext XML -> yt-dlp+ffmpeg -> Groq/faster-whisper."""
    video_id, canonical_url = normalize_video_id_and_url(url_or_id)
    meta = await _fetch_watch_metadata(video_id, client=client, timeout=min(timeout, 15.0))
    errors: list[str] = []

    # Tier 1: Fast timedtext XML captions
    try:
        captions = await fetch_youtube_transcript(
            canonical_url, lang=lang, client=client, timeout=min(timeout, 15.0)
        )
        if captions.strip():
            return {
                "video_id": video_id,
                "title": meta["title"],
                "channel": meta["channel"],
                "url": canonical_url,
                "duration": meta["duration"],
                "transcript_source": "timedtext_xml",
                "transcript_text": captions.strip()[:12_000],
            }
        errors.append("tier1_timedtext: empty captions")
    except Exception as exc:
        errors.append(f"tier1_timedtext: {redact_secrets(str(exc), config=config)[:160]}")

    # Tier 2: Audio download (yt-dlp + ffmpeg 16kHz mono WAV capped at max_audio_seconds)
    yt_dlp = "yt-dlp" if runner is not None else resolve_media_binary("yt-dlp")
    ffmpeg = "ffmpeg" if runner is not None else resolve_media_binary("ffmpeg")
    if not yt_dlp or not ffmpeg:
        errors.append(
            f"tier2_audio: missing binaries (yt-dlp={bool(yt_dlp)}, ffmpeg={bool(ffmpeg)})"
        )
        raise TranscriptExtractionError(
            f"Could not extract transcript for {video_id}: {'; '.join(errors)}"
        )

    exec_fn = runner or _default_media_runner
    cap_s = max(5, min(int(max_audio_seconds), 600))
    with tempfile.TemporaryDirectory(prefix="sushi_yt_") as tmp_dir_s:
        tmp_dir = Path(tmp_dir_s)
        # Fetch metadata via yt-dlp if watch page metadata was empty
        if not meta["title"]:
            with contextlib.suppress(Exception):
                m_code, m_out, _m_err = await exec_fn(
                    [yt_dlp, "--dump-json", "--skip-download", "--no-warnings", canonical_url],
                    timeout=min(timeout, 25.0),
                )
                if m_code == 0 and m_out.strip():
                    first_json = json.loads(m_out.splitlines()[0])
                    parsed_meta = _parse_yt_dlp_entry(first_json)
                    if parsed_meta:
                        meta["title"] = parsed_meta["title"]
                        meta["channel"] = parsed_meta["channel"]
                        meta["duration"] = parsed_meta["duration"]

        raw_tpl = str(tmp_dir / "audio.%(ext)s")
        dl_code, _dl_out, dl_err = await exec_fn(
            [
                yt_dlp,
                "-f",
                "bestaudio/best",
                "--no-playlist",
                "--no-warnings",
                "--max-filesize",
                "25M",
                "-o",
                raw_tpl,
                canonical_url,
            ],
            timeout=timeout,
        )
        if dl_code != 0:
            errors.append(
                f"tier2_yt_dlp: exit={dl_code} {redact_secrets(dl_err, config=config)[:160]}"
            )
            raise TranscriptExtractionError(
                f"Could not download audio for {video_id}: {'; '.join(errors)}"
            )

        downloaded = [p for p in tmp_dir.iterdir() if p.is_file() and p.name.startswith("audio.")]
        if not downloaded:
            errors.append("tier2_yt_dlp: no audio file written")
            raise TranscriptExtractionError(
                f"No audio file produced for {video_id}: {'; '.join(errors)}"
            )

        wav_path = tmp_dir / "audio_16k.wav"
        ff_code, _ff_out, ff_err = await exec_fn(
            [
                ffmpeg,
                "-y",
                "-i",
                str(downloaded[0]),
                "-t",
                str(cap_s),
                "-ar",
                "16000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(wav_path),
            ],
            timeout=min(timeout, 45.0),
        )
        if ff_code != 0 or not wav_path.is_file():
            errors.append(
                f"tier2_ffmpeg: exit={ff_code} {redact_secrets(ff_err, config=config)[:160]}"
            )
            raise TranscriptExtractionError(
                f"Audio conversion failed for {video_id}: {'; '.join(errors)}"
            )

        # Tier 2a: Groq Whisper (whisper-large-v3)
        if groq_transcribe_fn is not None or (config is not None and config.groq_api_key.strip()):
            try:
                if groq_transcribe_fn is not None:
                    text = await groq_transcribe_fn(wav_path)
                else:
                    assert config is not None
                    text = await _transcribe_wav_groq(
                        wav_path, config=config, client=client, timeout=timeout
                    )
                if text.strip():
                    return {
                        "video_id": video_id,
                        "title": meta["title"],
                        "channel": meta["channel"],
                        "url": canonical_url,
                        "duration": meta["duration"],
                        "transcript_source": "groq_whisper",
                        "transcript_text": sanitize_untrusted_text(text.strip())[:12_000],
                    }
            except Exception as exc:
                errors.append(
                    f"tier2a_groq_whisper: {redact_secrets(str(exc), config=config)[:160]}"
                )

        # Tier 2b: Local faster-whisper fallback
        try:
            model_name = config.stt_model if config is not None and config.stt_model else "tiny.en"
            if local_whisper_fn is not None:
                local_text = local_whisper_fn(wav_path)
            else:
                local_text = await asyncio.to_thread(
                    _transcribe_wav_local_whisper_sync, wav_path, model_name=model_name
                )
            if local_text.strip():
                return {
                    "video_id": video_id,
                    "title": meta["title"],
                    "channel": meta["channel"],
                    "url": canonical_url,
                    "duration": meta["duration"],
                    "transcript_source": "faster_whisper",
                    "transcript_text": sanitize_untrusted_text(local_text.strip())[:12_000],
                }
        except Exception as exc:
            errors.append(
                f"tier2b_faster_whisper: {redact_secrets(str(exc), config=config)[:160]}"
            )

    raise TranscriptExtractionError(
        f"All grounded transcript tiers failed for {video_id}: {'; '.join(errors)}"
    )
