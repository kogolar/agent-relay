"""Explicit worker context, dependency ordering and baseline comparisons."""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from graphlib import TopologicalSorter
from decimal import Decimal
import math
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Callable, Literal

from verification import check_failure

# Shared by the static context and the upstream results of one prompt.
CONTEXT_LIMIT = 16000


def read_manifest(filename: str) -> object:
    path = Path(filename).expanduser().resolve()
    if not path.is_file() or path.suffix.lower() != ".json" or path.stat().st_size > 1_048_576:
        raise ValueError("Supply a local JSON manifest up to 1 MiB.")
    return json.loads(path.read_text(encoding="utf-8"))


def _check_context_size(size: int) -> None:
    if size > CONTEXT_LIMIT:
        raise ValueError(f"Context exceeds {CONTEXT_LIMIT} characters.")


def render_context(manifest: object) -> str:
    if manifest is None:
        return ""
    fields = ("objective", "files", "symbols", "decisions", "constraints", "previous_attempts", "acceptance")
    if not isinstance(manifest, dict) or not manifest or set(manifest) - set(fields):
        raise ValueError("Invalid context fields. Use " + ", ".join(fields))
    parts = []
    for field in fields:
        if field not in manifest:
            continue
        value = manifest[field]
        if field == "objective":
            value = [value]
        if not isinstance(value, list) or not value or any(
                not isinstance(text, str) or not text.strip() or "\0" in text for text in value):
            raise ValueError(f"Invalid context field: {field}")
        values = list(dict.fromkeys(text.strip() for text in value))
        parts.append(field + ": " + json.dumps(values, ensure_ascii=False))
    block = "\n".join(parts)
    _check_context_size(len(block))
    return block


def compose_prompt(prompt: str, context_block: str, upstream_block: str = "", facts_block: str = "") -> str:
    _check_context_size(len(context_block) + len(upstream_block) + len(facts_block))
    if context_block:
        prompt += "\n\nTask context\n" + context_block
    # The runner's facts come before the reports, so the reports read against them.
    if facts_block:
        prompt += "\n\n" + facts_block
    if upstream_block:
        prompt += "\n\n" + upstream_block
    return prompt


def with_context(prompt: str, manifest: object) -> str:
    return compose_prompt(prompt, render_context(manifest))


def dependencies(specs: list[dict[str, Any]]) -> dict[str, list[str]]:
    graph: dict[str, list[str]] = {}
    for idx, spec in enumerate(specs):
        key = spec.get("id", f"job-{idx + 1}")
        deps = spec.get("depends_on", [])
        if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,79}", key) or key in graph:
            raise ValueError("Use unique job IDs with letters, digits, dots, underscores or hyphens.")
        if not isinstance(deps, list) or not all(isinstance(dep, str) for dep in deps):
            raise ValueError("depends_on must be a list of job IDs.")
        graph[key] = list(dict.fromkeys(deps))
    for key, deps in graph.items():
        if set(deps) - graph.keys():
            raise ValueError(f"Unknown prerequisite for {key}.")
    TopologicalSorter(graph).prepare()
    return graph


def result_sources(specs: list[dict[str, Any]], graph: dict[str, list[str]]) -> dict[str, list[str]]:
    sources: dict[str, list[str]] = {}
    for key, spec in zip(graph, specs):
        listed = spec.get("results_from", [])
        if not isinstance(listed, list) or not all(isinstance(source, str) for source in listed):
            raise ValueError(f"results_from of {key} must be a list of job IDs.")
        if key in listed or set(listed) - set(graph[key]):
            raise ValueError(f"Each results_from ID of {key} must be another job in its depends_on.")
        sources[key] = list(dict.fromkeys(listed))
    return sources


def base_sources(specs: list[dict[str, Any]], graph: dict[str, list[str]]) -> dict[str, str]:
    sources: dict[str, str] = {}
    for key, spec in zip(graph, specs):
        if "base_from" not in spec:
            continue
        source = spec["base_from"]
        if not isinstance(source, str):
            raise ValueError(f"base_from of {key} must be a job ID.")
        if source not in graph[key]:
            raise ValueError(f"base_from of {key} must be a job in its depends_on.")
        sources[key] = source
    return sources


