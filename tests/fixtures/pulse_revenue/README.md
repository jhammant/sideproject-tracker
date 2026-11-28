# Pulse revenue fixtures

All hosts, products, and amounts are made up.

- `days/2026-11-20.json` models AdSense earnings by site and Stripe receipts by account. Amounts are in minor currency units. It includes a GBP amount with no matching project and a USD payment.
- `days/2026-11-21.json` models the alternate format with amounts already in pounds.
- [The split-account day](../pulse_stripe_split/days/2026-11-20.json) models several projects sharing a Stripe account. Its products cover renewals, one-off payments, refunds and an unattributed payment.
