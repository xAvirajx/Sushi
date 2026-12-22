"""Canonical Windows path-jail, protected-prefix, and symlink/junction/8.3 guards."""

from __future__ import annotations

import ctypes
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path

_IS_WIN = sys.platform == "win32"

PROTECTED_PATH_PREFIXES: tuple[str, ...] = (".env", ".git", "skills", "config", "data", ".ssh")
DEFAULT_PROTECTED_ABSOLUTE_PREFIXES: tuple[str, ...] = (r"D:\sushi-v1-archive",)
_EXTRA_PROTECTED_PREFIXES: tuple[str, ...] = ()
PROTECTED_PREFIX_SEGMENTS: frozenset[str] = frozenset(PROTECTED_PATH_PREFIXES)
PROTECTED_ANY_SEGMENTS: frozenset[str] = frozenset({".git", ".ssh", "skills"})
PROTECTED_FILENAMES_NORM: frozenset[str] = frozenset(
    {
        "soul.md",
        "user.md",
        "user.md.template",
        "lessons.md",
        "memory.md",
        "agents.md",
        "claude.md",
        "sushi.db",
        "sushi.db-wal",
        "sushi.db-shm",
        "id_rsa",
        "id_ed25519",
    }
)
RESERVED_WIN_DEVICES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "CONIN$",
        "CONOUT$",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
ILLEGAL_WIN_SEGMENT_CHARS: frozenset[str] = frozenset('<>:"|?*/\\')

_WIN_8_3_RE = re.compile(r"^([^~]+)~\d+(?:\.([^.]*))?$")
_PROTECTED_8_3_STEMS: tuple[tuple[str, str], ...] = (
    ("env", ""),
    ("git", ""),
    ("ssh", ""),
    ("skills", ""),
    ("config", ""),
    ("data", ""),
    ("soul", "md"),
    ("user", "md"),
    ("usermd", ""),
    ("lessons", "md"),
    ("memory", "md"),
    ("agents", "md"),
    ("claude", "md"),
    ("sushi", "db"),
    ("sushidb", ""),
    ("id_rsa", ""),
    ("id_ed25519", ""),
)


