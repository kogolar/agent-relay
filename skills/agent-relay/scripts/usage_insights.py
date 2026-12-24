"""Fixed rules that find where Relay jobs lose money or time (ADR-0044).

Each rule reads local records and makes no model call. A rule stays silent when the sample is small,
because a wrong tip costs more than no tip. The rules give advice. They never change a route.
"""
from __future__ import annotations

from collections import defaultdict
from statistics import median
from typing import Any, Callable, Iterable

from usage_stats import STOPPED, Entry, entry_cost, entry_known_cost

MIN_JOBS = 5
MIN_COST = 1.0
# A cheaper model must pass the check at least as often, less this margin.
PASS_MARGIN = 0.05
CHEAPER_BY = 0.6
LOW_CACHE_SHARE = 0.5
LOW_CACHE_TOKENS = 1_000_000
# These jobs only read. They have no result that a command can check.
READ_ONLY_TASKS = {"review", "security_review", "security_long_context", "planner", "orchestration", "scan_triage",
                   "long_context"}


def _tip(key: str, level: str, title: str, detail: str, action: str, *, amount: float | None = None,
         jobs: Iterable[Entry] = ()) -> dict[str, Any]:
    return {"id": key, "level": level, "title": title, "detail": detail, "action": action,
            "amount_usd": amount, "job_ids": list(dict.fromkeys(entry.job["job_id"] for entry in jobs))}


def _money(value: float) -> str:
    return f"${value:,.2f}"


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def cheaper_model(entries: list[Entry]) -> list[dict[str, Any]]:
    """Compare only jobs of one task, complexity and risk that had one attempt and a check."""
    groups: dict[tuple[str, str, str], dict[str, list[Entry]]] = defaultdict(lambda: defaultdict(list))
    for entry in entries:
        if len(entry.attempts) == 1 and entry.attempts[0].checked and entry_cost(entry) is not None:
            key = (entry.task, entry.job.get("complexity") or "standard", entry.job.get("risk") or "standard")
            groups[key][entry.attempts[0].model].append(entry)
    tips = []
    for (task, _, _), models in groups.items():
        rows = [(median(entry_known_cost(entry) for entry in group),
                 sum(entry.attempts[0].verified for entry in group) / len(group), model, group)
                for model, group in models.items() if len(group) >= MIN_JOBS]
        for cost, rate, model, group in rows:
            last_used = max(entry.at for entry in group)
            # A model that the user stopped to use before the cheaper one arrived needs no advice.
            better = [row for row in rows if row[0] < cost * CHEAPER_BY and row[1] >= rate - PASS_MARGIN
                      and last_used > min(entry.at for entry in row[3])]
            if not better:
                continue
            low_cost, low_rate, low_model, low_group = min(better, key=lambda row: row[0])
            saved = (cost - low_cost) * len(group)
            if saved < MIN_COST:
                continue
            tips.append(_tip(
                f"cheaper_model:{task}:{model}", "save", f"Try {low_model} first for {task.replace('_', ' ')}",
                f"{low_model} passed the first check in {low_rate:.0%} of {len(low_group)} jobs at a median of "
                f"{_money(low_cost)}. {model} passed in {rate:.0%} of {len(group)} jobs at {_money(cost)}. "
                "The jobs were not the same, so treat this as a hint.",
                "Set the model in Settings, Task roles. Run a benchmark to be sure.", amount=saved, jobs=group))
    return tips


