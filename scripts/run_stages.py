"""Sequential headless stage runner for Sushi V2 (Stages 3-12)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agy_error_guard import classify_agy_result, run_agy_with_account_failover  # noqa: E402, F401

def _append_agy_failover_log(msg: str) -> None:
    try:
        log_dir = Path(__file__).resolve().parent.parent / 'stages' / 'logs'
        log_dir.mkdir(parents=True, exist_ok=True)
        with (log_dir / 'agy_failover.log').open('a', encoding='utf-8') as fh:
            fh.write(msg + '\n')
    except OSError as exc:
        print(f"[WARN] failed to write agy_failover.log: {exc}", file=sys.stderr)



WORKSPACE = Path(r"D:\Sushi V2")
STAGES_DIR = WORKSPACE / "stages"
LOGS_DIR = STAGES_DIR / "logs"
STATE_FILE = LOGS_DIR / "state.json"
SKILL_STASH_DIR = LOGS_DIR / ".skill_stash"
LOCAL_SKILLS_DIR = WORKSPACE / ".agents" / "skills"

MANAGE_SKILLS_PS1 = Path(
    r"C:\Users\hp\.gemini\config\skills\project-skill-loader\scripts\manage_skills.ps1"
)
SKILL_VAULT_DIR = Path(r"C:\Users\hp\.gemini\skill-vault")
PLUGIN_SKILLS_ROOTS = [
    Path(r"C:\Users\hp\.gemini\config\plugins"),
    Path(r"C:\Users\hp\.gemini\antigravity\builtin\skills"),
    Path(r"C:\Users\hp\.gemini\config\skills"),
]

MODEL_HYDROGEN = "gemini-4-hydrogen-medium"
MODEL_BY_EFFORT: dict[str, str] = {
    "low": "gemini-4-hydrogen-low",
    "medium": "gemini-4-hydrogen-medium",
    "high": "gemini-4-hydrogen-high",
    "xhigh": "gemini-4-hydrogen-xhigh",
}

MAX_FIX_RETRIES = 2
PRINT_TIMEOUT = "25m"


@dataclass(frozen=True)
class StageSpec:
    stage_id: int
    prompt_file: Path
    effort: str
    skills: tuple[str, ...]


STAGES: dict[int, StageSpec] = {
    3: StageSpec(
        stage_id=3,
        prompt_file=STAGES_DIR / "stage_03.md",
        effort="medium",
        skills=(
            "vertical-slice-build",
            "fastapi-pro",
            "sushi-ui-system",
            "security-auditor",
            "a11y-debugging",
            "browser-automation",
        ),
    ),
    4: StageSpec(
        stage_id=4,
        prompt_file=STAGES_DIR / "stage_04.md",
        effort="high",
        skills=(
            "vertical-slice-build",
            "gemini-live-api-dev",
            "gemini-api-dev",
            "async-python-patterns",
            "systematic-debugging",
            "verification-before-completion",
        ),
    ),
    5: StageSpec(
        stage_id=5,
        prompt_file=STAGES_DIR / "stage_05.md",
        effort="high",
        skills=(
            "python-performance-optimization",
            "test-driven-development",
            "vertical-slice-build",
            "verification-before-completion",
        ),
    ),
    6: StageSpec(
        stage_id=6,
        prompt_file=STAGES_DIR / "stage_06.md",
        effort="high",
        skills=(
            "vertical-slice-build",
            "async-python-patterns",
            "test-driven-development",
            "verification-before-completion",
        ),
    ),
    7: StageSpec(
        stage_id=7,
        prompt_file=STAGES_DIR / "stage_07.md",
        effort="medium",
        skills=(
            "vertical-slice-build",
            "security-auditor",
            "harness-ablation-audit",
            "graphify",
            "verification-before-completion",
        ),
    ),
    8: StageSpec(
        stage_id=8,
        prompt_file=STAGES_DIR / "stage_08.md",
        effort="high",
        skills=(
            "frontend-design",
            "impeccable",
            "motion-design",
            "motionmaxxing",
            "collectui-redesign",
            "browser-automation",
            "verification-before-completion",
        ),
    ),
    9: StageSpec(
        stage_id=9,
        prompt_file=STAGES_DIR / "stage_09.md",
        effort="high",
        skills=(
            "vertical-slice-build",
            "gemini-live-api-dev",
            "async-python-patterns",
            "test-driven-development",
            "verification-before-completion",
        ),
    ),
    10: StageSpec(
        stage_id=10,
        prompt_file=STAGES_DIR / "stage_10.md",
        effort="medium",
        skills=(
            "vertical-slice-build",
            "systematic-debugging",
            "test-driven-development",
            "verification-before-completion",
        ),
    ),
    11: StageSpec(
        stage_id=11,
        prompt_file=STAGES_DIR / "stage_11.md",
        effort="high",
        skills=(
            "python-performance-optimization",
            "test-driven-development",
            "verification-before-completion",
        ),
    ),
    12: StageSpec(
        stage_id=12,
        prompt_file=STAGES_DIR / "stage_12.md",
        effort="medium",
        skills=(
            "async-python-patterns",
            "fastapi-pro",
            "investigate-first",
            "test-driven-development",
            "verification-before-completion",
            "wshobson-python-anti-patterns",
        ),
    ),
}


def utf8_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["NO_PROXY"] = "127.0.0.1,localhost"
    if extra:
        env.update(extra)
    return env


def run_cmd(
    cmd: list[str],
    *,
    cwd: Path = WORKSPACE,
    env: dict[str, str] | None = None,
    timeout: int | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env or utf8_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def load_vault_skill_names() -> set[str]:
    catalog_path = SKILL_VAULT_DIR / "catalog.json"
    names: set[str] = set()
    if catalog_path.exists():
        data = json.loads(catalog_path.read_text(encoding="utf-8"))
        for entry in data.get("skills", []):
            name = entry.get("name")
            if isinstance(name, str) and name:
                names.add(name)
    if SKILL_VAULT_DIR.is_dir():
        for child in SKILL_VAULT_DIR.iterdir():
            if child.is_dir() and (child / "SKILL.md").is_file():
                names.add(child.name)
    return names


def find_plugin_skill(skill_name: str) -> Path | None:
    for root in PLUGIN_SKILLS_ROOTS:
        if not root.is_dir():
            continue
        for candidate in root.rglob("SKILL.md"):
            if candidate.parent.name == skill_name:
                return candidate.parent
    return None


def resolve_skill_source(skill_name: str, vault_names: set[str]) -> str:
    """Return 'vault', 'workspace', 'stash', 'plugin', or 'missing'."""
    if skill_name in vault_names:
        return "vault"
    if (LOCAL_SKILLS_DIR / skill_name / "SKILL.md").is_file():
        return "workspace"
    if (SKILL_STASH_DIR / skill_name / "SKILL.md").is_file():
        return "stash"
    if find_plugin_skill(skill_name) is not None:
        return "plugin"
    return "missing"


def invoke_manage_skills(action: str, skills: list[str]) -> None:
    if not skills:
        return
    if not MANAGE_SKILLS_PS1.is_file():
        raise FileNotFoundError(f"manage_skills.ps1 not found at {MANAGE_SKILLS_PS1}")
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(MANAGE_SKILLS_PS1),
        "-Action",
        action,
        "-ProjectRoot",
        str(WORKSPACE),
        "-Skills",
        ",".join(skills),
    ]
    res = run_cmd(cmd)
    if res.returncode != 0:
        raise RuntimeError(
            f"manage_skills.ps1 -Action {action} failed ({res.returncode}):\n"
            f"{res.stdout}\n{res.stderr}"
        )


def sync_skills(target_skills: tuple[str, ...]) -> list[str]:
    """Unload unwanted vault skills, stash unwanted project-custom skills, and load stage skills."""
    vault_names = load_vault_skill_names()
    target_set = set(target_skills)
    LOCAL_SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    SKILL_STASH_DIR.mkdir(parents=True, exist_ok=True)

    current_dirs = [d.name for d in LOCAL_SKILLS_DIR.iterdir() if d.is_dir()]
    to_unload_vault: list[str] = []

    for name in current_dirs:
        if name in target_set:
            continue
        if name in vault_names:
            to_unload_vault.append(name)
        else:
            # Preserve project-custom skills (e.g. vertical-slice-build, sushi-ui-system)
            # by moving them to the stash instead of deleting them permanently.
            src = LOCAL_SKILLS_DIR / name
            dst = SKILL_STASH_DIR / name
            if dst.exists():
                shutil.rmtree(dst)
            shutil.move(str(src), str(dst))

    if to_unload_vault:
        invoke_manage_skills("unload", to_unload_vault)

    # Restore any needed project-custom skills from stash.
    for name in target_skills:
        stashed = SKILL_STASH_DIR / name
        dst = LOCAL_SKILLS_DIR / name
        if stashed.is_dir() and not dst.exists():
            shutil.move(str(stashed), str(dst))

    to_load_vault = [s for s in target_skills if s in vault_names]
    if to_load_vault:
        invoke_manage_skills("load", to_load_vault)

    return sorted(d.name for d in LOCAL_SKILLS_DIR.iterdir() if d.is_dir())


def restore_baseline_skills() -> list[str]:
    """Unload temporary vault skills and restore all baseline skills matching skills-lock.json."""
    vault_names = load_vault_skill_names()
    lock_file = WORKSPACE / "skills-lock.json"
    baseline_skills: set[str] = set()
    if lock_file.is_file():
        lock_data = json.loads(lock_file.read_text(encoding="utf-8"))
        baseline_skills = set(lock_data.get("skills", {}).keys())

    LOCAL_SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    SKILL_STASH_DIR.mkdir(parents=True, exist_ok=True)

    current_dirs = [d.name for d in LOCAL_SKILLS_DIR.iterdir() if d.is_dir()]
    to_unload_vault = [
        name for name in current_dirs if name in vault_names and name not in baseline_skills
    ]
    if to_unload_vault:
        invoke_manage_skills("unload", to_unload_vault)

    for stashed in list(SKILL_STASH_DIR.iterdir()):
        if not stashed.is_dir():
            continue
        dst = LOCAL_SKILLS_DIR / stashed.name
        if dst.exists():
            shutil.rmtree(dst)
        shutil.move(str(stashed), str(dst))

    current_after = {d.name for d in LOCAL_SKILLS_DIR.iterdir() if d.is_dir()}
    to_load_vault = sorted(
        name for name in baseline_skills if name in vault_names and name not in current_after
    )
    if to_load_vault:
        invoke_manage_skills("load", to_load_vault)

    return sorted(d.name for d in LOCAL_SKILLS_DIR.iterdir() if d.is_dir())


def load_state() -> dict[str, Any]:
    if STATE_FILE.is_file():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"stages": {}}


def save_state(state: dict[str, Any]) -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(
        json.dumps(state, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def parse_agy_json(stdout: str) -> dict[str, Any]:
    text = stdout.strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    return json.loads(line)
                except json.JSONDecodeError:
                    continue
    return {}


def build_agy_command(
    agy_bin: str,
    prompt: str,
    model_slug: str,
    *,
    conversation_id: str | None = None,
) -> list[str]:
    cmd = [
        agy_bin,
        "-p",
        prompt,
        "--model",
        model_slug,
        "--dangerously-skip-permissions",
        "--output-format",
        "json",
        "--print-timeout",
        PRINT_TIMEOUT,
    ]
    if conversation_id:
        cmd.extend(["--conversation", conversation_id])
    return cmd


def run_verification_gate(stage_id: int) -> tuple[bool, str]:
    checks: list[tuple[str, list[str], Path]] = [
        ("pytest", ["uv", "run", "pytest", "-q"], WORKSPACE),
        ("ruff", ["uv", "run", "ruff", "check", "src", "tests"], WORKSPACE),
        ("mypy", ["uv", "run", "mypy", "src"], WORKSPACE),
    ]
    rust_dir = WORKSPACE / "rust" / "sushi_native"
    if stage_id in (5, 11) and (rust_dir / "Cargo.toml").is_file():
        checks.append(("cargo test", ["cargo", "test"], rust_dir))

    logs: list[str] = []
    for label, cmd, cwd in checks:
        res = run_cmd(cmd, cwd=cwd)
        logs.append(f"=== {label} (exit={res.returncode}) ===\n{res.stdout}\n{res.stderr}")
        if res.returncode != 0:
            return False, "\n".join(logs)
    return True, "\n".join(logs)


def git_commit_stage(stage_id: int) -> str | None:
    add_res = run_cmd(["git", "add", "-A"])
    if add_res.returncode != 0:
        raise RuntimeError(f"git add failed: {add_res.stderr}")
    diff_res = run_cmd(["git", "diff", "--cached", "--quiet"])
    if diff_res.returncode == 0:
        return None
    msg = f"feat(sushi): complete stage {stage_id}"
    commit_res = run_cmd(["git", "commit", "-m", msg])
    if commit_res.returncode != 0:
        raise RuntimeError(f"git commit failed: {commit_res.stderr}")
    sha_res = run_cmd(["git", "rev-parse", "--short", "HEAD"])
    return sha_res.stdout.strip() or None


def append_stage_log(stage_id: int, content: str) -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOGS_DIR / f"stage_{stage_id:02d}.log"
    with log_path.open("a", encoding="utf-8", errors="replace") as f:
        f.write(content)
        if not content.endswith("\n"):
            f.write("\n")


def check_stage4_clip_placeholder(stage_ids: list[int]) -> None:
    if 4 not in stage_ids:
        return
    stage4_path = STAGES_DIR / "stage_04.md"
    if stage4_path.is_file():
        text = stage4_path.read_text(encoding="utf-8")
        if "[PASTE_9S_CLIP_PATH_HERE]" in text:
            print(
                "[WARN] stages/stage_04.md still contains '[PASTE_9S_CLIP_PATH_HERE]'. "
                "Stage 4 will use Piper/cloud fallback unless updated with a real 9s clip path.",
                file=sys.stderr,
            )


def run_dry_run(stage_ids: list[int], effort_override: str | None) -> int:
    agy_bin = shutil.which("agy")
    vault_names = load_vault_skill_names()
    errors: list[str] = []

    print(f"agy binary: {agy_bin or 'NOT FOUND'}")
    if not agy_bin:
        errors.append("agy binary not found on PATH")
    if not MANAGE_SKILLS_PS1.is_file():
        errors.append(f"manage_skills.ps1 not found: {MANAGE_SKILLS_PS1}")

    check_stage4_clip_placeholder(stage_ids)

    for sid in stage_ids:
        spec = STAGES[sid]
        effort = effort_override or spec.effort
        model_slug = MODEL_BY_EFFORT.get(effort, MODEL_HYDROGEN)
        exists = spec.prompt_file.is_file()
        size = spec.prompt_file.stat().st_size if exists else 0
        if not exists or size == 0:
            errors.append(f"Stage {sid} prompt missing or empty: {spec.prompt_file}")

        resolved: list[str] = []
        for sk in spec.skills:
            src = resolve_skill_source(sk, vault_names)
            resolved.append(f"{sk}({src})")
            if src == "missing":
                errors.append(f"Stage {sid} skill '{sk}' not found in vault/workspace/plugins")

        prompt_arg = (
            f"Read and execute {spec.prompt_file} completely verbatim. "
            "Satisfy every objective and verification gate in D:\\Sushi V2."
        )
        cmd = build_agy_command(agy_bin or "agy", prompt_arg, model_slug)
        print(
            f"[DRY-RUN] Stage {sid:02d} | file={spec.prompt_file.name} ({size} B) | "
            f"model={model_slug} | skills=[{', '.join(resolved)}]"
        )
        print(f"          cmd={' '.join(cmd)}")

    if errors:
        print("\nDry-run validation FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print("\nDry-run validation PASSED: all stage files, skills, and agy flags verified.")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run Sushi V2 Stages 3-12 sequentially in headless agy sessions."
    )
    parser.add_argument("--from", dest="start_stage", type=int, default=3)
    parser.add_argument("--to", dest="end_stage", type=int, default=12)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--effort",
        choices=("low", "medium", "high", "xhigh"),
        default=None,
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-commit", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.start_stage < 3 or args.end_stage > 12 or args.start_stage > args.end_stage:
        print("Error: stage range must satisfy 3 <= --from <= --to <= 12.", file=sys.stderr)
        return 1

    state = load_state()
    stage_ids = list(range(args.start_stage, args.end_stage + 1))

    if args.resume:
        stage_ids = [
            sid
            for sid in stage_ids
            if state.get("stages", {}).get(str(sid), {}).get("status") != "passed"
        ]
        if not stage_ids:
            print("All requested stages are already marked 'passed' in state.json.")
            return 0

    if args.dry_run:
        return run_dry_run(stage_ids, args.effort)

    agy_bin = shutil.which("agy")
    if not agy_bin:
        print("Error: 'agy' binary not found on PATH.", file=sys.stderr)
        return 1

    check_stage4_clip_placeholder(stage_ids)

    for sid in stage_ids:
        spec = STAGES[sid]
        effort = args.effort or spec.effort
        model_slug = MODEL_BY_EFFORT.get(effort, MODEL_HYDROGEN)
        started_at = datetime.now(UTC).isoformat()

        print(f"\n=== Stage {sid:02d} | model={model_slug} ===")
        loaded = sync_skills(spec.skills)
        append_stage_log(
            sid,
            f"[{started_at}] Stage {sid:02d} started. Active .agents/skills: {loaded}",
        )

        conversation_id: str | None = None
        passed = False
        attempts = 0
        last_failure_log = ""

        for attempt in range(1, MAX_FIX_RETRIES + 2):
            attempts = attempt
            if attempt == 1:
                prompt = (
                    f"Read and execute {spec.prompt_file} completely verbatim. "
                    "Work inside D:\\Sushi V2 and satisfy every objective and verification gate."
                )
            else:
                truncated = last_failure_log[-4000:]
                prompt = (
                    f"Verification failed after Stage {sid:02d} attempt {attempt - 1}. "
                    "Fix all remaining issues and re-run checks.\n\n"
                    f"Failure output:\n{truncated}"
                )

            def _build_cmd(
                resume_conv: str | None,
                _agy_bin: str = agy_bin,
                _prompt: str = prompt,
                _model_slug: str = model_slug,
            ) -> list[str]:
                return build_agy_command(
                    _agy_bin,
                    _prompt,
                    _model_slug,
                    conversation_id=resume_conv,
                )

            sync_skills(spec.skills)
            try:
                proc, outcome = run_agy_with_account_failover(
                    _build_cmd,
                    cwd=Path(__file__).resolve().parent.parent,
                    timeout_s=1800,
                    max_same_account_retries=2,
                    wait_for_quota_refresh=True,     # Wait instead of stopping when all 3 accounts hit quota
                    quota_poll_interval_s=900.0,     # Fallback probe every 15m if API gives no reset time
                    heartbeat_interval_s=300.0,      # Print live countdown every 5m
                    max_quota_wait_s=None,           # None = wait as long as needed until quota refreshes
                    probe_timeout_s=90,
                    on_log=_append_agy_failover_log,
                )

                if outcome.kind in ("QUOTA_EXCEEDED", "AUTH_ERROR"):
                    print(f"[STOP] Unrecoverable {outcome.kind}: {outcome.error_summary}")
                    sys.exit(2)
            finally:
                restore_baseline_skills()

            payload = parse_agy_json(proc.stdout)
            conversation_id = (
                outcome.conversation_id or payload.get("conversation_id") or conversation_id
            )
            status_val = outcome.status or str(payload.get("status", ""))
            err_val = str(payload.get("error", ""))
            resp_val = outcome.response_text or str(payload.get("response", ""))
            denied_actions = payload.get("denied_actions")

            append_stage_log(
                sid,
                f"\n--- Attempt {attempt} (agy exit={proc.returncode}, kind={outcome.kind}, "
                f"status={status_val}, conv={conversation_id}) ---\n"
                f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )

            if denied_actions:
                raise RuntimeError(
                    f"Stage {sid:02d} agy denied actions: {denied_actions!r}\n"
                    f"Response: {resp_val}"
                )

            if outcome.kind in ("QUOTA_EXCEEDED", "AUTH_ERROR"):
                state.setdefault("stages", {})[str(sid)] = {
                    "status": "aborted_quota_or_auth",
                    "conversation_id": conversation_id,
                    "attempts": attempts,
                    "started_at": started_at,
                    "finished_at": datetime.now(UTC).isoformat(),
                }
                save_state(state)
                print(
                    f"[STOP] All configured agy accounts failed with {outcome.kind}: "
                    f"{outcome.error_summary}",
                    file=sys.stderr,
                )
                return 2

            if outcome.kind != "OK" or proc.returncode != 0 or status_val == "ERROR":
                last_failure_log = (
                    outcome.error_summary
                    or f"agy error (exit={proc.returncode}): {err_val or proc.stderr}"
                )
                continue

            ok, gate_log = run_verification_gate(sid)
            append_stage_log(sid, f"\n--- Verification Gate (ok={ok}) ---\n{gate_log}")
            if ok:
                passed = True
                break
            last_failure_log = gate_log

        finished_at = datetime.now(UTC).isoformat()
        if not passed:
            state.setdefault("stages", {})[str(sid)] = {
                "status": "failed",
                "conversation_id": conversation_id,
                "attempts": attempts,
                "started_at": started_at,
                "finished_at": finished_at,
            }
            save_state(state)
            print(
                f"[FAIL] Stage {sid:02d} failed after {attempts} attempt(s). "
                f"See {LOGS_DIR / f'stage_{sid:02d}.log'}",
                file=sys.stderr,
            )
            return 1

        commit_sha = None if args.no_commit else git_commit_stage(sid)
        state.setdefault("stages", {})[str(sid)] = {
            "status": "passed",
            "conversation_id": conversation_id,
            "attempts": attempts,
            "started_at": started_at,
            "finished_at": finished_at,
            "commit": commit_sha,
        }
        save_state(state)
        print(f"[PASS] Stage {sid:02d} passed (attempts={attempts}, commit={commit_sha}).")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
