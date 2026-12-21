# KitchenIQ Stage 4 — Optimization & Recommendation Assumptions and Results

> **Disclaimers:**
> - **Simulation on synthetic data:** All costs, savings, stock-out probabilities, and benefits are **simulated on synthetic data** — NOT validated real-world financial results.
> - **Historical backtest replay:** Covers the 4 retrospective origins (`2025-11-30`, `2025-12-07`, `2025-12-14`, `2025-12-21`) and `2025-12-01`–`2025-12-28` only.
> - **Forecast caveat:** Upstream menu-item forecasts **use realized weather, so results are optimistic**.
> - **Recipes assumption:** **Recipes in `recipes.csv` are standardized assumptions, not learned from data.**
> - **Unmitigated risk terminology:** Stage 3 stock-out risk is **unmitigated risk** (no new orders, transfers, or promotions during the 7-day horizon).
> - **Governance:** Every recommendation is a validated Pydantic object with **`status = "proposed"`**. **No action was executed.**
> - **Frozen configuration:** `src/optimization/opt_config.py` was committed at **`3b9a1da`** (`2026-12-21 11:55:57 +0530`) **before** writing or running the engine. Zero parameters were changed after seeing results.
> - **Post-Stage-4 evaluation accounting updates:** Both (a) end-of-horizon **on-hand salvage credit** for usable, unexpired ending stock, and (b) end-of-horizon **in-transit credit** for stock ordered but not yet received (excluding cancelled/failed orders and items that would be expired on arrival), each valued at `default_unit_cost` identically across all 3 policies including initial inventory, were **added in `src/optimization/evaluate.py` AFTER seeing Stage 4 results**. `opt_config.py`, `engine.py`, and all recommendations were **not** changed. All three totals are reported side by side below.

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

### Primary Evaluation: Realized Planning-Week Demand (CRN — Three Totals Side by Side)
| Policy | SL% | Waste Qty | Ending Unexp Qty | Salvage Credit | In-Transit Qty | In-Transit Credit | **No Salvage** | **On-Hand Salvage** | **On-Hand + In-Transit** |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `do_nothing` | `66.53` | `440.16` | `3,448.87` | `470,891.59` | `454.18` | `108,958.93` | `7,219,131.72` | `6,748,240.13` | `6,639,281.21` |
| **`baseline_sS`** | **`91.43`** | **`440.21`** | `16,211.80` | `2,347,989.31` | **`9,205.64`** | **`1,574,626.75`** | `6,726,641.32` | `4,378,652.01` | **`2,804,025.26`** |
| `proposed_heuristic` | `90.98` | `774.12` | `11,114.33` | `1,621,332.82` | `762.32` | `156,700.56` | **`4,711,871.47`** | **`3,090,538.65`** | `2,933,838.09` |

### Secondary Evaluation: Monte Carlo Demand Paths (`n_sims=500`, CRN — Three Totals Side by Side)
| Policy | SL% | Waste Qty | Ending Unexp Qty | Salvage Credit | In-Transit Qty | In-Transit Credit | **No Salvage** | **On-Hand Salvage** | **On-Hand + In-Transit** |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `do_nothing` | `66.96` | `474.34` | `3,692.53` | `499,328.71` | `454.18` | `108,958.93` | `6,968,547.95` | `6,469,219.24` | `6,360,260.31` |
| **`baseline_sS`** | **`91.38`** | **`474.50`** | `16,279.37` | `2,385,329.25` | **`9,375.88`** | **`1,546,097.65`** | `6,616,844.23` | `4,231,514.98` | **`2,685,417.33`** |
| `proposed_heuristic` | `91.06` | `819.37` | `11,607.72` | `1,702,578.50` | `762.32` | `156,700.56` | **`4,658,983.91`** | **`2,956,405.41`** | `2,799,704.86` |

