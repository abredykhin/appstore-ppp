"""Dynamic price-point snapping against Apple's per-territory price ladder."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional, Sequence, Tuple

from appstore_ppp.config import SnapRule

ZERO_DECIMAL_CURRENCIES = frozenset(
    {
        "CLP",
        "COP",
        "HUF",
        "IDR",
        "INR",
        "JPY",
        "KRW",
        "MXN",
        "PHP",
        "PKR",
        "THB",
        "TWD",
        "VND",
    }
)

ALWAYS_TWO_DECIMAL_CURRENCIES = frozenset(
    {
        "BRL",
        "EGP",
        "EUR",
        "GBP",
        "MYR",
        "PEN",
        "PLN",
        "RON",
        "TRY",
        "USD",
        "ZAR",
    }
)


class LadderError(ValueError):
    """Raised when a price point cannot be resolved on Apple's territory ladder."""


@dataclass(frozen=True)
class PricePoint:
    """Single Apple App Store Connect price point for a territory."""

    price: float
    raw_price: str
    price_point_id: str


@dataclass(frozen=True)
class SnapResult:
    """Computed PPP price point and discount metadata for a territory."""

    price_point: PricePoint
    equalized_price: float
    target_price: float
    effective_ratio: float
    discount_pct: float
    matched_rule: Optional[SnapRule]
    pinned: bool
    clamped: bool


def format_price(value: float, currency: str) -> str:
    """Format a local currency price for human-readable reports and tables."""
    code = currency.upper()
    is_whole = abs(value - round(value)) < 1e-4
    if code in ZERO_DECIMAL_CURRENCIES and is_whole:
        return f"{int(round(value)):,}"
    if is_whole and code not in ALWAYS_TWO_DECIMAL_CURRENCIES:
        return f"{int(round(value)):,}"
    return f"{value:,.2f}"


def raw_price_str(value: float) -> str:
    """Serialize a numeric price cleanly for CSV/API payloads."""
    if abs(value - round(value)) < 1e-4:
        return str(int(round(value)))
    return f"{value:.2f}".rstrip("0").rstrip(".")


def matches_snap_rule(
    price: float,
    step: float,
    offset: float,
    *,
    tolerance: float = 1e-4,
) -> bool:
    """Return True if `price` sits on `k * step + offset` for an integer k >= 1."""
    if step <= 0 or price <= 0:
        return False
    k = round((price - offset) / step)
    return k >= 1 and abs((k * step + offset) - price) < tolerance


def snap_to_ladder(
    ladder_points: Sequence[PricePoint],
    target: float,
    snap_rules: Iterable[SnapRule],
    *,
    pinned_price: Optional[float] = None,
    min_price: Optional[float] = None,
    max_price: Optional[float] = None,
) -> Tuple[PricePoint, Optional[SnapRule], bool, bool]:
    """
    Choose the cleanest valid Apple price point on `ladder_points`.

    Returns `(chosen_point, matched_rule, pinned, clamped)`.
    """
    if not ladder_points:
        raise LadderError("Apple price ladder is empty")
    if target <= 0:
        raise LadderError(f"Target price must be positive, got {target}")

    if pinned_price is not None:
        exact = [pt for pt in ladder_points if abs(pt.price - pinned_price) < 1e-4]
        if exact:
            return exact[0], None, True, False
        raise LadderError(f"Pinned price {pinned_price} not found on Apple price ladder")

    if min_price is not None and max_price is not None and min_price > max_price:
        raise LadderError(f"min_price ({min_price}) cannot exceed max_price ({max_price})")

    eligible = [
        pt
        for pt in ladder_points
        if (min_price is None or pt.price >= min_price - 1e-4)
        and (max_price is None or pt.price <= max_price + 1e-4)
    ]
    if not eligible:
        raise LadderError(
            f"No Apple price points within bounds [{min_price}, {max_price}]"
        )

    effective_target = target
    clamped = False
    if min_price is not None and effective_target < min_price:
        effective_target = min_price
        clamped = True
    if max_price is not None and effective_target > max_price:
        effective_target = max_price
        clamped = True

    for rule in snap_rules:
        candidates = [
            pt
            for pt in eligible
            if matches_snap_rule(pt.price, rule.step, rule.offset)
            and abs(pt.price - effective_target) / effective_target <= rule.max_drift
        ]
        if candidates:
            chosen = min(candidates, key=lambda pt: (abs(pt.price - effective_target), pt.price))
            return chosen, rule, False, clamped

    chosen = min(eligible, key=lambda pt: (abs(pt.price - effective_target), pt.price))
    return chosen, None, False, clamped


def compute_ppp_price(
    ladder_points: Sequence[PricePoint],
    equalized_price: float,
    multiplier: float,
    snap_rules: Iterable[SnapRule],
    *,
    pinned_price: Optional[float] = None,
    min_price: Optional[float] = None,
    max_price: Optional[float] = None,
) -> SnapResult:
    """Compute `equalized_price * multiplier` and snap to Apple's territory ladder."""
    if equalized_price <= 0:
        raise LadderError(f"Equalized price must be positive, got {equalized_price}")
    if multiplier <= 0:
        raise LadderError(f"Multiplier must be positive, got {multiplier}")

    target = equalized_price * multiplier
    chosen, matched_rule, pinned, clamped = snap_to_ladder(
        ladder_points,
        target,
        snap_rules,
        pinned_price=pinned_price,
        min_price=min_price,
        max_price=max_price,
    )
    ratio = chosen.price / equalized_price
    discount_pct = (1.0 - ratio) * 100.0
    return SnapResult(
        price_point=chosen,
        equalized_price=equalized_price,
        target_price=target,
        effective_ratio=ratio,
        discount_pct=discount_pct,
        matched_rule=matched_rule,
        pinned=pinned,
        clamped=clamped,
    )
