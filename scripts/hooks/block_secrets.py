"""PreToolUse deterministic secret-access blocker (stdlib only, fail-closed)."""

from __future__ import annotations

import json
import re
import sys
from typing import Any

TARGET_KEYS = frozenset(
    {
        "path",
        "file_path",
        "filepath",
        "target_file",
        "targetfile",
        "absolutepath",
        "target",
        "filename",
        "file",
        "command",
        "commandline",
        "cmd",
        "args",
    }
)

ALLOWED_DOTENV_NAMES = frozenset({".env.example"})

DOTENV_RE = re.compile(
    r"(?:^|[\s\"'`=;,/\\({\[])(\.env(?:\.[A-Za-z0-9_-]+)*)(?=$|[\s\"'`;,:/\\)}\]])",
    re.IGNORECASE,
)
SENSITIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        ".git/config",
        re.compile(r"(?:^|[\s\"'`=;,/\\])\.git[/\\]config(?=$|[\s\"'`;,:/\\])", re.IGNORECASE),
    ),
    (
        "SSH private key",
        re.compile(
            r"(?:^|[\s\"'`=;,/\\])id_(?:rsa|ed25519|ecdsa|dsa)(?:\.ppk)?(?=$|[\s\"'`;,:/\\])",
            re.IGNORECASE,
        ),
    ),
    (
        "private key/certificate file (.pem/.key)",
        re.compile(
            r"(?:^|[\s\"'`=;,/\\])[^\s\"'`;,/\\]+\.(?:pem|key)(?=$|[\s\"'`;,:/\\])",
            re.IGNORECASE,
        ),
    ),
    (
        "credentials.json",
        re.compile(
            r"(?:^|[\s\"'`=;,/\\])credentials\.json(?=$|[\s\"'`;,:/\\])",
            re.IGNORECASE,
        ),
    ),
)


def _collect_strings(obj: Any, *, key_hint: str = "") -> tuple[list[str], list[str]]:
    """Return (targeted_strings, all_strings) extracted from parsed JSON."""
    targeted: list[str] = []
    all_strs: list[str] = []
    if isinstance(obj, str):
        all_strs.append(obj)
        if key_hint.lower() in TARGET_KEYS:
            targeted.append(obj)
    elif isinstance(obj, list):
        for item in obj:
            sub_t, sub_a = _collect_strings(item, key_hint=key_hint)
            targeted.extend(sub_t)
            all_strs.extend(sub_a)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            sub_t, sub_a = _collect_strings(v, key_hint=str(k))
            targeted.extend(sub_t)
            all_strs.extend(sub_a)
    return targeted, all_strs


def _find_secret_violation(text: str) -> str | None:
    """Return a short violation reason if *text* references a blocked secret, else None."""
    for match in DOTENV_RE.finditer(text):
        token = match.group(1)
        if token.lower() not in ALLOWED_DOTENV_NAMES:
            return f"secret env file '{token}'"

    for label, pattern in SENSITIVE_PATTERNS:
        if pattern.search(text):
            return label

    return None


def main() -> int:
    """Read tool JSON from stdin and exit non-zero if a secret target is referenced."""
    raw = sys.stdin.read()
    if not raw.strip():
        print("block_secrets: empty stdin; failing closed.", file=sys.stderr)
        return 2

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"block_secrets: malformed JSON stdin ({exc.msg}); failing closed.", file=sys.stderr)
        return 2

    if not isinstance(payload, dict):
        print("block_secrets: expected JSON object on stdin; failing closed.", file=sys.stderr)
        return 2

    targeted, all_strs = _collect_strings(payload)
    candidates = targeted if targeted else all_strs

    for text in candidates:
        violation = _find_secret_violation(text)
        if violation is not None:
            print(
                f"block_secrets: blocked tool access referencing {violation}.",
                file=sys.stderr,
            )
            return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
