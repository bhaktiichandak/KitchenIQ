# KitchenIQ Stage 3 — Stock-Out Risk Assumptions & Measured Evaluation

> **Disclaimers:**
> - **Simulation on synthetic data:** All probabilities, shortages, expiry wastage, and risk classes are **simulations on synthetic data**, NOT validated real-world stock-out probabilities (`data/raw/restaurant_sales.csv` has `0` historical stock-outs).
> - **Historical backtest replay:** All snapshots cover the 4 retrospective origins (`2025-11-30`, `2025-12-07`, `2025-12-14`, `2025-12-21`) and target dates `2025-12-01`–`2025-12-28` only. Dec 29–31 are excluded.
> - **Forecast caveat:** Upstream menu-item forecasts **use realized weather, so results are optimistic**.
> - **Recipes assumption:** **Recipes in `recipes.csv` are standardized assumptions, not learned from data.**

---

## 1. Residual Sample-Size Analysis & Method Choice

Before selecting a residual resampling strategy, we measured distinct joint residual vectors (all 5 outlets × 25 menu items on the same target date) in `recursive_forecast_backtest.csv` (`data/processed/residual_analysis_v1.json`).

### Multi-Horizon Recursive Backtest (4 Origins)
| Horizon | Active Rows | Distinct Joint Date Vectors | `resid_p50` Mean (`actual - p50`) | `resid_p50` Std | `resid_p50` IQR | Ratio vs Validation 1-Step Std (`9.705`) |
|---:|---:|---:|---:|---:|---:|---:|
| `1` | 453 | **`4`** | `+2.133` | `9.980` | `11.085` | `1.028` |
| `2` | 454 | **`4`** | `+1.555` | `11.048` | `11.183` | `1.138` |
| `3` | 453 | **`4`** | `+3.400` | `11.810` | `11.989` | `1.217` |
| `4` | 454 | **`4`** | `+3.619` | `11.622` | `12.811` | `1.197` |
| `5` | 405 | **`4`** | `+1.387` | `11.111` | `11.307` | `1.145` |
| `6` | 428 | **`4`** | `+2.715` | `12.448` | `12.728` | `1.283` |
| `7` | 430 | **`4`** | `+2.839` | `10.753` | `11.332` | `1.108` |

### 1-Step Optimized `p50` Residuals (`actual - p50`)
| Split | Active Rows | Distinct Date Vectors | Contiguous 7-Day Blocks | Mean (Signed) | Std |
|---|---:|---:|---:|---:|---:|
| **Validation (`2025-10-01`–`2025-11-30`)** | 6,974 | **`61`** | **`55`** | `+1.065` | `9.705` |
| Test diagnostic (`2025-12-01`–`2025-12-31`) | 3,413 | `31` | `25` | `+1.920` | `10.833` |
| Validation + Test diagnostic | 10,387 | `92` | `86` | `+1.346` | `10.097` |

- **Cross-(outlet, item) residual correlation (`val+test`):** mean `+0.039`, P90 `+0.220`, max `+0.782`.
- **Temporal autocorrelation (daily mean residual):** lag-1 **`+0.513`**, lag-2 **`+0.226`**, lag-7 `+0.049`.
- **Heteroscedasticity (validation `p50` quartiles):** std grows from `5.04` (Q1) to `14.62` (Q4).

### Chosen Method & Justification
- **Direct bootstrap from 4-origin multi-horizon residuals is rejected** (`4` vectors/horizon << threshold `30`).
- **Selected method:** **7-day moving-block bootstrap of signed 1-step joint residual vectors (`actual - p50`) from the validation split only (`61` dates → `55` contiguous 7-day blocks across all 5 outlets × 25 items)**, scaled per horizon by the measured dispersion ratios `(1.028, 1.138, 1.217, 1.197, 1.145, 1.283, 1.108)`.
- **Why:**
  1. Uses `61` distinct pre-December dates (`0` December demand leakage into the residual pool).
  2. Preserves **cross-outlet/cross-item correlations** and **lag-1/lag-2 temporal autocorrelation** (`+0.513`).
  3. Retains **signed residuals** per `(outlet_id, menu_item_id)`, carrying the model's natural heteroscedasticity and under-prediction bias into the simulation.
  4. Simulates demand at the **menu-item level**, then converts each path through `recipes.csv` so shared-ingredient correlations are preserved.

### Weaknesses of This Method
1. **Horizon dispersion ratios rely on only 4 December origins** (noisy estimate; slightly peeks at December scalar dispersion; e.g., dip at `h=7` from `1.283` to `1.108` is sampling noise).
2. **Validation bias (`+1.065`) is smaller than December bias (`+1.920` 1-step, `+1.39` to `+3.62` multi-horizon)**, so residual underestimation can still remain.
3. **Only `55` overlapping 7-day blocks** — tail events rarer than ~1-in-55 weeks are underrepresented.
4. **Upstream forecasts use realized weather**, so forecast variance omits weather-forecast error.

---

## 2. Simulation Mechanics & Configuration (`src/inventory/risk_config.py`)

