"""Sorted canonical directory write locks (`path_jail` + `asyncio` + advisory lockfile)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import time
from collections.abc import AsyncIterator, Iterator, Sequence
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

    def _lock_dir(self) -> Path:
        lock_dir = self._workspace_root / ".sushi" / "locks"
        lock_dir.mkdir(parents=True, exist_ok=True)
        return lock_dir

    def _lockfile_for(self, rel_posix: str) -> Path:
        digest = hashlib.sha256(rel_posix.lower().encode("utf-8")).hexdigest()[:16]
        return self._lock_dir() / f"{digest}.lock"

    @contextlib.contextmanager
    def _coord_lock(self) -> Iterator[None]:
        coord_path = self._lock_dir() / "_coord.lock"
        fd: int | None = None
        for _ in range(100):
            try:
                fd = os.open(coord_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.write(fd, str(os.getpid()).encode("ascii"))
                os.close(fd)
                fd = None
                break
            except FileExistsError:
                with contextlib.suppress(OSError):
                    if (time.time() - coord_path.stat().st_mtime) > 10.0:
                        coord_path.unlink(missing_ok=True)
                time.sleep(0.002)
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)
        try:
            yield
        finally:
            coord_path.unlink(missing_ok=True)

    def _try_acquire_sync(self, canonical: list[str]) -> list[tuple[str, Path]] | None:
        acquired: list[tuple[str, Path]] = []
        now_wall = time.time()
        with self._coord_lock():
            for existing_lf in self._lock_dir().glob("*.lock"):
                if existing_lf.name == "_coord.lock":
                    continue
                try:
                    raw_text = existing_lf.read_text(encoding="utf-8")
                    meta = json.loads(raw_text)
                    existing_path = str(meta.get("path") or "")
                    created_at = float(meta.get("created_at") or 0.0)
                except (OSError, ValueError, TypeError):
                    existing_lf.unlink(missing_ok=True)
                    continue
                if not existing_path or (now_wall - created_at) > 300.0:
                    existing_lf.unlink(missing_ok=True)
                    continue
                if any(_paths_overlap(req, existing_path) for req in canonical):
                    return None

            if any(_paths_overlap(req, held_path) for req in canonical for held_path in self._held):
                return None

            for rel in canonical:
                lf = self._lockfile_for(rel)
                try:
                    fd = os.open(lf, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    try:
                        payload = json.dumps(
                            {"path": rel, "pid": os.getpid(), "created_at": now_wall}
                        ).encode("utf-8")
                        os.write(fd, payload)
                    finally:
                        os.close(fd)
                except FileExistsError:
                    for _, prev_lf in acquired:
                        prev_lf.unlink(missing_ok=True)
                    return None
                acquired.append((rel, lf))
            for rel, lf in acquired:
                self._held[rel] = lf
            return acquired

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
                    maybe_acquired = self._try_acquire_sync(canonical)
                    if maybe_acquired is not None:
                        acquired = maybe_acquired
                        break

                    remaining = deadline - time.monotonic()
                    if remaining <= 0.0:
                        raise RosterWriteLockTimeoutError(
                            f"Timed out waiting for directory write lock on {canonical}."
                        )
                    try:
                        await asyncio.wait_for(self._cond.wait(), timeout=min(remaining, 0.03))
                    except TimeoutError:
                        continue
            yield tuple(canonical)
        finally:
            if acquired:
                with self._coord_lock():
                    for _, lf in acquired:
                        lf.unlink(missing_ok=True)
                async with self._cond:
                    for rel, _ in acquired:
                        self._held.pop(rel, None)
                    self._cond.notify_all()
