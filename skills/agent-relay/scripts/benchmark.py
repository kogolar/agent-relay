"""Run a fixed set of verified tasks in separate detached worktrees."""
from __future__ import annotations

import argparse
from itertools import product
import json
from pathlib import Path
import subprocess
from typing import Any, Callable
from uuid import uuid4

from job_state import load_job
import orchestrator_settings
from performance import benchmark_path, performance
from routing import MODEL_CATALOG, validate_effort
from runtime_state import atomic_json
from verification import verification_command
from workflow import read_manifest, with_context


def cases(filename: str) -> list[tuple[str, str]]:
    suite = read_manifest(filename)
    if not isinstance(suite, list) or not suite:
        raise ValueError("Supply a nonempty JSON list of benchmark cases.")
    pairs = []
    for case in suite:
        if not isinstance(case, dict) or set(case) - {"prompt", "verify", "context"}:
            raise ValueError("A benchmark case needs prompt, verify and optional context.")
        prompt = case.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip() or "\0" in prompt:
            raise ValueError("Invalid benchmark prompt.")
        verify = verification_command(json.dumps(case.get("verify")))
        pairs.append((with_context(prompt.strip(), case.get("context")), json.dumps(verify)))
    if len(set(pairs)) != len(pairs):
        raise ValueError("Duplicate benchmark cases.")
    return pairs


def compare(args: argparse.Namespace, cwd: Path, parser: argparse.ArgumentParser,
            dispatch: Callable[[argparse.Namespace], tuple[int, dict[str, Any]]]) -> int:
    suite = cases(args.suite)
    models = list(dict.fromkeys(m.strip() for m in args.models.split(",")))
    if not all(e.strip() for e in args.efforts.split(",")):
        raise ValueError("Choose at least one valid benchmark effort.")
    efforts = list(dict.fromkeys(validate_effort(e) for e in args.efforts.split(",")))
    if any(model not in MODEL_CATALOG for model in models):
        raise ValueError("Choose catalog models for the benchmark.")
    head = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=cwd,
                          capture_output=True, text=True, timeout=10)
    if head.returncode:
        raise ValueError("Run benchmarks in a Git repository with a commit.")
    commit = head.stdout.strip()
    variants = []
    for model, effort in product(models, efforts):
        argv = ["dispatch", "--task-type", args.task_type, "--model", model, "--effort", effort,
                "--complexity", args.complexity, "--risk", args.risk, "--worktree", "bench",
                "--cwd", str(cwd), "--timeout", str(args.timeout), "--no-record-metrics", "--dry-run",
                "--prompt=" + suite[0][0], "--verify-json", suite[0][1]]
        if args.author_provider:
            argv.extend(["--author-provider", args.author_provider])
        for provider in args.allow_provider:
            argv.extend(["--allow-provider", provider])
        trial = parser.parse_args(argv)
        trial.timeout_source = args.timeout_source
        trial.record_job_text = orchestrator_settings.saved_record_job_text()
        trial.host_reserve = args.host_reserve
        trial.benchmark_commit = commit
        dispatch(trial)  # Validate the full matrix before launching any worker.
        variants.append(trial)
    report = {"task_type": args.task_type, "complexity": args.complexity, "risk": args.risk,
              "commit": commit, "cases": len(suite), "models": models, "efforts": efforts,
              "runs": len(suite) * len(variants)}
    if not args.execute:
        print(json.dumps({**report, "dry_run": True}, indent=2))
        return 0
    key = uuid4().hex
    path = benchmark_path(key)
    jobs = []
    report.update(benchmark_id=key, status="running", trials=[])
    atomic_json(path, report)
    try:
        for index, (prompt, verify) in enumerate(suite):
            for trial in variants:
                trial.prompt, trial.verify_json, trial.dry_run = prompt, verify, False
                _, result = dispatch(trial)
                job = load_job(result["job_id"])
                jobs.append(job)
                report["trials"].append({"case": index + 1, "job_id": job["job_id"],
                                         "model": trial.model, "effort": trial.effort,
                                         "verified": result["verified"], "cwd": job["cwd"]})
                if result["stop_reason"] not in (None, "verification_failed"):
                    report["stop_reason"] = result["stop_reason"]
                    return 1
                atomic_json(path, report)
        report["status"] = "complete"
        return 0
    finally:
        if report["status"] != "complete":
            report["status"] = "incomplete"
        report["summary"] = performance(jobs)
        atomic_json(path, report)
        print(json.dumps(report, indent=2))
