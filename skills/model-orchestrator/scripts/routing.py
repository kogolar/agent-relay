"""Routing preferences and supported reasoning levels."""
from __future__ import annotations

from typing import Any

VALID_EFFORTS = ("medium", "high", "xhigh", "max")
DEFAULT_EFFORT = "medium"
# Local preferences. Prices are estimates only.
MODEL_CATALOG: dict[str, dict[str, Any]] = {
    # Native Antigravity Gemini 4 models
    "gemini-4-hydrogen": {
        "provider": "gemini",
        "execution": "native_antigravity",
        "antigravity_tier": "flash",
        "display_name": "Gemini 4 Hydrogen",
        "input_per_1m": 1.50,
        "output_per_1m": 7.50,
    },
    "gemini-4-neon": {
        "provider": "gemini",
        "execution": "native_antigravity",
        "antigravity_tier": "inherit",
        "display_name": "Gemini 4 Neon",
        "input_per_1m": 3.00,
        "output_per_1m": 15.00,
    },
    "gemini-4-carbon": {
        "provider": "gemini",
        "execution": "native_antigravity",
        "antigravity_tier": "pro",
        "display_name": "Gemini 4 Carbon",
        "input_per_1m": 4.00,
        "output_per_1m": 20.00,
    },
    # Claude CLI models
    "claude-haiku-5-5": {
        "provider": "claude",
        "execution": "cli",
        "display_name": "Claude Haiku 5.5",
        "input_per_1m": 0.10,
        "output_per_1m": 0.50,
    },
    "claude-sonnet-5-5": {
        "provider": "claude",
        "execution": "cli",
        "display_name": "Claude Sonnet 5.5",
        "input_per_1m": 2.00,
        "output_per_1m": 10.00,
    },
    "claude-opus-5-5": {
        "provider": "claude",
        "execution": "cli",
        "display_name": "Claude Opus 5.5",
        "input_per_1m": 8.00,
        "output_per_1m": 40.00,
    },
    "claude-fable-5-2": {
        "provider": "claude",
        "execution": "cli",
        "display_name": "Claude Fable 5.2",
        "input_per_1m": None,
        "output_per_1m": None,
    },
    # Codex CLI / OpenAI GPT-6 models
    "gpt-6-luna": {
        "provider": "codex",
        "execution": "cli",
        "display_name": "GPT-6 Luna",
        "input_per_1m": 0.10,
        "output_per_1m": 0.50,
    },
    "gpt-6.1-terra": {
        "provider": "codex",
        "execution": "cli",
        "display_name": "GPT-6.1 Terra",
        "input_per_1m": 1.00,
        "output_per_1m": 5.00,
    },
    "gpt-6.2-sol": {
        "provider": "codex",
        "execution": "cli",
        "display_name": "GPT-6.2 Sol",
        "input_per_1m": 2.00,
        "output_per_1m": 10.00,
    },
    "gpt-6.3-astra": {
        "provider": "codex",
        "execution": "cli",
        "display_name": "GPT-6.3 Astra",
        "input_per_1m": 8.00,
        "output_per_1m": 40.00,
    },
}

DEFAULT_MODEL_BY_PROVIDER: dict[str, str] = {
    "claude": "claude-sonnet-5-5",
    "codex": "gpt-6.2-sol",
    "gemini": "gemini-4-neon",
}

DEFAULT_REVIEW_MODEL_BY_PROVIDER = {
    "claude": "claude-opus-5-5",
    "codex": "gpt-6.3-astra",
}
DEFAULT_REVIEW_EFFORT = "high"

