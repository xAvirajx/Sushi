"""Red-First adversarial security tests for Phase 4 Slice 1 (ADR 008)."""

from __future__ import annotations

import ast
import asyncio
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from sushi.core.config import SushiConfig, load_config
from sushi.core.memory import MemoryStore
from sushi.core.router import ChatMessage, LLMRouter, RouterExhaustedError, TaskProfile
from sushi.server.app import create_app


def _make_memory(tmp_path: Path, *, secrets: tuple[str, ...] = ()) -> MemoryStore:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "SOUL.md").write_text("# SOUL\nSushi", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER\nOwner", encoding="utf-8")
    if secrets:
        return MemoryStore(data_dir=data_dir, config_dir=cfg_dir, secrets=secrets)
    return MemoryStore(data_dir=data_dir, config_dir=cfg_dir)


# ---------------------------------------------------------------------------
# 1. Central Secret Scrubber, Logging Filter, Router, Alerts, Server & Memory
# ---------------------------------------------------------------------------


def test_redact_secrets_scrubs_tokens_urls_and_preserves_short_prose() -> None:
    """redact_secrets scrubs secrets (>=8 chars), ntfy URLs, Bearer, query params, prefixes."""
    from sushi.core.redaction import redact_secrets

    cfg = SushiConfig(
        app_secret="my-super-pin-999",
        gemini_api_key="AIzaSyTestSecretKey12345",
        groq_api_key="gsk_testGroqSecret123456",
        openrouter_api_key="sk-or-v1-abc1234567890",
        nvidia_nim_api_key="nvapi-xyz9876543210",
        ntfy_server="https://ntfy.sh",
        ntfy_topic="sushi_private_alerts_42",
    )

    sample = (
        "pin=my-super-pin-999 "
        "url=https://generativelanguage.googleapis.com/v1"
        "?key=AIzaSyTestSecretKey12345&token=tok987654 "
        "auth='Authorization: Bearer bearerSecretValue99' "
        "groq=gsk_otherSecret9988 or=sk-or-v1-other9988 nv=nvapi-other9988 "
        "ntfy=https://ntfy.sh/sushi_private_alerts_42 "
        "query=https://example.com/cb?secret=hidden1234&api_key=ak999999 "
        "prose: ok key token secret test pin"
    )
    redacted = redact_secrets(sample, config=cfg)

    for leaked in (
        "my-super-pin-999",
        "AIzaSyTestSecretKey12345",
        "gsk_testGroqSecret123456",
        "sk-or-v1-abc1234567890",
        "nvapi-xyz9876543210",
        "gsk_otherSecret9988",
        "sk-or-v1-other9988",
        "nvapi-other9988",
        "bearerSecretValue99",
        "tok987654",
        "hidden1234",
        "ak999999",
        "sushi_private_alerts_42",
    ):
        assert leaked not in redacted, f"Secret leaked after redaction: {leaked}"

    assert "https://ntfy.sh/[REDACTED]" in redacted
    # Short words in normal prose must NOT be corrupted even if extra_secrets has short strings
    prose = "The key point is a secret token test ok."
    assert redact_secrets(prose, extra_secrets=("ok", "key", "secret")) == prose


def test_secret_redaction_filter_scrubs_logs_and_exceptions(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """SecretRedactionFilter scrubs logger msgs, args, and formatted exception tracebacks."""
    from sushi.core.redaction import SecretRedactionFilter, install_root_redaction_filter

    cfg = SushiConfig(app_secret="secret-log-pin-777", groq_api_key="gsk_logSecretKey12345")
    flt = install_root_redaction_filter(cfg)
    assert isinstance(flt, SecretRedactionFilter)

    child_logger = logging.getLogger("sushi.test.redaction")
    with caplog.at_level(logging.INFO):
        child_logger.warning(
            "Failed with key=%s and %s", "gsk_logSecretKey12345", "secret-log-pin-777"
        )
        try:
            raise RuntimeError("boom Authorization: Bearer secret-log-pin-777")
        except RuntimeError:
            child_logger.exception("caught failure")

    assert "gsk_logSecretKey12345" not in caplog.text
    assert "secret-log-pin-777" not in caplog.text
    assert "[REDACTED]" in caplog.text


async def test_router_urgent_alerts_and_memory_scrub_secrets(tmp_path: Path) -> None:
    """LLMRouter, send_urgent_alert, and MemoryStore never persist or emit raw secrets."""
    from sushi.channels.urgent_alerts import AlertDeliveryError, send_urgent_alert

    cfg = SushiConfig(
        gemini_api_key="AIzaSyRouterLeakTest999",
        groq_api_key="gsk_routerLeakTest9999",
        ntfy_server="https://ntfy.sh",
        ntfy_topic="secret_ntfy_topic_88",
    )

    # 1. RouterExhaustedError scrubs echoed secrets/query keys
    async def failing_llm(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            text=(
                "Rejected key=AIzaSyRouterLeakTest999 "
                "Bearer gsk_routerLeakTest9999 url=https://x.test?key=inlineQueryKey99"
            ),
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(failing_llm))
    router = LLMRouter(cfg, client=client)
    try:
        with pytest.raises(RouterExhaustedError) as exc_info:
            await router.complete(
                [ChatMessage(role="user", content="hi")], profile=TaskProfile.FAST
            )
        err_str = str(exc_info.value)
        assert "AIzaSyRouterLeakTest999" not in err_str
        assert "gsk_routerLeakTest9999" not in err_str
        assert "inlineQueryKey99" not in err_str
    finally:
        await router.aclose()

    # 2. Urgent alert failure scrubs ntfy topic URL and tokens
    async def failing_ntfy(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="Upstream failed for https://ntfy.sh/secret_ntfy_topic_88")

    ntfy_client = httpx.AsyncClient(transport=httpx.MockTransport(failing_ntfy))
    try:
        with pytest.raises(AlertDeliveryError) as alert_exc:
            await send_urgent_alert(
                cfg,
                title="Test",
                message="Alert",
                client=ntfy_client,
            )
        assert "secret_ntfy_topic_88" not in str(alert_exc.value)
    finally:
        await ntfy_client.aclose()

    # 3. MemoryStore scrubs secrets before SQLite/FTS5/audit/verification inserts
    mem = _make_memory(tmp_path, secrets=("memSecretXYZ9988",))
    try:
        stored = mem.add_message(
            "s1",
            "user",
            (
                "Use credential memSecretXYZ9988 or gsk_memLeakKey12345 "
                "or https://ntfy.sh/secret_ntfy_topic_88"
            ),
        )
        assert "memSecretXYZ9988" not in stored.content
        assert "gsk_memLeakKey12345" not in stored.content
        assert "secret_ntfy_topic_88" not in stored.content
        assert mem.recall("memSecretXYZ9988") == []
        assert mem.recall("gsk_memLeakKey12345") == []

        mem.log_audit(
            "test_event",
            "tester",
            {"detail": "Bearer memSecretXYZ9988 key=AIzaSyAuditLeak12345"},
        )
        audit_row = mem._conn.execute(
            "SELECT payload_json FROM audit_log ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert audit_row is not None
        assert "memSecretXYZ9988" not in str(audit_row["payload_json"])
        assert "AIzaSyAuditLeak12345" not in str(audit_row["payload_json"])

        vrun = mem.record_verification_run(
            task_id="t1",
            session_id="s1",
            safety_tier="green",
            attempts_used=1,
            status="failed",
            discrepancies=("leaked nvapi-verifyLeak12345",),
        )
        assert "nvapi-verifyLeak12345" not in vrun.discrepancies[0]

        # Pending approvals & knowledge notes + FTS5 must also scrub secrets
        note = mem.add_knowledge_note(
            topic="API Note AIzaSyNoteLeak999999",
            content="Token gsk_noteLeakKey12345 and memSecretXYZ9988",
            evidence_ref="https://ntfy.sh/secret_ntfy_topic_88",
        )
        assert "AIzaSyNoteLeak999999" not in note.topic
        assert "gsk_noteLeakKey12345" not in note.content
        assert "memSecretXYZ9988" not in note.content
        assert "secret_ntfy_topic_88" not in note.evidence_ref
        note_row = mem._conn.execute(
            "SELECT topic, content, evidence_ref FROM knowledge_notes WHERE id = ?",
            (note.note_id,),
        ).fetchone()
        assert note_row is not None
        assert "gsk_noteLeakKey12345" not in str(note_row["content"])

        rec = mem.create_pending_approval(
            session_id="s1",
            tier="red",
            action="run_shell",
            summary="curl Bearer memSecretXYZ9988",
            details={
                "args": {
                    "command": "curl -H 'Authorization: Bearer bearerApproval999' https://ntfy.sh/secret_ntfy_topic_88"
                }
            },
            ttl_seconds=30,
        )
        assert "memSecretXYZ9988" not in rec.summary
        assert "bearerApproval999" not in str(rec.details)
        assert "secret_ntfy_topic_88" not in str(rec.details)
    finally:
        mem.close()


def test_secret_redaction_filter_split_args_post_install_handlers_and_stack_info(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """SecretRedactionFilter scrubs pre-formatted msg+args, stack_info, and late handlers."""
    from sushi.core.redaction import install_root_redaction_filter

    cfg = SushiConfig(app_secret="late-handler-secret-1", ntfy_topic="late_ntfy_topic_77")
    flt = install_root_redaction_filter(cfg)

    # Logger attached AFTER install_root_redaction_filter with split Bearer prefix/token in msg+args
    nonprop_logger = logging.getLogger("sushi.test.late.nonprop")
    nonprop_logger.propagate = False
    captured: list[str] = []

    class _ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(self.format(record))

    late_handler = _ListHandler()
    nonprop_logger.addHandler(late_handler)
    nonprop_logger.addFilter(flt)
    try:
        nonprop_logger.warning(
            "Header=%s%s", "Authorization: Bearer ", "ephemeralTok987654321", stack_info=True
        )
        nonprop_logger.warning("URL %s/%s", "https://ntfy.sh", "late_ntfy_topic_77")
    finally:
        nonprop_logger.removeHandler(late_handler)
        nonprop_logger.removeFilter(flt)
        nonprop_logger.propagate = True

    joined = "\n".join(captured)
    assert "ephemeralTok987654321" not in joined
    assert "late_ntfy_topic_77" not in joined

    # stack_info containing secrets on root logger must also be scrubbed
    record = logging.LogRecord(
        name="sushi.test.stack",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="boom %s",
        args=("plain",),
        exc_info=None,
        sinfo="File x, in foo\n  token='Authorization: Bearer stackLeakToken999'",
    )
    flt.filter(record)
    assert "stackLeakToken999" not in str(record.stack_info)

    # uvicorn.access AccessFormatter unpacks the 5-tuple record.args; filter must preserve it
    from uvicorn.logging import AccessFormatter

    access_rec = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1:60800", "GET", "/ws?secret=uvicornSecret999", "1.1", 403),
        exc_info=None,
    )
    assert flt.filter(access_rec) is True
    formatted_access = AccessFormatter(use_colors=False).format(access_rec)
    assert "uvicornSecret999" not in formatted_access
    assert "403" in formatted_access


async def test_verification_pipeline_alerts_and_ws_scrub_secrets(tmp_path: Path) -> None:
    """VerificationPipeline redacts exception discrepancies in ntfy alerts and WS broadcasts."""
    from sushi.channels.urgent_alerts import AlertSent
    from sushi.verification.models import SafetyTier, VerificationSpec
    from sushi.verification.pipeline import VerificationPipeline

    cfg = SushiConfig(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        gemini_api_key="AIzaSyPipeSecretLeak99",
        ntfy_topic="pipe_ntfy_secret_55",
    )
    mem = _make_memory(tmp_path, secrets=("AIzaSyPipeSecretLeak99",))
    sent_alerts: list[str] = []
    ws_events: list[dict[str, Any]] = []

    async def fake_alert(_cfg: SushiConfig, *, title: str, message: str, **_kw: Any) -> AlertSent:
        sent_alerts.append(f"{title}: {message}")
        return AlertSent(topic="redacted", status_code=200)

    router = LLMRouter(
        cfg,
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: httpx.Response(500))),
    )
    pipeline = VerificationPipeline(
        config=cfg,
        memory=mem,
        router=router,
        alert_fn=fake_alert,
        on_verification_failed=lambda payload: ws_events.append(payload),
    )

    async def failing_action(_attempt: int, _fb: Any) -> Any:
        raise RuntimeError(
            "Upstream rejected AIzaSyPipeSecretLeak99 on https://ntfy.sh/pipe_ntfy_secret_55"
        )

    try:
        res = await pipeline.run(
            VerificationSpec(
                task_id="task-leak",
                session_id="s1",
                goal="Test leak",
                safety_tier=SafetyTier.RED,
                max_attempts=1,
            ),
            failing_action,
        )
        assert res.ok is False
        assert sent_alerts and ws_events
        assert "AIzaSyPipeSecretLeak99" not in sent_alerts[0]
        assert "pipe_ntfy_secret_55" not in sent_alerts[0]
        assert "AIzaSyPipeSecretLeak99" not in json.dumps(ws_events[0])
        assert "pipe_ntfy_secret_55" not in json.dumps(ws_events[0])
    finally:
        await router.aclose()
        mem.close()


def test_wispr_handy_subprocess_uses_scrubbed_child_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """WisprBridge Handy subprocess runs with scrub_child_env() so secrets do not leak."""
    from sushi.body.fast_path import FastPathRouter
    from sushi.body.safety import SafetyGate
    from sushi.voice import wispr_bridge as wb_mod

    monkeypatch.setenv("SUSHI_APP_SECRET", "handy-env-leak-secret")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyHandyEnvLeak9999")
    captured_envs: list[dict[str, str] | None] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        _ = cmd
        captured_envs.append(kwargs.get("env"))
        return SimpleNamespace(returncode=0, stdout="what time is it", stderr="")

    monkeypatch.setattr(wb_mod.subprocess, "run", fake_run)
    mem = _make_memory(tmp_path)
    try:
        cfg = SushiConfig(
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            voice_backend="handy",
            handy_path="handy.exe",
        )
        bridge = wb_mod.WisprBridge(
            config=cfg,
            fast_path=FastPathRouter(safety_gate=SafetyGate(mem)),
        )
        res = asyncio.run(bridge.capture_and_route())
        assert res.backend == "handy"
        assert len(captured_envs) == 1
        child_env = captured_envs[0]
        assert isinstance(child_env, dict)
        assert "SUSHI_APP_SECRET" not in child_env
        assert "GEMINI_API_KEY" not in child_env
    finally:
        mem.close()


def test_app_http_and_ws_errors_scrub_groq_stt_and_llm_secrets(tmp_path: Path) -> None:
    """HTTP /api/voice Groq STT errors and WS /ws errors scrub secrets."""
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir()
    (cfg_dir / "SOUL.md").write_text("# SOUL", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="app-secret-pin-4455",
        gemini_api_key="AIzaSyServerTestKey8888",
        groq_api_key="gsk_serverSttKey888888",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir, secrets=(cfg.app_secret,))

    async def bad_llm(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="Bad key AIzaSyServerTestKey8888")

    async def bad_stt(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            text=(
                "Invalid API key gsk_serverSttKey888888 in "
                "Authorization: Bearer gsk_serverSttKey888888"
            ),
        )

    llm_http = httpx.AsyncClient(transport=httpx.MockTransport(bad_llm))
    stt_http = httpx.AsyncClient(transport=httpx.MockTransport(bad_stt))
    router = LLMRouter(cfg, client=llm_http)
    app = create_app(cfg, memory=mem, router=router, stt_client=stt_http)

    try:
        with TestClient(app) as client:
            login_res = client.post("/api/auth/login", json={"secret": cfg.app_secret})
            assert login_res.status_code == 200
            r_voice = client.post(
                "/api/voice",
                files={"file": ("clip.webm", b"opus", "audio/webm")},
            )
            assert r_voice.status_code == 502
            assert "gsk_serverSttKey888888" not in r_voice.text

            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
                ws.send_json({"type": "user_message", "session_id": "s1", "text": "hello"})
                while True:
                    ev = ws.receive_json()
                    if ev.get("type") not in {"turn_stage", "thinking_delta"}:
                        break
                assert ev["type"] == "error"
                assert "AIzaSyServerTestKey8888" not in json.dumps(ev)
                assert "gsk_serverSttKey888888" not in json.dumps(ev)
    finally:
        mem.close()


# ---------------------------------------------------------------------------
# 2. Canonical Windows Path-Jail (path_jail.py, os_primitives, safety, safety_guard)
# ---------------------------------------------------------------------------


def test_canonical_path_jail_rejects_traversal_ads_devices_unc_junctions_and_8_3(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """create/delete_workspace_item, safety.py, and safety_guard.py enforce canonical path-jail."""
    from sushi.body.os_primitives import (
        OSPrimitiveError,
        create_workspace_item,
        delete_workspace_item,
    )
    from sushi.body.path_jail import is_protected_relative_path
    from sushi.body.safety import ExecutionRequest, SafetyError, SafetyGate, SafetyTier
    from sushi.bridge.models import DelegationMode, DelegationRequest
    from sushi.bridge.safety_guard import (
        GitState,
        classify_delegation_tier,
        validate_workspace_paths,
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")

    # Direct protected relative checks including 8.3 short-name protected aliases
    for protected_alias in (
        "skills/custom.py",
        "config/SOUL.md",
        "data/sushi.db",
        ".git/config",
        ".ssh/id_rsa",
        ".env",
        ".env.local",
        "SKILLS~1/custom.py",
        "CONFIG~1/SOUL.md",
        "DATA~1/USER.md",
        "LESSONS~1.MD",
        "LESSON~1.MD",
        "SOUL~1.MD",
        "USER~1.MD",
        "ENV~1",
        "GIT~1/HEAD",
        "SSH~1/id_rsa",
        "SUSHI~1.DB",
        "notes/../config/app.yaml",
    ):
        assert is_protected_relative_path(protected_alias) is True, (
            f"Missed protected alias: {protected_alias}"
        )

    # create_workspace_item & delete_workspace_item reject all malicious path variants
    from sushi.bridge.models import BridgeSafetyError

    bad_hygiene_inputs = (
        "../outside.txt",
        r"..\outside.txt",
        r"\\server\share\evil.txt",
        "//server/share/evil.txt",
        r"\\?\C:\Windows\win.ini",
        r"\??\C:\Windows\win.ini",
        "note.txt:stream",
        ".env:$DATA",
        "note.",
        "note ",
        "CON",
        "NUL",
        "COM1",
        "LPT1",
        "CON.txt",
        "SKILLS~1/x.py",
        "LESSONS~1.MD",
        "ENV~1",
        "DATA~1/notes.txt",
    )
    for bad in bad_hygiene_inputs:
        with pytest.raises(OSPrimitiveError):
            create_workspace_item(bad, kind="file", workspace_dir=workspace)
        with pytest.raises(OSPrimitiveError):
            delete_workspace_item(bad, workspace_dir=workspace)
        with pytest.raises(BridgeSafetyError):
            validate_workspace_paths(workspace, (bad,))

    clean_git = GitState(is_git_repo=True, porcelain="", dirty_paths=())
    for protected_in_ws in (".env", "skills/x.py", "config/SOUL.md", "data/sushi.db"):
        with pytest.raises(OSPrimitiveError):
            create_workspace_item(protected_in_ws, kind="file", workspace_dir=workspace)
        with pytest.raises(OSPrimitiveError):
            delete_workspace_item(protected_in_ws, workspace_dir=workspace)
        assert (
            classify_delegation_tier(
                DelegationRequest(
                    prompt="Edit",
                    workspace_root=workspace,
                    mode=DelegationMode.ACCEPT_EDITS,
                    target_paths=(Path(protected_in_ws),),
                ),
                git_state=clean_git,
            )
            == SafetyTier.RED
        )

    # Also test folder="skills" / folder="SKILLS~1" in create_workspace_item
    for bad_folder in ("skills", "config", "data", ".git", ".ssh", "SKILLS~1", "CONFIG~1"):
        with pytest.raises(OSPrimitiveError):
            create_workspace_item(
                "evil.txt", kind="file", workspace_dir=workspace, folder=bad_folder
            )

    # SafetyGate blocks 8.3 & protected paths before mutating
    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        for tool in ("delete_file", "create_workspace_item", "create_new_file"):
            for target in ("SKILLS~1/custom.py", "LESSONS~1.MD", ".env:$DATA", "config./x.yaml"):
                with pytest.raises(SafetyError) as s_exc:
                    asyncio.run(
                        gate.gate_and_execute(
                            ExecutionRequest(tool, 0, {"path": target}),
                            lambda: "never",
                            ttl_seconds=0.2,
                        )
                    )
                assert s_exc.value.error_code == "PROTECTED_PATH_BLOCKED"
    finally:
        mem.close()

    # Symlink / NTFS junction in create_workspace_item & delete_workspace_item
    junc = workspace / "junc_dir"
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(outside), str(junc))
    else:
        os.symlink(outside, junc)
    try:
        with pytest.raises(OSPrimitiveError):
            create_workspace_item(
                "evil.txt", kind="file", workspace_dir=workspace, folder="junc_dir"
            )
        with pytest.raises(OSPrimitiveError):
            delete_workspace_item("junc_dir/keep.txt", workspace_dir=workspace)
        assert not (outside / "evil.txt").exists()
        assert (outside / "keep.txt").is_file()
    finally:
        if sys.platform == "win32":
            os.rmdir(junc)
        else:
            junc.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# 3. Child-Env Scrubbing & Static AST shell=False Audit
# ---------------------------------------------------------------------------


def test_scrub_child_env_and_subprocess_wiring(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """os_primitives, browser_harness, cua_mcp, and antigravity scrub SUSHI_* and loader vars."""
    import sushi.body.os_primitives as osp_mod
    from sushi.body.browser_harness import BrowserHarness
    from sushi.body.cua_mcp import _StdioMcpSession
    from sushi.body.safety import SafetyGate
    from sushi.core.redaction import scrub_child_env

    monkeypatch.setenv("SUSHI_APP_SECRET", "leak-app-secret-123")
    monkeypatch.setenv("SUSHI_RELAY_SECRET", "leak-relay-secret-123")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyLeakEnvKey12345")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_leakEnvKey123456")
    monkeypatch.setenv("PYTHONPATH", "/evil/py")
    monkeypatch.setenv("NODE_OPTIONS", "--require=/evil.js")
    monkeypatch.setenv("LD_PRELOAD", "/evil.so")

    scrubbed = scrub_child_env()
    for banned_var in (
        "SUSHI_APP_SECRET",
        "SUSHI_RELAY_SECRET",
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "PYTHONPATH",
        "NODE_OPTIONS",
        "LD_PRELOAD",
    ):
        assert banned_var not in scrubbed

    # 1. os_primitives.run_shell_command & launch_allowlisted_app pass scrubbed env
    captured_envs: list[dict[str, str]] = []
    monkeypatch.setattr(osp_mod, "_IS_WIN", True)
    monkeypatch.setattr(
        osp_mod,
        "resolve_safe_executable",
        lambda exe, **_kw: f"C:\\Windows\\System32\\{exe}",
    )

    def fake_run(_argv: list[str], **kwargs: Any) -> Any:
        captured_envs.append(dict(kwargs.get("env") or {}))
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    osp_mod.run_shell_command("powershell", "echo ok", workspace_dir=tmp_path)

    def fake_popen(_argv: list[str], **kwargs: Any) -> Any:
        captured_envs.append(dict(kwargs.get("env") or {}))
        return SimpleNamespace(pid=1234)

    osp_mod.launch_allowlisted_app(
        "notepad", popen_fn=fake_popen, which_fn=lambda n: f"C:\\Windows\\{n}"
    )

    # 2. BrowserHarness._launch_bounded_headless passes scrubbed env
    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        cfg = SushiConfig(data_dir=tmp_path / "data", config_dir=tmp_path / "config")

        class _HeadlessProc:
            pid = 4321

            def poll(self) -> int | None:
                return None

        def headless_popen(_cmd: list[str], **kwargs: Any) -> Any:
            captured_envs.append(dict(kwargs.get("env") or {}))
            return _HeadlessProc()

        async def ok_cdp(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"webSocketDebuggerUrl": "ws://127.0.0.1:9222/dev"})

        harness = BrowserHarness(
            config=cfg,
            safety_gate=gate,
            allow_bounded_headless=True,
            http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(ok_cdp)),
            rss_fn=lambda _pid: 100.0,
            kill_fn=lambda _pid: True,
            which_fn=lambda _n: "C:\\Program Files\\Edge\\msedge.exe",
            popen_fn=headless_popen,
        )
        asyncio.run(harness._launch_bounded_headless())
        asyncio.run(harness.close())
    finally:
        mem.close()

    # 3. _StdioMcpSession passes scrubbed env to StdioServerParameters
    mcp_session = _StdioMcpSession("windows-mcp")
    assert mcp_session._params.env is not None
    captured_envs.append(dict(mcp_session._params.env))

    assert len(captured_envs) == 4
    for env_dict in captured_envs:
        for banned_var in (
            "SUSHI_APP_SECRET",
            "SUSHI_RELAY_SECRET",
            "GEMINI_API_KEY",
            "GROQ_API_KEY",
            "PYTHONPATH",
            "NODE_OPTIONS",
            "LD_PRELOAD",
        ):
            assert banned_var not in env_dict


