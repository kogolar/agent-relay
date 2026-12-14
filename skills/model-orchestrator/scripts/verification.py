"""Verification and opt-in per-attempt measurements."""
from __future__ import annotations

from collections import defaultdict
import json
from typing import Any
from uuid import uuid4

from runtime_state import atomic_json, get_cache_dir


def verification_command(raw: str) -> list[str]:
    argv = json.loads(raw)
    if not isinstance(argv, list) or not argv or not all(
        isinstance(arg, str) and arg.strip() and "\0" not in arg for arg in argv
    ):
        raise ValueError("--verify-json requires a non-empty JSON array of command arguments.")
    return argv


def attempt_record(worker: dict[str, Any], check: dict[str, Any] | None) -> dict[str, Any]:
    usage = worker.get("usage") or {}
    return {
        "provider": worker["provider"], "model": worker["model"], "effort": worker["effort"],
        "worker_ok": worker["ok"], "check_exit": check["returncode"] if check else None,
        "verified": bool(check and check["ok"]),
        "seconds": worker["duration_sec"] + (check["duration_sec"] if check else 0),
        "input_tokens": usage.get("total_input_tokens", usage.get("input_tokens")),
        "output_tokens": usage.get("output_tokens"), "cost_usd": worker.get("total_cost_usd"),
    }


def save_metrics(task: str, attempts: list[dict[str, Any]]) -> None:
    atomic_json(get_cache_dir() / "metrics" / f"{uuid4().hex}.json",
                {"task": task, "attempts": attempts})


def metrics_report() -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for path in (get_cache_dir() / "metrics").glob("*.json"):
        run = json.loads(path.read_text(encoding="utf-8"))
        for index, row in enumerate(run["attempts"]):
            groups[run["task"], row["model"], row["effort"]].append({**row, "first": index == 0})
    result = []
    for (task, model, effort), rows in sorted(groups.items()):
        verified = sum(row["verified"] for row in rows)
        first = [row for row in rows if row["first"]]
        totals = {key: sum(row[key] for row in rows) if all(row[key] is not None for row in rows) else None
                  for key in ("seconds", "input_tokens", "output_tokens", "cost_usd")}
        cost = totals["cost_usd"]
        result.append({
            "task_type": task, "model": model, "effort": effort, "attempts": len(rows),
            "retries": len(rows) - len(first), "verified": verified,
            "first_pass_rate": sum(row["verified"] for row in first) / len(first) if first else None,
            "cost_per_verified_attempt_usd": cost / verified if verified and cost is not None else None,
            **totals,
        })
    return result
