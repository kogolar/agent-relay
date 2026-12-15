#!/usr/bin/env python3
"""The model data file is the single source of routing data (issue #1)."""

from __future__ import annotations

import json
from pathlib import Path
import unittest

import routing

DATA = json.loads((Path(__file__).with_name("models.json")).read_text(encoding="utf-8"))


class RoutingDataTest(unittest.TestCase):
    def test_routing_reads_the_data_file(self) -> None:
        self.assertEqual(routing.MODEL_CATALOG, DATA["models"])
        self.assertEqual(routing.TASK_ROUTES, DATA["task_routes"])
        self.assertEqual(routing.DEFAULT_MODEL_BY_PROVIDER, DATA["default_model_by_provider"])
        self.assertEqual(routing.DEFAULT_REVIEW_MODEL_BY_PROVIDER, DATA["default_review_model_by_provider"])
        self.assertEqual(routing.LIMITS, {m: tuple(e) for m, e in DATA["effort_limits"].items()})

    def test_every_named_model_is_in_the_catalog_under_its_provider(self) -> None:
        catalog = DATA["models"]
        providers = {"claude", "codex", "gemini"}
        for model, info in catalog.items():
            self.assertIn(info["provider"], providers, model)
        for task, rule in DATA["task_routes"].items():
            for model in rule["chain"]:
                self.assertIn(model, catalog, task)
            self.assertIn(rule["effort"], routing.VALID_EFFORTS, task)
        for key in ("default_model_by_provider", "default_review_model_by_provider"):
            for provider, model in DATA[key].items():
                self.assertEqual(catalog[model]["provider"], provider, f"{key}: {model}")
        for tier, models in DATA["tiers"].items():
            for provider, model in models.items():
                self.assertEqual(catalog[model]["provider"], provider, f"tiers.{tier}: {model}")
        for model, efforts in DATA["effort_limits"].items():
            self.assertIn(model, catalog)
            self.assertTrue(set(efforts) <= set(routing.VALID_EFFORTS), model)

    def test_tiers_drive_quality_economy_and_extreme_routes(self) -> None:
        tiers = DATA["tiers"]
        chain, _ = routing.routing_chain("coding", "standard", None, policy="quality")
        self.assertEqual(chain[0], tiers["premium"][DATA["models"][DATA["task_routes"]["coding"]["chain"][0]]["provider"]])
        chain, _ = routing.routing_chain("coding", "standard", None, policy="economy")
        self.assertEqual(chain[0], tiers["small"][DATA["models"][DATA["task_routes"]["coding"]["chain"][0]]["provider"]])
        chain, _ = routing.routing_chain("coding", "extreme", None)
        self.assertEqual(chain[0], tiers["extreme"]["claude"])


if __name__ == "__main__":
    unittest.main()
