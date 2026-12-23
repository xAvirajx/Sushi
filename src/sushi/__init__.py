"""Project Sushi CLI entrypoint and package root."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse

    from sushi.core.config import SushiConfig

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _run_server(
    cfg: SushiConfig,
    *,
    host: str,
    port: int,
    open_app: bool = False,
    open_byok: bool = False,
    isolated: bool = False,
) -> int:
    """Launch the FastAPI/Uvicorn PWA backend."""
    import importlib
    import socket
    import sys
    import threading
    import time

    import uvicorn

    from sushi.presence.deck_launcher import DeckLauncher

    server_mod = importlib.import_module("sushi.server.app")
    launcher = (
        DeckLauncher(force_isolated=isolated)
        if (open_app or isolated or (cfg.tray_enabled and sys.platform == "win32"))
        else None
    )
    app = server_mod.create_app(cfg, deck_launcher=launcher)
    server = uvicorn.Server(
        uvicorn.Config(app, host=host, port=port, log_level=cfg.log_level.lower())
    )
    app.state.uvicorn_server = server

    if open_app and launcher is not None:
        connect_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
        suffix = "?byok=1" if open_byok else ""
        target_url = f"http://{connect_host}:{port}/{suffix}"

        def _open_when_ready() -> None:
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                try:
                    with socket.create_connection((connect_host, port), timeout=0.25):
                        launcher.launch_or_focus(target_url)
                        return
                except OSError:
                    time.sleep(0.15)

        threading.Thread(
            target=_open_when_ready, name="sushi-open-app", daemon=True
        ).start()

    server.run()
    return 0


def _build_parser() -> argparse.ArgumentParser:
    """Build the `sushi` CLI argument parser."""
    import argparse

    from sushi.core.config import DEFAULT_HOST, DEFAULT_PORT

    parser = argparse.ArgumentParser(
        prog="sushi",
        description="Project Sushi — forever-free portable personal AI agent.",
    )
    subparsers = parser.add_subparsers(dest="command")

    for cmd_name, help_txt in (
        ("start", "Start the local FastAPI + Installable PWA server on 127.0.0.1:8090."),
        ("serve", "Alias for `start` used by the native Windows launcher."),
    ):
        start_parser = subparsers.add_parser(cmd_name, help=help_txt)
        start_parser.add_argument(
            "--host",
            default=None,
            help=f"Bind address (default: {DEFAULT_HOST}; loopback-only unless --allow-lan).",
        )
        start_parser.add_argument(
            "--port",
            type=int,
            default=None,
            help=f"Bind port (default: {DEFAULT_PORT}).",
        )
        start_parser.add_argument(
            "--env-file",
            default=".env",
            help="Path to .env configuration file (default: .env).",
        )
        start_parser.add_argument(
            "--allow-lan",
            action="store_true",
            help="Explicitly allow binding to a non-loopback interface.",
        )
        tray_group = start_parser.add_mutually_exclusive_group()
        tray_group.add_argument(
            "--with-tray",
            dest="tray_override",
            action="store_true",
            default=None,
            help="Enable the native Windows system tray & floating status pill.",
        )
        tray_group.add_argument(
            "--no-tray",
            dest="tray_override",
            action="store_false",
            help="Disable the native Windows system tray & floating status pill.",
        )
        tray_group.add_argument(
            "--headless",
            dest="tray_override",
            action="store_false",
            help="Run headlessly without spawning the floating pill, tray icon, or native modals.",
        )
        browser_group = start_parser.add_mutually_exclusive_group()
        browser_group.add_argument(
            "--open-app",
            action="store_true",
            help="Automatically open the standalone chromeless Workbench window on startup.",
        )
        browser_group.add_argument(
            "--no-browser",
            action="store_true",
            help="Run server and native tray/pill without opening a browser window.",
        )
        start_parser.add_argument(
            "--open-byok",
            action="store_true",
            help="Open the workbench directly to the BYOK API key setup modal on startup.",
        )
        start_parser.add_argument(
            "--isolated",
            action="store_true",
            help="Force isolated Path B Deck profile + Win32 Job Object regardless of free RAM.",
        )
        start_parser.add_argument(
            "--exclude-app",
            dest="exclude_app",
            action="append",
            default=[],
            help=(
                "Process name or window title pattern to mask in Rust screen captures "
                "(repeatable)."
            ),
        )

    status_parser = subparsers.add_parser(
        "status",
        help="Validate configuration and print active mode and RAM bounds.",
    )
    status_parser.add_argument(
        "--env-file",
        default=".env",
        help="Path to .env configuration file (default: .env).",
    )

    watchdog_parser = subparsers.add_parser(
        "watchdog",
        help="Run the outer <25 MiB process-tree watchdog supervising `sushi start`.",
    )
    watchdog_parser.add_argument(
        "--env-file",
        default=".env",
        help="Path to .env configuration file (default: .env).",
    )
    watchdog_parser.add_argument(
        "--poll-interval",
        type=float,
        default=5.0,
        help="RSS polling interval in seconds (default: 5.0).",
    )

    mic_parser = subparsers.add_parser(
        "mic-test",
        help="List active input mic, stream live RMS/peak levels, and test double-clap wake.",
    )
    mic_parser.add_argument(
        "--duration",
        type=float,
        default=15.0,
        help="Diagnostic capture duration in seconds (default: 15.0).",
    )
    mic_parser.add_argument(
        "--device",
        default=None,
        help="Optional sounddevice input device index or substring.",
    )
    mic_parser.add_argument(
        "--peak-min",
        type=float,
        default=None,
        help="Override double-clap peak threshold (default: 0.08).",
    )
    mic_parser.add_argument(
        "--rms-ratio",
        type=float,
        default=None,
        help="Override double-clap peak/noise-floor SNR ratio (default: 5.0).",
    )
    mic_parser.add_argument(
        "--env-file",
        default=".env",
        help="Path to .env configuration file (default: .env).",
    )

    batch_parser = subparsers.add_parser(
        "batch",
        help="Run a bounded headless Antigravity batch (defaults to 1-target dry-run).",
    )
    batch_parser.add_argument(
        "--manifest",
        required=True,
        help="Path to the JSON batch manifest file.",
    )
    batch_parser.add_argument(
        "--confirm-batch",
        action="store_true",
        help="Execute all manifest targets sequentially after inspecting 1-target dry-run.",
    )
    batch_parser.add_argument(
        "--env-file",
        default=".env",
        help="Path to .env configuration file (default: .env).",
    )

    night_parser = subparsers.add_parser(
        "night-watch",
        help="Keep Windows Session 1 awake during an overnight job and lock cleanly on exit.",
    )
    night_parser.add_argument(
        "--duration",
        type=float,
        default=0.0,
        help="Seconds to stay awake under Night Watch guard (default: 0.0).",
    )
    night_parser.add_argument(
        "--job-name",
        default="Night Watch",
        help="Job label included in completion summary notifications.",
    )
    night_parser.add_argument(
        "--dim-display",
        action="store_true",
        help="Send a monitor power-off signal while keeping Session 1 awake.",
    )
    night_parser.add_argument(
        "--no-lock",
        action="store_true",
        help="Skip locking workstation on exit (for unattended/CI testing).",
    )
    night_parser.add_argument(
        "--summary",
        default="",
        help="Optional completion summary string to push on exit.",
    )
    night_parser.add_argument(
        "--env-file",
        default=".env",
        help="Path to .env configuration file (default: .env).",
    )

    mcp_parser = subparsers.add_parser(
        "mcp",
        help="Run the Stage 18 `sushi mcp` Desktop Control MCP server (stdio or Streamable HTTP).",
    )
    mcp_parser.add_argument(
        "--transport",
        choices=("stdio", "http"),
        default="stdio",
        help="MCP transport mode (default: stdio).",
    )
    mcp_parser.add_argument(
        "--host",
        default=None,
        help="HTTP bind host (default: 127.0.0.1; loopback-only unless --allow-non-loopback).",
    )
    mcp_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="HTTP bind port (default: 8766).",
    )
    mcp_parser.add_argument(
        "--allow-non-loopback",
        action="store_true",
        help="Explicitly allow binding HTTP transport to a non-loopback address (with warning).",
    )
    mcp_parser.add_argument(
        "--allow-drive",
        action="store_true",
        default=None,
        help=(
            "Allow external MCP clients to request DRIVE mode "
            "(default: SUSHI_MCP_ALLOW_DRIVE=false)."
        ),
    )
    mcp_parser.add_argument(
        "--headless",
        action="store_true",
        help="Force headless Guide HUD (useful for CI/non-desktop tests).",
    )
    mcp_parser.add_argument(
        "--env-file",
        default=".env",
        help="Path to .env configuration file (default: .env).",
    )

    mcp_os_parser = subparsers.add_parser(
        "mcp-os",
        help="Run the thin `sushi-os-mcp` FastMCP/MCPServer stdio server over os_primitives.",
    )
    mcp_os_parser.add_argument(
        "--env-file",
        default=".env",
        help="Path to .env configuration file (default: .env).",
    )
    mcp_os_parser.add_argument(
        "--workspace",
        default=None,
        help="Optional workspace directory override (default: <data_dir>/workspace).",
    )

    pair_parser = subparsers.add_parser(
        "pair",
        help="Generate a 6-digit single-use Side-Panel pairing code via loopback IPC.",
    )
    pair_parser.add_argument(
        "--env-file",
        default=".env",
        help="Path to .env configuration file (default: .env).",
    )

    orch_parser = subparsers.add_parser(
        "orchestra",
        help="Manage Cross-App Orchestra runs (start, status, resume).",
    )
    orch_parser.add_argument(
        "action",
        choices=("start", "status", "resume"),
        help="Orchestra operation to perform.",
    )
    orch_parser.add_argument("--goal", default="", help="Goal text for `start`.")
    orch_parser.add_argument(
        "--workspace",
        default=".",
        help="Target workspace root for `start` (default: current directory).",
    )
    orch_parser.add_argument("--run-id", default="", help="Run ID for `status` or `resume`.")
    orch_parser.add_argument(
        "--answers",
        default="{}",
        help="JSON object of Grill answers for `resume`.",
    )
    orch_parser.add_argument(
        "--env-file",
        default=".env",
        help="Path to .env configuration file (default: .env).",
    )

    roster_parser = subparsers.add_parser(
        "roster",
        help="Inspect or run single-harness Teammate Roster profiles.",
    )
    roster_parser.add_argument(
        "action",
        choices=("list", "run"),
        help="Roster operation to perform.",
    )
    roster_parser.add_argument("--profile", default="researcher", help="Profile name.")
    roster_parser.add_argument("--goal", default="", help="Goal text for `run`.")
    roster_parser.add_argument("--workspace", default=".", help="Workspace root.")
    roster_parser.add_argument("--env-file", default=".env", help="Path to .env config file.")

    inbox_parser = subparsers.add_parser(
        "inbox",
        help="Poll or inspect Dedicated Agent Inbox triage metadata.",
    )
    inbox_parser.add_argument(
        "action",
        choices=("poll", "list"),
        help="Inbox operation to perform.",
    )
    inbox_parser.add_argument("--env-file", default=".env", help="Path to .env config file.")

    doctor_parser = subparsers.add_parser(
        "doctor",
        help="Run one-shot Windows 10 preflight diagnostics.",
    )
    doctor_parser.add_argument(
        "--env-file",
        default=".env",
        help="Path to .env configuration file (default: .env).",
    )
    doctor_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON output.",
    )

    replay_parser = subparsers.add_parser(
        "replay",
        help="Inspect timing and accuracy from local `runs/*.jsonl` telemetry.",
    )
    replay_parser.add_argument(
        "run_id",
        nargs="?",
        default=None,
        help="Run ID, stem, or path to inspect (omit when using --latest or --compare).",
    )
    replay_parser.add_argument(
        "--latest",
        action="store_true",
        help="Inspect the most recent recorded run.",
    )
    replay_parser.add_argument(
        "--compare",
        nargs=2,
        metavar=("RUN_A", "RUN_B"),
        default=None,
        help="Diff latency and accuracy between two recorded runs.",
    )
    replay_parser.add_argument(
        "--runs-dir",
        default="runs",
        help="Directory containing JSONL run logs (default: runs).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point wired to `[project.scripts] sushi = 'sushi:main'`."""
    from dataclasses import replace

    from sushi.core.config import load_config

    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command in ("start", "serve"):
        from sushi.core.config import merge_exclude_apps

        cfg = load_config(env_file=args.env_file)
        if getattr(args, "tray_override", None) is not None:
            cfg = replace(cfg, tray_enabled=bool(args.tray_override))
        extra_excludes = getattr(args, "exclude_app", None) or []
        if extra_excludes:
            cfg = replace(
                cfg,
                exclude_apps=merge_exclude_apps([*cfg.exclude_apps, *extra_excludes]),
            )
        host = args.host or cfg.host
        port = args.port or cfg.port
        if host not in LOOPBACK_HOSTS and not args.allow_lan:
            parser.error(
                f"Refusing non-loopback bind host '{host}' without --allow-lan "
                "(ADR-004 requires loopback 127.0.0.1 behind a TLS tunnel)."
            )
        open_byok = bool(getattr(args, "open_byok", False))
        open_app = (bool(getattr(args, "open_app", False)) or open_byok) and not bool(
            getattr(args, "no_browser", False)
        )
        isolated = bool(getattr(args, "isolated", False))
        if open_app or open_byok or isolated:
            return _run_server(
                cfg,
                host=host,
                port=port,
                open_app=open_app,
                open_byok=open_byok,
                isolated=isolated,
            )
        return _run_server(cfg, host=host, port=port)

    if args.command == "status":
        cfg = load_config(env_file=args.env_file)
        print(
            f"sushi mode={cfg.mode.value} bind={cfg.host}:{cfg.port} "
            f"ram_target={cfg.target_ram_mb}MB ram_cap={cfg.max_ram_mb}MB"
        )
        return 0

    if args.command == "watchdog":
        from sushi.body.watchdog import run_watchdog_cli

        cfg = load_config(env_file=args.env_file)
        return run_watchdog_cli(cfg, poll_interval_s=args.poll_interval)

    if args.command == "mic-test":
        from sushi.voice.clap_vad import run_mic_diagnostic

        cfg = load_config(env_file=args.env_file)
        dev_arg: int | str | None = (
            args.device if args.device is not None else cfg.resolved_mic_device
        )
        if isinstance(dev_arg, str) and dev_arg.isdigit():
            dev_arg = int(dev_arg)
        return run_mic_diagnostic(
            duration_s=args.duration,
            device=dev_arg,
            peak_min=args.peak_min if args.peak_min is not None else cfg.clap_peak_min,
            rms_ratio=args.rms_ratio if args.rms_ratio is not None else cfg.clap_rms_ratio,
            max_duration_ms=cfg.clap_max_duration_ms,
            min_gap_ms=cfg.clap_min_gap_ms,
            max_gap_ms=cfg.clap_max_gap_ms,
            cooldown_s=cfg.clap_cooldown_s,
        )

    if args.command == "batch":
        import asyncio
        from pathlib import Path

        from sushi.bridge import batch as batch_mod

        cfg = load_config(env_file=args.env_file)
        return asyncio.run(
            batch_mod.run_batch_cli(
                Path(args.manifest),
                config=cfg,
                confirm_batch=bool(args.confirm_batch),
            )
        )

    if args.command == "night-watch":
        import asyncio

        from sushi.body.night_watch import run_night_watch_cli

        cfg = load_config(env_file=args.env_file)
        lock_on_exit = False if args.no_lock else cfg.night_watch_lock_on_exit
        return asyncio.run(
            run_night_watch_cli(
                cfg,
                duration_s=float(args.duration),
                job_name=str(args.job_name),
                dim_display=bool(args.dim_display),
                lock_on_exit=lock_on_exit,
                summary=str(args.summary),
            )
        )

    if args.command == "mcp":
        import asyncio

        from sushi.mcp_server.security import validate_bind_host
        from sushi.mcp_server.server import run_mcp_cli

        cfg = load_config(env_file=args.env_file)
        host = args.host or cfg.mcp_host
        port = int(args.port or cfg.mcp_port)
        allow_non_loopback = bool(getattr(args, "allow_non_loopback", False))
        if args.transport == "http":
            try:
                validate_bind_host(host, allow_non_loopback=allow_non_loopback)
            except ValueError as exc:
                parser.error(str(exc))
        allow_drive = (
            bool(args.allow_drive)
            if getattr(args, "allow_drive", None) is not None
            else cfg.mcp_allow_drive
        )
        return asyncio.run(
            run_mcp_cli(
                cfg,
                transport=str(args.transport),
                host=host,
                port=port,
                allow_non_loopback=allow_non_loopback,
                allow_drive=allow_drive,
                headless=bool(getattr(args, "headless", False)),
            )
        )

    if args.command == "mcp-os":
        import asyncio
        from pathlib import Path

        from sushi.mcp.os_mcp_server import run_os_mcp_stdio

        cfg = load_config(env_file=args.env_file)
        ws_dir = Path(args.workspace) if args.workspace else None
        return asyncio.run(run_os_mcp_stdio(cfg, workspace_dir=ws_dir))

    if args.command == "pair":
        import asyncio

        from sushi.presence.ipc_client import LoopbackIpcClient

        cfg = load_config(env_file=args.env_file)

        async def _pair() -> int:
            client = LoopbackIpcClient(
                app_secret=cfg.app_secret,
                base_url=f"http://{cfg.host}:{cfg.port}",
            )
            try:
                res = await client.create_pairing_code()
            finally:
                await client.aclose()
            print(f"Pairing code: {res['code']} (expires in {res.get('ttl_s', 120)}s)")
            return 0

        return asyncio.run(_pair())

    if args.command == "orchestra":
        import asyncio
        import json
        from pathlib import Path

        from sushi.body.safety import SafetyGate
        from sushi.bridge import AntigravityBridge
        from sushi.core.memory import MemoryStore
        from sushi.core.redaction import collect_configured_secrets
        from sushi.orchestra import OrchestraEngine, OrchestraNotFoundError, OrchestraRequest

        cfg = load_config(env_file=args.env_file)
        mem = MemoryStore(
            data_dir=cfg.data_dir,
            config_dir=cfg.config_dir,
            secrets=collect_configured_secrets(cfg),
        )
        try:
            gate = SafetyGate(mem, default_ttl_seconds=cfg.approval_ttl_s)
            bridge = AntigravityBridge(config=cfg, safety_gate=gate)
            engine = OrchestraEngine(
                config=cfg,
                memory=mem,
                safety_gate=gate,
                bridge=bridge,
            )
            if args.action == "status":
                if args.run_id:
                    try:
                        run_state = engine.get_run(args.run_id)
                        print(json.dumps(run_state.model_dump(), indent=2))
                        return 0
                    except OrchestraNotFoundError as exc:
                        print(str(exc))
                        return 1
                runs = engine.list_runs(limit=10)
                print(json.dumps([r.model_dump() for r in runs], indent=2))
                return 0
            if args.action == "start":
                if not str(args.goal).strip():
                    parser.error("--goal is required for `sushi orchestra start`.")
                res = asyncio.run(
                    engine.start_run(
                        OrchestraRequest(
                            goal=str(args.goal),
                            workspace_root=Path(args.workspace),
                            max_attempts=cfg.orchestra_max_attempts,
                        )
                    )
                )
                print(json.dumps(res.model_dump(), indent=2))
                return 0
            if args.action == "resume":
                if not str(args.run_id).strip():
                    parser.error("--run-id is required for `sushi orchestra resume`.")
                parsed_answers = json.loads(str(args.answers))
                res = asyncio.run(
                    engine.resume_run(
                        str(args.run_id),
                        answers={str(k): str(v) for k, v in parsed_answers.items()},
                    )
                )
                print(json.dumps(res.model_dump(), indent=2))
                return 0
        finally:
            mem.close()

    if args.command == "roster":
        import asyncio
        import json
        from pathlib import Path

        from sushi.body.safety import SafetyGate
        from sushi.core.memory import MemoryStore
        from sushi.core.redaction import collect_configured_secrets
        from sushi.roster import ROSTER_PROFILES, RosterRunner, RosterTask

        if args.action == "list":
            print(
                json.dumps(
                    {k: v.model_dump() for k, v in ROSTER_PROFILES.items()},
                    indent=2,
                )
            )
            return 0
        if not str(args.goal).strip():
            parser.error("--goal is required for `sushi roster run`.")
        cfg = load_config(env_file=args.env_file)
        mem = MemoryStore(
            data_dir=cfg.data_dir,
            config_dir=cfg.config_dir,
            secrets=collect_configured_secrets(cfg),
        )
        try:
            gate = SafetyGate(mem, default_ttl_seconds=cfg.approval_ttl_s)
            runner = RosterRunner(config=cfg, memory=mem, safety_gate=gate)
            roster_res = asyncio.run(
                runner.run_task(
                    RosterTask(
                        profile_name=str(args.profile),
                        goal=str(args.goal),
                        workspace_root=Path(args.workspace),
                    )
                )
            )
            print(json.dumps(roster_res.model_dump(), indent=2))
            return 0
        finally:
            mem.close()

    if args.command == "inbox":
        import asyncio
        import json

        from sushi.body.safety import SafetyGate
        from sushi.core.memory import MemoryStore
        from sushi.core.redaction import collect_configured_secrets
        from sushi.inbox import InboxService

        cfg = load_config(env_file=args.env_file)
        mem = MemoryStore(
            data_dir=cfg.data_dir,
            config_dir=cfg.config_dir,
            secrets=collect_configured_secrets(cfg),
        )
        try:
            if args.action == "list":
                rows = mem.list_inbox_triage()
                print(
                    json.dumps(
                        [
                            {
                                "message_id": r.message_id,
                                "sender": r.sender,
                                "classification": r.classification,
                                "privacy_blocked": r.privacy_blocked,
                                "draft_id": r.draft_id,
                            }
                            for r in rows
                        ],
                        indent=2,
                    )
                )
                return 0
            gate = SafetyGate(mem, default_ttl_seconds=cfg.approval_ttl_s)
            svc = InboxService(config=cfg, memory=mem, safety_gate=gate)

            async def _poll() -> int:
                try:
                    outcomes = await svc.poll_once()
                    print(json.dumps({"processed": len(outcomes)}, indent=2))
                    return 0
                finally:
                    await svc.aclose()

            return asyncio.run(_poll())
        finally:
            mem.close()

    if args.command == "doctor":
        from sushi.cli.doctor import run_doctor_cli

        return run_doctor_cli(
            env_file=args.env_file,
            as_json=bool(getattr(args, "json", False)),
        )

    if args.command == "replay":
        from sushi.cli.replay import run_replay_cli

        compare_pair: tuple[str, str] | None = None
        if getattr(args, "compare", None):
            compare_pair = (str(args.compare[0]), str(args.compare[1]))
        return run_replay_cli(
            run_id=getattr(args, "run_id", None),
            latest=bool(getattr(args, "latest", False)),
            compare=compare_pair,
            runs_dir=str(getattr(args, "runs_dir", "runs")),
        )

    parser.print_help()
    return 0
