"""Path-jailed 7-file workspace scaffolder with YELLOW create and RED overwrite gates."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path

from sushi.body.path_jail import is_protected_relative_path
from sushi.body.safety import ExecutionRequest, SafetyError, SafetyGate
from sushi.bridge.models import BridgeSafetyError
from sushi.bridge.safety_guard import validate_workspace_paths
from sushi.orchestra.models import OrchestraScaffoldError, ScaffoldResult

REQUIRED_SCAFFOLD_FILES: tuple[str, ...] = (
    "AGENTS.md",
    ".specify/memory/constitution.md",
    "spec.md",
    "design.md",
    "GLOSSARY.md",
    "implementationprogress.md",
    "lessons.md",
)

EDITABLE_BUILD_SCAFFOLD_FILES: tuple[str, ...] = (
    "AGENTS.md",
    "CLAUDE.md",
    ".specify/memory/constitution.md",
    "spec.md",
    "design.md",
    "GLOSSARY.md",
    "implementationprogress.md",
)


def _render_scaffold_templates(
    *,
    goal: str,
    research_summary: str,
    grill_answers: Mapping[str, str],
) -> dict[str, str]:
    answers_md = "\n".join(
        f"- **{k}:** {v}" for k, v in sorted(grill_answers.items()) if v.strip()
    )
    if not answers_md:
        answers_md = "- **scope:** Minimal verified vertical slice"

    agents_text = (
        "# Project Agent Rules\n\n"
        "- Follow TDD (failing test first), `shell=False`, and surgical edits.\n"
        "- Keep core architecture docs (`spec.md`, `design.md`, `implementationprogress.md`, "
        "`lessons.md`) synced.\n"
    )
    constitution_text = (
        "# Project Constitution\n\n"
        "1. Simplicity first; zero speculative abstractions.\n"
        "2. Fail loud on errors; zero silent `except: pass`.\n"
        "3. Verify every slice with deterministic tests before completion.\n"
    )
    spec_text = (
        f"# Specification\n\n## Goal\n{goal.strip()}\n\n"
        f"## Research Findings\n{research_summary.strip() or 'Pending.'}\n\n"
        f"## Frontier Grill Decisions\n{answers_md}\n"
    )
    design_text = (
        f"# Architecture & Design\n\n## Overview\n{goal.strip()}\n\n"
        "## Decisions\n- Scoped vertical slice driven by `spec.md`.\n"
    )
    glossary_text = "# Glossary\n\n- **Orchestra Run:** Resumable research-grill-build-QA flow.\n"
    progress_text = f"# Implementation Progress\n\n- [ ] Active goal: {goal.strip()}\n"
    lessons_text = "# Lessons Learned\n\n- Evidence-gated entries only.\n"

    return {
        "AGENTS.md": agents_text,
        "CLAUDE.md": agents_text,
        ".specify/memory/constitution.md": constitution_text,
        "spec.md": spec_text,
        "design.md": design_text,
        "GLOSSARY.md": glossary_text,
        "implementationprogress.md": progress_text,
        "lessons.md": lessons_text,
    }


class WorkspaceScaffolder:
    """Generates path-jailed 7-file + `CLAUDE.md` workspace artifacts via `SafetyGate`."""

    def __init__(self, *, safety_gate: SafetyGate) -> None:
        self._safety_gate = safety_gate

    async def scaffold_workspace(
        self,
        *,
        workspace_root: Path,
        goal: str,
        research_summary: str,
        grill_answers: Mapping[str, str],
        session_id: str = "default",
        overwrite_existing: bool = False,
        extra_relative_paths: Sequence[Path] = (),
    ) -> ScaffoldResult:
        """Create missing 7-file docs (`YELLOW`) or overwrite existing (`RED` fail-closed)."""
        all_rel: list[str] = list(REQUIRED_SCAFFOLD_FILES) + ["CLAUDE.md"]
        extra_rel_strs: list[str] = [str(extra) for extra in extra_relative_paths]
        if extra_rel_strs:
            try:
                extra_root, extra_resolved = validate_workspace_paths(
                    workspace_root, extra_rel_strs
                )
            except BridgeSafetyError as exc:
                raise OrchestraScaffoldError(str(exc)) from exc
            for r_extra in extra_resolved:
                rel_extra = r_extra.relative_to(extra_root).as_posix()
                if is_protected_relative_path(rel_extra):
                    raise OrchestraScaffoldError(
                        f"Refusing to scaffold protected extra path '{rel_extra}'."
                    )
            all_rel.extend(extra_rel_strs)

        try:
            root, resolved_targets = validate_workspace_paths(workspace_root, all_rel)
        except BridgeSafetyError as exc:
            raise OrchestraScaffoldError(str(exc)) from exc

        templates = _render_scaffold_templates(
            goal=goal,
            research_summary=research_summary,
            grill_answers=grill_answers,
        )
        existing_rel: list[str] = []
        missing_rel: list[str] = []
        for _rel_str, resolved in zip(all_rel, resolved_targets, strict=True):
            rel_norm = resolved.relative_to(root).as_posix()
            if resolved.exists():
                existing_rel.append(rel_norm)
            else:
                missing_rel.append(rel_norm)

        # Exempt built-in target-workspace scaffold docs from Sushi core immutable-file block
        # (arbitrary extra_relative_paths still fail closed above via is_protected_relative_path).
        gate_targets = [
            p
            for p in all_rel
            if p.strip().lower() not in {"lessons.md", "agents.md", "claude.md"}
        ]

        def _write_atomically_verified() -> list[str]:
            try:
                checked_root, checked_targets = validate_workspace_paths(workspace_root, all_rel)
            except BridgeSafetyError as exc:
                raise OrchestraScaffoldError(str(exc)) from exc

            written_inside: list[str] = []
            for resolved_dest in checked_targets:
                rel_norm = resolved_dest.relative_to(checked_root).as_posix()
                content = templates.get(rel_norm)
                if content is None:
                    written_inside.append(rel_norm)
                    continue
                if resolved_dest.exists() and not overwrite_existing:
                    written_inside.append(rel_norm)
                    continue
                resolved_dest.parent.mkdir(parents=True, exist_ok=True)
                tmp_path = resolved_dest.with_name(f".{resolved_dest.name}.tmp-{os.getpid()}")
                try:
                    tmp_path.write_text(content, encoding="utf-8")
                    os.replace(tmp_path, resolved_dest)
                finally:
                    tmp_path.unlink(missing_ok=True)
                written_inside.append(rel_norm)
            return written_inside

        overwriting = bool(overwrite_existing and existing_rel)
        if overwriting:
            req = ExecutionRequest(
                tool_name="overwrite_file",
                tier_level=0,
                args={
                    "workspace_name": root.name,
                    "overwrite": True,
                    "file_count": len(existing_rel),
                    "target_paths": gate_targets,
                },
                session_id=session_id,
                source="orchestra_scaffold",
                summary=f"Overwrite {len(existing_rel)} existing workspace doc(s) in {root.name}",
            )
            try:
                res = await self._safety_gate.gate_and_execute(
                    req,
                    executor=_write_atomically_verified,
                )
            except SafetyError as exc:
                raise OrchestraScaffoldError(str(exc)) from exc
            used_tier = res.safety_tier
        else:
            req = ExecutionRequest(
                tool_name="create_workspace_item",
                tier_level=0,
                args={
                    "workspace_name": root.name,
                    "count": len(missing_rel),
                    "target_paths": gate_targets,
                },
                session_id=session_id,
                source="orchestra_scaffold",
            )
            try:
                res = await self._safety_gate.gate_and_execute(
                    req,
                    executor=_write_atomically_verified,
                )
            except SafetyError as exc:
                raise OrchestraScaffoldError(str(exc)) from exc
            used_tier = res.safety_tier

        written_paths = list(res.output or ())

        return ScaffoldResult(
            workspace_root=str(root),
            scaffold_paths=tuple(dict.fromkeys(written_paths)),
            safety_tier=used_tier,
            overwrote_existing=overwriting,
        )
