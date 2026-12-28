"""Tests for atomic single-call IAP schedule building and equalization preservation."""

from __future__ import annotations

import unittest
from typing import Any, Dict, List

from appstore_ppp.asc_client import AscClient, CurrentIapSchedule, CurrentPrice
from appstore_ppp.config import parse_config


def _iap_config() -> Any:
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
                    "territories": ["IND", "TUR"],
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
                "TUR": {
                    "name": "Turkey",
                    "currency": "TRY",
                    "tier": "tier3",
                    "snapRules": [{"step": 50.0, "offset": -0.01, "maxDrift": 0.09}],
                },
            },
            "products": [
                {
                    "app": "example-app",
                    "name": "Pro Lifetime",
                    "kind": "iap",
                    "ascId": "6400000201",
                    "productId": "com.example.app.pro.lifetime",
                    "basePrice": "12.99",
                }
            ],
        }
    )


class FakeIapAscRunner:
    def __init__(self, resolved_prices: List[Dict[str, Any]]) -> None:
        self.resolved_prices = resolved_prices
        self.calls: List[List[str]] = []

    def __call__(self, args: List[str], expect_json: bool = True) -> Dict[str, Any]:
        self.calls.append(list(args))

        if args[:4] == ["iap", "pricing", "price-points", "list"]:
            territory = args[args.index("--territory") + 1]
            if "--price" in args:
                return {"data": [{"id": "iap_pp_usa_1299", "attributes": {"customerPrice": "12.99"}}]}
            ladders = {
                "BRA": [
                    {"id": "iap_pp_bra_4490", "attributes": {"customerPrice": "44.9"}},
                    {"id": "iap_pp_bra_4990", "attributes": {"customerPrice": "49.9"}},
                ],
                "IND": [
                    {"id": "iap_pp_ind_599", "attributes": {"customerPrice": "599"}},
                    {"id": "iap_pp_ind_649", "attributes": {"customerPrice": "649"}},
                ],
                "TUR": [
                    {"id": "iap_pp_tur_24999", "attributes": {"customerPrice": "249.99"}},
                    {"id": "iap_pp_tur_29999", "attributes": {"customerPrice": "299.99"}},
                ],
            }
            return {"data": ladders[territory]}

        if args[:4] == ["iap", "pricing", "price-points", "equalizations"]:
            return {
                "data": [
                    {
                        "id": "iap_eq_bra",
                        "attributes": {"customerPrice": "74.9"},
                        "relationships": {"territory": {"data": {"id": "BRA"}}},
                    },
                    {
                        "id": "iap_eq_ind",
                        "attributes": {"customerPrice": "1299"},
                        "relationships": {"territory": {"data": {"id": "IND"}}},
                    },
                    {
                        "id": "iap_eq_tur",
                        "attributes": {"customerPrice": "599.99"},
                        "relationships": {"territory": {"data": {"id": "TUR"}}},
                    },
                    {
                        "id": "iap_eq_gbr",
                        "attributes": {"customerPrice": "12.99"},
                        "relationships": {"territory": {"data": {"id": "GBR"}}},
                    },
                ]
            }

        if args[:4] == ["iap", "pricing", "schedules", "view"]:
            return {"data": {"id": "sched_existing_1"}}

        if args[:4] == ["iap", "pricing", "schedules", "manual-prices"]:
            return {"prices": self.resolved_prices}

        if args[:4] == ["iap", "pricing", "schedules", "create"]:
            return {"data": {"id": "sched_created_2"}}

        raise AssertionError(f"Unexpected asc command: {args}")


