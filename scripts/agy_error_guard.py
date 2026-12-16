from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from agy_accounts import (
    clear_account_quota_exhausted,
    get_active_account_name,
    get_due_or_earliest_quota_accounts,
    get_ordered_accounts,
    is_account_in_quota_cooldown,
    mark_account_quota_exhausted,
    rotate_to_ready_account,
    use_account,
)

QUOTA_PATTERNS = [
    re.compile(r"\bresource_exhausted\b", re.IGNORECASE),
    re.compile(r"\bquota[\s_-]*(exceeded|exhausted|limit|reached|depleted)\b", re.IGNORECASE),
    re.compile(
        r"\b(daily|hourly|usage|rate)[\s_-]*limit[\s_-]*(exceeded|reached|hit)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\btoo many requests\b", re.IGNORECASE),
    re.compile(r"\b(http|status|code)[\s:=]*429\b", re.IGNORECASE),
    re.compile(r"\binsufficient[\s_-]*quota\b", re.IGNORECASE),
    re.compile(r"\bcredits?[\s_-]*exhausted\b", re.IGNORECASE),
]

AUTH_PATTERNS = [
    re.compile(r"\bunauthenticated\b", re.IGNORECASE),
    re.compile(r"\bauthentication[\s_-]*(error|failed|required)\b", re.IGNORECASE),
    re.compile(r"\binvalid_grant\b", re.IGNORECASE),
    re.compile(r"\b(token|session|credentials?)[\s_-]*(expired|invalid|revoked)\b", re.IGNORECASE),
    re.compile(r"\b(not logged in|login required|please run agy login)\b", re.IGNORECASE),
    re.compile(r"\b(http|status|code)[\s:=]*401\b", re.IGNORECASE),
]

TIMEOUT_PATTERNS = [
    re.compile(r"\bprint_timeout\b", re.IGNORECASE),
    re.compile(r"\bdeadline_exceeded\b", re.IGNORECASE),
    re.compile(r"\bprint timeout after\b", re.IGNORECASE),
]

ISO_TIMESTAMP_RE = re.compile(
    r"\b(20\d{2}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))\b"
)
RETRY_DELAY_FIELD_RE = re.compile(
    r"""["']?(?:retryDelay|retry_delay|retry_after|retryAfter|reset_in_seconds)["']?\s*[:=]\s*["']?(\d+(?:\.\d+)?)\s*(s|sec|secs|seconds|m|min|mins|minutes|h|hr|hrs|hours)?["']?""",
    re.IGNORECASE,
)
HUMAN_RESET_CONTEXT_RE = re.compile(
    r"(?:resets?\s+in|try\s+again\s+in|retry\s+(?:in|after)|wait|available\s+in|cooldown(?:\s+of)?)\s+([0-9a-zA-Z\s,.]{1,48})",
    re.IGNORECASE,
)
DURATION_TOKEN_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AgyOutcome:
    kind: str  # OK | QUOTA_EXCEEDED | AUTH_ERROR | TIMEOUT | OTHER_ERROR
    returncode: int
    conversation_id: str | None
    status: str | None
    response_text: str
    error_summary: str
    should_rotate_account: bool
    retryable_same_account: bool


def parse_agy_stdout(stdout: str) -> dict | None:
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue
    return None


def extract_agy_error_json(stderr: str) -> dict | None:
    for line in reversed((stderr or "").splitlines()):
        idx = line.find("AGY_ERROR:")
        if idx != -1:
            payload = line[idx + len("AGY_ERROR:") :].strip()
            try:
                parsed = json.loads(payload)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
    return None


