"""Stage 1: Ground-truth bounded evidence capture and nonce-sandboxed XML rendering."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sushi.verification.collectors import (
    DirectoryDiffEvidence as DirectoryDiffEvidence,
)
from sushi.verification.collectors import (
    HttpReceiptEvidence as HttpReceiptEvidence,
)
from sushi.verification.collectors import (
    PdfEvidence as PdfEvidence,
)
from sushi.verification.collectors import (
    XlsxEvidence as XlsxEvidence,
)
from sushi.verification.collectors import (
    collect_directory_diff as collect_directory_diff,
)
from sushi.verification.collectors import (
    collect_http_receipt as collect_http_receipt,
)
from sushi.verification.collectors import (
    collect_pdf_evidence as collect_pdf_evidence,
)
from sushi.verification.collectors import (
    collect_xlsx_evidence as collect_xlsx_evidence,
)
from sushi.verification.collectors import (
    snapshot_directory as snapshot_directory,
)
from sushi.verification.collectors import (
    verify_http_receipt as verify_http_receipt,
)
from sushi.verification.models import EvidenceBundle

MAX_STDOUT_CHARS = 4000
MAX_STDERR_CHARS = 2000
MAX_DOM_CHARS = 4000
MAX_UIA_CHARS = 3000
MAX_DIFF_CHARS = 3000
_TRUNC_MARKER = "...[truncated]"
_HASH_CHUNK_BYTES = 65_536

_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
_UNTRUSTED_TAG_RE = re.compile(
    r"<\s*(/?)\s*(untrusted_evidence|untrusted_dom|task_context|tool_result|dynamic_context|"
    r"function_calls|system|instructions|assistant|user|developer)\b",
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
    ocr_text: str = "",
    git_diff_stat: str = "",
    paths: Sequence[Path] = (),
    pre_file_hashes: Mapping[str, str] | None = None,
    screenshot_ref: str | None = None,
    after_screenshot_ref: str | None = None,
    captured_at: str | None = None,
    soft_denials: Sequence[str] = (),
    collector_reports: Sequence[Mapping[str, Any]] = (),
    collector_errors: Sequence[str] = (),
) -> EvidenceBundle:
    """Build a bounded `EvidenceBundle` from post-action ground-truth signals."""
    file_hashes = compute_paths_sha256(paths)
    pre_hashes = {str(k): str(v) for k, v in (pre_file_hashes or {}).items()}

    timestamp = captured_at or datetime.now(UTC).isoformat()
    denials = tuple(
        truncate_excerpt(str(d).strip(), 300) for d in soft_denials if str(d).strip()
    )[:8]
    reports = tuple(dict(r) for r in collector_reports)[:12]
    c_errors = tuple(
        truncate_excerpt(str(e).strip(), 300) for e in collector_errors if str(e).strip()
    )[:16]
    return EvidenceBundle(
        attempt=attempt,
        exit_code=exit_code,
        stdout_excerpt=truncate_excerpt(stdout, MAX_STDOUT_CHARS),
        stderr_excerpt=truncate_excerpt(stderr, MAX_STDERR_CHARS),
        http_status=http_status,
        dom_excerpt=truncate_excerpt(dom_text, MAX_DOM_CHARS),
        uia_excerpt=truncate_excerpt(uia_text, MAX_UIA_CHARS),
        ocr_excerpt=truncate_excerpt(ocr_text, MAX_UIA_CHARS),
        git_diff_stat=truncate_excerpt(git_diff_stat, MAX_DIFF_CHARS),
        file_hashes=file_hashes,
        pre_file_hashes=pre_hashes,
        screenshot_ref=screenshot_ref,
        after_screenshot_ref=after_screenshot_ref,
        captured_at=timestamp,
        soft_denials=denials,
        collector_reports=reports,
        collector_errors=c_errors,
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
            "ocr_excerpt": evidence.ocr_excerpt,
            "git_diff_stat": evidence.git_diff_stat,
            "file_hashes": evidence.file_hashes,
            "pre_file_hashes": evidence.pre_file_hashes,
            "screenshot_ref": evidence.screenshot_ref,
            "after_screenshot_ref": evidence.after_screenshot_ref,
            "captured_at": evidence.captured_at,
            "soft_denials": list(evidence.soft_denials),
            "collector_reports": list(evidence.collector_reports),
            "collector_errors": list(evidence.collector_errors),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def sanitize_untrusted_text(text: str) -> str:
    """Strip zero-width obfuscation & escape embedded delimiter/control tags."""
    cleaned = _ZERO_WIDTH_RE.sub("", text)
    escaped = _UNTRUSTED_TAG_RE.sub(
        lambda m: f"&lt;{m.group(1)}{m.group(2)}",
        cleaned,
    )
    return _CONTROL_TOKEN_RE.sub(lambda m: f"&lt;|{m.group(1)}|&gt;", escaped)


def _sanitize_nested(value: Any) -> Any:
    if isinstance(value, str):
        return sanitize_untrusted_text(value)
    if isinstance(value, Mapping):
        return {sanitize_untrusted_text(str(k)): _sanitize_nested(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_nested(item) for item in value]
    return value


sanitize_untrusted_value = _sanitize_nested


def wrap_untrusted_block(
    source: str,
    raw_text: str,
    *,
    nonce: str | None = None,
    max_chars: int = MAX_DOM_CHARS,
) -> str:
    """Wrap scraped DOM/PDF/email/OCR text in nonce-delimited tags neutralizing injections."""
    active_nonce = nonce or secrets.token_hex(8)
    safe_source = re.sub(r"[^a-zA-Z0-9_.-]+", "_", source.strip() or "external")[:32]
    sanitized = sanitize_untrusted_text(truncate_excerpt(raw_text, max_chars))
    return (
        f'<untrusted_evidence nonce="{active_nonce}" source="{safe_source}">\n'
        f"{sanitized}\n"
        "</untrusted_evidence>"
    )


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
        "ocr_excerpt": sanitize_untrusted_text(evidence.ocr_excerpt),
        "git_diff_stat": sanitize_untrusted_text(evidence.git_diff_stat),
        "file_hashes": safe_hashes,
        "pre_file_hashes": safe_pre_hashes,
        "screenshot_ref": (
            sanitize_untrusted_text(evidence.screenshot_ref)
            if evidence.screenshot_ref is not None
            else None
        ),
        "after_screenshot_ref": (
            sanitize_untrusted_text(evidence.after_screenshot_ref)
            if evidence.after_screenshot_ref is not None
            else None
        ),
        "captured_at": sanitize_untrusted_text(evidence.captured_at),
        "soft_denials": [sanitize_untrusted_text(d) for d in evidence.soft_denials],
        "collector_reports": [_sanitize_nested(r) for r in evidence.collector_reports],
        "collector_errors": [sanitize_untrusted_text(e) for e in evidence.collector_errors],
    }
    serialized = json.dumps(payload, indent=2, ensure_ascii=False)
    return (
        f'<untrusted_evidence nonce="{active_nonce}">\n'
        f"{serialized}\n"
        "</untrusted_evidence>"
    )
