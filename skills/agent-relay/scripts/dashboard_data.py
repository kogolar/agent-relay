"""Read the fields that the local dashboard can display."""
from __future__ import annotations

from collections.abc import Callable
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

from costs import cost_estimate, cost_totals
from host_session import host_chat_key
from job_state import ACTIVE, job_path
from job_text import TEXT_LIMIT, capped, load_job_text
from job_trace import read_trace
from performance import performance, recent_jobs
from runtime_state import get_cache_dir
from verification import metrics_report

ATTEMPT_FIELDS = (
    "provider", "model", "effort", "worker_ok", "check_exit", "verified", "seconds",
    "input_tokens", "output_tokens", "cost_usd", "cache_read_tokens", "thinking_tokens",
    "resumed", "verification_expected", "verification_skipped", "failure", "budget_status", "failure_id",
)
WORKFLOW_ID_FIELDS = ("workflow_id", "step_id")
JOB_FIELDS = (
    "job_id", "task", "role", "status", "provider", "model", "effort", "phase", "started_at",
    "updated_at", "elapsed_seconds", "stop_reason", "verified", "verification_skipped", "restricted",
    "resumable", "parent_job", "benchmark_id", "record_metrics", "max_job_seconds",
    "timeout_seconds", "timeout_source",
    "cwd", "changed_files", "risk", "complexity", "author", "host_provider",
    "host_reserve_percent", "allowed_providers", "routing_policy", "required",
    *WORKFLOW_ID_FIELDS, "depends_on", "results_from", "result_status", "upstream_sources",
    "upstream_chars", "upstream_estimated_tokens", "blocked_by", "origin_cwd",
    "base_from", "base_commit", "input_commit", "snapshot_commit", "record_job_text",
)
SAVED_TEXT_FIELDS = ("prompt", "prompt_truncated", "answer", "answer_truncated", "answer_attempt", "answer_withheld")
HANDOFF_FIELDS = ("created_at", "source_provider", "source_model", "source_effort", "failure_reason",
                  "recommended_action", "dirty_files")
DIFF_LIMIT = 50_000
COOLDOWN_FIELDS = ("recorded_at", "reset_at", "reset_in_minutes", "cooldown_expires_in_minutes")


