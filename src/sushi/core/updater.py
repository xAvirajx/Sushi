"""Quit-time-only update checker with SHA-256 verification (never restarts mid-task)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import httpx

if TYPE_CHECKING:
    from sushi.core.memory import MemoryStore

logger = logging.getLogger(__name__)

MAX_INSTALLER_BYTES = 250 * 1024 * 1024


class UpdateError(RuntimeError):
    """Raised when update manifest validation or SHA-256 verification fails."""


class UpdateDeferredError(UpdateError):
    """Raised when attempting to apply a staged update while tasks are still running."""


@dataclass(frozen=True, slots=True)
class UpdateCheckResult:
    """Outcome of checking and optionally staging an available release."""

    current_version: str
    version: str
    update_available: bool
    staged: bool
    installer_path: str = ""
    sha256: str = ""
    notes: str = ""
    status: str = "up_to_date"

    def to_dict(self) -> dict[str, Any]:
        return {
            "current_version": self.current_version,
            "version": self.version,
            "update_available": self.update_available,
            "staged": self.staged,
            "installer_path": self.installer_path,
            "sha256": self.sha256,
            "notes": self.notes,
            "status": self.status,
            "apply_policy": "quit_only",
        }


def _parse_semver(raw: str) -> tuple[int, ...]:
    cleaned = raw.strip().lstrip("vV").split("-", 1)[0].split("+", 1)[0]
    parts: list[int] = []
    for seg in cleaned.split("."):
        if not seg.isdigit():
            break
        parts.append(int(seg))
    return tuple(parts or [0])


def is_newer_version(current: str, candidate: str) -> bool:
    """Return True when `candidate` is strictly newer than `current`."""
    cur_t = _parse_semver(current)
    cand_t = _parse_semver(candidate)
    max_len = max(len(cur_t), len(cand_t))
    cur_padded = cur_t + (0,) * (max_len - len(cur_t))
    cand_padded = cand_t + (0,) * (max_len - len(cand_t))
    return cand_padded > cur_padded


def _validate_manifest_url(url: str) -> str:
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    is_loopback = host in {"127.0.0.1", "localhost", "::1"}
    if parsed.scheme == "https" or (parsed.scheme == "http" and is_loopback):
        return url.strip()
    raise UpdateError(f"Update URL must use HTTPS (or loopback HTTP): '{url}'")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


class QuitTimeUpdater:
    """Background update checker that stages verified installers and applies strictly on quit."""

    def __init__(
        self,
        *,
        current_version: str,
        data_dir: Path,
        memory: MemoryStore,
        manifest_url: str = "",
        http_client: httpx.Client | None = None,
    ) -> None:
        self._current_version = current_version
        self._data_dir = Path(data_dir)
        self._memory = memory
        self._manifest_url = manifest_url.strip()
        self._http_client = http_client

    @property
    def updates_dir(self) -> Path:
        return self._data_dir / "updates"

    @property
    def pending_manifest_path(self) -> Path:
        return self.updates_dir / "pending_update.json"

    def get_status(self) -> dict[str, Any]:
        """Return current update status without initiating network I/O."""
        pending = self._memory.get_pending_update()
        if pending and pending.get("installer_path"):
            inst_path = Path(str(pending["installer_path"]))
            if inst_path.is_file():
                return {
                    "current_version": self._current_version,
                    "version": str(pending.get("version", "")),
                    "update_available": True,
                    "staged": True,
                    "installer_path": str(inst_path),
                    "sha256": str(pending.get("sha256", "")),
                    "notes": str(pending.get("notes", "")),
                    "status": "staged_for_quit",
                    "apply_policy": "quit_only",
                }
        return {
            "current_version": self._current_version,
            "version": self._current_version,
            "update_available": False,
            "staged": False,
            "installer_path": "",
            "sha256": "",
            "notes": "",
            "status": "up_to_date" if self._manifest_url else "no_feed_configured",
            "apply_policy": "quit_only",
        }

    def check_and_stage(self, *, manifest_url: str | None = None) -> UpdateCheckResult:
        """Check release manifest, verify SHA-256 download, and stage for quit-time install."""
        target_url = (manifest_url or self._manifest_url).strip()
        if not target_url:
            return UpdateCheckResult(
                current_version=self._current_version,
                version=self._current_version,
                update_available=False,
                staged=False,
                status="no_feed_configured",
            )
        _validate_manifest_url(target_url)

        owns_client = self._http_client is None
        client = self._http_client or httpx.Client(timeout=20.0, trust_env=False)
        try:
            resp = client.get(target_url)
            resp.raise_for_status()
            manifest = resp.json()
            if not isinstance(manifest, dict):
                raise UpdateError("Update manifest must be a JSON object.")
            cand_version = str(manifest.get("version", "")).strip()
            pkg_url = _validate_manifest_url(str(manifest.get("url", "")))
            expected_sha = str(manifest.get("sha256", "")).strip().lower()
            notes = str(manifest.get("notes", "")).strip()[:500]
            if not cand_version or len(expected_sha) != 64:
                raise UpdateError("Update manifest missing valid version or 64-hex sha256.")
            int(expected_sha, 16)

            if not is_newer_version(self._current_version, cand_version):
                return UpdateCheckResult(
                    current_version=self._current_version,
                    version=cand_version,
                    update_available=False,
                    staged=False,
                    notes=notes,
                    status="up_to_date",
                )

            staged_dir = self.updates_dir / "staged"
            staged_dir.mkdir(parents=True, exist_ok=True)
            safe_ver = "".join(ch for ch in cand_version if ch.isalnum() or ch in "._-")
            dest_path = staged_dir / f"SushiSetup-{safe_ver}.exe"

            dl_resp = client.get(pkg_url)
            dl_resp.raise_for_status()
            raw = dl_resp.content
            if len(raw) > MAX_INSTALLER_BYTES:
                raise UpdateError("Downloaded installer exceeds maximum allowed size.")
            dest_path.write_bytes(raw)
            actual_sha = _sha256_file(dest_path).lower()
            if actual_sha != expected_sha:
                dest_path.unlink(missing_ok=True)
                raise UpdateError(
                    f"Update SHA-256 mismatch: expected {expected_sha}, got {actual_sha}."
                )

            staged_payload = {
                "version": cand_version,
                "installer_path": str(dest_path),
                "sha256": actual_sha,
                "staged_at": datetime.now(UTC).isoformat(),
                "notes": notes,
            }
            self._memory.set_pending_update(staged_payload)
            self.pending_manifest_path.parent.mkdir(parents=True, exist_ok=True)
            self.pending_manifest_path.write_text(
                json.dumps(staged_payload, indent=2),
                encoding="utf-8",
            )
            return UpdateCheckResult(
                current_version=self._current_version,
                version=cand_version,
                update_available=True,
                staged=True,
                installer_path=str(dest_path),
                sha256=actual_sha,
                notes=notes,
                status="staged_for_quit",
            )
        finally:
            if owns_client:
                client.close()

    def apply_staged_on_quit(
        self,
        *,
        active_tasks: int = 0,
        runner: Callable[..., Any] | None = None,
    ) -> bool:
        """Launch verified staged installer ONLY at quit when zero active tasks remain."""
        if int(active_tasks) > 0:
            raise UpdateDeferredError(
                f"Refusing update restart while {active_tasks} task(s) are active."
            )
        # When supervised by sushi_launcher.exe, let the outer native launcher run the installer
        # after Python exits cleanly so file locks are released.
        if runner is None and os.environ.get("SUSHI_LAUNCHER_SHUTDOWN_TOKEN"):
            return False

        pending = self._memory.get_pending_update()
        if not pending:
            return False
        installer = Path(str(pending.get("installer_path", "")))
        expected_sha = str(pending.get("sha256", "")).strip().lower()
        if not installer.is_file() or len(expected_sha) != 64:
            self._memory.set_pending_update(None)
            self.pending_manifest_path.unlink(missing_ok=True)
            return False
        if _sha256_file(installer).lower() != expected_sha:
            logger.warning("updater.staged_sha256_mismatch path=%s", installer)
            installer.unlink(missing_ok=True)
            self._memory.set_pending_update(None)
            self.pending_manifest_path.unlink(missing_ok=True)
            return False

        self._memory.set_pending_update(None)
        self.pending_manifest_path.unlink(missing_ok=True)
        spawn_fn = runner or subprocess.Popen
        spawn_fn([str(installer), "/SILENT"], shell=False)
        return True
