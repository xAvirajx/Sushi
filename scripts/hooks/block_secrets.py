"""PreToolUse deterministic secret-access blocker (stdlib only, fail-closed)."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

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

MUTATING_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "replace_file_content",
        "multi_replace_file_content",
    }
)
PROTECTED_ROOT_WRITE_PREFIXES = frozenset({"skills", "config", "data"})
PROTECTED_IMMUTABLE_FILES = frozenset(
    {"memory.md", "agents.md", "claude.md", "soul.md", "user.md", "user.md.template"}
)

ALLOWED_DOTENV_NAMES = frozenset({".env.example"})

DOTENV_RE = re.compile(
    r"(?:^|[\s\"'`=;,/\\({\[])(\.env(?:rc|\.[A-Za-z0-9_.-]+)?\.?)(?=$|[\s\"'`;,:/\\)}\]])",
    re.IGNORECASE,
)
SENSITIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        ".git/ internals",
        re.compile(r"(?:^|[\s\"'`=;,/\\({\[])\.git(?:[/\\]|$)", re.IGNORECASE),
    ),
    (
        ".ssh/ directory",
        re.compile(r"(?:^|[\s\"'`=;,/\\({\[])\.ssh(?:[/\\]|$)", re.IGNORECASE),
    ),
    (
        ".aws/ directory",
        re.compile(r"(?:^|[\s\"'`=;,/\\({\[])\.aws(?:[/\\]|$)", re.IGNORECASE),
    ),
    (
        "secrets/ directory",
        re.compile(r"(?:^|[\s\"'`=;,/\\({\[])secrets[/\\]", re.IGNORECASE),
    ),
    (
        "runtime SQLite DB (sushi.db*)",
        re.compile(
            r"(?:^|[\s\"'`=;,/\\({\[])sushi\.db(?:-(?:wal|shm|journal))?(?=$|[\s\"'`;,:/\\)}\]])",
            re.IGNORECASE,
        ),
    ),
    (
        "runtime user profile (data/USER.md)",
        re.compile(
            r"(?:^|[\s\"'`=;,/\\({\[])data[/\\]user\.md(?=$|[\s\"'`;,:/\\)}\]])",
            re.IGNORECASE,
        ),
    ),
    (
        "SSH private key",
        re.compile(
            r"(?:^|[\s\"'`=;,/\\({\[])id_(?:rsa|ed25519|ecdsa|dsa)"
            r"(?:\.(?:ppk|pem|key))?(?=$|[\s\"'`;,:/\\)}\]])",
            re.IGNORECASE,
        ),
    ),
    (
        "private key/certificate file",
        re.compile(
            r"(?:^|[\s\"'`=;,/\\({\[])[^\s\"'`;,/\\({\[]+\.(?:pem|key|p12|pfx|jks|kdbx)"
            r"(?=$|[\s\"'`;,:/\\)}\]])",
            re.IGNORECASE,
        ),
    ),
    (
        "credentials/secrets file",
        re.compile(
            r"(?:^|[\s\"'`=;,/\\({\[])(?:credentials|secrets?|tokens?|auth)\.json"
            r"(?=$|[\s\"'`;,:/\\)}\]])",
            re.IGNORECASE,
        ),
    ),
    (
        "service account JSON",
        re.compile(
            r"(?:^|[\s\"'`=;,/\\({\[])service[-_]?account[^\s\"'`;,/\\)}\]]*\.json"
            r"(?=$|[\s\"'`;,:/\\)}\]])",
            re.IGNORECASE,
        ),
    ),
    (
        "package/netrc credential file",
        re.compile(
            r"(?:^|[\s\"'`=;,/\\({\[])(?:\.(?:npmrc|pypirc|netrc)|_netrc)"
            r"(?=$|[\s\"'`;,:/\\)}\]])",
            re.IGNORECASE,
        ),
    ),
)
_ARCHIVE_RE = re.compile(r"sushi-v1-archive", re.IGNORECASE)
_DESTRUCTIVE_CMD_RE = re.compile(
    r"(?:^|[\s;|&])(?:rm|del|erase|rmdir|rd|mv|move|ren|rename|copy|cp|"
    r"remove-item|move-item|rename-item|copy-item|cpi|new-item|ni|mkdir|md|"
    r"set-content|add-content|out-file|clear-content|tee)\b",
    re.IGNORECASE,
)
_ARCHIVE_REDIRECT_RE = re.compile(
    r"(?:>>?|\d>>?)\s*[\"']?[^\s;|&]*sushi-v1-archive",
    re.IGNORECASE,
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


def _normalize_repo_rel_parts(raw_path: str) -> tuple[str, ...]:
    cleaned = raw_path.strip().strip("\"'`").replace("\\", "/")
    if not cleaned:
        return ()
    try:
        cand = Path(cleaned)
        repo_resolved = REPO_ROOT.resolve(strict=False)
        resolved = (
            cand if cand.is_absolute() else (repo_resolved / cand)
        ).resolve(strict=False)
        rel = resolved.relative_to(repo_resolved)
        return tuple(p.lower() for p in rel.parts)
    except (ValueError, OSError):
        pass
    stack: list[str] = []
    for part in cleaned.split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            if stack:
                stack.pop()
            continue
        stack.append(part.lower())
    return tuple(stack)


def _find_secret_violation(text: str, *, tool_name: str = "") -> str | None:
    """Return a short violation reason if *text* references a blocked secret, else None."""
    for match in DOTENV_RE.finditer(text):
        token = match.group(1)
        if token.lower() not in ALLOWED_DOTENV_NAMES:
            return f"secret env file '{token}'"

    for label, pattern in SENSITIVE_PATTERNS:
        if pattern.search(text):
            return label

    tool_low = tool_name.strip().lower()
    if tool_low in MUTATING_TOOLS:
        if _ARCHIVE_RE.search(text):
            return "read-only archive 'sushi-v1-archive'"
        parts = _normalize_repo_rel_parts(text)
        if parts and parts[0] in PROTECTED_ROOT_WRITE_PREFIXES:
            return f"protected prefix '{parts[0]}/'"
        if parts and parts[-1] in PROTECTED_IMMUTABLE_FILES and parts[0] != "tests":
            return f"protected immutable file '{parts[-1]}'"
    elif (
        tool_low == "run_command"
        and _ARCHIVE_RE.search(text)
        and (_DESTRUCTIVE_CMD_RE.search(text) or _ARCHIVE_REDIRECT_RE.search(text))
    ):
        return "destructive access to read-only archive 'sushi-v1-archive'"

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

    tool_name = str(payload.get("tool_name") or payload.get("tool") or "")
    targeted, all_strs = _collect_strings(payload)
    candidates = targeted if targeted else all_strs

    for text in candidates:
        violation = _find_secret_violation(text, tool_name=tool_name)
        if violation is not None:
            print(
                f"block_secrets: blocked tool access referencing {violation}.",
                file=sys.stderr,
            )
            return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
