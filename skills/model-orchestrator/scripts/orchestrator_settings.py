"""Validated, local defaults for dashboard and CLI commands."""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from provider_quota import HostReserve
from routing import MODEL_CATALOG, POLICIES, VALID_EFFORTS
from runtime_state import atomic_json, get_cache_dir


PROVIDERS = ("claude", "codex", "gemini")
ROUTED = ("route", "plan", "dispatch", "benchmark")
DISPATCH = ("plan", "dispatch")
HOST_COMMANDS = (*ROUTED, "run", "resume", "unblock", "handoff", "parallel", "review", "bg")
METRICS_COMMANDS = (*DISPATCH, "run", "resume", "unblock", "handoff", "parallel", "review")

DEFAULT_ROUTING_POLICY = "balanced"
DEFAULT_DISPATCH_ATTEMPTS = 1
DEFAULT_DISPATCH_TIMEOUT = 900
DEFAULT_PARALLEL_WORKERS = 2
DEFAULT_RECORD_METRICS = True

# Keep the form and command defaults on the same schema.
FIELDS = (
    ("--host-provider", "Host provider", "choice", PROVIDERS, HOST_COMMANDS),
    ("--allow-provider", "Allowed providers", "multiple", PROVIDERS, ROUTED),
    ("--routing-policy", "Routing policy", "choice", POLICIES, ("route", *DISPATCH)),
    ("--host-reserve-percent", "Host quota reserve (%)", "integer", (0, 100), HOST_COMMANDS),
    ("--model", "Pinned dispatch model", "choice", tuple(sorted(MODEL_CATALOG)), DISPATCH),
    ("--effort", "Pinned model effort", "choice", VALID_EFFORTS, DISPATCH),
    ("--max-attempts", "Dispatch attempts", "integer", (1, 3), DISPATCH),
    ("--timeout", "Dispatch attempt timeout (seconds)", "integer", (1, None), DISPATCH),
    ("--max-job-seconds", "Total dispatch time (seconds)", "integer", (1, None), DISPATCH),
    ("--max-input-tokens", "Input token limit", "integer", (1, None), DISPATCH),
    ("--max-output-tokens", "Output token limit", "integer", (1, None), DISPATCH),
    ("--max-job-cost-usd", "Job cost limit (USD)", "decimal", (), DISPATCH),
    ("--max-workers", "Parallel workers", "integer", (1, None), ("parallel",)),
    ("--record-metrics", "Record usage metrics", "choice", ("on", "off"), METRICS_COMMANDS),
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
    if "--effort" in values and "--model" not in values:
        raise ValueError("Select a pinned model before you set its effort.")
    return values


def load() -> dict[str, Any]:
    path = get_cache_dir() / "settings.json"
    try:
        return validate(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError) as exc:
        raise ValueError("Local settings are invalid. Save new settings in the dashboard or use --ignore-settings.") from exc


def save(values: dict[str, Any]) -> None:
    atomic_json(get_cache_dir() / "settings.json", validate(values))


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
        "--timeout": str(DEFAULT_DISPATCH_TIMEOUT),
        "--max-job-seconds": "No limit",
        "--max-input-tokens": "No limit",
        "--max-output-tokens": "No limit",
        "--max-job-cost-usd": "No limit",
        "--max-workers": str(DEFAULT_PARALLEL_WORKERS),
        "--record-metrics": "On" if DEFAULT_RECORD_METRICS else "Off",
    }
    fields = [{"name": name, "label": label, "kind": kind, "options": options,
               "default_label": default_labels[name]}
              for name, label, kind, options, _ in FIELDS]
    try:
        values = load()
        error = None
    except ValueError as exc:
        values = {}
        error = str(exc)
    return {"fields": fields, "values": values, "error": error, "cache": str(get_cache_dir()),
            "host_environment": host if host in PROVIDERS else None}


def defaults_for(command: str) -> dict[str, Any]:
    if command not in COMMANDS:
        return {}
    saved = load()
    defaults = {name: saved[name] for name, _, _, _, commands in FIELDS
                if command in commands and name in saved}
    host = os.environ.get("AGY_ORCHESTRATOR_HOST_PROVIDER")
    if host and command in HOST_COMMANDS:
        defaults.pop("--host-provider", None)
    return defaults


def with_defaults(explicit: dict[str, Any], defaults: dict[str, Any]) -> dict[str, Any]:
    merged = {**defaults, **explicit}
    if "--model" in explicit and "--effort" not in explicit:
        merged.pop("--effort", None)
    if ("--host-provider" not in merged and "--host-reserve-percent" not in explicit
            and not os.environ.get("AGY_ORCHESTRATOR_HOST_PROVIDER")):
        merged.pop("--host-reserve-percent", None)
    return merged


def parse_args(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace:
    command = argv[0] if argv else ""
    if "--ignore-settings" in argv or "-h" in argv or "--help" in argv:
        return parser.parse_args(argv)
    defaults = defaults_for(command)
    if not defaults:
        return parser.parse_args(argv)
    subcommands = next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction))
    selected = subcommands.choices[command]
    options = {flag: action for action in selected._actions for flag in action.option_strings}
    managed = defaults.keys() | ({"--model", "--effort"} if "--model" in defaults else set())
    if "--host-reserve-percent" in defaults:
        managed |= {"--host-provider"}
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
    resolved = with_defaults(explicit, defaults)
    for name in managed - explicit.keys():
        value = resolved.get(name, original[name])
        if name == "--record-metrics" and name in resolved:
            value = value == "on"
        setattr(parsed, options[name].dest, value)
    return parsed
