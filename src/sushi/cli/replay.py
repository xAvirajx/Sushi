"""Timing & accuracy replay CLI (`uv run sushi replay [run_id | --latest]`)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from sushi.telemetry.run_log import (
    DEFAULT_RUNS_DIR,
    load_run_records,
    resolve_run_file,
)

DECISION_P50_TARGET_MS = 750.0


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    rank = (pct / 100.0) * (len(ordered) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return round(ordered[lo], 2)
    frac = rank - lo
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * frac, 2)


def _metric_percentiles(records: list[dict[str, Any]], key: str) -> dict[str, float]:
    vals = [float(r.get(key, 0.0)) for r in records]
    return {
        "p50": _percentile(vals, 50.0),
        "p95": _percentile(vals, 95.0),
    }


def compute_run_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute latency percentiles and accuracy metrics for a run."""
    total_steps = len(records)
    total_task_ms = round(sum(float(r.get("total_step_ms", 0.0)) for r in records), 2)
    verified_count = sum(1 for r in records if bool(r.get("verified_bool", False)))
    success_rate_pct = round((verified_count / total_steps) * 100.0, 1) if total_steps else 0.0

    retried = [r for r in records if int(r.get("retries", 0)) > 0]
    recovered = [r for r in retried if bool(r.get("verified_bool", False))]
    recovery_rate_pct = (
        round((len(recovered) / len(retried)) * 100.0, 1) if retried else 100.0
    )

    uia_stats = _metric_percentiles(records, "uia_ms")
    first_line_stats = _metric_percentiles(records, "llm_first_line_ms")
    decision_stats = _metric_percentiles(records, "decision_ms")
    exec_stats = _metric_percentiles(records, "exec_ms")

    return {
        "steps": total_steps,
        "verified_steps": verified_count,
        "retried_steps": len(retried),
        "recovered_steps": len(recovered),
        "total_task_ms": total_task_ms,
        "success_rate_pct": success_rate_pct,
        "recovery_rate_pct": recovery_rate_pct,
        "uia_ms": uia_stats,
        "llm_first_line_ms": first_line_stats,
        "decision_ms": decision_stats,
        "exec_ms": exec_stats,
        "decision_p50_pass": decision_stats["p50"] < DECISION_P50_TARGET_MS,
    }