class PathJailViolation(ValueError):
    """Structured violation raised by canonical path-jail checks."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def normalize_win_segment(segment: str) -> str:
    """Strip NTFS ADS streams and trailing dots/spaces before case-insensitive checks."""
    base = segment.split(":", 1)[0]
    return base.rstrip(". ").lower()


def is_windows_8_3_short_name(segment: str) -> bool:
    """Return True if `segment` has a Windows 8.3 short-name tilde suffix (`NAME~1`)."""
    norm = normalize_win_segment(segment)
    return bool(norm and _WIN_8_3_RE.fullmatch(norm))


def _is_8_3_protected_alias(norm_segment: str) -> bool:
    match = _WIN_8_3_RE.fullmatch(norm_segment)
    if match is None:
        return False
    prefix = match.group(1).lstrip(".")
    ext = (match.group(2) or "").lower()
    if not prefix:
        return False
    if prefix.startswith("env"):
        return True
    if len(prefix) < 3:
        return False
    for prot_stem, prot_ext in _PROTECTED_8_3_STEMS:
        if (prot_stem.startswith(prefix) or prefix.startswith(prot_stem)) and (
            not ext or not prot_ext or prot_ext.startswith(ext) or ext.startswith(prot_ext)
        ):
            return True
    return False


def _check_protected_parts(raw_parts: Sequence[str]) -> bool:
    if not raw_parts:
        return False
    parts = [normalize_win_segment(p) for p in raw_parts]
    if any(not p for p in parts):
        return True
    if parts[0] in PROTECTED_PREFIX_SEGMENTS:
        return True
    for part in parts:
        if (
            part in PROTECTED_ANY_SEGMENTS
            or part.startswith(".env")
            or _is_8_3_protected_alias(part)
        ):
            return True
    return parts[-1] in PROTECTED_FILENAMES_NORM


def is_protected_relative_path(raw_path: str) -> bool:
    """Return True if a workspace-relative path hits protected prefixes, files, or 8.3 aliases."""
    normalized = raw_path.strip().replace("\\", "/")
    if not normalized:
        return False
    raw_parts = [p for p in normalized.split("/") if p and p != "."]
    return _check_protected_parts(raw_parts)


def _collapse_posix_segments(normalized: str) -> tuple[bool, list[str]]:
    is_abs = normalized.startswith(("/", "~")) or (
        len(normalized) >= 2 and normalized[1] == ":" and normalized[0].isalpha()
    )
    body = normalized
    if len(body) >= 2 and body[1] == ":" and body[0].isalpha():
        body = body[2:]
    resolved: list[str] = []
    for part in body.split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            if resolved and resolved[-1] != "..":
                resolved.pop()
            elif not is_abs:
                resolved.append("..")
        else:
            resolved.append(part)
    return is_abs, resolved


def configure_protected_prefixes(prefixes: Sequence[str]) -> None:
    """Register additional config-driven absolute path prefixes protected from mutation."""
    global _EXTRA_PROTECTED_PREFIXES
    _EXTRA_PROTECTED_PREFIXES = tuple(p.strip() for p in prefixes if p and p.strip())


def get_protected_absolute_prefixes(
    extra_prefixes: Sequence[str] | None = None,
) -> tuple[str, ...]:
    """Return active absolute protected prefixes (defaults + configured extras)."""
    combined = [*DEFAULT_PROTECTED_ABSOLUTE_PREFIXES, *_EXTRA_PROTECTED_PREFIXES]
    if extra_prefixes:
        combined.extend(p.strip() for p in extra_prefixes if p and p.strip())
    return tuple(dict.fromkeys(combined))


def _normalize_abs_for_prefix_compare(raw_path: str) -> str:
    cleaned = raw_path.strip().strip('"').strip("'").replace("/", os.sep)
    if not cleaned:
        return ""
    norm = os.path.normpath(cleaned)
    return os.path.normcase(norm).rstrip("\\/")


def _matches_protected_absolute_prefix(
    raw_path: str, protected_prefixes: Sequence[str] | None = None
) -> bool:
    candidate = _normalize_abs_for_prefix_compare(raw_path)
    if not candidate:
        return False
    for raw_prefix in get_protected_absolute_prefixes(protected_prefixes):
        prefix = _normalize_abs_for_prefix_compare(raw_prefix)
        if not prefix:
            continue
        if candidate == prefix or candidate.startswith(prefix + os.sep):
            return True
        if "/" in candidate and candidate.startswith(prefix + "/"):
            return True
        # Handle Windows drive-letter paths identically on case-insensitive POSIX checks
        cand_low = candidate.replace("\\", "/").lower()
        pref_low = prefix.replace("\\", "/").lower()
        if cand_low == pref_low or cand_low.startswith(pref_low + "/"):
            return True
    return False


def targets_protected_prefix_or_file(
    raw_path: str,
    *,
    protected_prefixes: Sequence[str] | None = None,
) -> bool:
    """Check protected prefixes, filenames, and 8.3 aliases after normalizing `.`/`..`."""
    if _matches_protected_absolute_prefix(raw_path, protected_prefixes):
        return True
    normalized = raw_path.strip().replace("\\", "/")
    if not normalized:
        return False
    is_abs, collapsed = _collapse_posix_segments(normalized)
    if not collapsed:
        return is_abs
    if is_abs:
        norm_parts = [normalize_win_segment(p) for p in collapsed]
        if any(p in PROTECTED_PREFIX_SEGMENTS or _is_8_3_protected_alias(p) for p in norm_parts):
            return True
        return _check_protected_parts(collapsed)

    while collapsed and collapsed[0] == "..":
        collapsed.pop(0)
    return _check_protected_parts(collapsed)


def is_unc_or_device_path(raw: str) -> bool:
    """Return True for UNC (`\\\\server\\share`, `//...`) or Win32 device paths."""
    norm = raw.strip().replace("\\", "/")
    if norm.startswith("//") or norm.startswith("/??/"):
        return True
    drive = Path(raw).drive
    return drive.startswith("\\\\")


def is_symlink_or_junction(path: Path) -> bool:
    """Return True if `path` is a symlink or NTFS junction."""
    if path.is_symlink():
        return True
    is_junction_fn = getattr(os.path, "isjunction", None)
    if callable(is_junction_fn):
        try:
            return bool(is_junction_fn(path))
        except OSError:
            return False
    return False


def expand_windows_short_path(path: Path) -> Path:
    """Expand Windows 8.3 short components on disk via `GetLongPathNameW` when available."""
    if not _IS_WIN:
        return path
    kernel32 = getattr(getattr(ctypes, "windll", None), "kernel32", None)
    get_long = getattr(kernel32, "GetLongPathNameW", None)
    if get_long is None:
        return path

    # Walk up to the longest existing ancestor so missing leaf filenames still benefit
    missing_tail: list[str] = []
    cursor = path
    while not cursor.exists():
        parent = cursor.parent
        if parent == cursor:
            return path
        missing_tail.append(cursor.name)
        cursor = parent

    raw_str = str(cursor)
    buf_len = int(get_long(raw_str, None, 0))
    if buf_len <= 0:
        return path
    buf = ctypes.create_unicode_buffer(buf_len)
    written = int(get_long(raw_str, buf, buf_len))
    if written <= 0 or written >= buf_len:
        return path
    expanded = Path(buf.value)
    for seg in reversed(missing_tail):
        expanded = expanded / seg
    return expanded


def validate_workspace_segment(name: str, kind: str = "path segment") -> str:
    """Validate a single relative filename/folder segment against Windows path hazards."""
    if not name or (name != "." and name.endswith((".", " "))):
        raise PathJailViolation("INVALID_NAME", f"Invalid {kind} '{name}'.")
    cleaned = name.strip()
    if (
        not cleaned
        or "\x00" in cleaned
        or cleaned in {".", ".."}
        or len(cleaned) > 255
        or cleaned.endswith((".", " "))
        or any(c in ILLEGAL_WIN_SEGMENT_CHARS or ord(c) < 32 for c in cleaned)
        or cleaned.split(":", 1)[0].rstrip(". ").split(".", 1)[0].upper() in RESERVED_WIN_DEVICES
        or is_windows_8_3_short_name(cleaned)
    ):
        raise PathJailViolation("INVALID_NAME", f"Invalid {kind} '{name}'.")
    return cleaned


def _relative_segments_for_8_3_check(
    raw_path: Path, workspace_root: Path | None
) -> Sequence[str]:
    if not raw_path.is_absolute():
        return raw_path.parts
    if workspace_root is None:
        return raw_path.parts[1:] if raw_path.anchor else raw_path.parts
    raw_exp = raw_path.expanduser()
    ws_exp = workspace_root.expanduser()
    try:
        return raw_exp.relative_to(ws_exp).parts
    except ValueError:
        raw_norm = str(raw_exp).replace("\\", "/").rstrip("/")
        ws_norm = str(ws_exp).replace("\\", "/").rstrip("/")
        if raw_norm.lower() == ws_norm.lower():
            return ()
        if raw_norm.lower().startswith(ws_norm.lower() + "/"):
            tail = raw_norm[len(ws_norm) + 1 :]
            return tuple(seg for seg in tail.split("/") if seg)
        try:
            exp_raw = expand_windows_short_path(raw_exp).resolve(strict=False)
            exp_ws = expand_windows_short_path(ws_exp).resolve(strict=False)
            return exp_raw.relative_to(exp_ws).parts
        except ValueError:
            return ()


def check_windows_path_hygiene(
    raw_path: Path,
    raw_label: Path | str,
    *,
    workspace_root: Path | None = None,
) -> None:
    """Reject NUL, UNC/device roots, drive-relative, `..`, ADS `:`, trailing dots, devices, 8.3."""
    raw_str = str(raw_label)
    if "\x00" in raw_str:
        raise PathJailViolation("INVALID_NAME", f"Path '{raw_label}' contains disallowed NUL byte.")
    if is_unc_or_device_path(raw_str):
        raise PathJailViolation(
            "WORKSPACE_ESCAPE",
            f"UNC or Win32 device path '{raw_label}' is disallowed outside workspace jail.",
        )
    if raw_path.drive and not raw_path.is_absolute():
        raise PathJailViolation(
            "WORKSPACE_ESCAPE",
            f"Drive-relative path '{raw_label}' is disallowed outside explicit workspace jail.",
        )
    parts = raw_path.parts[1:] if raw_path.anchor else raw_path.parts
    norm_body = raw_str.replace("\\", "/")
    if len(norm_body) >= 2 and norm_body[1] == ":" and norm_body[0].isalpha():
        norm_body = norm_body[2:]
    extra_parts = [p for p in norm_body.split("/") if p]
    for part in dict.fromkeys((*parts, *extra_parts)):
        if part == "..":
            raise PathJailViolation(
                "WORKSPACE_ESCAPE",
                f"Path '{raw_label}' contains disallowed '..' traversal.",
            )
        if ":" in part:
            raise PathJailViolation(
                "INVALID_NAME",
                f"Path '{raw_label}' contains disallowed alternate data stream ':'.",
            )
        if part != "." and part.endswith((" ", ".")):
            raise PathJailViolation(
                "INVALID_NAME",
                f"Path '{raw_label}' contains disallowed trailing space or dot.",
            )
        device_stem = part.split(":", 1)[0].rstrip(". ").split(".", 1)[0].upper()
        if device_stem in RESERVED_WIN_DEVICES:
            raise PathJailViolation(
                "INVALID_NAME",
                f"Path '{raw_label}' contains disallowed Windows reserved device '{part}'.",
            )

    for rel_part in _relative_segments_for_8_3_check(raw_path, workspace_root):
        for seg in rel_part.replace("\\", "/").split("/"):
            if seg in {"", "."}:
                continue
            if is_windows_8_3_short_name(seg):
                raise PathJailViolation(
                    "INVALID_NAME",
                    f"Path '{raw_label}' uses disallowed Windows 8.3 short-name alias '{seg}'.",
                )


def reject_symlink_or_junction_components(
    raw_path: Path, *, root: Path, workspace_root: Path
) -> None:
    """Reject any symlink or NTFS junction component between `root` and `raw_path`."""
    if raw_path.is_absolute():
        cursor = raw_path.expanduser()
        while True:
            if cursor in (workspace_root, root):
                break
            if is_symlink_or_junction(cursor):
                raise PathJailViolation(
                    "WORKSPACE_ESCAPE",
                    f"Symlink or junction component '{cursor}' escapes or bypasses "
                    f"workspace '{root}'.",
                )
            if cursor.resolve(strict=False) == root:
                break
            parent = cursor.parent
            if parent == cursor:
                break
            cursor = parent
        return

    cursor = root
    for seg in raw_path.parts:
        if seg in {"", "."}:
            continue
        cursor = cursor / seg
        if is_symlink_or_junction(cursor):
            raise PathJailViolation(
                "WORKSPACE_ESCAPE",
                f"Symlink or junction component '{cursor}' escapes or bypasses "
                f"workspace '{root}'.",
            )


def resolve_jailed_relative_path(
    workspace_dir: Path,
    raw_rel: str,
    *,
    block_protected: bool = True,
) -> tuple[Path, Path, tuple[str, ...]]:
    """Validate and resolve a strictly workspace-relative path against `workspace_dir`."""
    raw = raw_rel.lstrip()
    if len(raw) >= 2 and raw[0] in {"'", '"', "`"}:
        trimmed = raw.rstrip()
        if trimmed[-1] == raw[0]:
            raw = trimmed[1:-1]
    if (
        not raw
        or raw.startswith(("/", "\\", "~"))
        or (len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha())
        or is_unc_or_device_path(raw)
    ):
        raise PathJailViolation(
            "WORKSPACE_ESCAPE",
            f"Path '{raw_rel}' must be a relative path inside the workspace.",
        )

    raw_parts = [p for p in raw.replace("\\", "/").split("/") if p not in {"", "."}]
    if not raw_parts:
        raise PathJailViolation("INVALID_NAME", "File path cannot be empty.")

    parts = tuple(validate_workspace_segment(seg, "path segment") for seg in raw_parts)
    if block_protected and _check_protected_parts(parts):
        raise PathJailViolation(
            "SENSITIVE_PATH",
            f"Refusing to access protected path '{'/'.join(parts)}'.",
        )

    raw_ws = workspace_dir.expanduser()
    if is_symlink_or_junction(raw_ws):
        raise PathJailViolation(
            "WORKSPACE_ESCAPE",
            f"Refusing to operate through symlink/junction workspace '{raw_ws}'.",
        )

    root = expand_windows_short_path(raw_ws).resolve(strict=False)
    reject_symlink_or_junction_components(Path(*parts), root=root, workspace_root=workspace_dir)

    candidate = expand_windows_short_path(root.joinpath(*parts)).resolve(strict=False)
    try:
        rel_resolved = candidate.relative_to(root)
    except ValueError as exc:
        raise PathJailViolation(
            "WORKSPACE_ESCAPE",
            f"Resolved path '{candidate}' escapes workspace '{root}'.",
        ) from exc

    if block_protected and _check_protected_parts(rel_resolved.parts):
        raise PathJailViolation(
            "SENSITIVE_PATH",
            f"Refusing to access protected path '{rel_resolved.as_posix()}'.",
        )
    return root, candidate, parts
