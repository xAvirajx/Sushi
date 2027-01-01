"""Execution modes, structured action contracts, GuideStep context, and offline DEMO scripts."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sushi.safety.gate import SafetyTier
    from sushi.vision.observer import DesktopObservation, UiaControlRecord


class ExecutionMode(StrEnum):
    """Explicit desktop action execution modes (4 live + 1 offline test mode)."""

    BACKGROUND = "background"
    DRIVE = "drive"
    DRY_RUN = "dry_run"
    GUIDE = "guide"
    DEMO = "demo"


_EXECUTION_MODE_ALIASES: dict[str, ExecutionMode] = {
    "background": ExecutionMode.BACKGROUND,
    "quiet": ExecutionMode.BACKGROUND,
    "bg": ExecutionMode.BACKGROUND,
    "drive": ExecutionMode.DRIVE,
    "take_over": ExecutionMode.DRIVE,
    "takeover": ExecutionMode.DRIVE,
    "dry_run": ExecutionMode.DRY_RUN,
    "dryrun": ExecutionMode.DRY_RUN,
    "preview": ExecutionMode.DRY_RUN,
    "guide": ExecutionMode.GUIDE,
    "demo": ExecutionMode.DEMO,
}


def normalize_execution_mode(raw: str | ExecutionMode) -> ExecutionMode:
    """Normalize UI and voice mode aliases (`quiet`, `take over`, `preview`) to `ExecutionMode`."""
    if isinstance(raw, ExecutionMode):
        return raw
    key = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
    while "__" in key:
        key = key.replace("__", "_")
    mode = _EXECUTION_MODE_ALIASES.get(key)
    if mode is None:
        raise ValueError(
            f"Unsupported execution mode '{raw}'. Expected quiet/background, guide, "
            "take over/drive, or preview/dry_run."
        )
    return mode


class CursorProfile(StrEnum):
    """Smooth interpolated cursor movement speed profiles for `DRIVE` mode."""

    DELIBERATE = "deliberate"
    BALANCED = "balanced"
    FAST = "fast"

    @classmethod
    def normalize(cls, raw: str | CursorProfile) -> CursorProfile:
        """Normalize aliases (`normal` -> `BALANCED`, `instant` -> `FAST`)."""
        if isinstance(raw, cls):
            return raw
        val = str(raw).strip().lower()
        if val in {"deliberate", "slow"}:
            return cls.DELIBERATE
        if val in {"balanced", "normal", "medium"}:
            return cls.BALANCED
        if val in {"fast", "instant"}:
            return cls.FAST
        raise ValueError(
            f"Unsupported CursorProfile '{raw}'. Expected deliberate, balanced, or fast."
        )

    def to_os_speed(self) -> str:
        """Map profile to `sushi.body.os_primitives.ActionSpeed` name."""
        if self == CursorProfile.DELIBERATE:
            return "deliberate"
        if self == CursorProfile.FAST:
            return "instant"
        return "normal"


@dataclass(frozen=True, slots=True)
class DesktopAction:
    """Normalized action request evaluated and dispatched by `ActionExecutor`."""

    action_type: str
    target_id: int | None = None
    runtime_id: tuple[int, ...] = ()
    hwnd: int | None = None
    automation_id: str = ""
    control_name: str = ""
    control_type: str = ""
    is_password: bool = False
    window_title: str = ""
    process_name: str = ""
    value: str = ""
    direction: str = "down"
    amount: int = 1
    expand_action: str = "toggle"
    keys: str = ""
    button: str = "left"
    vision_coords: tuple[int, int] | None = None
    label: str = ""
    speed: str | None = None
    press_enter: bool = False
    session_id: str = "default"
    message_id: int | None = None
    wparam: int = 0
    lparam: int = 0
    timeout_ms: int = 1500


@dataclass(frozen=True, slots=True)
class ResolvedTarget:
    """Resolved target element metadata and interior screen coordinates."""

    source: str  # "uia_id" | "uia_selector" | "vision_fallback" | "none"
    control: UiaControlRecord | None
    bbox_screen: tuple[int, int, int, int] | None
    click_point: tuple[int, int] | None
    dpi_scale: float = 1.0
    window_title: str = ""
    process_name: str = ""
    control_name: str = ""
    control_type: str = ""
    automation_id: str = ""
    is_password: bool = False
    supported_patterns: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BackgroundUnsupportedResult:
    """Structured result when a control/app lacks usable UIA patterns in BACKGROUND mode."""

    reason: str
    error_code: str = "PatternUnsupported"
    mode: ExecutionMode = ExecutionMode.BACKGROUND
    suggested_mode: ExecutionMode = ExecutionMode.DRIVE
    elevation_offered: bool = True
    target_id: int | None = None
    control_name: str = ""
    control_type: str = ""
    supported_patterns: tuple[str, ...] = ()

    def offer_elevation(self) -> dict[str, Any]:
        """Return structured elevation prompt offering explicit switch to `DRIVE` mode."""
        return {
            "ok": False,
            "mode": self.mode.value,
            "error_code": self.error_code,
            "reason": self.reason,
            "suggested_mode": self.suggested_mode.value,
            "elevation_offered": self.elevation_offered,
            "target_id": self.target_id,
            "control_name": self.control_name,
            "control_type": self.control_type,
            "supported_patterns": list(self.supported_patterns),
        }


@dataclass(frozen=True, slots=True)
class DryRunActionEvent:
    """Planned-action telemetry emitted in `DRY_RUN` mode without OS/UIA mutation."""

    action_type: str
    target_id: int | None
    target_coords: tuple[int, int] | None
    bbox_screen: tuple[int, int, int, int] | None
    resolution_source: str
    safety_tier: SafetyTier
    irreversible_category: str | None
    confirmation_required: bool
    would_execute: bool = True
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize planned-action payload for HUD / UI telemetry."""
        return {
            "type": "dry_run_action",
            "action_type": self.action_type,
            "target_id": self.target_id,
            "target_coords": list(self.target_coords) if self.target_coords else None,
            "bbox_screen": list(self.bbox_screen) if self.bbox_screen else None,
            "resolution_source": self.resolution_source,
            "safety_tier": self.safety_tier.value,
            "irreversible_category": self.irreversible_category,
            "confirmation_required": self.confirmation_required,
            "would_execute": self.would_execute,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class GuideStep:
    """Overlay HUD guidance step emitted in `GUIDE` mode without clicking/typing."""

    target_id: int | None
    bbox_screen: tuple[int, int, int, int]
    arrow_from: tuple[int, int]
    arrow_to: tuple[int, int]
    label: str
    step_index: int
    resolution_source: str = "uia_id"
    prompt_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize `GuideStep` payload for the HUD overlay."""
        return {
            "type": "guide_step",
            "target_id": self.target_id,
            "bbox_screen": list(self.bbox_screen),
            "arrow_from": list(self.arrow_from),
            "arrow_to": list(self.arrow_to),
            "label": self.label,
            "step_index": self.step_index,
            "resolution_source": self.resolution_source,
            "prompt_note": self.prompt_note,
        }


class GuideSession:
    """Rolling 8-turn Q&A/step context for multi-step `GUIDE` menu walkthroughs."""

    MAX_TURNS = 8

    def __init__(self) -> None:
        self._turns: deque[dict[str, Any]] = deque(maxlen=self.MAX_TURNS)
        self._step_counter = 0

    def next_step_index(self) -> int:
        """Return and advance the monotonic 0-based `GUIDE` step index."""
        idx = self._step_counter
        self._step_counter += 1
        return idx

    def record_turn(
        self,
        *,
        role: str,
        text: str,
        step: GuideStep | None = None,
    ) -> dict[str, Any]:
        """Append a turn to the bounded 8-turn rolling walkthrough history."""
        entry: dict[str, Any] = {
            "role": role,
            "text": text,
            "step": step.to_dict() if step is not None else None,
        }
        self._turns.append(entry)
        return entry

    def history(self) -> tuple[dict[str, Any], ...]:
        """Return immutable snapshot of up to the last 8 guide turns."""
        return tuple(self._turns)

    def reset(self) -> None:
        """Clear guide walkthrough state."""
        self._turns.clear()
        self._step_counter = 0


@dataclass(frozen=True, slots=True)
class ActionExecutionResult:
    """Unified structured result returned by `ActionExecutor.execute()`."""

    ok: bool
    mode: ExecutionMode
    action_type: str
    output: Any = None
    error_code: str | None = None
    message: str = ""
    aborted: bool = False
    unsupported: BackgroundUnsupportedResult | None = None
    dry_run_event: DryRunActionEvent | None = None
    guide_step: GuideStep | None = None
    resolution: ResolvedTarget | None = None


@dataclass(frozen=True, slots=True)
class DemoScriptStep:
    """Single deterministic offline scripted step for `ExecutionMode.DEMO`."""

    mode: ExecutionMode
    action: DesktopAction
    description: str = ""


class DemoScriptProvider:
    """Offline deterministic scripted action provider requiring zero API keys or network."""

    def __init__(
        self,
        *,
        observation: DesktopObservation,
        sequences: dict[str, tuple[DemoScriptStep, ...]] | None = None,
    ) -> None:
        self._observation = observation
        self._sequences = dict(sequences or {})

    @property
    def observation(self) -> DesktopObservation:
        """Return deterministic offline desktop observation snapshot."""
        return self._observation

    def get_sequence(self, name: str) -> tuple[DemoScriptStep, ...]:
        """Return scripted steps for `name`, raising `KeyError` if unknown."""
        if name not in self._sequences:
            raise KeyError(f"Unknown offline demo sequence '{name}'.")
        return self._sequences[name]

    def list_sequences(self) -> tuple[str, ...]:
        """List registered offline demo sequence names."""
        return tuple(sorted(self._sequences))

    @classmethod
    def default_offline_suite(cls) -> DemoScriptProvider:
        """Build deterministic offline suite covering all 4 modes, safety, and abort."""
        from sushi.vision.observer import ActiveWindowMeta, DesktopObservation, UiaControlRecord

        controls = (
            UiaControlRecord(
                id=1,
                hwnd=7001,
                runtime_id=(70, 1),
                name="File Menu",
                control_type="MenuItem",
                automation_id="menu_file",
                class_name="MenuItem",
                value=None,
                bbox_screen=(20, 40, 80, 70),
                bbox_normalized=(0.01, 0.04, 0.04, 0.065),
                is_enabled=True,
                is_offscreen=False,
                is_password=False,
                supported_patterns=("ExpandCollapse", "Invoke"),
            ),
            UiaControlRecord(
                id=2,
                hwnd=7001,
                runtime_id=(70, 2),
                name="Save Draft",
                control_type="Button",
                automation_id="btn_save_draft",
                class_name="Button",
                value=None,
                bbox_screen=(120, 120, 240, 160),
                bbox_normalized=(0.06, 0.11, 0.125, 0.15),
                is_enabled=True,
                is_offscreen=False,
                is_password=False,
                supported_patterns=("Invoke",),
            ),
            UiaControlRecord(
                id=3,
                hwnd=7001,
                runtime_id=(70, 3),
                name="Pay ₹4,999",
                control_type="Button",
                automation_id="btn_pay_now",
                class_name="Button",
                value=None,
                bbox_screen=(300, 400, 440, 450),
                bbox_normalized=(0.15, 0.37, 0.23, 0.42),
                is_enabled=True,
                is_offscreen=False,
                is_password=False,
                supported_patterns=("Invoke",),
            ),
            UiaControlRecord(
                id=4,
                hwnd=7001,
                runtime_id=(70, 4),
                name="Account Password",
                control_type="Edit",
                automation_id="pwd_box",
                class_name="Edit",
                value="[REDACTED]",
                bbox_screen=(300, 220, 520, 260),
                bbox_normalized=(0.15, 0.2, 0.27, 0.24),
                is_enabled=True,
                is_offscreen=False,
                is_password=True,
                supported_patterns=("Value",),
            ),
        )
        obs = DesktopObservation(
            timestamp=0.0,
            window=ActiveWindowMeta(
                hwnd=7001,
                pid=7000,
                process_name="demo_app.exe",
                title="Demo Workspace",
                bbox_screen=(0, 0, 1920, 1080),
                dpi_scale=1.0,
            ),
            frame_hash=999111,
            frame_unchanged=False,
            raw_frame=b"",
            som_frame=b"",
            image_format="png",
            width=1920,
            height=1080,
            source_width=1920,
            source_height=1080,
            origin_x=0,
            origin_y=0,
            dpi_scale=1.0,
            controls=controls,
            controls_text="",
        )
        sequences: dict[str, tuple[DemoScriptStep, ...]] = {
            "safe_walkthrough": (
                DemoScriptStep(
                    mode=ExecutionMode.GUIDE,
                    action=DesktopAction(action_type="click", target_id=1, label="Open File Menu"),
                    description="Highlight File Menu without clicking.",
                ),
                DemoScriptStep(
                    mode=ExecutionMode.DRY_RUN,
                    action=DesktopAction(action_type="invoke", target_id=2, label="Save Draft"),
                    description="Simulate Save Draft without OS/UIA invocation.",
                ),
                DemoScriptStep(
                    mode=ExecutionMode.BACKGROUND,
                    action=DesktopAction(action_type="invoke", target_id=2, label="Save Draft"),
                    description="Execute Save Draft via offline UIA Invoke.",
                ),
                DemoScriptStep(
                    mode=ExecutionMode.DRIVE,
                    action=DesktopAction(action_type="click", target_id=2, label="Save Draft"),
                    description="Execute Save Draft via offline DRIVE cursor profile.",
                ),
            ),
            "irreversible_payment": (
                DemoScriptStep(
                    mode=ExecutionMode.BACKGROUND,
                    action=DesktopAction(
                        action_type="invoke",
                        target_id=3,
                        control_name="Pay ₹4,999",
                        window_title="Demo Checkout",
                        process_name="demo_app.exe",
                    ),
                    description="Trigger GUI irreversibility gate on financial checkout.",
                ),
            ),
        }
        return cls(observation=obs, sequences=sequences)


@dataclass(slots=True)
class OfflineDemoSink:
    """In-memory deterministic handler used when running `ExecutionMode.DEMO`."""

    invoked_actions: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    os_events: list[tuple[str, Any]] = field(default_factory=list)

    def uia_invoke(self, **kwargs: Any) -> dict[str, Any]:
        self.invoked_actions.append(("uia_invoke", kwargs))
        return {"ok": True, "action": "invoke", "error_code": None, "message": "Demo invoked"}

    def uia_set_value(self, **kwargs: Any) -> dict[str, Any]:
        self.invoked_actions.append(("uia_set_value", kwargs))
        return {"ok": True, "action": "set_value", "error_code": None, "message": "Demo set_value"}

    def uia_toggle(self, **kwargs: Any) -> dict[str, Any]:
        self.invoked_actions.append(("uia_toggle", kwargs))
        return {"ok": True, "action": "toggle", "error_code": None, "message": "Demo toggle"}

    def uia_select(self, **kwargs: Any) -> dict[str, Any]:
        self.invoked_actions.append(("uia_select", kwargs))
        return {"ok": True, "action": "select", "error_code": None, "message": "Demo select"}

    def uia_scroll(self, **kwargs: Any) -> dict[str, Any]:
        self.invoked_actions.append(("uia_scroll", kwargs))
        return {"ok": True, "action": "scroll", "error_code": None, "message": "Demo scroll"}

    def uia_expand_collapse(self, **kwargs: Any) -> dict[str, Any]:
        self.invoked_actions.append(("uia_expand_collapse", kwargs))
        return {
            "ok": True,
            "action": "expand_collapse",
            "error_code": None,
            "message": "Demo expand_collapse",
        }

    def uia_focus(self, **kwargs: Any) -> dict[str, Any]:
        self.invoked_actions.append(("uia_focus", kwargs))
        return {"ok": True, "action": "focus", "error_code": None, "message": "Demo focus"}

    def mouse_click(self, x: int, y: int, **kwargs: Any) -> str:
        self.os_events.append(("click", (x, y, kwargs)))
        return f"Demo clicked ({x}, {y})"

    def mouse_scroll(self, direction: str, amount: int) -> str:
        self.os_events.append(("scroll", (direction, amount)))
        return f"Demo scrolled {direction} {amount}"


__all__ = [
    "ActionExecutionResult",
    "BackgroundUnsupportedResult",
    "CursorProfile",
    "DemoScriptProvider",
    "DemoScriptStep",
    "DesktopAction",
    "DryRunActionEvent",
    "ExecutionMode",
    "GuideSession",
    "GuideStep",
    "OfflineDemoSink",
    "ResolvedTarget",
]