def classify_agy_result(returncode: int, stdout: str, stderr: str) -> AgyOutcome:
    data = parse_agy_stdout(stdout)
    agy_err = extract_agy_error_json(stderr)

    conv_id = data.get("conversation_id") if isinstance(data, dict) else None
    status = (
        str(data.get("status")).upper() if isinstance(data, dict) and data.get("status") else None
    )
    response_text = str(data.get("response", "")) if isinstance(data, dict) else ""

    # Hard rule: a clean SUCCESS exit is NEVER a quota/auth failure, regardless of response wording.
    if returncode == 0 and status == "SUCCESS":
        return AgyOutcome(
            kind="OK",
            returncode=returncode,
            conversation_id=conv_id,
            status=status,
            response_text=response_text,
            error_summary="",
            should_rotate_account=False,
            retryable_same_account=False,
        )

    # Build error-only haystack (NEVER include data["response"]).
    error_parts: list[str] = []
    if isinstance(data, dict):
        for key in ("error", "finished_reason", "status", "message"):
            val = data.get(key)
            if val:
                error_parts.append(str(val))
    if isinstance(agy_err, dict):
        for key in ("short_error", "status", "reason", "message"):
            val = agy_err.get(key)
            if val:
                error_parts.append(str(val))
    if stderr:
        error_parts.append(stderr)

    if data is None and stdout:
        error_parts.append(stdout)

    error_haystack = "\n".join(error_parts).strip()

    if any(p.search(error_haystack) for p in TIMEOUT_PATTERNS):
        return AgyOutcome(
            kind="TIMEOUT",
            returncode=returncode,
            conversation_id=conv_id,
            status=status or "DEADLINE_EXCEEDED",
            response_text=response_text,
            error_summary=error_haystack[:800],
            should_rotate_account=False,
            retryable_same_account=True,
        )

    if any(p.search(error_haystack) for p in QUOTA_PATTERNS):
        return AgyOutcome(
            kind="QUOTA_EXCEEDED",
            returncode=returncode,
            conversation_id=conv_id,
            status=status or "ERROR",
            response_text=response_text,
            error_summary=error_haystack[:800],
            should_rotate_account=True,
            retryable_same_account=False,
        )

    if any(p.search(error_haystack) for p in AUTH_PATTERNS):
        return AgyOutcome(
            kind="AUTH_ERROR",
            returncode=returncode,
            conversation_id=conv_id,
            status=status or "ERROR",
            response_text=response_text,
            error_summary=error_haystack[:800],
            should_rotate_account=True,
            retryable_same_account=False,
        )

    if returncode == 0 and data is None:
        return AgyOutcome(
            kind="OK",
            returncode=returncode,
            conversation_id=conv_id,
            status=status,
            response_text=stdout or "",
            error_summary="",
            should_rotate_account=False,
            retryable_same_account=False,
        )

    return AgyOutcome(
        kind="OTHER_ERROR",
        returncode=returncode,
        conversation_id=conv_id,
        status=status or "ERROR",
        response_text=response_text,
        error_summary=error_haystack[:800],
        should_rotate_account=False,
        retryable_same_account=True,
    )


def parse_reset_delay_seconds(
    error_text: str,
    *,
    default_s: float = 900.0,
    min_s: float = 60.0,
    max_s: float = 86400.0,
    buffer_s: float = 30.0,
) -> tuple[float, str]:
    """
    Extract an explicit quota reset delay from error text when available;
    otherwise return default_s.
    """
    text = error_text or ""
    now_utc = datetime.now(UTC)

    for match in ISO_TIMESTAMP_RE.finditer(text):
        raw_ts = match.group(1)
        try:
            dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
            delta = (dt - now_utc).total_seconds()
            if 1.0 <= delta <= max_s:
                return min(max_s, max(min_s, delta + buffer_s)), f"iso:{raw_ts}"
        except ValueError:
            continue

    field_match = RETRY_DELAY_FIELD_RE.search(text)
    if field_match:
        val = float(field_match.group(1))
        unit = (field_match.group(2) or "s").lower()
        if unit.startswith("h"):
            secs = val * 3600.0
        elif unit.startswith("m"):
            secs = val * 60.0
        else:
            secs = val
        if secs > 0:
            return min(max_s, max(min_s, secs + buffer_s)), f"field:{field_match.group(0)}"

    for ctx_match in HUMAN_RESET_CONTEXT_RE.finditer(text):
        snippet = ctx_match.group(1)
        total_secs = 0.0
        matched_any = False
        for num_str, unit in DURATION_TOKEN_RE.findall(snippet):
            matched_any = True
            num = float(num_str)
            u = unit.lower()
            if u.startswith("h"):
                total_secs += num * 3600.0
            elif u.startswith("m"):
                total_secs += num * 60.0
            else:
                total_secs += num
        if matched_any and total_secs > 0:
            return min(max_s, max(min_s, total_secs + buffer_s)), f"text:{snippet.strip()}"

    return float(default_s), "default-poll"


