# Option B (`v3`) Temporal Leakage Audit, Side-by-Side Comparison & Stage 5 Triage Report

> [!IMPORTANT]
> **Mandatory Context & Disclaimers**
> - **Synthetic proof of concept:** All inventory, supplier, PO, risk, and cost numbers are simulated on synthetic data; not real-world savings or validated production results.
> - **Historical backtest replay:** Anchored to 4 origins (`2025-11-30`, `2025-12-07`, `2025-12-14`, `2025-12-21`), covering `2025-12-01` to `2025-12-28` only (Dec 29–31 excluded). Not live inventory or live predictions.
> - **Upstream forecasts:** `"uses realized weather, so results are optimistic"` (documented Stage 0 decision D2).
> - **Recipes:** `"Recipes in recipes.csv are standardized assumptions, not learned from data."`
> - **Risk definition:** Stage 3 / 3b / 3c risk is **unmitigated risk** (no new orders, transfers, or promotions during the 7-day horizon).
> - **Policy framing:** `baseline_sS` is the **default policy**; `proposed_heuristic` is a labelled alternative. `baseline_adapter` exposes day-0 orders only (Stage 4 evaluates rolling 7-day `(s, S)`).
> - **No tuning / no frozen edits:** `src/optimization/opt_config.py` (`3b9a1da`), `src/optimization/engine.py`, `src/optimization/evaluate.py`, and `src/inventory/warmup_config.py` (`c27e89d`) have **zero diff**. All `v3` code was committed (`4393d35`, `2026-12-21 12:47:33 +0530`) **before** rerunning any `v3` pipeline script. Legacy `v1`/`v2` tables and outputs were never overwritten.

---

## 1. Cross-Stage Future-Information Audit

| Table / Field | Stage | Result | Evidence |
| :--- | :--- | :--- | :--- |
| `inventory_batches_v2` / `inventory_batches` (`procurement_date`) | Stage 2 / 3b | **CLEAN** | `0` rows with `procurement_date > snapshot_origin` (`warmup`: 852 rows; `stress`: 1,680 rows). |
| `pending_purchase_orders_v2` / `pending_purchase_orders` (`order_date`) | Stage 2 / 3b | **CLEAN** | `0` rows with `order_date > snapshot_origin` (`warmup`: 249 POs; `stress`: 184 POs). |
| `pending_purchase_orders*` + `scheduled_deliveries*` (`status='delayed'`, `delay_days`, `scheduled_date`) | Stage 2 / 3b | **LEAKAGE FOUND & FIXED IN `v3`** | `warmup_v2`: **80/140** (57.1%) delayed POs had `expected_delivery_date > snapshot_origin` (future delay known ahead of ETA) and **15** overdue POs were mislabelled `on_time`. `stress_test_v1`: **15/71** (21.1%) delayed POs had `expected > origin` and **54** overdue POs were mislabelled `on_time`. |
| `sample_delivery_arrivals` (Stage 3 / 3b) | Stage 3 / 3b | **DOUBLE-DRAW & LEAKAGE FIXED IN `v3`** | Added jitter + reliability delay on top of already-delayed `scheduled_date`. Replaced in `src/inventory/risk_v3.py` with **single delay draw** + separate partial-fill quantity draw. |
| `po_actual_arrivals_eval_v3_{warmup,stress}.csv` (`actual_arrival_date`) | Stage 3c (`v3`) | **PASS (eval-only)** | `0` violations of `actual_arrival_date <= snapshot_origin` (strict assertion, no clipping). Stores `actual_remaining_delivered_qty` and `actual_total_delivered_qty`. |
| `supplier_items.csv` | Stage 2 | **CLEAN (static)** | Fictional static master parameters; reliability is a fixed supplier attribute, not derived from future planning-week outcomes. |
| `recursive_forecast_backtest.csv` (`weather`, `is_active`) | Legacy (D2) | **DOCUMENTED CAVEAT** | Uses realized weather (optimistic, D2) and realized `is_active` flag; `demand_quantity` is dropped immediately in risk, optimization, adapter, and triage code. |
| `raw_prices` (`regular_price` in `engine.py:330`) | Stage 4 | **CLEAN** | Filtered strictly to `date <= origin_ts`. |
| `evaluate.py:204` (`in_transit_po_arr` seeding) | Stage 4 | **RESIDUAL CAVEAT** | Frozen `evaluate.py:204` seeds `baseline_sS`'s rolling `in_transit_po_arr` with `base_scheduled_arrivals[:, :h_days]`. In `v3` **realized replay**, that means `baseline_sS`'s simulated in-horizon triggers see eval-only actual arrival timing for pre-origin POs inside days 0..6 (and omit pre-origin POs arriving past day 6). MC replay uses strictly decision-time sampled arrivals. Left unedited to preserve zero diff in frozen `evaluate.py`. |
| `evaluate.py:447-462` (`v1`/`v2` realized replay `do_nothing`) | Stage 4 | **EXPLAINS `v2` vs `v3` `do_nothing` SHIFT** | In `v1`/`v2`, frozen `evaluate.py` passed `base_deliv_mc` (jittered/double-drawn deliveries) into the realized-demand replay. In `v3`, `run_v3.py` passes deterministic eval-only actual arrivals for realized replay and single-draw decision-time POs for MC replay. |

