"""Clean, deterministic Windows OS primitives (`shell=False`, zero silent catches)."""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from ctypes import wintypes
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"
_CREATE_NO_WINDOW = 0x08000000 if _IS_WIN else 0

_ILLEGAL_NAME_CHARS = frozenset('<>:"|?*/\\')
_RESERVED_WIN_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

# Static allowlist for fast, safe app launch without WMI or Start-Menu scans
APP_ALLOWLIST: dict[str, str] = {
    "notepad": "notepad.exe",
    "calc": "calc.exe",
    "calculator": "calc.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "paint": "mspaint.exe",
    "mspaint": "mspaint.exe",
    "edge": "msedge.exe",
    "msedge": "msedge.exe",
    "chrome": "chrome.exe",
    "code": "code.exe",
    "vscode": "code.exe",
    "terminal": "wt.exe",
    "wt": "wt.exe",
    "spotify": "spotify.exe",
    "taskmgr": "taskmgr.exe",
    "task manager": "taskmgr.exe",
}


class OSPrimitiveError(RuntimeError):
    """Structured exception raised by Tier 0 OS primitives."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"[{code}] {message}")


def _validate_workspace_segment(name: str, kind: str) -> str:
    cleaned = name.strip()
    if (
        not cleaned
        or cleaned in {".", ".."}
        or len(cleaned) > 255
        or cleaned.endswith((".", " "))
        or any(c in _ILLEGAL_NAME_CHARS or ord(c) < 32 for c in cleaned)
        or cleaned.split(".")[0].upper() in _RESERVED_WIN_NAMES
    ):
        raise OSPrimitiveError("INVALID_NAME", f"Invalid {kind} '{name}'.")
    return cleaned


def _resolve_workspace_path(workspace_dir: Path, relative_parts: tuple[str, ...]) -> Path:
    root = workspace_dir.expanduser().resolve()
    candidate = root.joinpath(*relative_parts).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise OSPrimitiveError(
            "WORKSPACE_ESCAPE",
            f"Resolved path '{candidate}' escapes workspace '{root}'.",
        ) from exc
    return candidate


def create_workspace_item(
    name: str,
    *,
    kind: str,
    workspace_dir: Path,
    folder: str = "",
    content: str = "",
) -> str:
    """Create a folder or non-overwriting file strictly inside `workspace_dir`."""
    normalized_kind = kind.strip().lower()
    if normalized_kind not in {"folder", "file"}:
        raise OSPrimitiveError("INVALID_KIND", f"Unsupported workspace item kind '{kind}'.")

    segment = _validate_workspace_segment(name, f"{normalized_kind} name")
    parts: tuple[str, ...]
    if folder:
        folder_seg = _validate_workspace_segment(folder, "folder name")
        parts = (folder_seg, segment)
    else:
        parts = (segment,)

    target = _resolve_workspace_path(workspace_dir, parts)

    try:
        if normalized_kind == "folder":
            existed = target.is_dir()
            target.mkdir(parents=True, exist_ok=True)
            if existed:
                return f"Folder '{segment}' already exists in workspace."
            return f"Created folder '{segment}' in workspace."

        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if target.is_dir():
                raise OSPrimitiveError(
                    "PATH_IS_DIR", f"Cannot create file '{segment}'; path is a directory."
                )
            raise OSPrimitiveError(
                "FILE_ALREADY_EXISTS",
                f"File '{segment}' already exists; refusing to overwrite.",
            )
        with target.open("x", encoding="utf-8") as handle:
            if content:
                handle.write(content)
    except OSPrimitiveError:
        raise
    except OSError as exc:
        logger.warning("os_primitives.workspace_write_failed path=%s err=%s", target, exc)
        raise OSPrimitiveError(
            "WORKSPACE_IO_ERROR",
            f"Could not create {normalized_kind} '{segment}': {exc}",
        ) from exc

    return f"Created file '{segment}' in workspace."


_PROTECTED_WORKSPACE_PREFIXES = frozenset({"skills", "config", "data", ".git", ".ssh"})
_PROTECTED_WORKSPACE_ANY_SEGMENTS = frozenset({".git", ".ssh", "skills"})
_SENSITIVE_WORKSPACE_FILENAMES = frozenset(
    {
        ".env",
        ".envrc",
        "sushi.db",
        "sushi.db-wal",
        "sushi.db-shm",
        "soul.md",
        "user.md",
        "user.md.template",
        "lessons.md",
        "id_rsa",
        "id_ed25519",
    }
)


def _is_symlink_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction_fn = getattr(os.path, "isjunction", None)
    if callable(is_junction_fn):
        try:
            return bool(is_junction_fn(path))
        except OSError:
            return False
    return False


def _is_protected_workspace_parts(parts: tuple[str, ...]) -> bool:
    if not parts:
        return False
    norm = [p.split(":", 1)[0].rstrip(". ").lower() for p in parts]
    if any(not p for p in norm):
        return True
    if norm[0] in _PROTECTED_WORKSPACE_PREFIXES:
        return True
    if any(p in _PROTECTED_WORKSPACE_ANY_SEGMENTS or p.startswith(".env") for p in norm):
        return True
    return norm[-1] in _SENSITIVE_WORKSPACE_FILENAMES


def delete_workspace_item(path_str: str, *, workspace_dir: Path) -> str:
    """Delete a regular file strictly inside `workspace_dir` (blocks traversal, dirs, symlinks)."""
    raw = path_str.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {"'", '"', "`"}:
        raw = raw[1:-1].strip()
    if (
        not raw
        or raw.startswith(("/", "\\", "~"))
        or (len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha())
    ):
        raise OSPrimitiveError(
            "WORKSPACE_ESCAPE",
            f"Path '{path_str}' must be a relative path inside the workspace.",
        )

    raw_parts = [p for p in raw.replace("\\", "/").split("/") if p not in {"", "."}]
    if not raw_parts:
        raise OSPrimitiveError("INVALID_NAME", "File path cannot be empty.")

    parts = tuple(_validate_workspace_segment(seg, "path segment") for seg in raw_parts)
    if _is_protected_workspace_parts(parts):
        raise OSPrimitiveError(
            "SENSITIVE_PATH",
            f"Refusing to delete protected path '{'/'.join(parts)}'.",
        )

    raw_ws = workspace_dir.expanduser()
    if _is_symlink_or_junction(raw_ws):
        raise OSPrimitiveError(
            "WORKSPACE_ESCAPE",
            f"Refusing to operate through symlink/junction workspace '{raw_ws}'.",
        )
    root = raw_ws.resolve()
    cursor = root
    for seg in parts:
        cursor = cursor / seg
        if _is_symlink_or_junction(cursor):
            raise OSPrimitiveError(
                "WORKSPACE_ESCAPE",
                f"Refusing to follow symlink or junction '{cursor}' inside workspace.",
            )

    target = _resolve_workspace_path(workspace_dir, parts)
    resolved_rel = target.relative_to(root).parts
    if _is_protected_workspace_parts(resolved_rel):
        raise OSPrimitiveError(
            "SENSITIVE_PATH",
            f"Refusing to delete protected path '{'/'.join(resolved_rel)}'.",
        )
    if not target.exists():
        raise OSPrimitiveError(
            "FILE_NOT_FOUND",
            f"File '{'/'.join(parts)}' not found in workspace.",
        )
    if target.is_dir():
        raise OSPrimitiveError(
            "PATH_IS_DIR",
            f"Refusing to delete directory '{'/'.join(parts)}'; only regular files can be deleted.",
        )

    try:
        target.unlink()
    except OSError as exc:
        logger.warning("os_primitives.workspace_delete_failed path=%s err=%s", target, exc)
        raise OSPrimitiveError(
            "WORKSPACE_IO_ERROR",
            f"Could not delete file '{'/'.join(parts)}': {exc}",
        ) from exc
    return f"Deleted file '{'/'.join(parts)}' from workspace."


def run_shell_command(
    engine: str,
    command: str,
    *,
    workspace_dir: Path,
    timeout_s: float = 15.0,
) -> str:
    """Execute a Red-approved shell/PowerShell/cmd command via `shell=False` in `workspace_dir`."""
    cleaned_cmd = command.strip()
    if not cleaned_cmd:
        raise OSPrimitiveError("INVALID_COMMAND", "Shell command cannot be empty.")

    norm_engine = engine.strip().lower()
    if norm_engine in {"powershell", "pwsh", "shell"}:
        if _IS_WIN:
            exe = resolve_safe_executable("pwsh.exe" if norm_engine == "pwsh" else "powershell.exe")
            if not exe and norm_engine == "shell":
                exe = resolve_safe_executable("cmd.exe")
            if not exe:
                raise OSPrimitiveError(
                    "EXECUTABLE_NOT_FOUND", f"Shell executable for '{engine}' not found on PATH."
                )
            argv = (
                [exe, "/c", cleaned_cmd]
                if exe.lower().endswith("cmd.exe")
                else [exe, "-NoProfile", "-Command", cleaned_cmd]
            )
        else:
            argv = ["/bin/sh", "-c", cleaned_cmd]
    elif norm_engine == "cmd":
        if not _IS_WIN:
            raise OSPrimitiveError("UNSUPPORTED_PLATFORM", "cmd.exe is only available on Windows.")
        exe = resolve_safe_executable("cmd.exe")
        if not exe:
            raise OSPrimitiveError("EXECUTABLE_NOT_FOUND", "cmd.exe not found on safe PATH.")
        argv = [exe, "/c", cleaned_cmd]
    else:
        raise OSPrimitiveError("INVALID_COMMAND", f"Unsupported shell engine '{engine}'.")

    cwd_path = workspace_dir.expanduser().resolve()
    cwd_path.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            argv,
            shell=False,
            cwd=str(cwd_path),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise OSPrimitiveError("SHELL_TIMEOUT", f"Command timed out after {timeout_s}s.") from exc
    except OSError as exc:
        raise OSPrimitiveError("SHELL_EXEC_FAILED", f"Failed to execute command: {exc}") from exc

    output = (proc.stdout or "").strip() or (proc.stderr or "").strip() or "(no output)"
    if len(output) > 2000:
        output = output[:2000] + "\n...[truncated]"
    return f"Command exited with code {proc.returncode}:\n{output}"


def resolve_safe_executable(
    exe_name: str,
    *,
    which_fn: Callable[[str], str | None] | None = None,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve an executable on PATH while preventing Windows CWD binary hijacking."""
    if which_fn is not None:
        return which_fn(exe_name)

    try:
        cwd = Path.cwd().resolve()
    except OSError:
        cwd = None

    env = os.environ if environ is None else environ
    raw_path = env.get("PATH", "")
    for entry in raw_path.split(os.pathsep):
        cleaned = entry.strip()
        if not cleaned or cleaned == ".":
            continue
        dir_path = Path(cleaned)
        if not dir_path.is_absolute():
            continue
        try:
            resolved_dir = dir_path.resolve()
        except OSError:
            continue
        if cwd is not None and resolved_dir == cwd:
            continue
        hit = shutil.which(str(resolved_dir / exe_name))
        if hit:
            try:
                if cwd is not None and Path(hit).resolve().parent == cwd:
                    continue
            except OSError:
                continue
            return hit
    return None


