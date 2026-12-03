"""Zero-bloat, SSRF-safe YouTube transcript fetcher for `fabric-youtube-transcript`."""

from __future__ import annotations

import html
import ipaddress
import json
import re
import xml.etree.ElementTree as ET
from urllib.parse import parse_qs, urlparse

import httpx

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_PLAYER_RESP_RE = re.compile(
    r"ytInitialPlayerResponse\s*=\s*(\{.+?\})\s*;\s*(?:var\s|</script>)",
    re.DOTALL,
)
_ALLOWED_YOUTUBE_HOSTS = frozenset(
    {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}
)


class TranscriptValidationError(ValueError):
    """Raised when a URL fails strict YouTube HTTPS / SSRF validation."""


def extract_video_id(url: str) -> str:
    """Validate an HTTPS YouTube URL (blocking SSRF/private hosts) and return the 11-char ID."""
    raw = url.strip()
    parsed = urlparse(raw)
    if parsed.scheme.lower() != "https":
        raise TranscriptValidationError("Only https:// YouTube URLs are permitted.")
    host = (parsed.hostname or "").lower()
    if not host or host not in _ALLOWED_YOUTUBE_HOSTS:
        raise TranscriptValidationError(f"Host '{host}' is not an allowed YouTube domain.")
    try:
        ipaddress.ip_address(host)
        raise TranscriptValidationError("Raw IP literals are forbidden.")
    except ValueError:
        pass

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
    """Fetch and parse YouTube timedtext XML captions using stdlib XML + `httpx`."""
    video_id = extract_video_id(url)
    watch_url = f"https://www.youtube.com/watch?v={video_id}"
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=timeout, follow_redirects=False)
    try:
        resp = await http.get(watch_url, timeout=timeout)
        resp.raise_for_status()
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

        parsed_cap = urlparse(chosen_url)
        if parsed_cap.scheme.lower() != "https" or (parsed_cap.hostname or "").lower() not in {
            "www.youtube.com",
            "youtube.com",
            "video.google.com",
        }:
            raise TranscriptValidationError("Caption track URL failed origin validation.")

        cap_resp = await http.get(chosen_url, timeout=timeout)
        cap_resp.raise_for_status()
        root = ET.fromstring(cap_resp.text)
        parts = [
            " ".join(html.unescape(elem.text or "").split())
            for elem in root.findall(".//text")
            if elem.text and elem.text.strip()
        ]
        return " ".join(p for p in parts if p)
    finally:
        if owns_client:
            await http.aclose()
