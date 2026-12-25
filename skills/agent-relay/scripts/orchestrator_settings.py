"""Validated, local defaults for dashboard and CLI commands."""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from provider_quota import HostReserve
from routing import (
    DEFAULT_EFFORT, DEFAULT_MODEL_BY_PROVIDER, DEFAULT_REVIEW_EFFORT,
    DEFAULT_REVIEW_MODEL_BY_PROVIDER, MODEL_CATALOG, POLICIES, TASK_ROUTES, VALID_EFFORTS, capabilities,
)
from runtime_state import atomic_json, get_cache_dir


PROVIDERS = ("claude", "codex", "gemini")
ROUTED = ("route", "plan", "dispatch", "benchmark")
DISPATCH = ("plan", "dispatch")
DIRECT_WORKERS = ("run", "bg", "review")
WORKER_MODEL_FIELDS = {provider: (f"--{provider}-model", f"--{provider}-effort") for provider in PROVIDERS}
ROLE_COMMANDS = ("route", *DISPATCH)
ROLE_MODEL_FIELDS = {task: (f"--{task}-model", f"--{task}-effort") for task in TASK_ROUTES}
ROLE_FLAGS = ("--preferred-model", "--preferred-effort")
MODEL_PAIRS = (("--model", "--effort"), *WORKER_MODEL_FIELDS.values(), *ROLE_MODEL_FIELDS.values())
HOST_COMMANDS = (*ROUTED, "run", "resume", "unblock", "handoff", "parallel", "review", "bg")
METRICS_COMMANDS = (*DISPATCH, "run", "resume", "unblock", "handoff", "parallel", "review")

DEFAULT_ROUTING_POLICY = "balanced"
DEFAULT_DISPATCH_ATTEMPTS = 1
DEFAULT_DISPATCH_TIMEOUT = 7200
DEFAULT_PARALLEL_WORKERS = 2
DEFAULT_RECORD_METRICS = True
DEFAULT_RECORD_JOB_TEXT = True
DEFAULT_FAILURE_OUTPUT = True
DEFAULT_COUNT_CHATS = True
DEFAULT_QUOTA_CHECK_MINUTES = 3
MAX_QUOTA_CHECK_MINUTES = 24 * 60
CHOICE_FLAGS = ("--record-metrics", "--record-job-text", "--failure-output", "--diagnose-failures")
# ADR-0038: the review runs after the second failed attempt, and its provider must be independent.
REVIEW_ATTEMPTS = 3
REVIEW_PROVIDERS = 2

QUOTA_CHECK_FIELD = "--quota-check-minutes"
COUNT_CHATS_FIELD = "--count-chats"

# Keep the form and command defaults on the same schema.
FIELDS = (
    ("--host-provider", "Host provider", "choice", PROVIDERS, HOST_COMMANDS),
    ("--allow-provider", "Allowed providers", "multiple", PROVIDERS, ROUTED),
    ("--routing-policy", "Routing policy", "choice", POLICIES, ("route", *DISPATCH)),
    ("--host-reserve-percent", "Host quota reserve (%)", "integer", (0, 100), HOST_COMMANDS),
    ("--model", "Pinned dispatch model", "choice", tuple(sorted(MODEL_CATALOG)), DISPATCH),
    ("--effort", "Pinned model effort", "choice", VALID_EFFORTS, DISPATCH),
    *(field for provider, (model, effort) in WORKER_MODEL_FIELDS.items() for field in (
        (model, f"{provider.capitalize()} model", "choice",
         tuple(sorted(model_id for model_id, info in MODEL_CATALOG.items() if info["provider"] == provider)), ()),
        (effort, f"{provider.capitalize()} reasoning effort", "choice", VALID_EFFORTS, ()),
    )),
    *(field for model, effort in ROLE_MODEL_FIELDS.values() for field in (
        (model, "Model", "choice", tuple(sorted(MODEL_CATALOG)), ()),
        (effort, "Reasoning effort", "choice", VALID_EFFORTS, ()),
    )),
    ("--max-attempts", "Dispatch attempts", "integer", (1, 3), DISPATCH),
    ("--failure-output", "Send check output to retries", "choice", ("on", "off"), DISPATCH),
    ("--diagnose-failures", "Review repeated failures", "choice", ("on", "off"), DISPATCH),
    ("--timeout", "Dispatch attempt timeout (seconds)", "integer", (1, None), DISPATCH),
    ("--max-job-seconds", "Total dispatch time (seconds)", "integer", (1, None), DISPATCH),
    ("--max-input-tokens", "Input token limit", "integer", (1, None), DISPATCH),
    ("--max-output-tokens", "Output token limit", "integer", (1, None), DISPATCH),
    ("--max-job-cost-usd", "Job cost limit (USD)", "decimal", (), DISPATCH),
    ("--max-workers", "Parallel workers", "integer", (1, None), ("parallel",)),
    ("--record-metrics", "Record usage metrics", "choice", ("on", "off"), METRICS_COMMANDS),
    ("--record-job-text", "Save prompts and answers", "choice", ("on", "off"), METRICS_COMMANDS),
    # Parallel resolves this itself, because a jobs file sits between the flag and the saved setting.
    ("--strict-gates", "Require checks between steps", "choice", ("on", "off"), ()),
    # The dashboard and the extension use this for their timers. No job command reads it.
    (QUOTA_CHECK_FIELD, "Quota check interval (minutes)", "integer", (0, MAX_QUOTA_CHECK_MINUTES), ()),
    # Only the usage report reads this.
    (COUNT_CHATS_FIELD, "Count chats outside Relay", "choice", ("on", "off"), ()),
)
COMMANDS = frozenset(command for *_, commands in FIELDS for command in commands)


