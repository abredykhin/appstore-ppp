# appstore-ppp

Zero-dependency Python CLI for syncing Purchasing Power Parity (PPP) prices across App Store Connect subscriptions and one-time in-app purchases.

It computes local prices dynamically from Apple's equalized local price times a tier multiplier, snaps each result onto Apple's real per-territory price ladder, and pushes updates through the `asc` CLI without breaking automatic equalization on the remaining 150+ storefronts.

## Why

Setting localized pricing by hand across 175 App Store storefronts breaks in three ways: hardcoded currency tables drift when Apple reprices FX/tax tiers, re-importing every territory creates unnecessary scheduled changes, and pushing one-time IAP territories one at a time wipes out previous manual overrides or disables automatic equalization across Tier 1 storefronts.

## Install

Requires Python 3.10+ (standard library only):

```bash
git clone https://github.com/abredykhin/appstore-ppp.git
cd appstore-ppp
pip install -e .
```

## Configuration

See [examples/pricing-schedule.example.json](examples/pricing-schedule.example.json) for a multi-tier schedule covering an annual subscription and a lifetime non-consumable IAP backed by the bundled 20-territory PPP preset table.

Run tests:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## License

MIT