def repository_key(cwd: Path) -> Path | None:
    result = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=cwd,
                            capture_output=True, timeout=10, env={**os.environ, "LC_ALL": "C"})
    if result.returncode:
        if result.stderr.startswith(b"fatal: not a git repository"):
            return None
        detail = result.stderr.decode(errors="replace").strip()
        raise RuntimeError(f"Cannot find the Git repository for {cwd}. {detail}")
    return (cwd / os.fsdecode(result.stdout.removesuffix(b"\n"))).resolve()


def producers(sources: dict[str, list[str]]) -> set[str]:
    return {source for listed in sources.values() for source in listed}


GateSource = Literal["flag", "jobs_file", "settings", "default"]


def has_worktree_label(value: object) -> bool:
    return value is True or (isinstance(value, str) and bool(value.strip()))


def ungated_steps(graph: dict[str, list[str]], editing: set[str], verified: set[str]) -> list[dict[str, Any]]:
    """Editing steps that later steps depend on, but that have no check."""
    found = []
    for key in graph:
        if key not in editing or key in verified:
            continue
        dependents = [other for other, deps in graph.items() if key in deps]
        if dependents:
            found.append({"id": key, "dependents": dependents})
    return found


def gate_mode(flag: bool | None, jobs_file: bool | None, saved: bool | None) -> tuple[bool, GateSource]:
    for value, source in ((flag, "flag"), (jobs_file, "jobs_file"), (saved, "settings")):
        if value is not None:
            return value, source
    return False, "default"


def base_chain(bases: dict[str, str], key: str) -> list[str]:
    """The earlier steps of key along base_from, root first."""
    chain = []
    while key in bases:
        key = bases[key]
        chain.append(key)
    return chain[::-1]


def paid_runs(step: dict[str, Any]) -> list[dict[str, Any]]:
    """The attempts of a step, plus its failure reviewer, which is not an attempt. Works for a record or a row."""
    review = (step.get("diagnosis") or {}).get("usage")
    return (step.get("attempts") or [{}]) + ([review] if review else [])


def workflow_charge(attempts: list[dict[str, Any]], reservation: float | Decimal) -> Decimal:
    """Use reported cost first, then an estimate. Unknown usage consumes the reservation."""
    known = Decimal(0)
    unknown = False
    for attempt in attempts:
        value = attempt.get("cost_usd")
        if value is None:
            value = attempt.get("estimated_cost_usd")
        if type(value) not in (int, float) or not 0 <= value <= sys.float_info.max or not math.isfinite(value):
            unknown = True
        else:
            known += Decimal(str(value))
    return max(known, Decimal(str(reservation))) if unknown else known


class WorkflowBudget:
    """The scheduler alone owns reservations and settles them when a step ends."""

    def __init__(self, limit: float) -> None:
        self.limit = Decimal(str(limit))
        self.charged = Decimal(0)
        self.reserved: dict[str, Decimal] = {}

    def reserve(self, key: str, amount: float) -> bool:
        requested = Decimal(str(amount))
        if self.charged + sum(self.reserved.values()) + requested > self.limit:
            return False
        self.reserved[key] = requested
        return True

    def settle(self, key: str, result: dict[str, Any]) -> None:
        if key in self.reserved:
            reservation = self.reserved.pop(key)
            if result.get("returncode") is not None:
                self.charged += workflow_charge(paid_runs(result), reservation)


