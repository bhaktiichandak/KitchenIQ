# KitchenIQ Stage 4 — Optimization & Recommendation Assumptions and Results

> **Disclaimers:**
> - **Simulation on synthetic data:** All costs, savings, stock-out probabilities, and benefits are **simulated on synthetic data** — NOT validated real-world financial results.
> - **Historical backtest replay:** Covers the 4 retrospective origins (`2025-11-30`, `2025-12-07`, `2025-12-14`, `2025-12-21`) and `2025-12-01`–`2025-12-28` only.
> - **Forecast caveat:** Upstream menu-item forecasts **use realized weather, so results are optimistic**.
> - **Recipes assumption:** **Recipes in `recipes.csv` are standardized assumptions, not learned from data.**
> - **Unmitigated risk terminology:** Stage 3 stock-out risk is **unmitigated risk** (no new orders, transfers, or promotions during the 7-day horizon).
> - **Governance:** Every recommendation is a validated Pydantic object with **`status = "proposed"`**. **No action was executed.**
> - **Frozen configuration:** `src/optimization/opt_config.py` was committed at **`3b9a1da`** (`2026-12-21 11:55:57 +0530`) **before** writing or running the engine. Zero parameters were changed after seeing results.
> - **Post-Stage-4 evaluation accounting update:** End-of-horizon salvage credit for usable, unexpired ending stock (valued at `default_unit_cost`, applied identically to all 3 policies including initial inventory) was **added in `src/optimization/evaluate.py` AFTER seeing the initial Stage 4 results**. `opt_config.py`, `engine.py`, and all recommendations were **not** changed. Both old (no salvage) and new (with salvage) totals are reported side by side below.

---

## 1. Method Choice & Frozen Economic Formulas

- **Method:** Transparent, deterministic, constraint-aware **priority heuristic** (`src/optimization/engine.py`):
  1. **FEFO Inter-Outlet Transfers** (conservative donor protection `max(p90_7d + safety_stock, 2.5d × daily_p50)`, `<= 60%` surplus share, expiry buffer `> 2d`, cold-chain check, receiver storage room, cost `< 90%` of penalty).
  2. **Supplier Purchase Orders** (transparent weighted score: landed cost `0.40`, lead time vs stock-out date `0.30`, reliability `0.20`, capacity/MOQ fit `0.10`; pack-size rounding, MOQ, supply capacity, weekday delivery schedule, receiver room). Flags unpreventable shortages explicitly as **`escalation` (`not_preventable_by_ordering`)** instead of issuing fake-helpful POs.
  3. **Near-Expiry Promotions** *(reported separately, excluded from headline comparison)* — checks partner ingredient availability, discounted margin, `INR 250` setup cost, and **SIMULATED `+30%` uplift**.
- **Why heuristic (no LP/MILP solver):** On 5 outlets × 31 ingredients with tight per-batch FEFO, discrete pack-size/MOQ, weekday schedules, and cold-chain constraints, a transparent deterministic heuristic requires zero heavy solver dependencies, executes in ~1s per origin, and emits fully auditable per-decision numeric justifications. (MILP could be explored later to jointly optimize multi-day dynamic replenishment across horizons.)
- **Unit stock-out penalty formula (cost-share weighted margin — no double-counting):**
  For each dish $d$ using ingredient $i$:
  $$\text{attributed\_penalty}_{d,i} = \text{unit\_cost}_i \cdot \frac{\text{regular\_price}_d - \text{dish\_ing\_cost}_d}{\text{dish\_ing\_cost}_d}$$
  Averaged across dishes using ingredient $i$, floored at `1.0 × unit_cost_i`. Regular prices are filtered strictly to `date <= origin`.
- **Holding cost:** `0.5%` of `unit_cost` per unit-day (~`18.25%` annualized).
- **Expiry waste cost:** `1.0 × unit_cost` per expired unit.

---

## 2. Primary Variant: `warmup_v2` (Measured Results, CRN)

- **Proposed recommendations generated (`378`, all `status='proposed'`):** `286` `purchase_order`, `74` `escalation` (`not_preventable_by_ordering`), `11` `promotion` *(separate)*, `7` `transfer`.
- **Feasibility breakdown (`620` origin-outlet-ingredient cases):** `258` `no_shortage`, `282` `resolved_by_po`, `74` `not_preventable`, `4` `resolved_by_both`, `2` `resolved_by_transfer`.
- **Unmitigated vs mitigated mean MC stock-out probability:** `0.5883` (`do_nothing` unmitigated) → `0.2317` (`baseline_sS`) → **`0.2261`** (`proposed_heuristic`).

