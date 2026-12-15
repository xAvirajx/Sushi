"""Optional user-editable style_profile.md loader and ONE_SHOT ramble_to_brief formatter."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from sushi.core.config import SushiConfig

_EM_DASH_RE = re.compile(r"\s*—\s*")
_ACTION_CUE_RE = re.compile(
    r"\b(?:need to|have to|must|should|remember to|todo|to-do|fix|email|send|check|"
    r"call|schedule|review|confirm|verify|update|build|test|finish|karo|karna|bhejo)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class StyleProfile:
    """Parsed style_profile.md rules for LLM drafting and TTS output filtering."""

    loaded: bool
    source_path: str
    raw_text: str
    tone_rules: tuple[str, ...]
    banned_phrases: tuple[str, ...]
    punctuation_rules: tuple[str, ...]

    def prompt_instruction(self, *, max_chars: int = 800) -> str:
        """Compact instruction snippet injected into dynamic prompt context."""
        if not self.loaded:
            return ""
        parts: list[str] = ["[Voice Style Profile]"]
        if self.tone_rules:
            parts.append("Tone: " + "; ".join(self.tone_rules))
        if self.banned_phrases:
            parts.append("Avoid words/phrases: " + ", ".join(self.banned_phrases))
        if self.punctuation_rules:
            parts.append("Punctuation: " + "; ".join(self.punctuation_rules))
        text = " | ".join(parts)
        return text[:max_chars]

    def filter_for_tts(self, text: str) -> str:
        """Apply punctuation and banned-phrase cleanup cleanly before TTS synthesis."""
        if not text:
            return ""
        out = text
        for rule in self.punctuation_rules:
            low = rule.lower()
            if "em-dash" in low or "em dash" in low or "—" in rule:
                out = _EM_DASH_RE.sub(", ", out)
        for phrase in self.banned_phrases:
            if not phrase:
                continue
            pattern = re.compile(rf"\b{re.escape(phrase)}\b", re.IGNORECASE)
            out = pattern.sub("", out)
        out = re.sub(r"\s+([,.;!?])", r"\1", out)
        out = re.sub(r"\s{2,}", " ", out).strip()
        return out


def _empty_style_profile() -> StyleProfile:
    return StyleProfile(
        loaded=False,
        source_path="",
        raw_text="",
        tone_rules=(),
        banned_phrases=(),
        punctuation_rules=(),
    )


def load_style_profile(config: SushiConfig) -> StyleProfile:
    """Load optional style_profile.md from explicit path, data_dir, or config_dir (0 MB RSS)."""
    candidates: list[Path] = []
    if config.style_profile_path.strip():
        candidates.append(Path(config.style_profile_path.strip()))
    candidates.append(Path(config.data_dir) / "style_profile.md")
    candidates.append(Path(config.config_dir) / "style_profile.md")

    target: Path | None = None
    for cand in candidates:
        if cand.is_file():
            target = cand
            break
    if target is None:
        return _empty_style_profile()

    raw = target.read_text(encoding="utf-8", errors="replace").strip()
    if not raw:
        return _empty_style_profile()

    section = "tone"
    tone: list[str] = []
    banned: list[str] = []
    punct: list[str] = []

    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            hdr = line.lstrip("#").strip().lower()
            if "ban" in hdr or "avoid" in hdr:
                section = "banned"
            elif "punct" in hdr or "speech" in hdr:
                section = "punctuation"
            else:
                section = "tone"
            continue
        item = re.sub(r"^[-*+]\s+", "", line).strip()
        if not item:
            continue
        if section == "banned":
            for sub in item.split(","):
                tok = sub.strip().strip("`\"'")
                if tok:
                    banned.append(tok)
        elif section == "punctuation":
            punct.append(item)
        else:
            tone.append(item)

    return StyleProfile(
        loaded=True,
        source_path=str(target),
        raw_text=raw[:2000],
        tone_rules=tuple(tone),
        banned_phrases=tuple(dict.fromkeys(banned)),
        punctuation_rules=tuple(punct),
    )


@dataclass(frozen=True, slots=True)
class RambleBrief:
    """Structured action brief + TODO checklist produced from a long ONE_SHOT voice ramble."""

    summary: str
    todos: tuple[str, ...]
    key_points: tuple[str, ...]
    markdown: str
    tts_summary: str


def is_long_ramble(text: str, *, word_threshold: int = 80) -> bool:
    """Return True when a ONE_SHOT transcript is long enough to merit ramble_to_brief."""
    words = [w for w in re.split(r"\s+", (text or "").strip()) if w]
    return len(words) >= word_threshold


def _clean_clause(sentence: str) -> str:
    cleaned = re.sub(
        r"^(?:okay|ok|so|well|also|and|wait|another thing is|finally|please)\s+"
        r"(?:so|also|remember to|make sure we|we really)?\s*",
        "",
        sentence.strip(),
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .,")
    if not cleaned:
        return ""
    return cleaned[0].upper() + cleaned[1:]


def ramble_to_brief(text: str) -> RambleBrief:
    """Convert a multi-sentence voice ramble into a concise action brief and TODO list."""
    raw = re.sub(r"\s+", " ", (text or "").strip())
    if not raw:
        return RambleBrief(
            summary="No spoken content captured.",
            todos=(),
            key_points=(),
            markdown=(
                "## Brief Summary\nNo spoken content captured.\n\n"
                "## Action Items (TODO)\n- None\n"
            ),
            tts_summary="No spoken content was captured.",
        )

    sentences = [
        s.strip()
        for s in re.split(r"(?<=[.!?।])\s+|(?:\band also\b|\balso remember to\b)", raw)
        if s and s.strip()
    ]
    todos: list[str] = []
    key_points: list[str] = []

    for sent in sentences:
        # Split compound clauses joined by " and " when both sides contain action cues
        sub_clauses = re.split(r"\s+\band\b\s+", sent, flags=re.IGNORECASE)
        for clause in sub_clauses:
            norm = _clean_clause(clause)
            if len(norm) < 8:
                continue
            if _ACTION_CUE_RE.search(norm):
                if norm not in todos:
                    todos.append(norm)
            elif norm not in key_points:
                key_points.append(norm)

    if not todos and sentences:
        for sent in sentences[:3]:
            norm = _clean_clause(sent)
            if norm and norm not in todos:
                todos.append(norm)

    if not key_points:
        key_points = [t for t in todos[:3]]

    summary_lead = _clean_clause(sentences[0]) if sentences else raw[:140]
    summary = f"{summary_lead}. Captured {len(todos)} action item(s)."

    lines: list[str] = [
        "## Brief Summary",
        summary,
        "",
        "## Action Items (TODO)",
    ]
    for item in todos[:10]:
        lines.append(f"- [ ] {item}")
    lines.extend(["", "## Key Points"])
    for pt in key_points[:6]:
        lines.append(f"- {pt}")

    top_spoken = "; ".join(todos[:3]) if todos else summary_lead
    tts_summary = (
        f"Here is your action brief with {len(todos)} tasks. Top items: {top_spoken}."
    )
    return RambleBrief(
        summary=summary,
        todos=tuple(todos[:10]),
        key_points=tuple(key_points[:6]),
        markdown="\n".join(lines),
        tts_summary=tts_summary,
    )


__all__ = [
    "RambleBrief",
    "StyleProfile",
    "is_long_ramble",
    "load_style_profile",
    "ramble_to_brief",
]
