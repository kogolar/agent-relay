"""Say which jobs need a decision from the user, most urgent first (ADR-0045).

The runner classifies jobs once. The dashboard and the VS Code extension show the result, so they
cannot disagree. This module only reads records. It never changes a job.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from job_state import ACTIVE, AWAITING_STEP_APPROVAL

APPROVE_STEP, REVIEW, RECOVER = "approve_step", "review", "recover"
ORDER = {APPROVE_STEP: 0, RECOVER: 1, REVIEW: 2}
# The user or the runner already closed these jobs. A skipped step only shows the failure of another step.
SETTLED = {"completed", "rejected", "cancelled", "skipped"}
# After this time the user has most probably moved on, so an old failure is not an open decision.
RECOVER_DAYS = 3


def parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _continued(jobs: list[dict[str, Any]]) -> set[str]:
    """Jobs that a recovery, a retry or a workflow restart already continued."""
    return {parent for job in jobs for parent in (job.get("parent_job"), job.get("parent_job_id"))
            if isinstance(parent, str) and job.get("timeout_source") != "diagnosis"}


def _dependents(jobs: list[dict[str, Any]]) -> dict[tuple[str, str], list[str]]:
    direct: dict[tuple[str, str], list[str]] = defaultdict(list)
    for job in jobs:
        workflow, step, needs = job.get("workflow_id"), job.get("step_id"), job.get("depends_on")
        if isinstance(workflow, str) and isinstance(step, str) and isinstance(needs, list):
            for source in needs:
                if isinstance(source, str):
                    direct[workflow, source].append(step)
    return direct


def _waiting_steps(job: dict[str, Any], direct: dict[tuple[str, str], list[str]]) -> list[str]:
    """All later steps of the workflow that wait for this step."""
    workflow, step = job.get("workflow_id"), job.get("step_id")
    if not isinstance(workflow, str) or not isinstance(step, str):
        return []
    found: list[str] = []
    queue = [step]
    while queue:
        for name in direct.get((workflow, queue.pop(0)), []):
            if name not in found and name != step:
                found.append(name)
                queue.append(name)
    return found


def _kind(job: dict[str, Any], now: datetime, continued: set[str]) -> str | None:
    status = job["status"]
    if status == AWAITING_STEP_APPROVAL:
        return APPROVE_STEP
    if status == "awaiting_acceptance":
        return REVIEW
    # A failed diagnosis needs no action of its own. The job that asked for it shows the problem.
    if status in ACTIVE or status in SETTLED or job["job_id"] in continued or job.get("timeout_source") == "diagnosis":
        return None
    changed = parse_time(job.get("updated_at")) or parse_time(job["started_at"])
    return RECOVER if changed and now - changed <= timedelta(days=RECOVER_DAYS) else None


def attention_by_job(jobs: list[dict[str, Any]], now: datetime | None = None) -> dict[str, dict[str, Any]]:
    """The open decision of each job. `order` starts at 0 with the most urgent one."""
    now = now or datetime.now(timezone.utc)
    continued, direct = _continued(jobs), _dependents(jobs)
    result = {}
    for job in jobs:
        kind = _kind(job, now, continued)
        if kind is None:
            continue
        entry: dict[str, Any] = {"kind": kind, "since": job.get("updated_at") or job["started_at"]}
        waiting = _waiting_steps(job, direct) if kind != REVIEW else []
        if waiting:
            entry["waiting_steps"] = waiting
        approval = job.get("approval")
        if kind == APPROVE_STEP and isinstance(approval, dict):
            requested, minutes = parse_time(approval.get("requested_at")), approval.get("timeout_minutes")
            if requested and type(minutes) is int:
                # The runner decides when the wait ends. This is the time that it plans to end it.
                entry["expires_at"] = (requested + timedelta(minutes=minutes)).isoformat()
        result[job["job_id"]] = entry
    for order, entry in enumerate(sorted(result.values(), key=_urgency)):
        entry["order"] = order
    return result


def _urgency(entry: dict[str, Any]) -> tuple[int, float]:
    """The step that expires first, then the newest job, because the user still knows its context."""
    expires, since = parse_time(entry.get("expires_at")), parse_time(entry["since"])
    if expires:
        return ORDER[entry["kind"]], expires.timestamp()
    return ORDER[entry["kind"]], -since.timestamp() if since else 0