def launch_allowlisted_app(
    app_alias: str,
    *,
    popen_fn: Callable[..., Any] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
) -> str:
    """Launch a static-allowlisted application using `shell=False`."""
    key = app_alias.strip().lower()
    exe_name = APP_ALLOWLIST.get(key)
    if exe_name is None:
        raise OSPrimitiveError(
            "APP_NOT_ALLOWLISTED",
            f"Application '{app_alias}' is not in allowlist.",
        )

    resolved = resolve_safe_executable(exe_name, which_fn=which_fn)
    if not resolved:
        raise OSPrimitiveError(
            "EXECUTABLE_NOT_FOUND",
            f"Executable '{exe_name}' not found on safe system PATH.",
        )
    spawner = popen_fn or subprocess.Popen
    try:
        spawner(
            [resolved],
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW,
        )
    except OSError as exc:
        logger.warning("os_primitives.launch_failed app=%s err=%s", resolved, exc)
        raise OSPrimitiveError(
            "LAUNCH_FAILED", f"Failed to launch '{app_alias}' ({resolved}): {exc}"
        ) from exc
    return f"Launched {app_alias} ({exe_name})."


def _default_enum_windows() -> list[tuple[int, str]]:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Window enumeration is only available on Windows."
        )
    user32 = ctypes.windll.user32
    windows: list[tuple[int, str]] = []
    wnd_enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = int(user32.GetWindowTextLengthW(hwnd))
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if title and title not in {"Default IME", "MSCTFIME UI", "Program Manager"}:
            windows.append((int(hwnd), title))
        return True

    if not user32.EnumWindows(wnd_enum_proc(_callback), 0):
        raise OSPrimitiveError("ENUM_WINDOWS_FAILED", "Win32 EnumWindows failed.")
    return windows


