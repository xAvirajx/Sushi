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
                ev = ws.receive_json()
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
            relogin = client.post("/api/auth/login", json={"secret": cfg.app_secret})
            assert relogin.status_code == 200
            with pytest.raises(Exception), client.websocket_connect("/ws"):  # noqa: B017
                pass

            # Cookie-auth WS WITH matching Origin succeeds
            with client.websocket_connect(
                "/ws", headers={"Origin": "http://testserver"}
            ) as ws_browser:
                ws_browser.send_json({"type": "ping"})
                assert ws_browser.receive_json() == {"type": "pong"}
    finally:
        mem.close()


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
    assert "MemoryMax=500M" in service_txt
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