def schedule(plans: list[dict[str, Any]], graph: dict[str, list[str]], workers: int,
             run: Callable[[dict[str, Any], dict[str, dict]], dict[str, Any]],
             on_skip: Callable[[dict[str, Any], str, list[str]], dict[str, Any]],
             sources: dict[str, list[str]], budget: WorkflowBudget | None = None,
             reused: dict[str, dict[str, Any]] | None = None,
             reuse: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    tasks = dict(zip(graph, plans))
    order = TopologicalSorter(graph)
    order.prepare()
    done: dict[str, dict[str, Any]] = {}
    active: dict[Future, str] = {}
    ready: list[str] = []

    def finish(key: str, result: dict[str, Any]) -> None:
        if budget is not None:
            budget.settle(key, result)
        done[key] = {**result, "id": key, "depends_on": graph[key]}
        order.done(key)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        while order.is_active():
            ready.extend(order.get_ready())
            while ready and len(active) < workers:
                key = ready.pop(0)
                base = tasks[key].get("base_from")
                failed = [dep for dep in graph[key] if not done[dep]["ok"]]
                unavailable = [src for src in sources[key] if done[src].get("result_status") != "valid"]
                # The waiting step's own cancel request takes precedence over its prerequisite state.
                job = tasks[key].get("job")
                if job is not None and job.stop_reason() == "cancelled":
                    finish(key, on_skip(tasks[key], "cancelled", []))
                elif reused is not None and key in reused and reuse is not None and not failed:
                    finish(key, reuse(tasks[key], reused[key]))
                elif any(done[dep].get("stop_reason") in ("cancelled", "prerequisite_cancelled") for dep in failed):
                    finish(key, on_skip(tasks[key], "prerequisite_cancelled", failed))
                elif base and (base in failed or not done[base].get("verified")
                               or not done[base].get("snapshot_commit")):
                    rejected = done[base].get("stop_reason") == "snapshot_rejected"
                    finish(key, on_skip(tasks[key], "snapshot_rejected" if rejected else "base_unverified", [base]))
                elif unavailable:
                    status = done[unavailable[0]].get("result_status")
                    reason = "result_invalid" if status == "invalid" else "result_missing"
                    finish(key, on_skip(tasks[key], reason, unavailable))
                elif failed:
                    finish(key, on_skip(tasks[key], "prerequisite_failed", failed))
                elif budget is not None and not budget.reserve(key, tasks[key]["max_budget_usd"]):
                    # Wait for active steps to settle before deciding that a reservation cannot fit.
                    if active:
                        ready.insert(0, key)
                        break
                    finish(key, on_skip(tasks[key], "workflow_budget_reached", []))
                else:
                    if base:
                        tasks[key]["input_commit"] = done[base]["snapshot_commit"]
                    # The plans own the private sinks. Only public entries go into done.
                    results = {}
                    for src in sources[key]:
                        sink = tasks[src].get("result_sink", {})
                        if "result" not in sink:
                            raise RuntimeError(f"Step {src} has a valid result status without a result.")
                        results[src] = sink["result"]
                    active[pool.submit(run, tasks[key], results)] = key
            if active:
                for future in wait(active, return_when=FIRST_COMPLETED).done:
                    finish(active.pop(future), future.result())
    return list(done.values())


class BaselineStopped(RuntimeError):
    """The verifier could not establish a baseline."""


def check_summary(check: dict[str, Any]) -> dict[str, Any]:
    reason, fingerprint, _ = check_failure(check)
    text = check["stderr"] + "\n" + check["stdout"]
    tests = set(re.findall(r"(?m)^(?:FAIL|ERROR|FAILED):?\s+([A-Za-z0-9_.:/-]{1,180})", text))
    return {"exit_code": check["returncode"], "failure": reason, "fingerprint": fingerprint,
            "failed_tests": sorted(tests)[:100], "seconds": check["duration_sec"]}


def compare_checks(before: dict[str, Any], check: dict[str, Any]) -> dict[str, Any]:
    after = check_summary(check)
    original, current = set(before["failed_tests"]), set(after["failed_tests"])
    return {"added": sorted(current - original), "resolved": sorted(original - current),
            "remaining": sorted(original & current), "exit_code": after["exit_code"],
            "diagnostic_changed": before["fingerprint"] != after["fingerprint"]}
