"""One usage report for the CLI, the dashboard and the VS Code extension (ADR-0044).

The report comes only from local job records. It holds counts, costs and times. It never holds prompts,
answers, file names or session IDs. An unknown cost stays unknown: every sum gives the count of
attempts that it could not price.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
import math
from pathlib import Path
from statistics import median
from typing import Any, NamedTuple

from attention import attention_by_job, parse_time
from chat_usage import ChatLog, chat_report
from costs import cache_savings, cost_estimate
from job_state import ACTIVE, SKIPPED
import orchestrator_settings
from quota_history import QUOTA_PROVIDERS, last_check, latest_quota, read_history

MAX_DAYS = 3650
# More bars than this are too thin to read, so a longer range uses one bar for each week.
MAX_DAILY_BARS = 92
TOP_JOBS = 12
TOP_WORKFLOWS = 8
ATTENTION_ROWS = 50
QUOTA_POINTS = 200
FORECAST_JOBS = 3
FILTERS = ("provider", "task", "project", "host")
STOPPED = {"failed", "timed_out", "interrupted", "cancelled", "rejected", "waiting_for_approval",
           "authentication_required", "quota_blocked", "budget_blocked"}
NO_HOST = "none"
SCOPE = "Relay jobs at API prices. With a subscription, this is not the amount that you pay."


class Attempt(NamedTuple):
    provider: str
    model: str
    effort: str
    first: bool
    cost: float | None
    estimated: bool
    input: int
    cached: int
    output: int
    thinking: int
    seconds: float
    checked: bool
    verified: bool
    saved: float


class Entry(NamedTuple):
    """One job with the values that the report groups by."""
    job: dict[str, Any]
    at: datetime
    task: str
    project: str
    host: str
    attempts: list[Attempt]


def _count(value: object) -> int:
    return value if type(value) is int and value > 0 else 0


def _amount(value: object) -> float | None:
    return float(value) if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None  # type: ignore[arg-type]


def _text(value: object, fallback: str = "unknown") -> str:
    return value if isinstance(value, str) and value else fallback


@lru_cache(maxsize=1024)
def project_root(folder: str) -> str:
    """The repository of a folder, so subfolders and Git worktrees count as one project."""
    path = Path(folder)
    for parent in (path, *path.parents):
        marker = parent / ".git"
        try:
            if marker.is_dir():
                return str(parent)
            if marker.is_file():
                target = marker.read_text(encoding="utf-8").strip().removeprefix("gitdir: ")
                main, separator, _ = target.partition("/.git/worktrees/")
                return main if separator else str(parent)
        except (OSError, UnicodeDecodeError):
            break
    return folder


def _attempt(row: dict[str, Any], first: bool) -> Attempt:
    reported = _amount(row.get("cost_usd"))
    cost = reported if reported is not None else _amount(cost_estimate(row)["estimated_cost_usd"])
    total = _count(row.get("input_tokens"))
    return Attempt(
        _text(row.get("provider")), _text(row.get("model")), _text(row.get("effort")), first, cost,
        reported is None and cost is not None, total, min(_count(row.get("cache_read_tokens")), total),
        _count(row.get("output_tokens")), _count(row.get("thinking_tokens")), _amount(row.get("seconds")) or 0,
        row.get("verification_expected") is True, row.get("verified") is True, cache_savings(row) or 0)


def _entries(jobs: list[dict[str, Any]]) -> tuple[list[Entry], int]:
    entries, excluded = [], 0
    for job in jobs:
        # The user turned measurements off for these jobs. A failure review has them off for another
        # reason: it must not change the score of a model. Its cost is real, so it stays here.
        if job.get("record_metrics") is False and job.get("timeout_source") != "diagnosis":
            excluded += 1
            continue
        at = parse_time(job["started_at"])
        if at is None:
            excluded += 1
            continue
        rows = job.get("attempts")
        # A restarted workflow copies the record of a reused step. Its attempts were paid only once.
        rows = rows if isinstance(rows, list) and not job.get("reused_from_job") else []
        folder = _text(job.get("origin_cwd"), "") or _text(job.get("cwd"), "")
        entries.append(Entry(
            job, at.astimezone(), _text(job.get("role"), "") or _text(job.get("task")),
            project_root(folder) if folder else "unknown", _text(job.get("host_provider"), NO_HOST),
            [_attempt(row, index == 0) for index, row in enumerate(rows) if isinstance(row, dict)]))
    return entries, excluded


def _filtered(entries: list[Entry], filters: dict[str, str]) -> list[Entry]:
    result = []
    for entry in entries:
        if any(filters.get(name) not in (None, getattr(entry, name)) for name in ("task", "project", "host")):
            continue
        provider = filters.get("provider")
        if provider:
            attempts = [row for row in entry.attempts if row.provider == provider]
            if not attempts and (entry.attempts or entry.job.get("provider") != provider):
                continue
            entry = entry._replace(attempts=attempts)
        result.append(entry)
    return result


def _percentile(values: list[float], part: float) -> float | None:
    return sorted(values)[math.ceil(part * len(values)) - 1] if values else None


def summarize(entries: list[Entry]) -> dict[str, Any]:
    attempts = [row for entry in entries for row in entry.attempts]
    known = [row.cost for row in attempts if row.cost is not None]
    checked = [entry for entry in entries if any(row.checked for row in entry.attempts)]
    first = [row for entry in checked for row in entry.attempts if row.first]
    decided = [entry for entry in entries if entry.job["status"] in ("completed", "rejected")]
    seconds = [sum(row.seconds for row in entry.attempts) for entry in entries if entry.attempts]
    costs = [entry_cost(entry) for entry in entries]
    priced = [cost for cost in costs if cost is not None]
    total, cached = sum(row.input for row in attempts), sum(row.cached for row in attempts)
    return {
        "jobs": len(entries), "attempts": len(attempts),
        "active": sum(entry.job["status"] in ACTIVE for entry in entries),
        "cost_usd": sum(known),
        "reported_cost_usd": sum(row.cost for row in attempts if row.cost is not None and not row.estimated),
        "estimated_cost_usd": sum(row.cost for row in attempts if row.cost is not None and row.estimated),
        "unknown_cost_attempts": len(attempts) - len(known),
        "input_tokens": total, "cache_read_tokens": cached, "fresh_input_tokens": total - cached,
        "output_tokens": sum(row.output for row in attempts), "thinking_tokens": sum(row.thinking for row in attempts),
        "cache_share": cached / total if total else None,
        "cache_savings_usd": sum(row.saved for row in attempts),
        "seconds": sum(seconds), "median_seconds": median(seconds) if seconds else None,
        "p90_seconds": _percentile(seconds, 0.9),
        "median_cost_usd": median(priced) if priced else None, "p90_cost_usd": _percentile(priced, 0.9),
        "checked": len(checked), "first_pass": sum(row.verified for row in first),
        "verified": sum(any(row.verified for row in entry.attempts) for entry in checked),
        "retried": sum(len(entry.attempts) > 1 for entry in entries),
        "decided": len(decided), "approved": sum(entry.job["status"] == "completed" for entry in decided),
        "stopped": sum(entry.job["status"] in STOPPED for entry in entries),
        "stopped_cost_usd": sum(entry_known_cost(entry) for entry in entries if entry.job["status"] in STOPPED),
        "unchecked_cost_usd": sum(row.cost for row in attempts if row.cost is not None and not row.checked),
    }


def entry_known_cost(entry: Entry) -> float:
    return sum(row.cost for row in entry.attempts if row.cost is not None)


def entry_cost(entry: Entry) -> float | None:
    """The cost of a job, or None when a part of it is not known."""
    if not entry.attempts or any(row.cost is None for row in entry.attempts):
        return None
    return entry_known_cost(entry)


def _split(entries: list[Entry], field: str) -> dict[str, list[Entry]]:
    groups: dict[str, list[Entry]] = defaultdict(list)
    for entry in entries:
        if field in ("task", "project", "host"):
            groups[getattr(entry, field)].append(entry)
            continue
        parts: dict[str, list[Attempt]] = defaultdict(list)
        for row in entry.attempts:
            parts[getattr(row, field)].append(row)
        for key, rows in parts.items():
            groups[key].append(entry._replace(attempts=rows))
    return groups


def _groups(entries: list[Entry], field: str) -> list[dict[str, Any]]:
    rows = [{"key": key, **summarize(group)} for key, group in _split(entries, field).items()]
    if field == "model":
        providers = {row.model: row.provider for entry in entries for row in entry.attempts}
        rows = [{**row, "provider": providers[row["key"]]} for row in rows]
    return sorted(rows, key=lambda row: (-row["cost_usd"], -row["jobs"], row["key"]))


def _series(entries: list[Entry], first: date, last: date) -> dict[str, Any]:
    weekly = (last - first).days + 1 > MAX_DAILY_BARS

    def start(day: date) -> date:
        return day - timedelta(days=day.weekday()) if weekly else day

    step = timedelta(days=7 if weekly else 1)
    points = {}
    day = start(first)
    while day <= last:
        points[day] = {"start": day.isoformat(), "jobs": 0, "stopped": 0, "cost_usd": 0.0, "unknown_cost_attempts": 0,
                       "fresh_input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "providers": {}}
        day += step
    for entry in entries:
        point = points[start(entry.at.date())]
        point["jobs"] += 1
        point["stopped"] += entry.job["status"] in STOPPED
        for row in entry.attempts:
            part = point["providers"].setdefault(row.provider, {"cost_usd": 0.0, "tokens": 0})
            part["cost_usd"] += row.cost or 0
            part["tokens"] += row.input + row.output
            point["cost_usd"] += row.cost or 0
            point["unknown_cost_attempts"] += row.cost is None
            point["fresh_input_tokens"] += row.input - row.cached
            point["cache_read_tokens"] += row.cached
            point["output_tokens"] += row.output
    return {"bucket": "week" if weekly else "day", "points": list(points.values())}


def _matrix(entries: list[Entry]) -> list[dict[str, Any]]:
    """Which model does which task."""
    cells: dict[tuple[str, str], list[Entry]] = defaultdict(list)
    for model, group in _split(entries, "model").items():
        for entry in group:
            cells[entry.task, model].append(entry)
    return [{"task": task, "model": model, "jobs": len(group), "cost_usd": sum(map(entry_known_cost, group)),
             "unknown_cost_attempts": sum(row.cost is None for entry in group for row in entry.attempts)}
            for (task, model), group in sorted(cells.items())]


def _hours(entries: list[Entry]) -> list[dict[str, int]]:
    counts: dict[tuple[int, int], int] = defaultdict(int)
    for entry in entries:
        counts[entry.at.weekday(), entry.at.hour] += 1
    return [{"weekday": day, "hour": hour, "jobs": jobs} for (day, hour), jobs in sorted(counts.items())]


def _outcomes(entries: list[Entry]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str | None], list[Entry]] = defaultdict(list)
    for entry in entries:
        reason = entry.job.get("stop_reason")
        groups[entry.job["status"], reason if isinstance(reason, str) else None].append(entry)
    rows = [{"status": status, "reason": reason, "jobs": len(group), "cost_usd": sum(map(entry_known_cost, group)),
             "unknown_cost_attempts": sum(row.cost is None for entry in group for row in entry.attempts),
             "seconds": sum(row.seconds for entry in group for row in entry.attempts)}
            for (status, reason), group in groups.items()]
    return sorted(rows, key=lambda row: (-row["jobs"], row["status"], row["reason"] or ""))


def _job_row(entry: Entry) -> dict[str, Any]:
    job = entry.job
    return {"job_id": job["job_id"], "task": entry.task, "step_id": job.get("step_id"),
            "model": job.get("model"), "provider": job.get("provider"), "project": entry.project,
            "status": job["status"], "started_at": job["started_at"], "cost_usd": entry_cost(entry),
            "tokens": sum(row.input + row.output for row in entry.attempts),
            "seconds": sum(row.seconds for row in entry.attempts), "attempts": len(entry.attempts)}


def _workflows(entries: list[Entry]) -> list[dict[str, Any]]:
    groups: dict[str, list[Entry]] = defaultdict(list)
    for entry in entries:
        if isinstance(entry.job.get("workflow_id"), str):
            groups[entry.job["workflow_id"]].append(entry)
    rows = []
    for key, group in groups.items():
        start = min(entry.at for entry in group)
        ends = [end for entry in group if (end := parse_time(entry.job.get("updated_at")))]
        rows.append({"workflow_id": key, "job_id": group[0].job["job_id"], "steps": len(group), "project": group[0].project,
                     "started_at": start.isoformat(), "cost_usd": sum(map(entry_known_cost, group)),
                     "worker_seconds": sum(row.seconds for entry in group for row in entry.attempts),
                     "elapsed_seconds": (max(ends) - start).total_seconds() if ends else None,
                     "active": sum(entry.job["status"] in ACTIVE for entry in group),
                     "stopped": sum(entry.job["status"] in STOPPED for entry in group),
                     "skipped": sum(entry.job["status"] == SKIPPED for entry in group)})
    return sorted(rows, key=lambda row: row["started_at"], reverse=True)[:TOP_WORKFLOWS]


def _attention(jobs: list[dict[str, Any]], entries: list[Entry], now: datetime) -> dict[str, Any]:
    # A step can wait for a job outside the selected range, so classify with all jobs.
    found = attention_by_job(jobs, now)
    by_id = {entry.job["job_id"]: entry for entry in entries}
    rows = sorted(({**_job_row(by_id[key]), **entry} for key, entry in found.items() if key in by_id),
                  key=lambda row: row["order"])
    counts: dict[str, int] = defaultdict(int)
    for row in rows:
        counts[row["kind"]] += 1
    return {"total": len(rows), "counts": dict(counts), "jobs": rows[:ATTENTION_ROWS]}


def quota_report(now: datetime | None = None, since: datetime | None = None) -> list[dict[str, Any]]:
    report = []
    for provider in QUOTA_PROVIDERS:
        latest = latest_quota(provider, now)
        if latest is None:
            continue
        readings = read_history(provider, since)
        step = max(1, math.ceil(len(readings) / QUOTA_POINTS))
        # Count back from the end, so the newest reading always stays.
        kept = readings[::-1][::step][::-1]
        report.append({**latest, "history": [
            {"at": reading["at"], "windows": {window["name"]: window["remaining_percent"] for window in reading["windows"]}}
            for reading in kept]})
    return report


def quota_checks() -> dict[str, Any]:
    """The schedule of the regular checks. The Settings tab shows the error of an invalid settings file."""
    try:
        minutes = orchestrator_settings.quota_check_minutes()
    except ValueError:
        minutes = None
    checked = last_check()
    return {"minutes": minutes, "checked_at": checked.isoformat() if checked else None}


def usage_report(jobs: list[dict[str, Any]], *, days: int | None = 30, filters: dict[str, str] | None = None,
                 now: datetime | None = None, chats: ChatLog | None = None) -> dict[str, Any]:
    from usage_insights import insights  # It uses the types of this module.

    filters = {name: value for name, value in (filters or {}).items() if value}
    if set(filters) - set(FILTERS):
        raise ValueError("Unknown usage filter.")
    if days is not None and (type(days) is not int or not 1 <= days <= MAX_DAYS):
        raise ValueError(f"Give a number of days from 1 to {MAX_DAYS}.")
    now = (now or datetime.now(timezone.utc)).astimezone()
    today = now.date()
    everything, excluded = _entries(jobs)
    first = today - timedelta(days=days - 1) if days else min((entry.at.date() for entry in everything), default=today)
    in_range = [entry for entry in everything if first <= entry.at.date() <= today]
    selected = _filtered(in_range, filters)
    previous = None
    if days:
        earlier = [entry for entry in everything if first - timedelta(days=days) <= entry.at.date() < first]
        previous = summarize(_filtered(earlier, filters)) if earlier else None
    series = _series(selected, first, today)
    # A chat has no task or host, and its log is not a project record, so these filters leave no chat to show.
    shown = chats if not set(filters) - {"provider"} else None
    return {
        "scope": SCOPE,
        "generated_at": now.isoformat(), "days": days, "from": first.isoformat(), "to": today.isoformat(),
        "filters": filters, "excluded_jobs": excluded,
        "options": {name: sorted({row.provider for entry in in_range for row in entry.attempts} if name == "provider"
                                 else {getattr(entry, name) for entry in in_range}) for name in FILTERS},
        "totals": summarize(selected), "previous": previous,
        "today": summarize(_filtered([entry for entry in everything if entry.at.date() == today], filters)),
        "series": series,
        "chats": chat_report(shown, [date.fromisoformat(point["start"]) for point in series["points"]], first, today,
                             filters.get("provider")) if shown else None,
        "groups": {field: _groups(selected, field) for field in ("provider", "model", "effort", "task", "project", "host")},
        "matrix": _matrix(selected), "hours": _hours(selected), "outcomes": _outcomes(selected),
        "top_jobs": [_job_row(entry) for entry in sorted(
            (entry for entry in selected if entry.attempts), key=entry_known_cost, reverse=True)[:TOP_JOBS]],
        "workflows": _workflows(selected),
        "attention": _attention(jobs, _filtered(everything, filters), now),
        "quota": quota_report(now, datetime.combine(first, datetime.min.time()).astimezone()),
        "quota_checks": quota_checks(),
        "insights": insights(selected),
    }


def job_totals(job: dict[str, Any]) -> dict[str, Any]:
    """The cost, tokens and time of one job over all its attempts. An unknown part makes the cost unknown."""
    rows = job.get("attempts")
    attempts = [_attempt(row, False) for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    costs = [row.cost for row in attempts]
    return {"cost_usd": None if not costs or None in costs else sum(cost for cost in costs if cost is not None),
            "tokens": sum(row.input + row.output for row in attempts), "seconds": sum(row.seconds for row in attempts)}


def compact_usage(report: dict[str, Any]) -> dict[str, Any]:
    """The parts that answer a question about cost, so the report does not fill the context of an agent."""
    fields = ("key", "jobs", "cost_usd", "unknown_cost_attempts", "cache_share", "checked", "first_pass")
    chats = report["chats"]
    return {**{key: report[key] for key in ("scope", "from", "to", "filters", "totals")},
            "today_cost_usd": report["today"]["cost_usd"],
            "chats_outside_relay": chats and {key: chats[key] for key in ("today", "totals", "models", "not_counted")},
            "models": [{key: row[key] for key in fields} for row in report["groups"]["model"]],
            "tasks": [{key: row[key] for key in fields} for row in report["groups"]["task"]],
            "attention": report["attention"]["counts"],
            "quota": [{key: value for key, value in row.items() if key != "history"} for row in report["quota"]],
            "insights": [{key: tip[key] for key in ("title", "detail", "action", "amount_usd")}
                         for tip in report["insights"]]}


def forecast(jobs: list[dict[str, Any]], task: str, plan: list[tuple[str, str, str]]) -> list[dict[str, Any]]:
    """What earlier jobs with the same model cost, so the user sees a price before the launch."""
    entries = _entries(jobs)[0]
    result = []
    for provider, model, effort in plan:
        matches = [entry._replace(attempts=rows) for entry in entries
                   if (rows := [row for row in entry.attempts if (row.model, row.effort) == (model, effort)])]
        same_task = [entry for entry in matches if entry.job.get("task") == task]
        basis, group = ("task", same_task) if len(same_task) >= FORECAST_JOBS else ("model", matches)
        row: dict[str, Any] = {"provider": provider, "model": model, "effort": effort, "basis": None, "jobs": len(group)}
        if len(group) >= FORECAST_JOBS:
            summary = summarize(group)
            row.update(basis=basis, **{key: summary[key] for key in (
                "median_cost_usd", "p90_cost_usd", "median_seconds", "p90_seconds")})
        result.append(row)
    return result
