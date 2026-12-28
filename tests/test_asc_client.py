"""Tests for AscClient price-ladder reads, caching, and idempotent subscription CSV import."""

from __future__ import annotations

import csv
import io
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

from appstore_ppp.asc_client import (
    AscClient,
    AscCommandError,
    CurrentPrice,
    PricePointCache,
    render_subscription_csv,
)
from appstore_ppp.config import parse_config


def _mini_config() -> Any:
    return parse_config(
        {
            "schemaVersion": 1,
            "baseTerritory": "USA",
            "tiers": {
                "tier1": {"label": "Tier 1", "multiplier": 1.0, "mode": "apple_equalized"},
                "tier2": {
                    "label": "Tier 2",
                    "multiplier": 0.65,
                    "mode": "manual_ppp",
                    "territories": ["BRA"],
                },
                "tier3": {
                    "label": "Tier 3",
                    "multiplier": 0.50,
                    "mode": "manual_ppp",
                    "territories": ["IND"],
                },
            },
            "territories": {
                "BRA": {
                    "name": "Brazil",
                    "currency": "BRL",
                    "tier": "tier2",
                    "snapRules": [{"step": 5.0, "offset": -0.10, "maxDrift": 0.09}],
                },
                "IND": {
                    "name": "India",
                    "currency": "INR",
                    "tier": "tier3",
                    "snapRules": [{"step": 50.0, "offset": -1.0, "maxDrift": 0.09}],
                },
            },
            "products": [
                {
                    "app": "example-app",
                    "name": "Pro Annual",
                    "kind": "subscription",
                    "ascId": "6400000101",
                    "productId": "com.example.app.pro.annual",
                    "period": "ONE_YEAR",
                    "basePrice": "5.99",
                }
            ],
        }
    )


class FakeAscRunner:
    """Deterministic fake `asc` CLI runner capturing invocations and CSV inputs."""

    def __init__(self, *, fail_import: bool = False) -> None:
        self.calls: List[List[str]] = []
        self.imported_csvs: List[str] = []
        self.fail_import = fail_import

    def __call__(self, args: List[str], expect_json: bool = True) -> Dict[str, Any]:
        self.calls.append(list(args))

        if args[:4] == ["subscriptions", "pricing", "price-points", "list"]:
            territory = args[args.index("--territory") + 1]
            if "--price" in args:
                return {
                    "data": [
                        {"id": "pp_usa_599", "attributes": {"customerPrice": "5.99"}}
                    ]
                }
            if territory == "BRA":
                return {
                    "data": [
                        {"id": "pp_bra_zero", "attributes": {"customerPrice": "0"}},
                        {"id": "pp_bra_1990", "attributes": {"customerPrice": "19.9"}},
                        {"id": "pp_bra_1990_dup", "attributes": {"customerPrice": "19.90"}},
                        {"id": "pp_bra_2490", "attributes": {"customerPrice": "24.9"}},
                        {"id": "pp_bra_2990", "attributes": {"customerPrice": "29.9"}},
                    ]
                }
            if territory == "IND":
                return {
                    "data": [
                        {"id": "pp_ind_249", "attributes": {"customerPrice": "249"}},
                        {"id": "pp_ind_299", "attributes": {"customerPrice": "299"}},
                        {"id": "pp_ind_349", "attributes": {"customerPrice": "349"}},
                    ]
                }

        if args[:4] == ["subscriptions", "pricing", "price-points", "equalizations"]:
            return {
                "data": [
                    {
                        "id": "pp_bra_eq",
                        "attributes": {"customerPrice": "34.9"},
                        "relationships": {"territory": {"data": {"id": "BRA"}}},
                    },
                    {
                        "id": "pp_ind_eq",
                        "attributes": {"customerPrice": "599"},
                        "relationships": {"territory": {"data": {"id": "IND"}}},
                    },
                    {
                        "id": "pp_gbr_eq",
                        "attributes": {"customerPrice": "5.99"},
                        "relationships": {"territory": {"data": {"id": "GBR"}}},
                    },
                    {
                        "id": "pp_jpn_eq",
                        "attributes": {"customerPrice": "1000"},
                        "relationships": {"territory": {"data": {"id": "JPN"}}},
                    },
                ]
            }

        if args[:4] == ["subscriptions", "pricing", "prices", "list"]:
            return {
                "data": [
                    {
                        "id": "sp_bra_old",
                        "attributes": {"startDate": "2025-01-01"},
                        "relationships": {
                            "territory": {"data": {"id": "BRA"}},
                            "subscriptionPricePoint": {"data": {"id": "pp_bra_2990"}},
                        },
                    },
                    {
                        "id": "sp_bra_new",
                        "attributes": {"startDate": "2026-01-15"},
                        "relationships": {
                            "territory": {"data": {"id": "BRA"}},
                            "subscriptionPricePoint": {"data": {"id": "pp_bra_2490"}},
                        },
                    },
                    {
                        "id": "sp_ind_live",
                        "attributes": {"startDate": None},
                        "relationships": {
                            "territory": {"data": {"id": "IND"}},
                            "subscriptionPricePoint": {"data": {"id": "pp_ind_349"}},
                        },
                    },
                ],
                "included": [
                    {
                        "type": "subscriptionPricePoints",
                        "id": "pp_bra_2990",
                        "attributes": {"customerPrice": "29.9"},
                    },
                    {
                        "type": "subscriptionPricePoints",
                        "id": "pp_bra_2490",
                        "attributes": {"customerPrice": "24.9"},
                    },
                    {
                        "type": "subscriptionPricePoints",
                        "id": "pp_ind_349",
                        "attributes": {"customerPrice": "349"},
                    },
                ],
            }

        if args[:4] == ["subscriptions", "pricing", "prices", "import"]:
            csv_path = Path(args[args.index("--input") + 1])
            self.imported_csvs.append(csv_path.read_text(encoding="utf-8"))
            if self.fail_import:
                return {"total": 1, "created": 0, "failed": 1, "dryRun": "--dry-run" in args}
            return {
                "total": len(self.imported_csvs[-1].splitlines()) - 1,
                "created": len(self.imported_csvs[-1].splitlines()) - 1,
                "failed": 0,
                "dryRun": "--dry-run" in args,
            }

        raise AssertionError(f"Unexpected asc command: {args}")


