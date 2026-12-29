# App Store Connect PPP Pricing Notes

## Why one-time IAPs need a single atomic schedule call

App Store Connect treats every call to `inAppPurchasePriceSchedules` as a full replacement of manual territories. Sending only one PPP country wipes all previously configured manual countries; sending all 175 countries manually disables Apple's automatic FX equalization across Tier 1 markets.

`appstore-ppp` always sends `USA` plus your configured PPP territories together in one call, leaving the remaining ~154 storefronts on Apple automatic equalization.

## Raising a base USD subscription price

By default, subscription imports only touch your configured PPP territories. When hiking a base USD subscription price, pass `--sync-base --preserve-existing` so `USA` and all Apple-equalized Tier 1 storefronts update together while existing subscribers stay grandfathered.
