"""Tests for PPP pricing schedule config loading, presets, and validation."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from appstore_ppp.config import (
    ConfigError,
    build_starter_config,
    load_config,
    load_default_presets,
    parse_config,
)


class TestConfig(unittest.TestCase):
    def test_load_default_presets(self) -> None:
        presets = load_default_presets()
        self.assertEqual(presets["schemaVersion"], 1)
        self.assertEqual(presets["baseTerritory"], "USA")
        self.assertIn("tier2", presets["tiers"])
        self.assertIn("tier3", presets["tiers"])
        self.assertEqual(len(presets["territories"]), 20)

    def test_load_example_schedule_file(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        example_path = repo_root / "examples" / "pricing-schedule.example.json"
        cfg = load_config(example_path)
        self.assertEqual(cfg.base_territory, "USA")
        self.assertEqual(len(cfg.products), 2)
        self.assertEqual(cfg.products[0].product_id, "com.example.app.pro.annual")
        self.assertEqual(cfg.products[1].product_id, "com.example.app.pro.lifetime")
        self.assertEqual(len(cfg.manual_territories()), 20)
        # Merged override from example config onto bundled THA preset
        self.assertEqual(cfg.territories["THA"].pinned_prices["subscription:5.99"], 99.0)
        self.assertEqual(cfg.territories["THA"].currency, "THB")

    def test_starter_config_roundtrips_cleanly(self) -> None:
        raw = build_starter_config(app_slug="demo-app", bundle_prefix="com.example.demo")
        cfg = parse_config(raw)
        self.assertEqual(len(cfg.products), 2)
        self.assertEqual(cfg.products[0].app, "demo-app")
        self.assertEqual(cfg.products[0].product_id, "com.example.demo.pro.annual")

    def test_inherits_default_tiers_when_omitted(self) -> None:
        cfg = parse_config(
            {
                "schemaVersion": 1,
                "baseTerritory": "USA",
                "products": [
                    {
                        "app": "example-app",
                        "kind": "subscription",
                        "ascId": "1001",
                        "productId": "com.example.app.pro.annual",
                        "basePrice": "9.99",
                    }
                ],
            }
        )
        self.assertEqual(len(cfg.manual_territories()), 20)
        self.assertEqual(cfg.products[0].name, "com.example.app.pro.annual")

    def test_filter_products(self) -> None:
        cfg = parse_config(build_starter_config())
        self.assertEqual(len(cfg.filter_products(kind="subscription")), 1)
        self.assertEqual(len(cfg.filter_products(kind="iap")), 1)
        self.assertEqual(len(cfg.filter_products(app="example-app")), 2)
        self.assertEqual(len(cfg.filter_products(app="other-app")), 0)
        self.assertEqual(len(cfg.filter_products(product_id="com.example.app.pro.lifetime")), 1)

    def test_rejects_base_territory_in_manual_tier(self) -> None:
        raw = build_starter_config()
        raw["tiers"]["tier2"]["territories"].append("USA")
        raw["territories"]["USA"] = {
            "name": "United States",
            "currency": "USD",
            "tier": "tier2",
            "snapRules": [],
        }
        with self.assertRaisesRegex(ConfigError, "cannot also be listed in manual PPP tier"):
            parse_config(raw)

    def test_rejects_duplicate_territory_across_tiers(self) -> None:
        raw = build_starter_config()
        raw["tiers"]["tier3"]["territories"].append("BRA")
        with self.assertRaisesRegex(ConfigError, "multiple manual PPP tiers"):
            parse_config(raw)

    def test_rejects_tier_mismatch_between_list_and_territory(self) -> None:
        raw = build_starter_config()
        raw["territories"]["BRA"]["tier"] = "tier3"
        with self.assertRaisesRegex(ConfigError, "listed under tier 'tier2'"):
            parse_config(raw)

    def test_rejects_invalid_min_max_bounds(self) -> None:
        raw = build_starter_config()
        raw["territories"]["IND"]["minPrice"] = 500
        raw["territories"]["IND"]["maxPrice"] = 200
        with self.assertRaisesRegex(ConfigError, "minPrice .* cannot exceed maxPrice"):
            parse_config(raw)

    def test_rejects_invalid_snap_rule_drift(self) -> None:
        raw = build_starter_config()
        raw["territories"]["IND"]["snapRules"] = [{"step": 50.0, "offset": -1.0, "maxDrift": 1.5}]
        with self.assertRaisesRegex(ConfigError, "maxDrift must be between 0.0 and 1.0"):
            parse_config(raw)

    def test_rejects_duplicate_product_asc_id(self) -> None:
        raw = build_starter_config()
        raw["products"].append(dict(raw["products"][0]))
        with self.assertRaisesRegex(ConfigError, "Duplicate product entry"):
            parse_config(raw)

    def test_rejects_invalid_product_kind(self) -> None:
        raw = build_starter_config()
        raw["products"][0]["kind"] = "consumable"
        with self.assertRaisesRegex(ConfigError, "kind must be one of"):
            parse_config(raw)

    def test_rejects_missing_or_malformed_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does-not-exist.json"
            with self.assertRaisesRegex(ConfigError, "Config file not found"):
                load_config(missing)

            bad_json = Path(tmp) / "bad.json"
            bad_json.write_text("{not valid json", encoding="utf-8")
            with self.assertRaisesRegex(ConfigError, "Invalid JSON"):
                load_config(bad_json)


if __name__ == "__main__":
    unittest.main()
