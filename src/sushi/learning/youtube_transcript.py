"""Zero-bloat, SSRF-safe YouTube transcript fetcher for `fabric-youtube-transcript`."""

from __future__ import annotations

import html
import ipaddress
import json
import re
import xml.etree.ElementTree as ET
from urllib.parse import parse_qs, urlparse

import httpx

from sushi.verification.evidence import sanitize_untrusted_text, wrap_untrusted_block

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