class TestAscClient(unittest.TestCase):
    def test_ladder_deduplicates_skips_zero_and_uses_cache(self) -> None:
        runner = FakeAscRunner()
        with tempfile.TemporaryDirectory() as tmp:
            cache = PricePointCache(cache_dir=Path(tmp), ttl_seconds=3600)
            client = AscClient(runner=runner, cache=cache)

            ladder1 = client.get_territory_ladder("subscription", "6400000101", "BRA")
            ladder2 = client.get_territory_ladder("subscription", "6400000101", "BRA")
            self.assertEqual([pt.price for pt in ladder1], [19.9, 24.9, 29.9])
            self.assertEqual(ladder1, ladder2)
            self.assertEqual(len(runner.calls), 1)

            # refresh=True bypasses cache
            client.get_territory_ladder("subscription", "6400000101", "BRA", refresh=True)
            self.assertEqual(len(runner.calls), 2)

    def test_current_subscription_prices_picks_latest_start_date(self) -> None:
        runner = FakeAscRunner()
        client = AscClient(runner=runner)
        latest = client.get_current_subscription_prices("6400000101", ["BRA", "IND"])
        self.assertEqual(latest["BRA"].price, 24.9)
        self.assertEqual(latest["BRA"].start_date, "2026-01-15")
        self.assertEqual(latest["IND"].price, 349.0)
        self.assertIsNone(latest["IND"].start_date)

    def test_idempotent_subscription_csv_skips_matching_territories(self) -> None:
        cfg = _mini_config()
        runner = FakeAscRunner()
        client = AscClient(runner=runner)
        current = client.get_current_subscription_prices("6400000101", ["BRA", "IND"])
        plan = client.compute_product_plan(cfg, cfg.products[0], current_prices=current, workers=1)

        # BRA: 34.9 * 0.65 = 22.685 -> snaps to 24.9 (matches current 24.9 -> UNCHANGED)
        # IND: 599 * 0.50 = 299.5 -> snaps to 299 (current is 349 -> UPDATE)
        by_t = {r.territory: r for r in plan.rows}
        self.assertEqual(by_t["BRA"].status, "UNCHANGED")
        self.assertEqual(by_t["IND"].status, "UPDATE")

        batch = client.build_subscription_csv_batch(plan, current)
        self.assertEqual(batch.skipped_territories, ("BRA",))
        self.assertEqual(len(batch.rows), 1)
        self.assertEqual(batch.rows[0].territory, "IND")
        self.assertEqual(batch.rows[0].price, "299")
        self.assertEqual(batch.rows[0].price_point_id, "pp_ind_299")
        self.assertFalse(batch.rows[0].preserved)

        res = client.import_subscription_batch(
            "6400000101", batch, dry_run=True, start_date="2026-05-01"
        )
        self.assertEqual(res["status"], "dry_run_ok")
        self.assertEqual(res["updated"], 1)
        self.assertEqual(res["skipped"], 1)
        last_cmd = runner.calls[-1]
        self.assertIn("--dry-run", last_cmd)
        self.assertIn("--start-date", last_cmd)
        self.assertIn("2026-05-01", last_cmd)

        parsed_rows = list(csv.DictReader(io.StringIO(runner.imported_csvs[-1])))
        self.assertEqual(
            parsed_rows,
            [
                {
                    "territory": "IND",
                    "price": "299",
                    "price_point_id": "pp_ind_299",
                    "preserved": "false",
                }
            ],
        )

    def test_sync_base_includes_usa_and_non_ppp_equalized_storefronts(self) -> None:
        cfg = _mini_config()
        runner = FakeAscRunner()
        client = AscClient(runner=runner)
        current = {
            "BRA": CurrentPrice(price=24.9),
            "IND": CurrentPrice(price=299.0),
        }
        plan = client.compute_product_plan(cfg, cfg.products[0], current_prices=current, workers=1)
        batch = client.build_subscription_csv_batch(
            plan, current, sync_base=True, preserve_existing=True
        )
        # BRA and IND are unchanged and skipped, while USA + GBR + JPN are included for base hike
        self.assertEqual([r.territory for r in batch.rows], ["USA", "GBR", "JPN"])
        self.assertTrue(all(r.preserved for r in batch.rows))
        csv_text = render_subscription_csv(batch.rows)
        self.assertIn("USA,5.99,pp_usa_599,true", csv_text)
        self.assertIn("GBR,5.99,pp_gbr_eq,true", csv_text)
        self.assertIn("JPN,1000,pp_jpn_eq,true", csv_text)

    def test_import_raises_when_asc_reports_failures(self) -> None:
        cfg = _mini_config()
        runner = FakeAscRunner(fail_import=True)
        client = AscClient(runner=runner)
        plan = client.compute_product_plan(cfg, cfg.products[0], workers=1)
        batch = client.build_subscription_csv_batch(plan, {})
        with self.assertRaisesRegex(AscCommandError, "reported failures"):
            client.import_subscription_batch("6400000101", batch, dry_run=False)
        self.assertIn("--confirm", runner.calls[-1])


if __name__ == "__main__":
    unittest.main()