---

## 2. `v3` Snapshot Separation Summary (`snapshot_v3.py`)

| Metric | `warmup` (`_v2` → `v3_warmup`) | `stress` (`v1` → `v3_stress`) |
| :--- | :---: | :---: |
| `batches_rows` | 852 | 1,680 |
| `po_rows` | 249 | 184 |
| `future_procurement_date_violations` | **0** | **0** |
| `future_order_date_violations` | **0** | **0** |
| `actual_arrival_le_origin_violations` | **0** | **0** |
| `overdue_count_knowable_at_origin` (`is_overdue == 1`) | 82 | 136 |
| `not_yet_due_count` (`is_overdue == 0`) | 167 | 48 |
| `partially_delivered_count` | 7 | 42 |
| Legacy `status='delayed'` with `expected > origin` (removed) | 80 | 15 |
| Legacy mislabelled `on_time` but `expected <= origin` (fixed via `is_overdue`) | 15 | 54 |

- Decision-time PO tables (`pending_purchase_orders_v3_{warmup,stress}.csv`) exclude `scheduled_date`, `delay_days`, `actual_arrival_date`, `actual_delay_days`, `status`, and `delivery_status`.
- Evaluation-only tables (`po_actual_arrivals_eval_v3_{warmup,stress}.csv`) are read strictly inside `evaluate_risk_v3_against_eval_only` and `evaluate_v3_policies` (enforced by AST tests in `tests/test_v3_leakage.py`).

---

## 3. Overdue PO Arrival Assumption & Sensitivity (`risk_v3.py`)

**Assumption (single delay draw, no double counting; separate quantity draw):**
- **Not-yet-due PO (`is_overdue == 0`):** Single delay draw = `max(0, round(N(0, lead_time_days_sd)))` if reliable, else `DiscreteUniform[2, 5]` if unreliable (prob `1 - reliability`). Arrival = `max(origin + 1d, expected_delivery_date + delay)`.
- **Overdue PO (`is_overdue == 1`):** Earliest arrival is `origin + 1d`. Single remaining-delay draw `~ DiscreteUniform[low, high]` days past `origin + 1d` (**no** extra reliability delay added).
  - `earlier`: `[0, 1]` days
  - `baseline`: `[0, 3]` days
  - `later`: `[1, 5]` days
- **Partial fill (separate quantity draw):** With probability `(1 - reliability) * PARTIAL_FILL_PROB_WHEN_UNRELIABLE`, delivered qty = `remaining_qty * Uniform(0.50, 0.85)`; else `remaining_qty`.

### Overdue Delay Sensitivity (Unmitigated Risk)

| Dataset | Assumption | Range (days past `origin+1d`) | Mean Stock-Out Prob | Mean Expected Shortage | Critical | High | Medium | Low |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `warmup` | `earlier` | `[0, 1]` | 0.5458 | 15.1513 | 336 | 43 | 60 | 181 |
| `warmup` | `baseline` | `[0, 3]` | **0.5575** | **15.2951** | **340** | **47** | **62** | **171** |
| `warmup` | `later` | `[1, 5]` | 0.5709 | 15.7466 | 350 | 42 | 58 | 170 |
| `stress` | `earlier` | `[0, 1]` | 0.7174 | 14.9500 | 444 | 21 | 16 | 139 |
| `stress` | `baseline` | `[0, 3]` | **0.7260** | **14.9658** | **450** | **24** | **16** | **130** |
| `stress` | `later` | `[1, 5]` | 0.7471 | 15.3578 | 465 | 30 | 23 | 102 |

