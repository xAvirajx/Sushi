"""Per-app and per-window-title trust profiles with immutable password-manager floor."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sushi.core.config import (
    DEFAULT_EXCLUDE_APPS,
    is_immutable_exclude_app,
    normalize_app_process_name,
)
from sushi.core.memory import AppTrustRuleRecord, MemoryStore


class AppTrustLevel(StrEnum):
    """Per-app / per-window-title trust levels."""

    NEVER_CAPTURE = "never_capture"
    NEVER_ACT = "never_act"
    ALWAYS_ASK = "always_ask"
    NORMAL = "normal"


class AppTrustMatchMode(StrEnum):
    """Safe, ReDoS-free window title matching modes."""

    SUBSTRING = "substring"
    EXACT = "exact"
    GLOB = "glob"


class AppTrustImmutableError(ValueError):
    """Raised when attempting to downgrade, modify, or delete a locked built-in rule."""


class AppTrustCaptureBlockedError(PermissionError):
    """Raised fail-closed when screen/vision capture is blocked by app trust policy."""

    def __init__(self, message: str, *, policy: AppTrustPolicy | None = None) -> None:
        self.policy = policy
        super().__init__(message)


class AppTrustActionBlockedError(PermissionError):
    """Raised fail-closed when action execution is hard-blocked (`never_act`)."""

    def __init__(self, message: str, *, policy: AppTrustPolicy | None = None) -> None:
        self.policy = policy
        super().__init__(message)


def _glob_match(pattern: str, text: str) -> bool:
    """Linear-space, bounded-time case-insensitive wildcard match ('*' and '?')."""
    p_idx = 0
    t_idx = 0
    star_idx = -1
    match_idx = 0
    p_len = len(pattern)
    t_len = len(text)
    while t_idx < t_len:
        if p_idx < p_len and (pattern[p_idx] == "?" or pattern[p_idx] == text[t_idx]):
            p_idx += 1
            t_idx += 1
        elif p_idx < p_len and pattern[p_idx] == "*":
            star_idx = p_idx
            match_idx = t_idx
            p_idx += 1
        elif star_idx != -1:
            p_idx = star_idx + 1
            match_idx += 1
            t_idx = match_idx
        else:
            return False
    while p_idx < p_len and pattern[p_idx] == "*":
        p_idx += 1
    return p_idx == p_len


def _process_matches(rule_proc: str, query_proc: str) -> bool:
    """Case-insensitive executable basename match with safe stem fallback when extension omitted."""
    r = normalize_app_process_name(rule_proc)
    if not r:
        return True
    q = normalize_app_process_name(query_proc)
    if not q:
        return False
    if r == q:
        return True
    r_stem = r[:-4] if r.endswith(".exe") else r
    q_stem = q[:-4] if q.endswith(".exe") else q
    return ("." not in r or "." not in q) and r_stem == q_stem


def safe_title_match(
    pattern: str,
    window_title: str,
    match_mode: AppTrustMatchMode | str = AppTrustMatchMode.SUBSTRING,
) -> bool:
    """Match *window_title* against *pattern* safely with zero ReDoS exposure."""
    pat = str(pattern or "").strip().casefold()
    if not pat:
        return True
    title = str(window_title or "").strip().casefold()
    if not title:
        return False
    mode = AppTrustMatchMode(str(match_mode or AppTrustMatchMode.SUBSTRING).strip().lower())
    if mode == AppTrustMatchMode.EXACT:
        return title == pat
    if mode == AppTrustMatchMode.GLOB:
        return _glob_match(pat, title)
    return pat in title


@dataclass(frozen=True, slots=True)
class AppTrustRule:
    """Normalized per-app / per-window-title trust rule."""

    rule_id: str
    process_name: str
    title_pattern: str
    match_mode: AppTrustMatchMode
    trust_level: AppTrustLevel
    block_capture: bool
    block_act: bool
    always_ask: bool
    locked: bool
    notes: str = ""
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_record(cls, record: AppTrustRuleRecord) -> AppTrustRule:
        """Convert a `MemoryStore.AppTrustRuleRecord` into a typed `AppTrustRule`."""
        return cls(
            rule_id=record.rule_id,
            process_name=record.process_name,
            title_pattern=record.title_pattern,
            match_mode=AppTrustMatchMode(record.match_mode),
            trust_level=AppTrustLevel(record.trust_level),
            block_capture=record.block_capture,
            block_act=record.block_act,
            always_ask=record.always_ask,
            locked=record.locked,
            notes=record.notes,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )

    def matches(self, process_name: str = "", window_title: str = "") -> bool:
        """Return True if this rule applies to the target executable/window title."""
        if not self.process_name and not self.title_pattern:
            return False
        if self.process_name and not _process_matches(self.process_name, process_name):
            return False
        return not (
            self.title_pattern
            and not safe_title_match(self.title_pattern, window_title, self.match_mode)
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize rule for JSON API responses."""
        return {
            "rule_id": self.rule_id,
            "process_name": self.process_name,
            "title_pattern": self.title_pattern,
            "match_mode": self.match_mode.value,
            "trust_level": self.trust_level.value,
            "block_capture": self.block_capture,
            "block_act": self.block_act,
            "always_ask": self.always_ask,
            "locked": self.locked,
            "notes": self.notes,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True, slots=True)