def stopped_jobs(entries: list[Entry]) -> list[dict[str, Any]]:
    lost = [entry for entry in entries if entry.job["status"] in STOPPED and entry_known_cost(entry) > 0]
    total = sum(map(entry_known_cost, lost))
    if total < MIN_COST:
        return []
    reasons: dict[str, float] = defaultdict(float)
    for entry in lost:
        reasons[str(entry.job.get("stop_reason") or entry.job["status"])] += entry_known_cost(entry)
    top = max(reasons, key=lambda name: reasons[name])
    advice = {
        "blocked": "Check which permission the worker needed, and allow it before the next job.",
        "verification_setup": "Run the check command yourself once before you start a job with it.",
        "timed_out": "Split the task, or remove the strict time limit.",
        "verification_failed": "Give the worker the exact failure and the files to change.",
    }
    return [_tip("stopped_jobs", "warn", f"{_money(total)} went to jobs without an accepted result",
                 f"The worker ran, but {_plural(len(lost), 'job')} stopped or got a rejection. The largest part, "
                 f"{_money(reasons[top])}, has the reason “{top.replace('_', ' ')}”.",
                 advice.get(top, "Open the jobs and read the stop reason."), amount=total, jobs=lost)]


def unchecked_spend(entries: list[Entry]) -> list[dict[str, Any]]:
    editing = [entry for entry in entries if entry.task not in READ_ONLY_TASKS and entry.job.get("restricted") is not True]
    total = sum(map(entry_known_cost, editing))
    unchecked = [entry for entry in editing if entry.attempts and not any(row.checked for row in entry.attempts)]
    amount = sum(map(entry_known_cost, unchecked))
    if len(unchecked) < MIN_JOBS or amount < MIN_COST or amount < total / 2:
        return []
    return [_tip("unchecked_spend", "warn", f"{amount / total:.0%} of the editing cost had no local check",
                 f"{_plural(len(unchecked), 'job')} for {_money(amount)} ended without a command that proves the result. "
                 "Relay cannot compare models without checks.",
                 "Use dispatch with --verify-json in place of run.", amount=amount, jobs=unchecked)]


def low_cache(entries: list[Entry]) -> list[dict[str, Any]]:
    models: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for entry in entries:
        for row in entry.attempts:
            models[row.model][0] += row.input
            models[row.model][1] += row.cached
    return [_tip(f"low_cache:{model}", "info", f"{model} reads little from the cache",
                 f"Only {cached / total:.0%} of {total / 1_000_000:.1f} million input tokens came from the cache. "
                 "Cached input costs much less.",
                 "Resume a warm session for a follow-up, and give the worker the exact files.")
            for model, (total, cached) in sorted(models.items())
            if total - cached >= LOW_CACHE_TOKENS and cached / total < LOW_CACHE_SHARE]


def waiting_reviews(entries: list[Entry]) -> list[dict[str, Any]]:
    waiting = [entry for entry in entries if entry.job["status"] == "awaiting_acceptance"]
    if len(waiting) < MIN_JOBS:
        return []
    amount = sum(map(entry_known_cost, waiting))
    return [_tip("waiting_reviews", "info", f"{_plural(len(waiting), 'job')} wait for your decision",
                 f"These results cost {_money(amount)}. Without your decision, Relay cannot measure which models "
                 "give results that you keep.",
                 "In VS Code, use Relay: Review Waiting Jobs to decide on several jobs together.",
                 amount=amount, jobs=waiting)]


def unknown_costs(entries: list[Entry]) -> list[dict[str, Any]]:
    rows = [(entry, row) for entry in entries for row in entry.attempts]
    unknown = [entry for entry, row in rows if row.cost is None]
    if len(unknown) < MIN_JOBS or len(unknown) < len(rows) / 10:
        return []
    return [_tip("unknown_costs", "info", f"{_plural(len(unknown), 'attempt')} have no known cost",
                 "The provider gave no cost, and Relay has no price or no token count. The totals leave them out.",
                 "Read the totals as a minimum.", jobs=unknown)]


RULES: tuple[Callable[[list[Entry]], list[dict[str, Any]]], ...] = (
    cheaper_model, stopped_jobs, unchecked_spend, low_cache, waiting_reviews, unknown_costs)
LEVELS = {"save": 0, "warn": 1, "info": 2}


def insights(entries: list[Entry]) -> list[dict[str, Any]]:
    tips = [tip for rule in RULES for tip in rule(entries)]
    return sorted(tips, key=lambda tip: (LEVELS[tip["level"]], -(tip["amount_usd"] or 0)))
