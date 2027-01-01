"""Unit tests for Component 4.3: native Red modal BeginPaint ctypes signature safety."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from types import SimpleNamespace
from typing import Any

from sushi.presence import pill, red_modal
from sushi.presence.red_modal import (
    QuarantineDecisionController,
    _Win32RedModalBackend,
    build_canonical_approval_descriptor,
    compute_approval_digest,
)


def test_red_modal_and_pill_share_paintstruct_class() -> None:
    """Sharing one _PAINTSTRUCT prevents BeginPaint argtypes mismatch across global user32."""
    assert red_modal._PAINTSTRUCT is pill._PAINTSTRUCT


def test_red_modal_paint_quarantine_ui_survives_pill_argtypes_binding() -> None:
    """WM_PAINT path executes BeginPaint/EndPaint cleanly without ctypes.ArgumentError."""
    # Simulate real ctypes argtypes enforcement as if pill.py bound user32 BEFORE red_modal painted.
    begin_calls: list[int] = []
    end_calls: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.HDC, wintypes.HWND, ctypes.POINTER(pill._PAINTSTRUCT))
    def _typed_begin_paint(hwnd: int, _lp_ps: Any) -> int:
        begin_calls.append(int(hwnd))
        return 0x1234

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, ctypes.POINTER(pill._PAINTSTRUCT))
    def _typed_end_paint(hwnd: int, _lp_ps: Any) -> int:
        end_calls.append(int(hwnd))
        return 1

    fake_u32 = SimpleNamespace(
        BeginPaint=_typed_begin_paint,
        EndPaint=_typed_end_paint,
        GetClientRect=lambda _hwnd, rc_ptr: setattr(rc_ptr._obj, "right", 600)
        or setattr(rc_ptr._obj, "bottom", 440)
        or 1,
        FillRect=lambda _hdc, _rc, _br: 1,
        DrawTextW=lambda _hdc, _txt, _n, _rc, _flags: 1,
    )
    fake_g32 = SimpleNamespace(
        CreateSolidBrush=lambda _cr: 1,
        CreatePen=lambda _s, _w, _cr: 2,
        CreateFontW=lambda *_args: 3,
        SelectObject=lambda _hdc, _obj: 4,
        DeleteObject=lambda _obj: 1,
        MoveToEx=lambda _hdc, _x, _y, _pt: 1,
        LineTo=lambda _hdc, _x, _y: 1,
        SetTextColor=lambda _hdc, _cr: 0,
        SetBkMode=lambda _hdc, _mode: 1,
    )

    backend = object.__new__(_Win32RedModalBackend)
    backend._u32 = fake_u32
    backend._g32 = fake_g32

    desc = build_canonical_approval_descriptor(
        request_id="req-paint-1",
        action="whatsapp_desktop_send",
        resolved_args={"recipients": ["upkatta"], "message_preview": "Hello"},
        details={"summary": "Send WhatsApp message to upkatta: Hello"},
        session_id="test",
        nonce="req-paint-1",
        expires_at="",
    )
    ctrl = QuarantineDecisionController(
        descriptor=desc,
        expected_digest=compute_approval_digest(desc),
        ttl_s=120.0,
    )

    # Must not raise ctypes.ArgumentError!
    backend._paint_quarantine_ui(0x5555, desc, ctrl)
    assert begin_calls == [0x5555]
    assert end_calls == [0x5555]


def test_red_modal_source_uses_wintypes_msg_hwnd_casing() -> None:
    """wintypes.MSG exposes `hWnd` (capital W); using `.hwnd` crashes on WM_KEYDOWN."""
    from pathlib import Path

    src = Path(red_modal.__file__).read_text(encoding="utf-8")
    assert "msg.hwnd" not in src
    assert "msg.hWnd" in src