def _default_activate_hwnd(hwnd: int) -> bool:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Window activation is only available on Windows."
        )
    user32 = ctypes.windll.user32
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    else:
        user32.ShowWindow(hwnd, 5)  # SW_SHOW
    user32.BringWindowToTop(hwnd)
    return bool(user32.SetForegroundWindow(hwnd))


def list_windows(
    *, enum_windows_fn: Callable[[], list[tuple[int, str]]] | None = None
) -> list[tuple[int, str]]:
    """Return visible `(hwnd, title)` pairs."""
    enumerator = enum_windows_fn or _default_enum_windows
    try:
        return enumerator()
    except OSPrimitiveError:
        raise
    except Exception as exc:
        logger.warning("os_primitives.list_windows_failed err=%s", exc)
        raise OSPrimitiveError("LIST_WINDOWS_FAILED", f"Failed to list windows: {exc}") from exc


def focus_window_by_title(
    title_query: str,
    *,
    enum_windows_fn: Callable[[], list[tuple[int, str]]] | None = None,
    activate_hwnd_fn: Callable[[int], bool] | None = None,
) -> str:
    """Focus the first visible window whose title contains `title_query`."""
    needle = title_query.strip().casefold()
    if not needle:
        raise OSPrimitiveError("INVALID_WINDOW_QUERY", "Window title query cannot be empty.")

    windows = list_windows(enum_windows_fn=enum_windows_fn)
    match = next(((hwnd, title) for hwnd, title in windows if needle in title.casefold()), None)
    if match is None:
        raise OSPrimitiveError(
            "WINDOW_NOT_FOUND", f"No visible window matching '{title_query}'."
        )

    hwnd, matched_title = match
    activator = activate_hwnd_fn or _default_activate_hwnd
    try:
        ok = bool(activator(hwnd))
    except OSPrimitiveError:
        raise
    except Exception as exc:
        logger.warning("os_primitives.focus_failed hwnd=%s err=%s", hwnd, exc)
        raise OSPrimitiveError(
            "WINDOW_FOCUS_FAILED", f"Could not focus '{matched_title}': {exc}"
        ) from exc

    if not ok:
        raise OSPrimitiveError(
            "WINDOW_FOCUS_FAILED", f"SetForegroundWindow rejected '{matched_title}'."
        )
    return matched_title