def test_static_ast_scan_enforces_shell_false_everywhere() -> None:
    """AST scan proves zero shell=True, create_subprocess_shell, or os.system in src/ & scripts/."""
    repo_root = Path(__file__).resolve().parent.parent
    violations: list[str] = []
    for folder in (repo_root / "src", repo_root / "scripts"):
        for py_file in folder.rglob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    for kw in node.keywords:
                        if kw.arg == "shell" and not (
                            isinstance(kw.value, ast.Constant) and kw.value.value is False
                        ):
                            violations.append(f"{py_file}:{node.lineno}: non-False shell=")
                    func = node.func
                    attr = func.attr if isinstance(func, ast.Attribute) else None
                    name = func.id if isinstance(func, ast.Name) else None
                    if attr == "create_subprocess_shell" or name == "create_subprocess_shell":
                        violations.append(f"{py_file}:{node.lineno}: create_subprocess_shell")
                    if (
                        isinstance(func, ast.Attribute)
                        and isinstance(func.value, ast.Name)
                        and func.value.id == "os"
                        and func.attr in {"system", "popen"}
                    ):
                        violations.append(f"{py_file}:{node.lineno}: os.{func.attr}")
    assert violations == [], f"Shell execution violations found: {violations}"


# ---------------------------------------------------------------------------
# 4. ASGI Security Headers, CSWSH, POST CSRF & BYO Linux Split Bundle
# ---------------------------------------------------------------------------