> **Honest Headline Finding — The Ranking Reversed Under Full Cutoff Accounting:**
> Once **both** on-hand salvage credit and end-of-horizon in-transit credit are applied identically across policies, **`baseline_sS` beats `proposed_heuristic` on every dataset (`warmup_v2` and `stress_test_v1`), both demand modes (realized and MC), and every penalty multiplier (`0.5×`, `1.0×`, `2.0×`)**!
> The earlier win for `proposed_heuristic` was purely a 7-day horizon cutoff artifact caused by `INR 1.57M` (`warmup_v2`) / `INR 1.49M` (`stress_test_v1`) of `baseline_sS` orders still in transit on day 7. `baseline_sS` wins because rolling replenishment reacts mid-horizon and keeps `ING012` Milk expiry waste far lower (`440.21` vs `774.12` total CRN waste).

### Why Is Expiry Waste Higher Under `proposed_heuristic`? *(Diagnostic Only — No Tuning)*
A deterministic ingredient-by-ingredient trace on `warmup_v2` realized demand isolates **100% of the extra expiry waste to a single perishable ingredient: `ING012` (Milk, shelf life = `4` days)**:
- `ING012` Milk waste: **`27.36 L`** (`baseline_sS`) vs **`403.53 L`** (`proposed_heuristic`) → diff **`+376.16 L`** (deterministic trace; `+333.91` under CRN supplier jitter). Every other ingredient has **`0.00`** difference between the two policies!
- **Cause:** `proposed_heuristic` places **one upfront lump-sum PO** covering the full 7-day shortage plus cycle buffer arriving early in the horizon — exceeding Milk's `4`-day shelf life, so the excess above ~4 days of consumption expires on days 5–6. In contrast, `baseline_sS` places smaller rolling tranches (`target_cycle <= 0.5 × shelf_life = 2d`) only when `IP <= s`, allowing fresh Milk to turn over before expiry.

### Sensitivity Analysis (`warmup_v2` Realized Demand — Three Totals Side by Side)
| Mult | Policy | **No Salvage** | **On-Hand Salvage** | In-Transit Credit | **On-Hand + In-Transit** |
|---:|---|---:|---:|---:|---:|
| **`0.5x`** | `do_nothing` | **`3,653,095.17`** | `3,182,203.58` | `108,958.93` | `3,073,244.65` |
| **`0.5x`** | **`baseline_sS`** | `5,780,598.22` | `3,432,608.91` | `1,574,626.75` | **`1,857,982.16`** |
| **`0.5x`** | `proposed_heuristic` | `3,760,394.19` | **`2,139,061.37`** | `156,700.56` | `1,982,360.81` |
| **`1.0x`** | `do_nothing` | `7,219,131.72` | `6,748,240.13` | `108,958.93` | `6,639,281.21` |
| **`1.0x`** | **`baseline_sS`** | `6,726,641.32` | `4,378,652.01` | `1,574,626.75` | **`2,804,025.26`** |
| **`1.0x`** | `proposed_heuristic` | **`4,711,871.47`** | **`3,090,538.65`** | `156,700.56` | `2,933,838.09` |
| **`2.0x`** | `do_nothing` | `14,351,204.82` | `13,880,313.24` | `108,958.93` | `13,771,354.31` |
| **`2.0x`** | **`baseline_sS`** | `8,618,727.52` | `6,270,738.21` | `1,574,626.75` | **`4,696,111.46`** |
| **`2.0x`** | `proposed_heuristic` | **`6,614,826.03`** | **`4,993,493.21`** | `156,700.56` | `4,836,792.65` |

