"""Subprocess adapter for the `asc` CLI, price-ladder caching, and subscription CSV import."""

from __future__ import annotations

import concurrent.futures
import csv
import hashlib
import io
import json
import os
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from appstore_ppp.config import PricingConfig, ProductConfig
from appstore_ppp.ladder import PricePoint, compute_ppp_price, raw_price_str

DEFAULT_CACHE_TTL_SECONDS = 6 * 3600


class AscCommandError(RuntimeError):
    """Raised when an `asc` CLI invocation fails or returns unexpected data."""


CommandRunner = Callable[[List[str], bool], Any]


def default_subprocess_runner(args: List[str], expect_json: bool = True) -> Any:
    """Execute the `asc` CLI binary with retry environment defaults."""
    cmd = ["asc", *args]
    env = os.environ.copy()
    env.setdefault("ASC_MAX_RETRIES", "6")
    env.setdefault("ASC_BASE_DELAY", "2s")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env)
    except FileNotFoundError as exc:
        raise AscCommandError(
            "Could not find `asc` CLI on PATH. Install App Store Connect CLI (`asc`) first."
        ) from exc

    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip()
        raise AscCommandError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{err}")

    if not expect_json:
        return proc.stdout
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise AscCommandError(
            f"Invalid JSON from `{' '.join(cmd)}`: {exc}\nOutput: {proc.stdout[:400]}"
        ) from exc


class PricePointCache:
    """Simple TTL file cache for Apple territory price ladders and equalizations."""

    def __init__(
        self,
        cache_dir: Optional[Path] = None,
        ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
    ) -> None:
        self.cache_dir = cache_dir or (Path(tempfile.gettempdir()) / "appstore-ppp-cache")
        self.ttl_seconds = ttl_seconds

    def _path_for(self, key: str) -> Path:
        safe = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        return self.cache_dir / f"{safe}.json"

    def get(self, key: str, *, refresh: bool = False) -> Optional[Any]:
        if refresh or self.ttl_seconds <= 0:
            return None
        path = self._path_for(key)
        if not path.exists():
            return None
        if time.time() - path.stat().st_mtime > self.ttl_seconds:
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def set(self, key: str, data: Any) -> None:
        if self.ttl_seconds <= 0:
            return
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path = self._path_for(key)
        path.write_text(json.dumps(data), encoding="utf-8")


@dataclass(frozen=True)
class CurrentPrice:
    """Observed live or scheduled price for a territory in App Store Connect."""

    price: float
    start_date: Optional[str] = None
    manual: Optional[bool] = None


@dataclass(frozen=True)
class TerritoryPlanRow:
    """Computed PPP price plan row for a single territory."""

    territory: str
    country_name: str
    tier: str
    currency: str
    multiplier: float
    equalized_price: float
    equalized_raw: str
    target_price: float
    chosen_price: float
    chosen_raw: str
    price_point_id: str
    effective_ratio: float
    discount_pct: float
    pinned: bool
    clamped: bool
    current_price: Optional[float] = None
    current_start_date: Optional[str] = None
    current_is_manual: Optional[bool] = None
    status: str = "NEW"


@dataclass(frozen=True)
class ProductPlan:
    """Full computed PPP price plan for one subscription or IAP."""

    product: ProductConfig
    base_territory: str
    base_price_point: PricePoint
    rows: Tuple[TerritoryPlanRow, ...]


@dataclass(frozen=True)
class SubscriptionCsvRow:
    """Single row in an `asc subscriptions pricing prices import` CSV file."""

    territory: str
    price: str
    price_point_id: str
    preserved: bool

    def to_csv_dict(self) -> Dict[str, str]:
        return {
            "territory": self.territory,
            "price": self.price,
            "price_point_id": self.price_point_id,
            "preserved": "true" if self.preserved else "false",
        }


@dataclass(frozen=True)
class SubscriptionImportBatch:
    """Idempotent subscription CSV batch ready for dry-run or live import."""

    rows: Tuple[SubscriptionCsvRow, ...]
    skipped_territories: Tuple[str, ...]


