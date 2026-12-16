"""High-resolution desktop observation layer (Stage 14+)."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sushi.vision.observer import (
        ENCODING_PRESETS,
        ActiveWindowMeta,
        ControlValueDelta,
        DesktopObservation,
        DesktopObserver,
        EncodingPreset,
        ObservationDiff,
        UiaControlRecord,
        ZoomObservation,
        diff_observations,
        zoom_region,
    )

__all__ = [
    "ENCODING_PRESETS",
    "ActiveWindowMeta",
    "ControlValueDelta",
    "DesktopObservation",
    "DesktopObserver",
    "EncodingPreset",
    "ObservationDiff",
    "UiaControlRecord",
    "ZoomObservation",
    "diff_observations",
    "zoom_region",
]

_EXPORT_NAMES = frozenset(__all__)


def __getattr__(name: str) -> Any:
    if name in _EXPORT_NAMES:
        mod = import_module("sushi.vision.observer")
        return getattr(mod, name)
    raise AttributeError(f"module 'sushi.vision' has no attribute {name!r}")