def lock_workstation(*, lock_fn: Callable[[], int] | None = None) -> bool:
    """Lock the active Windows workstation via `LockWorkStation`."""
    if lock_fn is None:
        if not _IS_WIN:
            raise OSPrimitiveError(
                "UNSUPPORTED_PLATFORM", "Workstation lock is only available on Windows."
            )
        lock_fn = ctypes.windll.user32.LockWorkStation

    try:
        result = int(lock_fn())
    except OSError as exc:
        logger.warning("os_primitives.lock_workstation_failed err=%s", exc)
        raise OSPrimitiveError("LOCK_FAILED", f"LockWorkStation raised OSError: {exc}") from exc

    if result == 0:
        raise OSPrimitiveError("LOCK_FAILED", "LockWorkStation returned 0.")
    return True


def _default_pycaw_endpoint() -> tuple[Any, Callable[[], None]]:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Audio endpoint control is only available on Windows."
        )
    try:
        import comtypes
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    except ImportError as exc:
        raise OSPrimitiveError(
            "AUDIO_DEPENDENCY_MISSING",
            f"pycaw/comtypes not available: {exc}",
        ) from exc

    co_init: Callable[[], Any] = comtypes.CoInitialize
    co_uninit: Callable[[], Any] = comtypes.CoUninitialize
    need_uninit = True
    try:
        co_init()
    except OSError as exc:
        # RPC_E_CHANGED_MODE (-2147417850): COM already initialized on this thread as MTA
        if getattr(exc, "hresult", None) != -2147417850:
            raise
        need_uninit = False

    def _noop() -> None:
        return None

    try:
        device = AudioUtilities.GetSpeakers()
        endpoint = getattr(device, "EndpointVolume", None)
        if endpoint is None and hasattr(device, "_dev") and hasattr(device._dev, "Activate"):
            iface = device._dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            endpoint = ctypes.cast(iface, ctypes.POINTER(IAudioEndpointVolume))
        if endpoint is None and hasattr(device, "Activate"):
            iface = device.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            endpoint = ctypes.cast(iface, ctypes.POINTER(IAudioEndpointVolume))
        if endpoint is None:
            raise OSPrimitiveError(
                "AUDIO_ENDPOINT_UNAVAILABLE", "No pycaw IAudioEndpointVolume interface found."
            )
        return endpoint, (co_uninit if need_uninit else _noop)
    except Exception:
        if need_uninit:
            co_uninit()
        raise


def _run_with_endpoint(
    fn: Callable[[Any], Any],
    endpoint_factory: Callable[[], Any] | None,
) -> Any:
    endpoint: Any = None
    cleanup: Callable[[], None] | None = None
    try:
        if endpoint_factory is not None:
            endpoint = endpoint_factory()
        else:
            endpoint, cleanup = _default_pycaw_endpoint()
        return fn(endpoint)
    except OSPrimitiveError:
        raise
    except Exception as exc:
        logger.warning("os_primitives.audio_error err=%s", exc)
        raise OSPrimitiveError("AUDIO_ERROR", f"Master audio operation failed: {exc}") from exc
    finally:
        # Release COM pointer references BEFORE calling CoUninitialize()
        endpoint = None
        if cleanup is not None:
            cleanup()