def test_http_security_headers_cswsh_and_post_csrf(tmp_path: Path) -> None:
    """ASGI security headers, cookie+empty-Origin /ws reject, and POST Origin/Referer CSRF."""
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir()
    (cfg_dir / "SOUL.md").write_text("# SOUL", encoding="utf-8")
    (cfg_dir / "USER.md.template").write_text("# USER", encoding="utf-8")

    cfg = SushiConfig(
        app_secret="sec-headers-pin-123",
        data_dir=data_dir,
        config_dir=cfg_dir,
    )
    mem = MemoryStore(data_dir=data_dir, config_dir=cfg_dir)
    app = create_app(cfg, memory=mem)

    try:
        with TestClient(app) as client:
            # 1. Security headers on HTML & /api/*
            idx = client.get("/")
            assert idx.status_code == 200
            assert idx.headers.get("x-content-type-options") == "nosniff"
            assert idx.headers.get("x-frame-options") == "DENY"
            assert idx.headers.get("referrer-policy") == "no-referrer"
            csp = idx.headers.get("content-security-policy", "")
            assert "default-src 'self'" in csp
            assert "object-src 'none'" in csp
            assert "frame-ancestors 'none'" in csp
            assert "'unsafe-inline'" not in csp

            hlth = client.get("/api/health")
            assert hlth.status_code == 200
            assert hlth.headers.get("cache-control") == "no-store"
            assert hlth.headers.get("x-content-type-options") == "nosniff"

            # 2. First-frame auth without cookie works with empty Origin
            with client.websocket_connect("/ws") as ws_cli:
                ws_cli.send_json({"type": "auth", "secret": cfg.app_secret})
                ws_cli.send_json({"type": "ping"})
                assert ws_cli.receive_json() == {"type": "pong"}

            # 3. Login sets cookie; POST /api/* rejects mismatched Origin/Referer
            login_ok = client.post("/api/auth/login", json={"secret": cfg.app_secret})
            assert login_ok.status_code == 200

            for bad_headers in (
                {"Origin": "https://evil.example"},
                {"Origin": "null"},
                {"Referer": "https://evil.example/attack.html"},
            ):
                r_bad = client.post(
                    "/api/chat",
                    json={"session_id": "s1", "text": "hi"},
                    headers=bad_headers,
                )
                assert r_bad.status_code == 403
                assert r_bad.headers.get("cache-control") == "no-store"

            r_logout_bad = client.post(
                "/api/auth/logout",
                headers={"Origin": "https://evil.example"},
            )
            assert r_logout_bad.status_code == 403

            # Same-origin POST succeeds
            r_ok_logout = client.post(
                "/api/auth/logout",
                headers={"Origin": "http://testserver"},
            )
            assert r_ok_logout.status_code == 200

            # Re-login to test cookie-auth WS without Origin MUST be rejected
            from starlette.websockets import WebSocketDisconnect

            relogin = client.post("/api/auth/login", json={"secret": cfg.app_secret})
            assert relogin.status_code == 200
            with pytest.raises(WebSocketDisconnect) as ws_exc, client.websocket_connect("/ws"):
                pass
            assert ws_exc.value.code == 4403

            # Cookie-auth WS WITH matching Origin succeeds
            with client.websocket_connect(
                "/ws", headers={"Origin": "http://testserver"}
            ) as ws_browser:
                ws_browser.send_json({"type": "ping"})
                assert ws_browser.receive_json() == {"type": "pong"}

            # Cross-scheme http Origin against https request MUST be rejected on HTTP POST and WS
            cross_scheme_post = client.post(
                "/api/auth/logout",
                headers={"Origin": "http://testserver", "X-Forwarded-Proto": "https"},
            )
            assert cross_scheme_post.status_code == 403
            with (
                pytest.raises(WebSocketDisconnect) as scheme_exc,
                client.websocket_connect(
                    "/ws",
                    headers={"Origin": "http://testserver", "X-Forwarded-Proto": "https"},
                ),
            ):
                pass
            assert scheme_exc.value.code == 4403

            # Spoofing CF-Connecting-IP on loopback in LOCAL mode cannot bypass 5-attempt lockout
            client.post("/api/auth/logout", headers={"Origin": "http://testserver"})
            for attempt in range(5):
                r_bad_login = client.post(
                    "/api/auth/login",
                    json={"secret": "wrong-pin"},
                    headers={
                        "Origin": "http://testserver",
                        "CF-Connecting-IP": f"198.51.100.{attempt}",
                    },
                )
                assert r_bad_login.status_code in (401, 429)
            r_locked = client.post(
                "/api/auth/login",
                json={"secret": "wrong-pin"},
                headers={
                    "Origin": "http://testserver",
                    "CF-Connecting-IP": "198.51.100.250",
                },
            )
            assert r_locked.status_code == 429
    finally:
        mem.close()

    # Spoofing CF-Connecting-IP on loopback in SPLIT mode cannot bypass 5-attempt lockout either
    from sushi.core.config import SushiMode

    split_cfg = SushiConfig(
        mode=SushiMode.SPLIT,
        app_secret="split-pin-998877",
        data_dir=tmp_path / "split_data",
        config_dir=cfg_dir,
    )
    split_mem = MemoryStore(data_dir=split_cfg.data_dir, config_dir=cfg_dir)
    split_app = create_app(split_cfg, memory=split_mem)
    try:
        with TestClient(split_app) as split_client:
            for attempt in range(5):
                r_split = split_client.post(
                    "/api/auth/login",
                    json={"secret": "wrong-pin"},
                    headers={
                        "Origin": "http://testserver",
                        "CF-Connecting-IP": f"203.0.113.{attempt}",
                    },
                )
                assert r_split.status_code in (401, 429)
            r_split_locked = split_client.post(
                "/api/auth/login",
                json={"secret": "wrong-pin"},
                headers={
                    "Origin": "http://testserver",
                    "CF-Connecting-IP": "203.0.113.250",
                },
            )
            assert r_split_locked.status_code == 429
    finally:
        split_mem.close()


