"""Shared pytest fixtures for isolating unit tests from host OS state."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from sushi.body.focus_guard import (
    QUNS_ACCEPTS_NOTIFICATIONS,
    FocusGuard,
    reset_focus_guard,
    set_focus_guard,
)


@pytest.fixture(autouse=True)
def _isolate_default_focus_guard() -> Iterator[None]:
    """Prevent live Windows runner FocusGuard probes from suppressing unit tests."""
    set_focus_guard(
        FocusGuard(
            notification_state_fn=lambda: QUNS_ACCEPTS_NOTIFICATIONS,
            window_list_fn=lambda: (),
            process_names_fn=lambda: (),
            media_active_fn=lambda: (False, None),
        )
    )
    try:
        yield
    finally:
        reset_focus_guard()
