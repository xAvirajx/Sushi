"""Stage and build the unsigned Windows .exe installer for Project Sushi (`shell=False`)."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def stage_windows_bundle(
    *,
    repo_root: Path = REPO_ROOT,
    out_dir: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Path]:
    """Compute or populate the Windows installer stage directory."""
    dist_dir = out_dir or (repo_root / "dist" / "windows")
    stage_dir = dist_dir / "stage"
    launcher_target = repo_root / "rust" / "sushi_launcher" / "target" / "release"
    launcher_bin = launcher_target / "sushi_launcher.exe"
    setup_bin = launcher_target / "sushi_setup.exe"
    installer_exe = dist_dir / "SushiSetup.exe"

    plan = {
        "dist_dir": dist_dir,
        "stage_dir": stage_dir,
        "launcher_bin": launcher_bin,
        "setup_bin": setup_bin,
        "installer_exe": installer_exe,
    }
    if dry_run:
        return plan

    stage_dir.mkdir(parents=True, exist_ok=True)
    if launcher_bin.is_file():
        shutil.copy2(launcher_bin, stage_dir / "sushi_launcher.exe")
    ico = repo_root / "src" / "sushi" / "server" / "static" / "sushi.ico"
    if ico.is_file():
        shutil.copy2(ico, stage_dir / "sushi.ico")

    scripts_dest = stage_dir / "scripts"
    scripts_dest.mkdir(parents=True, exist_ok=True)
    task_ps1 = repo_root / "scripts" / "install_session1_task.ps1"
    if task_ps1.is_file():
        shutil.copy2(task_ps1, scripts_dest / "install_session1_task.ps1")

    src_dest = stage_dir / "src" / "sushi"
    if src_dest.exists():
        shutil.rmtree(src_dest)
    shutil.copytree(
        repo_root / "src" / "sushi",
        src_dest,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    shutil.copy2(repo_root / "pyproject.toml", stage_dir / "pyproject.toml")

    iscc = shutil.which("iscc")
    iss_path = repo_root / "packaging" / "windows" / "SushiSetup.iss"
    if iscc and iss_path.is_file():
        proc = subprocess.run(
            [iscc, str(iss_path)],
            cwd=repo_root,
            shell=False,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Inno Setup failed with exit code {proc.returncode}")
    elif setup_bin.is_file():
        shutil.copy2(setup_bin, installer_exe)

    return plan


def main(argv: list[str] | None = None) -> int:
    """Build or dry-run the unsigned Windows `.exe` installer pipeline."""
    parser = argparse.ArgumentParser(description="Build unsigned Windows SushiSetup.exe")
    parser.add_argument("--dry-run", action="store_true", help="Print build plan without building.")
    parser.add_argument("--skip-cargo", action="store_true", help="Skip cargo release build.")
    args = parser.parse_args(argv)

    if not args.dry_run and not args.skip_cargo:
        cargo = shutil.which("cargo")
        if not cargo:
            raise RuntimeError("cargo is required to build rust/sushi_launcher.")
        manifest = REPO_ROOT / "rust" / "sushi_launcher" / "Cargo.toml"
        proc = subprocess.run(
            [cargo, "build", "--release", "--manifest-path", str(manifest)],
            cwd=REPO_ROOT,
            shell=False,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"cargo build failed with exit code {proc.returncode}")

    plan = stage_windows_bundle(dry_run=bool(args.dry_run))
    for k, v in plan.items():
        print(f"{k}={v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