def fields(record: dict[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    return {name: record[name] for name in names if name in record}


def text_list(value: object) -> list[str] | None:
    if not isinstance(value, list):
        return None
    return [item for item in value if isinstance(item, str) and item]


def workflow_budget_fields(job: dict[str, Any]) -> dict[str, Any]:
    """Only expose finite, nonnegative budget figures from the local record."""
    result = {}
    for key in ("workflow_budget_usd", "workflow_budget_reservation_usd", "workflow_budget_charge_usd"):
        value = job.get(key)
        if type(value) in (int, float) and 0 <= value <= sys.float_info.max and math.isfinite(value):
            result[key] = value
    return result


def step_approval(job: dict[str, Any]) -> dict[str, Any] | None:
    """The approval wait of a workflow step, with only the fields of the right type, or None."""
    approval = job.get("approval")
    if not isinstance(approval, dict):
        return None
    shown: dict[str, Any] = {"for": text_list(approval.get("for")) or []}
    for key in ("decision", "source", "reason", "requested_at", "decided_at"):
        if isinstance(approval.get(key), str) and approval[key]:
            shown[key] = approval[key]
    if type(approval.get("timeout_minutes")) is int:
        shown["timeout_minutes"] = approval["timeout_minutes"]
    checklist = approval.get("checklist")
    shown["checklist"] = [
        {"step": item["step"], "manual_checks": text_list(item.get("manual_checks")) or []}
        for item in (checklist if isinstance(checklist, list) else [])
        if isinstance(item, dict) and isinstance(item.get("step"), str) and item["step"]]
    return shown


def approval_results(job: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The saved answers of the steps that the user must approve, only while the step waits."""
    approval = job.get("approval")
    if job["status"] != "awaiting_step_approval" or not isinstance(approval, dict):
        return None
    listed = approval.get("results")
    # A runner before 1.19.0 does not list the jobs.
    return [{"step": item["step"], "job_id": item["job_id"], "saved_text": saved_text(item["job_id"])}
            for item in listed if isinstance(item, dict)
            and all(isinstance(item.get(key), str) and item[key] for key in ("step", "job_id"))
            ] if isinstance(listed, list) else None


def failure_review(job: dict[str, Any]) -> dict[str, str] | None:
    """The status and verdict of the failure review (ADR-0038). The record has no text from the reviewer."""
    review = job.get("diagnosis")
    if not isinstance(review, dict) or not isinstance(review.get("status"), str):
        return None
    return {key: review[key] for key in ("status", "verdict", "provider", "model", "job_id")
            if isinstance(review.get(key), str) and review[key]}


def upstream_checks(job: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The earlier checks of a recheck_upstream step, without entries of the wrong type, or None."""
    listed = job.get("upstream_checks")
    if not isinstance(listed, list):
        return None
    checks = []
    for item in listed:
        if not (isinstance(item, dict) and isinstance(item.get("step"), str) and item["step"]
                and type(item.get("passed")) is bool):
            continue
        check: dict[str, Any] = {"step": item["step"], "passed": item["passed"]}
        if type(item.get("exit_code")) is int:
            check["exit_code"] = item["exit_code"]
        seconds = item.get("check_seconds")
        if type(seconds) in (int, float) and seconds >= 0:
            check["seconds"] = seconds
        checks.append(check)
    return checks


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
    listed = job.get("attempts")
    # A hand-edited record can hold other types here.
    for attempt in listed if isinstance(listed, list) else []:
        if not isinstance(attempt, dict):
            continue
        details = {**fields(attempt, ATTEMPT_FIELDS), **cost_estimate(attempt)}
        comparison = attempt.get("comparison")
        if comparison:
            details["comparison"] = {
                **fields(comparison, ("exit_code", "diagnostic_changed")),
                **{name: len(comparison.get(name, [])) for name in ("added", "resolved", "remaining")},
            }
        if tools := text_list(attempt.get("denied_tools")):
            details["denied_tools"] = tools
        attempts.append(details)
    baseline = job.get("baseline") or {}
    checks = upstream_checks(job)
    manual = text_list(job.get("manual_checks"))
    approval = step_approval(job)
    results = approval_results(job)
    review = failure_review(job)
    return {
        **fields(job, JOB_FIELDS),
        **workflow_budget_fields(job),
        **({"upstream_checks": checks} if checks is not None else {}),
        **({"manual_checks": manual} if manual else {}),
        **({"approval": approval} if approval is not None else {}),
        **({"approval_results": results} if results is not None else {}),
        **({"failure_review": review} if review is not None else {}),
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
        "handoff_available": handoff_path(job) is not None,
        "saved_text": saved_text(job["job_id"]),
        "output_files": [{"stream": stream, "path": job[stream + "_file"],
                          "exists": Path(job[stream + "_file"]).is_file()}
                         for stream in ("stdout", "stderr") if isinstance(job.get(stream + "_file"), str)],
    }


def saved_text(key: str) -> dict[str, Any] | None:
    try:
        data = load_job_text(key)
    except (OSError, ValueError):
        return {"error": "The saved prompt and answer could not be read."}
    return fields(data, SAVED_TEXT_FIELDS) if data is not None else None


def handoff_path(job: dict[str, Any]) -> Path | None:
    """The job's handoff packet, only if it is a plain file in the cache's handoffs folder."""
    name = job.get("handoff_file")
    if not isinstance(name, str):
        return None
    path = Path(name)
    folder = get_cache_dir() / "handoffs"
    if (path.parent.resolve() != folder.resolve() or path.is_symlink() or not path.is_file()
            or not re.fullmatch(r"[\w.-]+\.json", path.name)):
        return None
    return path


def job_handoff(job: dict[str, Any]) -> dict[str, Any]:
    path = handoff_path(job)
    if path is None:
        return {"available": False, "reason": "This job has no handoff packet on this computer."}
    packet = read_record(path)
    prompt, prompt_cut = capped(str(packet.get("original_prompt") or ""), TEXT_LIMIT)
    diff, diff_cut = capped(str(packet.get("git_diff") or ""), DIFF_LIMIT)
    return {"available": True, **fields(packet, HANDOFF_FIELDS),
            "original_prompt": prompt, "prompt_truncated": prompt_cut, "git_diff": diff, "diff_truncated": diff_cut,
            "suggested_fallbacks": [fields(item, ("provider", "model", "effort", "available"))
                                    for item in packet.get("suggested_fallbacks") or [] if isinstance(item, dict)]}


def job_trace(job: dict[str, Any], *, latest: bool = False) -> dict[str, Any]:
    return read_trace(job.get("provider"), job.get("session_id"), latest=latest)


def host_trace(job: dict[str, Any]) -> dict[str, Any]:
    """The latest activity of the chat that started this job."""
    if host_chat_key(job) is None:
        return {"available": False, "reason": "This job has no link to the chat that started it."}
    return read_trace(job["host_provider"], job["host_session_id"], latest=True)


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
              ("Saved prompts and answers", "job-text", r"[a-f0-9]{32}\.json"),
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

    skipped_records: list[str] = []
    sections = {
        "usage": lambda: metrics_report(paths=metric_paths()),
        "measurements": lambda: measurements(metric_paths()),
        "performance": lambda: performance(recent_jobs(skipped_records=skipped_records)),
        "benchmarks": lambda: benchmarks(cache),
        "sessions": lambda: sessions(cache),
        "cooldowns": lambda: cooldown_records(cache, load_cooldowns()),
        "inventory": lambda: inventory(cache),
    }
    result: dict[str, Any] = {"cache": str(cache), "errors": [], "skipped_records": skipped_records}
    for name, load in sections.items():
        try:
            result[name] = load()
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            result[name] = []
            result["errors"].append(name)
    return result
