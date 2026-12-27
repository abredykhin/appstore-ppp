"""Configuration loading, bundled PPP presets, and schema validation."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

TERRITORY_CODE_RE = re.compile(r"^[A-Z]{3}$")
CURRENCY_CODE_RE = re.compile(r"^[A-Z]{3}$")
VALID_TIER_MODES = frozenset({"apple_equalized", "manual_ppp"})
VALID_PRODUCT_KINDS = frozenset({"subscription", "iap"})


class ConfigError(ValueError):
    """Raised when a PPP pricing schedule config fails validation."""


@dataclass(frozen=True)
class SnapRule:
    """Psychological price rounding rule applied against Apple's local price ladder."""

    step: float
    offset: float
    max_drift: float


@dataclass(frozen=True)
class TierConfig:
    """PPP discount tier definition."""

    key: str
    label: str
    multiplier: float
    mode: str
    territories: Tuple[str, ...] = ()
    notes: str = ""


@dataclass(frozen=True)
class TerritoryConfig:
    """Per-territory currency, tier membership, bounds, and snap rules."""

    code: str
    name: str
    currency: str
    tier: str
    snap_rules: Tuple[SnapRule, ...] = ()
    min_price: Optional[float] = None
    max_price: Optional[float] = None
    pinned_prices: Dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class ProductConfig:
    """Single App Store Connect subscription or non-consumable IAP."""

    app: str
    name: str
    kind: str
    asc_id: str
    product_id: str
    base_price: str
    period: Optional[str] = None
    app_id: Optional[str] = None


@dataclass(frozen=True)
class PricingConfig:
    """Validated PPP pricing schedule configuration."""

    schema_version: int
    base_territory: str
    tiers: Dict[str, TierConfig]
    territories: Dict[str, TerritoryConfig]
    products: Tuple[ProductConfig, ...]

    def manual_territories(self) -> List[str]:
        """Return all manual PPP territory codes in deterministic tier order."""
        ordered: List[str] = []
        seen: set[str] = set()
        for tier in self.tiers.values():
            if tier.mode != "manual_ppp":
                continue
            for code in tier.territories:
                if code not in seen:
                    seen.add(code)
                    ordered.append(code)
        return ordered

    def filter_products(
        self,
        *,
        app: Optional[str] = None,
        kind: Optional[str] = None,
        product_id: Optional[str] = None,
    ) -> List[ProductConfig]:
        """Filter configured products by app slug, kind, or product identifier."""
        matched: List[ProductConfig] = []
        app_needle = app.strip().lower() if app else None
        pid_needle = product_id.strip().lower() if product_id else None
        for prod in self.products:
            if app_needle and prod.app.lower() != app_needle:
                continue
            if kind and kind != "all" and prod.kind != kind:
                continue
            if pid_needle and prod.product_id.lower() != pid_needle and prod.asc_id != product_id:
                continue
            matched.append(prod)
        return matched


def load_default_presets() -> Dict[str, Any]:
    """Load bundled default PPP tiers and territory snap rules."""
    preset_file = resources.files("appstore_ppp").joinpath("tiers.default.json")
    return json.loads(preset_file.read_text(encoding="utf-8"))


def build_starter_config(
    *,
    app_slug: str = "example-app",
    bundle_prefix: str = "com.example.app",
) -> Dict[str, Any]:
    """Build a complete starter pricing schedule JSON dict using bundled defaults."""
    presets = load_default_presets()
    return {
        "schemaVersion": presets["schemaVersion"],
        "baseTerritory": presets["baseTerritory"],
        "tiers": presets["tiers"],
        "territories": presets["territories"],
        "products": [
            {
                "app": app_slug,
                "name": "Pro Annual",
                "kind": "subscription",
                "ascId": "6400000101",
                "productId": f"{bundle_prefix}.pro.annual",
                "period": "ONE_YEAR",
                "basePrice": "5.99",
            },
            {
                "app": app_slug,
                "name": "Pro Lifetime",
                "kind": "iap",
                "ascId": "6400000201",
                "productId": f"{bundle_prefix}.pro.lifetime",
                "basePrice": "12.99",
            },
        ],
    }


