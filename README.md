# appstore-ppp

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](#installation)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0-34d399?style=flat-square)](#installation)
[![App Store Connect](https://img.shields.io/badge/App%20Store-175%20Storefronts-0D96F6?style=flat-square&logo=apple&logoColor=white)](#how-it-works)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue?style=flat-square)](LICENSE)

**Dynamic Purchasing Power Parity (PPP) pricing for App Store Connect subscriptions and one-time IAPs, without breaking Apple's automatic equalization on the other 150+ storefronts.**

![appstore-ppp dry-run diff and price ladder](docs/assets/hero.png)

## 🌍 Why manual App Store PPP breaks

Setting localized pricing by hand across 175 App Store storefronts breaks in three ways: hardcoded currency tables drift when Apple reprices FX/tax tiers, re-importing every territory creates unnecessary scheduled changes, and pushing one-time IAP territories one at a time wipes out previous manual overrides or disables automatic equalization across Tier 1 storefronts.

## 📦 Install

Requires Python 3.10+ (standard library only):

```bash
git clone https://github.com/abredykhin/appstore-ppp.git
cd appstore-ppp
pip install -e .
```

## ⚙️ Configuration

See [examples/pricing-schedule.example.json](examples/pricing-schedule.example.json) for a multi-tier schedule covering an annual subscription and a lifetime non-consumable IAP backed by the bundled 20-territory PPP preset table.

Run tests:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## 📄 License

MIT
