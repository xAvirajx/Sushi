"""TDD tests for Phase 7 item #10: Local file ask & search (LocalFileIndex)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sushi.body.safety import SafetyGate
from sushi.core.config import SushiConfig
from sushi.core.local_file_index import (
    FileAskResult,
    FileSearchHit,
    LocalFileIndex,
    LocalFileIndexError,
)
from sushi.core.memory import MemoryStore
from sushi.inbox.service import InboxService
from sushi.inbox.transports import DraftRef, SendRef


def _make_index(tmp_path: Path, **kwargs: Any) -> LocalFileIndex:
    db_path = tmp_path / "data" / "sushi.db"
    return LocalFileIndex(db_path=db_path, **kwargs)


def _make_fake_transport() -> Any:
    transport = AsyncMock()
    transport.is_configured = True
    transport.create_draft = AsyncMock(
        return_value=DraftRef(draft_id="draft-123", provider="mock_imap")
    )
    transport.send_email = AsyncMock(
        return_value=SendRef(message_id="msg-999", provider="mock_imap")
    )
    transport.aclose = AsyncMock()
    return transport


def _make_minimal_pdf(path: Path, title: str = "Quarterly Report") -> None:
    """Write a minimal valid single-page PDF file without external dependencies."""
    content = (
        "%PDF-1.4\n"
        "1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        "2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        "3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >> endobj\n"
        f"4 0 obj << /Title ({title}) >> endobj\n"
        "trailer << /Root 1 0 R /Info 4 0 R >>\n"
        "%%EOF\n"
    )
    path.write_bytes(content.encode("latin-1"))


def test_add_allowed_root_requires_consent(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    idx = _make_index(tmp_path)
    try:
        with pytest.raises(LocalFileIndexError) as exc_info:
            idx.add_allowed_root(docs, label="My Docs")
        assert exc_info.value.code == "CONSENT_REQUIRED"
        assert idx.list_allowed_roots() == []

        root = idx.add_allowed_root(docs, label="My Docs", consent_granted=True)
        assert root.label == "My Docs"
        assert root.consent_granted is True
        assert len(idx.list_allowed_roots()) == 1
    finally:
        idx.close()


def test_add_allowed_root_rejects_archive_and_system_dirs(tmp_path: Path) -> None:
    idx = _make_index(tmp_path)
    try:
        forbidden_paths = [
            Path(r"D:\sushi-v1-archive"),
            Path(r"D:\sushi-v1-archive\notes"),
            Path(r"C:\Windows\System32"),
            tmp_path / ".ssh",
            tmp_path / ".gnupg",
            tmp_path / ".aws",
        ]
        for target in forbidden_paths:
            if not target.is_absolute() or str(target).startswith(str(tmp_path)):
                target.mkdir(parents=True, exist_ok=True)
            with pytest.raises(LocalFileIndexError):
                idx.add_allowed_root(target, consent_granted=True)
        assert idx.list_allowed_roots() == []
    finally:
        idx.close()


def test_remove_allowed_root_purges_index_and_fts(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "plan.md").write_text("Alpha launch roadmap milestones", encoding="utf-8")

    idx = _make_index(tmp_path)
    try:
        root = idx.add_allowed_root(docs, label="Docs", consent_granted=True)
        stats = idx.index_all()
        assert stats.files_indexed == 1
        assert len(idx.search("roadmap")) == 1

        removed = idx.remove_allowed_root(root.root_id)
        assert removed is True
        assert idx.list_allowed_roots() == []
        assert idx.search("roadmap") == []
        assert idx.remove_allowed_root(root.root_id) is False
    finally:
        idx.close()


def test_hard_blocks_env_and_secret_files(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "notes.md").write_text("Public architecture overview for Sushi.", encoding="utf-8")
    blocked_files = {
        ".env": "OPENAI_API_KEY=sk-1234567890abcdefghijklmnop",
        ".env.local": "SECRET_TOKEN=supersecretvalue12345",
        ".env.production": "DATABASE_URL=postgres://user:pass@localhost/db",
        "private.pem": ("-----BEGIN " + "PRIVATE KEY-----\nabc\n-----END " + "PRIVATE KEY-----"),
        "server.key": "secret-key-material",
        "cert.pfx": "pfx-data",
        "client.p12": "p12-data",
        "id_rsa": "ssh-private-key",
        "id_rsa.pub": "ssh-public-key",
        "credentials.json": '{"installed": {"client_secret": "abc"}}',
        "token.json": '{"refresh_token": "xyz"}',
        "secrets.yaml": "api_key: supersecret",
        "secrets.json": '{"password": "pw"}',
        "vault.kdbx": "keepass-db",
    }
    for name, body in blocked_files.items():
        (docs / name).write_text(body, encoding="utf-8")

    # Also block nested .ssh / .git directories
    ssh_dir = docs / ".ssh"
    ssh_dir.mkdir()
    (ssh_dir / "config").write_text("Host example", encoding="utf-8")

    idx = _make_index(tmp_path)
    try:
        idx.add_allowed_root(docs, label="Docs", consent_granted=True)
        stats = idx.index_all()
        assert stats.files_indexed == 1
        assert stats.files_skipped_blocked >= len(blocked_files)

        assert idx.search("architecture")[0].filename == "notes.md"
        for probe in ("supersecretvalue12345", "refresh_token", "ssh-private-key", "keepass"):
            assert idx.search(probe) == []
    finally:
        idx.close()


def test_redacts_secrets_in_indexed_snippets(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    fake_openai = "sk-1234567890abcdefghijklmnop"
    fake_gh = "ghp_1234567890abcdef1234567890abcdef"
    (docs / "runbook.txt").write_text(
        f"Deployment runbook for Acme. Bearer {fake_openai}\n"
        f"GitHub token: {fake_gh}\n"
        "password=my_secret_pass_99\n"
        "Regular note: restart gateway after config update.",
        encoding="utf-8",
    )

    idx = _make_index(tmp_path)
    try:
        idx.add_allowed_root(docs, label="Docs", consent_granted=True)
        idx.index_all()

        hits = idx.search("gateway")
        assert len(hits) == 1
        assert fake_openai not in hits[0].snippet
        assert fake_gh not in hits[0].snippet
        assert "my_secret_pass_99" not in hits[0].snippet
        assert idx.search(fake_openai) == []
        assert idx.search("my_secret_pass_99") == []
    finally:
        idx.close()


def test_symlink_escape_is_blocked(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    secret_target = outside / "outside_secret.txt"
    secret_target.write_text("TOPSECRET_OUTSIDE_TOKEN_7788", encoding="utf-8")
    (allowed / "safe.txt").write_text("Safe indexed note.", encoding="utf-8")

    link_path = allowed / "escape_link.txt"
    try:
        os.symlink(secret_target, link_path)
    except OSError:
        pytest.skip("OS does not permit creating symlinks in this environment")

    idx = _make_index(tmp_path)
    try:
        idx.add_allowed_root(allowed, label="Allowed", consent_granted=True)
        stats = idx.index_all()
        assert stats.files_indexed == 1
        assert stats.files_skipped_symlinks >= 1
        assert idx.search("TOPSECRET_OUTSIDE_TOKEN_7788") == []

        transport = _make_fake_transport()
        config = SushiConfig(inbox_enabled=True)
        memory = MemoryStore(data_dir=tmp_path / "mem_data", config_dir=tmp_path / "mem_cfg")
        inbox = InboxService(
            config=config,
            memory=memory,
            safety_gate=SafetyGate(memory),
            transport=transport,
        )
        try:
            with pytest.raises(LocalFileIndexError) as exc_info:
                idx.draft_handoff(
                    inbox,
                    file_paths=[link_path],
                    to="user@example.com",
                    subject="Escape",
                    body="Should fail",
                )
            assert exc_info.value.code in {"SYMLINK_ESCAPE", "PATH_OUTSIDE_ALLOWLIST"}
            transport.create_draft.assert_not_awaited()
            transport.send_email.assert_not_awaited()
        finally:
            memory.close()
    finally:
        idx.close()


def test_incremental_indexing_skips_unchanged_and_prunes_deleted(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    f1 = docs / "alpha.txt"
    f2 = docs / "beta.md"
    f1.write_text("Alpha budget forecast 2026", encoding="utf-8")
    f2.write_text("Beta hiring checklist", encoding="utf-8")

    idx = _make_index(tmp_path)
    try:
        idx.add_allowed_root(docs, label="Docs", consent_granted=True)

        first = idx.index_all()
        assert first.files_indexed == 2
        assert first.files_skipped_unchanged == 0

        second = idx.index_all()
        assert second.files_indexed == 0
        assert second.files_skipped_unchanged == 2

        # Modify f1 and delete f2
        f1.write_text("Alpha budget forecast revised 2027", encoding="utf-8")
        f2.unlink()

        third = idx.index_all()
        assert third.files_indexed == 1
        assert third.files_skipped_unchanged == 0
        assert third.files_pruned == 1
        assert len(idx.search("2027")) == 1
        assert idx.search("hiring") == []
    finally:
        idx.close()


def test_supported_extensions_and_pdf_metadata(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.txt").write_text("alpha_txt_marker", encoding="utf-8")
    (docs / "b.md").write_text("beta_md_marker", encoding="utf-8")
    (docs / "c.csv").write_text("col1,col2\ngamma_csv_marker,42\n", encoding="utf-8")
    (docs / "d.json").write_text('{"key": "delta_json_marker"}', encoding="utf-8")
    (docs / "e.log").write_text("INFO epsilon_log_marker ok", encoding="utf-8")
    (docs / "f.py").write_text("def zeta_py_marker(): return 1\n", encoding="utf-8")
    (docs / "g.yaml").write_text("name: eta_yaml_marker\n", encoding="utf-8")
    (docs / "h.yml").write_text("name: theta_yml_marker\n", encoding="utf-8")
    (docs / "i.toml").write_text('title = "iota_toml_marker"\n', encoding="utf-8")
    (docs / "ignored.exe").write_bytes(b"MZ\x00\x00")
    _make_minimal_pdf(docs / "quarterly_invoice.pdf", title="Acme Invoice 2026")

    idx = _make_index(tmp_path)
    try:
        idx.add_allowed_root(docs, label="Docs", consent_granted=True)
        stats = idx.index_all()
        assert stats.files_indexed == 10  # 9 text + 1 pdf, ignored.exe skipped

        for marker in (
            "alpha_txt_marker",
            "beta_md_marker",
            "gamma_csv_marker",
            "delta_json_marker",
            "epsilon_log_marker",
            "zeta_py_marker",
            "eta_yaml_marker",
            "theta_yml_marker",
            "iota_toml_marker",
        ):
            hits = idx.search(marker)
            assert len(hits) == 1, f"Expected hit for {marker}"
            assert isinstance(hits[0], FileSearchHit)

        pdf_hits = idx.search("quarterly_invoice")
        assert len(pdf_hits) == 1
        assert pdf_hits[0].filename == "quarterly_invoice.pdf"
        assert pdf_hits[0].size_bytes > 0
    finally:
        idx.close()


def test_ask_returns_grounded_citations_and_no_hallucinations(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "roadmap.md").write_text(
        "Project Phoenix target launch date is October 15 with three milestones.",
        encoding="utf-8",
    )
    (docs / "recipe.txt").write_text(
        "Pancake batter needs flour, milk, and eggs.", encoding="utf-8"
    )

    idx = _make_index(tmp_path)
    try:
        idx.add_allowed_root(docs, label="Work", consent_granted=True)
        idx.index_all()

        found = idx.ask("When is the Project Phoenix launch date?")
        assert isinstance(found, FileAskResult)
        assert found.grounded is True
        assert len(found.citations) >= 1
        assert found.citations[0].filename == "roadmap.md"
        assert found.citations[0].root_label == "Work"

        missing = idx.ask("What is the secret Mars colony budget?")
        assert missing.grounded is False
        assert missing.citations == ()
        assert missing.hits == ()
    finally:
        idx.close()


@pytest.mark.asyncio
async def test_async_wrappers_and_draft_only_handoff(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    report = docs / "summary.md"
    report.write_text("Annual revenue rose by 18 percent.", encoding="utf-8")
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("Not allowed", encoding="utf-8")
    env_file = docs / ".env"
    env_file.write_text("API_KEY=sk-1234567890abcdefghijklmnop", encoding="utf-8")

    config = SushiConfig(inbox_enabled=True)
    memory = MemoryStore(data_dir=tmp_path / "mem_data", config_dir=tmp_path / "mem_cfg")
    transport = _make_fake_transport()
    inbox = InboxService(
        config=config,
        memory=memory,
        safety_gate=SafetyGate(memory),
        transport=transport,
    )
    idx = _make_index(tmp_path, config=config)
    try:
        idx.add_allowed_root(docs, label="Reports", consent_granted=True)
        stats = await idx.async_index_all()
        assert stats.files_indexed == 1

        hits = await idx.async_search("revenue")
        assert len(hits) == 1

        ask_res = await idx.async_ask("How much did revenue rise?")
        assert ask_res.grounded is True
        assert ask_res.citations[0].filename == "summary.md"

        # Valid handoff creates DRAFT ONLY — never calls send_email
        draft_res = await idx.async_draft_handoff(
            inbox,
            file_paths=[report],
            to="finance@example.com",
            subject="Revenue summary",
            body="Please review the attached summary.",
        )
        assert draft_res.draft_id == "draft-123"
        assert draft_res.sent is False
        assert len(draft_res.attached_files) == 1
        transport.create_draft.assert_awaited_once()
        transport.send_email.assert_not_awaited()

        # Outside file rejected
        with pytest.raises(LocalFileIndexError):
            await idx.async_draft_handoff(
                inbox,
                file_paths=[outside_file],
                to="finance@example.com",
                subject="Bad",
                body="Outside file",
            )

        # .env file rejected even though inside allowlisted root
        with pytest.raises(LocalFileIndexError):
            await idx.async_draft_handoff(
                inbox,
                file_paths=[env_file],
                to="finance@example.com",
                subject="Bad",
                body="Env file",
            )

        # Only the first valid call created a draft; zero sends ever happened
        assert transport.create_draft.await_count == 1
        assert transport.send_email.await_count == 0
    finally:
        idx.close()
        memory.close()