def _format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes}m {secs}s"
    if minutes > 0:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def _extract_probe_cmd(base_cmd: list[str]) -> list[str]:
    exe = base_cmd[0] if base_cmd else "agy"
    model_args: list[str] = []
    i = 1
    while i < len(base_cmd):
        tok = base_cmd[i]
        if tok in ("--model", "-m") and i + 1 < len(base_cmd):
            model_args = [tok, base_cmd[i + 1]]
            break
        if tok.startswith("--model="):
            model_args = [tok]
            break
        i += 1
    return [
        exe,
        *model_args,
        "--dangerously-skip-permissions",
        "--output-format",
        "json",
        "-p",
        "Reply with only the word OK.",
    ]


def _probe_account_quota(
    probe_cmd: list[str],
    *,
    cwd: str | Path,
    timeout_s: int = 90,
) -> AgyOutcome:
    try:
        proc = subprocess.run(
            probe_cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired:
        return AgyOutcome(
            kind="TIMEOUT",
            returncode=124,
            conversation_id=None,
            status="TIMEOUT",
            response_text="",
            error_summary=f"Quota probe timed out after {timeout_s}s",
            should_rotate_account=False,
            retryable_same_account=True,
        )
    return classify_agy_result(proc.returncode, proc.stdout, proc.stderr)


def _sleep_with_heartbeat(
    total_seconds: float,
    *,
    heartbeat_s: float,
    emit: Callable[[str], None],
    wake_at: float,
) -> None:
    wake_str = datetime.fromtimestamp(wake_at).strftime("%Y-%m-%d %H:%M:%S")
    emit(
        f"[agy-runner] All accounts exhausted. Sleeping {_format_duration(total_seconds)} "
        f"until {wake_str} before probing for quota refresh..."
    )
    remaining = max(0.0, total_seconds)
    step = max(1.0, float(heartbeat_s))
    while remaining > 0:
        chunk = min(remaining, step)
        time.sleep(chunk)
        remaining = wake_at - time.time()
        if remaining > 5.0:
            emit(
                f"[agy-runner] Waiting for quota refresh... "
                f"{_format_duration(remaining)} remaining (next probe at {wake_str})."
            )


def _wait_until_any_account_refreshes(
    *,
    probe_cmd: list[str],
    cwd: str | Path,
    auth_failed_accounts: set[str],
    quota_poll_interval_s: float,
    heartbeat_interval_s: float,
    max_quota_wait_s: float | None,
    probe_timeout_s: int,
    emit: Callable[[str], None],
    single_account_delay_s: float | None = None,
) -> str | None:
    """
    Waits until at least one account's quota refreshes (verified via probe).
    Returns the refreshed account name (already activated), '<live-default>' if no saved
    profiles exist, or None if max_quota_wait_s is exceeded or every account has AUTH_ERROR.
    """
    wait_started = time.time()
    deadline = (wait_started + max_quota_wait_s) if max_quota_wait_s is not None else None
    saved_accounts = get_ordered_accounts()

    # Fallback when user hasn't registered profiles via agy_accounts.py
    if not saved_accounts:
        next_check = time.time() + (single_account_delay_s or quota_poll_interval_s)
        while True:
            now = time.time()
            if deadline is not None and now >= deadline:
                emit("[agy-runner] Reached max_quota_wait_s without quota refresh.")
                return None
            if next_check > now:
                sleep_for = next_check - now
                if deadline is not None:
                    sleep_for = min(sleep_for, max(0.0, deadline - now))
                if sleep_for > 0:
                    _sleep_with_heartbeat(
                        sleep_for,
                        heartbeat_s=heartbeat_interval_s,
                        emit=emit,
                        wake_at=now + sleep_for,
                    )
            if deadline is not None and time.time() >= deadline:
                emit("[agy-runner] Reached max_quota_wait_s without quota refresh.")
                return None

            emit("[agy-runner] Probing live account for quota refresh...")
            probe = _probe_account_quota(probe_cmd, cwd=cwd, timeout_s=probe_timeout_s)
            if probe.kind == "OK":
                emit("[agy-runner] Live account quota REFRESHED! Resuming stage.")
                return "<live-default>"
            if probe.kind == "AUTH_ERROR":
                emit(
                    "[agy-runner] Live account returned AUTH_ERROR during probe: "
                    f"{probe.error_summary}"
                )
                return None
            if probe.kind == "QUOTA_EXCEEDED":
                delay_s, src = parse_reset_delay_seconds(
                    probe.error_summary, default_s=quota_poll_interval_s
                )
                next_check = time.time() + delay_s
                emit(
                    f"[agy-runner] Live account still quota-exhausted ({src}); "
                    f"next probe in {_format_duration(delay_s)}."
                )
            else:
                next_check = time.time() + min(120.0, quota_poll_interval_s)
                emit(
                    f"[agy-runner] Transient probe error ({probe.kind}); "
                    f"retrying probe in {_format_duration(next_check - time.time())}."
                )

    while True:
        now = time.time()
        if deadline is not None and now >= deadline:
            emit("[agy-runner] Reached max_quota_wait_s while waiting for quota refresh.")
            return None

        due, earliest_future = get_due_or_earliest_quota_accounts(
            exclude=auth_failed_accounts,
            now=now,
        )

        if not due and earliest_future is None:
            emit(
                f"[agy-runner] No quota-waiting accounts remain; all accounts failed auth "
                f"({sorted(auth_failed_accounts)})."
            )
            return None

        if not due and earliest_future is not None:
            sleep_for = max(0.0, earliest_future - now)
            if deadline is not None:
                sleep_for = min(sleep_for, max(0.0, deadline - now))
            if sleep_for > 0:
                _sleep_with_heartbeat(
                    sleep_for,
                    heartbeat_s=heartbeat_interval_s,
                    emit=emit,
                    wake_at=now + sleep_for,
                )
            continue

        for candidate in due:
            if deadline is not None and time.time() >= deadline:
                emit("[agy-runner] Reached max_quota_wait_s while probing accounts.")
                return None

            use_account(candidate)
            emit(f"[agy-runner] Probing account '{candidate}' for quota refresh...")
            probe = _probe_account_quota(probe_cmd, cwd=cwd, timeout_s=probe_timeout_s)

            if probe.kind == "OK":
                clear_account_quota_exhausted(candidate)
                emit(
                    f"[agy-runner] Account '{candidate}' quota REFRESHED! "
                    f"Resuming stage immediately."
                )
                return candidate

            if probe.kind == "QUOTA_EXCEEDED":
                delay_s, src = parse_reset_delay_seconds(
                    probe.error_summary, default_s=quota_poll_interval_s
                )
                next_at = mark_account_quota_exhausted(
                    candidate, delay_s, reason=f"probe:{src}"
                )
                next_str = datetime.fromtimestamp(next_at).strftime("%Y-%m-%d %H:%M:%S")
                emit(
                    f"[agy-runner] Account '{candidate}' still quota-exhausted ({src}); "
                    f"next check at {next_str}."
                )
                continue

            if probe.kind == "AUTH_ERROR":
                auth_failed_accounts.add(candidate)
                emit(
                    f"[agy-runner] Account '{candidate}' returned AUTH_ERROR during probe "
                    f"(needs 'agy login'): {probe.error_summary[:200]}"
                )
                continue

            # Transient timeout/network error during probe: short backoff
            short_delay = min(120.0, quota_poll_interval_s)
            mark_account_quota_exhausted(
                candidate, short_delay, reason=f"probe-transient:{probe.kind}"
            )
            emit(
                f"[agy-runner] Probe on '{candidate}' hit transient {probe.kind}; "
                f"rechecking in {_format_duration(short_delay)}."
            )


def run_agy_with_account_failover(
    build_cmd: Callable[[str | None], list[str]],
    *,
    cwd: str | Path,
    timeout_s: int = 1800,
    max_same_account_retries: int = 2,
    wait_for_quota_refresh: bool = True,
    quota_poll_interval_s: float = 900.0,
    heartbeat_interval_s: float = 300.0,
    max_quota_wait_s: float | None = None,
    probe_timeout_s: int = 90,
    on_log: Callable[[str], None] | None = None,
) -> tuple[subprocess.CompletedProcess[str], AgyOutcome]:
    """
    Runs agy via build_cmd(resume_conversation_id).
    - Clean SUCCESS (exit=0, status=SUCCESS) is never misclassified as quota/auth.
    - Retries timeouts on the same account resuming the existing conversation.
    - On QUOTA_EXCEEDED, records cooldown, switches to the next ready account
      (acc1 -> acc2 -> acc3), and reruns from the current workspace state.
    - When ALL accounts are quota-exhausted and wait_for_quota_refresh=True, sleeps with
      heartbeat logs, probes accounts when due, and resumes automatically once quota refreshes.
    """

    def _emit(msg: str) -> None:
        print(msg, flush=True)
        if on_log:
            on_log(msg)

    auth_failed_accounts: set[str] = set()
    resume_conv: str | None = None
    same_account_attempt = 0
    probe_cmd = _extract_probe_cmd(build_cmd(None))

    while True:
        saved_accounts = get_ordered_accounts()
        active_account = get_active_account_name() or "<live-default>"

        # If the active account is already known to be in cooldown (e.g. from a previous stage),
        # switch to a ready account or wait for refresh before launching a full agy turn.
        if (
            saved_accounts
            and active_account in saved_accounts
            and (
                active_account in auth_failed_accounts
                or is_account_in_quota_cooldown(active_account)
            )
        ):
            ready = rotate_to_ready_account(exclude=auth_failed_accounts)
            if ready is not None:
                _emit(
                    f"[agy-runner] Active account '{active_account}' is cooling down; "
                    f"pre-switched to ready account '{ready}'."
                )
                active_account = ready
                resume_conv = None
                same_account_attempt = 0
            elif wait_for_quota_refresh:
                refreshed = _wait_until_any_account_refreshes(
                    probe_cmd=probe_cmd,
                    cwd=cwd,
                    auth_failed_accounts=auth_failed_accounts,
                    quota_poll_interval_s=quota_poll_interval_s,
                    heartbeat_interval_s=heartbeat_interval_s,
                    max_quota_wait_s=max_quota_wait_s,
                    probe_timeout_s=probe_timeout_s,
                    emit=_emit,
                )
                if refreshed is None:
                    fake_proc = subprocess.CompletedProcess(
                        args=probe_cmd, returncode=2, stdout="", stderr="All accounts unavailable."
                    )
                    return fake_proc, AgyOutcome(
                        kind="QUOTA_EXCEEDED",
                        returncode=2,
                        conversation_id=None,
                        status="ERROR",
                        response_text="",
                        error_summary=(
                            "All accounts exhausted or auth-failed and wait limit reached."
                        ),
                        should_rotate_account=True,
                        retryable_same_account=False,
                    )
                active_account = refreshed
                resume_conv = None
                same_account_attempt = 0

        cmd = build_cmd(resume_conv)
        _emit(
            f"[agy-runner] account={active_account} resume_conv={resume_conv} "
            f"attempt={same_account_attempt + 1}"
        )

        try:
            proc = subprocess.run(
                cmd,
                cwd=str(cwd),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
            )
            outcome = classify_agy_result(proc.returncode, proc.stdout, proc.stderr)
        except subprocess.TimeoutExpired as exc:
            out_s = (
                exc.stdout.decode("utf-8", errors="replace")
                if isinstance(exc.stdout, bytes)
                else (exc.stdout or "")
            )
            err_s = (
                exc.stderr.decode("utf-8", errors="replace")
                if isinstance(exc.stderr, bytes)
                else (exc.stderr or "")
            )
            proc = subprocess.CompletedProcess(
                args=cmd, returncode=124, stdout=out_s, stderr=err_s
            )
            parsed = parse_agy_stdout(out_s)
            outcome = AgyOutcome(
                kind="TIMEOUT",
                returncode=124,
                conversation_id=(
                    parsed.get("conversation_id") if isinstance(parsed, dict) else resume_conv
                ),
                status="TIMEOUT",
                response_text="",
                error_summary=f"subprocess timeout after {timeout_s}s",
                should_rotate_account=False,
                retryable_same_account=True,
            )

        if outcome.kind == "OK":
            if active_account in saved_accounts:
                clear_account_quota_exhausted(active_account)
            return proc, outcome

        if outcome.kind == "QUOTA_EXCEEDED":
            delay_s, delay_src = parse_reset_delay_seconds(
                outcome.error_summary, default_s=quota_poll_interval_s
            )
            if active_account in saved_accounts:
                next_at = mark_account_quota_exhausted(
                    active_account, delay_s, reason=delay_src
                )
                next_str = datetime.fromtimestamp(next_at).strftime("%Y-%m-%d %H:%M:%S")
                _emit(
                    f"[agy-runner] QUOTA_EXCEEDED on '{active_account}' ({delay_src}; "
                    f"cooldown until {next_str})."
                )
            else:
                _emit(f"[agy-runner] QUOTA_EXCEEDED on '{active_account}' ({delay_src}).")

            resume_conv = None
            same_account_attempt = 0

            next_acc = rotate_to_ready_account(exclude=auth_failed_accounts)
            if next_acc is not None:
                _emit(
                    f"[agy-runner] Switched to '{next_acc}'. "
                    f"Rerunning stage from current workspace state."
                )
                continue

            if not wait_for_quota_refresh:
                _emit("[agy-runner] All accounts quota-exhausted and wait_for_quota_refresh=False.")
                return proc, outcome

            refreshed = _wait_until_any_account_refreshes(
                probe_cmd=probe_cmd,
                cwd=cwd,
                auth_failed_accounts=auth_failed_accounts,
                quota_poll_interval_s=quota_poll_interval_s,
                heartbeat_interval_s=heartbeat_interval_s,
                max_quota_wait_s=max_quota_wait_s,
                probe_timeout_s=probe_timeout_s,
                emit=_emit,
                single_account_delay_s=delay_s,
            )
            if refreshed is None:
                return proc, outcome
            continue

        if outcome.kind == "AUTH_ERROR":
            if active_account in saved_accounts:
                auth_failed_accounts.add(active_account)
            _emit(
                f"[agy-runner] AUTH_ERROR on '{active_account}': {outcome.error_summary[:250]}"
            )
            resume_conv = None
            same_account_attempt = 0

            next_acc = rotate_to_ready_account(exclude=auth_failed_accounts)
            if next_acc is not None:
                _emit(
                    f"[agy-runner] Switched away from auth-failed '{active_account}' "
                    f"to '{next_acc}'."
                )
                continue

            # If other accounts are in quota cooldown (not auth-failed), wait for them to refresh.
            if wait_for_quota_refresh and saved_accounts:
                due, earliest = get_due_or_earliest_quota_accounts(exclude=auth_failed_accounts)
                if due or earliest is not None:
                    refreshed = _wait_until_any_account_refreshes(
                        probe_cmd=probe_cmd,
                        cwd=cwd,
                        auth_failed_accounts=auth_failed_accounts,
                        quota_poll_interval_s=quota_poll_interval_s,
                        heartbeat_interval_s=heartbeat_interval_s,
                        max_quota_wait_s=max_quota_wait_s,
                        probe_timeout_s=probe_timeout_s,
                        emit=_emit,
                    )
                    if refreshed is not None:
                        continue

            _emit("[agy-runner] No working accounts left after AUTH_ERROR.")
            return proc, outcome

        if outcome.retryable_same_account and same_account_attempt < max_same_account_retries:
            same_account_attempt += 1
            resume_conv = outcome.conversation_id or resume_conv
            _emit(
                f"[agy-runner] {outcome.kind} (exit={proc.returncode}); "
                f"retrying on '{active_account}' (conv={resume_conv})."
            )
            continue

        return proc, outcome