### Primary Evaluation: Realized Planning-Week Demand (CRN Supplier Draws — Old vs New Accounting)
| Policy | SO Freq (%) | Unmet Qty | SL (%) | Holding | Procurement | Transfer | Waste Qty | Waste Cost | Penalty | Ending Unexp Qty | Salvage Credit | **Total (No Salvage)** | **Total (With Salvage)** |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `do_nothing` | `61.33` | `10,392.60` | `66.53` | `41,210.08` | `0.00` | `0.00` | `440.16` | `45,848.54` | `7,132,073.10` | `3,448.87` | `470,891.59` | `7,219,131.72` | `6,748,240.13` |
| `baseline_sS` | **`23.59`** | **`2,660.31`** | **`91.43`** | `77,084.39` | `4,711,619.34` | `0.00` | **`440.21`** | **`45,851.39`** | **`1,892,086.20`** | `16,211.80` | `2,347,989.31` | `6,726,641.32` | `4,378,652.01` |
| `proposed_heuristic` | `24.74` | `2,799.66` | `90.98` | `95,944.89` | `2,644,456.34` | `1,961.63` | `774.12` | `66,554.05` | `1,902,954.56` | `11,114.33` | `1,621,332.82` | **`4,711,871.47`** | **`3,090,538.65`** |

### Secondary Evaluation: Monte Carlo Demand Paths (`n_sims=500`, CRN — Old vs New Accounting)
| Policy | SO Freq (%) | Unmet Qty | SL (%) | Holding | Procurement | Transfer | Waste Qty | Waste Cost | Penalty | Ending Unexp Qty | Salvage Credit | **Total (No Salvage)** | **Total (With Salvage)** |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `do_nothing` | `58.83` | `10,053.00` | `66.96` | `42,363.77` | `0.00` | `0.00` | `474.34` | `52,484.39` | `6,873,699.79` | `3,692.53` | `499,328.71` | `6,968,547.95` | `6,469,219.24` |
| `baseline_sS` | `23.17` | **`2,623.62`** | **`91.38`** | `77,675.56` | `4,635,980.00` | `0.00` | **`474.50`** | **`52,494.78`** | `1,850,693.89` | `16,279.37` | `2,385,329.25` | `6,616,844.23` | `4,231,514.98` |
| `proposed_heuristic` | **`22.61`** | `2,720.86` | `91.06` | `97,596.27` | `2,644,456.34` | `1,961.63` | `819.37` | `73,876.53` | **`1,841,093.14`** | `11,607.72` | `1,702,578.50` | **`4,658,983.91`** | **`2,956,405.41`** |

> **Honest Interpretation & Two Remaining Accounting Observations:**
> 1. **Operational tie/edge to `baseline_sS`:** On realized demand service level (`91.43%` vs `90.98%`), unmet qty (`2,660` vs `2,800`), and expiry waste (`440` vs `774`), **`baseline_sS` slightly outperforms `proposed_heuristic`**.
> 2. **Why `proposed_heuristic` remains lower net cost even WITH salvage:** `baseline_sS` still shows `procurement - salvage = INR 2,363,630` vs `INR 1,023,123` for `proposed_heuristic` because **`baseline_sS` charges full PO cost when orders are placed on days 4–7 even if those orders are still in transit at day 7** (not yet on-hand in `ending_unexpired_qty`), whereas `proposed_heuristic`'s upfront POs mostly land inside days 1–6. Only on-hand usable unexpired stock receives salvage credit here.

### Why Is Expiry Waste Higher Under `proposed_heuristic`? *(Diagnostic Only — No Tuning)*
A deterministic ingredient-by-ingredient trace on `warmup_v2` realized demand isolates **100% of the extra expiry waste to a single perishable ingredient: `ING012` (Milk, shelf life = `4` days)**:
- `ING012` Milk waste: **`27.36 L`** (`baseline_sS`) vs **`403.53 L`** (`proposed_heuristic`) → diff **`+376.16 L`** (deterministic trace; `+333.91` under CRN supplier jitter). Every other ingredient has **`0.00`** difference between the two policies!
- **Cause:** `proposed_heuristic` places **one upfront lump-sum PO** covering the full 7-day shortage plus cycle buffer arriving early in the horizon — exceeding Milk's `4`-day shelf life, so the excess above ~4 days of consumption expires on days 5–6. In contrast, `baseline_sS` places smaller rolling tranches (`target_cycle <= 0.5 × shelf_life = 2d`) only when `IP <= s`, allowing fresh Milk to turn over before expiry.

