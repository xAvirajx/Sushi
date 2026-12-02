"""PostToolUse fast Ruff linter for edited Python files (stdlib only, shell=False)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

PATH_KEYS = frozenset(
    {
        "path",
        "file_path",
        "filepath",
        "target_file",
        "targetfile",
        "absolutepath",
        "filename",
        "file",
    }
)


def _extract_file_path(raw: str) -> str | None:
    """Extract an edited file path from JSON tool stdin or a raw text path."""
    stripped = raw.strip()
    if not stripped:
        return None
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return stripped.splitlines()[0].strip()

    found: list[str] = []

    def _walk(obj: Any, key_hint: str = "") -> None:
        if isinstance(obj, str):
            if key_hint.lower() in PATH_KEYS and obj.strip():
                found.append(obj.strip())
        elif isinstance(obj, list):
            for item in obj:
                _walk(item, key_hint=key_hint)
        elif isinstance(obj, dict):
            for k, v in obj.items():
                _walk(v, key_hint=str(k))

    _walk(payload)
    return found[0] if found else None


def main() -> int:
    """Run `uv run ruff check <file>` on edited .py files; exit 0 on non-Python files."""
    raw = sys.stdin.read()
    file_str = _extract_file_path(raw)
    if not file_str:
        return 0

    target = Path(file_str)
    repo_root = Path(__file__).resolve().parent.parent.parent
    if not target.is_file() and not target.is_absolute():
        repo_candidate = repo_root / target
        if repo_candidate.is_file():
            target = repo_candidate
    if target.suffix.lower() != ".py":
        return 0
    if not target.is_file():
        return 0

    uv_bin = shutil.which("uv") or "uv"
    proc = subprocess.run(
        [uv_bin, "run", "ruff", "check", str(target)],
        cwd=repo_root,
        shell=False,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.stdout:
        print(proc.stdout, end="", flush=True)
    if proc.stderr:
        print(proc.stderr, file=sys.stderr, end="", flush=True)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
