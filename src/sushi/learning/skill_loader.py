"""Progressive-disclosure runtime loader & SHA-256 lockfile verification for SKILL.md."""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sushi.body.path_jail import is_symlink_or_junction
from sushi.learning.skill_scanner import SkillScanner, parse_skill_frontmatter

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_LOCKFILE_PATH = _REPO_ROOT / "skills-lock.json"


@dataclass(frozen=True, slots=True)
class RuntimeSkillMeta:
    """Tiny upfront metadata descriptor (body is NOT loaded until invoked)."""

    name: str
    description: str
    path: Path
    disable_model_invocation: bool = False


def compute_skill_files_sha256(skill_dir: Path) -> tuple[str, dict[str, str]]:
    """Return `(skill_md_sha256, {rel_posix: sha256})` for a non-symlinked skill directory."""
    if is_symlink_or_junction(skill_dir):
        raise ValueError(f"Skill directory '{skill_dir}' cannot be a symlink or junction.")
    files_map: dict[str, str] = {}
    for child in sorted(skill_dir.rglob("*")):
        if is_symlink_or_junction(child):
            raise ValueError(f"Symlink/junction blocked inside skill: {child}")
        if not child.is_file():
            continue
        rel = child.relative_to(skill_dir).as_posix()
        files_map[rel] = hashlib.sha256(child.read_bytes()).hexdigest()
    skill_md_hash = files_map.get("SKILL.md")
    if not skill_md_hash:
        raise ValueError(f"Missing SKILL.md inside '{skill_dir}'.")
    return skill_md_hash, files_map


