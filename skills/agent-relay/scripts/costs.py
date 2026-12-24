"""Model cost estimates from the local routing catalog."""
from __future__ import annotations

import math
from typing import Any

from routing import MODEL_CATALOG


def _rate(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _price(attempt: dict[str, Any], rates: dict[str, float]) -> dict[str, Any]:
    """Price an attempt whose input and output counts are known. Input includes the cached part."""
    input_tokens, output_tokens = attempt["input_tokens"], attempt["output_tokens"]
    cached = attempt.get("cache_read_tokens")
    if "cached_input_per_1m" not in rates or type(cached) is not int or cached <= 0:
        cached = 0
    cached = min(cached, input_tokens)
    cost = (input_tokens - cached) * rates["input_per_1m"] + output_tokens * rates["output_per_1m"]
    # Name only the rates that the sum used.
    used = {key: rates[key] for key in ("input_per_1m", "output_per_1m")}
    if cached:
        used["cached_input_per_1m"] = rates["cached_input_per_1m"]
        cost += cached * used["cached_input_per_1m"]
    return {"estimated_cost_usd": cost / 1_000_000, "estimate_rates": used}


def _has_counts(attempt: dict[str, Any]) -> bool:
    # Some provider parsers substitute zero for a missing counter.
    return all(type(attempt.get(key)) is int and attempt[key] > 0 for key in ("input_tokens", "output_tokens"))


def _saved_estimate(attempt: dict[str, Any], catalog: dict[str, Any] | None) -> dict[str, Any]:
    """Keep a saved estimate, but correct one that priced cached input at the full rate (ADR-0043)."""
    saved = {"estimated_cost_usd": attempt["estimated_cost_usd"], "estimate_rates": attempt.get("estimate_rates")}
    rates = saved["estimate_rates"]
    if (saved["estimated_cost_usd"] is None or not isinstance(rates, dict) or "cached_input_per_1m" in rates
            or not all(_rate(rates.get(key)) for key in ("input_per_1m", "output_per_1m"))
            or not catalog or not _rate(catalog.get("cached_input_per_1m"))
            # A changed input rate means that the catalog discount belongs to other prices.
            or catalog.get("input_per_1m") != rates["input_per_1m"] or not _has_counts(attempt)):
        return saved
    return _price(attempt, {**rates, "cached_input_per_1m": catalog["cached_input_per_1m"]})


def cost_estimate(attempt: dict[str, Any]) -> dict[str, Any]:
    """Keep saved estimates stable and fill in eligible legacy attempts."""
    result = {"estimated_cost_usd": None, "estimate_rates": None}
    if attempt.get("cost_usd") is not None:
        return result
    model = attempt.get("model")
    catalog = MODEL_CATALOG.get(model) if isinstance(model, str) else None
    if catalog and catalog["provider"] != attempt.get("provider"):
        catalog = None
    if "estimated_cost_usd" in attempt:
        return _saved_estimate(attempt, catalog)
    if not catalog:
        return result
    reported_models = attempt.get("models_used")
    if reported_models and set(reported_models) != {model}:
        return result
    if not _has_counts(attempt) or not all(_rate(catalog.get(key)) for key in ("input_per_1m", "output_per_1m")):
        return result
    keys = ("input_per_1m", "output_per_1m", "cached_input_per_1m")
    return _price(attempt, {key: catalog[key] for key in keys if _rate(catalog.get(key))})


def cache_savings(attempt: dict[str, Any]) -> float | None:
    """What the cache discount saved against the full input rate, or None when a rate is not known."""
    model = attempt.get("model")
    catalog = MODEL_CATALOG.get(model) if isinstance(model, str) else None
    cached = attempt.get("cache_read_tokens")
    if (not catalog or type(cached) is not int or cached <= 0
            or not all(_rate(catalog.get(key)) for key in ("input_per_1m", "cached_input_per_1m"))):
        return None
    return cached * (catalog["input_per_1m"] - catalog["cached_input_per_1m"]) / 1_000_000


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