---

## 4. Risk Estimation: `v1`/`v2` vs `v3` Side by Side (Unmitigated Risk)

> [!NOTE]
> Removing oracle delay leakage honestly **degraded** Brier scores and widened underestimation bias — especially on uncertain cases (`[0.05, 0.95]`).

| Metric | `warmup_v2` (leaked) | `warmup_v3` (leakage-free) | `stress_test_v1` (leaked) | `stress_v3` (leakage-free) |
| :--- | :---: | :---: | :---: | :---: |
| Observed stock-out rate | 0.6016 | 0.6016 | 0.7371 | 0.7371 |
| Mean MC predicted prob | 0.5890 | **0.5575** | 0.7327 | **0.7260** |
| Bias (`pred - obs`) | -0.0127 | **-0.0441** | -0.0044 | **-0.0111** |
| Brier (all, n=620) | 0.0454 | **0.0712** | 0.0252 | **0.0319** |
| Easy count / Brier (`<0.05` or `>0.95`) | 442 / 0.0087 | 445 / **0.0149** | 519 / 0.0055 | 534 / **0.0072** |
| Uncertain count / Brier (`[0.05, 0.95]`) | 178 / 0.1366 | 175 / **0.2143** | 101 / 0.1269 | 86 / **0.1854** |
| Risk classes (C / H / M / L) | 360 / 44 / 68 / 148 | 340 / 47 / 62 / 171 | 457 / 22 / 27 / 114 | 450 / 24 / 16 / 130 |

---

## 5. Optimization & Evaluation: `v1`/`v2` vs `v3` Side by Side (Realized Demand, 1.0x Penalty)

**`baseline_sS` remains the lowest-cost policy across all penalty multipliers (`0.5x`, `1.0x`, `2.0x`) on both `warmup_v3` and `stress_v3` (`ranking_changed_with_both = False`).**

### `warmup`: `v2` vs `v3`

| Policy | Version | Stock-Out Freq (%) | Service Level (%) | Waste Qty | In-Transit Credit (INR) | Total: No Salvage | Total: On-Hand Salvage | Total: On-Hand + In-Transit |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `do_nothing` | `v2` | 61.33 | 66.53 | 440.16 | 108,958.93 | 7,219,131.72 | 6,748,240.13 | 6,639,281.21 |
| `do_nothing` | **`v3`** | 60.16 | 67.76 | 443.01 | 76,500.00 | 6,959,897.40 | 6,498,482.62 | 6,421,982.62 |
| `baseline_sS` | `v2` | 23.59 | 91.43 | 440.21 | 1,574,626.75 | 6,726,641.32 | 4,378,652.01 | **2,804,025.26** |
| `baseline_sS` | **`v3`** | 22.00 | 92.62 | 443.01 | 1,522,155.40 | 6,451,158.00 | 4,100,589.74 | **2,578,434.34** |
| `proposed_heuristic` | `v2` | 24.74 | 90.98 | 774.12 | 156,700.56 | 4,711,871.47 | 3,090,538.65 | 2,933,838.09 |
| `proposed_heuristic` | **`v3`** | 25.82 | 89.48 | 758.01 | 118,552.12 | 4,808,246.38 | 3,314,683.75 | 3,196,131.63 |

- **`warmup_v3` recs:** `purchase_order=273, escalation=69, promotion=11, transfer=6` (`v2`: `286, 74, 11, 7`).
- **`warmup_v3` feasibility:** `no_shortage=277, resolved_by_po=269, not_preventable=69, resolved_by_both=4, resolved_by_transfer=1`.
- **`warmup_v3` gap (`proposed_heuristic - baseline_sS`, full credit):** widened from **+INR 129,812.83** (`v2`) to **+INR 617,697.29** (`v3`).

### `stress`: `v1` vs `v3`