def get_master_volume(*, endpoint_factory: Callable[[], Any] | None = None) -> int:
    """Read system master volume percentage (0-100)."""
    scalar = float(
        _run_with_endpoint(
            lambda ep: float(ep.GetMasterVolumeLevelScalar()),
            endpoint_factory,
        )
    )
    return int(max(0, min(100, round(scalar * 100.0))))


def set_master_volume(
    level: int, *, endpoint_factory: Callable[[], Any] | None = None
) -> int:
    """Set system master volume percentage (0-100)."""
    if isinstance(level, bool) or not 0 <= level <= 100:
        raise OSPrimitiveError(
            "INVALID_VOLUME", f"Volume level must be between 0 and 100, got {level}."
        )
    scalar = level / 100.0
    _run_with_endpoint(
        lambda ep: ep.SetMasterVolumeLevelScalar(scalar, None),
        endpoint_factory,
    )
    return level


def set_mute(muted: bool, *, endpoint_factory: Callable[[], Any] | None = None) -> bool:
    """Mute or unmute system master audio."""
    _run_with_endpoint(
        lambda ep: ep.SetMute(1 if muted else 0, None),
        endpoint_factory,
    )
    return muted


def _default_read_clipboard() -> str:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Win32 clipboard is only available on Windows."
        )
    cf_unicode_text = 13
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    if not user32.OpenClipboard(None):
        raise OSPrimitiveError("CLIPBOARD_OPEN_FAILED", "Could not open Windows clipboard.")
    try:
        handle = user32.GetClipboardData(cf_unicode_text)
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            raise OSPrimitiveError("CLIPBOARD_LOCK_FAILED", "Could not lock clipboard memory.")
        try:
            return str(ctypes.wstring_at(ptr))
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _default_write_clipboard(text: str) -> None:
    if not _IS_WIN:
        raise OSPrimitiveError(
            "UNSUPPORTED_PLATFORM", "Win32 clipboard is only available on Windows."
        )
    cf_unicode_text = 13
    gmem_moveable = 0x0002
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    encoded = (text + "\0").encode("utf-16-le")
    if not user32.OpenClipboard(None):
        raise OSPrimitiveError("CLIPBOARD_OPEN_FAILED", "Could not open Windows clipboard.")
    try:
        user32.EmptyClipboard()
        h_global = kernel32.GlobalAlloc(gmem_moveable, len(encoded))
        if not h_global:
            raise OSPrimitiveError("CLIPBOARD_ALLOC_FAILED", "GlobalAlloc failed for clipboard.")
        ptr = kernel32.GlobalLock(h_global)
        if not ptr:
            kernel32.GlobalFree(h_global)
            raise OSPrimitiveError("CLIPBOARD_LOCK_FAILED", "GlobalLock failed for clipboard.")
        try:
            ctypes.memmove(ptr, encoded, len(encoded))
        finally:
            kernel32.GlobalUnlock(h_global)
        if not user32.SetClipboardData(cf_unicode_text, h_global):
            kernel32.GlobalFree(h_global)
            raise OSPrimitiveError("CLIPBOARD_SET_FAILED", "SetClipboardData failed.")
    finally:
        user32.CloseClipboard()


def read_clipboard(*, reader_fn: Callable[[], str] | None = None) -> str:
    """Read UTF-16 text from the system clipboard."""
    reader = reader_fn or _default_read_clipboard
    try:
        return reader()
    except OSPrimitiveError:
        raise
    except Exception as exc:
        logger.warning("os_primitives.clipboard_read_failed err=%s", exc)
        raise OSPrimitiveError("CLIPBOARD_READ_ERROR", f"Clipboard read failed: {exc}") from exc


def write_clipboard(
    text: str, *, writer_fn: Callable[[str], None] | None = None
) -> None:
    """Write text to the system clipboard."""
    writer = writer_fn or _default_write_clipboard
    try:
        writer(text)
    except OSPrimitiveError:
        raise
    except Exception as exc:
        logger.warning("os_primitives.clipboard_write_failed err=%s", exc)
        raise OSPrimitiveError("CLIPBOARD_WRITE_ERROR", f"Clipboard write failed: {exc}") from exc


def get_system_environment_tag() -> str:
    """Return active OS label for diagnostic metadata."""
    return f"{sys.platform}:{os.name}"
