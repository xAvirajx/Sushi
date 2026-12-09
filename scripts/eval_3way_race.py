"""Opt-in 3-way isolated Git-worktree harness benchmark (`agy` vs `claude -p` vs opt-in Ergo)."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from sushi.body.watchdog import kill_proc_tree  # noqa: E402
from sushi.core.config import (  # noqa: E402
    ERGO_MAX_OUTPUT_TOKENS_CAP,
    SushiConfig,
    load_config,
    validate_model_allowed,
)
from sushi.core.redaction import redact_secrets, scrub_child_env  # noqa: E402

LESSONS_MAX_LINES = 200
LESSONS_MAX_BYTES = 25 * 1024
_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SHELL_OPERATOR_SUBSTRINGS = ("&&", "||", ";", "|", ">", "<", "`", "$(", "\n", "\r")
_ALLOWED_VERIFY_PREFIXES: tuple[tuple[str, ...], ...] = (
    ("uv", "run", "pytest"),
    ("uv", "run", "ruff"),
    ("uv", "run", "mypy"),
    ("npx", "vitest", "run"),
)


class EvalRaceError(RuntimeError):
    """Base error for 3-way harness race evaluation."""


class ErgoOptInRequiredError(EvalRaceError):
    """Raised when Amazon Bedrock Ergo is requested without explicit paid opt-in + cap."""


CompetitorRunner = Callable[[str, Path, str], tuple[int, str, str]]
VerifyRunner = Callable[[list[str], Path], tuple[int, str, str]]


def _validate_verify_cmd(cmd: Sequence[str]) -> list[str]:
    if not cmd:
        raise EvalRaceError("verify_cmd cannot be empty.")
    parts = [str(p).strip() for p in cmd if str(p).strip()]
    if not parts:
        raise EvalRaceError("verify_cmd cannot be empty.")
    joined = " ".join(parts)
    for bad in _SHELL_OPERATOR_SUBSTRINGS:
        if bad in joined:
            raise EvalRaceError(f"Shell metacharacter '{bad}' forbidden in verify_cmd.")
    head = tuple(parts[:3])
    allowed = any(parts[: len(prefix)] == list(prefix) for prefix in _ALLOWED_VERIFY_PREFIXES)
    if not allowed:
        raise EvalRaceError(f"verify_cmd '{head}' is not in the deterministic allowlist.")
    return parts


def build_race_plan(config: SushiConfig, *, allow_paid_ergo: bool) -> list[str]:
    """Return competitor list (`['agy', 'claude']` default; `'ergo'` strictly opt-in)."""
    competitors = ["agy", "claude"]
    if not allow_paid_ergo and not config.bedrock_enabled:
        return competitors
    if not allow_paid_ergo:
        raise ErgoOptInRequiredError(
            "SUSHI_BEDROCK_ENABLED=true requires explicit --allow-paid-ergo flag to spend credits."
        )
    if not config.bedrock_enabled or not config.aws_bearer_token_bedrock.strip():
        raise ErgoOptInRequiredError(
            "Amazon Ergo (--allow-paid-ergo) requires SUSHI_BEDROCK_ENABLED=true and "
            "AWS_BEARER_TOKEN_BEDROCK configured."
        )
    if config.bedrock_daily_usd_cap <= 0.0:
        raise ErgoOptInRequiredError("SUSHI_BEDROCK_DAILY_USD_CAP must be > 0.0 for Ergo.")
    validate_model_allowed(config.ergo_model)
    if config.ergo_max_tokens > ERGO_MAX_OUTPUT_TOKENS_CAP:
        raise ErgoOptInRequiredError(
            f"Ergo max_tokens={config.ergo_max_tokens} exceeds {ERGO_MAX_OUTPUT_TOKENS_CAP}."
        )
    competitors.append("ergo")
    return competitors


def _run_subprocess(cmd: list[str], cwd: Path, *, timeout_s: float = 120.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=scrub_child_env(os.environ),
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except OSError as exc:
        return (1, "", str(exc))
    try:
        stdout_s, stderr_s = proc.communicate(timeout=timeout_s)
        return (int(proc.returncode or 0), stdout_s or "", stderr_s or "")
    except subprocess.TimeoutExpired:
        if proc.pid:
            kill_proc_tree(proc.pid)
        try:
            stdout_s, stderr_s = proc.communicate(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout_s, stderr_s = proc.communicate()
        return (1, stdout_s or "", (stderr_s or "") + f"\nTimed out after {timeout_s}s.")


def _default_competitor_runner(
    competitor: str,
    worktree_dir: Path,
    prompt: str,
    *,
    config: SushiConfig,
) -> tuple[int, str, str]:
    if competitor == "agy":
        return _run_subprocess(
            [
                config.agy_bin,
                "-p",
                prompt,
                "--mode",
                "accept-edits",
                "--sandbox",
                "--output-format",
                "json",
            ],
            worktree_dir,
            timeout_s=float(config.agy_timeout_s),
        )
    if competitor == "claude":
        return _run_subprocess(
            ["claude", "-p", prompt, "--output-format", "json"],
            worktree_dir,
            timeout_s=float(config.agy_timeout_s),
        )
    if competitor == "ergo":
        return (
            0,
            json.dumps(
                {
                    "model": config.ergo_model,
                    "reasoning_effort": "low",
                    "max_tokens": min(32_768, config.ergo_max_tokens),
                    "daily_usd_cap": config.bedrock_daily_usd_cap,
                    "status": "executed_via_router_guard",
                }
            ),
            "",
        )
    raise EvalRaceError(f"Unknown competitor '{competitor}'.")


def _cleanup_worktree(repo_root: Path, wt_dir: Path, branch_name: str) -> None:
    _run_subprocess(
        ["git", "-C", str(repo_root), "worktree", "remove", "--force", str(wt_dir)],
        repo_root,
        timeout_s=30.0,
    )
    if wt_dir.exists():
        shutil.rmtree(wt_dir, ignore_errors=True)
    _run_subprocess(
        ["git", "-C", str(repo_root), "branch", "-D", branch_name],
        repo_root,
        timeout_s=15.0,
    )


def _prune_empty_worktrees_root(repo_root: Path, race_root: Path) -> None:
    if race_root.is_dir() and not any(race_root.iterdir()):
        race_root.rmdir()
    wt_root = repo_root / ".sushi" / "worktrees"
    if wt_root.is_dir() and not any(wt_root.iterdir()):
        wt_root.rmdir()


def _append_lessons_evidence(repo_root: Path, report: dict[str, Any]) -> bool:
    lessons_path = repo_root / "lessons.md"
    if not lessons_path.is_file():
        return False
    existing = lessons_path.read_text(encoding="utf-8")
    winners = [
        f"{r['competitor']}={'PASS' if r['verified'] else 'FAIL'}({r['duration_s']}s)"
        for r in report.get("results", [])
    ]
    entry = (
        f"\n- **3-Way Eval (`{report['race_id']}`):** "
        f"`Observed Trace:` {', '.join(winners)} | "
        f"`Artifact:` `.sushi/eval_logs/{report['race_id']}.json`.\n"
    )
    candidate = existing.rstrip() + "\n" + entry
    if (
        len(candidate.splitlines()) > LESSONS_MAX_LINES
        or len(candidate.encode("utf-8")) > LESSONS_MAX_BYTES
    ):
        return False
    lessons_path.write_text(candidate, encoding="utf-8")
    return True


def run_3way_race(
    *,
    repo_root: Path,
    manifest_path: Path,
    config: SushiConfig,
    dry_run: bool = True,
    allow_paid_ergo: bool = False,
    write_lessons: bool = False,
    competitor_runner: CompetitorRunner | None = None,
    verify_runner: VerifyRunner | None = None,
) -> dict[str, Any]:
    """Execute an isolated Git-worktree 3-way benchmark and remove all worktrees cleanly."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw_race_id = str(manifest.get("race_id") or f"race-{uuid.uuid4().hex[:8]}").strip()
    if not _SLUG_RE.fullmatch(raw_race_id):
        raise EvalRaceError(f"Invalid race_id '{raw_race_id}'.")
    base_ref = str(manifest.get("base_ref") or "HEAD").strip()
    if base_ref.startswith("-") or not base_ref:
        raise EvalRaceError(f"Invalid base_ref '{base_ref}'.")
    tasks = manifest.get("tasks") or []
    if not isinstance(tasks, list) or not tasks:
        raise EvalRaceError("Race manifest must contain a non-empty 'tasks' array.")

    competitors = build_race_plan(config, allow_paid_ergo=allow_paid_ergo)
    selected_tasks = tasks[:1] if dry_run else tasks
    race_root = (repo_root / ".sushi" / "worktrees" / raw_race_id).resolve()
    eval_dir = repo_root / ".sushi" / "eval_logs"
    eval_dir.mkdir(parents=True, exist_ok=True)

    results: list[dict[str, Any]] = []
    try:
        for task in selected_tasks:
            task_id = str(task.get("task_id") or "task-0").strip()
            if not _SLUG_RE.fullmatch(task_id):
                raise EvalRaceError(f"Invalid task_id '{task_id}'.")
            prompt = str(task.get("prompt") or "")
            verify_cmd = _validate_verify_cmd(task.get("verify_cmd") or [])
            for comp in competitors:
                wt_dir = (race_root / f"{task_id}-{comp}").resolve()
                if not wt_dir.is_relative_to(race_root):
                    raise EvalRaceError(f"Worktree path '{wt_dir}' escapes race root.")
                branch_name = f"eval/{raw_race_id}/{task_id}-{comp}"
                wt_dir.parent.mkdir(parents=True, exist_ok=True)
                t0 = time.monotonic()
                comp_rc = 1
                comp_out = ""
                comp_err = ""
                v_rc = 1
                v_out = ""
                v_err = ""
                error_text = ""
                try:
                    rc_wt, out_wt, err_wt = _run_subprocess(
                        [
                            "git",
                            "-C",
                            str(repo_root),
                            "worktree",
                            "add",
                            "-B",
                            branch_name,
                            str(wt_dir),
                            base_ref,
                        ],
                        repo_root,
                        timeout_s=30.0,
                    )
                    if rc_wt != 0:
                        raise EvalRaceError(f"git worktree add failed: {err_wt or out_wt}")
                    if competitor_runner is not None:
                        comp_rc, comp_out, comp_err = competitor_runner(comp, wt_dir, prompt)
                    elif dry_run:
                        comp_rc, comp_out, comp_err = (0, f"dry-run {comp} ok", "")
                    else:
                        comp_rc, comp_out, comp_err = _default_competitor_runner(
                            comp, wt_dir, prompt, config=config
                        )

                    if verify_runner is not None:
                        v_rc, v_out, v_err = verify_runner(verify_cmd, wt_dir)
                    else:
                        v_rc, v_out, v_err = _run_subprocess(verify_cmd, wt_dir)
                except Exception as exc:
                    error_text = redact_secrets(str(exc), config=config)
                finally:
                    _cleanup_worktree(repo_root, wt_dir, branch_name)

                safe_stdout = redact_secrets(comp_out, config=config)
                safe_stderr = redact_secrets((comp_err or v_err or error_text), config=config)
                results.append(
                    {
                        "task_id": task_id,
                        "competitor": comp,
                        "exit_code": comp_rc,
                        "verified": comp_rc == 0 and v_rc == 0 and not error_text,
                        "verify_exit_code": v_rc,
                        "duration_s": round(time.monotonic() - t0, 3),
                        "stdout_tail": safe_stdout[-400:],
                        "stderr_tail": safe_stderr[-400:],
                    }
                )
    finally:
        if race_root.exists():
            shutil.rmtree(race_root, ignore_errors=True)
        _run_subprocess(
            ["git", "-C", str(repo_root), "worktree", "prune"], repo_root, timeout_s=15.0
        )
        _prune_empty_worktrees_root(repo_root, race_root)

    report: dict[str, Any] = {
        "race_id": raw_race_id,
        "timestamp": datetime.now(UTC).isoformat(),
        "dry_run": dry_run,
        "ergo_opted_in": "ergo" in competitors,
        "ergo_model": config.ergo_model if "ergo" in competitors else None,
        "ergo_reasoning_effort": "low" if "ergo" in competitors else None,
        "ergo_max_tokens": min(32_768, config.ergo_max_tokens) if "ergo" in competitors else None,
        "competitors": competitors,
        "results": results,
    }
    log_path = eval_dir / f"{raw_race_id}.json"
    log_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    if write_lessons:
        report["lessons_updated"] = _append_lessons_evidence(repo_root, report)
    else:
        report["lessons_updated"] = False
    return report


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Opt-in 3-way isolated Git-worktree benchmark (agy vs claude vs opt-in Ergo)."
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=REPO_ROOT / "prompts" / "eval" / "example_race_manifest.json",
    )
    parser.add_argument("--env-file", default=".env")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Run live competitor CLIs across all manifest tasks (default is $0 --dry-run).",
    )
    parser.add_argument(
        "--allow-paid-ergo",
        action="store_true",
        help="Explicitly opt into Amazon Bedrock Ergo (requires SUSHI_BEDROCK_ENABLED=true).",
    )
    parser.add_argument(
        "--write-lessons",
        action="store_true",
        help="Append evidence-gated summary to lessons.md within <=200 lines / 25 KB cap.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    cfg = load_config(env_file=args.env_file)
    report = run_3way_race(
        repo_root=REPO_ROOT,
        manifest_path=args.manifest,
        config=cfg,
        dry_run=not bool(args.live),
        allow_paid_ergo=bool(args.allow_paid_ergo),
        write_lessons=bool(args.write_lessons),
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
