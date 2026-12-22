"""Explicit opt-in Windows Interactive Session 1 Start-at-login controller."""

from __future__ import annotations

import logging
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AutostartResult:
    """Result of applying explicit Start-at-login Task Scheduler configuration."""

    ok: bool
    enabled: bool
    detail: str


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _resolve_task_script(repo_root: Path | None = None) -> Path:
    root = repo_root or _default_repo_root()
    candidates = [
        root / "scripts" / "install_session1_task.ps1",
        Path(sys.executable).resolve().parent.parent / "scripts" / "install_session1_task.ps1",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return candidates[0]


def apply_start_at_login(
    enabled: bool,
    *,
    repo_root: Path | None = None,
    launcher_exe: Path | None = None,
    dry_run: bool = False,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> AutostartResult:
    """Register or unregister the Session 1 Interactive Task Scheduler entry (`shell=False`)."""
    root = repo_root or _default_repo_root()
    script_path = _resolve_task_script(root)
    if not script_path.is_file():
        return AutostartResult(
            ok=False,
            enabled=enabled,
            detail=f"Task script not found at {script_path}",
        )

    cmd: list[str] = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script_path),
        "-RepoRoot",
        str(root),
    ]
    if launcher_exe is not None:
        cmd.extend(["-LauncherExe", str(launcher_exe)])
    if not enabled:
        cmd.append("-Uninstall")
    if dry_run:
        cmd.append("-DryRun")

    exec_fn = runner or subprocess.run
    try:
        proc = exec_fn(
            cmd,
            shell=False,
            capture_output=True,
            text=True,
            check=False,
            timeout=15.0,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("autostart.apply_failed enabled=%s err=%s", enabled, exc)
        return AutostartResult(ok=False, enabled=enabled, detail=str(exc))

    output = (proc.stdout or proc.stderr or "").strip()
    if proc.returncode != 0:
        logger.warning(
            "autostart.script_failed enabled=%s rc=%s out=%s",
            enabled,
            proc.returncode,
            output[:200],
        )
        return AutostartResult(
            ok=False,
            enabled=enabled,
            detail=output or f"PowerShell exited with code {proc.returncode}",
        )
    return AutostartResult(ok=True, enabled=enabled, detail=output or "Updated")
