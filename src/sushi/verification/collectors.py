"""Lazy-imported non-code evidence collectors (.xlsx, .pdf, directory diff, HTTP receipts)."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_EXCEL_ERROR_TOKENS: tuple[str, ...] = (
    "#REF!",
    "#VALUE!",
    "#NAME?",
    "#DIV/0!",
    "#N/A",
    "#NUM!",
    "#NULL!",
)
_HASH_CHUNK_BYTES = 65_536
_MAX_PREVIEW_CHARS = 4000


@dataclass(frozen=True, slots=True)
class XlsxEvidence:
    """Ground-truth spreadsheet validation evidence (`openpyxl` lazy-imported)."""

    path: str
    ok: bool
    sheet_names: tuple[str, ...]
    formula_errors: tuple[str, ...] = ()
    text_excerpt: str = ""


@dataclass(frozen=True, slots=True)
class PdfEvidence:
    """Ground-truth PDF extraction evidence (`pypdf` lazy-imported)."""

    path: str
    ok: bool
    page_count: int
    char_count: int
    has_text: bool
    text_excerpt: str = ""


@dataclass(frozen=True, slots=True)
class DirectoryDiffEvidence:
    """Deterministic file creation/modification/deletion diff with byte counts."""

    root: str
    created: tuple[str, ...] = ()
    modified: tuple[str, ...] = ()
    deleted: tuple[str, ...] = ()
    created_bytes: int = 0
    modified_bytes: int = 0
    deleted_bytes: int = 0
    file_hashes: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class HttpReceiptEvidence:
    """External API / message send HTTP status and returned receipt ID proof."""

    ok: bool
    status_code: int
    receipt_id: str = ""
    error: str = ""
    body_excerpt: str = ""


def _clip(text: str, max_chars: int = _MAX_PREVIEW_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max(0, max_chars - 14)] + "...[truncated]"


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _scan_workbook_cells(
    wb: Any,
    *,
    seen_errors: set[str],
    preview_parts: list[str],
    collect_preview: bool,
) -> tuple[str, ...]:
    sheets = tuple(str(name) for name in wb.sheetnames)
    for sheet_name in sheets:
        ws = wb[sheet_name]
        for row in ws.iter_rows(values_only=False):
            row_vals: list[str] = []
            for cell in row:
                val = cell.value
                if val is None:
                    continue
                val_str = str(val).strip()
                if not val_str:
                    continue
                upper = val_str.upper()
                for token in _EXCEL_ERROR_TOKENS:
                    if token in upper:
                        seen_errors.add(f"{sheet_name}!{cell.coordinate}: {val_str}")
                        break
                if collect_preview and len(preview_parts) < 40:
                    row_vals.append(val_str[:120])
            if collect_preview and row_vals and len(preview_parts) < 40:
                preview_parts.append(f"[{sheet_name}] " + " | ".join(row_vals))
    return sheets


def collect_xlsx_evidence(path: Path | str) -> XlsxEvidence:
    """Inspect an `.xlsx` workbook via lazy `openpyxl` for Excel formula/cached errors."""
    import openpyxl

    target = Path(path)
    if not target.is_file():
        return XlsxEvidence(
            path=str(target),
            ok=False,
            sheet_names=(),
            formula_errors=(f"Missing workbook: {target}",),
        )

    seen_errors: set[str] = set()
    preview_parts: list[str] = []
    sheets: tuple[str, ...] = ()

    wb_vals = None
    wb_formulas = None
    try:
        wb_vals = openpyxl.load_workbook(target, data_only=True, read_only=True)
        sheets = _scan_workbook_cells(
            wb_vals,
            seen_errors=seen_errors,
            preview_parts=preview_parts,
            collect_preview=True,
        )
        wb_formulas = openpyxl.load_workbook(target, data_only=False, read_only=True)
        _scan_workbook_cells(
            wb_formulas,
            seen_errors=seen_errors,
            preview_parts=preview_parts,
            collect_preview=False,
        )
    except Exception as exc:
        logger.warning("collectors.xlsx_failed path=%s err=%s", target, exc)
        return XlsxEvidence(
            path=str(target),
            ok=False,
            sheet_names=sheets,
            formula_errors=(f"XLSX parse error: {exc}",),
        )
    finally:
        if wb_vals is not None:
            wb_vals.close()
        if wb_formulas is not None:
            wb_formulas.close()

    sorted_errors = tuple(sorted(seen_errors))
    return XlsxEvidence(
        path=str(target),
        ok=len(sorted_errors) == 0,
        sheet_names=sheets,
        formula_errors=sorted_errors,
        text_excerpt=_clip("\n".join(preview_parts)),
    )


def collect_pdf_evidence(path: Path | str) -> PdfEvidence:
    """Verify PDF page count and non-empty text extraction via lazy `pypdf`."""
    from pypdf import PdfReader

    target = Path(path)
    if not target.is_file():
        return PdfEvidence(
            path=str(target),
            ok=False,
            page_count=0,
            char_count=0,
            has_text=False,
        )

    try:
        reader = PdfReader(str(target))
        pages = list(reader.pages)
        extracted_parts = [(page.extract_text() or "").strip() for page in pages]
        full_text = "\n".join(part for part in extracted_parts if part)
    except Exception as exc:
        logger.warning("collectors.pdf_failed path=%s err=%s", target, exc)
        return PdfEvidence(
            path=str(target),
            ok=False,
            page_count=0,
            char_count=0,
            has_text=False,
            text_excerpt=f"PDF parse error: {exc}",
        )

    page_count = len(pages)
    non_ws_chars = len("".join(full_text.split()))
    has_text = page_count > 0 and non_ws_chars > 0
    return PdfEvidence(
        path=str(target),
        ok=has_text,
        page_count=page_count,
        char_count=non_ws_chars,
        has_text=has_text,
        text_excerpt=_clip(full_text),
    )


def snapshot_directory(root: Path | str) -> dict[str, tuple[int, str]]:
    """Capture `{rel_posix: (size_bytes, sha256)}` snapshot for regular files under `root`."""
    root_path = Path(root)
    if not root_path.is_dir():
        return {}
    snap: dict[str, tuple[int, str]] = {}
    for entry in sorted(root_path.rglob("*")):
        if entry.is_symlink() or not entry.is_file():
            continue
        rel = entry.relative_to(root_path).as_posix()
        snap[rel] = (int(entry.stat().st_size), _file_sha256(entry))
    return snap


def collect_directory_diff(
    before_snapshot: Mapping[str, tuple[int, str]],
    after_dir: Path | str,
) -> DirectoryDiffEvidence:
    """Compare `before_snapshot` against `after_dir` returning created/modified/deleted & bytes."""
    after_root = Path(after_dir)
    after_snap = snapshot_directory(after_root)

    created: list[str] = []
    modified: list[str] = []
    deleted: list[str] = []
    created_bytes = 0
    modified_bytes = 0
    deleted_bytes = 0

    for rel, (size, digest) in after_snap.items():
        if rel not in before_snapshot:
            created.append(rel)
            created_bytes += size
        else:
            _prev_size, prev_digest = before_snapshot[rel]
            if digest != prev_digest:
                modified.append(rel)
                modified_bytes += size

    for rel, (prev_size, _prev_digest) in before_snapshot.items():
        if rel not in after_snap:
            deleted.append(rel)
            deleted_bytes += prev_size

    return DirectoryDiffEvidence(
        root=str(after_root),
        created=tuple(sorted(created)),
        modified=tuple(sorted(modified)),
        deleted=tuple(sorted(deleted)),
        created_bytes=created_bytes,
        modified_bytes=modified_bytes,
        deleted_bytes=deleted_bytes,
        file_hashes={rel: digest for rel, (_sz, digest) in after_snap.items()},
    )


def _extract_receipt_id(payload: Any, id_keys: Sequence[str]) -> str:
    if isinstance(payload, dict):
        for key in id_keys:
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return str(val)
        for val in payload.values():
            if isinstance(val, (dict, list)):
                nested = _extract_receipt_id(val, id_keys)
                if nested:
                    return nested
    elif isinstance(payload, list):
        for item in payload:
            nested = _extract_receipt_id(item, id_keys)
            if nested:
                return nested
    return ""


def collect_http_receipt(
    response: httpx.Response,
    *,
    expected_status: int = 200,
    id_keys: Sequence[str] = ("id", "message_id", "draft_id", "receipt_id"),
    require_receipt_id: bool = True,
) -> HttpReceiptEvidence:
    """Validate external API/message HTTP status and returned message/draft receipt ID."""
    status = int(response.status_code)
    body_text = _clip(response.text or "", 1000)
    if status != expected_status:
        return HttpReceiptEvidence(
            ok=False,
            status_code=status,
            error=f"Expected HTTP {expected_status}, got {status}.",
            body_excerpt=body_text,
        )

    receipt_id = ""
    try:
        parsed = response.json()
        receipt_id = _extract_receipt_id(parsed, id_keys)
    except ValueError:
        parsed = None

    if require_receipt_id and not receipt_id:
        return HttpReceiptEvidence(
            ok=False,
            status_code=status,
            error=f"HTTP {status} response missing receipt ID ({', '.join(id_keys)}).",
            body_excerpt=body_text,
        )

    return HttpReceiptEvidence(
        ok=True,
        status_code=status,
        receipt_id=receipt_id,
        body_excerpt=body_text,
    )


async def verify_http_receipt(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    expected_status: int = 200,
    require_receipt_id: bool = True,
    **request_kwargs: Any,
) -> HttpReceiptEvidence:
    """Execute an HTTP check via `httpx.AsyncClient` and verify status + receipt ID."""
    try:
        resp = await client.request(method, url, **request_kwargs)
    except httpx.HTTPError as exc:
        return HttpReceiptEvidence(
            ok=False,
            status_code=0,
            error=f"HTTP receipt request failed: {exc}",
        )
    return collect_http_receipt(
        resp,
        expected_status=expected_status,
        require_receipt_id=require_receipt_id,
    )
