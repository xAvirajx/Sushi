"""Workspace jail, protected-path denylist, and git dirty-tree safety guards."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from sushi.body.safety import SafetyTier, is_protected_relative_path
from sushi.bridge.models import BridgeSafetyError, DelegationMode, DelegationRequest
from sushi.core.config import BannedModelError, validate_model_allowed

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"
_CREATE_NO_WINDOW = 0x08000000 if _IS_WIN else 0

PROTECTED_PATH_PREFIXES: tuple[str, ...] = (".env", ".git", "skills", "config", "data")
_ALLOWED_EXTRA_FLAGS_WITH_VALUE = frozenset({"--model", "--effort"})
_ALLOWED_EXTRA_BOOL_FLAGS = frozenset({"--disable-slash-commands"})
_ALLOWED_EFFORT_VALUES = frozenset({"low", "medium", "high", "xhigh", "max"})
_RESERVED_WIN_DEVICES = frozenset(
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
_C_ESCAPE_BYTES: dict[str, int] = {
    "a": 7,
    "b": 8,
    "t": 9,
    "n": 10,
    "v": 11,
    "f": 12,
    "r": 13,
    '"': ord('"'),
    "\\": ord("\\"),
}

GitCommandRunner = Callable[[list[str]], tuple[int, str, str]]


@dataclass(frozen=True, slots=True)
class GitState:
    """Snapshot of repository status captured before delegating edits."""

    is_git_repo: bool
    porcelain: str
    dirty_paths: tuple[str, ...]


def _default_git_runner(cmd: list[str]) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
        return (proc.returncode, proc.stdout or "", proc.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("bridge.git_runner_failed cmd=%s err=%s", cmd, exc)
        return (1, "", str(exc))


def _decode_c_escaped_git_path(raw: str) -> str:
    """Decode git C-style backslash/octal escapes inside quoted porcelain paths."""
    out = bytearray()
    idx = 0
    length = len(raw)
    while idx < length:
        ch = raw[idx]
        if ch == "\\" and idx + 1 < length:
            nxt = raw[idx + 1]
            if nxt in _C_ESCAPE_BYTES:
                out.append(_C_ESCAPE_BYTES[nxt])
                idx += 2
                continue
            if idx + 3 < length and all(c in "01234567" for c in raw[idx + 1 : idx + 4]):
                out.append(int(raw[idx + 1 : idx + 4], 8))
                idx += 4
                continue
        out.extend(ch.encode("utf-8"))
        idx += 1
    return out.decode("utf-8", errors="replace")


def _unquote_git_path(raw: str, *, unescape: bool = True) -> str:
    cleaned = raw.strip()
    if unescape and len(cleaned) >= 2 and cleaned[0] == '"' and cleaned[-1] == '"':
        cleaned = _decode_c_escaped_git_path(cleaned[1:-1])
    cleaned = cleaned.replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _normalize_porcelain_entry(
    raw_entry: str, *, norm_prefix: str, unescape: bool
) -> str:
    norm = _unquote_git_path(raw_entry, unescape=unescape)
    if norm_prefix and norm.startswith(norm_prefix):
        norm = norm[len(norm_prefix) :]
    return norm


def _parse_porcelain_paths(porcelain: str, *, strip_prefix: str = "") -> tuple[str, ...]:
    paths: list[str] = []
    seen: set[str] = set()
    norm_prefix = strip_prefix.strip().replace("\\", "/").lstrip("/")
    if norm_prefix and not norm_prefix.endswith("/"):
        norm_prefix += "/"

    def _add(entry: str, *, unescape: bool) -> None:
        norm = _normalize_porcelain_entry(entry, norm_prefix=norm_prefix, unescape=unescape)
        if norm and norm not in seen:
            seen.add(norm)
            paths.append(norm)

    if "\x00" in porcelain:
        records = porcelain.split("\x00")
        idx = 0
        while idx < len(records):
            rec = records[idx]
            idx += 1
            if len(rec) < 4:
                continue
            status = rec[:2]
            _add(rec[3:], unescape=False)
            if ("R" in status or "C" in status) and idx < len(records):
                old_rec = records[idx]
                idx += 1
                if old_rec:
                    _add(old_rec, unescape=False)
        return tuple(paths)

    for line in porcelain.splitlines():
        if len(line) < 4:
            continue
        raw_path = line[3:]
        candidates = raw_path.split(" -> ") if " -> " in raw_path else [raw_path]
        for candidate in candidates:
            _add(candidate, unescape=True)
    return tuple(paths)


def inspect_git_state(
    workspace_root: Path,
    *,
    runner: GitCommandRunner | None = None,
) -> GitState:
    """Inspect `git status --porcelain` inside `workspace_root` (`shell=False`)."""
    run_git = runner or _default_git_runner
    root = workspace_root.expanduser().resolve(strict=False)
    code, stdout, stderr = run_git(
        [
            "git",
            "-C",
            str(root),
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--",
            ".",
        ]
    )
    if code != 0:
        logger.debug(
            "bridge.git_status_non_repo root=%s code=%s err=%s",
            root,
            code,
            stderr.strip(),
        )
        return GitState(is_git_repo=False, porcelain="", dirty_paths=())

    prefix = ""
    p_code, p_out, _p_err = run_git(["git", "-C", str(root), "rev-parse", "--show-prefix"])
    if p_code == 0 and p_out.strip():
        prefix = p_out.strip()

    return GitState(
        is_git_repo=True,
        porcelain=stdout,
        dirty_paths=_parse_porcelain_paths(stdout, strip_prefix=prefix),
    )


def capture_git_diff_stat(
    workspace_root: Path,
    *,
    runner: GitCommandRunner | None = None,
) -> str:
    """Capture bounded `git diff --stat` inside `workspace_root` (`shell=False`)."""
    run_git = runner or _default_git_runner
    root = workspace_root.expanduser().resolve(strict=False)
    code, stdout, _stderr = run_git(["git", "-C", str(root), "diff", "--stat"])
    if code != 0:
        return ""
    return stdout.strip()


def isolate_dirty_paths(
    workspace_root: Path,
    paths: Sequence[str],
    *,
    task_id: str,
    runner: GitCommandRunner | None = None,
) -> tuple[str, ...]:
    """Stash newly dirtied paths on 3-strike halt so failed edits are isolated without loss."""
    clean_paths = [p for p in paths if p and "\x00" not in p and not p.startswith("-")]
    if not clean_paths:
        return ()
    run_git = runner or _default_git_runner
    root = workspace_root.expanduser().resolve(strict=False)
    cmd = [
        "git",
        "-C",
        str(root),
        "stash",
        "push",
        "-u",
        "-m",
        f"sushi-3strike-{task_id[:24]}",
        "--",
        *clean_paths,
    ]
    code, _stdout, stderr = run_git(cmd)
    if code != 0:
        logger.warning(
            "bridge.git_stash_isolate_failed task_id=%s code=%s err=%s",
            task_id,
            code,
            stderr.strip(),
        )
        return ()
    return tuple(clean_paths)


def _validate_flag_value(flag: str, value: str) -> None:
    if not value or value.startswith("-") or "\x00" in value:
        raise BridgeSafetyError(f"Invalid value '{value}' for Antigravity flag '{flag}'.")
    if flag == "--model":
        try:
            validate_model_allowed(value)
        except BannedModelError as exc:
            raise BridgeSafetyError(str(exc)) from exc
    elif flag == "--effort" and value.lower() not in _ALLOWED_EFFORT_VALUES:
        raise BridgeSafetyError(f"Invalid effort level '{value}' for Antigravity flag '--effort'.")


def validate_delegation_flags(extra_args: Sequence[str]) -> tuple[str, ...]:
    """Enforce strict allowlist on `extra_args` and return stripped normalized arguments."""
    args = [arg.strip() for arg in extra_args]
    idx = 0
    while idx < len(args):
        raw = args[idx]
        if not raw or "\x00" in raw:
            raise BridgeSafetyError("Empty or NUL-byte argument in Antigravity extra_args.")
        if not raw.startswith("--"):
            raise BridgeSafetyError(
                f"Forbidden Antigravity flag or positional argument '{raw}' is blocked."
            )

        lower = raw.lower()
        if "=" in lower:
            flag, _, _ = lower.partition("=")
            _, _, raw_val = raw.partition("=")
            if flag not in _ALLOWED_EXTRA_FLAGS_WITH_VALUE:
                raise BridgeSafetyError(f"Forbidden Antigravity flag '{raw}' is blocked.")
            norm_val = raw_val.strip()
            _validate_flag_value(flag, norm_val)
            args[idx] = f"{flag}={norm_val}"
            idx += 1
            continue

        if lower in _ALLOWED_EXTRA_BOOL_FLAGS:
            args[idx] = lower
            idx += 1
            continue

        if lower in _ALLOWED_EXTRA_FLAGS_WITH_VALUE:
            if idx + 1 >= len(args):
                raise BridgeSafetyError(f"Missing value for Antigravity flag '{raw}'.")
            norm_val = args[idx + 1].strip()
            _validate_flag_value(lower, norm_val)
            args[idx] = lower
            args[idx + 1] = norm_val
            idx += 2
            continue

        raise BridgeSafetyError(f"Forbidden Antigravity flag '{raw}' is blocked.")
    return tuple(args)


def _is_unc_or_device_path(raw: str) -> bool:
    norm = raw.strip().replace("\\", "/")
    if norm.startswith("//") or norm.startswith("/??/"):
        return True
    drive = Path(raw).drive
    return drive.startswith("\\\\")


def _is_junction(path: Path) -> bool:
    is_junction_fn = getattr(os.path, "isjunction", None)
    if callable(is_junction_fn):
        try:
            return bool(is_junction_fn(path))
        except OSError:
            return False
    return False


def _reject_symlink_or_junction_components(
    raw_path: Path, *, root: Path, workspace_root: Path
) -> None:
    if raw_path.is_absolute():
        cursor = raw_path.expanduser()
        while True:
            if cursor in (workspace_root, root):
                break
            if cursor.is_symlink() or _is_junction(cursor):
                raise BridgeSafetyError(
                    f"Symlink or junction component '{cursor}' escapes or bypasses "
                    f"workspace '{root}'."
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
        if cursor.is_symlink() or _is_junction(cursor):
            raise BridgeSafetyError(
                f"Symlink or junction component '{cursor}' escapes or bypasses "
                f"workspace '{root}'."
            )


def _check_segment_hygiene(raw_path: Path, raw_label: Path | str) -> None:
    raw_str = str(raw_label)
    if "\x00" in raw_str:
        raise BridgeSafetyError(f"Path '{raw_label}' contains disallowed NUL byte.")
    if _is_unc_or_device_path(raw_str):
        raise BridgeSafetyError(
            f"UNC or Win32 device path '{raw_label}' is disallowed outside workspace jail."
        )
    if raw_path.drive and not raw_path.is_absolute():
        raise BridgeSafetyError(
            f"Drive-relative path '{raw_label}' is disallowed outside explicit workspace jail."
        )
    parts = raw_path.parts[1:] if raw_path.anchor else raw_path.parts
    for part in parts:
        if part == "..":
            raise BridgeSafetyError(
                f"Path '{raw_label}' contains disallowed '..' traversal."
            )
        if ":" in part:
            raise BridgeSafetyError(
                f"Path '{raw_label}' contains disallowed alternate data stream ':'."
            )
        if part != "." and part.endswith((" ", ".")):
            raise BridgeSafetyError(
                f"Path '{raw_label}' contains disallowed trailing space or dot."
            )
        device_stem = part.split(":", 1)[0].rstrip(". ").split(".", 1)[0].upper()
        if device_stem in _RESERVED_WIN_DEVICES:
            raise BridgeSafetyError(
                f"Path '{raw_label}' contains disallowed Windows reserved device '{part}'."
            )


def validate_workspace_paths(
    workspace_root: Path,
    target_paths: Sequence[Path | str] = (),
) -> tuple[Path, tuple[Path, ...]]:
    """Resolve and jail `target_paths` strictly inside `workspace_root`."""
    raw_root = str(workspace_root)
    if not raw_root.strip():
        raise BridgeSafetyError("Workspace root cannot be empty.")
    if "\x00" in raw_root or _is_unc_or_device_path(raw_root):
        raise BridgeSafetyError(
            f"Workspace root '{workspace_root}' cannot be a UNC or Win32 device path."
        )

    raw_ws = workspace_root.expanduser()
    if raw_ws.is_symlink() or _is_junction(raw_ws):
        raise BridgeSafetyError(
            f"Workspace root '{workspace_root}' cannot be a symlink or NTFS junction."
        )

    root = raw_ws.resolve(strict=False)
    resolved_targets: list[Path] = []
    for raw_target in target_paths:
        raw_str = str(raw_target)
        if not raw_str.strip():
            raise BridgeSafetyError("Target path cannot be empty.")
        raw_path = Path(raw_str)
        _check_segment_hygiene(raw_path, raw_target)
        _reject_symlink_or_junction_components(
            raw_path, root=root, workspace_root=workspace_root
        )
        candidate = raw_path if raw_path.is_absolute() else (root / raw_path)
        resolved = candidate.expanduser().resolve(strict=False)
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise BridgeSafetyError(
                f"Path '{raw_target}' resolves to '{resolved}' and escapes workspace '{root}'."
            ) from exc
        resolved_targets.append(resolved)

    return root, tuple(resolved_targets)


def is_protected_path(rel_path: Path) -> bool:
    """Return True when a workspace-relative path hits protected secrets/skills/config/data."""
    return is_protected_relative_path(rel_path.as_posix())


def _paths_overlap(target_rel: str, dirty_rel: str) -> bool:
    t = target_rel.strip("/").lower()
    d = dirty_rel.strip("/").lower()
    if not t or not d:
        return False
    return t == d or d.startswith(f"{t}/") or t.startswith(f"{d}/")


def _has_meaningful_parts(rel_path: Path) -> bool:
    return any(p and p != "." for p in rel_path.parts)


def classify_delegation_tier(
    request: DelegationRequest,
    *,
    git_state: GitState | None = None,
    git_runner: GitCommandRunner | None = None,
) -> SafetyTier:
    """Classify an Antigravity delegation request into GREEN, YELLOW, or RED."""
    if not request.prompt.strip():
        raise BridgeSafetyError("Delegation prompt cannot be empty.")
    if "\x00" in request.prompt:
        raise BridgeSafetyError("Delegation prompt contains disallowed NUL byte.")
    if not isinstance(request.mode, DelegationMode):
        raise BridgeSafetyError(f"Unsupported delegation mode '{request.mode}'.")

    validate_delegation_flags(request.extra_args)
    root, resolved_targets = validate_workspace_paths(request.workspace_root, request.target_paths)
    rel_targets = tuple(t.relative_to(root) for t in resolved_targets)

    if any(is_protected_path(rel) for rel in rel_targets):
        return SafetyTier.RED

    if request.mode is DelegationMode.PLAN:
        return SafetyTier.GREEN

    # ACCEPT_EDITS: require clean git safety net & check dirty/untracked overlap
    state = git_state if git_state is not None else inspect_git_state(root, runner=git_runner)
    if not state.is_git_repo:
        return SafetyTier.RED
    if state.dirty_paths:
        if not rel_targets or any(not _has_meaningful_parts(rel) for rel in rel_targets):
            return SafetyTier.RED
        for rel in rel_targets:
            rel_posix = rel.as_posix()
            if any(_paths_overlap(rel_posix, dirty) for dirty in state.dirty_paths):
                return SafetyTier.RED

    return SafetyTier.YELLOW
