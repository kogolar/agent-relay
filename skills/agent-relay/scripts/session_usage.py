"""The part of a session's usage that belongs to one run (ADR-0048).

The CLIs count from the start of a session, so a resumed run reports the earlier runs again. Claude does this
only for the cost. Codex and Gemini do it for the token counts.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from costs import cost_estimate, price
from runtime_state import session_settings

RUN = "run"
ATTEMPT_COUNTS = ("input_tokens", "cache_read_tokens", "output_tokens", "thinking_tokens")


def _number(value: object) -> bool:
    return type(value) in (int, float) and value >= 0  # type: ignore[operator]


def _share(total: dict[str, Any], before: dict[str, Any]) -> dict[str, Any]:
    """Subtract the earlier runs. A lower total means that the CLI started a new count."""
    known = {key: value for key, value in total.items() if _number(value)}
    if any(value < before.get(key, 0) for key, value in known.items()):
        return total
    return {**total, **{key: value - before.get(key, 0) for key, value in known.items()}}


def saved_totals(provider: str, session: str | None) -> dict[str, Any] | None:
    try:
        totals = session_settings(provider, session).get("usage_totals")
    except (OSError, ValueError):
        # The worker already ran, so a bad file must not lose its result. The cost of the run is then not known.
        return None
    return {key: value for key, value in totals.items() if _number(value)} if isinstance(totals, dict) else None


def run_usage(provider: str, usage: dict[str, int] | None, cost: float | None, before: dict[str, Any] | None,
              ) -> tuple[dict[str, int] | None, float | None, dict[str, Any] | None]:
    """Return the usage and the cost of this run, and the session totals to save for the next run."""
    if provider == "claude":
        if cost is None:
            return usage, None, before
        return usage, _share({"cost_usd": cost}, before or {})["cost_usd"], {"cost_usd": cost}
    if usage is None:
        return None, cost, before
    return _share(usage, before or {}), cost, usage


def _corrected(attempt: dict[str, Any], before: dict[str, Any] | None) -> dict[str, Any]:
    if before is None:
        # The records of the earlier runs are gone, so the cost of this run is not known.
        return {**attempt, "cost_usd": None, "estimated_cost_usd": None, "estimate_rates": None}
    if attempt["provider"] == "claude":
        return {**attempt, **_share({"cost_usd": attempt.get("cost_usd")}, before)}
    result = {**attempt, **_share({key: attempt.get(key) for key in ATTEMPT_COUNTS}, before)}
    estimate = cost_estimate(attempt)
    if estimate["estimated_cost_usd"] is not None:
        result.update(price(result, estimate["estimate_rates"]))
    return result


def with_run_usage(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Correct the resumed runs that an older runner saved with session totals. The files do not change."""
    sessions: dict[tuple[str, str], dict[str, Any]] = {}
    corrected = {}
    for job in sorted(jobs, key=lambda row: row["started_at"]):
        rows = job.get("attempts")
        # A restarted workflow copies the record of a reused step, so its runs are not new runs.
        if not isinstance(rows, list) or job.get("reused_from_job"):
            continue
        result = []
        for index, row in enumerate(rows):
            if not isinstance(row, dict) or not isinstance(row.get("provider"), str):
                result.append(row)
                continue
            # The record names only the last session. A retry without resume started another one.
            last = not any(isinstance(later, dict) and later.get("resumed") is not True for later in rows[index + 1:])
            session = job.get("session_id") if last else None
            key = (row["provider"], session if isinstance(session, str) and session else f"{job['job_id']}/{index}")
            if row.get("resumed") is True and row.get("usage_scope") != RUN:
                row = _corrected(row, sessions.get(key))
            spent = sessions.setdefault(key, defaultdict(int))
            for name in ("cost_usd", *ATTEMPT_COUNTS):
                if _number(row.get(name)):
                    spent[name] += row[name]
            result.append(row)
        corrected[job["job_id"]] = result
    return [{**job, "attempts": corrected[job["job_id"]]} if job["job_id"] in corrected else job for job in jobs]
