"""Tests for dynamic Apple price-ladder snapping and currency formatting."""

from __future__ import annotations

import unittest

from appstore_ppp.config import SnapRule
from appstore_ppp.ladder import (
    LadderError,
    PricePoint,
    compute_ppp_price,
    format_price,
    matches_snap_rule,
    raw_price_str,
    snap_to_ladder,
)


def _make_ladder(prices: list[float], prefix: str = "pp") -> list[PricePoint]:
    return [PricePoint(price=p, raw_price=raw_price_str(p), price_point_id=f"{prefix}_{i}") for i, p in enumerate(prices)]


class TestLadderSnapping(unittest.TestCase):
    def test_matches_snap_rule_variants(self) -> None:
        # Indian rupee psychological endings (49, 99, 149, 199, 249, 299)
        self.assertTrue(matches_snap_rule(299.0, 50.0, -1.0))
        self.assertFalse(matches_snap_rule(289.0, 50.0, -1.0))
        self.assertTrue(matches_snap_rule(289.0, 10.0, -1.0))

        # Brazilian real .90 endings
        self.assertTrue(matches_snap_rule(19.90, 5.0, -0.10))
        self.assertFalse(matches_snap_rule(19.99, 5.0, -0.10))

        # Polish zloty .99 endings
        self.assertTrue(matches_snap_rule(19.99, 5.0, -0.01))
        self.assertFalse(matches_snap_rule(19.90, 5.0, -0.01))

        # Indonesian rupiah 9,000 / 19,000 / 49,000 endings
        self.assertTrue(matches_snap_rule(49000.0, 10000.0, -1000.0))
        self.assertFalse(matches_snap_rule(44000.0, 10000.0, -1000.0))
        self.assertTrue(matches_snap_rule(44000.0, 5000.0, -1000.0))

        # Requires k >= 1 (does not match offset alone or negative k)
        self.assertFalse(matches_snap_rule(0.0, 50.0, 0.0))
        self.assertFalse(matches_snap_rule(1.0, 50.0, 1.0))

    def test_prefers_primary_snap_rule_within_drift(self) -> None:
        # India: Apple equalized 599 * 0.50 = 299.5 -> prefers 299 (step 50, offset -1)
        ladder = _make_ladder([249.0, 279.0, 289.0, 299.0, 309.0, 349.0])
        rules = [
            SnapRule(step=50.0, offset=-1.0, max_drift=0.09),
            SnapRule(step=10.0, offset=-1.0, max_drift=0.09),
        ]
        result = compute_ppp_price(ladder, equalized_price=599.0, multiplier=0.50, snap_rules=rules)
        self.assertEqual(result.price_point.price, 299.0)
        self.assertEqual(result.matched_rule, rules[0])
        self.assertFalse(result.pinned)
        self.assertFalse(result.clamped)
        self.assertAlmostEqual(result.discount_pct, (1.0 - 299.0 / 599.0) * 100.0, places=4)

    def test_falls_back_to_secondary_rule_when_primary_exceeds_drift(self) -> None:
        # Target 272 -> nearest 50-1 is 249 (8.5% drift) or 299 (9.9% drift).
        # With tight primary max_drift 0.05, falls back to secondary 10-1 -> 269 (1.1% drift).
        ladder = _make_ladder([249.0, 259.0, 269.0, 279.0, 299.0])
        rules = [
            SnapRule(step=50.0, offset=-1.0, max_drift=0.05),
            SnapRule(step=10.0, offset=-1.0, max_drift=0.09),
        ]
        chosen, matched, pinned, clamped = snap_to_ladder(ladder, 272.0, rules)
        self.assertEqual(chosen.price, 269.0)
        self.assertEqual(matched, rules[1])
        self.assertFalse(pinned)
        self.assertFalse(clamped)

    def test_falls_back_to_nearest_ladder_point_when_no_rule_matches(self) -> None:
        ladder = _make_ladder([18.50, 21.25, 24.75])
        rules = [SnapRule(step=10.0, offset=-0.01, max_drift=0.05)]
        chosen, matched, pinned, clamped = snap_to_ladder(ladder, 21.0, rules)
        self.assertEqual(chosen.price, 21.25)
        self.assertIsNone(matched)
        self.assertFalse(pinned)
        self.assertFalse(clamped)

    def test_tie_breaks_toward_lower_price(self) -> None:
        ladder = _make_ladder([14.99, 19.99])
        rules = [SnapRule(step=5.0, offset=-0.01, max_drift=0.20)]
        # Exact midpoint between 14.99 and 19.99 is 17.49
        chosen, matched, _, _ = snap_to_ladder(ladder, 17.49, rules)
        self.assertEqual(chosen.price, 14.99)
        self.assertEqual(matched, rules[0])

    def test_floor_and_ceiling_bounds_clamp_target_and_filter_ladder(self) -> None:
        ladder = _make_ladder([99.0, 149.0, 199.0, 249.0, 299.0])
        rules = [SnapRule(step=50.0, offset=-1.0, max_drift=0.09)]

        # Floor clamps target 120 up to min_price 199
        res_floor = compute_ppp_price(
            ladder,
            equalized_price=240.0,
            multiplier=0.50,
            snap_rules=rules,
            min_price=199.0,
        )
        self.assertEqual(res_floor.price_point.price, 199.0)
        self.assertTrue(res_floor.clamped)

        # Ceiling clamps target 280 down to max_price 249
        res_ceil = compute_ppp_price(
            ladder,
            equalized_price=560.0,
            multiplier=0.50,
            snap_rules=rules,
            max_price=249.0,
        )
        self.assertEqual(res_ceil.price_point.price, 249.0)
        self.assertTrue(res_ceil.clamped)

    def test_pinned_price_selects_exact_ladder_point(self) -> None:
        ladder = _make_ladder([59.0, 69.0, 79.0, 89.0])
        rules = [SnapRule(step=10.0, offset=-1.0, max_drift=0.09)]
        res = compute_ppp_price(
            ladder,
            equalized_price=199.0,
            multiplier=0.50,
            snap_rules=rules,
            pinned_price=69.0,
        )
        self.assertEqual(res.price_point.price, 69.0)
        self.assertTrue(res.pinned)
        self.assertIsNone(res.matched_rule)

    def test_errors_on_missing_pinned_empty_ladder_or_impossible_bounds(self) -> None:
        ladder = _make_ladder([59.0, 69.0])
        with self.assertRaisesRegex(LadderError, "Pinned price 75.0 not found"):
            snap_to_ladder(ladder, 65.0, [], pinned_price=75.0)

        with self.assertRaisesRegex(LadderError, "Apple price ladder is empty"):
            snap_to_ladder([], 65.0, [])

        with self.assertRaisesRegex(LadderError, "No Apple price points within bounds"):
            snap_to_ladder(ladder, 65.0, [], min_price=100.0, max_price=200.0)

    def test_currency_formatting_and_raw_price_str(self) -> None:
        self.assertEqual(format_price(299.0, "INR"), "299")
        self.assertEqual(format_price(49000.0, "IDR"), "49,000")
        self.assertEqual(format_price(19.90, "BRL"), "19.90")
        self.assertEqual(format_price(5.0, "USD"), "5.00")
        self.assertEqual(raw_price_str(299.0), "299")
        self.assertEqual(raw_price_str(19.90), "19.9")
        self.assertEqual(raw_price_str(5.99), "5.99")


if __name__ == "__main__":
    unittest.main()
