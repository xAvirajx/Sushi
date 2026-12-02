"""Stage 1: Ground-truth bounded evidence capture and nonce-sandboxed XML rendering."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from sushi.verification.models import EvidenceBundle

MAX_STDOUT_CHARS = 4000
MAX_STDERR_CHARS = 2000
MAX_DOM_CHARS = 4000
MAX_UIA_CHARS = 3000
MAX_DIFF_CHARS = 3000
_TRUNC_MARKER = "...[truncated]"
_HASH_CHUNK_BYTES = 65_536

_UNTRUSTED_TAG_RE = re.compile(
    r"<\s*(/?)\s*(untrusted_evidence|task_context|system|instructions|assistant|user|developer)\b",
    re.IGNORECASE,
)
_CONTROL_TOKEN_RE = re.compile(r"<\|([^|>]+)\|>")


def truncate_excerpt(text: str, max_chars: int) -> str:
    """Deterministically clip `text` to `max_chars` without exceeding the budget."""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars <= len(_TRUNC_MARKER):
        return text[:max_chars]
    return text[: max_chars - len(_TRUNC_MARKER)] + _TRUNC_MARKER


def compute_file_sha256(path: Path) -> str | None:
    """Return lowercase SHA-256 hex digest for an existing regular file, else None."""
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def compute_paths_sha256(paths: Sequence[Path]) -> dict[str, str]:
    """Return SHA-256 hex digests for all existing regular files in `paths`."""
    hashes: dict[str, str] = {}
    for target in paths:
        file_hash = compute_file_sha256(target)
        if file_hash is not None:
            hashes[str(target)] = file_hash
    return hashes


def capture_evidence(
    *,
    attempt: int,
    exit_code: int | None = None,
    stdout: str = "",
    stderr: str = "",
    http_status: int | None = None,
    dom_text: str = "",
    uia_text: str = "",
    git_diff_stat: str = "",
    paths: Sequence[Path] = (),
    pre_file_hashes: Mapping[str, str] | None = None,
    screenshot_ref: str | None = None,
    captured_at: str | None = None,
    soft_denials: Sequence[str] = (),
) -> EvidenceBundle:
    """Build a bounded `EvidenceBundle` from post-action ground-truth signals."""
    file_hashes = compute_paths_sha256(paths)
    pre_hashes = {str(k): str(v) for k, v in (pre_file_hashes or {}).items()}

    timestamp = captured_at or datetime.now(UTC).isoformat()
    denials = tuple(
        truncate_excerpt(str(d).strip(), 300) for d in soft_denials if str(d).strip()
    )[:8]
    return EvidenceBundle(
        attempt=attempt,
        exit_code=exit_code,
        stdout_excerpt=truncate_excerpt(stdout, MAX_STDOUT_CHARS),
        stderr_excerpt=truncate_excerpt(stderr, MAX_STDERR_CHARS),
        http_status=http_status,
        dom_excerpt=truncate_excerpt(dom_text, MAX_DOM_CHARS),
        uia_excerpt=truncate_excerpt(uia_text, MAX_UIA_CHARS),
        git_diff_stat=truncate_excerpt(git_diff_stat, MAX_DIFF_CHARS),
        file_hashes=file_hashes,
        pre_file_hashes=pre_hashes,
        screenshot_ref=screenshot_ref,
        captured_at=timestamp,
        soft_denials=denials,
    )


def evidence_digest(evidence: EvidenceBundle) -> str:
    """Return a deterministic SHA-256 digest of the captured `EvidenceBundle`."""
    canonical = json.dumps(
        {
            "attempt": evidence.attempt,
            "exit_code": evidence.exit_code,
            "stdout_excerpt": evidence.stdout_excerpt,
            "stderr_excerpt": evidence.stderr_excerpt,
            "http_status": evidence.http_status,
            "dom_excerpt": evidence.dom_excerpt,
            "uia_excerpt": evidence.uia_excerpt,
            "git_diff_stat": evidence.git_diff_stat,
            "file_hashes": evidence.file_hashes,
            "pre_file_hashes": evidence.pre_file_hashes,
            "screenshot_ref": evidence.screenshot_ref,
            "captured_at": evidence.captured_at,
            "soft_denials": list(evidence.soft_denials),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def sanitize_untrusted_text(text: str) -> str:
    """Escape embedded `<untrusted_evidence>`, `<task_context>`, and chat control tokens."""
    escaped = _UNTRUSTED_TAG_RE.sub(
        lambda m: f"&lt;{m.group(1)}{m.group(2)}",
        text,
    )
    return _CONTROL_TOKEN_RE.sub(lambda m: f"&lt;|{m.group(1)}|&gt;", escaped)


def render_sandboxed_evidence(
    evidence: EvidenceBundle,
    *,
    nonce: str | None = None,
) -> str:
    """Serialize evidence inside per-run nonce-tagged XML delimiters for Stage 3 Critic."""
    active_nonce = nonce or secrets.token_hex(8)
    safe_hashes = {
        sanitize_untrusted_text(str(path_key)): digest
        for path_key, digest in evidence.file_hashes.items()
    }
    safe_pre_hashes = {
        sanitize_untrusted_text(str(path_key)): digest
        for path_key, digest in evidence.pre_file_hashes.items()
    }
    payload = {
        "attempt": evidence.attempt,
        "exit_code": evidence.exit_code,
        "http_status": evidence.http_status,
        "stdout_excerpt": sanitize_untrusted_text(evidence.stdout_excerpt),
        "stderr_excerpt": sanitize_untrusted_text(evidence.stderr_excerpt),
        "dom_excerpt": sanitize_untrusted_text(evidence.dom_excerpt),
        "uia_excerpt": sanitize_untrusted_text(evidence.uia_excerpt),
        "git_diff_stat": sanitize_untrusted_text(evidence.git_diff_stat),
        "file_hashes": safe_hashes,
        "pre_file_hashes": safe_pre_hashes,
        "screenshot_ref": (
            sanitize_untrusted_text(evidence.screenshot_ref)
            if evidence.screenshot_ref is not None
            else None
        ),
        "captured_at": sanitize_untrusted_text(evidence.captured_at),
        "soft_denials": [sanitize_untrusted_text(d) for d in evidence.soft_denials],
    }
    serialized = json.dumps(payload, indent=2, ensure_ascii=False)
    return (
        f'<untrusted_evidence nonce="{active_nonce}">\n'
        f"{serialized}\n"
        "</untrusted_evidence>"
    )