def test_verify_app_secret_fixed_length_digest_and_browser_harness_trust_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """verify_app_secret compares fixed 32-byte digests; BrowserHarness sets trust_env=False."""
    from sushi.body.browser_harness import _default_http_client_factory
    from sushi.server import auth as auth_mod

    seen_lens: list[tuple[int, int]] = []
    real_compare = auth_mod.hmac.compare_digest

    def _spy_compare(a: bytes | str, b: bytes | str) -> bool:
        seen_lens.append((len(a), len(b)))
        return real_compare(a, b)

    monkeypatch.setattr(auth_mod.hmac, "compare_digest", _spy_compare)
    assert auth_mod.verify_app_secret("x", "very-long-configured-secret") is False
    assert seen_lens == [(32, 32)]

    http_client = _default_http_client_factory()
    try:
        assert http_client._trust_env is False
    finally:
        asyncio.run(http_client.aclose())


def test_byo_linux_split_bundle_and_phase4_security_regressions(tmp_path: Path) -> None:
    """Verify deploy/byo-linux unit/README plus SafetyGate TTL, api_key mode & soft denial."""
    from sushi.body.safety import ApprovalTimeoutError, ExecutionRequest, SafetyGate
    from sushi.bridge.antigravity import AgyCliBackend
    from sushi.bridge.models import BridgeAuthError, DelegationRequest

    repo_root = Path(__file__).resolve().parent.parent
    service_file = repo_root / "deploy" / "byo-linux" / "sushi.service"
    readme_file = repo_root / "deploy" / "byo-linux" / "README.md"
    assert service_file.is_file()
    assert readme_file.is_file()

    service_txt = service_file.read_text(encoding="utf-8")
    assert "MemoryHigh=1024M" in service_txt
    assert "MemoryMax=1536M" in service_txt
    assert "Restart=on-failure" in service_txt
    assert "127.0.0.1" in service_txt
    assert "8090" in service_txt
    assert "EnvironmentFile=" in service_txt

    readme_txt = readme_file.read_text(encoding="utf-8")
    assert "SUSHI_MODE=split" in readme_txt
    assert "Tailscale" in readme_txt and "Cloudflare" in readme_txt

    # SafetyGate fail-closed timeout regression
    mem = _make_memory(tmp_path)
    try:
        gate = SafetyGate(mem)
        with pytest.raises(ApprovalTimeoutError):
            asyncio.run(
                gate.gate_and_execute(
                    ExecutionRequest("delete_file", 0, {"path": "temp.txt"}),
                    lambda: "never",
                    ttl_seconds=0.02,
                )
            )
    finally:
        mem.close()

    # SUSHI_AGY_AUTH_MODE=api_key fail-closed & BRIDGE_SOFT_DENIAL regression
    bad_cfg = load_config(
        env_file=tmp_path / "missing.env",
        environ={"SUSHI_AGY_AUTH_MODE": "api_key", "GEMINI_API_KEY": ""},
    )
    backend_no_key = AgyCliBackend(bad_cfg, which_fn=lambda _n: "/usr/bin/agy")
    with pytest.raises(BridgeAuthError):
        asyncio.run(
            backend_no_key.execute(
                DelegationRequest(prompt="Plan", workspace_root=tmp_path),
                resolved_root=tmp_path.resolve(),
                timeout_s=5.0,
            )
        )

    ok_cfg = SushiConfig(gemini_api_key="AIzaSyBridgeRegress999")

    class _Proc:
        returncode = 0
        pid = 555

        async def communicate(self) -> tuple[bytes, bytes]:
            return (b"Permission denied: requires interactive approval", b"")

    async def soft_deny_exec(*_a: Any, **_kw: Any) -> _Proc:
        return _Proc()

    backend_ok = AgyCliBackend(
        ok_cfg,
        which_fn=lambda _n: "/usr/bin/agy",
        subprocess_exec=soft_deny_exec,
        rss_fn=lambda _pid: 100.0,
    )
    res = asyncio.run(
        backend_ok.execute(
            DelegationRequest(prompt="Plan", workspace_root=tmp_path),
            resolved_root=tmp_path.resolve(),
            timeout_s=5.0,
        )
    )
    assert res.ok is False
    assert res.error_code == "BRIDGE_SOFT_DENIAL"