@dataclass(frozen=True)
class CurrentIapSchedule:
    """Resolved current IAP pricing schedule from App Store Connect."""

    schedule_id: str
    all_prices: Dict[str, CurrentPrice]
    manual_prices: Dict[str, float]


@dataclass(frozen=True)
class AtomicIapSchedule:
    """Single-call atomic IAP schedule preserving Apple auto-equalization on Tier 1."""

    base_territory: str
    manual_territories: Tuple[str, ...]
    entries: Tuple[str, ...]
    prices_arg: str
    unchanged: bool
    start_date: Optional[str] = None


def compute_change_status(
    chosen_price: float,
    current: Optional[CurrentPrice],
    *,
    kind: str,
) -> str:
    """Classify a territory row as NEW, UPDATE, or UNCHANGED."""
    if current is None:
        return "NEW"
    if kind == "iap" and current.manual is False:
        return "NEW"
    if abs(current.price - chosen_price) < 1e-4:
        return "UNCHANGED"
    return "UPDATE"


def render_subscription_csv(rows: Sequence[SubscriptionCsvRow]) -> str:
    """Serialize subscription price rows into the CSV format expected by `asc`."""
    buf = io.StringIO()
    fieldnames = ["territory", "price", "price_point_id", "preserved"]
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(row.to_csv_dict())
    return buf.getvalue()


