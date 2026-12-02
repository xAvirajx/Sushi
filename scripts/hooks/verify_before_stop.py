"""Targeted Stop-hook verifier: returns exit 2 with last 40 stderr lines on failure."""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
TAIL_LINES = 40


def _parse_command(raw_cmd: str) -> list[str]:
    """Split a command string for shell=False execution, preserving Windows backslashes."""
    posix = os.name != "nt"
    parts = shlex.split(raw_cmd, posix=posix)
    if not posix:
        cleaned: list[str] = []
        for token in parts:
            if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'"):
                cleaned.append(token[1:-1])
            else:
                cleaned.append(token)
        return cleaned
    return parts


def _run_step(cmd: list[str], *, env: dict[str, str]) -> tuple[int, str]:
    """Execute one verification command with shell=False and return (code, combined_output)."""
    proc = subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        env=env,
        shell=False,
        capture_output=True,
        text=True,
        check=False,
    )
    combined = "\n".join(part for part in (proc.stdout.strip(), proc.stderr.strip()) if part)
    return proc.returncode, combined


def main(argv: list[str] | None = None) -> int:
    """Run targeted lint + fast tests; return 0 on pass or 2 with tail stderr on failure."""
    parser = argparse.ArgumentParser(description="Project Sushi Stop-hook verifier.")
    parser.add_argument(
        "--lint-cmd",
        default=os.environ.get("SUSHI_STOP_LINT_CMD", "uv run ruff check ."),
    )
    parser.add_argument(
        "--test-cmd",
        default=os.environ.get("SUSHI_STOP_TEST_CMD", "uv run pytest -q"),
    )
    args = parser.parse_args(argv)

    if not sys.stdin.isatty():
        _ = sys.stdin.read()

    env = dict(os.environ)
    env.setdefault("NO_PROXY", "127.0.0.1,localhost")
    env.setdefault("no_proxy", env["NO_PROXY"])

    for label, raw_cmd in (("lint", args.lint_cmd), ("test", args.test_cmd)):
        if not raw_cmd.strip():
            continue
        cmd = _parse_command(raw_cmd)
        code, output = _run_step(cmd, env=env)
        if code != 0:
            lines = output.splitlines()
            tail = "\n".join(lines[-TAIL_LINES:]) if lines else "(no output)"
            print(
                f"verify_before_stop: {label} failed (exit {code}). Last {TAIL_LINES} lines:\n"
                f"{tail}",
                file=sys.stderr,
            )
            return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
