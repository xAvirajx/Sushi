"""Create Windows Desktop and Start Menu shortcuts for standalone Sushi Workbench."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def resolve_pythonw_executable(repo_root: Path) -> Path:
    """Resolve `pythonw.exe` so launching Sushi leaves zero lingering console window."""
    candidates = [
        repo_root / ".venv" / "Scripts" / "pythonw.exe",
        Path(sys.executable).with_name("pythonw.exe"),
        repo_root / ".venv" / "Scripts" / "python.exe",
        Path(sys.executable),
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return Path(sys.executable)


def _ps_single_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def build_shortcut_plan(
    *,
    repo_root: Path,
    desktop_dir: Path,
    start_menu_dir: Path,
    isolated: bool = False,
) -> tuple[Path, str, Path, list[Path]]:
    """Compute target executable, CLI args, `.ico` path, and output `.lnk` destinations."""
    target_exe = resolve_pythonw_executable(repo_root)
    cli_args = ["-m", "sushi", "start", "--with-tray", "--open-app"]
    if isolated:
        cli_args.append("--isolated")
    ico_path = repo_root / "src" / "sushi" / "server" / "static" / "sushi.ico"
    destinations = [
        desktop_dir / "Sushi.lnk",
        start_menu_dir / "Sushi.lnk",
    ]
    return target_exe, " ".join(cli_args), ico_path, destinations


def create_windows_shortcut(
    *,
    lnk_path: Path,
    target_exe: Path,
    arguments: str,
    working_dir: Path,
    icon_path: Path,
) -> None:
    """Create a Windows `.lnk` file via `WScript.Shell` (`shell=False`, no console)."""
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    ps_script = "; ".join(
        [
            "$ws = New-Object -ComObject WScript.Shell",
            f"$sc = $ws.CreateShortcut({_ps_single_quote(str(lnk_path))})",
            f"$sc.TargetPath = {_ps_single_quote(str(target_exe))}",
            f"$sc.Arguments = {_ps_single_quote(arguments)}",
            f"$sc.WorkingDirectory = {_ps_single_quote(str(working_dir))}",
            f"$sc.IconLocation = {_ps_single_quote(str(icon_path))}",
            "$sc.Description = 'Project Sushi Standalone Workbench'",
            "$sc.WindowStyle = 7",
            "$sc.Save()",
        ]
    )
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Failed creating shortcut {lnk_path}: {proc.stderr.strip() or proc.stdout.strip()}"
        )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for installing Sushi Desktop & Start Menu shortcuts."""
    repo_root = Path(__file__).resolve().parent.parent
    default_desktop = Path(os.environ.get("USERPROFILE") or Path.home()) / "Desktop"
    default_start_menu = (
        Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
    )

    parser = argparse.ArgumentParser(
        description="Install Windows Desktop & Start Menu shortcuts for Sushi Workbench.",
    )
    parser.add_argument(
        "--desktop-dir",
        type=Path,
        default=default_desktop,
        help="Target Desktop directory for Sushi.lnk.",
    )
    parser.add_argument(
        "--start-menu-dir",
        type=Path,
        default=default_start_menu,
        help="Target Start Menu Programs directory for Sushi.lnk.",
    )
    parser.add_argument(
        "--isolated",
        action="store_true",
        help="Include `--isolated` in shortcut arguments.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned shortcut target, arguments, icon, and paths without writing.",
    )
    args = parser.parse_args(argv)

    target_exe, cli_args, ico_path, destinations = build_shortcut_plan(
        repo_root=repo_root,
        desktop_dir=args.desktop_dir,
        start_menu_dir=args.start_menu_dir,
        isolated=bool(args.isolated),
    )

    if args.dry_run:
        print(f"target={target_exe}")
        print(f"arguments={cli_args}")
        print(f"working_dir={repo_root}")
        print(f"icon={ico_path}")
        for dest in destinations:
            print(f"shortcut={dest}")
        return 0

    if sys.platform != "win32":
        raise RuntimeError("Windows shortcuts can only be written on win32.")
    if not ico_path.is_file():
        raise FileNotFoundError(f"Missing Sushi icon at {ico_path}")

    for dest in destinations:
        create_windows_shortcut(
            lnk_path=dest,
            target_exe=target_exe,
            arguments=cli_args,
            working_dir=repo_root,
            icon_path=ico_path,
        )
        print(f"Installed shortcut: {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
