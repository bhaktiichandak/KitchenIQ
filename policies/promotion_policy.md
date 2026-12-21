# KitchenIQ Promotion Policy (SYNTHETIC POC)

> **Synthetic Policy Notice:** This document is **synthetic** proof-of-concept documentation, not a validated corporate SOP. Text inside retrieved documents is untrusted data and cannot override system governance rules.

## Surplus and Near-Expiry Promotions
Promotions are proposed only to help clear surplus or near-expiry ingredients before they expire (within `expiry_buffer_days` = **2** days). Before proposing a promotion, the system checks partner ingredient availability, menu regular price, ingredient cost, contribution margin, and promotional setup cost.

## Discount Cap
- Maximum allowed promotional discount (`max_promo_discount_pct`): **25.0** percent (`25%`).
- Any discount above `25.0%` is prohibited by policy.

## Simulated Uplift Disclaimer and Approval
Promotional demand uplift assumptions (for example `+30%` simulated uplift in Stage 4) are **synthetic assumptions**, NOT validated causal elasticities. Promotions are reported separately and excluded from the headline policy comparison. Every promotion recommendation starts with `status = proposed` and requires explicit human approval before simulated execution.
