"""Cross-platform Graphify knowledge map updater for Project Sushi.

Runs `graphify update .` from the repository root and syncs git-friendly
artifacts (`GRAPH_REPORT.md` and `graph.json`) into `docs/codebase-map/`
without copying heavy HTML visualizations or extraction caches.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
GRAPHIFY_OUT = REPO_ROOT / "graphify-out"
TARGET_DIR = REPO_ROOT / "docs" / "codebase-map"
EXPORT_FILES = ("GRAPH_REPORT.md", "graph.json")


def find_graphify_executable() -> str:
    """Locate the `graphify` CLI across Windows and Linux PATH / local bins."""
    found = shutil.which("graphify")
    if found:
        return found

    candidates = [
        Path.home() / ".local" / "bin" / "graphify",
        Path.home() / ".local" / "bin" / "graphify.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    raise FileNotFoundError(
        "graphify CLI not found on PATH or in ~/.local/bin. "
        "Install with: uv tool install graphifyy"
    )


def update_graph(force: bool = False) -> int:
    """Refresh the Graphify AST/codebase map and copy light outputs to docs/codebase-map/."""
    exe = find_graphify_executable()
    cmd = [exe, "update", "."]
    if force:
        cmd.append("--force")

    print(f"[update_graph] Running: {' '.join(cmd)} (cwd={REPO_ROOT})")
    result = subprocess.run(cmd, cwd=REPO_ROOT, check=False)
    if result.returncode != 0:
        print(
            f"[update_graph] graphify failed with exit code {result.returncode}",
            file=sys.stderr,
        )
        return result.returncode

    TARGET_DIR.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for filename in EXPORT_FILES:
        src = GRAPHIFY_OUT / filename
        if src.is_file():
            dst = TARGET_DIR / filename
            shutil.copy2(src, dst)
            size_kb = dst.stat().st_size / 1024
            copied.append(f"{filename} ({size_kb:.1f} KB)")

    if not copied:
        print(
            "[update_graph] Warning: no Graphify output files found in graphify-out/",
            file=sys.stderr,
        )
        return 1

    print(f"[update_graph] Synced to {TARGET_DIR}: {', '.join(copied)}")
    return 0


def main() -> None:
    """CLI entry point."""
    force_flag = "--force" in sys.argv[1:]
    raise SystemExit(update_graph(force=force_flag))


if __name__ == "__main__":
    main()