### Sensitivity Analysis (Old No-Salvage vs New With-Salvage — `warmup_v2` Realized Demand)
| Mult | Policy | Old Total (No Salvage) | Salvage Credit | **New Total (With Salvage)** |
|---:|---|---:|---:|---:|
| **`0.5x`** | `do_nothing` | **`3,653,095.17`** | `470,891.59` | `3,182,203.58` |
| **`0.5x`** | `baseline_sS` | `5,780,598.22` | `2,347,989.31` | `3,432,608.91` |
| **`0.5x`** | `proposed_heuristic` | `3,760,394.19` | `1,621,332.82` | **`2,139,061.37`** |
| **`1.0x`** | `do_nothing` | `7,219,131.72` | `470,891.59` | `6,748,240.13` |
| **`1.0x`** | `baseline_sS` | `6,726,641.32` | `2,347,989.31` | `4,378,652.01` |
| **`1.0x`** | `proposed_heuristic` | **`4,711,871.47`** | `1,621,332.82` | **`3,090,538.65`** |
| **`2.0x`** | `do_nothing` | `14,351,204.82` | `470,891.59` | `13,880,313.24` |
| **`2.0x`** | `baseline_sS` | `8,618,727.52` | `2,347,989.31` | `6,270,738.21` |
| **`2.0x`** | `proposed_heuristic` | **`6,614,826.03`** | `1,621,332.82` | **`4,993,493.21`** |

- **Old (no salvage) ranking:** `0.5x`: `do_nothing < proposed < baseline` | `1.0x/2.0x`: `proposed < baseline < do_nothing` (**changed? YES**)
- **New (with salvage) ranking:** `0.5x`: `proposed < do_nothing < baseline` | `1.0x/2.0x`: `proposed < baseline < do_nothing` (**changed? YES** — `do_nothing` and `baseline_sS` swap between `0.5x` and `1.0x`, while `proposed_heuristic` is #1 across all three!)

### Promotions Section (`warmup_v2` — **EXCLUDED** from Headline Comparison)
- `11` proposed promotions (`SIMULATED +30% uplift`, `15%` discount, `INR 250` setup cost each).
- Total at-risk waste targeted: `19.96` kg/L | Setup cost: `INR 2,750.00` | Simulated net benefit: `INR 13,988.72`.
- Kept strictly separate from baseline comparison because uplift is an unvalidated simulation assumption.

---

## 3. Secondary Variant: `stress_test_v1` (Reported Separately)

- **Proposed recommendations (`461`):** `396` `purchase_order`, `46` `escalation`, `11` `transfer`, `8` `promotion`.
- **Feasibility (`620`):** `178` `no_shortage`, `385` `resolved_by_po`, `46` `not_preventable`, `11` `resolved_by_both`.
- **Unmitigated vs mitigated mean MC prob:** `0.7318` → `0.1947` (`baseline_sS`) / `0.2022` (`proposed_heuristic`).
- **Primary realized demand (Old No-Salvage → New With-Salvage):**
  - `do_nothing`: SL `68.34%`, waste `1,020.25`, salvage `280,756.61`, old `6,674,726.63` → **new `6,393,970.02`**
  - `baseline_sS`: SL `95.35%`, waste `1,020.25`, salvage `2,293,840.11`, old `6,006,711.84` → **new `3,712,871.72`**
  - `proposed_heuristic`: SL `95.83%`, waste `1,344.78`, salvage `1,698,690.49`, old `4,147,595.59` → **new `2,448,905.10`**
- **Sensitivity (`stress_test_v1` realized demand, Old vs New):**
  - `0.5x`: `do_nothing` `3,443,064.15` → `3,162,307.55` | `baseline_sS` `5,513,111.67` → `3,219,271.56` | `proposed_heuristic` `3,636,435.84` → **`1,937,745.35`**
  - `1.0x`: `do_nothing` `6,674,726.63` → `6,393,970.02` | `baseline_sS` `6,006,711.84` → `3,712,871.72` | `proposed_heuristic` `4,147,595.59` → **`2,448,905.10`**
  - `2.0x`: `do_nothing` `13,138,051.58` → `12,857,294.98` | `baseline_sS` `6,993,912.17` → `4,700,072.06` | `proposed_heuristic` `5,169,915.09` → **`3,471,224.60`**
  - **Ranking changed?** **YES** for both old (`do_nothing` #1 at `0.5x`) and new (`do_nothing`/`baseline_sS` swap between `0.5x` and `1.0x`).
- **Promotions (separate):** `8` promos, `18.94` units targeted, `INR 2,000` setup cost, `INR 8,891.44` simulated net benefit.
