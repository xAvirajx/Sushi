"""Native desktop UI surfaces (click-through Guide/Dry-Run/Drive HUD)."""

from __future__ import annotations

from sushi.ui.guide_hud import GuideHud
from sushi.ui.themes import (
    DEFAULT_UI_THEME,
    VALID_ACCENTS,
    VALID_APPEARANCES,
    NativeThemePalette,
    UIThemeState,
    apply_ui_theme_patch,
    get_theme_palette,
    load_ui_theme,
    save_ui_theme,
)

__all__ = [
    "DEFAULT_UI_THEME",
    "GuideHud",
    "NativeThemePalette",
    "UIThemeState",
    "VALID_ACCENTS",
    "VALID_APPEARANCES",
    "apply_ui_theme_patch",
    "get_theme_palette",
    "load_ui_theme",
    "save_ui_theme",
]
