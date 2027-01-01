"""Unified Liquid Glass theme registry and persistence for Project Sushi."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

VALID_ACCENTS: tuple[str, ...] = ("teal", "rust", "obsidian", "cobalt", "sage", "cyber")
VALID_APPEARANCES: tuple[str, ...] = ("dark", "light")

DEFAULT_ACCENT = "teal"
DEFAULT_APPEARANCE = "dark"
DEFAULT_REDUCE_TRANSPARENCY = False

_ACCENT_ALIASES: dict[str, str] = {
    "teal": "teal",
    "default": "teal",
    "ocean": "teal",
    "oceanic": "teal",
    "aqua": "teal",
    "cyan": "teal",
    "rust": "rust",
    "copper": "rust",
    "terracotta": "rust",
    "burnt": "rust",
    "burnt orange": "rust",
    "orange": "rust",
    "amber": "rust",
    "obsidian": "obsidian",
    "monochrome": "obsidian",
    "platinum": "obsidian",
    "silver": "obsidian",
    "charcoal": "obsidian",
    "black": "obsidian",
    "cobalt": "cobalt",
    "sapphire": "cobalt",
    "blue": "cobalt",
    "navy": "cobalt",
    "sage": "sage",
    "moss": "sage",
    "eucalyptus": "sage",
    "mint": "sage",
    "green": "sage",
    "emerald": "sage",
    "cyber": "cyber",
    "cyberpunk": "cyber",
    "neon": "cyber",
    "synthwave": "cyber",
    "magenta": "cyber",
}

_THEME_ACCENT_RE = re.compile(
    r"^(?:(?:please|can you|could you)\s+)?"
    r"(?:switch|change|set|use|make|apply)\s+"
    r"(?:(?:the|my|your|ui)\s+)?(?:theme|color|colour|palette|accent)"
    r"(?:\s+(?:theme|color|colour))?\s*(?:to|=|:)?\s*"
    r"(?:(?:the|a)\s+)?([a-z][a-z\s-]{1,28}?)"
    r"(?:\s+(?:theme|color|colour|mode|glass|accent|frost))?(?:\s+please)?[.!]?$",
    re.IGNORECASE,
)
_APPEARANCE_RE = re.compile(
    r"^(?:(?:please|can you|could you)\s+)?"
    r"(?:switch|change|set|use|enable|turn\s+on)\s+"
    r"(?:(?:the|my|your|to)\s+)?(dark|light)\s*(?:mode|glass|frost|theme|appearance)"
    r"(?:\s+please)?[.!]?$",
    re.IGNORECASE,
)
_TRANSPARENCY_RE = re.compile(
    r"^(?:(?:please|can you|could you)\s+)?"
    r"(reduce\s+transparency|turn\s+off\s+transparency|disable\s+(?:blur|transparency|glass)|"
    r"enable\s+reduce\s+transparency|enable\s+full\s+(?:liquid\s+)?glass|"
    r"restore\s+(?:liquid\s+)?glass|turn\s+on\s+(?:blur|transparency|liquid\s+glass))"
    r"(?:\s+please)?[.!]?$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class NativeThemePalette:
    """Calibrated WCAG-AA palette tokens shared by Native Pill, GuideHud, and Annotations."""

    accent: str
    appearance: str
    label: str
    bg_rgba: tuple[int, int, int, int]
    bg_solid_rgba: tuple[int, int, int, int]
    scrim_rgba: tuple[int, int, int, int]
    rim_rgba: tuple[int, int, int, int]
    accent_rgba: tuple[int, int, int, int]
    accent_soft_rgba: tuple[int, int, int, int]
    ink_rgba: tuple[int, int, int, int]
    muted_ink_rgba: tuple[int, int, int, int]
    danger_rgba: tuple[int, int, int, int]
    warn_rgba: tuple[int, int, int, int]
    good_rgba: tuple[int, int, int, int]
    theme_hex: str
    accent_hex: str
    ink_hex: str
    overlay_bg_hex: str
    overlay_text_hex: str
    overlay_accent_hex: str
    acrylic_abgr: int

    def effective_bg_rgba(self, *, reduce_transparency: bool) -> tuple[int, int, int, int]:
        """Return translucent glass fill or solid fallback fill."""
        return self.bg_solid_rgba if reduce_transparency else self.bg_rgba

    def to_dict(self) -> dict[str, Any]:
        """Serialize JSON-safe color summary for HTTP/WS clients."""
        return {
            "accent": self.accent,
            "appearance": self.appearance,
            "label": self.label,
            "theme_hex": self.theme_hex,
            "accent_hex": self.accent_hex,
            "ink_hex": self.ink_hex,
            "overlay_bg_hex": self.overlay_bg_hex,
            "overlay_text_hex": self.overlay_text_hex,
            "overlay_accent_hex": self.overlay_accent_hex,
        }


_PALETTES: dict[tuple[str, str], NativeThemePalette] = {
    ("teal", "dark"): NativeThemePalette(
        accent="teal",
        appearance="dark",
        label="Deep Oceanic Teal",
        bg_rgba=(10, 26, 30, 152),
        bg_solid_rgba=(11, 29, 34, 246),
        scrim_rgba=(8, 22, 26, 196),
        rim_rgba=(153, 246, 228, 128),
        accent_rgba=(20, 184, 166, 255),
        accent_soft_rgba=(45, 212, 191, 96),
        ink_rgba=(240, 253, 250, 255),
        muted_ink_rgba=(167, 222, 214, 245),
        danger_rgba=(248, 113, 113, 255),
        warn_rgba=(251, 191, 36, 255),
        good_rgba=(45, 212, 191, 255),
        theme_hex="#0A1A1E",
        accent_hex="#2DD4BF",
        ink_hex="#F0FDFA",
        overlay_bg_hex="#0A1A1E",
        overlay_text_hex="#F0FDFA",
        overlay_accent_hex="#2DD4BF",
        acrylic_abgr=0x881E1A0A,
    ),
    ("teal", "light"): NativeThemePalette(
        accent="teal",
        appearance="light",
        label="Seafoam Light Frost",
        bg_rgba=(242, 251, 250, 206),
        bg_solid_rgba=(244, 251, 250, 248),
        scrim_rgba=(232, 246, 244, 224),
        rim_rgba=(255, 255, 255, 232),
        accent_rgba=(13, 148, 136, 255),
        accent_soft_rgba=(20, 184, 166, 72),
        ink_rgba=(10, 34, 38, 255),
        muted_ink_rgba=(42, 85, 92, 245),
        danger_rgba=(220, 38, 38, 255),
        warn_rgba=(180, 83, 9, 255),
        good_rgba=(13, 148, 136, 255),
        theme_hex="#F2FBFA",
        accent_hex="#0D9488",
        ink_hex="#0A2226",
        overlay_bg_hex="#F2FBFA",
        overlay_text_hex="#0A2226",
        overlay_accent_hex="#0D9488",
        acrylic_abgr=0xB8FAFBF2,
    ),
    ("rust", "dark"): NativeThemePalette(
        accent="rust",
        appearance="dark",
        label="Burnished Copper Rust",
        bg_rgba=(28, 16, 12, 156),
        bg_solid_rgba=(32, 18, 13, 246),
        scrim_rgba=(24, 13, 9, 200),
        rim_rgba=(253, 186, 116, 132),
        accent_rgba=(234, 88, 12, 255),
        accent_soft_rgba=(251, 146, 60, 102),
        ink_rgba=(255, 247, 237, 255),
        muted_ink_rgba=(245, 203, 179, 245),
        danger_rgba=(248, 113, 113, 255),
        warn_rgba=(251, 191, 36, 255),
        good_rgba=(251, 146, 60, 255),
        theme_hex="#1C100C",
        accent_hex="#FB923C",
        ink_hex="#FFF7ED",
        overlay_bg_hex="#1C100C",
        overlay_text_hex="#FFF7ED",
        overlay_accent_hex="#FB923C",
        acrylic_abgr=0x900C101C,
    ),
    ("rust", "light"): NativeThemePalette(
        accent="rust",
        appearance="light",
        label="Warm Alabaster Copper",
        bg_rgba=(255, 247, 241, 208),
        bg_solid_rgba=(255, 248, 242, 248),
        scrim_rgba=(252, 238, 228, 224),
        rim_rgba=(255, 255, 255, 235),
        accent_rgba=(194, 65, 12, 255),
        accent_soft_rgba=(234, 88, 12, 72),
        ink_rgba=(38, 18, 11, 255),
        muted_ink_rgba=(108, 56, 36, 245),
        danger_rgba=(220, 38, 38, 255),
        warn_rgba=(180, 83, 9, 255),
        good_rgba=(194, 65, 12, 255),
        theme_hex="#FFF7F1",
        accent_hex="#C2410C",
        ink_hex="#26120B",
        overlay_bg_hex="#FFF7F1",
        overlay_text_hex="#26120B",
        overlay_accent_hex="#C2410C",
        acrylic_abgr=0xB8F1F7FF,
    ),
    ("obsidian", "dark"): NativeThemePalette(
        accent="obsidian",
        appearance="dark",
        label="Smoked Obsidian Glass",
        bg_rgba=(15, 17, 21, 164),
        bg_solid_rgba=(18, 20, 25, 246),
        scrim_rgba=(12, 14, 18, 204),
        rim_rgba=(226, 232, 240, 128),
        accent_rgba=(226, 232, 240, 255),
        accent_soft_rgba=(226, 232, 240, 84),
        ink_rgba=(248, 250, 252, 255),
        muted_ink_rgba=(190, 200, 214, 245),
        danger_rgba=(248, 113, 113, 255),
        warn_rgba=(251, 191, 36, 255),
        good_rgba=(226, 232, 240, 255),
        theme_hex="#0F1115",
        accent_hex="#E2E8F0",
        ink_hex="#F8FAFC",
        overlay_bg_hex="#0F1115",
        overlay_text_hex="#F8FAFC",
        overlay_accent_hex="#E2E8F0",
        acrylic_abgr=0x9415110F,
    ),
    ("obsidian", "light"): NativeThemePalette(
        accent="obsidian",
        appearance="light",
        label="Pearl Crystal Frost",
        bg_rgba=(248, 250, 252, 210),
        bg_solid_rgba=(248, 250, 252, 248),
        scrim_rgba=(238, 242, 246, 224),
        rim_rgba=(255, 255, 255, 238),
        accent_rgba=(51, 65, 85, 255),
        accent_soft_rgba=(100, 116, 139, 64),
        ink_rgba=(15, 23, 42, 255),
        muted_ink_rgba=(71, 85, 105, 245),
        danger_rgba=(220, 38, 38, 255),
        warn_rgba=(180, 83, 9, 255),
        good_rgba=(51, 65, 85, 255),
        theme_hex="#F8FAFC",
        accent_hex="#334155",
        ink_hex="#0F172A",
        overlay_bg_hex="#F8FAFC",
        overlay_text_hex="#0F172A",
        overlay_accent_hex="#334155",
        acrylic_abgr=0xBCFCFAF8,
    ),
    ("cobalt", "dark"): NativeThemePalette(
        accent="cobalt",
        appearance="dark",
        label="Electric Sapphire Glass",
        bg_rgba=(11, 20, 38, 156),
        bg_solid_rgba=(13, 24, 44, 246),
        scrim_rgba=(9, 16, 32, 202),
        rim_rgba=(147, 197, 253, 128),
        accent_rgba=(59, 130, 246, 255),
        accent_soft_rgba=(96, 165, 250, 96),
        ink_rgba=(239, 246, 255, 255),
        muted_ink_rgba=(179, 208, 247, 245),
        danger_rgba=(248, 113, 113, 255),
        warn_rgba=(251, 191, 36, 255),
        good_rgba=(96, 165, 250, 255),
        theme_hex="#0B1426",
        accent_hex="#60A5FA",
        ink_hex="#EFF6FF",
        overlay_bg_hex="#0B1426",
        overlay_text_hex="#EFF6FF",
        overlay_accent_hex="#60A5FA",
        acrylic_abgr=0x8E26140B,
    ),
    ("cobalt", "light"): NativeThemePalette(
        accent="cobalt",
        appearance="light",
        label="Glacier Sapphire Frost",
        bg_rgba=(241, 246, 255, 208),
        bg_solid_rgba=(242, 247, 255, 248),
        scrim_rgba=(230, 239, 254, 224),
        rim_rgba=(255, 255, 255, 235),
        accent_rgba=(29, 78, 216, 255),
        accent_soft_rgba=(59, 130, 246, 72),
        ink_rgba=(15, 28, 62, 255),
        muted_ink_rgba=(52, 76, 132, 245),
        danger_rgba=(220, 38, 38, 255),
        warn_rgba=(180, 83, 9, 255),
        good_rgba=(29, 78, 216, 255),
        theme_hex="#F1F6FF",
        accent_hex="#1D4ED8",
        ink_hex="#0F1C3E",
        overlay_bg_hex="#F1F6FF",
        overlay_text_hex="#0F1C3E",
        overlay_accent_hex="#1D4ED8",
        acrylic_abgr=0xB8FFF6F1,
    ),
    ("sage", "dark"): NativeThemePalette(
        accent="sage",
        appearance="dark",
        label="Botanical Mist Glass",
        bg_rgba=(12, 26, 20, 152),
        bg_solid_rgba=(14, 30, 23, 246),
        scrim_rgba=(10, 21, 16, 200),
        rim_rgba=(167, 243, 208, 122),
        accent_rgba=(16, 185, 129, 255),
        accent_soft_rgba=(52, 211, 153, 92),
        ink_rgba=(236, 253, 245, 255),
        muted_ink_rgba=(171, 224, 200, 245),
        danger_rgba=(248, 113, 113, 255),
        warn_rgba=(251, 191, 36, 255),
        good_rgba=(52, 211, 153, 255),
        theme_hex="#0C1A14",
        accent_hex="#34D399",
        ink_hex="#ECFDF5",
        overlay_bg_hex="#0C1A14",
        overlay_text_hex="#ECFDF5",
        overlay_accent_hex="#34D399",
        acrylic_abgr=0x8C141A0C,
    ),
    ("sage", "light"): NativeThemePalette(
        accent="sage",
        appearance="light",
        label="Eucalyptus Mist Frost",
        bg_rgba=(242, 252, 247, 206),
        bg_solid_rgba=(244, 252, 248, 248),
        scrim_rgba=(231, 247, 239, 224),
        rim_rgba=(255, 255, 255, 232),
        accent_rgba=(5, 150, 105, 255),
        accent_soft_rgba=(16, 185, 129, 68),
        ink_rgba=(12, 40, 29, 255),
        muted_ink_rgba=(45, 96, 75, 245),
        danger_rgba=(220, 38, 38, 255),
        warn_rgba=(180, 83, 9, 255),
        good_rgba=(5, 150, 105, 255),
        theme_hex="#F2FCF7",
        accent_hex="#059669",
        ink_hex="#0C281D",
        overlay_bg_hex="#F2FCF7",
        overlay_text_hex="#0C281D",
        overlay_accent_hex="#059669",
        acrylic_abgr=0xB8F7FCF2,
    ),
    ("cyber", "dark"): NativeThemePalette(
        accent="cyber",
        appearance="dark",
        label="Neon Cyber Glass",
        bg_rgba=(10, 12, 28, 160),
        bg_solid_rgba=(12, 14, 34, 246),
        scrim_rgba=(8, 10, 24, 204),
        rim_rgba=(255, 43, 214, 138),
        accent_rgba=(0, 240, 255, 255),
        accent_soft_rgba=(255, 43, 214, 96),
        ink_rgba=(236, 254, 255, 255),
        muted_ink_rgba=(165, 243, 252, 245),
        danger_rgba=(255, 77, 109, 255),
        warn_rgba=(251, 191, 36, 255),
        good_rgba=(0, 240, 255, 255),
        theme_hex="#0A0C1C",
        accent_hex="#00F0FF",
        ink_hex="#ECFEFF",
        overlay_bg_hex="#0A0C1C",
        overlay_text_hex="#ECFEFF",
        overlay_accent_hex="#00F0FF",
        acrylic_abgr=0x901C0C0A,
    ),
    ("cyber", "light"): NativeThemePalette(
        accent="cyber",
        appearance="light",
        label="Prism Cyber Frost",
        bg_rgba=(244, 248, 255, 210),
        bg_solid_rgba=(246, 249, 255, 248),
        scrim_rgba=(236, 242, 254, 224),
        rim_rgba=(255, 255, 255, 236),
        accent_rgba=(192, 38, 211, 255),
        accent_soft_rgba=(6, 182, 212, 72),
        ink_rgba=(17, 15, 44, 255),
        muted_ink_rgba=(76, 53, 117, 245),
        danger_rgba=(220, 38, 38, 255),
        warn_rgba=(180, 83, 9, 255),
        good_rgba=(8, 145, 178, 255),
        theme_hex="#F4F8FF",
        accent_hex="#C026D3",
        ink_hex="#110F2C",
        overlay_bg_hex="#F4F8FF",
        overlay_text_hex="#110F2C",
        overlay_accent_hex="#C026D3",
        acrylic_abgr=0xB8FFF8F4,
    ),
}


@dataclass(frozen=True, slots=True)
class UIThemeState:
    """Persisted Liquid Glass theme preference shared across all surfaces."""

    accent: str = DEFAULT_ACCENT
    appearance: str = DEFAULT_APPEARANCE
    reduce_transparency: bool = DEFAULT_REDUCE_TRANSPARENCY

    @property
    def palette(self) -> NativeThemePalette:
        """Return calibrated native/web palette matching this state."""
        return get_theme_palette(self.accent, self.appearance)

    def to_dict(self) -> dict[str, Any]:
        """Serialize complete state + calibrated palette metadata."""
        pal = self.palette
        return {
            "accent": self.accent,
            "appearance": self.appearance,
            "reduce_transparency": self.reduce_transparency,
            "palette": pal.to_dict(),
        }


DEFAULT_UI_THEME = UIThemeState()


def normalize_accent(raw: Any, *, allow_aliases: bool = False) -> str:
    """Validate and normalize theme accent name."""
    if not isinstance(raw, str):
        raise ValueError(f"accent must be a string from {VALID_ACCENTS}")
    cleaned = " ".join(raw.strip().lower().split())
    if allow_aliases:
        cleaned = _ACCENT_ALIASES.get(cleaned, cleaned)
    if cleaned not in VALID_ACCENTS:
        raise ValueError(
            f"Unsupported UI accent {raw!r}; expected one of {', '.join(VALID_ACCENTS)}."
        )
    return cleaned


def normalize_appearance(raw: Any) -> str:
    """Validate and normalize dark/light appearance mode."""
    if not isinstance(raw, str):
        raise ValueError(f"appearance must be one of {VALID_APPEARANCES}")
    cleaned = raw.strip().lower()
    if cleaned in {"light frost", "light-frost", "frosted light", "day"}:
        cleaned = "light"
    elif cleaned in {"dark glass", "dark-glass", "night"}:
        cleaned = "dark"
    if cleaned not in VALID_APPEARANCES:
        raise ValueError(
            f"Unsupported appearance {raw!r}; expected one of {', '.join(VALID_APPEARANCES)}."
        )
    return cleaned


def get_theme_palette(
    accent: str = DEFAULT_ACCENT,
    appearance: str = DEFAULT_APPEARANCE,
) -> NativeThemePalette:
    """Return calibrated palette for accent + appearance."""
    acc = normalize_accent(accent, allow_aliases=True)
    app = normalize_appearance(appearance)
    return _PALETTES[(acc, app)]


def apply_ui_theme_patch(
    current: UIThemeState,
    *,
    accent: Any = None,
    appearance: Any = None,
    reduce_transparency: Any = None,
    allow_aliases: bool = False,
) -> UIThemeState:
    """Validate a partial UI theme update and return new immutable UIThemeState."""
    next_accent = (
        normalize_accent(accent, allow_aliases=allow_aliases)
        if accent is not None
        else current.accent
    )
    next_appearance = (
        normalize_appearance(appearance)
        if appearance is not None
        else current.appearance
    )
    if reduce_transparency is not None:
        if not isinstance(reduce_transparency, bool):
            raise ValueError("reduce_transparency must be a boolean.")
        next_rt = reduce_transparency
    else:
        next_rt = current.reduce_transparency
    return UIThemeState(
        accent=next_accent,
        appearance=next_appearance,
        reduce_transparency=next_rt,
    )


def parse_natural_theme_command(
    text: str,
) -> tuple[str | None, str | None, bool | None] | None:
    """Parse explicit theme/color/appearance voice or chat intents safely."""
    normalized = " ".join(text.strip().split())
    if not normalized:
        return None

    t_match = _TRANSPARENCY_RE.fullmatch(normalized)
    if t_match:
        phrase = t_match.group(1).lower()
        reduce = any(tok in phrase for tok in ("reduce", "off", "disable"))
        return (None, None, reduce)

    a_match = _APPEARANCE_RE.fullmatch(normalized)
    if a_match:
        app = a_match.group(1).lower()
        return (None, app, None)

    m = _THEME_ACCENT_RE.fullmatch(normalized)
    if m:
        candidate = " ".join(m.group(1).lower().split())
        parts = candidate.split()
        appearance: str | None = None
        if parts and parts[0] in {"dark", "light"} and len(parts) > 1:
            appearance = parts[0]
            candidate = " ".join(parts[1:])
        elif parts and parts[-1] in {"dark", "light"} and len(parts) > 1:
            appearance = parts[-1]
            candidate = " ".join(parts[:-1])
        if candidate in _ACCENT_ALIASES:
            return (_ACCENT_ALIASES[candidate], appearance, None)
        if candidate in {"dark", "light"}:
            return (None, candidate, None)
    return None


def _theme_file_path(data_dir: Path | str | None) -> Path | None:
    if data_dir is None:
        return None
    return Path(data_dir) / "ui_theme.json"


def load_ui_theme(data_dir: Path | str | None) -> UIThemeState:
    """Load persisted UIThemeState from `<data_dir>/ui_theme.json` or defaults."""
    path = _theme_file_path(data_dir)
    if path is None or not path.is_file():
        return DEFAULT_UI_THEME
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return DEFAULT_UI_THEME
        return apply_ui_theme_patch(
            DEFAULT_UI_THEME,
            accent=raw.get("accent"),
            appearance=raw.get("appearance"),
            reduce_transparency=raw.get("reduce_transparency"),
        )
    except Exception as exc:
        logger.warning("ui_theme.load_failed path=%s err=%s", path, exc)
        return DEFAULT_UI_THEME


def save_ui_theme(data_dir: Path | str | None, state: UIThemeState) -> Path | None:
    """Persist UIThemeState atomically under `<data_dir>/ui_theme.json`."""
    path = _theme_file_path(data_dir)
    if path is None:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    payload = {
        "accent": state.accent,
        "appearance": state.appearance,
        "reduce_transparency": state.reduce_transparency,
    }
    tmp_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(path)
    return path


__all__ = [
    "DEFAULT_ACCENT",
    "DEFAULT_APPEARANCE",
    "DEFAULT_REDUCE_TRANSPARENCY",
    "DEFAULT_UI_THEME",
    "NativeThemePalette",
    "UIThemeState",
    "VALID_ACCENTS",
    "VALID_APPEARANCES",
    "apply_ui_theme_patch",
    "get_theme_palette",
    "load_ui_theme",
    "normalize_accent",
    "normalize_appearance",
    "parse_natural_theme_command",
    "save_ui_theme",
]