def validate(values: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(values, dict) or values.keys() - {field[0] for field in FIELDS}:
        raise ValueError("Settings contain an unknown field.")
    for name, label, kind, options, _ in FIELDS:
        if name not in values:
            continue
        value = values[name]
        if kind == "choice":
            valid = isinstance(value, str) and value in options
        elif kind == "multiple":
            valid = (isinstance(value, list) and 0 < len(value) <= len(options)
                     and all(isinstance(item, str) and item in options for item in value)
                     and len(set(value)) == len(value))
        elif kind == "integer":
            minimum, maximum = options
            valid = type(value) is int and value >= minimum and (maximum is None or value <= maximum)
        else:
            valid = type(value) in (float, int) and 0 < value <= sys.float_info.max
        if not valid:
            raise ValueError(f"Check the value for {label}.")
    for model_key, effort_key in MODEL_PAIRS:
        if effort_key not in values:
            continue
        model, effort = values.get(model_key), values[effort_key]
        if model is None:
            raise ValueError("Select a model before you set its effort.")
        if effort not in capabilities(model, {})["supported_efforts"]:
            raise ValueError(f"{model} does not support {effort}.")
    return values


_warned_unknown: set[str] = set()


def known_fields(values: object) -> object:
    """A newer runner can save fields that this runner does not know. Ignore them, so this runner keeps working."""
    if not isinstance(values, dict):
        return values
    unknown = sorted(values.keys() - {field[0] for field in FIELDS})
    new = [name for name in unknown if name not in _warned_unknown]
    if new:
        _warned_unknown.update(new)
        print(f"Warning: Local settings have fields that this runner does not know: {', '.join(new)}. "
              "The runner ignores them. A newer runner can have saved them.", file=sys.stderr)
    return {name: value for name, value in values.items() if name not in unknown}


def load() -> dict[str, Any]:
    path = get_cache_dir() / "settings.json"
    try:
        return validate(known_fields(json.loads(path.read_text(encoding="utf-8"))))
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError) as exc:
        raise ValueError("Local settings are invalid. Save new settings in the dashboard or use --ignore-settings.") from exc


def save(values: dict[str, Any]) -> None:
    atomic_json(get_cache_dir() / "settings.json", validate(values))


def model_options() -> dict[str, dict[str, str | list[str]]]:
    return {model: {"provider": info["provider"], "efforts": capabilities(model, {})["supported_efforts"]}
            for model, info in sorted(MODEL_CATALOG.items())}