- **Simulations / seed:** `n_sims = 2000`, `seed = 42` (`numpy.random.default_rng`), vectorized.
- **Demand clipping:** Sampled menu-item demand is clipped at `0.0` and forced to `0.0` where `is_active == False`.
- **Supplier delivery uncertainty:** Uses `pending_purchase_orders` / `scheduled_deliveries` and `supplier_items` (`lead_time_days_sd`, `reliability`). Unreliable events cause extra delay (`2–5` days) and, with probability `0.35`, partial fill (`50%–85%` of remaining qty).
- **Daily FEFO order of events:**
  1. Deliveries (and optional incoming transfers hook, empty in Stage 3) arrive as fresh batches.
  2. Batches with `expiry_date < current_date` are removed and accumulated into `expired_qty`.
  3. Demand is served strictly **FEFO** out of **usable stock** (`available_qty - reserved_qty`; reservations reduce usable stock).
  4. Physical usable stock never drops below `0.0`; unmet demand is tracked separately.
- **Conservation identity (verified on every path):** `end_usable = start_usable + arrivals - served_demand - expired_qty`. Measured max error: **`8.53e-14`**.
- **Excess stock threshold:** End-of-horizon usable stock above `5.0` days of expected daily demand.
- **Risk class thresholds (probability AND shortage size):**
  - `critical`: `prob >= 0.50` OR (`prob >= 0.25` AND `shortage_ratio >= 0.10`)
  - `high`: `prob >= 0.20` OR (`prob >= 0.10` AND `shortage_ratio >= 0.05`)
  - `medium`: `prob >= 0.05` OR `shortage_ratio >= 0.02`
  - `low`: otherwise

---

## 3. Measured Evaluation (`risk_evaluation_v1.json`)

> **Measured on synthetic backtest replay (`n = 620` outlet-ingredient-origin cases; `2,000` MC paths each).**

### Overall Metrics & Baseline Comparison
| Metric | Monte Carlo Risk Model | Deterministic `p50` Baseline |
|---|---:|---:|
| **Brier Score** (lower is better) | **`0.0252`** | `0.0306` |
| Accuracy (MC @ `0.50`) | `0.9645` | **`0.9694`** |
| Precision (MC @ `0.50`) | `0.9780` | **`0.9888`** |
| Recall (MC @ `0.50`) | **`0.9737`** | `0.9694` |
| False Negatives (MC @ `0.50` / `@ 0.20`) | `12` / **`5`** | `14` |
| F1 Score (MC @ `0.50`) | `0.9759` | **`0.9790`** |

- **Daily Brier scores by horizon:** `h1=0.0068`, `h2=0.0111`, `h3=0.0336`, `h4=0.0797`, `h5=0.0482`, `h6=0.0345`, `h7=0.0233`.
- **Why observed stock-out rate is high (`73.71%`):** In Stage 2, `normal` opening stock spans `3.5–6.0` gross days (`~3.2–5.5` usable days after reservations), while the planning horizon is **`7` days** and only `22%` of `normal` items have an open PO in transit. Without replenishment orders (planned in Stage 4), most items run out before day 7.

### Bias & Risk Underestimation Check
- **Simulated item-level P10–P90 vs realized December:** coverage **`80.31%`** (`below P10: 7.93%`, `above P90: 11.76%`; improved from `77.12%` in the original recursive backtest).
- **Simulated item median bias (`median - actual`):** **`-2.0635`** servings/item-day (reflects validation under-prediction being smaller than December's surge).
- **Is stock-out risk underestimated?** **YES (slightly):**
  - Observed stock-out rate: **`0.7371`** vs Mean MC predicted probability: **`0.7327`** (bias = **`-0.0044`**, i.e., `-0.44` percentage points).
  - Observed mean shortage: **`15.5919`** vs Mean MC expected shortage: **`15.1557`** (`-2.8%`).
  - Mid-probability bins `[0.3, 0.5)`, `[0.5, 0.7)`, and `[0.7, 0.9)` all show positive `obs - pred` gaps (`+0.140`, `+0.067`, `+0.037`).

### Reliability Table (`risk_reliability_v1.csv`)
| Bin | Count | Mean Predicted Prob | Observed Stock-Out Rate | Gap (`obs - pred`) |
|---|---:|---:|---:|---:|
| `[0.0, 0.1)` | 130 | `0.016` | `0.031` | `+0.015` |
| `[0.1, 0.2)` | 11 | `0.121` | `0.091` | `-0.031` |
| `[0.2, 0.3)` | 11 | `0.250` | `0.000` | `-0.250` |
| `[0.3, 0.5)` | 13 | `0.399` | `0.538` | `+0.140` |
| `[0.5, 0.7)` | 19 | `0.617` | `0.684` | `+0.067` |
| `[0.7, 0.9)` | 24 | `0.838` | `0.875` | `+0.037` |
| `[0.9, 1.0)` | 412 | `0.998` | `0.998` | `-0.0003` |

### Scenario Sanity Check (`risk_by_scenario_v1.csv` — *Internal Consistency ONLY*)
> Scenarios were generated by design in Stage 2; this verifies internal consistency, NOT real-world validity.

| Scenario Type | Count | Mean Predicted Prob | Observed Rate | Mean Pred Shortage | Mean Obs Shortage |
|---|---:|---:|---:|---:|---:|
| `near_expiry` | 46 | `0.955` | `0.957` | `22.75` | `23.26` |
| `shortage_prone` | 59 | `0.892` | `0.864` | `22.80` | `21.48` |
| `normal` | 407 | `0.788` | `0.801` | `15.43` | `16.29` |
| `delayed_delivery` | 42 | `0.741` | `0.714` | `11.83` | `10.70` |
| `excess` | 66 | `0.087` | `0.091` | `3.47` | `3.78` |
