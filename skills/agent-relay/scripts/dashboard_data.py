"""Read the fields that the local dashboard can display."""
from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import re
from typing import Any

from costs import cost_estimate, cost_totals
from job_state import ACTIVE, job_path
from performance import performance, recent_jobs
from runtime_state import get_cache_dir
from verification import metrics_report

ATTEMPT_FIELDS = (
    "provider", "model", "effort", "worker_ok", "check_exit", "verified", "seconds",
    "input_tokens", "output_tokens", "cost_usd", "cache_read_tokens", "thinking_tokens",
    "resumed", "verification_expected", "failure", "budget_status", "failure_id",
)
WORKFLOW_ID_FIELDS = ("workflow_id", "step_id")
JOB_FIELDS = (
    "job_id", "task", "status", "provider", "model", "effort", "phase", "started_at",
    "updated_at", "elapsed_seconds", "stop_reason", "verified", "restricted",
    "resumable", "parent_job", "benchmark_id", "record_metrics", "max_job_seconds",
    "cwd", "changed_files", "risk", "complexity", "author", "host_provider",
    "host_reserve_percent", "allowed_providers", "routing_policy", "required",
    *WORKFLOW_ID_FIELDS, "depends_on", "results_from", "result_status", "upstream_sources",
    "upstream_chars", "upstream_estimated_tokens", "blocked_by", "origin_cwd",
    "base_from", "base_commit", "input_commit", "snapshot_commit",
)
COOLDOWN_FIELDS = ("recorded_at", "reset_at", "reset_in_minutes", "cooldown_expires_in_minutes")


def fields(record: dict[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    return {name: record[name] for name in names if name in record}


def job_details(job: dict[str, Any]) -> dict[str, Any]:
    selection = []
    for choice in job.get("selection") or []:
        selection.append({
            **fields(choice, ("task", "complexity", "reason", "model")),
            "candidates": [fields(candidate, ("model", "effort", "available", "shares_host_quota",
                                               "benchmark_pass_rate"))
                           for candidate in choice.get("candidates", [])],
        })
    attempts = []
    for attempt in job.get("attempts", []):
        details = {**fields(attempt, ATTEMPT_FIELDS), **cost_estimate(attempt)}
        comparison = attempt.get("comparison")
        if comparison:
            details["comparison"] = {
                **fields(comparison, ("exit_code", "diagnostic_changed")),
                **{name: len(comparison.get(name, [])) for name in ("added", "resolved", "remaining")},
            }
        attempts.append(details)
    baseline = job.get("baseline") or {}
    return {
        **fields(job, JOB_FIELDS),
        "cancel_requested": job["status"] in ACTIVE and job_path(job["job_id"]).with_suffix(".cancel").exists(),
        "attempts": attempts,
        **cost_totals(attempts),
        "baseline": fields(baseline, ("exit_code", "failure", "seconds")),
        "baseline_failed_checks": len(baseline["failed_tests"]) if "failed_tests" in baseline else None,
        "limits": fields(job.get("limits") or {}, ("input_tokens", "output_tokens", "cost_usd")),
        "plan": [dict(zip(("provider", "model", "effort"), step)) for step in (job.get("plan") or [])],
        "selection": selection,
        "skipped_attempts": [fields(item, ("provider", "model", "effort"))
                             for item in (job.get("skipped_attempts") or [])],
        "handoff": Path(job["handoff_file"]).name if job.get("handoff_file") else None,
    }


def stored_files(cache: Path, folder: str, pattern: str) -> list[Path]:
    directory = cache / folder
    if directory.is_symlink() or not directory.is_dir():
        return []
    return sorted(path for path in directory.iterdir()
                  if re.fullmatch(pattern, path.name) and not path.is_symlink())


def read_record(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid dashboard record.")
    return data


def benchmarks(cache: Path) -> list[dict[str, Any]]:
    result = []
    for path in stored_files(cache, "benchmarks", r"[a-f0-9]{32}\.json"):
        report = read_record(path)
        result.append({
            **fields(report, ("status", "task_type", "complexity", "risk", "commit", "cases",
                              "runs", "models", "efforts", "stop_reason")),
            "benchmark_id": path.stem,
            "trials": [fields(trial, ("case", "job_id", "model", "effort", "verified"))
                       for trial in report.get("trials", [])],
            "summary": [fields(row, ("model", "effort", "jobs", "first_pass_rate", "median_seconds", "cost_usd",
                                     "estimated_cost_usd", "estimated_attempts", "unknown_cost_attempts", "cost_total_usd"))
                        for row in report.get("summary", [])],
        })
    return result


def sessions(cache: Path) -> list[dict[str, Any]]:
    return [{"record": path.stem, **fields(read_record(path), (
        "model", "effort", "task", "complexity", "risk", "routing_policy", "restricted",
        "host_provider", "host_reserve_percent", "allowed_providers", "required",
    ))} for path in stored_files(cache, "sessions", r"[a-f0-9]{64}\.json")]


def measurements(paths: list[Path]) -> list[dict[str, Any]]:
    result = []
    for path in paths:
        record = read_record(path)
        for index, attempt in enumerate(record.get("attempts", []), 1):
            result.append({"record": path.stem, "attempt": index, **fields(record, ("task", "recorded_at")),
                           **fields(attempt, ATTEMPT_FIELDS), **cost_estimate(attempt)})
    return sorted(result, key=lambda row: row.get("recorded_at") or "", reverse=True)


def cooldown_records(cache: Path, active: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    path = cache / "cooldowns.json"
    saved = read_record(path) if path.is_file() and not path.is_symlink() else {}
    return [{"provider": provider, "active": provider in active, **fields(entry, COOLDOWN_FIELDS)}
            for provider, entry in sorted({**saved, **active}.items()) if isinstance(entry, dict)]


def inventory(cache: Path) -> list[dict[str, Any]]:
    groups = (("Jobs", "jobs", r"[a-f0-9]{32}\.json"),
              ("Metrics", "metrics", r"[a-f0-9]{32}\.json"),
              ("Benchmarks", "benchmarks", r"[a-f0-9]{32}\.json"),
              ("Sessions", "sessions", r"[a-f0-9]{64}\.json"),
              ("Handoffs", "handoffs", r"[\w.-]+\.json"),
              ("Worktrees", "worktrees", r"[\w.-]+"))
    result = []
    for title, folder, pattern in groups:
        paths = stored_files(cache, folder, pattern)
        result.append({"kind": title, "folder": folder, "count": len(paths),
                       "names": [path.name for path in paths] if folder in ("handoffs", "worktrees") else []})
    return result


def records(load_cooldowns: Callable[[], dict[str, dict[str, Any]]]) -> dict[str, Any]:
    cache = get_cache_dir()

    def metric_paths() -> list[Path]:
        return stored_files(cache, "metrics", r"[a-f0-9]{32}\.json")

    sections = {
        "usage": lambda: metrics_report(paths=metric_paths()),
        "measurements": lambda: measurements(metric_paths()),
        "performance": lambda: performance(recent_jobs()),
        "benchmarks": lambda: benchmarks(cache),
        "sessions": lambda: sessions(cache),
        "cooldowns": lambda: cooldown_records(cache, load_cooldowns()),
        "inventory": lambda: inventory(cache),
    }
    result: dict[str, Any] = {"cache": str(cache), "errors": []}
    for name, load in sections.items():
        try:
            result[name] = load()
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            result[name] = []
            result["errors"].append(name)
    return result