def view() -> dict[str, Any]:
    host = os.environ.get("AGY_ORCHESTRATOR_HOST_PROVIDER", "").strip().lower()
    default_labels = {
        "--host-provider": f"{host} from the environment" if host in PROVIDERS else "No host provider",
        "--allow-provider": "Route can use any provider. Plan, Dispatch and Benchmark require a selection.",
        "--routing-policy": DEFAULT_ROUTING_POLICY.capitalize(),
        "--host-reserve-percent": f"{HostReserve().percent}% with a host provider",
        "--model": "Automatic routing",
        "--effort": "Set by routing",
        "--max-attempts": str(DEFAULT_DISPATCH_ATTEMPTS),
        "--failure-output": "On" if DEFAULT_FAILURE_OUTPUT else "Off",
        "--diagnose-failures": "Off",
        "--timeout": f"{DEFAULT_DISPATCH_TIMEOUT} ({DEFAULT_DISPATCH_TIMEOUT // 3600} hours)",
        "--max-job-seconds": "No limit",
        "--max-input-tokens": "No limit",
        "--max-output-tokens": "No limit",
        "--max-job-cost-usd": "No limit",
        "--max-workers": str(DEFAULT_PARALLEL_WORKERS),
        "--record-metrics": "On" if DEFAULT_RECORD_METRICS else "Off",
        "--record-job-text": "On" if DEFAULT_RECORD_JOB_TEXT else "Off",
        "--strict-gates": "Off",
        QUOTA_CHECK_FIELD: str(DEFAULT_QUOTA_CHECK_MINUTES),
        COUNT_CHATS_FIELD: "On" if DEFAULT_COUNT_CHATS else "Off",
    }
    descriptions = {
        "--host-provider": "The provider of the agent that you use yourself. Relay protects its quota. Balanced routing prefers other providers for workers. To choose a worker, use Allowed providers, Task roles or Pinned dispatch model. The terminal environment can override this setting.",
        "--allow-provider": "The providers the router can use. A model must belong to an allowed provider, even if you set it as a task preference.",
        "--routing-policy": "Balanced follows the task’s normal model order. Economy gives priority to lower estimated cost. Quality favors higher-tier models.",
        "--host-reserve-percent": "The percentage of each reported quota window to keep available for the host. A shared worker cannot start if the remaining quota is at or below this reserve.",
        "--model": "Use this model for one Plan or Dispatch attempt. A pin takes precedence over task preferences and turns off automatic fallback for that command.",
        "--effort": "Set the reasoning level for the pinned model. Leave this empty to use the task’s routing effort.",
        "--max-attempts": "The maximum number of attempts for one dispatch. Increase this to allow a retry after a failed verification. One attempt can still use an eligible fallback if the preferred model is unavailable.",
        "--failure-output": "Send a redacted part of the failed check output to the next attempt. Redaction cannot find every secret, so select off if your check prints private data. This also applies to Parallel, unless the jobs file sets failure_output.",
        "--diagnose-failures": f"After two failed attempts, ask a different provider for the cause before the last attempt. This adds one paid run. It applies only to jobs with {REVIEW_ATTEMPTS} attempts, {REVIEW_PROVIDERS} allowed providers and no pinned model. A jobs file sets it for Parallel.",
        "--timeout": "The time limit in seconds for each worker attempt and each check. A long plan can need more time. Use Total dispatch time to limit all attempts together.",
        "--max-job-seconds": "The total time budget in seconds for dispatch, including worker attempts and verification.",
        "--max-input-tokens": "The cumulative input token limit for a dispatch. The runner checks reported usage before it starts a retry.",
        "--max-output-tokens": "The cumulative output token limit for a dispatch. The runner checks reported usage before it starts a retry.",
        "--max-job-cost-usd": "The total cost limit in US dollars. The runner checks reported cost before retries. It can also pass the remaining budget to Claude.",
        "--max-workers": "The maximum number of workers that a Parallel command can run at the same time.",
        "--record-metrics": "Save local usage and performance records for foreground workers, such as token counts, duration, and cost.",
        "--record-job-text": "Save each job's prompt and final answer in a local file, so the dashboard can show them. The job record itself never contains them.",
        "--strict-gates": "Parallel only. Stop a workflow before it starts when a step changes files, later steps "
                          "depend on it, and it has no verify. Read-only steps are never stopped. A jobs file or "
                          "the --strict-gates flag takes precedence.",
        QUOTA_CHECK_FIELD: "How often the dashboard and VS Code read the quota of each provider while they are open. "
                           "Set 0 to check only when you select Check quota now. A check costs no tokens.",
        COUNT_CHATS_FIELD: "Show your other Claude Code and Codex chats in the usage report. Relay reads the times, models, "
                           "token counts, session IDs and folders from their local logs. It does not save prompts or answers.",
    }
    for provider, (model, effort) in WORKER_MODEL_FIELDS.items():
        descriptions[model] = "Use this model when a new direct worker command for this provider leaves the model empty."
        descriptions[effort] = "Use this reasoning level with the saved worker model. An explicit command choice takes precedence."
        default_labels[model] = DEFAULT_MODEL_BY_PROVIDER[provider]
        default_labels[effort] = DEFAULT_EFFORT.capitalize()
    roles = []
    for task, (model, effort) in ROLE_MODEL_FIELDS.items():
        default_labels[model] = TASK_ROUTES[task]["chain"][0]
        default_labels[effort] = TASK_ROUTES[task]["effort"].capitalize()
        descriptions[model] = "Try this model first in Route, Plan, and Dispatch. The router uses eligible fallbacks if this model is unavailable."
        descriptions[effort] = "Adjust how much reasoning the preferred model uses. Leave this empty to use the task’s routing effort."
        roles.append({"task": task, "model": model, "effort": effort,
                      "description": TASK_ROUTES[task]["description"]})
    review_defaults = {provider: {"model": model, "effort": DEFAULT_REVIEW_EFFORT}
                       for provider, model in DEFAULT_REVIEW_MODEL_BY_PROVIDER.items()}
    fields = [{"name": name, "label": label, "kind": kind, "options": options,
               "default_label": default_labels[name], "description": descriptions[name]}
              for name, label, kind, options, _ in FIELDS]
    try:
        values = load()
        error = None
    except ValueError as exc:
        values = {}
        error = str(exc)
    return {"fields": fields, "values": values, "error": error, "cache": str(get_cache_dir()),
            "host_environment": host if host in PROVIDERS else None, "models": model_options(),
            "review_defaults": review_defaults, "roles": roles}