def test_redact_secrets_scrubs_api_headers_bedrock_generic_sk_and_pem() -> None:
    """F-11: redact_secrets scrubs x-goog-api-key, x-api-key, Basic auth, ABSK, sk-, and PEM."""
    from sushi.core.redaction import redact_secrets

    pem_hdr = "-----BEGIN " + "PRIVATE KEY-----"
    pem_ftr = "-----END " + "PRIVATE KEY-----"
    sample = (
        'x-goog-api-key: googHdrSecret9988 '
        '"x-api-key": "anthropicHdrKey9988" '
        "Authorization: Basic dXNlcjpwYXNzd29yZA== "
        '"Authorization": "Bearer jsonBearerTok12345" '
        "bedrock=ABSKQmVkcm9ja1NlY3JldFRva2VuMTIzNDU= "
        "openai=sk-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789 "
        f"{pem_hdr}\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSj\n{pem_ftr}"
    )
    redacted = redact_secrets(sample)
    for secret in (
        "googHdrSecret9988",
        "anthropicHdrKey9988",
        "dXNlcjpwYXNzd29yZA==",
        "jsonBearerTok12345",
        "ABSKQmVkcm9ja1NlY3JldFRva2VuMTIzNDU=",
        "sk-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789",
        "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSj",
        "BEGIN PRIVATE KEY",
    ):
        assert secret not in redacted, f"Missed secret redaction for: {secret}"

