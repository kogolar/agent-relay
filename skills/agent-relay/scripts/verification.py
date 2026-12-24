"""Verification and local per-attempt measurements."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
from typing import Any
from uuid import uuid4

from costs import cost_estimate, cost_totals
from runtime_state import atomic_json, get_cache_dir


def worker_failure(row: dict[str, Any]) -> str | None:
    for key in ("cancelled", "blocked", "auth_error", "budget_exceeded", "rate_limited",
                "timed_out", "invalid_response"):
        if row.get(key):
            return key
    return None if row["ok"] else "worker_error"


def outcome(row: dict[str, Any]) -> dict[str, Any]:
    failure = worker_failure(row)
    parsed = row.get("parsed")
    if not isinstance(parsed, dict):
        parsed = {}
    return {"status": "failed" if failure else "completed", "failure": failure,
            "summary": parsed.get("structured_output") or parsed.get("result"),
            "changed_files": row.get("dirty_files"), "resumable": row.get("resumable", False),
            "checks": []}


def job_status(reason: str | None) -> str:
    return {None: "awaiting_acceptance", "cancelled": "cancelled", "blocked": "waiting_for_approval",
            "auth_error": "authentication_required", "rate_limited": "quota_blocked",
            "budget_exceeded": "budget_blocked", "job_timeout": "timed_out",
            "timeout": "timed_out", "timed_out": "timed_out"}.get(reason, "failed")


def check_failure(check: dict[str, Any]) -> tuple[str | None, str | None, str]:
    if check["ok"]:
        return None, None, ""
    if check.get("stop_reason"):
        return check["stop_reason"], None, ""
    if check["returncode"] != 1:
        return "verification_setup", None, ""
    text = check["stderr"] + "\n" + check["stdout"]
    if re.search(r"(?m)^(?:ModuleNotFoundError:|ImportError:|PermissionError:|command not found:)", text):
        return "verification_setup", None, ""
    # The note has only test identifiers and diagnostic codes. failure_report redacts the output itself.
    labels = re.findall(r"(?m)^(?:FAIL|ERROR|FAILED):?\s+(test_[a-zA-Z0-9_]{1,100})\b", text)
    labels += re.findall(r"\b(?:TS\d{3,6}|E\d{3,5}|F\d{3})\b", text)
    labels = list(dict.fromkeys(labels))[:8]
    digest = hashlib.sha256(re.sub(r"\b\d+(\.\d+)?s\b", "", text).strip().encode()).hexdigest()
    note = "Local verification exited with code 1."
    if labels:
        note += " Failed tests or diagnostic codes: " + ", ".join(labels)
    return "verification_failed", digest, note


def budget_stop(attempts: list[dict[str, Any]], limits: dict[str, float]) -> str | None:
    for field, cap in limits.items():
        values = [row.get(field) for row in attempts]
        if any(value is None for value in values):
            return "usage_unknown"
        if sum(values) >= cap:
            return "budget_exceeded"
    return None


def verification_command(raw: str) -> list[str]:
    return verification_arguments(json.loads(raw), field="--verify-json")


def verification_arguments(argv: object, *, field: str) -> list[str]:
    if not isinstance(argv, list) or not argv or not all(
        isinstance(arg, str) and arg.strip() and "\0" not in arg for arg in argv
    ):
        raise ValueError(f"{field} requires a non-empty JSON array of command arguments.")
    return argv


# The file that each tool needs in the working folder or above it.
CHECK_MANIFESTS = {"npm": "package.json", "pnpm": "package.json", "yarn": "package.json",
                   "cargo": "Cargo.toml", "go": "go.mod"}
# These options select another folder, so the working folder says nothing.
FOLDER_OPTIONS = ("-C", "--prefix", "--dir", "--cwd", "--manifest-path")


def require_check_command(argv: list[str], cwd: Path, *, field: str) -> None:
    """Find a check that cannot start before a worker costs money."""
    program = argv[0]
    # A worker can create a script in the workspace, but it cannot install a program on PATH.
    if "/" not in program and shutil.which(program) is None:
        raise ValueError(f"{field} cannot start: {program} is not on PATH. No worker started.")
    manifest = CHECK_MANIFESTS.get(program)
    if (manifest and not any(arg.startswith(FOLDER_OPTIONS) for arg in argv[1:])
            and not any((folder / manifest).is_file() for folder in (cwd, *cwd.parents))):
        print(f"Warning: {field} uses {program}, but {cwd} has no {manifest}. "
              "The check will fail if the worker does not create it.", file=sys.stderr)


def denied_tools(denials: list[Any]) -> list[str]:
    """Name each tool that agy denied once. An allow rule needs the action name, so show it too."""
    names = []
    for item in denials:
        tool, action = item.get("display_name"), item.get("action")
        if tool or action:
            names.append(f"{tool} ({action})" if tool and action else tool or action)
    return list(dict.fromkeys(names))


def attempt_record(worker: dict[str, Any], check: dict[str, Any] | None) -> dict[str, Any]:
    usage = worker.get("usage") or {}
    record = {
        "provider": worker["provider"], "model": worker["model"], "effort": worker["effort"],
        "worker_ok": worker["ok"], "check_exit": check["returncode"] if check else None,
        "verified": bool(worker["ok"] and check and check["ok"]),
        "seconds": worker["duration_sec"] + (check["duration_sec"] if check else 0),
        "input_tokens": usage.get("total_input_tokens", usage.get("input_tokens")),
        "output_tokens": usage.get("output_tokens"), "cost_usd": worker.get("total_cost_usd"),
        "cache_read_tokens": usage.get("cache_read_input_tokens"),
        "thinking_tokens": usage.get("thinking_tokens"),
        "resumed": bool(worker.get("resumed")),
        "verification_expected": False,
    }
    if worker["provider"] == "gemini" and (tools := denied_tools(worker.get("permission_denials") or [])):
        record["denied_tools"] = tools
    if worker.get("usage_scope"):
        record["usage_scope"] = worker["usage_scope"]
    return {**record, **cost_estimate({**worker, **record})}


def save_metrics(task: str, attempts: list[dict[str, Any]], *, job_id: str | None = None) -> None:
    try:
        atomic_json(get_cache_dir() / "metrics" / f"{job_id or uuid4().hex}.json", {
            "task": task, "attempts": attempts, "recorded_at": datetime.now(timezone.utc).isoformat(),
        })
    except (OSError, ValueError) as exc:
        # A measurement failure must not make a completed worker look safe to retry.
        print(f"Warning: cannot store usage metrics: {exc}", file=sys.stderr)


def metrics_report(*, by_task: bool = False, paths: Iterable[Path] | None = None) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    if paths is None:
        paths = (get_cache_dir() / "metrics").glob("*.json")
    for path in paths:
        run = json.loads(path.read_text(encoding="utf-8"))
        for index, row in enumerate(run["attempts"]):
            key = (run["task"], "*" if by_task else row["model"], "*" if by_task else row["effort"])
            groups[key].append({**row, "first": index == 0})
    result = []
    for (task, model, effort), rows in sorted(groups.items()):
        verified = sum(row["verified"] for row in rows)
        first = [row for row in rows if row["first"]]
        # Legacy records came only from verified dispatch jobs.
        checked = [row for row in first if row.get("verification_expected", True)]
        totals = {key: sum(row[key] for row in rows) if all(row.get(key) is not None for row in rows) else None
                  for key in ("seconds", "input_tokens", "output_tokens", "cost_usd",
                              "cache_read_tokens", "thinking_tokens")}
        cost = totals["cost_usd"]
        summary = {
            "task_type": task, "model": model, "effort": effort, "attempts": len(rows),
            "retries": len(rows) - len(first), "verified": verified,
            "resumed": sum(bool(row.get("resumed")) for row in rows),
            "worker_failures": sum(not row["worker_ok"] for row in rows),
            "first_pass_rate": sum(row["verified"] for row in checked) / len(checked) if checked else None,
            "cost_per_verified_attempt_usd": cost / verified if verified and cost is not None else None,
            **totals,
            **cost_totals(rows),
        }
        if by_task:
            summary["jobs"] = len(first)
        result.append(summary)
    return result