def saved_record_job_text() -> bool:
    """For jobs that a command starts without the settings parser, such as benchmark trials."""
    return load().get("--record-job-text", "on" if DEFAULT_RECORD_JOB_TEXT else "off") == "on"


def saved_failure_output() -> bool:
    """For parallel, because a jobs file sits between the saved setting and the default."""
    return load().get("--failure-output", "on" if DEFAULT_FAILURE_OUTPUT else "off") == "on"


def saved_strict_gates() -> bool | None:
    value = load().get("--strict-gates")
    return None if value is None else value == "on"


def quota_check_minutes() -> int:
    return load().get(QUOTA_CHECK_FIELD, DEFAULT_QUOTA_CHECK_MINUTES)


def count_chats() -> bool:
    return load().get(COUNT_CHATS_FIELD, "on" if DEFAULT_COUNT_CHATS else "off") == "on"


def save_quota_check_minutes(minutes: object) -> None:
    """Change only this setting, for the selector next to the quota."""
    save({**load(), QUOTA_CHECK_FIELD: minutes})


def defaults_for(command: str) -> dict[str, Any]:
    if command not in COMMANDS:
        return {}
    saved = load()
    defaults = {name: saved[name] for name, _, _, _, commands in FIELDS
                if command in commands and name in saved}
    if command in DIRECT_WORKERS:
        defaults.update({key: saved[key] for pair in WORKER_MODEL_FIELDS.values() for key in pair if key in saved})
    if command in ROLE_COMMANDS:
        defaults.update({key: saved[key] for pair in ROLE_MODEL_FIELDS.values() for key in pair if key in saved})
    host = os.environ.get("AGY_ORCHESTRATOR_HOST_PROVIDER")
    if host and command in HOST_COMMANDS:
        defaults.pop("--host-provider", None)
    return defaults