- **No-salvage ranking changed?** **YES** (`do_nothing` #1 at `0.5x`, `proposed` #1 at `1.0x`/`2.0x`).
- **On-hand-salvage ranking changed?** **YES** (`do_nothing`/`baseline` swap between `0.5x` and `1.0x`).
- **On-hand + in-transit ranking changed?** **NO** (`baseline_sS < proposed_heuristic < do_nothing` at ALL three multipliers!).

### Promotions Section (`warmup_v2` — **EXCLUDED** from Headline Comparison)
- `11` proposed promotions (`SIMULATED +30% uplift`, `15%` discount, `INR 250` setup cost each).
- Total at-risk waste targeted: `19.96` kg/L | Setup cost: `INR 2,750.00` | Simulated net benefit: `INR 13,988.72`.
- Kept strictly separate from baseline comparison because uplift is an unvalidated simulation assumption.

---

## 3. Secondary Variant: `stress_test_v1` (Reported Separately)

- **Proposed recommendations (`461`):** `396` `purchase_order`, `46` `escalation`, `11` `transfer`, `8` `promotion`.
- **Feasibility (`620`):** `178` `no_shortage`, `385` `resolved_by_po`, `46` `not_preventable`, `11` `resolved_by_both`.
- **Unmitigated vs mitigated mean MC prob:** `0.7318` → `0.1947` (`baseline_sS`) / `0.2022` (`proposed_heuristic`).
- **Primary realized demand (Three Totals Side by Side):**
  - `do_nothing`: SL `68.34%`, waste `1,020.25`, salvage `280,756.61`, in-transit `57.07` (`INR 8,677.15`), no-sal `6,674,726.63` | on-hand `6,393,970.02` | **on-hand+in-transit `6,385,292.88`**
  - **`baseline_sS`**: SL `95.35%`, waste `1,020.25`, salvage `2,293,840.11`, in-transit `8,688.49` (**`INR 1,490,604.14`**), no-sal `6,006,711.84` | on-hand `3,712,871.72` | **on-hand+in-transit `2,222,267.59`** (**#1**)
  - `proposed_heuristic`: SL `95.83%`, waste `1,344.78`, salvage `1,698,690.49`, in-transit `519.64` (`INR 74,551.78`), no-sal `4,147,595.59` | on-hand `2,448,905.10` | **on-hand+in-transit `2,374,353.32`** (**#2**)
- **Sensitivity (`stress_test_v1` realized demand — Three Totals Side by Side):**
  | Mult | Policy | **No Salvage** | **On-Hand Salvage** | In-Transit Credit | **On-Hand + In-Transit** |
  |---:|---|---:|---:|---:|---:|
  | `0.5x` | `do_nothing` | `3,443,064.15` | `3,162,307.55` | `8,677.15` | `3,153,630.40` |
  | `0.5x` | **`baseline_sS`** | `5,513,111.67` | `3,219,271.56` | `1,490,604.14` | **`1,728,667.42`** |
  | `0.5x` | `proposed_heuristic` | `3,636,435.84` | `1,937,745.35` | `74,551.78` | `1,863,193.57` |
  | `1.0x` | `do_nothing` | `6,674,726.63` | `6,393,970.02` | `8,677.15` | `6,385,292.88` |
  | `1.0x` | **`baseline_sS`** | `6,006,711.84` | `3,712,871.72` | `1,490,604.14` | **`2,222,267.59`** |
  | `1.0x` | `proposed_heuristic` | `4,147,595.59` | `2,448,905.10` | `74,551.78` | `2,374,353.32` |
  | `2.0x` | `do_nothing` | `13,138,051.58` | `12,857,294.98` | `8,677.15` | `12,848,617.83` |
  | `2.0x` | **`baseline_sS`** | `6,993,912.17` | `4,700,072.06` | `1,490,604.14` | **`3,209,467.92`** |
  | `2.0x` | `proposed_heuristic` | `5,169,915.09` | `3,471,224.60` | `74,551.78` | `3,396,672.82` |
  - **Ranking changed?** **NO** under on-hand + in-transit (`baseline_sS < proposed_heuristic < do_nothing` at all three multipliers!).
- **Promotions (separate):** `8` promos, `18.94` units targeted, `INR 2,000` setup cost, `INR 8,891.44` simulated net benefit.