| Policy | Version | Stock-Out Freq (%) | Service Level (%) | Waste Qty | In-Transit Credit (INR) | Total: No Salvage | Total: On-Hand Salvage | Total: On-Hand + In-Transit |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `do_nothing` | `v1` | 74.72 | 68.34 | 1,020.25 | 8,677.15 | 6,674,726.63 | 6,393,970.02 | 6,385,292.88 |
| `do_nothing` | **`v3`** | 73.71 | 68.86 | 1,034.49 | 0.00 | 6,567,224.86 | 6,295,495.88 | 6,295,495.88 |
| `baseline_sS` | `v1` | 20.99 | 95.35 | 1,020.25 | 1,490,604.14 | 6,006,711.84 | 3,712,871.72 | **2,222,267.59** |
| `baseline_sS` | **`v3`** | 19.64 | 95.84 | 1,034.49 | 1,482,058.81 | 5,912,438.03 | 3,622,554.96 | **2,140,496.15** |
| `proposed_heuristic` | `v1` | 21.95 | 95.83 | 1,344.78 | 74,551.78 | 4,147,595.59 | 2,448,905.10 | 2,374,353.32 |
| `proposed_heuristic` | **`v3`** | 21.68 | 95.27 | 1,331.97 | 65,328.54 | 4,142,263.91 | 2,501,002.91 | 2,435,674.37 |

- **`stress_v3` recs:** `purchase_order=393, escalation=43, transfer=11, promotion=8` (`v1`: `396, 46, 11, 8`).
- **`stress_v3` feasibility:** `resolved_by_po=383, no_shortage=183, not_preventable=43, resolved_by_both=10, resolved_by_transfer=1`.

### Secondary MC Demand Eval (`1.0x`, on-hand + in-transit)
- `warmup_v3`: `baseline_sS` **2,344,342.21** (SL 93.66%) < `proposed_heuristic` 2,940,998.34 (SL 90.10%) < `do_nothing` 6,021,324.50 (SL 68.90%).
- `stress_v3`: `baseline_sS` **2,054,913.10** (SL 95.92%) < `proposed_heuristic` 2,346,398.65 (SL 95.24%) < `do_nothing` 6,028,238.66 (SL 69.58%).

### Sensitivity (`0.5x / 1.0x / 2.0x`, on-hand + in-transit)
- `warmup_v3`: `0.5x` `baseline_sS` 1,771,590.30 < `proposed_heuristic` 2,018,391.20 < `do_nothing` 2,986,390.23; `2.0x` `baseline_sS` 4,192,122.41 < `proposed_heuristic` 5,551,612.48 < `do_nothing` 13,293,167.40. Ranking unchanged (`False`).
- `stress_v3`: `0.5x` `baseline_sS` 1,697,127.24 < `proposed_heuristic` 1,876,143.01 < `do_nothing` 3,118,574.48; `2.0x` `baseline_sS` 3,027,233.98 < `proposed_heuristic` 3,554,737.10 < `do_nothing` 12,649,338.68. Ranking unchanged (`False`).

---

## 6. Stage 5 Triage of Unrecommended Critical/High Items (`warmup_v3`)

- Total `critical`/`high` unmitigated-risk items: **387** (`28` covered by day-0 `baseline_sS`, **359** unrecommended).
- Mutually exclusive priority order: `a) URGENT` → `b) DELAYED_PIPELINE` (`is_overdue == 1` ONLY) → `c) LATER_ORDER_EXPECTED` (deterministic replay of `baseline_sS` rolling logic on forecast `p50` + decision-time POs) → `OTHER`.
- Raw flag overlaps (before deduplication): `raw_urgent=27`, `raw_delayed_pipeline=68`, `raw_later_order=273`, `both_urgent_and_delayed=22`, `both_urgent_and_later=0`, `both_delayed_and_later=5`.

| Origin | `a) URGENT` | `b) DELAYED_PIPELINE` | `c) LATER_ORDER_EXPECTED` | `OTHER` | Total Unrec | Escalated (`a + b`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `2025-11-30` | 9 | 13 | 68 | 4 | 94 | 22 |
| `2025-12-07` | 3 | 5 | 77 | 3 | 88 | 8 |
| `2025-12-14` | 9 | 14 | 53 | 7 | 83 | 23 |
| `2025-12-21` | 6 | 14 | 70 | 4 | 94 | 20 |
| **Total** | **27** | **46** | **268** | **18** | **359** | **73** |

- Escalation list saved to `data/processed/triage_escalation_v3_warmup.csv` (**73** rows, ranked by `expected_shortage_before_arrival`; `recommended_qty_invented = 'NONE'` on every row).
- Full triage table saved to `data/processed/triage_v3_warmup.csv` (**359** rows).
- Top 3 escalated: (1) `2025-12-14 OUT01 ING006` (`URGENT`, `21.78` before arrival), (2) `2025-12-14 OUT02 ING006` (`URGENT`, `21.53`), (3) `2025-11-30 OUT04 ING029` (`URGENT`, `9.31`).
