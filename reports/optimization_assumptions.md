# KitchenIQ Stage 4 — Optimization & Recommendation Assumptions and Results

> **Disclaimers:**
> - **Simulation on synthetic data:** All costs, savings, stock-out probabilities, and benefits are **simulated on synthetic data** — NOT validated real-world financial results.
> - **Historical backtest replay:** Covers the 4 retrospective origins (`2025-11-30`, `2025-12-07`, `2025-12-14`, `2025-12-21`) and `2025-12-01`–`2025-12-28` only.
> - **Forecast caveat:** Upstream menu-item forecasts **use realized weather, so results are optimistic**.
> - **Recipes assumption:** **Recipes in `recipes.csv` are standardized assumptions, not learned from data.**
> - **Unmitigated risk terminology:** Stage 3 stock-out risk is **unmitigated risk** (no new orders, transfers, or promotions during the 7-day horizon).
> - **Governance:** Every recommendation is a validated Pydantic object with **`status = "proposed"`**. **No action was executed.**
> - **Frozen configuration:** `src/optimization/opt_config.py` was committed at **`3b9a1da`** (`2026-12-21 11:55:57 +0530`) **before** writing or running the engine. Zero parameters were changed after seeing results.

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

### Primary Evaluation: Realized Planning-Week Demand (CRN Supplier Draws)
| Policy | Stock-Out Freq (%) | Unmet Qty | Service Level (%) | Holding (INR) | Procurement (INR) | Transfer (INR) | Expiry Waste Qty | Expiry Cost (INR) | Penalty Cost (INR) | Total Simulated Cost (INR) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `do_nothing` | `61.33` | `10,392.60` | `66.53` | `41,210.08` | `0.00` | `0.00` | `440.16` | `45,848.54` | `7,132,073.10` | `7,219,131.72` |
| `baseline_sS` | **`23.59`** | **`2,660.31`** | **`91.43`** | `77,084.39` | `4,711,619.34` | `0.00` | **`440.21`** | **`45,851.39`** | **`1,892,086.20`** | `6,726,641.32` |
| `proposed_heuristic` | `24.74` | `2,799.66` | `90.98` | `95,944.89` | `2,644,456.34` | `1,961.63` | `774.12` | `66,554.05` | `1,902,954.56` | **`4,711,871.47`** |

### Secondary Evaluation: Monte Carlo Demand Paths (`n_sims=500`, CRN)
| Policy | Stock-Out Freq (%) | Unmet Qty | Service Level (%) | Holding (INR) | Procurement (INR) | Transfer (INR) | Expiry Waste Qty | Expiry Cost (INR) | Penalty Cost (INR) | Total Simulated Cost (INR) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `do_nothing` | `58.83` | `10,053.00` | `66.96` | `42,363.77` | `0.00` | `0.00` | `474.34` | `52,484.39` | `6,873,699.79` | `6,968,547.95` |
| `baseline_sS` | `23.17` | **`2,623.62`** | **`91.38`** | `77,675.56` | `4,635,980.00` | `0.00` | **`474.50`** | **`52,494.78`** | `1,850,693.89` | `6,616,844.23` |
| `proposed_heuristic` | **`22.61`** | `2,720.86` | `91.06` | `97,596.27` | `2,644,456.34` | `1,961.63` | `819.37` | `73,876.53` | **`1,841,093.14`** | **`4,658,983.91`** |

> **Honest Interpretation & Critical Cost-Accounting Caveat:**
> On **operational metrics** (realized demand service level `91.43%` vs `90.98%`, unmet qty `2,660` vs `2,800`, and expiry waste `440` vs `774`), **`baseline_sS` slightly outperforms the one-shot `proposed_heuristic`**. The heuristic's lower *total simulated cost* (`INR 4.71M` vs `INR 6.73M`) is dominated by **`INR 2.07M` lower cash procurement spend** because **`baseline_sS` places rolling replenishment POs whose leftover ending stock at day 7 receives zero salvage value credit** in this 7-day evaluation window! We did **not** tune parameters or alter cost formulas to hide this trade-off.

### Sensitivity Analysis (Stock-Out Penalty Multiplier — Realized Demand, `warmup_v2`)
| Penalty Mult | `do_nothing` (INR) | `baseline_sS` (INR) | `proposed_heuristic` (INR) | Ranking (Lowest → Highest Cost) |
|---:|---:|---:|---:|---|
| **`0.5x`** | **`3,653,095.17`** | `5,780,598.22` | `3,760,394.19` | `do_nothing` < `proposed_heuristic` < `baseline_sS` |
| **`1.0x`** | `7,219,131.72` | `6,726,641.32` | **`4,711,871.47`** | `proposed_heuristic` < `baseline_sS` < `do_nothing` |
| **`2.0x`** | `14,351,204.82` | `8,618,727.52` | **`6,614,826.03`** | `proposed_heuristic` < `baseline_sS` < `do_nothing` |

- **Does the ranking change?** **YES** — at `0.5x`, `do_nothing` ranks #1 because full cash procurement cost (without ending-inventory salvage credit) outweighs the halved penalty.

### Promotions Section (`warmup_v2` — **EXCLUDED** from Headline Comparison)
- `11` proposed promotions (`SIMULATED +30% uplift`, `15%` discount, `INR 250` setup cost each).
- Total at-risk waste targeted: `19.96` kg/L | Setup cost: `INR 2,750.00` | Simulated net benefit: `INR 13,988.72`.
- Kept strictly separate from baseline comparison because uplift is an unvalidated simulation assumption.

---

## 3. Secondary Variant: `stress_test_v1` (Reported Separately)

- **Proposed recommendations (`461`):** `396` `purchase_order`, `46` `escalation`, `11` `transfer`, `8` `promotion`.
- **Feasibility (`620`):** `178` `no_shortage`, `385` `resolved_by_po`, `46` `not_preventable`, `11` `resolved_by_both`.
- **Unmitigated vs mitigated mean MC prob:** `0.7318` → `0.1947` (`baseline_sS`) / `0.2022` (`proposed_heuristic`).
- **Primary realized demand:** `do_nothing` (`68.34%` SL, `INR 6,674,726.63`), `baseline_sS` (`95.35%` SL, `INR 6,006,711.84`), `proposed_heuristic` (`95.83%` SL, `INR 4,147,595.59`).
- **Sensitivity ranking changed?** **YES** (same `0.5x` flip: `do_nothing` #1 at `0.5x`, `proposed_heuristic` #1 at `1.0x`/`2.0x`).
- **Promotions (separate):** `8` promos, `18.94` units targeted, `INR 2,000` setup cost, `INR 8,891.44` simulated net benefit.