class AscClient:
    """Typed client wrapper around the `asc` CLI for PPP pricing reads and writes."""

    def __init__(
        self,
        runner: Optional[CommandRunner] = None,
        cache: Optional[PricePointCache] = None,
    ) -> None:
        self._runner: CommandRunner = runner or default_subprocess_runner
        self._cache = cache

    def _run(self, args: List[str], *, expect_json: bool = True) -> Any:
        return self._runner(args, expect_json)

    def _cache_get(self, key: str, *, refresh: bool = False) -> Optional[Any]:
        if self._cache is None:
            return None
        return self._cache.get(key, refresh=refresh)

    def _cache_set(self, key: str, data: Any) -> None:
        if self._cache is not None:
            self._cache.set(key, data)

    def get_base_price_point(
        self,
        kind: str,
        asc_id: str,
        base_territory: str,
        base_price: str,
        *,
        refresh: bool = False,
    ) -> PricePoint:
        """Resolve the base territory price point ID for a subscription or IAP."""
        cache_key = f"base:{kind}:{asc_id}:{base_territory}:{base_price}"
        cached = self._cache_get(cache_key, refresh=refresh)
        if cached:
            return PricePoint(
                price=float(cached["price"]),
                raw_price=str(cached["raw_price"]),
                price_point_id=str(cached["id"]),
            )

        if kind == "subscription":
            args = [
                "subscriptions",
                "pricing",
                "price-points",
                "list",
                "--subscription-id",
                asc_id,
                "--territory",
                base_territory,
                "--price",
                base_price,
                "--paginate",
                "--output",
                "json",
            ]
        elif kind == "iap":
            args = [
                "iap",
                "pricing",
                "price-points",
                "list",
                "--iap-id",
                asc_id,
                "--territory",
                base_territory,
                "--price",
                base_price,
                "--paginate",
                "--output",
                "json",
            ]
        else:
            raise ValueError(f"Unsupported product kind: {kind!r}")

        res = self._run(args)
        data = res.get("data", [])
        if not data:
            raise AscCommandError(
                f"Could not resolve {base_territory} {base_price} price point for {kind} {asc_id}"
            )
        item = data[0]
        raw = str(item["attributes"]["customerPrice"])
        point = PricePoint(price=float(raw), raw_price=raw, price_point_id=str(item["id"]))
        self._cache_set(
            cache_key,
            {"id": point.price_point_id, "price": point.price, "raw_price": point.raw_price},
        )
        return point

    def get_equalizations(
        self,
        kind: str,
        asc_id: str,
        base_price_point_id: str,
        territories: Optional[Sequence[str]] = None,
        *,
        refresh: bool = False,
    ) -> Dict[str, PricePoint]:
        """Fetch Apple's automatically equalized local price points from a base price point."""
        scope = "all" if not territories else ",".join(sorted(territories))
        cache_key = f"eq:{kind}:{asc_id}:{base_price_point_id}:{scope}"
        cached = self._cache_get(cache_key, refresh=refresh)
        if cached:
            return {
                k: PricePoint(price=float(v[0]), raw_price=str(v[1]), price_point_id=str(v[2]))
                for k, v in cached.items()
            }

        if kind == "subscription":
            args = [
                "subscriptions",
                "pricing",
                "price-points",
                "equalizations",
                "--price-point-id",
                base_price_point_id,
                "--include",
                "territory",
                "--paginate",
                "--output",
                "json",
            ]
            if territories:
                args.extend(["--territory", ",".join(territories)])
        elif kind == "iap":
            args = [
                "iap",
                "pricing",
                "price-points",
                "equalizations",
                "--id",
                base_price_point_id,
                "--include",
                "territory",
                "--paginate",
                "--output",
                "json",
            ]
        else:
            raise ValueError(f"Unsupported product kind: {kind!r}")

        res = self._run(args)
        want = set(territories) if territories else None
        out: Dict[str, PricePoint] = {}
        for item in res.get("data", []):
            terr = item["relationships"]["territory"]["data"]["id"]
            if want is not None and terr not in want:
                continue
            raw = str(item["attributes"]["customerPrice"])
            out[terr] = PricePoint(price=float(raw), raw_price=raw, price_point_id=str(item["id"]))

        self._cache_set(
            cache_key,
            {k: [v.price, v.raw_price, v.price_point_id] for k, v in out.items()},
        )
        return out

    def get_territory_ladder(
        self,
        kind: str,
        asc_id: str,
        territory: str,
        *,
        refresh: bool = False,
    ) -> List[PricePoint]:
        """Return deduplicated, ascending positive Apple price points for one territory."""
        cache_key = f"ladder:{kind}:{asc_id}:{territory}"
        cached = self._cache_get(cache_key, refresh=refresh)
        if cached:
            return [
                PricePoint(price=float(p), raw_price=str(r), price_point_id=str(pid))
                for p, r, pid in cached
            ]

        if kind == "subscription":
            args = [
                "subscriptions",
                "pricing",
                "price-points",
                "list",
                "--subscription-id",
                asc_id,
                "--territory",
                territory,
                "--paginate",
                "--output",
                "json",
            ]
        elif kind == "iap":
            args = [
                "iap",
                "pricing",
                "price-points",
                "list",
                "--iap-id",
                asc_id,
                "--territory",
                territory,
                "--paginate",
                "--output",
                "json",
            ]
        else:
            raise ValueError(f"Unsupported product kind: {kind!r}")

        res = self._run(args)
        seen: Dict[float, PricePoint] = {}
        for item in res.get("data", []):
            raw = str(item["attributes"]["customerPrice"])
            val = float(raw)
            if val <= 0:
                continue
            if val not in seen:
                seen[val] = PricePoint(price=val, raw_price=raw, price_point_id=str(item["id"]))

        points = sorted(seen.values(), key=lambda pt: pt.price)
        self._cache_set(cache_key, [[p.price, p.raw_price, p.price_point_id] for p in points])
        return points

    def get_ladders_parallel(
        self,
        kind: str,
        asc_id: str,
        territories: Sequence[str],
        *,
        refresh: bool = False,
        workers: int = 4,
    ) -> Dict[str, List[PricePoint]]:
        """Fetch territory ladders concurrently."""
        if workers <= 1 or len(territories) <= 1:
            return {
                terr: self.get_territory_ladder(kind, asc_id, terr, refresh=refresh)
                for terr in territories
            }
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                terr: pool.submit(self.get_territory_ladder, kind, asc_id, terr, refresh=refresh)
                for terr in territories
            }
            return {terr: fut.result() for terr, fut in futures.items()}

    def get_current_subscription_prices(
        self,
        asc_id: str,
        territories: Sequence[str],
    ) -> Dict[str, CurrentPrice]:
        """Fetch latest active or scheduled subscription prices per territory."""
        res = self._run(
            [
                "subscriptions",
                "pricing",
                "prices",
                "list",
                "--subscription-id",
                asc_id,
                "--territory",
                ",".join(territories),
                "--include",
                "subscriptionPricePoint,territory",
                "--paginate",
                "--output",
                "json",
            ]
        )
        point_prices: Dict[str, float] = {
            str(item["id"]): float(item["attributes"]["customerPrice"])
            for item in res.get("included", [])
            if item.get("type") == "subscriptionPricePoints"
        }
        grouped: Dict[str, List[Tuple[str, float, Optional[str]]]] = {}
        for item in res.get("data", []):
            terr = item["relationships"]["territory"]["data"]["id"]
            pp_id = str(item["relationships"]["subscriptionPricePoint"]["data"]["id"])
            if pp_id not in point_prices:
                continue
            start_date = item.get("attributes", {}).get("startDate")
            sort_key = start_date if start_date else "0000-00-00"
            grouped.setdefault(terr, []).append((sort_key, point_prices[pp_id], start_date))

        latest: Dict[str, CurrentPrice] = {}
        for terr, entries in grouped.items():
            entries.sort(key=lambda entry: entry[0])
            _, price, start_date = entries[-1]
            latest[terr] = CurrentPrice(price=price, start_date=start_date, manual=True)
        return latest

    def compute_product_plan(
        self,
        config: PricingConfig,
        product: ProductConfig,
        *,
        current_prices: Optional[Dict[str, CurrentPrice]] = None,
        refresh: bool = False,
        workers: int = 4,
    ) -> ProductPlan:
        """Fetch Apple ladders and compute snapped PPP prices for one product."""
        ppp_territories = config.manual_territories()
        base_point = self.get_base_price_point(
            product.kind,
            product.asc_id,
            config.base_territory,
            product.base_price,
            refresh=refresh,
        )
        equalizations = self.get_equalizations(
            product.kind,
            product.asc_id,
            base_point.price_point_id,
            ppp_territories,
            refresh=refresh,
        )
        ladders = self.get_ladders_parallel(
            product.kind,
            product.asc_id,
            ppp_territories,
            refresh=refresh,
            workers=workers,
        )

        rows: List[TerritoryPlanRow] = []
        for terr in ppp_territories:
            t_cfg = config.territories[terr]
            tier_cfg = config.tiers[t_cfg.tier]
            if terr not in equalizations:
                raise AscCommandError(
                    f"Missing Apple equalization for {terr} on {product.kind} {product.asc_id}"
                )
            eq_point = equalizations[terr]
            pinned_key = f"{product.kind}:{product.base_price}"
            pinned_val = t_cfg.pinned_prices.get(pinned_key)
            snap = compute_ppp_price(
                ladders[terr],
                equalized_price=eq_point.price,
                multiplier=tier_cfg.multiplier,
                snap_rules=t_cfg.snap_rules,
                pinned_price=pinned_val,
                min_price=t_cfg.min_price,
                max_price=t_cfg.max_price,
            )
            current = current_prices.get(terr) if current_prices is not None else None
            status = compute_change_status(
                snap.price_point.price,
                current,
                kind=product.kind,
            )
            rows.append(
                TerritoryPlanRow(
                    territory=terr,
                    country_name=t_cfg.name,
                    tier=t_cfg.tier,
                    currency=t_cfg.currency,
                    multiplier=tier_cfg.multiplier,
                    equalized_price=eq_point.price,
                    equalized_raw=eq_point.raw_price,
                    target_price=snap.target_price,
                    chosen_price=snap.price_point.price,
                    chosen_raw=snap.price_point.raw_price,
                    price_point_id=snap.price_point.price_point_id,
                    effective_ratio=snap.effective_ratio,
                    discount_pct=snap.discount_pct,
                    pinned=snap.pinned,
                    clamped=snap.clamped,
                    current_price=current.price if current else None,
                    current_start_date=current.start_date if current else None,
                    current_is_manual=current.manual if current else None,
                    status=status,
                )
            )

        return ProductPlan(
            product=product,
            base_territory=config.base_territory,
            base_price_point=base_point,
            rows=tuple(rows),
        )

    def build_subscription_csv_batch(
        self,
        plan: ProductPlan,
        current_prices: Dict[str, CurrentPrice],
        *,
        sync_base: bool = False,
        preserve_existing: bool = False,
        refresh: bool = False,
    ) -> SubscriptionImportBatch:
        """
        Build an idempotent CSV batch for subscription price updates.

        Skips PPP territories whose latest active or scheduled price already matches.
        When `sync_base=True`, also emits the base territory and all non-PPP Apple-equalized
        storefronts so base price changes propagate everywhere.
        """
        if plan.product.kind != "subscription":
            raise ValueError("build_subscription_csv_batch requires a subscription plan")

        rows: List[SubscriptionCsvRow] = []
        skipped: List[str] = []
        ppp_set = {row.territory for row in plan.rows}

        if sync_base:
            all_eq = self.get_equalizations(
                "subscription",
                plan.product.asc_id,
                plan.base_price_point.price_point_id,
                territories=None,
                refresh=refresh,
            )
            rows.append(
                SubscriptionCsvRow(
                    territory=plan.base_territory,
                    price=plan.product.base_price,
                    price_point_id=plan.base_price_point.price_point_id,
                    preserved=preserve_existing,
                )
            )
            for terr in sorted(all_eq):
                if terr in ppp_set or terr == plan.base_territory:
                    continue
                eq_pt = all_eq[terr]
                rows.append(
                    SubscriptionCsvRow(
                        territory=terr,
                        price=raw_price_str(eq_pt.price),
                        price_point_id=eq_pt.price_point_id,
                        preserved=preserve_existing,
                    )
                )

        for row in plan.rows:
            prev = current_prices.get(row.territory)
            if prev is not None and abs(prev.price - row.chosen_price) < 1e-4:
                skipped.append(row.territory)
                continue
            rows.append(
                SubscriptionCsvRow(
                    territory=row.territory,
                    price=raw_price_str(row.chosen_price),
                    price_point_id=row.price_point_id,
                    preserved=preserve_existing,
                )
            )

        return SubscriptionImportBatch(rows=tuple(rows), skipped_territories=tuple(skipped))

    def import_subscription_batch(
        self,
        asc_id: str,
        batch: SubscriptionImportBatch,
        *,
        dry_run: bool = True,
        start_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Run `asc subscriptions pricing prices import` for a prepared CSV batch."""
        if not batch.rows:
            return {
                "status": "unchanged",
                "updated": 0,
                "skipped": len(batch.skipped_territories),
            }

        csv_text = render_subscription_csv(batch.rows)
        with tempfile.NamedTemporaryFile(
            "w", suffix=".csv", delete=False, newline="", encoding="utf-8"
        ) as tmp:
            tmp_path = tmp.name
            tmp.write(csv_text)

        try:
            cmd = [
                "subscriptions",
                "pricing",
                "prices",
                "import",
                "--subscription-id",
                asc_id,
                "--input",
                tmp_path,
                "--continue-on-error=false",
                "--output",
                "json",
            ]
            if start_date:
                cmd.extend(["--start-date", start_date])
            cmd.append("--dry-run" if dry_run else "--confirm")

            res = self._run(cmd)
            if res.get("failed", 0) > 0:
                raise AscCommandError(
                    f"Subscription import reported failures: {json.dumps(res, indent=2)}"
                )
            return {
                "status": "dry_run_ok" if dry_run else "applied",
                "updated": len(batch.rows),
                "skipped": len(batch.skipped_territories),
                "result": res,
            }
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def get_current_iap_schedule(self, asc_id: str) -> CurrentIapSchedule:
        """Fetch resolved IAP prices, separating manual overrides from auto-equalized ones."""
        sched = self._run(
            [
                "iap",
                "pricing",
                "schedules",
                "view",
                "--iap-id",
                asc_id,
                "--output",
                "json",
            ]
        )
        sched_id = sched.get("data", {}).get("id")
        if not sched_id:
            raise AscCommandError(f"Could not find existing IAP schedule ID for {asc_id}")

        resolved = self._run(
            [
                "iap",
                "pricing",
                "schedules",
                "manual-prices",
                "--schedule-id",
                str(sched_id),
                "--resolved",
                "--paginate",
                "--output",
                "json",
            ]
        )
        all_prices: Dict[str, CurrentPrice] = {}
        manual_prices: Dict[str, float] = {}
        for item in resolved.get("prices", []):
            terr = item.get("territory")
            cp = item.get("customerPrice")
            if not terr or cp is None:
                continue
            val = float(cp)
            is_manual = bool(item.get("manual"))
            all_prices[terr] = CurrentPrice(price=val, start_date=None, manual=is_manual)
            if is_manual:
                manual_prices[terr] = val

        return CurrentIapSchedule(
            schedule_id=str(sched_id),
            all_prices=all_prices,
            manual_prices=manual_prices,
        )

    def build_atomic_iap_schedule(
        self,
        plan: ProductPlan,
        current_schedule: CurrentIapSchedule,
        *,
        start_date: Optional[str] = None,
        sync_base: bool = False,
    ) -> AtomicIapSchedule:
        """
        Build a single atomic IAP price schedule payload (`base_territory` + all manual PPP
        territories) so App Store Connect preserves automatic equalization on every other
        storefront and never drops existing manual PPP territories.
        """
        if plan.product.kind != "iap":
            raise ValueError("build_atomic_iap_schedule requires an iap plan")

        desired_manual: Dict[str, float] = {plan.base_territory: plan.base_price_point.price}
        for row in plan.rows:
            desired_manual[row.territory] = row.chosen_price

        already_matches = (
            not start_date
            and not sync_base
            and set(current_schedule.manual_prices.keys()) == set(desired_manual.keys())
            and all(
                abs(current_schedule.manual_prices[t] - desired_manual[t]) < 1e-4
                for t in desired_manual
            )
        )

        suffix = f":{start_date}" if start_date else ""
        entries: List[str] = [f"{plan.base_price_point.price_point_id}{suffix}"]
        manual_territories: List[str] = [plan.base_territory]
        for row in plan.rows:
            entries.append(f"{row.price_point_id}{suffix}")
            manual_territories.append(row.territory)

        return AtomicIapSchedule(
            base_territory=plan.base_territory,
            manual_territories=tuple(manual_territories),
            entries=tuple(entries),
            prices_arg=",".join(entries),
            unchanged=already_matches,
            start_date=start_date,
        )

    def apply_iap_schedule(
        self,
        asc_id: str,
        schedule: AtomicIapSchedule,
        *,
        dry_run: bool = True,
    ) -> Dict[str, Any]:
        """Create a single atomic IAP schedule via `asc iap pricing schedules create`."""
        if schedule.unchanged:
            return {
                "status": "unchanged",
                "updated": 0,
                "manualCount": len(schedule.entries),
            }

        if dry_run:
            return {
                "status": "dry_run_ok",
                "updated": len(schedule.entries),
                "baseTerritory": schedule.base_territory,
                "manualTerritories": list(schedule.manual_territories),
                "pricesArg": schedule.prices_arg,
            }

        res = self._run(
            [
                "iap",
                "pricing",
                "schedules",
                "create",
                "--iap-id",
                asc_id,
                "--base-territory",
                schedule.base_territory,
                "--prices",
                schedule.prices_arg,
                "--output",
                "json",
            ]
        )
        return {
            "status": "applied",
            "updated": len(schedule.entries),
            "scheduleId": res.get("data", {}).get("id"),
        }

    def fetch_current_prices_for_product(
        self,
        config: PricingConfig,
        product: ProductConfig,
    ) -> Tuple[Dict[str, CurrentPrice], Optional[CurrentIapSchedule]]:
        """Fetch live prices for a subscription or IAP from App Store Connect."""
        if product.kind == "subscription":
            return (
                self.get_current_subscription_prices(product.asc_id, config.manual_territories()),
                None,
            )
        schedule = self.get_current_iap_schedule(product.asc_id)
        return schedule.all_prices, schedule