class TestAtomicIapSchedule(unittest.TestCase):
    def test_atomic_schedule_includes_base_plus_all_ppp_and_omits_tier1(self) -> None:
        cfg = _iap_config()
        runner = FakeIapAscRunner(
            resolved_prices=[
                {"territory": "USA", "customerPrice": "12.99", "manual": True},
                {"territory": "GBR", "customerPrice": "12.99", "manual": False},
                {"territory": "BRA", "customerPrice": "74.9", "manual": False},
                {"territory": "IND", "customerPrice": "1299", "manual": False},
                {"territory": "TUR", "customerPrice": "599.99", "manual": False},
            ]
        )
        client = AscClient(runner=runner)
        current_prices, current_sched = client.fetch_current_prices_for_product(cfg, cfg.products[0])
        assert current_sched is not None
        plan = client.compute_product_plan(cfg, cfg.products[0], current_prices=current_prices, workers=1)

        # Auto-equalized territories becoming manual PPP are marked NEW
        self.assertEqual([r.status for r in plan.rows], ["NEW", "NEW", "NEW"])

        schedule = client.build_atomic_iap_schedule(plan, current_sched)
        self.assertFalse(schedule.unchanged)
        # Single atomic payload: USA base + 3 PPP territories (GBR stays auto-equalized!)
        self.assertEqual(schedule.manual_territories, ("USA", "BRA", "IND", "TUR"))
        self.assertEqual(
            schedule.prices_arg,
            "iap_pp_usa_1299,iap_pp_bra_4990,iap_pp_ind_649,iap_pp_tur_29999",
        )

        # Dry-run must NOT call schedules create
        dry_res = client.apply_iap_schedule("6400000201", schedule, dry_run=True)
        self.assertEqual(dry_res["status"], "dry_run_ok")
        self.assertFalse(any(call[:4] == ["iap", "pricing", "schedules", "create"] for call in runner.calls))

        # Live apply sends ONE atomic schedules create call
        live_res = client.apply_iap_schedule("6400000201", schedule, dry_run=False)
        self.assertEqual(live_res["status"], "applied")
        self.assertEqual(live_res["scheduleId"], "sched_created_2")
        create_calls = [c for c in runner.calls if c[:4] == ["iap", "pricing", "schedules", "create"]]
        self.assertEqual(len(create_calls), 1)
        self.assertIn("--base-territory", create_calls[0])
        self.assertEqual(create_calls[0][create_calls[0].index("--prices") + 1], schedule.prices_arg)

    def test_idempotent_when_manual_set_already_matches(self) -> None:
        cfg = _iap_config()
        runner = FakeIapAscRunner(
            resolved_prices=[
                {"territory": "USA", "customerPrice": "12.99", "manual": True},
                {"territory": "GBR", "customerPrice": "12.99", "manual": False},
                {"territory": "BRA", "customerPrice": "49.9", "manual": True},
                {"territory": "IND", "customerPrice": "649", "manual": True},
                {"territory": "TUR", "customerPrice": "299.99", "manual": True},
            ]
        )
        client = AscClient(runner=runner)
        current_prices, current_sched = client.fetch_current_prices_for_product(cfg, cfg.products[0])
        assert current_sched is not None
        plan = client.compute_product_plan(cfg, cfg.products[0], current_prices=current_prices, workers=1)
        self.assertEqual([r.status for r in plan.rows], ["UNCHANGED", "UNCHANGED", "UNCHANGED"])

        schedule = client.build_atomic_iap_schedule(plan, current_sched)
        self.assertTrue(schedule.unchanged)
        res = client.apply_iap_schedule("6400000201", schedule, dry_run=False)
        self.assertEqual(res["status"], "unchanged")
        self.assertEqual(res["updated"], 0)

        # --sync-base forces schedule rebuild even when prices match
        forced = client.build_atomic_iap_schedule(plan, current_sched, sync_base=True)
        self.assertFalse(forced.unchanged)

        # --start-date appends :YYYY-MM-DD to every price point in the atomic payload
        scheduled = client.build_atomic_iap_schedule(plan, current_sched, start_date="2026-06-01")
        self.assertFalse(scheduled.unchanged)
        self.assertEqual(
            scheduled.prices_arg,
            "iap_pp_usa_1299:2026-06-01,iap_pp_bra_4990:2026-06-01,iap_pp_ind_649:2026-06-01,iap_pp_tur_29999:2026-06-01",
        )

    def test_rebuilds_when_stale_extra_manual_territory_exists(self) -> None:
        cfg = _iap_config()
        runner = FakeIapAscRunner(
            resolved_prices=[
                {"territory": "USA", "customerPrice": "12.99", "manual": True},
                {"territory": "GBR", "customerPrice": "12.99", "manual": True},  # stale manual override
                {"territory": "BRA", "customerPrice": "49.9", "manual": True},
                {"territory": "IND", "customerPrice": "649", "manual": True},
                {"territory": "TUR", "customerPrice": "299.99", "manual": True},
            ]
        )
        client = AscClient(runner=runner)
        current_prices, current_sched = client.fetch_current_prices_for_product(cfg, cfg.products[0])
        assert current_sched is not None
        plan = client.compute_product_plan(cfg, cfg.products[0], current_prices=current_prices, workers=1)

        schedule = client.build_atomic_iap_schedule(plan, current_sched)
        self.assertFalse(schedule.unchanged)
        self.assertNotIn("GBR", schedule.manual_territories)


if __name__ == "__main__":
    unittest.main()
