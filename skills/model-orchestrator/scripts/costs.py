"""Model cost estimates from the local routing catalog."""
from __future__ import annotations

import math
from typing import Any

from routing import MODEL_CATALOG


def cost_estimate(attempt: dict[str, Any]) -> dict[str, Any]:
    """Keep saved estimates stable and fill in eligible legacy attempts."""
    result = {"estimated_cost_usd": None, "estimate_rates": None}
    if attempt.get("cost_usd") is not None:
        return result
    if "estimated_cost_usd" in attempt:
        return {"estimated_cost_usd": attempt["estimated_cost_usd"],
                "estimate_rates": attempt.get("estimate_rates")}

    model = attempt.get("model")
    catalog = MODEL_CATALOG.get(model) if isinstance(model, str) else None
    if not catalog or catalog["provider"] != attempt.get("provider"):
        return result
    reported_models = attempt.get("models_used")
    if reported_models and set(reported_models) != {model}:
        return result
    input_tokens, output_tokens = attempt.get("input_tokens"), attempt.get("output_tokens")
    # Some provider parsers substitute zero for a missing counter.
    if not all(type(count) is int and count > 0 for count in (input_tokens, output_tokens)):
        return result
    input_rate, output_rate = catalog.get("input_per_1m"), catalog.get("output_per_1m")
    if not all(type(rate) in (int, float) and math.isfinite(rate) and rate >= 0
               for rate in (input_rate, output_rate)):
        return result
    return {
        "estimated_cost_usd": (input_tokens * input_rate + output_tokens * output_rate) / 1_000_000,
        "estimate_rates": {"input_per_1m": input_rate, "output_per_1m": output_rate},
    }


def cost_totals(attempts: list[dict[str, Any]]) -> dict[str, Any]:
    estimates = []
    known_costs = []
    for attempt in attempts:
        reported = attempt.get("cost_usd")
        if reported is not None:
            known_costs.append(reported)
            continue
        estimate = cost_estimate(attempt)["estimated_cost_usd"]
        if estimate is not None:
            estimates.append(estimate)
            known_costs.append(estimate)
    unknown = len(attempts) - len(known_costs)
    return {
        "estimated_cost_usd": sum(estimates) if estimates else None,
        "estimated_attempts": len(estimates),
        "unknown_cost_attempts": unknown,
        "cost_total_usd": sum(known_costs) if known_costs and not unknown else None,
    }
