"""Routing preferences and supported reasoning levels."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

VALID_EFFORTS = ("medium", "high", "xhigh", "max")
DEFAULT_EFFORT = "medium"
# Routing data lives in models.json next to this file (issue #1): edit it when models change.
_DATA: dict[str, Any] = json.loads(Path(__file__).with_name("models.json").read_text(encoding="utf-8"))
MODEL_CATALOG: dict[str, dict[str, Any]] = _DATA["models"]
DEFAULT_MODEL_BY_PROVIDER: dict[str, str] = _DATA["default_model_by_provider"]
DEFAULT_REVIEW_MODEL_BY_PROVIDER: dict[str, str] = _DATA["default_review_model_by_provider"]
DEFAULT_REVIEW_EFFORT = "high"
TASK_ROUTES: dict[str, dict[str, Any]] = _DATA["task_routes"]
# Conservative policy limits for tiers without a live effort list.
LIMITS: dict[str, tuple[str, ...]] = {model: tuple(efforts) for model, efforts in _DATA["effort_limits"].items()}
TIERS: dict[str, dict[str, str]] = _DATA["tiers"]

def validate_effort(effort: object) -> str:
    """Validate reasoning effort, strictly forbidding `low`."""
    if effort is not None and not isinstance(effort, str):
        raise ValueError("Reasoning effort must be a string.")
    resolved = (effort or DEFAULT_EFFORT).strip().lower()
    if resolved == "low":
        raise ValueError(
            "Reasoning effort 'low' is forbidden by orchestrator policy. "
            "Use 'medium' (default), 'high', or reserve 'xhigh'/'max' for extreme problems."
        )
    if resolved not in VALID_EFFORTS:
        raise ValueError(
            f"Invalid reasoning effort '{effort}'. Allowed values: {', '.join(VALID_EFFORTS)}."
        )
    return resolved



POLICIES = ("balanced", "economy", "quality")
RISKS = ("low", "standard", "high")
REVIEWS = ("review", "security_review")
# These are capabilities exposed by the runner. Remote model access is separate.
FEATURES = {
    "claude": ("resume", "structured_output", "restricted", "cost_cap"),
    "codex": ("resume", "structured_output", "restricted", "images"),
    "gemini": ("resume", "structured_output", "restricted"),
}
CAPABILITIES = sorted(set().union(*FEATURES.values()))


def capabilities(model: str, cache: dict[str, Any], *, native: bool = False) -> dict[str, Any]:
    provider = MODEL_CATALOG[model]["provider"]
    entry = cache.get("models", {}).get(model, {}) if provider == "codex" else {}
    levels = entry.get("supported_efforts")
    supported = levels or LIMITS.get(model, VALID_EFFORTS)
    return {
        "supported_efforts": [level for level in VALID_EFFORTS if level in supported],
        "effort_source": "local_cache" if levels else "local_policy",
        "last_checked": cache.get("fetched_at") if levels else None,
        "features": [] if native else list(FEATURES[provider]),
        "feature_source": "unknown" if native else "runner",
    }


def require_features(details: dict[str, Any], required: list[str] | None) -> None:
    missing = sorted(set(required or []) - set(details["features"]))
    if missing:
        raise ValueError("Unavailable or unconfirmed capabilities: " + ", ".join(missing))


def check_model(provider: str, model: str, effort: str, cache: dict[str, Any]) -> None:
    if not isinstance(model, str) or model not in MODEL_CATALOG or MODEL_CATALOG[model]["provider"] != provider:
        raise ValueError(f"Choose a catalog model for {provider}.")
    if provider == "codex":
        if cache.get("error"):
            raise ValueError("Cannot read the Codex model cache. Refresh it before routing.")
        if cache.get("exists") and model not in cache.get("all_models", []):
            raise ValueError(f"{model} is missing from the Codex model cache.")
        entry = cache.get("models", {}).get(model, {})
        if entry.get("visibility") == "hide":
            raise ValueError(f"{model} is hidden in the Codex model cache.")
    if validate_effort(effort) not in capabilities(model, cache)["supported_efforts"]:
        raise ValueError(f"{model} does not support {effort} in the current routing policy.")


def infer_task(model: str | None) -> str:
    return next((task for task, rule in TASK_ROUTES.items() if task not in REVIEWS and rule["chain"][0] == model), "coding")


def routing_chain(task: str, complexity: str, author: str | None, *,
                  risk: str = "standard", policy: str = "balanced") -> tuple[list[str], str]:
    if risk not in RISKS or policy not in POLICIES:
        raise ValueError("Invalid risk or routing policy.")
    if task not in TASK_ROUTES or complexity not in ("standard", "complex", "extreme"):
        raise ValueError("Invalid task or complexity.")
    rule = TASK_ROUTES[task]
    chain = list(rule["chain"])
    effort = rule["effort"]
    if complexity != "standard" or risk == "high":
        effort = "high"
    if task == "scan_triage" and complexity == "complex":
        chain = list(TASK_ROUTES["coding"]["chain"])
    if task != "extreme_debug" and (complexity == "extreme" or policy == "quality"):
        # Keep the task's provider order when increasing model tier.
        premium = dict(TIERS["premium"])
        if complexity == "extreme" and task in ("scan_triage", "coding"):
            premium.update(TIERS["extreme"])
        chain = [premium[MODEL_CATALOG[m]["provider"]] for m in chain]
        effort = "high"
    elif policy == "economy" and effort == "medium" and task in ("coding", "tests_fast", "scan_triage"):
        small = TIERS["small"]
        chain = [small[MODEL_CATALOG[m]["provider"]] for m in chain]
    if task in REVIEWS:
        if author not in ("claude", "codex", "gemini"):
            raise ValueError("Independent review requires --author-provider.")
        chain = [m for m in chain if MODEL_CATALOG[m]["provider"] != author]
    return chain, effort