def _require_str(obj: Dict[str, Any], key: str, context: str) -> str:
    val = obj.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ConfigError(f"{context}.{key} must be a non-empty string")
    return val.strip()


def _parse_positive_float(val: Any, context: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ConfigError(f"{context} must be a number")
    fval = float(val)
    if fval <= 0:
        raise ConfigError(f"{context} must be greater than 0")
    return fval


def _normalize_base_price(val: Any, context: str) -> str:
    if isinstance(val, bool):
        raise ConfigError(f"{context} must be a positive price string or number")
    if isinstance(val, (int, float)):
        fval = float(val)
        if fval <= 0:
            raise ConfigError(f"{context} must be greater than 0")
        return f"{fval:.2f}" if fval != int(fval) else str(int(fval))
    if isinstance(val, str) and val.strip():
        raw = val.strip()
        try:
            fval = float(raw)
        except ValueError as exc:
            raise ConfigError(f"{context} is not a valid numeric price: {raw!r}") from exc
        if fval <= 0:
            raise ConfigError(f"{context} must be greater than 0")
        return raw
    raise ConfigError(f"{context} must be a positive price string or number")


def _parse_snap_rules(raw_rules: Any, context: str) -> Tuple[SnapRule, ...]:
    if raw_rules is None:
        return ()
    if not isinstance(raw_rules, list):
        raise ConfigError(f"{context}.snapRules must be a list")
    rules: List[SnapRule] = []
    for idx, item in enumerate(raw_rules):
        rule_ctx = f"{context}.snapRules[{idx}]"
        if not isinstance(item, dict):
            raise ConfigError(f"{rule_ctx} must be an object")
        step = _parse_positive_float(item.get("step"), f"{rule_ctx}.step")
        raw_offset = item.get("offset", 0.0)
        if isinstance(raw_offset, bool) or not isinstance(raw_offset, (int, float)):
            raise ConfigError(f"{rule_ctx}.offset must be a number")
        raw_drift = item.get("maxDrift")
        if isinstance(raw_drift, bool) or not isinstance(raw_drift, (int, float)):
            raise ConfigError(f"{rule_ctx}.maxDrift must be a number")
        max_drift = float(raw_drift)
        if not (0.0 <= max_drift <= 1.0):
            raise ConfigError(f"{rule_ctx}.maxDrift must be between 0.0 and 1.0")
        rules.append(SnapRule(step=step, offset=float(raw_offset), max_drift=max_drift))
    return tuple(rules)


def _merge_preset_dict(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge_preset_dict(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def parse_config(raw: Dict[str, Any]) -> PricingConfig:
    """Validate and parse a raw JSON config dictionary into a PricingConfig."""
    if not isinstance(raw, dict):
        raise ConfigError("Config root must be a JSON object")

    schema_version = raw.get("schemaVersion", 1)
    if isinstance(schema_version, bool) or schema_version != 1:
        raise ConfigError(f"Unsupported schemaVersion: {schema_version!r} (expected 1)")

    base_territory = raw.get("baseTerritory", "USA")
    if not isinstance(base_territory, str) or not TERRITORY_CODE_RE.match(base_territory):
        raise ConfigError(
            f"baseTerritory must be a 3-letter uppercase ISO territory code, got {base_territory!r}"
        )

    use_defaults = bool(raw.get("useDefaultPresets", False))
    presets: Optional[Dict[str, Any]] = None
    if use_defaults or "tiers" not in raw or "territories" not in raw:
        presets = load_default_presets()

    if "tiers" in raw:
        raw_tiers = (
            _merge_preset_dict(presets["tiers"], raw["tiers"])
            if use_defaults and presets is not None and isinstance(raw["tiers"], dict)
            else raw["tiers"]
        )
    else:
        assert presets is not None
        raw_tiers = presets["tiers"]

    if "territories" in raw:
        raw_territories = (
            _merge_preset_dict(presets["territories"], raw["territories"])
            if use_defaults and presets is not None and isinstance(raw["territories"], dict)
            else raw["territories"]
        )
    else:
        assert presets is not None
        raw_territories = presets["territories"]

    if not isinstance(raw_tiers, dict) or not raw_tiers:
        raise ConfigError("tiers must be a non-empty object")
    if not isinstance(raw_territories, dict):
        raise ConfigError("territories must be an object")

    tiers: Dict[str, TierConfig] = {}
    manual_territory_owners: Dict[str, str] = {}

    for tier_key, t_raw in raw_tiers.items():
        ctx = f"tiers.{tier_key}"
        if not isinstance(t_raw, dict):
            raise ConfigError(f"{ctx} must be an object")
        label = _require_str(t_raw, "label", ctx)
        mode = _require_str(t_raw, "mode", ctx)
        if mode not in VALID_TIER_MODES:
            raise ConfigError(f"{ctx}.mode must be one of {sorted(VALID_TIER_MODES)}, got {mode!r}")
        multiplier = _parse_positive_float(t_raw.get("multiplier"), f"{ctx}.multiplier")
        if multiplier > 2.0:
            raise ConfigError(f"{ctx}.multiplier must be <= 2.0, got {multiplier}")
        raw_tlist = t_raw.get("territories", [])
        if not isinstance(raw_tlist, list):
            raise ConfigError(f"{ctx}.territories must be a list")
        tlist: List[str] = []
        for idx, code in enumerate(raw_tlist):
            if not isinstance(code, str) or not TERRITORY_CODE_RE.match(code):
                raise ConfigError(f"{ctx}.territories[{idx}] must be a 3-letter uppercase code, got {code!r}")
            if mode == "manual_ppp":
                if code == base_territory:
                    raise ConfigError(
                        f"baseTerritory {base_territory} cannot also be listed in manual PPP tier {tier_key!r}"
                    )
                if code in manual_territory_owners:
                    raise ConfigError(
                        f"Territory {code} appears in multiple manual PPP tiers: "
                        f"{manual_territory_owners[code]!r} and {tier_key!r}"
                    )
                manual_territory_owners[code] = tier_key
            tlist.append(code)
        notes = str(t_raw.get("notes", ""))
        tiers[tier_key] = TierConfig(
            key=tier_key,
            label=label,
            multiplier=multiplier,
            mode=mode,
            territories=tuple(tlist),
            notes=notes,
        )

    if not manual_territory_owners:
        raise ConfigError("At least one manual_ppp tier must define one or more territories")

    territories: Dict[str, TerritoryConfig] = {}
    for code, terr_raw in raw_territories.items():
        ctx = f"territories.{code}"
        if not TERRITORY_CODE_RE.match(code):
            raise ConfigError(f"Territory key {code!r} must be a 3-letter uppercase ISO code")
        if not isinstance(terr_raw, dict):
            raise ConfigError(f"{ctx} must be an object")
        name = _require_str(terr_raw, "name", ctx)
        currency = _require_str(terr_raw, "currency", ctx)
        if not CURRENCY_CODE_RE.match(currency):
            raise ConfigError(f"{ctx}.currency must be a 3-letter uppercase code, got {currency!r}")
        tier_ref = _require_str(terr_raw, "tier", ctx)
        if tier_ref not in tiers:
            raise ConfigError(f"{ctx}.tier references unknown tier {tier_ref!r}")
        snap_rules = _parse_snap_rules(terr_raw.get("snapRules", []), ctx)

        min_price = (
            _parse_positive_float(terr_raw["minPrice"], f"{ctx}.minPrice")
            if terr_raw.get("minPrice") is not None
            else None
        )
        max_price = (
            _parse_positive_float(terr_raw["maxPrice"], f"{ctx}.maxPrice")
            if terr_raw.get("maxPrice") is not None
            else None
        )
        if min_price is not None and max_price is not None and min_price > max_price:
            raise ConfigError(f"{ctx}.minPrice ({min_price}) cannot exceed maxPrice ({max_price})")

        raw_pinned = terr_raw.get("pinnedPrices", {})
        if not isinstance(raw_pinned, dict):
            raise ConfigError(f"{ctx}.pinnedPrices must be an object")
        pinned: Dict[str, float] = {}
        for pkey, pval in raw_pinned.items():
            if not isinstance(pkey, str) or not pkey.strip():
                raise ConfigError(f"{ctx}.pinnedPrices keys must be non-empty strings")
            pinned[pkey.strip()] = _parse_positive_float(pval, f"{ctx}.pinnedPrices[{pkey!r}]")

        territories[code] = TerritoryConfig(
            code=code,
            name=name,
            currency=currency,
            tier=tier_ref,
            snap_rules=snap_rules,
            min_price=min_price,
            max_price=max_price,
            pinned_prices=pinned,
        )

    for code, owner_tier in manual_territory_owners.items():
        if code not in territories:
            raise ConfigError(f"Territory {code} listed in tier {owner_tier!r} is missing from territories")
        if territories[code].tier != owner_tier:
            raise ConfigError(
                f"Territory {code} is listed under tier {owner_tier!r} but territories.{code}.tier "
                f"is {territories[code].tier!r}"
            )

    raw_products = raw.get("products")
    if not isinstance(raw_products, list) or not raw_products:
        raise ConfigError("products must be a non-empty list")

    products: List[ProductConfig] = []
    seen_asc_ids: set[Tuple[str, str]] = set()
    for idx, p_raw in enumerate(raw_products):
        ctx = f"products[{idx}]"
        if not isinstance(p_raw, dict):
            raise ConfigError(f"{ctx} must be an object")
        app = _require_str(p_raw, "app", ctx)
        kind = _require_str(p_raw, "kind", ctx)
        if kind not in VALID_PRODUCT_KINDS:
            raise ConfigError(f"{ctx}.kind must be one of {sorted(VALID_PRODUCT_KINDS)}, got {kind!r}")
        asc_id = _require_str(p_raw, "ascId", ctx)
        product_id = _require_str(p_raw, "productId", ctx)
        name = str(p_raw.get("name") or product_id).strip()
        if not name:
            raise ConfigError(f"{ctx}.name must be a non-empty string")
        base_price = _normalize_base_price(p_raw.get("basePrice"), f"{ctx}.basePrice")
        period = p_raw.get("period")
        if period is not None and (not isinstance(period, str) or not period.strip()):
            raise ConfigError(f"{ctx}.period must be a non-empty string when provided")
        app_id = p_raw.get("appId")
        if app_id is not None and (not isinstance(app_id, str) or not app_id.strip()):
            raise ConfigError(f"{ctx}.appId must be a non-empty string when provided")

        dedup_key = (kind, asc_id)
        if dedup_key in seen_asc_ids:
            raise ConfigError(f"Duplicate product entry for ({kind}, ascId={asc_id})")
        seen_asc_ids.add(dedup_key)

        products.append(
            ProductConfig(
                app=app,
                name=name,
                kind=kind,
                asc_id=asc_id,
                product_id=product_id,
                base_price=base_price,
                period=period.strip() if period else None,
                app_id=app_id.strip() if app_id else None,
            )
        )

    return PricingConfig(
        schema_version=schema_version,
        base_territory=base_territory,
        tiers=tiers,
        territories=territories,
        products=tuple(products),
    )


def load_config(path: Path | str) -> PricingConfig:
    """Read, parse, and validate a JSON PPP pricing schedule file."""
    cfg_path = Path(path)
    if not cfg_path.exists():
        raise ConfigError(f"Config file not found: {cfg_path}")
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Invalid JSON in {cfg_path}: {exc}") from exc
    return parse_config(raw)