def with_defaults(command: str, explicit: dict[str, Any], defaults: dict[str, Any]) -> dict[str, Any]:
    defaults = defaults.copy()
    if command in DIRECT_WORKERS:
        provider = explicit.get("--provider") or {"bg": "claude", "review": "codex"}.get(command)
        if isinstance(provider, str) and provider in WORKER_MODEL_FIELDS and not (
            explicit.get("--resume") or explicit.get("--continue")
        ):
            for flag, key in zip(("--model", "--effort"), WORKER_MODEL_FIELDS[provider]):
                if key in defaults:
                    defaults[flag] = defaults[key]
        for pair in WORKER_MODEL_FIELDS.values():
            for key in pair:
                defaults.pop(key, None)
    if command in ROLE_COMMANDS:
        task = explicit.get("--task-type")
        if isinstance(task, str) and task in ROLE_MODEL_FIELDS and not (
            explicit.get("--model") or defaults.get("--model")
        ):
            for flag, key in zip(ROLE_FLAGS, ROLE_MODEL_FIELDS[task]):
                if key in defaults:
                    defaults[flag] = defaults[key]
        for pair in ROLE_MODEL_FIELDS.values():
            for key in pair:
                defaults.pop(key, None)
    merged = {**defaults, **explicit}
    if ROLE_FLAGS[0] in explicit and ROLE_FLAGS[1] not in explicit:
        merged.pop(ROLE_FLAGS[1], None)
    if "--model" in explicit and "--effort" not in explicit:
        merged.pop("--effort", None)
    if ("--host-provider" not in merged and "--host-reserve-percent" not in explicit
            and not os.environ.get("AGY_ORCHESTRATOR_HOST_PROVIDER")):
        merged.pop("--host-reserve-percent", None)
    return merged


def review_possible(args: argparse.Namespace) -> bool:
    return (args.max_attempts >= REVIEW_ATTEMPTS and len(set(args.allow_provider or [])) >= REVIEW_PROVIDERS
            and not args.model and not args.skip_check)


def parse_args(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace:
    command = argv[0] if argv else ""
    if "-h" in argv or "--help" in argv:
        return parser.parse_args(argv)
    defaults = {} if "--ignore-settings" in argv else defaults_for(command)
    subcommands = next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction))
    if command not in subcommands.choices:
        return parser.parse_args(argv)
    selected = subcommands.choices[command]
    options = {flag: action for action in selected._actions for flag in action.option_strings}
    has_model_default = "--model" in defaults or any(pair[0] in defaults for pair in WORKER_MODEL_FIELDS.values())
    managed = defaults.keys() | ({"--model", "--effort"} if has_model_default else set())
    if command in ROLE_COMMANDS and any(pair[0] in defaults for pair in ROLE_MODEL_FIELDS.values()):
        managed |= set(ROLE_FLAGS)
        if "--model" in options:
            managed |= {"--model", "--effort"}
    if "--host-reserve-percent" in defaults:
        managed |= {"--host-provider"}
    if "--timeout" in options:
        managed |= {"--timeout"}
    if not managed:
        return parser.parse_args(argv)
    managed = {name for name in managed if name in options}
    original = {name: options[name].default for name in managed}
    # Suppressed defaults distinguish omitted options from explicit flags.
    # In particular, argparse would append explicit providers to a list default.
    for name in managed:
        options[name].default = argparse.SUPPRESS
        if name in defaults:
            options[name].required = False
    parsed = parser.parse_args(argv)
    explicit = {name: getattr(parsed, options[name].dest) for name in managed
                if hasattr(parsed, options[name].dest)}
    for flag in ("--provider", "--resume", "--continue"):
        if command in DIRECT_WORKERS and flag in options:
            explicit[flag] = getattr(parsed, options[flag].dest)
    if command in ROLE_COMMANDS:
        explicit["--task-type"] = parsed.task_type
    if "--timeout" in managed:
        parsed.timeout_source = ("cli" if "--timeout" in explicit else
                                 "saved_setting" if "--timeout" in defaults else "default")
    resolved = with_defaults(command, explicit, defaults)
    for name in managed - explicit.keys():
        value = resolved.get(name, original[name])
        if name in CHOICE_FLAGS and name in resolved:
            value = value == "on"
        setattr(parsed, options[name].dest, value)
    if "--diagnose-failures" in managed - explicit.keys() and not review_possible(parsed):
        # The saved setting is for all jobs, so it must not stop a job that cannot have a review.
        parsed.diagnose_failures = False
    return parsed
