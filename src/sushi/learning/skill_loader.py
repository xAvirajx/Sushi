"""Progressive-disclosure runtime loader for `skills/runtime/` SKILL.md modules."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sushi.body.path_jail import is_symlink_or_junction
from sushi.learning.skill_scanner import SkillScanner, parse_skill_frontmatter


@dataclass(frozen=True, slots=True)
class RuntimeSkillMeta:
    """Tiny upfront metadata descriptor (body is NOT loaded until invoked)."""

    name: str
    description: str
    path: Path
    disable_model_invocation: bool = False


class RuntimeSkillLoader:
    """Zero-RAM progressive loader: indexes frontmatter only, loads body on invocation."""

    def __init__(
        self,
        skills_dir: Path | str | None = None,
        *,
        scanner: SkillScanner | None = None,
    ) -> None:
        self._skills_dir = (
            Path(skills_dir)
            if skills_dir is not None
            else Path(__file__).resolve().parents[3] / "skills" / "runtime"
        )
        self._scanner = scanner or SkillScanner()
        self._index: dict[str, RuntimeSkillMeta] | None = None

    def refresh_index(self) -> list[RuntimeSkillMeta]:
        """Scan frontmatter headers only (no bodies retained in RAM)."""
        index: dict[str, RuntimeSkillMeta] = {}
        if not self._skills_dir.is_dir():
            self._index = index
            return []
        for skill_md in sorted(self._skills_dir.glob("*/SKILL.md")):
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
        """Read and security-scan the full `SKILL.md` body strictly on demand."""
        if self._index is None:
            self.refresh_index()
        assert self._index is not None
        meta = self._index.get(name)
        if meta is None or not meta.path.is_file():
            return None
        if is_symlink_or_junction(meta.path.parent) or is_symlink_or_junction(meta.path):
            return None
        scan = self._scanner.scan_directory(
            meta.path.parent, expected_dir_name=meta.path.parent.name
        )
        if not scan.passed:
            return None
        content = meta.path.read_text(encoding="utf-8")
        _, _, body = parse_skill_frontmatter(content)
        return body
