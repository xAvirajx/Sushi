"""Structured local-only JSONL run telemetry recorder (`runs/`)."""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sushi.core.redaction import REDACTED, redact_secrets

DEFAULT_RUNS_DIR = Path("runs")
DEFAULT_MAX_RUNS = 100

SAFETY_VERDICTS: frozenset[str] = frozenset(
    {"allow", "confirm_approved", "confirm_denied", "blocked"}
)
ABORTED_BY_VALUES: frozenset[str] = frozenset(
    {"none", "mouse_takeover", "double_esc", "ui_stop", "mcp_stop"}
)

REQUIRED_STEP_FIELDS: tuple[str, ...] = (
    "run_id",
    "step_index",
    "timestamp_utc",
    "mode",
    "planner_provider",
    "planner_model",
    "decision_provider",
    "decision_model",
    "command_raw",
    "target_control_id",
    "target_app",
    "uia_ms",
    "capture_ms",
    "som_ms",
    "llm_first_line_ms",
    "decision_ms",
    "exec_ms",
    "total_step_ms",
    "safety_verdict",
    "verified_bool",
    "retries",
    "plan_stale_flushed",
    "aborted_by",
    "rss_mib",
)

_PASSWORD_KV_RE = re.compile(
    r"(?i)(\b(?:password|passwd|pwd|passphrase|pin|secret|token|api_key)\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)
_SAFE_RUN_ID_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def current_rss_mib() -> float:
    """Return current process resident set size in MiB (best-effort, zero-crash)."""
    try:
        import psutil

        rss_bytes = int(psutil.Process(os.getpid()).memory_info().rss)
        return round(rss_bytes / (1024.0 * 1024.0), 2)
    except Exception:
        return 0.0


def scrub_command_raw(command_raw: str, *, is_password: bool = False) -> str:
    """Scrub sensitive/password values from a command string before writing."""
    if is_password:
        return REDACTED
    if not command_raw:
        return ""
    scrubbed = redact_secrets(command_raw)
    scrubbed = _PASSWORD_KV_RE.sub(rf"\1{REDACTED}", scrubbed)
    return scrubbed


def _sanitize_run_id(run_id: str) -> str:
    cleaned = _SAFE_RUN_ID_RE.sub("-", run_id.strip()).strip("-")
    return cleaned or uuid.uuid4().hex[:8]


@dataclass(slots=True)
class RunStepRecord:
    """One structured step entry written to `runs/<YYYYMMDD_HHMMSS>_<run_id>.jsonl`."""

    run_id: str
    step_index: int
    mode: str
    timestamp_utc: str = field(default_factory=_utc_now_iso)
    planner_provider: str = ""
    planner_model: str = ""
    decision_provider: str = ""
    decision_model: str = ""
    command_raw: str = ""
    target_control_id: str = ""
    target_app: str = ""
    uia_ms: float = 0.0
    capture_ms: float = 0.0
    som_ms: float = 0.0
    llm_first_line_ms: float = 0.0
    decision_ms: float = 0.0
    exec_ms: float = 0.0
    total_step_ms: float = 0.0
    safety_verdict: str = "allow"
    verified_bool: bool = False
    retries: int = 0
    plan_stale_flushed: bool = False
    aborted_by: str = "none"
    rss_mib: float = field(default_factory=current_rss_mib)

    def __post_init__(self) -> None:
        if self.safety_verdict not in SAFETY_VERDICTS:
            raise ValueError(
                f"Invalid safety_verdict {self.safety_verdict!r}; "
                f"expected one of {sorted(SAFETY_VERDICTS)}"
            )
        if self.aborted_by not in ABORTED_BY_VALUES:
            raise ValueError(
                f"Invalid aborted_by {self.aborted_by!r}; "
                f"expected one of {sorted(ABORTED_BY_VALUES)}"
            )
        self.uia_ms = round(float(self.uia_ms), 3)
        self.capture_ms = round(float(self.capture_ms), 3)
        self.som_ms = round(float(self.som_ms), 3)
        self.llm_first_line_ms = round(float(self.llm_first_line_ms), 3)
        self.decision_ms = round(float(self.decision_ms), 3)
        self.exec_ms = round(float(self.exec_ms), 3)
        self.total_step_ms = round(float(self.total_step_ms), 3)
        self.rss_mib = round(float(self.rss_mib), 2)

    def to_dict(self, *, is_password: bool = False) -> dict[str, Any]:
        """Serialize to dict with `command_raw` scrubbed."""
        payload = asdict(self)
        payload["command_raw"] = scrub_command_raw(
            str(payload.get("command_raw", "")),
            is_password=is_password,
        )
        return payload


class RunLogRecorder:
    """Thread-safe local JSONL telemetry writer with automatic run rotation."""

    def __init__(
        self,
        *,
        runs_dir: str | Path = DEFAULT_RUNS_DIR,
        run_id: str | None = None,
        max_runs: int = DEFAULT_MAX_RUNS,
    ) -> None:
        self.runs_dir = Path(runs_dir)
        self.run_id = _sanitize_run_id(run_id or uuid.uuid4().hex[:8])
        self.max_runs = max(1, int(max_runs))
        self._lock = threading.Lock()
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        self.path = self.runs_dir / f"{stamp}_{self.run_id}.jsonl"
        self._rotated = False

    def record_step(
        self,
        step: RunStepRecord,
        *,
        is_password: bool = False,
    ) -> Path:
        """Append one scrubbed JSONL line and enforce retention rotation."""
        payload = step.to_dict(is_password=is_password)
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._lock:
            self.runs_dir.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line)
            if not self._rotated:
                self._rotate_locked()
                self._rotated = True
        return self.path

    def _rotate_locked(self) -> None:
        files = list_run_files(self.runs_dir)
        if len(files) <= self.max_runs:
            return
        # files is sorted newest-first; remove oldest beyond max_runs
        for old_path in files[self.max_runs :]:
            if old_path != self.path:
                old_path.unlink(missing_ok=True)


def list_run_files(runs_dir: str | Path = DEFAULT_RUNS_DIR) -> list[Path]:
    """Return `.jsonl` run files sorted newest-first by mtime then name."""
    root = Path(runs_dir)
    if not root.exists():
        return []
    files = [p for p in root.glob("*.jsonl") if p.is_file()]
    files.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    return files


def resolve_run_file(
    runs_dir: str | Path = DEFAULT_RUNS_DIR,
    *,
    run_id: str | None = None,
    latest: bool = False,
) -> Path:
    """Resolve a run file by explicit path, `run_id` substring, or `--latest`."""
    if run_id:
        candidate = Path(run_id)
        if candidate.is_file():
            return candidate
        files = list_run_files(runs_dir)
        for path in files:
            if path.stem == run_id or path.name == run_id or path.stem.endswith(f"_{run_id}"):
                return path
        for path in files:
            if run_id in path.stem:
                return path
        raise FileNotFoundError(f"No run log found matching '{run_id}' in {runs_dir}")

    if latest or not run_id:
        files = list_run_files(runs_dir)
        if not files:
            raise FileNotFoundError(f"No run logs found in {runs_dir}")
        return files[0]
    raise FileNotFoundError(f"No run logs found in {runs_dir}")


def load_run_records(path: str | Path) -> list[dict[str, Any]]:
    """Load all JSONL step records from a run log file."""
    target = Path(path)
    records: list[dict[str, Any]] = []
    with target.open("r", encoding="utf-8") as handle:
        for line in handle:
            stripped = line.strip()
            if not stripped:
                continue
            item = json.loads(stripped)
            if isinstance(item, dict):
                records.append(item)
    return records
