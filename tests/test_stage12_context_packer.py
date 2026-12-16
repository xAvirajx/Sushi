"""Stage 12 Objective 1 tests: RepoDigestPacker, WebDigestExtractor, ResearchStateManager."""

from __future__ import annotations

import tracemalloc
from pathlib import Path

import httpx
import pytest

from sushi.core.context_packer import (
    RepoDigestPacker,
    ResearchStateManager,
    WebDigestExtractor,
)


def test_repo_digest_packer_excludes_secrets_binaries_and_respects_bounds(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text(
        "def hello() -> str:\n    return 'world'\n", encoding="utf-8"
    )
    (tmp_path / "README.md").write_text("# Demo Repo\n\nSimple test.\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET_KEY=super_secret_12345\n", encoding="utf-8")
    (tmp_path / ".env.example").write_text("SECRET_KEY=changeme\n", encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "main.cpython-312.pyc").write_bytes(b"\x00\x01\x02\x03")
    (tmp_path / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
    (tmp_path / "huge.txt").write_text("x" * 20_000, encoding="utf-8")

    packer = RepoDigestPacker(max_file_bytes=4096, max_total_chars=8000, max_files=20)
    digest = packer.pack(tmp_path)

    assert "src/main.py" in digest.tree
    assert "README.md" in digest.tree
    assert ".env" not in digest.tree
    assert "super_secret_12345" not in digest.content
    assert "__pycache__" not in digest.tree
    assert "logo.png" not in digest.content
    assert "huge.txt" in digest.tree
    assert "[truncated" in digest.content or digest.truncated
    assert digest.estimated_tokens > 0
    prompt_block = digest.to_prompt_block()
    assert "## Repository Tree" in prompt_block
    assert "## File Contents" in prompt_block


def test_repo_digest_packer_stays_under_15mb_ram(tmp_path: Path) -> None:
    for idx in range(25):
        (tmp_path / f"mod_{idx}.py").write_text(
            f"# module {idx}\n" + ("val = 123\n" * 200),
            encoding="utf-8",
        )

    tracemalloc.start()
    try:
        packer = RepoDigestPacker(max_total_chars=24_000)
        digest = packer.pack(tmp_path)
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert digest.file_count > 0
    assert peak_bytes < 15 * 1024 * 1024


@pytest.mark.asyncio
async def test_web_digest_extractor_adaptive_selectors_and_fallback() -> None:
    html_article = """
    <html>
      <head><title>Sushi Adaptive Test</title><style>.x{color:red}</style></head>
      <body>
        <nav>Home | About | Login</nav>
        <main>
          <article>
            <h1>Main Heading</h1>
            <p>First important paragraph with details.</p>
            <pre><code>print("hello")</code></pre>
          </article>
        </main>
        <footer>Copyright 2026</footer>
        <script>console.log("ignore me");</script>
      </body>
    </html>
    """
    html_class_fallback = """
    <html>
      <head><title>Fallback Class Page</title></head>
      <body>
        <div class="sidebar">Sidebar noise</div>
        <div class="markdown-body">
          <h2>Doc Section</h2>
          <p>Extracted from markdown-body fallback.</p>
        </div>
      </body>
    </html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if "article" in str(request.url):
            return httpx.Response(200, text=html_article, headers={"content-type": "text/html"})
        return httpx.Response(200, text=html_class_fallback, headers={"content-type": "text/html"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        extractor = WebDigestExtractor(client=client, allow_private_hosts=True)
        res1 = await extractor.extract("https://example.com/article")
        res2 = await extractor.extract("https://example.com/docs")

    assert res1.title == "Sushi Adaptive Test"
    assert res1.selector_used == "article"
    assert "Main Heading" in res1.text
    assert "First important paragraph" in res1.text
    assert "ignore me" not in res1.text
    assert "Home | About | Login" not in res1.text

    assert res2.title == "Fallback Class Page"
    assert res2.selector_used == ".markdown-body"
    assert "Extracted from markdown-body fallback." in res2.text
    assert "Sidebar noise" not in res2.text


@pytest.mark.asyncio
async def test_web_digest_extractor_rejects_ssrf_private_hosts() -> None:
    extractor = WebDigestExtractor()
    with pytest.raises(ValueError, match="private|loopback|disallowed|host"):
        await extractor.extract("http://127.0.0.1:8090/secret")
    with pytest.raises(ValueError, match="scheme"):
        await extractor.extract("file:///etc/passwd")


def test_research_state_manager_numbered_folders_and_resume_context(tmp_path: Path) -> None:
    mgr = ResearchStateManager(tmp_path / "task_alpha")
    steps = mgr.init_task(
        "Evaluate Free Overflow APIs",
        steps=["Scope & Constraints", "Benchmark Endpoints", "Final Recommendation"],
    )

    assert [s.folder_name for s in steps] == [
        "01_scope_constraints",
        "02_benchmark_endpoints",
        "03_final_recommendation",
    ]
    assert (tmp_path / "task_alpha" / "01_scope_constraints" / "README.md").is_file()

    nxt = mgr.next_pending_step()
    assert nxt is not None
    assert nxt.step_number == 1

    mgr.write_step(1, "Budget must stay ₹0. No card required.", status="completed")
    mgr.write_step(2, "Testing Groq and OpenRouter :free.", status="in_progress")

    listed = mgr.list_steps()
    assert listed[0].status == "completed"
    assert listed[1].status == "in_progress"
    assert listed[2].status == "pending"

    resume = mgr.pack_resume_context(max_chars=4000)
    assert "01_scope_constraints" in resume
    assert "Budget must stay" in resume
    assert "02_benchmark_endpoints" in resume
