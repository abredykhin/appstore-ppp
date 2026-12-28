"""Tests for terminal diff preview, Markdown matrix generation, and marker file updates."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from appstore_ppp.asc_client import ProductPlan, TerritoryPlanRow
from appstore_ppp.config import parse_config
from appstore_ppp.ladder import PricePoint
from appstore_ppp.report import (
    TABLE_END_MARKER,
    TABLE_START_MARKER,
    plan_to_dict,
    render_markdown_diff_table,
    render_markdown_matrix,
    render_terminal_plan,
    update_markdown_file,
)


def _sample_config_and_plans():
    cfg = parse_config(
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
                    "territories": ["IND", "UKR"],
                },
            },
            "territories": {
                "BRA": {"name": "Brazil", "currency": "BRL", "tier": "tier2", "snapRules": []},
                "IND": {"name": "India", "currency": "INR", "tier": "tier3", "snapRules": []},
                "UKR": {"name": "Ukraine", "currency": "USD", "tier": "tier3", "snapRules": []},
            },
            "products": [
                {
                    "app": "example-app",
                    "name": "Pro Annual",
                    "kind": "subscription",
                    "ascId": "6400000101",
                    "productId": "com.example.app.pro.annual",
                    "basePrice": "5.99",
                },
                {
                    "app": "example-app",
                    "name": "Pro Lifetime",
                    "kind": "iap",
                    "ascId": "6400000201",
                    "productId": "com.example.app.pro.lifetime",
                    "basePrice": "12.99",
                },
            ],
        }
    )

    sub_plan = ProductPlan(
        product=cfg.products[0],
        base_territory="USA",
        base_price_point=PricePoint(5.99, "5.99", "pp_usa_599"),
        rows=(
            TerritoryPlanRow(
                territory="BRA",
                country_name="Brazil",
                tier="tier2",
                currency="BRL",
                multiplier=0.65,
                equalized_price=34.9,
                equalized_raw="34.9",
                target_price=22.685,
                chosen_price=24.9,
                chosen_raw="24.9",
                price_point_id="pp_bra_2490",
                effective_ratio=24.9 / 34.9,
                discount_pct=(1.0 - 24.9 / 34.9) * 100.0,
                pinned=False,
                clamped=False,
                current_price=24.9,
                status="UNCHANGED",
            ),
            TerritoryPlanRow(
                territory="IND",
                country_name="India",
                tier="tier3",
                currency="INR",
                multiplier=0.50,
                equalized_price=599.0,
                equalized_raw="599",
                target_price=299.5,
                chosen_price=299.0,
                chosen_raw="299",
                price_point_id="pp_ind_299",
                effective_ratio=299.0 / 599.0,
                discount_pct=(1.0 - 299.0 / 599.0) * 100.0,
                pinned=False,
                clamped=False,
                current_price=349.0,
                status="UPDATE",
            ),
            TerritoryPlanRow(
                territory="UKR",
                country_name="Ukraine",
                tier="tier3",
                currency="USD",
                multiplier=0.50,
                equalized_price=5.99,
                equalized_raw="5.99",
                target_price=2.995,
                chosen_price=2.99,
                chosen_raw="2.99",
                price_point_id="pp_ukr_299",
                effective_ratio=2.99 / 5.99,
                discount_pct=(1.0 - 2.99 / 5.99) * 100.0,
                pinned=True,
                clamped=False,
                current_price=None,
                status="NEW",
            ),
        ),
    )

    iap_plan = ProductPlan(
        product=cfg.products[1],
        base_territory="USA",
        base_price_point=PricePoint(12.99, "12.99", "iap_usa_1299"),
        rows=(
            TerritoryPlanRow(
                territory="BRA",
                country_name="Brazil",
                tier="tier2",
                currency="BRL",
                multiplier=0.65,
                equalized_price=74.9,
                equalized_raw="74.9",
                target_price=48.685,
                chosen_price=49.9,
                chosen_raw="49.9",
                price_point_id="iap_bra_4990",
                effective_ratio=49.9 / 74.9,
                discount_pct=(1.0 - 49.9 / 74.9) * 100.0,
                pinned=False,
                clamped=False,
                status="NEW",
            ),
            TerritoryPlanRow(
                territory="IND",
                country_name="India",
                tier="tier3",
                currency="INR",
                multiplier=0.50,
                equalized_price=1299.0,
                equalized_raw="1299",
                target_price=649.5,
                chosen_price=649.0,
                chosen_raw="649",
                price_point_id="iap_ind_649",
                effective_ratio=649.0 / 1299.0,
                discount_pct=(1.0 - 649.0 / 1299.0) * 100.0,
                pinned=False,
                clamped=False,
                status="NEW",
            ),
            TerritoryPlanRow(
                territory="UKR",
                country_name="Ukraine",
                tier="tier3",
                currency="USD",
                multiplier=0.50,
                equalized_price=12.99,
                equalized_raw="12.99",
                target_price=6.495,
                chosen_price=6.49,
                chosen_raw="6.49",
                price_point_id="iap_ukr_649",
                effective_ratio=6.49 / 12.99,
                discount_pct=(1.0 - 6.49 / 12.99) * 100.0,
                pinned=False,
                clamped=False,
                status="NEW",
            ),
        ),
    )
    return cfg, sub_plan, iap_plan


class TestReport(unittest.TestCase):
    def test_render_terminal_and_markdown_diff_tables(self) -> None:
        _, sub_plan, _ = _sample_config_and_plans()
        term = render_terminal_plan(sub_plan)
        self.assertIn("example-app | Pro Annual (Subscription 6400000101)", term)
        self.assertIn("UPDATE (349 -> 299)", term)
        self.assertIn("NEW [pinned]", term)
        self.assertIn("UNCHANGED", term)

        md = render_markdown_diff_table(sub_plan)
        self.assertIn("| Territory | Country | Currency | Apple Equalized | PPP Price | Discount | Status |", md)
        self.assertIn("| `IND` | India | INR | 599 | `299` | -50% | UPDATE (349 -> 299) |", md)
        self.assertIn("| `UKR` | Ukraine | USD | $5.99 | `$2.99` | -50% | NEW [pinned] |", md)

    def test_render_markdown_matrix_and_json_dict(self) -> None:
        cfg, sub_plan, iap_plan = _sample_config_and_plans()
        matrix = render_markdown_matrix(cfg, [sub_plan, iap_plan])
        self.assertIn("Pro Annual (Sub $5.99)", matrix)
        self.assertIn("Pro Lifetime (IAP $12.99)", matrix)
        self.assertIn("| `USA` | Base Storefront | Tier 1 (1.00x) | USD | `$5.99` | `$12.99` |", matrix)
        self.assertIn("| `IND` | India | tier3 (0.50x) | INR | `299` (-50%) | `649` (-50%) |", matrix)

        payload = plan_to_dict(sub_plan)
        self.assertEqual(payload["productId"], "com.example.app.pro.annual")
        self.assertEqual(len(payload["rows"]), 3)
        self.assertEqual(payload["rows"][1]["status"], "UPDATE")

    def test_update_markdown_file_replaces_markers_or_creates_new(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            doc = Path(tmp) / "PRICING.md"
            update_markdown_file(doc, "| A | B |")
            self.assertEqual(doc.read_text(encoding="utf-8"), "| A | B |\n")

            doc.write_text(
                f"# Pricing\n\n{TABLE_START_MARKER}\nold\n{TABLE_END_MARKER}\n\nFooter\n",
                encoding="utf-8",
            )
            update_markdown_file(doc, "| New | Table |")
            updated = doc.read_text(encoding="utf-8")
            self.assertIn(f"{TABLE_START_MARKER}\n| New | Table |\n{TABLE_END_MARKER}", updated)
            self.assertIn("# Pricing", updated)
            self.assertIn("Footer", updated)


if __name__ == "__main__":
    unittest.main()
