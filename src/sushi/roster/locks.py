"""Sorted canonical directory write locks (`path_jail` + `asyncio` + advisory lockfile)."""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

from sushi.bridge.models import BridgeSafetyError
from sushi.bridge.safety_guard import validate_workspace_paths
from sushi.roster.profiles import RosterWriteForbiddenError, RosterWriteLockTimeoutError


def _paths_overlap(path_a: str, path_b: str) -> bool:
    a = path_a.strip("/").lower()
    b = path_b.strip("/").lower()
    if not a or not b:
        return True
    return a == b or a.startswith(f"{b}/") or b.startswith(f"{a}/")


class DirectoryWriteLockManager:
    """Serializes overlapping directory/file writes deterministically without deadlocks."""

    def __init__(
        self,
        *,
        workspace_root: Path,
        lock_timeout_s: float = 5.0,
    ) -> None:
        root, _ = validate_workspace_paths(workspace_root, ())
        self._workspace_root = root
        self._lock_timeout_s = max(0.01, float(lock_timeout_s))
        self._cond = asyncio.Condition()
        self._held: dict[str, Path] = {}

    def _lockfile_for(self, rel_posix: str) -> Path:
        digest = hashlib.sha256(rel_posix.lower().encode("utf-8")).hexdigest()[:16]
        lock_dir = self._workspace_root / ".sushi" / "locks"
        lock_dir.mkdir(parents=True, exist_ok=True)
        return lock_dir / f"{digest}.lock"

    @asynccontextmanager
    async def acquire(
        self,
        target_paths: Sequence[Path | str],
        *,
        timeout_s: float | None = None,
    ) -> AsyncIterator[tuple[str, ...]]:
        """Acquire sorted canonical write locks for `target_paths` or fail closed on timeout."""
        if not target_paths:
            yield ()
            return
        try:
            root, resolved = validate_workspace_paths(self._workspace_root, target_paths)
        except BridgeSafetyError as exc:
            raise RosterWriteForbiddenError(str(exc)) from exc

        canonical = sorted({r.relative_to(root).as_posix() for r in resolved})
        deadline = time.monotonic() + (
            self._lock_timeout_s if timeout_s is None else max(0.01, float(timeout_s))
        )
        acquired: list[tuple[str, Path]] = []

        try:
            async with self._cond:
                while True:
                    conflict = any(
                        _paths_overlap(req, held_path)
                        for req in canonical
                        for held_path in self._held
                    )
                    if not conflict:
                        for rel in canonical:
                            lf = self._lockfile_for(rel)
                            try:
                                fd = os.open(lf, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                                os.close(fd)
                            except FileExistsError:
                                conflict = True
                                for _, prev_lf in acquired:
                                    prev_lf.unlink(missing_ok=True)
                                acquired.clear()
                                break
                            acquired.append((rel, lf))
                        if not conflict:
                            for rel, lf in acquired:
                                self._held[rel] = lf
                            break

                    remaining = deadline - time.monotonic()
                    if remaining <= 0.0:
                        raise RosterWriteLockTimeoutError(
                            f"Timed out waiting for directory write lock on {canonical}."
                        )
                    try:
                        await asyncio.wait_for(self._cond.wait(), timeout=min(remaining, 0.05))
                    except TimeoutError:
                        continue
            yield tuple(canonical)
        finally:
            if acquired:
                async with self._cond:
                    for rel, lf in acquired:
                        self._held.pop(rel, None)
                        lf.unlink(missing_ok=True)
                    self._cond.notify_all()