TASK_ROUTES: dict[str, dict[str, Any]] = {
    "orchestration": {
        "description": "Plan the work, choose specialists, and coordinate their results.",
        "effort": "medium",
        "chain": ["gemini-4-neon", "claude-sonnet-5-5", "gpt-6.2-sol"],
    },
    "ui_prototype": {
        "description": "Build an early version of a screen or flow to test its layout and interactions.",
        "effort": "medium",
        "chain": ["gemini-4-neon", "claude-sonnet-5-5", "gpt-6.1-terra"],
    },
    "coding": {
        "description": "Implement a feature or fix a bug in the code.",
        "effort": "medium",
        "chain": ["claude-sonnet-5-5", "gpt-6.2-sol", "gemini-4-neon"],
    },
    "tests_fast": {
        "description": "Run or update focused tests and check their results.",
        "effort": "medium",
        "chain": ["gpt-6.2-sol", "claude-sonnet-5-5", "gemini-4-hydrogen"],
    },
    "scan_triage": {
        "description": "Scan a codebase or report to find and sort issues before a deeper check.",
        "effort": "medium",
        "chain": ["claude-haiku-5-5", "gpt-6-luna", "gemini-4-hydrogen"],
    },
    "visual_budget": {
        "description": "Check screenshots, layouts, or small visual changes with a lower-cost model.",
        "effort": "medium",
        "chain": ["gpt-6.1-terra", "gemini-4-neon", "claude-sonnet-5-5"],
    },
    "migration_terminal": {
        "description": "Run migrations or other complex tasks that need several terminal commands.",
        "effort": "high",
        "chain": ["gpt-6.3-astra", "claude-opus-5-5", "gemini-4-carbon"],
    },
    "architecture_refactor": {
        "description": "Change the structure of a codebase or move responsibilities between its components.",
        "effort": "high",
        "chain": ["claude-opus-5-5", "gpt-6.3-astra", "gemini-4-carbon"],
    },
    "long_context": {
        "description": "Read and analyze large files, long documents, or many related sources together.",
        "effort": "medium",
        "chain": ["gemini-4-neon", "gpt-6.2-sol", "claude-sonnet-5-5"],
    },
    "security_review": {
        "description": "Check changes for security problems. Use a provider different from the one that wrote the changes.",
        "effort": "high",
        "chain": ["gemini-4-carbon", "gpt-6.3-astra", "claude-opus-5-5"],
    },
    "security_long_context": {
        "description": "Analyze security risks across a large codebase, long report, or many related files.",
        "effort": "high",
        "chain": ["gemini-4-carbon", "gpt-6.3-astra", "claude-opus-5-5"],
    },
    "review": {
        "description": "Get an independent check for defects and regressions. Use a provider different from the author’s.",
        "effort": "high",
        "chain": ["gpt-6.3-astra", "claude-opus-5-5", "gemini-4-carbon"],
    },
    "extreme_debug": {
        "description": "Find the cause of a difficult failure when routine debugging is insufficient.",
        "effort": "high",
        "chain": ["claude-fable-5-2", "gpt-6.3-astra", "claude-opus-5-5", "gemini-4-carbon"],
    },
}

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


# Conservative policy limits for tiers without a live effort list.
LIMITS = {
    "gemini-4-carbon": ("medium", "high"),
    "gemini-4-neon": ("medium", "high", "xhigh"),
    "gemini-4-hydrogen": ("medium", "high"),
    "claude-haiku-5-5": ("medium", "high"),
    "claude-sonnet-5-5": ("medium", "high"),
}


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
        premium = {"claude": "claude-opus-5-5", "codex": "gpt-6.3-astra", "gemini": "gemini-4-carbon"}
        if complexity == "extreme" and task in ("scan_triage", "coding"):
            premium["claude"] = "claude-fable-5-2"
        chain = [premium[MODEL_CATALOG[m]["provider"]] for m in chain]
        effort = "high"
    elif policy == "economy" and effort == "medium" and task in ("coding", "tests_fast", "scan_triage"):
        small = {"claude": "claude-haiku-5-5", "codex": "gpt-6-luna", "gemini": "gemini-4-hydrogen"}
        chain = [small[MODEL_CATALOG[m]["provider"]] for m in chain]
    if task in REVIEWS:
        if author not in ("claude", "codex", "gemini"):
            raise ValueError("Independent review requires --author-provider.")
        chain = [m for m in chain if MODEL_CATALOG[m]["provider"] != author]
    return chain, effort
