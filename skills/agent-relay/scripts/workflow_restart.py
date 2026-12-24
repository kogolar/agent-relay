"""Private workflow manifests and preflight checks for explicit restarts."""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
import subprocess
from typing import Any
from uuid import uuid4

from job_state import job_path, read_job_record
from runtime_state import atomic_json, get_cache_dir, workflow_ref
from workflow import repository_key

SUCCESS = {"awaiting_acceptance", "completed"}
FAILURE = {"failed", "cancelled", "skipped", "interrupted", "rejected", "timed_out",
           "waiting_for_approval", "authentication_required", "quota_blocked", "budget_blocked"}


def manifest_path(workflow_id: str) -> Path:
    if not isinstance(workflow_id, str) or not re.fullmatch(r"[a-f0-9]{32}", workflow_id):
        raise ValueError("Invalid workflow ID.")
    return get_cache_dir() / "workflows" / (workflow_id + ".json")


def specification_digest(plans: list[dict[str, Any]], graph: dict, sources: dict, gates: dict,
                         args: Any, workflow_budget_usd: float | None) -> str:
    # Only the digest reaches disk; plans can contain prompts, context and command arguments.
    normalized = []
    for plan in plans:
        fields = {k: v for k, v in plan.items() if k not in ("queue", "base_commit", "input_commit", "host_reserve")}
        fields.update(cwd=str(plan["cwd"]), host_reserve=asdict(plan["host_reserve"]))
        normalized.append(fields)
    payload = [normalized, graph, sources, gates, workflow_budget_usd, args.allow_nested,
               args.record_job_text, args.record_metrics, args.max_workers]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def write_manifest(workflow_id: str, digest: str, bases: dict[Path, str], jobs: dict[str, str],
                   *, complete: bool) -> None:
    path = manifest_path(workflow_id)
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Invalid workflow manifest path.")
    atomic_json(path, {"version": 1, "workflow_id": workflow_id,
                "digest": digest, "bases": {str(repo): commit for repo, commit in bases.items()},
                "jobs": jobs, "complete": complete})


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise ValueError("A required workflow commit is unavailable. Run the workflow again.")
    return result.stdout.strip()


def require_commit(repo: Path, commit: object) -> str:
    if not isinstance(commit, str) or not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", commit):
        raise ValueError("Invalid workflow commit. Run the workflow again.")
    if _git(repo, "cat-file", "-t", commit) != "commit":
        raise ValueError("Invalid workflow commit. Run the workflow again.")
    return commit


def restart_preflight(workflow_id: str, digest: str, plans: list[dict[str, Any]], graph: dict,
                      sources: dict, current_bases: dict[Path, str]) -> tuple[dict[Path, str], dict[str, dict], dict[str, str]]:
    path = manifest_path(workflow_id)
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        raise ValueError("No restart manifest for this workflow. Run the workflow again.")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(manifest, dict) or manifest.get("version") != 1 or manifest.get("workflow_id") != workflow_id
            or manifest.get("complete") is not True):
        raise ValueError("The source workflow is active, incomplete or has an invalid manifest.")
    if manifest.get("digest") != digest:
        raise ValueError("Workflow specification differs from the original run. Run the workflow again.")
    if any(not p["worktree"] or p["resume"] or repository_key(p["cwd"]) is None for p in plans):
        raise ValueError("Restart requires Git worktrees and no explicit session continuation.")
    saved_bases, jobs = manifest.get("bases"), manifest.get("jobs")
    if (not isinstance(saved_bases, dict) or set(saved_bases) != {str(p) for p in current_bases}
            or not isinstance(jobs, dict) or set(jobs) != set(graph)
            or not all(isinstance(j, str) and re.fullmatch(r"[a-f0-9]{32}", j) for j in jobs.values())
            or len(set(jobs.values())) != len(jobs)):
        raise ValueError("Invalid workflow manifest mapping.")
    bases = {repo: require_commit(repo, saved_bases[str(repo)]) for repo in current_bases}
    reused = {}
    for plan in plans:
        key = plan["step"]
        repo = repository_key(plan["cwd"])
        job_id = jobs[key]
        record_path = job_path(job_id)
        if record_path.parent.is_symlink() or record_path.is_symlink() or not record_path.is_file():
            raise ValueError(f"Missing or invalid job record for step {key}.")
        row = read_job_record(record_path, job_id)
        if (row.get("workflow_id") != workflow_id or row.get("step_id") != key
                or row.get("depends_on") != graph[key] or row.get("results_from") != sources[key]
                or row.get("origin_cwd") != str(plan["cwd"]) or row.get("base_commit") != bases[repo]
                or row["status"] not in SUCCESS | FAILURE):
            raise ValueError(f"Invalid or active source record for step {key}.")
        if row["status"] in SUCCESS:
            if (row.get("verified") is not True or row.get("verification_expected") is not True
                    or row.get("stop_reason") is not None or not row.get("snapshot_commit") or not plan["verify"]):
                raise ValueError(f"Step {key} has no verified snapshot. Run the workflow again.")
            if "path_guard" in plan:
                guard = row.get("path_guard")
                if not isinstance(guard, dict) or guard.get("status") != "passed":
                    raise ValueError(f"Step {key} has no passing path guard.")
            if not all(isinstance(row.get(field), str) and row[field] for field in ("provider", "model", "effort", "cwd")):
                raise ValueError(f"Invalid verified source record for step {key}.")
            snapshot = require_commit(repo, row["snapshot_commit"])
            input_commit = require_commit(repo, row.get("input_commit"))
            if _git(repo, "rev-list", "--parents", "-n", "1", snapshot).split() != [snapshot, input_commit]:
                raise ValueError(f"Invalid snapshot ancestry for step {key}.")
            attempts = row.get("attempts")
            if row.get("reused_from_job"):
                check_exit = row.get("reused_check_exit")
            else:
                last = attempts[-1] if isinstance(attempts, list) and attempts and isinstance(attempts[-1], dict) else {}
                check_exit = last.get("check_exit") if last.get("worker_ok") is True and last.get("verified") is True else None
            if type(check_exit) is not int or check_exit != 0:
                raise ValueError(f"Step {key} has no passing check record.")
            reused[key] = {**row, "reused_check_exit": check_exit}
    for plan in plans:
        key = plan["step"]
        if key in reused:
            if any(dep not in reused for dep in graph[key]):
                raise ValueError(f"Cannot reuse step {key} after a prerequisite needs another run.")
            base = plan["base_from"]
            expected = reused[base]["snapshot_commit"] if base else bases[repository_key(plan["cwd"])]
            if reused[key]["input_commit"] != expected:
                raise ValueError(f"Invalid input commit for reused step {key}.")
        elif any(src in reused for src in sources[key]):
            raise ValueError(f"Step {key} needs a private upstream result that is no longer available. Run the workflow again.")
    return bases, reused, jobs


def pin_restart(workflow_id: str, bases: dict[Path, str], plans: list[dict[str, Any]], reused: dict[str, dict]) -> None:
    for repo, commit in bases.items():
        _git(repo, "update-ref", workflow_ref(workflow_id, uuid4().hex), commit)
    for plan in plans:
        if plan["step"] in reused:
            repo = repository_key(plan["cwd"])
            _git(repo, "update-ref", workflow_ref(workflow_id, uuid4().hex), reused[plan["step"]]["snapshot_commit"])