def _truncate(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    return text[: max(1, width - 3)] + "..."


def format_replay_report(run_path: Path, records: list[dict[str, Any]]) -> str:
    """Format a step-by-step table and summary footer for a recorded run."""
    lines: list[str] = [f"Run: {run_path.name} ({len(records)} steps)"]
    header = (
        f"{'Step':>4} | {'Mode':<10} | {'Command':<30} | {'UIA ms':>7} | "
        f"{'1st-Line ms':>11} | {'Decide ms':>9} | {'Exec ms':>7} | "
        f"{'Verified':<8} | {'Retries':>7} | {'Safety':<16} | {'RSS':>7}"
    )
    sep = "-" * len(header)
    lines.extend([sep, header, sep])

    for rec in records:
        step_idx = int(rec.get("step_index", 0))
        mode = _truncate(str(rec.get("mode", "")), 10)
        cmd = _truncate(str(rec.get("command_raw", "")), 30)
        uia_ms = float(rec.get("uia_ms", 0.0))
        first_ms = float(rec.get("llm_first_line_ms", 0.0))
        dec_ms = float(rec.get("decision_ms", 0.0))
        exec_ms = float(rec.get("exec_ms", 0.0))
        verified = "YES" if bool(rec.get("verified_bool", False)) else "NO"
        retries = int(rec.get("retries", 0))
        safety = _truncate(str(rec.get("safety_verdict", "")), 16)
        rss = float(rec.get("rss_mib", 0.0))
        lines.append(
            f"{step_idx:>4} | {mode:<10} | {cmd:<30} | {uia_ms:>7.1f} | "
            f"{first_ms:>11.1f} | {dec_ms:>9.1f} | {exec_ms:>7.1f} | "
            f"{verified:<8} | {retries:>7} | {safety:<16} | {rss:>7.1f}"
        )

    summary = compute_run_summary(records)
    dec_badge = (
        f"PASS (< {DECISION_P50_TARGET_MS:.0f}ms)"
        if summary["decision_p50_pass"]
        else f"FAIL (>= {DECISION_P50_TARGET_MS:.0f}ms)"
    )
    rec_pct = summary["recovery_rate_pct"]
    rec_ok = summary["recovered_steps"]
    rec_tot = summary["retried_steps"]
    recovery_note = (
        f"{rec_pct:.1f}% ({rec_ok}/{rec_tot})" if rec_tot > 0 else "N/A (0 retried)"
    )

    lines.extend(
        [
            sep,
            f"Total Task Time : {summary['total_task_ms']:.1f} ms",
            f"Success Rate    : {summary['success_rate_pct']:.1f}% "
            f"({summary['verified_steps']}/{summary['steps']})",
            f"Self-Correction : {recovery_note}",
            f"uia_ms          : p50={summary['uia_ms']['p50']:.1f}ms  "
            f"p95={summary['uia_ms']['p95']:.1f}ms",
            f"llm_first_line  : p50={summary['llm_first_line_ms']['p50']:.1f}ms  "
            f"p95={summary['llm_first_line_ms']['p95']:.1f}ms",
            f"decision_ms     : p50={summary['decision_ms']['p50']:.1f}ms  "
            f"p95={summary['decision_ms']['p95']:.1f}ms  [{dec_badge}]",
            f"exec_ms         : p50={summary['exec_ms']['p50']:.1f}ms  "
            f"p95={summary['exec_ms']['p95']:.1f}ms",
        ]
    )
    return "\n".join(lines)


def format_comparison_report(
    path_a: Path,
    records_a: list[dict[str, Any]],
    path_b: Path,
    records_b: list[dict[str, Any]],
) -> str:
    """Compare two runs and flag latency or accuracy regressions."""
    sum_a = compute_run_summary(records_a)
    sum_b = compute_run_summary(records_b)

    def _model_label(records: list[dict[str, Any]]) -> str:
        if not records:
            return "unknown"
        r = records[0]
        p_prov = r.get("planner_provider", "?")
        p_mod = r.get("planner_model", "?")
        d_prov = r.get("decision_provider", "?")
        d_mod = r.get("decision_model", "?")
        return f"{p_prov}:{p_mod} / {d_prov}:{d_mod}"

    lines = [
        f"Compare A: {path_a.name} ({_model_label(records_a)})",
        f"Compare B: {path_b.name} ({_model_label(records_b)})",
        "-" * 78,
        f"{'Metric':<24} {'Run A':>12} {'Run B':>12} {'Delta (B-A)':>14}  Status",
        "-" * 78,
    ]

    acc_a = float(sum_a["success_rate_pct"])
    acc_b = float(sum_b["success_rate_pct"])
    acc_delta = acc_b - acc_a
    acc_status = "REGRESSION" if acc_delta < -0.1 else ("IMPROVED" if acc_delta > 0.1 else "SAME")
    lines.append(
        f"{'success_rate (%)':<24} {acc_a:>12.1f} {acc_b:>12.1f} {acc_delta:>+14.1f}  {acc_status}"
    )

    for metric in ("uia_ms", "llm_first_line_ms", "decision_ms", "exec_ms"):
        for stat in ("p50", "p95"):
            va = float(sum_a[metric][stat])
            vb = float(sum_b[metric][stat])
            delta = vb - va
            status = "REGRESSION" if delta > 50.0 else ("FASTER" if delta < -50.0 else "OK")
            label = f"{metric}.{stat} (ms)"
            lines.append(f"{label:<24} {va:>12.1f} {vb:>12.1f} {delta:>+14.1f}  {status}")

    lines.append("-" * 78)
    return "\n".join(lines)


def run_replay_cli(
    *,
    run_id: str | None = None,
    latest: bool = False,
    compare: tuple[str, str] | None = None,
    runs_dir: str | Path = DEFAULT_RUNS_DIR,
) -> int:
    """Execute `sushi replay` and return 0 on success or 1 on missing/invalid run."""
    base_dir = Path(runs_dir)
    try:
        if compare is not None:
            path_a = resolve_run_file(base_dir, run_id=compare[0])
            path_b = resolve_run_file(base_dir, run_id=compare[1])
            print(
                format_comparison_report(
                    path_a,
                    load_run_records(path_a),
                    path_b,
                    load_run_records(path_b),
                )
            )
            return 0

        target = resolve_run_file(base_dir, run_id=run_id, latest=latest or (run_id is None))
        records = load_run_records(target)
        print(format_replay_report(target, records))
        return 0
    except FileNotFoundError as exc:
        print(str(exc))
        return 1
