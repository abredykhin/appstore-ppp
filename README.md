# appstore-ppp

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](#installation)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0-34d399?style=flat-square)](#installation)
[![App Store Connect](https://img.shields.io/badge/App%20Store-175%20Storefronts-0D96F6?style=flat-square&logo=apple&logoColor=white)](#how-it-works)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue?style=flat-square)](LICENSE)

**Dynamic Purchasing Power Parity (PPP) pricing for App Store Connect subscriptions and one-time IAPs, without breaking Apple's automatic equalization on the other 150+ storefronts.**

![appstore-ppp dry-run diff and price ladder](docs/assets/hero.png)

## 🌍 Why manual App Store PPP breaks

Setting localized pricing by hand across 175 App Store storefronts fails in three predictable ways:

1. **Hardcoded price tables rot.** Apple periodically reprices currencies for FX and tax changes. A hardcoded INR or BRL price drifts out of band, or disappears from Apple's valid price-point ladder altogether.
2. **Subscriptions require idempotent diffs.** Re-importing every territory on every run creates noisy scheduled price changes across 175 storefronts when only 3 territories actually changed.
3. **The IAP schedule trap.** App Store Connect's in-app purchase pricing API replaces the entire manual schedule on every `create` call. Pushing one PPP territory at a time wipes out every previous manual territory; pushing all 175 territories manually disables Apple's automatic FX equalization on the ~154 Tier 1 storefronts you never wanted to manage by hand.

`appstore-ppp` solves all three:

- Reads Apple's live equalized local price for your base storefront (for example `USA`) and fetches each target territory's real price ladder.
- Multiplies `equalized_local * tier_multiplier` and snaps to the cleanest psychological price point on Apple's ladder (`49`/`99` in INR, `.90` in BRL, `.99` in PLN, `x9,000` in IDR/VND), with optional floor/ceiling bounds and exact pinned overrides.
- Imports subscription updates via idempotent CSV diffs, skipping territories that already match. Pass `--sync-base` only when hiking a base USD price so `USA` and all Apple-equalized Tier 1 storefronts update together.
- Submits one-time IAP updates in a single atomic schedule call containing `USA` plus your configured PPP territories, leaving the remaining ~154 storefronts on Apple automatic equalization.

## 🧱 How it works

```text
  pricing-schedule.json
          |
          v
  +-----------------------+     asc price-points     +------------------------+
  |  appstore-ppp config  | -----------------------> |  App Store Connect API |
  |  (tiers + snap rules) | <----------------------- |  (equalizations +      |
  +-----------------------+   per-territory ladders  |   territory ladders)   |
          |                                          +------------------------+
          v
  +-----------------------+
  |  ladder.py snapper    |  equalized_local * multiplier -> clean Apple point
  +-----------------------+
          |
          +-------------------------------+
          |                               |
          v                               v
  [Subscriptions]                 [Non-Consumable IAPs]
  Idempotent CSV diff             Single atomic schedule call:
  (skip unchanged rows;           --base-territory USA
   --sync-base for hikes)         --prices "USA,PPP_1,...,PPP_N"
                                  (other ~154 storefronts stay auto-equalized)
```

## 📋 Requirements

- Python 3.10+ (zero third-party runtime dependencies)
- [`asc` CLI](https://github.com/rudrankriyam/App-Store-Connect-CLI) installed and authenticated against App Store Connect

## 📦 Installation

Install with `pipx`:

```bash
pipx install git+https://github.com/abredykhin/appstore-ppp.git
```

Run directly with `uvx`:

```bash
uvx --from git+https://github.com/abredykhin/appstore-ppp.git appstore-ppp --help
```

Or install with `pip`:

```bash
pip install git+https://github.com/abredykhin/appstore-ppp.git
```

For local development from a clone:

```bash
git clone https://github.com/abredykhin/appstore-ppp.git
cd appstore-ppp
pip install -e .
```

## ⚡ Quick start

Generate a starter schedule backed by the bundled 20-territory PPP presets (Tier 2 at 0.65x, Tier 3 at 0.50x) and validate it:

```bash
appstore-ppp init --output pricing-schedule.json --app example-app --bundle-prefix com.example.app
appstore-ppp validate --config pricing-schedule.json
```

### Sample config (`examples/pricing-schedule.example.json`)

Set `"useDefaultPresets": true` to inherit the bundled 20-territory tiers and currency snap rules, overriding only what you need:

```json
{
  "schemaVersion": 1,
  "baseTerritory": "USA",
  "useDefaultPresets": true,
  "territories": {
    "THA": {
      "pinnedPrices": {
        "subscription:5.99": 99.0
      }
    }
  },
  "products": [
    {
      "app": "example-app",
      "name": "Pro Annual",
      "kind": "subscription",
      "appId": "6400000001",
      "ascId": "6400000101",
      "productId": "com.example.app.pro.annual",
      "period": "ONE_YEAR",
      "basePrice": "5.99"
    },
    {
      "app": "example-app",
      "name": "Pro Lifetime",
      "kind": "iap",
      "appId": "6400000001",
      "ascId": "6400000201",
      "productId": "com.example.app.pro.lifetime",
      "basePrice": "12.99"
    }
  ]
}
```

## 🛠️ CLI usage

### Preview diff against live App Store Connect prices

```bash
appstore-ppp plan --config pricing-schedule.json
```

```text
=== example-app | Pro Annual (Subscription 6400000101) | Base USA 5.99 ===
TER  TIER   CUR     APPLE EQ   PPP PRICE   DISC STATUS
------------------------------------------------------------------------------
BRA  tier2  BRL        34.90       24.90   -29% UNCHANGED
IND  tier3  INR          599         299   -50% UPDATE (349 -> 299)
UKR  tier3  USD         5.99        2.99   -50% NEW [pinned]
```

Pass `--format markdown` or `--format json` for CI logs and PR comments.

### Validate imports and payloads with `--dry-run`

```bash
appstore-ppp apply --config pricing-schedule.json --dry-run
```

`--dry-run` generates the subscription CSV, runs `asc subscriptions pricing prices import --dry-run`, and prints the exact atomic IAP schedule payload without mutating App Store Connect.

### Apply live changes

```bash
appstore-ppp apply --config pricing-schedule.json
```

When raising a base USD price on a subscription, pass `--sync-base --preserve-existing` so `USA` and all Apple-equalized Tier 1 storefronts update while existing subscribers keep their current rate:

```bash
appstore-ppp apply --config pricing-schedule.json --kind subscription --sync-base --preserve-existing --start-date 2026-06-01
```

### Export a Markdown price matrix

```bash
appstore-ppp export-table --config pricing-schedule.json --output PRICING.md
```

Sample output:

| Territory | Country | Tier | Currency | Pro Annual (Sub $5.99) | Pro Lifetime (IAP $12.99) |
| :--- | :--- | :--- | :--- | ---: | ---: |
| `USA` | Base Storefront | Tier 1 (1.00x) | USD | `$5.99` | `$12.99` |
| `BRA` | Brazil | tier2 (0.65x) | BRL | `24.90` (-29%) | `49.90` (-33%) |
| `IND` | India | tier3 (0.50x) | INR | `299` (-50%) | `649` (-50%) |
| `UKR` | Ukraine | tier3 (0.50x) | USD | `$2.99` (-50%) | `$6.49` (-50%) |

If `--output` points to an existing Markdown file containing `<!-- APPSTORE_PPP_START -->` and `<!-- APPSTORE_PPP_END -->`, only the table between those markers is replaced. Pass `--mode diff` to export per-product diff tables instead of the compact matrix.

## 📖 Commands reference

| Command | Purpose |
| :--- | :--- |
| `appstore-ppp init` | Write a starter JSON pricing schedule with default tiers and snap rules |
| `appstore-ppp validate --config <file>` | Validate schema, tiers, territory snap rules, bounds, and product IDs |
| `appstore-ppp plan --config <file>` | Compute snapped PPP prices and show diff vs current ASC prices (`text`, `markdown`, `json`) |
| `appstore-ppp apply --config <file>` | Push idempotent subscription CSV diffs and atomic IAP schedules (`--dry-run`, `--sync-base`, `--start-date`, `--preserve-existing`) |
| `appstore-ppp export-table --config <file>` | Render a Markdown price matrix (`--mode matrix`) or per-product diff (`--mode diff`) |

## 🧪 Running tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## 📄 License

MIT. See [LICENSE](LICENSE).
