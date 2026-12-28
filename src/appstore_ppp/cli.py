"""Command-line interface for appstore-ppp."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, List, Optional, Sequence, TextIO

from appstore_ppp import __version__
from appstore_ppp.asc_client import AscClient, AscCommandError, PricePointCache, ProductPlan
from appstore_ppp.config import ConfigError, PricingConfig, build_starter_config, load_config
from appstore_ppp.ladder import LadderError
from appstore_ppp.report import (
    plan_to_dict,
    render_markdown_diff_table,
    render_markdown_matrix,
    render_terminal_plan,
    update_markdown_file,
)


def _add_filter_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config",
        type=Path,
        required=True,
        help="Path to PPP pricing schedule JSON file",
    )
    parser.add_argument("--app", type=str, default=None, help="Filter by app slug")
    parser.add_argument(
        "--product",
        type=str,
        default=None,
        help="Filter by productId or App Store Connect ascId",
    )
    parser.add_argument(
        "--kind",
        choices=["subscription", "iap", "all"],
        default="all",
        help="Filter by product kind (default: all)",
    )
    parser.add_argument(
        "--refresh-cache",
        action="store_true",
        help="Bypass cached Apple price ladders and re-fetch from App Store Connect",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Parallel workers for Apple ladder fetches (default: 4)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="appstore-ppp",
        description="Sync Purchasing Power Parity (PPP) pricing to App Store Connect via asc.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    subparsers = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = subparsers.add_parser(
        "init",
        help="Write a starter PPP pricing schedule JSON config backed by default tiers",
    )
    p_init.add_argument(
        "--output",
        type=Path,
        default=Path("pricing-schedule.json"),
        help="Output config path (default: pricing-schedule.json)",
    )
    p_init.add_argument(
        "--app",
        type=str,
        default="example-app",
        help="App slug for starter product entries (default: example-app)",
    )
    p_init.add_argument(
        "--bundle-prefix",
        type=str,
        default="com.example.app",
        help="Product ID prefix for starter entries (default: com.example.app)",
    )
    p_init.add_argument(
        "--force",
        action="store_true",
        help="Overwrite output file if it already exists",
    )

    # validate
    p_val = subparsers.add_parser("validate", help="Validate a PPP pricing schedule JSON file")
    p_val.add_argument(
        "--config",
        type=Path,
        required=True,
        help="Path to PPP pricing schedule JSON file",
    )

    # plan
    p_plan = subparsers.add_parser(
        "plan",
        help="Compute snapped PPP prices and diff against live App Store Connect prices",
    )
    _add_filter_args(p_plan)
    p_plan.add_argument(
        "--format",
        choices=["text", "markdown", "json"],
        default="text",
        help="Output format (default: text)",
    )
    p_plan.add_argument(
        "--no-live",
        action="store_true",
        help="Skip fetching current App Store Connect prices (all rows shown as NEW)",
    )

    # apply
    p_apply = subparsers.add_parser(
        "apply",
        help="Apply PPP pricing updates to App Store Connect (supports --dry-run)",
    )
    _add_filter_args(p_apply)
    p_apply.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate CSV imports and preview atomic IAP payloads without mutating ASC",
    )
    p_apply.add_argument(
        "--start-date",
        type=str,
        default=None,
        help="Optional YYYY-MM-DD effective start date for price changes",
    )
    p_apply.add_argument(
        "--sync-base",
        action="store_true",
        help="Also push base territory and Apple-equalized Tier 1 prices (use on base price changes)",
    )
    p_apply.add_argument(
        "--preserve-existing",
        action="store_true",
        help="Subscriptions only: preserve current price for existing subscribers",
    )

    # export-table
    p_export = subparsers.add_parser(
        "export-table",
        help="Export a Markdown PPP price matrix or diff table to stdout or a file",
    )
    _add_filter_args(p_export)
    p_export.add_argument(
        "--mode",
        choices=["matrix", "diff"],
        default="matrix",
        help="Table layout: compact multi-product matrix or per-product diff tables (default: matrix)",
    )
    p_export.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Write Markdown to file (updates between APPSTORE_PPP markers if present)",
    )

    return parser


def _select_products(config: PricingConfig, args: argparse.Namespace) -> List[Any]:
    products = config.filter_products(app=args.app, kind=args.kind, product_id=args.product)
    if not products:
        raise ConfigError("No products matched the specified filters")
    return products


def _cmd_init(args: argparse.Namespace, stdout: TextIO, stderr: TextIO) -> int:
    out_path: Path = args.output
    if out_path.exists() and not args.force:
        print(
            f"Error: {out_path} already exists (pass --force to overwrite).",
            file=stderr,
        )
        return 2
    starter = build_starter_config(app_slug=args.app, bundle_prefix=args.bundle_prefix)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(starter, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote starter PPP pricing schedule to {out_path}", file=stdout)
    return 0


def _cmd_validate(args: argparse.Namespace, stdout: TextIO) -> int:
    config = load_config(args.config)
    sub_count = sum(1 for p in config.products if p.kind == "subscription")
    iap_count = sum(1 for p in config.products if p.kind == "iap")
    print(
        f"OK: {args.config} | base={config.base_territory} | "
        f"manual_territories={len(config.manual_territories())} | "
        f"products={len(config.products)} (subscriptions={sub_count}, iaps={iap_count})",
        file=stdout,
    )
    return 0


def _cmd_plan(args: argparse.Namespace, client: AscClient, stdout: TextIO) -> int:
    config = load_config(args.config)
    products = _select_products(config, args)
    plans: List[ProductPlan] = []
    for product in products:
        current_prices = None
        if not args.no_live:
            current_prices, _ = client.fetch_current_prices_for_product(config, product)
        plan = client.compute_product_plan(
            config,
            product,
            current_prices=current_prices,
            refresh=args.refresh_cache,
            workers=args.workers,
        )
        plans.append(plan)

    if args.format == "json":
        print(json.dumps([plan_to_dict(p) for p in plans], indent=2), file=stdout)
    elif args.format == "markdown":
        print("\n\n".join(render_markdown_diff_table(p) for p in plans), file=stdout)
    else:
        print("\n\n".join(render_terminal_plan(p) for p in plans), file=stdout)
    return 0


def _cmd_apply(
    args: argparse.Namespace,
    client: AscClient,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    config = load_config(args.config)
    products = _select_products(config, args)
    dry_run = bool(args.dry_run)
    mode_label = "DRY-RUN" if dry_run else "APPLY"
    summary: List[tuple[str, str, str, int, str]] = []
    had_error = False

    for product in products:
        try:
            current_prices, current_iap = client.fetch_current_prices_for_product(config, product)
            plan = client.compute_product_plan(
                config,
                product,
                current_prices=current_prices,
                refresh=args.refresh_cache,
                workers=args.workers,
            )
            print(render_terminal_plan(plan), file=stdout)
            if product.kind == "subscription":
                batch = client.build_subscription_csv_batch(
                    plan,
                    current_prices,
                    sync_base=args.sync_base,
                    preserve_existing=args.preserve_existing,
                    refresh=args.refresh_cache,
                )
                res = client.import_subscription_batch(
                    product.asc_id,
                    batch,
                    dry_run=dry_run,
                    start_date=args.start_date,
                )
            else:
                assert current_iap is not None
                schedule = client.build_atomic_iap_schedule(
                    plan,
                    current_iap,
                    start_date=args.start_date,
                    sync_base=args.sync_base,
                )
                res = client.apply_iap_schedule(product.asc_id, schedule, dry_run=dry_run)

            status = str(res["status"])
            updated = int(res.get("updated", 0))
            print(f"  -> [{mode_label}] {product.name}: {status} (count={updated})\n", file=stdout)
            summary.append((product.app, product.kind, product.asc_id, updated, status))
        except (AscCommandError, LadderError, ValueError) as exc:
            had_error = True
            print(f"  !! ERROR on {product.app} {product.name} ({product.asc_id}): {exc}", file=stderr)
            summary.append((product.app, product.kind, product.asc_id, 0, f"ERROR: {exc}"))

    print("=== RUN SUMMARY ===", file=stdout)
    print(f"{'APP':<16} {'KIND':<13} {'ASC ID':<12} {'COUNT':<6} {'STATUS'}", file=stdout)
    print("-" * 70, file=stdout)
    for app_slug, kind, asc_id, count, status in summary:
        print(f"{app_slug:<16} {kind:<13} {asc_id:<12} {count:<6} {status}", file=stdout)
    return 1 if had_error else 0


def _cmd_export_table(args: argparse.Namespace, client: AscClient, stdout: TextIO) -> int:
    config = load_config(args.config)
    products = _select_products(config, args)
    plans: List[ProductPlan] = []
    for product in products:
        current_prices = None
        if args.mode == "diff":
            current_prices, _ = client.fetch_current_prices_for_product(config, product)
        plans.append(
            client.compute_product_plan(
                config,
                product,
                current_prices=current_prices,
                refresh=args.refresh_cache,
                workers=args.workers,
            )
        )

    if args.mode == "diff":
        markdown = "\n\n".join(render_markdown_diff_table(p) for p in plans)
    else:
        markdown = render_markdown_matrix(config, plans)

    if args.output:
        update_markdown_file(args.output, markdown)
        print(f"Wrote Markdown table to {args.output}", file=stdout)
    else:
        print(markdown, file=stdout)
    return 0


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    client: Optional[AscClient] = None,
    stdout: Optional[TextIO] = None,
    stderr: Optional[TextIO] = None,
) -> int:
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        if args.command == "init":
            return _cmd_init(args, out, err)
        if args.command == "validate":
            return _cmd_validate(args, out)

        asc_client = client if client is not None else AscClient(cache=PricePointCache())
        if args.command == "plan":
            return _cmd_plan(args, asc_client, out)
        if args.command == "apply":
            return _cmd_apply(args, asc_client, out, err)
        if args.command == "export-table":
            return _cmd_export_table(args, asc_client, out)
    except (ConfigError, LadderError, AscCommandError) as exc:
        print(f"Error: {exc}", file=err)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