class AppTrustPolicy:
    """Effective evaluated trust policy for a target app / window."""

    process_name: str
    window_title: str
    trust_level: AppTrustLevel
    capture_allowed: bool
    act_allowed: bool
    always_ask: bool
    locked: bool
    matched_rules: tuple[AppTrustRule, ...] = ()
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize evaluated trust policy for audit logs and API responses."""
        return {
            "process_name": self.process_name,
            "window_title": self.window_title,
            "trust_level": self.trust_level.value,
            "capture_allowed": self.capture_allowed,
            "act_allowed": self.act_allowed,
            "always_ask": self.always_ask,
            "locked": self.locked,
            "matched_rule_ids": [r.rule_id for r in self.matched_rules],
            "reason": self.reason,
        }


class AppTrustManager:
    """Manages SQLite-backed per-app trust rules and evaluates fail-closed policies."""

    def __init__(
        self,
        memory: MemoryStore,
        *,
        extra_exclude_apps: Sequence[str] = (),
    ) -> None:
        self._memory = memory
        seen: set[str] = {normalize_app_process_name(a) for a in DEFAULT_EXCLUDE_APPS if a.strip()}
        extras: list[str] = []
        for raw in extra_exclude_apps:
            norm = normalize_app_process_name(raw)
            if norm and norm not in seen:
                seen.add(norm)
                extras.append(norm)
        self._extra_exclude_apps: tuple[str, ...] = tuple(extras)

    def list_rules(self) -> list[AppTrustRule]:
        """Return all persisted trust rules (locked immutable floor first)."""
        list_fn = getattr(self._memory, "list_app_trust_rules", None)
        if list_fn is None and not isinstance(self._memory, MemoryStore):
            return []
        return [AppTrustRule.from_record(rec) for rec in self._memory.list_app_trust_rules()]

    def get_rule(self, rule_id: str) -> AppTrustRule | None:
        """Fetch a single trust rule by ID."""
        rec = self._memory.get_app_trust_rule(rule_id)
        return AppTrustRule.from_record(rec) if rec is not None else None

    def set_rule(
        self,
        *,
        process_name: str = "",
        title_pattern: str = "",
        trust_level: AppTrustLevel | str = AppTrustLevel.NORMAL,
        match_mode: AppTrustMatchMode | str = AppTrustMatchMode.SUBSTRING,
        block_capture: bool | None = None,
        block_act: bool | None = None,
        always_ask: bool | None = None,
        notes: str = "",
        rule_id: str | None = None,
    ) -> AppTrustRule:
        """Create or update a user-editable trust rule; rejects immutable floor downgrades."""
        level_str = (
            trust_level.value
            if isinstance(trust_level, AppTrustLevel)
            else str(trust_level or "").strip().lower()
        )
        mode_str = (
            match_mode.value
            if isinstance(match_mode, AppTrustMatchMode)
            else str(match_mode or "").strip().lower()
        )
        clean_id = str(rule_id).strip() if rule_id is not None else ""
        if is_immutable_exclude_app(process_name, title_pattern) or clean_id.lower().startswith(
            "builtin:"
        ):
            raise AppTrustImmutableError(
                "Built-in password manager apps (DEFAULT_EXCLUDE_APPS) are immutable "
                "at never_capture + never_act and cannot be downgraded or modified."
            )
        if clean_id:
            existing = self._memory.get_app_trust_rule(clean_id)
            if existing is not None and existing.locked:
                raise AppTrustImmutableError(
                    f"Built-in immutable trust rule '{clean_id}' cannot be modified."
                )
        try:
            rec = self._memory.upsert_app_trust_rule(
                process_name=process_name,
                title_pattern=title_pattern,
                trust_level=level_str,
                match_mode=mode_str,
                block_capture=block_capture,
                block_act=block_act,
                always_ask=always_ask,
                notes=notes,
                rule_id=rule_id,
            )
        except ValueError as exc:
            if "immutable" in str(exc).lower():
                raise AppTrustImmutableError(str(exc)) from exc
            raise
        return AppTrustRule.from_record(rec)

    def delete_rule(self, rule_id: str) -> bool:
        """Delete a user-created trust rule; raises `AppTrustImmutableError` if locked."""
        clean_id = str(rule_id or "").strip()
        if clean_id.lower().startswith("builtin:") or is_immutable_exclude_app(clean_id):
            raise AppTrustImmutableError(
                f"Cannot delete immutable built-in password manager trust rule '{clean_id}'."
            )
        if clean_id:
            existing = self._memory.get_app_trust_rule(clean_id)
            if existing is not None and existing.locked:
                raise AppTrustImmutableError(
                    f"Cannot delete immutable built-in password manager trust rule '{clean_id}'."
                )
        try:
            return self._memory.delete_app_trust_rule(clean_id)
        except ValueError as exc:
            if "immutable" in str(exc).lower():
                raise AppTrustImmutableError(str(exc)) from exc
            raise

    def evaluate(
        self,
        process_name: str = "",
        window_title: str = "",
    ) -> AppTrustPolicy:
        """Evaluate effective trust policy for `(process_name, window_title)` fail-closed."""
        norm_proc = normalize_app_process_name(process_name)
        clean_title = str(window_title or "").strip()

        rules = self.list_rules()
        matched = [rule for rule in rules if rule.matches(norm_proc, clean_title)]

        # Built-in immutable password manager floor is always enforced even if SQLite was tampered.
        immutable_hit = is_immutable_exclude_app(norm_proc, clean_title) or any(
            r.locked for r in matched
        )
        if immutable_hit:
            return AppTrustPolicy(
                process_name=norm_proc,
                window_title=clean_title,
                trust_level=AppTrustLevel.NEVER_CAPTURE,
                capture_allowed=False,
                act_allowed=False,
                always_ask=True,
                locked=True,
                matched_rules=tuple(matched),
                reason=(
                    "Matched immutable built-in password manager floor "
                    "(never_capture + never_act)."
                ),
            )

        extra_capture_blocked = any(
            _process_matches(extra, norm_proc) for extra in self._extra_exclude_apps
        )
        block_capture = extra_capture_blocked or any(r.block_capture for r in matched)
        block_act = any(r.block_act for r in matched)
        always_ask = any(r.always_ask for r in matched)

        if block_capture:
            effective_level = AppTrustLevel.NEVER_CAPTURE
            reason = (
                "Blocked by SUSHI_EXCLUDE_APPS capture policy."
                if extra_capture_blocked and not any(r.block_capture for r in matched)
                else "Blocked from capture by per-app trust rule (never_capture)."
            )
        elif block_act:
            effective_level = AppTrustLevel.NEVER_ACT
            reason = "Action execution hard-blocked by per-app trust rule (never_act)."
        elif always_ask:
            effective_level = AppTrustLevel.ALWAYS_ASK
            reason = "Red-tier approval forced by per-app trust rule (always_ask)."
        else:
            effective_level = AppTrustLevel.NORMAL
            reason = "Default normal trust policy."

        return AppTrustPolicy(
            process_name=norm_proc,
            window_title=clean_title,
            trust_level=effective_level,
            capture_allowed=not block_capture,
            act_allowed=not block_act,
            always_ask=always_ask,
            locked=False,
            matched_rules=tuple(matched),
            reason=reason,
        )

    def is_capture_allowed(self, process_name: str = "", window_title: str = "") -> bool:
        """Return False if capture is blocked for `(process_name, window_title)`."""
        return self.evaluate(process_name=process_name, window_title=window_title).capture_allowed

    def is_action_allowed(self, process_name: str = "", window_title: str = "") -> bool:
        """Return False if action execution is hard-blocked (`never_act` or immutable floor)."""
        return self.evaluate(process_name=process_name, window_title=window_title).act_allowed

    def requires_red_approval(self, process_name: str = "", window_title: str = "") -> bool:
        """Return True if `always_ask` forces Red-tier approval for actions in this app."""
        policy = self.evaluate(process_name=process_name, window_title=window_title)
        return policy.always_ask and policy.act_allowed

    def check_capture_allowed(
        self, process_name: str = "", window_title: str = ""
    ) -> AppTrustPolicy:
        """Evaluate and raise `AppTrustCaptureBlockedError` if capture is forbidden."""
        policy = self.evaluate(process_name=process_name, window_title=window_title)
        if not policy.capture_allowed:
            target = policy.process_name or policy.window_title or "unknown window"
            raise AppTrustCaptureBlockedError(
                f"Capture blocked for '{target}': {policy.reason}",
                policy=policy,
            )
        return policy

    def check_action_allowed(
        self, process_name: str = "", window_title: str = ""
    ) -> AppTrustPolicy:
        """Evaluate and raise `AppTrustActionBlockedError` if actions are hard-blocked."""
        policy = self.evaluate(process_name=process_name, window_title=window_title)
        if not policy.act_allowed:
            target = policy.process_name or policy.window_title or "unknown app"
            raise AppTrustActionBlockedError(
                f"Action hard-blocked for '{target}': {policy.reason}",
                policy=policy,
            )
        return policy

    def effective_exclude_apps(self) -> tuple[str, ...]:
        """Return normalized process names whose capture is blocked (for observer masking)."""
        seen: set[str] = set()
        items: list[str] = []
        for app in DEFAULT_EXCLUDE_APPS:
            norm = normalize_app_process_name(app)
            if norm and norm not in seen:
                seen.add(norm)
                items.append(norm)
        for app in self._extra_exclude_apps:
            if app and app not in seen:
                seen.add(app)
                items.append(app)
        for rule in self.list_rules():
            if (
                rule.block_capture
                and rule.process_name
                and not rule.title_pattern
                and rule.process_name not in seen
            ):
                seen.add(rule.process_name)
                items.append(rule.process_name)
        return tuple(items)


__all__ = [
    "AppTrustActionBlockedError",
    "AppTrustCaptureBlockedError",
    "AppTrustImmutableError",
    "AppTrustLevel",
    "AppTrustManager",
    "AppTrustMatchMode",
    "AppTrustPolicy",
    "AppTrustRule",
    "safe_title_match",
]
