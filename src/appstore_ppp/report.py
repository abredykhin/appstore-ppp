"""Terminal diff tables, Markdown price matrices, and JSON serialization."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Sequence

from appstore_ppp.asc_client import ProductPlan, TerritoryPlanRow
from appstore_ppp.config import PricingConfig
from appstore_ppp.ladder import format_price

TABLE_START_MARKER = "<!-- APPSTORE_PPP_START -->"
TABLE_END_MARKER = "<!-- APPSTORE_PPP_END -->"


def _format_status_detail(row: TerritoryPlanRow) -> str:
    status = row.status
    if status == "UPDATE" and row.current_price is not None:
        prev_str = format_price(row.current_price, row.currency)
        next_str = format_price(row.chosen_price, row.currency)
        status = f"UPDATE ({prev_str} -> {next_str})"
    elif status == "UNCHANGED" and row.current_start_date:
        status = f"UNCHANGED ({row.current_start_date})"
    tags: List[str] = []
    if row.pinned:
        tags.append("pinned")
    if row.clamped:
        tags.append("clamped")
    if tags:
        status = f"{status} [{', '.join(tags)}]"
    return status


def _format_discount(discount_pct: float) -> str:
    rounded = round(discount_pct)
    if rounded > 0:
        return f"-{rounded}%"
    if rounded < 0:
        return f"+{abs(rounded)}%"
    return "0%"


def render_terminal_plan(plan: ProductPlan) -> str:
    """Render an aligned terminal preview table for one product plan."""
    kind_label = "Subscription" if plan.product.kind == "subscription" else "IAP"
    header = (
        f"=== {plan.product.app} | {plan.product.name} ({kind_label} {plan.product.asc_id}) "
        f"| Base {plan.base_territory} {plan.product.base_price} ==="
    )
    cols = (
        f"{'TER':<4} {'TIER':<6} {'CUR':<4} {'APPLE EQ':>11} "
        f"{'PPP PRICE':>11} {'DISC':>6} {'STATUS'}"
    )
    sep = "-" * 78
    lines = [header, cols, sep]
    for row in plan.rows:
        eq_s = format_price(row.equalized_price, row.currency)
        ppp_s = format_price(row.chosen_price, row.currency)
        disc_s = _format_discount(row.discount_pct)
        status_s = _format_status_detail(row)
        lines.append(
            f"{row.territory:<4} {row.tier:<6} {row.currency:<4} {eq_s:>11} "
            f"{ppp_s:>11} {disc_s:>6} {status_s}"
        )
    return "\n".join(lines)


def render_markdown_diff_table(plan: ProductPlan) -> str:
    """Render a clean Markdown diff table for a single product plan."""
    kind_label = "Subscription" if plan.product.kind == "subscription" else "IAP"
    title = (
        f"### {plan.product.app} / {plan.product.name} "
        f"(`{plan.product.product_id}`, {kind_label}, base {plan.base_territory} {plan.product.base_price})"
    )
    lines = [
        title,
        "",
        "| Territory | Country | Currency | Apple Equalized | PPP Price | Discount | Status |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | :--- |",
    ]
    for row in plan.rows:
        eq_s = format_price(row.equalized_price, row.currency)
        ppp_s = format_price(row.chosen_price, row.currency)
        if row.currency == "USD":
            eq_s = f"${eq_s}"
            ppp_s = f"${ppp_s}"
        disc_s = _format_discount(row.discount_pct)
        status_s = _format_status_detail(row)
        lines.append(
            f"| `{row.territory}` | {row.country_name} | {row.currency} | "
            f"{eq_s} | `{ppp_s}` | {disc_s} | {status_s} |"
        )
    return "\n".join(lines)


def render_markdown_matrix(config: PricingConfig, plans: Sequence[ProductPlan]) -> str:
    """Render a multi-product Markdown price matrix across all configured PPP territories."""
    if not plans:
        return ""

    col_headers: List[str] = []
    by_product: List[Dict[str, TerritoryPlanRow]] = []
    base_cells: List[str] = []

    for plan in plans:
        kind_short = "Sub" if plan.product.kind == "subscription" else "IAP"
        col_headers.append(f"{plan.product.name} ({kind_short} ${plan.product.base_price})")
        by_product.append({row.territory: row for row in plan.rows})
        base_cells.append(f"`${plan.product.base_price}`")

    header = "| Territory | Country | Tier | Currency | " + " | ".join(col_headers) + " |"
    sep = "| :--- | :--- | :--- | :--- | " + " | ".join("---:" for _ in col_headers) + " |"
    lines = [
        header,
        sep,
        f"| `{config.base_territory}` | Base Storefront | Tier 1 (1.00x) | USD | "
        + " | ".join(base_cells)
        + " |",
    ]

    for terr in config.manual_territories():
        t_cfg = config.territories[terr]
        tier_cfg = config.tiers[t_cfg.tier]
        tier_lbl = f"{tier_cfg.key} ({tier_cfg.multiplier:.2f}x)"
        cur = t_cfg.currency
        cells: List[str] = []
        for row_map in by_product:
            row = row_map.get(terr)
            if row is None:
                cells.append("n/a")
                continue
            ppp_s = format_price(row.chosen_price, cur)
            disc_s = _format_discount(row.discount_pct)
            if cur == "USD":
                cells.append(f"`${ppp_s}` ({disc_s})")
            else:
                cells.append(f"`{ppp_s}` ({disc_s})")
        lines.append(
            f"| `{terr}` | {t_cfg.name} | {tier_lbl} | {cur} | " + " | ".join(cells) + " |"
        )

    return "\n".join(lines)


def plan_to_dict(plan: ProductPlan) -> Dict[str, Any]:
    """Convert a ProductPlan into a JSON-serializable dictionary."""
    return {
        "app": plan.product.app,
        "name": plan.product.name,
        "kind": plan.product.kind,
        "ascId": plan.product.asc_id,
        "productId": plan.product.product_id,
        "baseTerritory": plan.base_territory,
        "basePrice": plan.product.base_price,
        "basePricePointId": plan.base_price_point.price_point_id,
        "rows": [
            {
                "territory": row.territory,
                "countryName": row.country_name,
                "tier": row.tier,
                "currency": row.currency,
                "multiplier": row.multiplier,
                "equalizedPrice": row.equalized_price,
                "targetPrice": round(row.target_price, 4),
                "chosenPrice": row.chosen_price,
                "pricePointId": row.price_point_id,
                "effectiveRatio": round(row.effective_ratio, 4),
                "discountPct": round(row.discount_pct, 2),
                "pinned": row.pinned,
                "clamped": row.clamped,
                "currentPrice": row.current_price,
                "status": row.status,
            }
            for row in plan.rows
        ],
    }


def update_markdown_file(
    doc_path: Path | str,
    markdown: str,
    *,
    start_marker: str = TABLE_START_MARKER,
    end_marker: str = TABLE_END_MARKER,
) -> None:
    """
    Write `markdown` to `doc_path`.

    If `doc_path` already exists and contains `start_marker` / `end_marker`, replaces only
    the block between markers. Otherwise writes `markdown` directly to `doc_path`.
    """
    path = Path(doc_path)
    if path.exists():
        content = path.read_text(encoding="utf-8")
        pattern = re.compile(
            re.escape(start_marker) + r".*?" + re.escape(end_marker),
            flags=re.DOTALL,
        )
        if pattern.search(content):
            replacement = f"{start_marker}\n{markdown}\n{end_marker}"
            path.write_text(pattern.sub(replacement, content, count=1), encoding="utf-8")
            return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(markdown.rstrip() + "\n", encoding="utf-8")
