"""Cross-model Visual QA adapter evaluating `before.png` vs `after.png`."""

from __future__ import annotations

import asyncio
import base64
import logging
from pathlib import Path
from typing import Literal

from sushi.body.path_jail import is_symlink_or_junction
from sushi.body.safety import SafetyTier
from sushi.core.config import SushiConfig
from sushi.core.router import ImagePart, LLMRouter
from sushi.orchestra.models import VisualQaProtocol
from sushi.verification.critic import VisualVlmCritic
from sushi.verification.models import (
    CriticUnavailableError,
    EvidenceBundle,
    VerificationSpec,
    VisualCriticVerdict,
)

logger = logging.getLogger(__name__)

_MAX_SCREENSHOT_BYTES = 2 * 1024 * 1024


def _load_image_part(path: Path) -> ImagePart:
    candidate = path.expanduser()
    if is_symlink_or_junction(candidate) or is_symlink_or_junction(candidate.parent):
        raise ValueError(f"Visual QA screenshot '{candidate}' cannot be a symlink or junction.")
    resolved = candidate.resolve(strict=False)
    if is_symlink_or_junction(resolved):
        raise ValueError(f"Visual QA screenshot '{resolved}' cannot be a symlink or junction.")
    if not resolved.is_file():
        raise CriticUnavailableError(f"Visual QA screenshot missing: {resolved}")
    raw = resolved.read_bytes()
    if not raw or len(raw) > _MAX_SCREENSHOT_BYTES:
        raise CriticUnavailableError(
            f"Visual QA screenshot '{resolved.name}' empty or exceeds 2 MiB cap."
        )
    mime: Literal["image/png", "image/jpeg"] = (
        "image/jpeg" if resolved.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
    )
    return ImagePart(
        mime_type=mime,
        data_b64=base64.b64encode(raw).decode("ascii"),
    )


class CrossModelVisualQa(VisualQaProtocol):
    """Delegates before/after screenshot QA strictly to a cross-provider `VisualVlmCritic`."""

    def __init__(
        self,
        *,
        router: LLMRouter,
        config: SushiConfig | None = None,
    ) -> None:
        self._router = router
        self._config = config
        self._vlm_critic = VisualVlmCritic(router)

    async def evaluate_visual_diff(
        self,
        before_path: Path,
        after_path: Path,
        *,
        goal: str,
        generator_provider: str = "gemini",
        generator_model: str = "",
        dom_excerpt: str = "",
    ) -> VisualCriticVerdict:
        """Evaluate before/after screenshots with strict cross-provider independence."""
        before_part, after_part = await asyncio.gather(
            asyncio.to_thread(_load_image_part, before_path),
            asyncio.to_thread(_load_image_part, after_path),
        )
        spec = VerificationSpec(
            task_id="orchestra-visual-qa",
            session_id="orchestra",
            goal=goal,
            safety_tier=SafetyTier.GREEN,
            generator_provider=generator_provider,
            generator_model=generator_model,
        )
        evidence = EvidenceBundle(
            attempt=1,
            dom_excerpt=dom_excerpt[:1200],
            screenshot_ref=str(after_path),
        )
        return await self._vlm_critic.evaluate(
            spec,
            evidence,
            before_image=before_part,
            after_image=after_part,
        )