def verify_skill_against_lockfile(skill_dir: Path, lockfile_path: Path) -> tuple[bool, str]:
    """Verify `skill_dir` SHA-256 hashes fail-closed against `skills-lock.json` v2."""
    if is_symlink_or_junction(skill_dir) or is_symlink_or_junction(lockfile_path):
        return False, "Symlink/junction rejected."
    if not lockfile_path.is_file():
        return False, f"Missing lockfile '{lockfile_path}'."
    try:
        data = json.loads(lockfile_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"Unreadable lockfile: {exc}"
    if not isinstance(data, dict) or data.get("version") != 2:
        return False, "skills-lock.json must declare version=2."
    skills_map = data.get("skills")
    if not isinstance(skills_map, dict):
        return False, "skills-lock.json missing 'skills' object."

    rel_dir: str | None = None
    try:
        rel_dir = skill_dir.resolve().relative_to(lockfile_path.parent.resolve()).as_posix()
    except ValueError:
        rel_dir = None

    entry = skills_map.get(rel_dir) if rel_dir else None
    if not isinstance(entry, dict):
        candidate = skills_map.get(skill_dir.name)
        if isinstance(candidate, dict):
            entry = candidate
        elif rel_dir:
            expected_path = f"{rel_dir}/SKILL.md"
            for cand in skills_map.values():
                if (
                    isinstance(cand, dict)
                    and str(cand.get("skillPath") or "").strip().replace("\\", "/") == expected_path
                ):
                    entry = cand
                    break
    if not isinstance(entry, dict):
        return False, f"Skill '{skill_dir.name}' is not pinned in skills-lock.json."

    if rel_dir is not None:
        pinned_skill_path = str(entry.get("skillPath") or "").strip().replace("\\", "/")
        expected_skill_path = f"{rel_dir}/SKILL.md"
        if pinned_skill_path and pinned_skill_path != expected_skill_path:
            return (
                False,
                f"skillPath mismatch for '{skill_dir.name}': "
                f"expected '{expected_skill_path}', got '{pinned_skill_path}'.",
            )

    try:
        actual_skill_hash, actual_files = compute_skill_files_sha256(skill_dir)
    except (OSError, ValueError) as exc:
        return False, str(exc)

    expected_hash = str(entry.get("computedHash") or "").strip().lower()
    if not expected_hash or actual_skill_hash != expected_hash:
        return False, f"SKILL.md SHA-256 mismatch for '{skill_dir.name}'."

    pinned_files = entry.get("filesSha256")
    if not isinstance(pinned_files, dict) or not pinned_files:
        return False, f"Missing/invalid filesSha256 map for '{skill_dir.name}'."
    normalized_pinned = {str(k): str(v).strip().lower() for k, v in pinned_files.items()}
    if normalized_pinned != actual_files:
        return False, f"filesSha256 mismatch for '{skill_dir.name}'."
    return True, "ok"


def upsert_skill_lockfile_entry(
    lockfile_path: Path,
    *,
    skill_dir: Path,
    repo_root: Path | None = None,
    source: str = "local",
    source_type: str = "learned",
    commit: str = "local",
    ast10_tier: str = "red",
) -> dict[str, Any]:
    """Compute SHA-256 hashes for `skill_dir` and pin into `skills-lock.json` v2."""
    skill_hash, files_map = compute_skill_files_sha256(skill_dir)
    data: dict[str, Any] = {"version": 2, "skills": {}}
    if lockfile_path.is_file():
        try:
            loaded = json.loads(lockfile_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("skills"), dict):
                data = loaded
        except (OSError, ValueError):
            data = {"version": 2, "skills": {}}
    data["version"] = 2
    skills_obj = data.setdefault("skills", {})
    skill_md_path = skill_dir / "SKILL.md"
    if repo_root is not None:
        try:
            rel_path = skill_md_path.resolve().relative_to(repo_root.resolve()).as_posix()
        except ValueError:
            rel_path = skill_md_path.as_posix()
    else:
        rel_path = skill_md_path.as_posix()
    entry: dict[str, Any] = {
        "source": source,
        "sourceType": source_type,
        "commit": commit,
        "skillPath": rel_path,
        "computedHash": skill_hash,
        "filesSha256": files_map,
        "ast10Tier": ast10_tier,
        "pinnedAt": datetime.now(UTC).isoformat(),
    }
    skills_obj[skill_dir.name] = entry
    lockfile_path.parent.mkdir(parents=True, exist_ok=True)
    lockfile_path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return entry


class RuntimeSkillLoader:
    """Zero-RAM progressive loader: indexes frontmatter only, loads body on invocation."""

    def __init__(
        self,
        skills_dir: Path | str | None = None,
        *,
        scanner: SkillScanner | None = None,
        lockfile_path: Path | str | None = None,
    ) -> None:
        default_dir = _REPO_ROOT / "skills" / "runtime"
        self._skills_dir = Path(skills_dir) if skills_dir is not None else default_dir
        self._skills_dirs: tuple[Path, ...] = (
            (Path(skills_dir),)
            if skills_dir is not None
            else (default_dir, _REPO_ROOT / "skills" / "learned")
        )
        self._scanner = scanner or SkillScanner()
        if lockfile_path is not None:
            self._lockfile_path: Path | None = Path(lockfile_path)
        elif skills_dir is None:
            self._lockfile_path = DEFAULT_LOCKFILE_PATH
        else:
            self._lockfile_path = self._discover_lockfile(self._skills_dir)
        self._index: dict[str, RuntimeSkillMeta] | None = None

    @staticmethod
    def _discover_lockfile(skills_dir: Path) -> Path | None:
        for cand in (
            skills_dir / "skills-lock.json",
            skills_dir.parent / "skills-lock.json",
            skills_dir.parent.parent / "skills-lock.json",
        ):
            if cand.is_file():
                return cand
        return None

    def refresh_index(self) -> list[RuntimeSkillMeta]:
        """Scan frontmatter headers only (no bodies retained in RAM)."""
        index: dict[str, RuntimeSkillMeta] = {}
        for base_dir in self._skills_dirs:
            if not base_dir.is_dir():
                continue
            for skill_md in sorted(base_dir.glob("*/SKILL.md")):
                if is_symlink_or_junction(skill_md.parent) or is_symlink_or_junction(skill_md):
                    continue
                raw = skill_md.read_text(encoding="utf-8")
                fields, raw_fm, _ = parse_skill_frontmatter(raw)
                if not raw_fm:
                    continue
                name = fields.get("name", "").strip()
                desc = fields.get("description", "").strip()
                if not name or name != skill_md.parent.name or not desc:
                    continue
                if name in index:
                    continue
                dmi = fields.get("disable-model-invocation", "").strip().lower() == "true"
                index[name] = RuntimeSkillMeta(
                    name=name,
                    description=desc,
                    path=skill_md,
                    disable_model_invocation=dmi,
                )
        self._index = index
        return list(index.values())

    def list_metadata(self) -> list[RuntimeSkillMeta]:
        """Return cached tiny metadata descriptors (lazy-loaded once)."""
        if self._index is None:
            return self.refresh_index()
        return list(self._index.values())

    def match_invocation(self, user_text: str) -> RuntimeSkillMeta | None:
        """Match explicit `/skill-name` slash prefix in `user_text`."""
        stripped = user_text.strip()
        if not stripped.startswith("/"):
            return None
        parts = stripped[1:].split(None, 1)
        if not parts:
            return None
        cmd = parts[0].strip().lower()
        if self._index is None:
            self.refresh_index()
        assert self._index is not None
        return self._index.get(cmd)

    def load_skill_body(self, name: str) -> str | None:
        """Read, verify SHA-256 lockfile, and security-scan SKILL.md strictly on demand."""
        if self._index is None:
            self.refresh_index()
        assert self._index is not None
        meta = self._index.get(name)
        if meta is None or not meta.path.is_file():
            return None
        if is_symlink_or_junction(meta.path.parent) or is_symlink_or_junction(meta.path):
            return None
        if self._lockfile_path is not None:
            ok_lock, reason = verify_skill_against_lockfile(meta.path.parent, self._lockfile_path)
            if not ok_lock:
                logger.warning("skill_loader.lockfile_rejected skill=%s reason=%s", name, reason)
                return None
        scan = self._scanner.scan_directory(
            meta.path.parent, expected_dir_name=meta.path.parent.name
        )
        if not scan.passed:
            return None
        content = meta.path.read_text(encoding="utf-8")
        _, _, body = parse_skill_frontmatter(content)
        return body
