"""Local performance summaries and matched, opt-in routing evidence."""
from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path
import re
import sys
from statistics import median
from typing import Any

from costs import cost_totals
from job_state import ACTIVE, SKIPPED, load_job
from runtime_state import get_cache_dir
from session_usage import with_run_usage


def recent_jobs(*, skipped_records: list[str] | None = None) -> list[dict[str, Any]]:
    jobs = []
    skipped = []
    directory = get_cache_dir() / "jobs"
    if directory.is_symlink():
        skipped.append("jobs/")
    paths = [] if directory.is_symlink() else sorted(directory.glob("*.json"))
    for path in paths:
        try:
            if not path.is_file() or path.is_symlink():
                raise ValueError("Invalid job record.")
            jobs.append(load_job(path.stem))
        except (OSError, ValueError):
            # Report only the escaped file name, never record contents or exception text.
            skipped.append(json.dumps(path.name)[1:-1])
    if skipped_records is not None:
        skipped_records.extend(skipped)
    elif skipped:
        print("Warning: Skipped unreadable or invalid job records: " + ", ".join(skipped), file=sys.stderr)
    return sorted(with_run_usage(jobs), key=lambda row: row["started_at"], reverse=True)


def performance(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Attribute end-to-end costs to the initial selection, including later rescue attempts.
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for job in jobs:
        if job["status"] in ACTIVE or job["status"] == SKIPPED or not job.get("attempts"):
            continue
        first = job["attempts"][0]
        groups[(job["task"], job.get("complexity", "standard"), job.get("risk", "standard"),
                first["model"], first["effort"])].append(job)
    summaries = []
    for key, group in sorted(groups.items()):
        attempts = [a for job in group for a in job["attempts"]]
        times = sorted(sum(a["seconds"] for a in job["attempts"]) for job in group)
        checked = [j for j in group if j["attempts"][0].get("verification_expected")]
        decisions = [j for j in group if j["status"] in ("completed", "rejected")]
        accepted = sum(j["status"] == "completed" for j in decisions)
        success = sum(bool(j.get("verified")) for j in checked)
        totals = {field: sum(a[field] for a in attempts) if all(a.get(field) is not None for a in attempts)
                  else None for field in ("cost_usd", "input_tokens", "output_tokens")}
        cost = totals["cost_usd"]
        summaries.append({
            **dict(zip(("task_type", "complexity", "risk", "model", "effort"), key)),
            "jobs": len(group), "verified": success, "decisions": len(decisions),
            "first_pass_rate": sum(j["attempts"][0]["verified"] for j in checked) / len(checked) if checked else None,
            "acceptance_rate": accepted / len(decisions) if decisions else None,
            "rejection_rate": (len(decisions) - accepted) / len(decisions) if decisions else None,
            "retry_rate": sum(len(j["attempts"]) > 1 for j in group) / len(group),
            "median_seconds": median(times), "p95_seconds": times[math.ceil(0.95 * len(times)) - 1],
            "cost_per_accepted_job_usd": cost / accepted if cost is not None and accepted and
            all(j["status"] != "awaiting_acceptance" for j in group) else None,
            "cost_per_verified_job_usd": cost / success if cost is not None and success else None,
            "mean_tokens": (totals["input_tokens"] + totals["output_tokens"]) / len(group)
            if totals["input_tokens"] is not None and totals["output_tokens"] is not None else None,
            **totals,
            **cost_totals(attempts),
        })
    return summaries


def benchmark_path(key: str) -> Path:
    if not re.fullmatch("[a-f0-9]{32}", key):
        raise ValueError("Invalid benchmark ID.")
    return get_cache_dir() / "benchmarks" / (key + ".json")


def evidence(key: str | None, task: str, complexity: str, risk: str) -> dict[tuple[str, str], float]:
    if not key:
        return {}
    data = json.loads(benchmark_path(key).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("status") != "complete" or data.get("benchmark_id") != key:
        raise ValueError("Benchmark is incomplete or invalid.")
    if (data.get("task_type"), data.get("complexity"), data.get("risk")) != (task, complexity, risk):
        raise ValueError("Benchmark does not match the requested task, complexity and risk.")
    count = data.get("cases")
    rows = data.get("summary")
    if type(count) is not int or count < 1 or not isinstance(rows, list) or not rows:
        raise ValueError("Invalid benchmark summary.")
    scores: dict[tuple[str, str], float] = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("jobs") != count:
            raise ValueError("Benchmark has unmatched cases.")
        rate = row.get("first_pass_rate")
        if (type(rate) not in (int, float) or not 0 <= rate <= 1 or
                not all(isinstance(row.get(field), str) for field in ("model", "effort"))):
            raise ValueError("Invalid benchmark score.")
        if count >= 5:
            scores[row["model"], row["effort"]] = rate
    return scores


def rank(candidates: list[dict[str, Any]], policy: str, scores: dict[tuple[str, str], float]) -> str:
    def price(item: dict[str, Any]) -> float:
        inp, out = item["input_per_1m"], item["output_per_1m"]
        return inp + out if inp is not None and out is not None else math.inf

    if policy == "economy":
        candidates.sort(key=price)
    if policy != "quality":
        candidates.sort(key=lambda c: c["shares_host_quota"])
    # Reorder only matched candidates. No evidence must not penalize a new model.
    adjusted = False
    for shared in (False, True) if policy != "quality" else (None,):
        slots = [i for i, c in enumerate(candidates) if c["available"] and
                 (shared is None or c["shares_host_quota"] == shared) and (c["model"], c["effort"]) in scores]
        if len(slots) < 2:
            continue
        group = [candidates[i] for i in slots]
        for c in group:
            c["benchmark_pass_rate"] = scores[c["model"], c["effort"]]
        group.sort(key=lambda c: c["benchmark_pass_rate"], reverse=True)
        for i, candidate in zip(slots, group):
            candidates[i] = candidate
        adjusted = True
    explanation = {
        "economy": "Prefer other providers, then lower estimated input plus output price.",
        "balanced": "Prefer other providers, then task preference order.",
        "quality": "Prefer the task's high tier and provider order within quota limits.",
    }[policy]
    if adjusted:
        explanation += " Ranked comparable candidates by first-pass verification."
    return explanation
