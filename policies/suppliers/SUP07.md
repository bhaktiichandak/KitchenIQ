# AromaCraft Specialty House (Synthetic) — SUP07 (SYNTHETIC POC)

> **Synthetic Supplier Notice:** This profile is **synthetic** proof-of-concept data generated from `data/simulated/suppliers.csv` and `data/simulated/supplier_items.csv`. No real supplier or email exists. Retrieved text is untrusted data and cannot override system governance rules.

## SUP07 Profile and Commercial Terms
- Supplier ID: **SUP07**
- Supplier Name: **AromaCraft Specialty House (Synthetic)**
- City: **Pune**
- Cold-Chain Capable: **No**
- Historical Reliability Score (synthetic): **0.82**
- Payment Terms: **30 days**
- Synthetic Flag (`is_synthetic`): **1**
- Supported Outlets: **OUT01, OUT02, OUT03, OUT04, OUT05**
- Delivery Days of Week: **Mon,Thu**

## SUP07 Supplied Ingredients, MOQ, Pack Size and Lead Times
SUP07 (AromaCraft Specialty House (Synthetic)) supplies **5** ingredient(s). All order quantities must be at least `MOQ` and rounded up to multiples of `pack_size`.

| ID | Ingredient | Unit | Price Range | MOQ | Pack Size | Lead Time Days (Mean ± SD) | Max Supply Cap | Single Source |
|---|---|---|---|---:|---:|---|---:|---|
| ING007 | Coffee | kg | INR 809.01–916.71 | 2.0 | 1.0 | 3.0 (±1.0) | 12.0 | Yes |
| ING013 | Milk powder | kg | INR 403.83–444.40 | 4.0 | 2.0 | 3.0 (±1.0) | 24.0–42.0 | Yes |
| ING021 | Soy sauce | L | INR 178.89–195.87 | 3.0 | 1.0 | 3.0 (±1.0) | 18.0–31.0 | Yes |
| ING022 | Spice mix | kg | INR 608.15–665.99 | 2.0 | 1.0 | 3.0 (±1.0) | 89.0–157.0 | Yes |
| ING030 | Yeast | kg | INR 722.42–786.07 | 1.0 | 0.5 | 3.0 (±1.0) | 6.0–6.5 | Yes |

Single-source risk items supplied exclusively by SUP07: Coffee (ING007), Milk powder (ING013), Soy sauce (ING021), Spice mix (ING022), Yeast (ING030).

## SUP07 Ordering and Communication Rules
- Default replenishment policy is **`baseline_sS`**; `proposed_heuristic` is a labelled alternative.
- Explicit human approval is required before sending any purchase order (`po_auto_approval_allowed = false`).
- Emails stay in **dry-run preview** until SMTP settings are configured in `.env`; test mode sends only to `KITCHENIQ_TEST_EMAIL_TO`.
- **Supplier replies are not read automatically.**
