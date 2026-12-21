# KitchenIQ — Project Progress

> **Important framing:** KitchenIQ is a **synthetic proof of concept**, not a validated production system.
> Every simulated quantity, probability, and cost assumption is labelled as synthetic. Historical December 2025 backtests are never presented as current inventory or live predictions.
> **Recipes in `recipes.csv` are standardized assumptions, not learned from data.**

## Completed Stages

### Stage 0 — Read-Only Baseline Inspection (`2026-12-21`)
- Audited workspace tree, venv (`Python 3.15.2`), packages, 6 notebooks, 8 LightGBM models (`.pkl` + `.txt`), raw data, and processed files. Report: `reports/00_baseline.md`.
- Verified dataset identity: `data/raw/restaurant_sales.csv` (`91,375` rows × `54` cols, `5` outlets `OUT01`–`OUT05`, `25` menu items `M01`–`M25`, `2024-01-01`–`2025-12-31`, `is_synthetic == True` on 100% of rows).
- Verified all 8 LightGBM models load cleanly (`feature_match=True`, 75 features, `0.00e+00` `.pkl`/`.txt` parity).
- Verified `recursive_forecast_backtest.csv` directly matches all 8 columns required by NB06.
- Root cause of `NameError: name 'pred' is not defined` in NB06: out-of-order cell execution (Cell 5 run without Cell 1).
- Initialized Git (`master`), added `.gitignore`, created baseline commit `ad2476b` (51 files, no secrets).

### Stage 1 — Notebook 06, Recipes & Ingredient Demand (`2026-12-21`)
- Created `src/config.py`, `src/io_utils.py` (`read_csv_safe` with `keep_default_na=False, na_values=[""]`), `src/inventory/recipes.py`.
- Installed lightweight `pytest==9.2.0`; created `tests/test_recipes.py` (6/6 passing, including deterministic Paneer Butter Masala test: 50 servings × 150 g = `7.5 kg` paneer).
- Restructured and executed `notebooks/06_recipe_and_ingredient_demand.ipynb` from a fresh kernel (`0` errors).
- Saved non-destructive `_v2` outputs (`ingredient_demand_daily_v2.csv`, `ingredient_demand_weekly_v2.csv`, `recipe_tag_comparison_v2.csv`, `ingredient_demand_metadata_v2.json`, `recipe_planning_v2.sqlite`); verified `max_abs_diff = 0.0` vs v1 on daily (`4,340` rows) and latest-origin weekly (`155` rows).
- Audited D7 (`recipes.csv` vs `ingredient_tags`): `2` exact synonym matches (`M08`, `M21`), `2` coarse expansions only (`M18`, `M19`), `21` mismatches. `recipes.csv` stays the source of truth.
- **Note:** Recipes in `recipes.csv` are standardized assumptions, not learned from data.

### Stage 2 — Synthetic Inventory & Supplier Simulation (`2026-12-21`)
- Created modular simulation package:
  - `src/inventory/sim_config.py` (all simulation parameters, fictional Nagpur coordinates, 31 ingredient specs, 8 fictional suppliers, 5 single-source specialty ingredients, 12 policy parameters, scenario mix & cover-day distributions, seed `42` from `src/config.py`)
  - `src/inventory/schema.py` (SQLite DDL with primary keys, foreign keys, `CHECK` constraints, and 7 indexes across 11 tables)
  - `src/inventory/simulate.py` (deterministic `numpy.random.default_rng(seed)` generator anchored strictly to pre-origin 28-day raw consumption)
  - `src/inventory/validate.py` (`28` structural, identity, MOQ/pack-size, supplier diversity, capacity, and scenario-mix checks)
- Generated CSV copies and FK-enforced SQLite database under `data/simulated/` (`kitcheniq_simulation.sqlite`, `simulation_metadata.json`, 11 CSVs):
  - `outlets` (`5`), `ingredients` (`31`), `storage_capacity` (`15`), `suppliers` (`8`), `supplier_items` (`297`: `26` multi-source, `5` single-source ingredients; `155/155` outlet-ingredient pairs covered), `transfer_costs` (`20` directed pairs), `policy_parameters` (`12`), `inventory_batches` (`1,680` FEFO batches across 4 origins), `pending_purchase_orders` (`184`: `71` on_time, `71` delayed, `42` partially_delivered), `scheduled_deliveries` (`184`), `scenario_labels` (`620`, test/evaluation only).
- **Validation result:** **`28/28` rules passed, `0` violations** (`max_capacity_utilization = 0.500`, `PRAGMA foreign_key_check = []`).
- **Scenario mix (`n=620`, 155 per origin):**
  - `normal`: `407` (`65.6%`, target `64%`)
  - `excess`: `66` (`10.6%`, target `10%`)
  - `shortage_prone`: `59` (`9.5%`, target `10%`)
  - `near_expiry`: `46` (`7.4%`, target `8%`)
  - `delayed_delivery`: `42` (`6.8%`, target `8%`)
- **Anti-leakage proof:** Worked example `OUT01` + `ING017` (Paneer) at `2025-11-30` sizes stock from `(2025-11-02, 2025-11-30]` (`28d total = 793.300 kg`, `avg_daily = 28.3321 kg/day`, `safety_stock = 28.332 kg`, `reorder_point = 70.830 kg`, `target_cover = 2.090 d`, `actual = 59.201 kg` in `2` batches). Unit test perturbs post-origin demand by `100x + 999` and confirms identical output.
- **`scenario_labels` isolation:** Grep confirms only `schema.py` (DDL), `simulate.py` (writer), and `validate.py` (validation) reference `scenario_labels`.
- Created `reports/database_schema.md`.
- Created `tests/test_simulation.py` — full suite **`pytest -v tests/`: `10/10` passed in `2.89s`** (same-seed hash identity, different-seed divergence, validation & SQLite FKs, anti-leakage perturbation).
- Created and executed `notebooks/07_inventory_and_supplier_simulation.ipynb` from a fresh kernel (`exec=1..6`, `0` errors, `163,378` bytes).

### Stage 3 — Probabilistic Stock-Out Risk Estimation (`2026-12-21`)
- Measured distinct joint residual vectors per horizon in the 4-origin backtest: **only `4` per horizon (`h=1..7`)** — well below `30`, so direct multi-horizon bootstrapping was rejected.
- Created `src/inventory/risk_config.py`, `src/inventory/risk.py`, and `src/inventory/risk_eval.py`:
  - **Chosen method:** 7-day moving-block bootstrap of signed 1-step joint residual vectors (`actual - p50`) from the **validation split only** (`2025-10-01`–`2025-11-30`, `61` dates → `55` contiguous 7-day blocks across all 5 outlets × 25 items), scaled per horizon by measured ratios `(1.028, 1.138, 1.217, 1.197, 1.145, 1.283, 1.108)`. Preserves cross-item/cross-outlet correlation (`P90=+0.220`), lag-1 autocorrelation (`+0.513`), heteroscedasticity, and signed under-prediction bias.
  - Simulates menu-item demand (`n_sims=2000`, `seed=42`, single `numpy.random.default_rng`), clips at zero, converts through `recipes.csv` (standardized assumptions, not learned from data), models supplier delivery lead-time jitter/reliability/partial fills, and projects daily **FEFO** inventory (deliveries/transfers → expiry → FEFO serve from usable stock).
  - Never reads `scenario_labels` or planning-week realized demand inside `risk.py` (only `risk_eval.py` reads `scenario_labels` for internal consistency checks).
- Saved outputs: `data/processed/stockout_risk_v1.csv` (`620` rows), `stockout_risk_daily_v1.csv` (`4,340` rows), `residual_analysis_v1.json`, `stockout_risk_metadata_v1.json`, `risk_evaluation_v1.json`, `risk_reliability_v1.csv`, `risk_by_scenario_v1.csv`, plus tables `stockout_risk_v1` and `stockout_risk_daily_v1` inside `data/simulated/kitcheniq_simulation.sqlite`.
- Conservation check: `max_conservation_error = 8.53e-14`, `min_stock_seen = 0.0`, `min_shortage_seen = 0.0`.
- Risk classes (`n=620`, synthetic replay, no new replenishment POs yet): `critical=457`, `low=114`, `medium=27`, `high=22`. *(High critical count occurs because Stage 2 `normal` cover `3.5–6.0` gross / `~3.2–5.5` usable days < `7`-day horizon with only `22%` open POs.)*
- **Measured realized replay evaluation (`simulation on synthetic data`; *uses realized weather, so results are optimistic*):**
  - Brier score: **MC `0.0252`** vs Deterministic `p50` baseline **`0.0306`**.
  - Classification: MC @ `0.50` (`acc=0.9645, prec=0.9780, rec=0.9737, F1=0.9759, FN=12`); MC @ `0.20` (`rec=0.9891, FN=5`); Det `p50` (`acc=0.9694, prec=0.9888, rec=0.9694, F1=0.9790, FN=14`).
  - Simulated item P10–P90 vs actual Dec: coverage **`80.31%`** (`below=7.93%`, `above=11.76%`), `median - actual` bias **`-2.0635`**.
  - **Is risk underestimated?** **YES (slightly):** observed rate **`0.7371`** vs MC mean predicted **`0.7327`** (bias **`-0.0044`**); observed shortage `15.5919` vs MC expected `15.1557` (`-2.8%`). Mid-prob bins `[0.3, 0.9)` show positive `obs - pred` gaps (`+0.037` to `+0.140`).
- Created `reports/risk_assumptions.md`, `tests/test_risk.py` (**`16/16` total pytest tests passed**), and executed `notebooks/08_stockout_risk_estimation.ipynb` from a fresh kernel.
- **Renamed in documentation as `stress_test_v1`** (all v1 tables, CSVs, and notebooks preserved untouched).

### Stage 3b — Realistic Initial Stock via Warm-Up Simulation (`warmup_v2`, `2026-12-21`)
- **Frozen policy config committed BEFORE execution:** `src/inventory/warmup_config.py` committed at **`c27e89d`** (`2026-12-21 11:47:55 +0530`) — **0 parameters changed after seeing results**.
- Created `src/inventory/warmup.py` (28-day pre-origin continuous-review `(s, S)` warm-up with pre-warm-up initialization `(origin-56d, origin-28d]`, FEFO, expiry, supplier lead times/reliability/partial fills, and causal perturbations for `shortage_prone`, `delayed_delivery`, `excess`, `near_expiry`).
- Generated `_v2` tables in `data/simulated/` and `kitcheniq_simulation.sqlite` (`inventory_batches_v2`: `852` batches, `pending_purchase_orders_v2`: `249` POs [`140` delayed, `102` on_time, `7` partially_delivered], `scheduled_deliveries_v2`: `249`, `scenario_labels_v2`: `620`, `warmup_conservation_v2`: `620`).
- **Validation:** **`28/28` rules passed, `0` violations**, `max_warmup_conservation_error = 5.26e-13`, `max_storage_utilization = 0.282`.
- Re-ran unchanged Stage 3 risk engine (`src/inventory/risk_v2.py`, `src/inventory/risk_eval_v2.py`; `max_conservation_error = 7.11e-14`, `n_sims=2000`, `seed=42`).
- **Side-by-side `stress_test_v1` vs `warmup_v2` (synthetic replay; *uses realized weather, so results are optimistic*):**
  - Risk classes: `v1` `critical=457, high=22, medium=27, low=114` → `v2` **`critical=360, high=44, medium=68, low=148`**.
  - Observed stock-out rate: `v1 = 0.7371` → `v2 = 0.6016` (mean MC pred `0.5890`, bias **`-0.0127`** underestimated).
  - Prob quantiles `p25/p50/p75`: `v1 = 0.340/1.000/1.000` → `v2 = 0.058/0.861/1.000`.
  - **Easy vs uncertain Brier score (`easy` = `<0.05` or `>0.95`; `uncertain` = `[0.05, 0.95]`):**
    - `stress_test_v1`: all `0.0252` vs det `0.0306` | easy (`519`, `83.7%`) `0.0055` vs `0.0058` | uncertain (`101`, `16.3%`) **`0.1269` vs `0.1584`**.
    - `warmup_v2`: all **`0.0454` vs `0.0613`** | easy (`442`, `71.3%`) `0.0087` vs `0.0090` | uncertain (`178`, `28.7%`) **`0.1366` vs `0.1910`**.
  - Realized replay caveat added to `reports/risk_assumptions.md`: reuses the simulator's own FEFO dynamics, so it measures demand-forecast and supplier uncertainty only and does NOT validate the simulator against reality.
- Created `tests/test_warmup_v2.py` and executed new non-destructive notebooks `notebooks/07b_warmup_inventory_v2.ipynb` and `notebooks/08b_stockout_risk_v2.ipynb` from fresh kernels (`20/20` tests passed, commits `c27e89d` & `218f5c7`).

### Stage 4 — Optimization & Recommendations (`2026-12-21`)
- **Frozen config committed BEFORE engine:** `src/optimization/opt_config.py` committed at **`3b9a1da`** (`2026-12-21 11:55:57 +0530`) — **0 parameters modified after seeing results**.
- Installed lightweight `pydantic==2.14.4` for strict validated recommendation schemas.
- Created `src/optimization/models.py`, `src/optimization/engine.py`, `src/optimization/evaluate.py`, `tests/test_optimization.py`, `reports/optimization_assumptions.md`, and executed `notebooks/09_inventory_optimization.ipynb` from a fresh kernel (`0` errors, `146,942` bytes).
- **Primary variant (`warmup_v2` — CRN, *simulation on synthetic data; uses realized weather, so results are optimistic*):**
  - Proposed recommendations (`378`, ALL `status='proposed'`, **0 executed**): `286` `purchase_order`, `74` `escalation` (`not_preventable_by_ordering`), `11` `promotion` *(separate)*, `7` `transfer`.
  - Feasibility (`620` cases): `258` `no_shortage`, `282` `resolved_by_po`, `74` `not_preventable`, `4` `resolved_by_both`, `2` `resolved_by_transfer`.
  - Unmitigated vs mitigated mean MC stock-out probability: `0.5883` (`do_nothing`) → `0.2317` (`baseline_sS`) → **`0.2261`** (`proposed_heuristic`).
  - **Primary (realized demand, CRN supplier):**
    - `do_nothing`: SO `61.33%`, unmet `10,392.60`, SL `66.53%`, total `INR 7,219,131.72`
    - `baseline_sS`: SO **`23.59%`**, unmet **`2,660.31`**, SL **`91.43%`**, waste **`440.21`**, proc `INR 4,711,619.34`, total `INR 6,726,641.32`
    - `proposed_heuristic`: SO `24.74%`, unmet `2,799.66`, SL `90.98%`, waste `774.12`, proc `INR 2,644,456.34`, transfer `INR 1,961.63`, total **`INR 4,711,871.47`**
  - **Cost-accounting caveat (reported honestly):** `baseline_sS` slightly beats `proposed_heuristic` on operational service level (`91.43%` vs `90.98%`), unmet qty (`2,660` vs `2,800`), and expiry waste (`440` vs `774`). Lower total cost for `proposed_heuristic` is dominated by **`INR 2.07M` less cash procurement spend** because ending stock at day 7 receives **no salvage value credit**.
  - **Sensitivity (`0.5x`/`1.0x`/`2.0x` penalty):** **Ranking changes at `0.5x`** (`do_nothing` #1 at `INR 3.65M` < `proposed_heuristic` `3.76M` < `baseline_sS` `5.78M`); `1.0x`/`2.0x` rank `proposed_heuristic` < `baseline_sS` < `do_nothing`.
  - **Promotions (separate, EXCLUDED from headline):** `11` promos (`SIMULATED +30%` uplift, `15%` discount), `19.96` units targeted, setup cost `INR 2,750`, simulated net benefit `INR 13,988.72`.
- **Secondary variant (`stress_test_v1`, reported separately):** `461` recs (`396` PO, `46` escalation, `11` transfer, `8` promo); realized SL: `do_nothing` `68.34%` / `baseline_sS` `95.35%` / `proposed_heuristic` `95.83%`.
- **Post-Stage-4 evaluation accounting fixes (`evaluate.py` ONLY — both added AFTER seeing results):**
  - `opt_config.py`, `engine.py`, and all recommendation CSVs were **NOT** modified (verified empty `git diff`).
  - Added (1) end-of-horizon on-hand salvage credit (usable unexpired ending stock) and (2) end-of-horizon in-transit credit (ordered but not yet received, excluding cancelled/failed orders and items expired on arrival), both valued at `default_unit_cost` identically for all 3 policies.
  - **HEADLINE RESULT FLIPPED under full cutoff accounting (on-hand + in-transit):** `baseline_sS` beats `proposed_heuristic` on **both** datasets, **both** demand modes, and **all three** penalty multipliers (`0.5×`/`1.0×`/`2.0×`) — ranking changed? **`False`**!
  - **`warmup_v2` realized (`1.0×`, No-Salvage | On-Hand | On-Hand+In-Transit):**
    - `do_nothing` (`in_transit=454.18`, `INR 108,958.93`): `7,219,131.72` | `6,748,240.13` | `6,639,281.21`
    - **`baseline_sS`** (`in_transit=9,205.64`, `INR 1,574,626.75`): `6,726,641.32` | `4,378,652.01` | **`2,804,025.26`** (**#1**)
    - `proposed_heuristic` (`in_transit=762.32`, `INR 156,700.56`): `4,711,871.47` | `3,090,538.65` | `2,933,838.09` (**#2**)
  - **`stress_test_v1` realized (`1.0×`, No-Salvage | On-Hand | On-Hand+In-Transit):**
    - `do_nothing` (`in_transit=57.07`, `INR 8,677.15`): `6,674,726.63` | `6,393,970.02` | `6,385,292.88`
    - **`baseline_sS`** (`in_transit=8,688.49`, `INR 1,490,604.14`): `6,006,711.84` | `3,712,871.72` | **`2,222,267.59`** (**#1**)
    - `proposed_heuristic` (`in_transit=519.64`, `INR 74,551.78`): `4,147,595.59` | `2,448,905.10` | `2,374,353.32` (**#2**)
  - **Waste diagnostic (no tuning):** **100%** of the extra waste under `proposed_heuristic` comes from **`ING012` Milk (shelf life = 4d)**: deterministic trace `27.36 L` (`baseline_sS`) vs **`403.53 L`** (`proposed_heuristic`, `+376.16 L`; every other ingredient `0.00` diff). Cause: one-shot upfront PO covers full 7-day need + buffer arriving early, exceeding Milk's 4-day shelf life, whereas `baseline_sS` orders smaller rolling tranches (`<= 2d` cycle).
- **Full pytest suite:** **`26/26` passed in `15.31s`** (includes tight-capacity fixture, cold-chain block, expiry buffer, pack/MOQ, unpreventable escalation, hand-computed transfer/PO/promo, anti-leakage perturbation, and determinism).
- **Note on scenario labels:** Do NOT describe scenario types as causal (e.g., `delayed_delivery` has lower mean risk than `normal` in the data). Describe `scenario_labels` solely as an internal consistency check.
- **Note on Stage 3 risk terminology:** Always call Stage 3 risk **"unmitigated risk"** (no new orders, transfers, or promotions during horizon).

### Stage 5 — Grounded Policy RAG, Tool Layer & Human Approval (`2026-12-21`)
- **Zero modifications to frozen Stage 4 files** (`opt_config.py`, `engine.py`, `evaluate.py`, and all saved Stage 4 results untouched — verified empty `git diff`).
- Created 6 short **synthetic** policy documents under `policies/` matching **all 12** `policy_parameters.csv` entries verbatim:
  - `policies/purchasing_policy.md` (`baseline_sS` default, `proposed_heuristic` labelled alternative — never claimed better)
  - `policies/transfer_policy.md`, `policies/promotion_policy.md`, `policies/cold_chain_policy.md`, `policies/expiry_policy.md`, `policies/escalation_policy.md`
- Created `.env.example` (optional empty env vars only; no API keys in code; no heavy deps installed).
- Created `src/agent/` package:
  - `src/agent/rag.py`: offline TF-IDF section-level retriever (`scikit-learn`, already installed), returns `doc_name`, `section`, `text`, `score`, plus untrusted-data prompt-injection flagging and relevance abstention threshold (`0.14`).
  - `src/agent/baseline_adapter.py`: non-destructive adapter generating **`28` validated Pydantic day-0 `Recommendation` objects** for the default `baseline_sS` policy (`data/processed/recommendations_baseline_sS_v2.csv` + SQLite table `recommendations_baseline_sS_v2`).
  - `src/agent/tools.py`: `get_stockout_risk` (unmitigated risk), `get_recommendations` (defaults to `baseline_sS`), `search_policy`, human-only `approve_recommendation` / `reject_recommendation` (`proposed -> approved|rejected`, blocks `actor_type != 'human'`), simulated `execute_recommendation` gate (`PermissionError` unless `approved`), and immutable SQLite `approval_audit_log` (`who`, `when`, `what`, `reason`).
  - `src/agent/assistant.py`: `MockOfflineLLMClient` + `KitchenIQAssistant` enforcing citations, verbatim tool numbers, safe abstention on unanswerable queries, prompt-injection defence, and refusal of chat approval commands.
- Created `tests/test_agent_rag.py` — full suite **`pytest -v tests/`: `32/32` passed in `23.30s`** (all 12 policy numbers verified, unapproved/rejected execution blocked, LLM approval blocked, audit log verified, unanswerable refused, prompt injection ignored, default policy = `baseline_sS`, grounded citations & verbatim numbers).
- **Stage 5 audit & hardening fixes (`2026-12-21`, zero edits to `opt_config.py`, `engine.py`, `evaluate.py`):**
  - **Day-0-only scope notice:** The `baseline_sS` adapter exposes **day-0 orders only (`28` rows)**. **Stage 4 evaluation results evaluate rolling 7-day `(s, S)` replenishment and do NOT evaluate those `28` rows alone.** Stated explicitly in `baseline_adapter.py`, `tools.py`, `assistant.py`, and here.
  - **Trace — `OUT01 ING017` (Paneer) on `2025-11-30`:** on-hand usable `3.53 kg` (`3.98 - 0.45` reserved, expires `2025-12-03`), delayed pipeline PO `POV2_20251130_0005` (`SUP04`, `lt_mean=1.5d`, `76.0 kg`, delayed `3d` to `2025-12-03`), `avg_daily_p50 = 27.4885 kg/d`, `s = 68.721 kg`, `IP = 3.53 + 76.00 = 79.53 kg > s`. Because `(s, S)` counts the delayed PO in `IP`, it emits **no day-0 PO**, while unmitigated risk hits **`1.000` (`critical`, `126.4554 kg` expected shortage)**.
  - **Critical/high unmitigated-risk items without a day-0 `baseline_sS` recommendation:** **`376` of `404`** (`data/processed/critical_high_no_baseline_day0_v2.csv`: `2025-11-30` `84` crit / `11` high; `2025-12-07` `86` / `11`; `2025-12-14` `79` / `9`; `2025-12-21` `83` / `13`). Agent now flags these explicitly for **human escalation** without inventing any quantity (`escalation_required=True`).
  - **Read-only agent guarantee:** AST + runtime test prove `src/agent/assistant.py` has **NO code path** to call `approve_recommendation`, `reject_recommendation`, or `execute_recommendation` — even if `actor_type='human'` is passed in the prompt. Full suite: **`35/35` passed in `24.61s`**.

## Observed Metrics (Upstream Models — Unchanged, Read-Only)
- **Validation 1-step (Oct–Nov 2025, `n=6,974` active):** coverage `80.01%`, mean width `22.35`, below `9.41%`, above `10.58%`, symmetric padding `0.22929`.
- **Retrospective Test 1-step (Dec 2025, `n=3,413` active):** `point` WAPE `17.70%` (MAE `7.69`, Bias `-1.56`), `p50` WAPE `17.77%` (MAE `7.72`, Bias `-2.14`); calibrated coverage `78.32%`, below `8.26%`, above `13.42%`. *(uses realized weather, so results are optimistic)*
- **Recursive Multi-Horizon Backtest (Dec 1–28, 2025, `n=3,077` active):** `point` MAE `8.01`, WAPE `18.55%`; calibrated coverage `77.12%`, below `7.93%`, above `14.95%`. *(uses realized weather, so results are optimistic)*

## Confirmed Limitations & Risks
- **D1 — Zero historical stock-outs:** `restaurant_sales.csv` has `0` stock-outs and `0` lost sales. Stock-out risk uses explicitly labelled synthetic opening stock and simulated demand paths — never learned from historical stock-outs.
- **D2 — Realized weather proxy:** Upstream forecasts **use realized weather, so results are optimistic**. Carry this note on every forecast metric, chart, and table.
- **D3 — Under-coverage & negative bias in recursive replay:** Recursive coverage is `77.12%` (`14.95%` above P90) vs `80%` target, with negative bias. Stage 3 stock-out simulation must resample **multi-horizon recursive residuals**, not 1-step conformal padding.
- **D4 — Partial December backtest window:** `2025-12-01` to `2025-12-28` only; Dec 29–31 are excluded and not extrapolated.
- **D5 — Literal `'None'` CSV parsing trap:** Handled by `src/io_utils.py::read_csv_safe` in all new modules, tests, and notebooks `06`–`07`. Legacy notebooks `01`–`05` are frozen per user decision.
- **D6 — Summed planning scenarios:** `scenario_low`, `scenario_central`, `scenario_high` are summed menu-level scenarios, not calibrated joint ingredient quantiles.
- **D7 — Recipe vs `ingredient_tags` mismatches:** `21` mismatches, `2` coarse expansions, `2` exact synonym matches (`recipe_tag_comparison_v2.csv`). **Recipes in `recipes.csv` are standardized assumptions, not learned from data.**
- **D8 — Legacy notebooks frozen:** Notebooks `01`–`05` are kept frozen; do not edit them.

## Key Decisions
1. Stock-out risk will use explicitly labelled synthetic opening stock and simulated demand paths (no historical stock-outs exist).
2. Keep existing models/calibration; do not retrain. Always note `"uses realized weather, so results are optimistic"`.
3. Carry D3 (`77.12%` coverage, negative bias) into Stage 3 using multi-horizon recursive residual resampling.
4. Keep legacy notebooks `01`–`05` frozen (do not edit them).
5. Recipes in `recipes.csv` are standardized assumptions, not learned from data — state this in `PROGRESS.md` and every document reporting ingredient quantities.
6. Never overwrite v1 processed outputs; Stage 1 wrote `_v2` outputs and Stage 2 wrote to `data/simulated/`.
7. Do not tune Stage 2 simulation parameters to make downstream results look good; `scenario_labels` is strictly evaluation/test only.

### Stage 3c / Option B (`v3` Leakage-Free Snapshots, Reruns & Stage 5 Triage) — COMPLETE
- **Code committed BEFORE rerun:** commit `4393d35` (`2026-12-21 12:47:33 +0530`). Zero diff on frozen `opt_config.py`, `engine.py`, `evaluate.py`, `warmup_config.py`. Legacy `v1`/`v2` tables untouched.
- **Audit (`snapshot_v3.py`):** `0` violations across both datasets (`future_procurement_date=0`, `future_order_date=0`, `actual_arrival_le_origin=0`). Legacy leaks removed: `warmup` `80/140` delayed POs with `expected > origin` + `15` mislabelled `on_time` overdue; `stress` `15/71` delayed POs with `expected > origin` + `54` mislabelled `on_time` overdue.
- **Decision-time PO model (`risk_v3.py`):** single delay draw (no double counting) + separate partial-fill quantity draw. Overdue assumption (`is_overdue == 1`): `DiscreteUniform[low, high]` days past `origin + 1d` (`earlier=[0,1]`, `baseline=[0,3]`, `later=[1,5]`).
  - Overdue sensitivity (`mean_stockout_prob`): `warmup` `0.5458` / `0.5575` / `0.5709`; `stress` `0.7174` / `0.7260` / `0.7471`.
- **Unmitigated risk `v2` vs `v3` (`n=620`):**
  - `warmup`: Brier `0.0454` → **`0.0712`** (easy `445`: `0.0149`, uncertain `175`: `0.1366` → **`0.2143`**), bias `-0.0127` → **`-0.0441`**, obs `0.6016`, pred `0.5575`, classes `C=340, H=47, M=62, L=171`.
  - `stress`: Brier `0.0252` → **`0.0319`** (easy `534`: `0.0072`, uncertain `86`: `0.1269` → **`0.1854`**), bias `-0.0044` → **`-0.0111`**, obs `0.7371`, pred `0.7260`, classes `C=450, H=24, M=16, L=130`.
- **Optimization & evaluation (`run_v3.py`, realized demand `1.0x`, `on-hand + in-transit`):** `baseline_sS` remains #1 across `0.5x/1.0x/2.0x` on both datasets (`ranking_changed_with_both=False`).
  - `warmup_v3`: `baseline_sS` **INR 2,578,434.34** (SL `92.62%`, waste `443.01`, in-transit `1,522,155.40`) < `proposed_heuristic` INR 3,196,131.63 (SL `89.48%`, waste `758.01`, in-transit `118,552.12`) < `do_nothing` INR 6,421,982.62. (vs `warmup_v2`: `2,804,025.26` < `2,933,838.09` < `6,639,281.21`).
  - `stress_v3`: `baseline_sS` **INR 2,140,496.15** (SL `95.84%`, waste `1,034.49`) < `proposed_heuristic` INR 2,435,674.37 (SL `95.27%`, waste `1,331.97`) < `do_nothing` INR 6,295,495.88.
  - Residual caveat documented in `reports/v3_leakage_audit.md`: frozen `evaluate.py:204` seeds `baseline_sS`'s rolling `in_transit_po_arr` from `base_scheduled_arrivals[:, :h_days]` (eval-only timing inside `h < 7` during realized replay only; MC replay is strictly decision-time). → **FIXED in `src/optimization/evaluate_v3.py` below!**
- **Causal `baseline_sS` replay fix (`evaluate_v3.py`, code commit `c0e79d4` at `2026-12-21 12:54:48 +0530` before rerun):**
  - Zero edits to frozen `evaluate.py`, `engine.py`, `opt_config.py`, `warmup_config.py`; zero tuning or policy-rule changes.
  - On day `h`, POs hit physical stock only when `arr_off == h`; `on_order_now` includes only POs with `arr_off > h` (including `arr_off >= 7`, post-day-7 pre-origin POs) using decision-time `remaining_qty`; all 3 policies credit post-day-7 pre-origin POs identically in `in_transit_credit_inr`.
  - **Old `v3` vs Fixed `v3` (`on-hand + in-transit`, realized demand):**
    - `warmup` (`5` pre-origin POs arrive past day 7; `do_nothing` `6,421,982.62` & `proposed_heuristic` `3,196,131.63` unchanged at `1.0x`):
      - `baseline_sS` `0.5x`: `1,771,590.30` → **`1,814,264.36`** (+42,674.06)
      - `baseline_sS` `1.0x`: `2,578,434.34` → **`2,724,724.05`** (+146,289.71; SL `92.62%`→`92.01%`, SO freq `22.00%`→`22.39%`, in-transit `1,522,155.40`→`1,474,921.76`)
      - `baseline_sS` `2.0x`: `4,192,122.41` → **`4,545,643.41`** (+353,521.00)
      - Ranking unchanged (`baseline_sS` < `proposed_heuristic` < `do_nothing`).
    - `stress` (`0` pre-origin POs arrive past day 7): **exact 0.00 diff** across all policies and multipliers (`0.5x` `1,697,127.24`, `1.0x` `2,140,496.15`, `2.0x` `3,027,233.98` for `baseline_sS`).
  - **18 `OTHER` triage items (`data/processed/triage_other_review_v3_warmup.csv`, all flagged `human_review_required=1`):** `17` trigger a `baseline_sS` order that arrives `1–6` days *after* `earliest_likely_stockout_date` (with `0` overdue POs and stockout `>= origin + min_lt`); `1` (`2025-11-30 OUT03 ING011`, high, prob `0.3155`, short `0.43`) had no `p50` trigger in horizon (MC upside risk).
- **Stage 5 triage (`triage_v3.py`, `warmup_v3`):** `387` critical/high items (`28` covered by day-0 `baseline_sS` adapter — day-0 only, not full rolling eval; `359` unrecommended). Mutually exclusive counts (`a, b, c, OTHER`): **`URGENT=27`**, **`DELAYED_PIPELINE=46`** (`is_overdue == 1` only), **`LATER_ORDER_EXPECTED=268`**, **`OTHER=18`**. Escalated (`a + b`): **`73`** rows ranked by `expected_shortage_before_arrival`, zero invented quantities.
- **Full pytest:** `41 passed, 2713 warnings in 39.37s` (includes date+quantity perturbation test, single-delay-draw test, eval-only assertion, triage isolation, and AST check).
- **Audit report:** `reports/v3_leakage_audit.md`.

### Stage 6: React Dashboard + FastAPI Backend (`v3` / `v3_fixed` Only) — COMPLETE
- **Non-breaking `v3_warmup` default:** `src/agent/tools.py` and `src/agent/assistant.py` now default to `dataset_version='v3_warmup'` (never silently serving superseded `v2`). `tests/test_agent_rag.py` explicitly passes `dataset_version='v2'` with zero weakened assertions.
- **Cross-policy conflict guard:** `KitchenIQTools._transition_status` raises `ApprovalConflictError` (`HTTP 409`) if approving both a `baseline_sS` and a `proposed_heuristic` `purchase_order` for the same `(outlet_id, ingredient_id, origin)`, in addition to blocking double approval/rejection (`HTTP 409`).
- **FastAPI backend (`src/api/main.py`, `127.0.0.1:8000`):** wraps `v3` / `v3_fixed` JSON/CSV outputs and `KitchenIQTools`/`KitchenIQAssistant` with zero edits to policy, risk, evaluation code, or saved results. Dedicated `data/simulated/approvals_v3.sqlite` is gitignored; tests use `tmp_path` SQLite DB. AST test confirms `src/api/**` never reads eval-only arrivals, `scenario_labels`, or superseded `v2` files.
- **React + Vite + TypeScript + Tailwind v4 + Recharts (`frontend/`, `127.0.0.1:5173`):** 5 screens (`Overview`, `Stock-Out Risk`, `Escalations [warmup only]`, `Recommendations [warmup only]`, `Assistant [read-only, no LLM]`), zero hardcoded/recalculated numbers, persistent synthetic/historical/realized-weather banner, dataset switch hidden on `warmup only` screens, prominent unauthenticated simulated-approval warning.
- **Pinned dependencies:** `requirements-stage6.txt` (`fastapi==0.168.3`, `uvicorn==0.58.0`, `httpx==0.29.0`, etc.) and `frontend/package.json` (`--save-exact`) + `frontend/package-lock.json` committed. Built using portable Node (`<path-to-portable-node>`, `npm.cmd`); zero global installs.
- **Verification:** `pytest -q tests/` → **`55 passed, 2713 warnings in 25.11s`**; `npm.cmd run build` → **passed (`353ms`)**; live browser smoke test verified all 5 screens (`0` console errors, `0` failed HTTP requests across `42` requests), including `warmup_v3` ↔ `stress_v3` switch, `critical` filter (`340` rows), `URGENT (27)` / `DELAYED_PIPELINE (46)` / `OTHER (18)` tabs, simulated approval (`BASEV3_20251130_0001` → 1 audit row, buttons disabled), and Assistant `v3_warmup` citation + approval refusal.
- **README.md updated** with Windows PowerShell Stage 6 run steps. Committed locally; **not pushed**.

### Stage 7: Live Cafe Home (`today` + 7 Days), Synthetic 2026 Continuation & CSV Uploads — COMPLETE
- **New synthetic continuation generator (`src/forecasting/extend_2026.py`):** Original `generate_dataset.py` is absent from the repo; built a clearly labelled new statistical continuation (`synthetic_continuation_v1`, seed `2068`) generating `44,250` rows (`2026-01-01`–`2026-12-20`) under `data/extended/synthetic/restaurant_sales_2026_synthetic.csv` (never modifying `data/raw/restaurant_sales.csv`).
- **75-feature builder (`src/forecasting/features.py`):** Exact parity verified against `forecast_features.csv` on `2025-12-01 OUT01 M01`. Supports optional upcoming calendar/events/promos CSV (`data/extended/optional_calendar_events.csv`).
- **No-key live weather (`src/forecasting/weather.py`):** Open-Meteo Nagpur (`21.1466, 79.0882`) returned **HTTP 200** (`weather_source=open_meteo_live`, `0` fallback days); labelled `historical_monthly_fallback` retained if blocked.
- **Recursive live forecast (`src/forecasting/live_engine.py`):** Uses system date (`today=2026-12-21`, `yesterday=2026-12-20`, `stale=False`). Never silently fills gaps (`"data stale, upload sales till <yesterday>"` if stale). Saved `1,000` rows (`8` days × `5` outlets × `25` items) to `data/extended/synthetic/live_forecast_today.csv`.
- **2026 rolling backtest vs `same_weekday_last_week` (`lag_7`, `50` weekly origins `2026-01-04`–`2026-12-13`):**
  - LightGBM `p50`: `MAE=8.40`, `WAPE=23.68%`, `bias=-1.99`, `P10–P90 coverage=69.08%`.
  - `same_weekday_last_week` (`lag_7`): `MAE=10.44`, `WAPE=29.43%`, `bias=-0.01`.
  - Winner by WAPE: **`LightGBM`** (synthetic 2026 continuation backtest — not real-world accuracy).
- **CSV uploads (`src/forecasting/uploads.py`, zero new pip deps via JSON `csv_text`):** `POST /api/cafe/upload-{sales,stock,calendar}` with strict validation (no future sales dates, no negatives, no duplicates, known IDs, `discount_pct <= 25%`). Uploaded sales are **added to `raw 2024–2025` history** and kept strictly separate in `data/extended/uploaded/` (gitignored).
- **New default `CafeHomePage.tsx`:** Shows today's dishes & revenue with `P10–P90` range, 7-day Recharts chart, recipe-derived prep list, conditional ingredient shortages (prompts for stock CSV when absent), 3 upload buttons, and 2026 backtest vs `lag_7`. Existing 5 screens preserved under sidebar.
- **Verification:** `pytest -q tests/` → **`62 passed, 2749 warnings in 52.60s`**; `npm.cmd run build` → **`✓ built in 537ms`**; live browser check verified `OUT01` (`₹1,82,720.85`, `943.4` plates) → `OUT02` (`₹2,34,876.17`, `1,102.7` plates), `0` console errors, `0` failed requests. Committed locally; **not pushed**.

### Stage 7b: Expiry Offers on Cafe Home — COMPLETE
- **Module (`src/forecasting/expiry_offers.py`):** Near-expiry window `0..3` days (`days_left < 0` expired strictly excluded from offers and partner stock). Demand allocated **FEFO** across unexpired batches (no double-counting).
- **Exact economics:** Fixed **`15.0%`** discount (matching `+30%` assumed uplift, `<= 25%` policy cap), `extra_plates = min(leftover_qty / qty_per_serving, 0.30 * normal_plates_before_expiry)`, remaining leftover displayed, partner ingredients must cover **normal forecast demand + extra plates**. `net_benefit_inr = extra_plates * (discounted_price - other_ing_cost) - normal_plates * discount_amt - 250.0` (does NOT double-count sunk expiring ingredient cost). Shows `offer` only when `net_benefit_inr > 0`; else `use_first` or `review`.
- **Governance:** Manager `approve`/`reject` stored in `expiry_offer_decisions` inside gitignored `approvals_v3.sqlite` (`409` on double decision; unauthenticated simulated approval; nothing published automatically).
- **Demo CSV (`src/forecasting/make_demo_stock.py` → `data/examples/sample_current_stock_demo.csv`):** Dates generated dynamically from `date.today()` (`2026-12-21`, un-tuned). Output: `expired_excluded = 1` (`ING012 Milk, 6.0 L, 2026-12-20`), `offer_count = 0`, `total_cards = 0` (`"No offer needed: near-expiry stock should be used by forecast demand"`).
- **Surplus demo CSV (`data/examples/sample_surplus_stock_demo.csv`, clearly labelled surplus demo scenario):** Same formula/thresholds, dates from `date.today()`, 1 expired batch excluded (`Milk 4.0 L`), 3 `OFFER` cards with explicit arithmetic breakdown: `Cream (ING009)` / `Dal Makhani` (`+₹4,900.34`, still left `66.15 L`), `Chicken (ING006)` / `Butter Chicken` (`+₹4,754.69`, still left `87.38 kg`), `Paneer (ING017)` / `Paneer Butter Masala` (`+₹2,170.90`, still left `63.79 kg`).
- **Live browser verification:** Uploaded both CSVs cleanly in UI (`0` console errors, `0` failed requests), verified empty-state text, verified Approve (`Cream` → `approved by Cafe Manager`) and Reject (`Paneer` → `rejected by Cafe Manager`), buttons removed after decision. Screenshots saved to `docs/screenshots/06_expiry_empty_demo.png`, `07_expiry_surplus_proposed.png`, `08_expiry_surplus_decided.png`.
- **Verification:** `pytest -q tests/` → **`66 passed, 2749 warnings in 49.81s`** (includes `tests/test_expiry_offers.py`: expired exclusion, FEFO no double-counting, hand-verified net benefit formula, partner-shortage block, demo date anchoring, `409` double decision); `npm.cmd run build` → **`✓ built in 593ms`**. Committed locally; **not pushed**.

### Stage 8 (Steps 1–2 only — Checkpoint before Steps 3–6): FEFO Stock Ledger, Shortage Risk & Shared Expiry Offers — COMPLETE
- **Modules created under `src/ledger/`:**
  - `stock_ledger.py`: SQLite ledger (`data/simulated/ledger_v1.sqlite`, gitignored) storing `stock_ledger_events`, `ledger_batches` (FEFO expiry order, expired batches excluded), `sales_depletion_applied` (`PRIMARY KEY (sale_date, outlet_id)` — idempotent auto-depletion on sales upload so re-uploads never deduct twice), and `ledger_po_pipeline` (`draft/approved/sent/received/rejected`; physical stock added only when delivery is recorded). Physical count corrections log variance against estimated stock.
  - `shortage_risk.py`: Reuses the **exact frozen `baseline_sS` rule** (`policy_parameters.csv` + `src/inventory/warmup_config.py` + primary supplier in `supplier_items.csv`), subtracting open `draft+approved+sent` POs so the same shortage is not ordered twice. Also exports `compute_expiry_offers_from_df(...)` so Expiry Offers reads from the **same FEFO ledger**.
  - `seed_demo_ledger.py`: Clearly labelled **DEMO** synthetic opening count (`OUT01`, anchored to `date.today()`): 4 near-shortage items (`ING006` Chicken `12 kg`, `ING017` Paneer `18 kg`, `ING012` Milk `10 L`, `ING004` Cabbage `4 kg`), 1 near-expiry surplus (`ING009` Cream `95 L`, `+2d`), and 1 expired batch (`ING012` Milk `3.5 L`, `-1d`). Fixed inline comment on `ING004` from Butter to Cabbage.
- **API & UI updates:**
  - `src/api/main.py`: Added `ledger_db_path` support in `create_app`, `GET /api/ledger`, `POST /api/ledger/event`, `POST /api/ledger/seed-demo`, `POST /api/ledger/po-pipeline`, and `GET /api/cafe/actions`; `/api/cafe/expiry-offers` now prefers the live ledger when populated; `/api/cafe/upload-sales` auto-runs idempotent `ledger.apply_sales_depletion`.
  - `frontend/src/pages/LedgerPage.tsx`: New `Stock Ledger` screen (`Load DEMO Opening Count`, event form, `Estimated stock` balances table, variance, expired excluded, recent events).
  - `frontend/src/pages/CafeHomePage.tsx`: Added **`Today's Actions — Shortage Risk (Estimated stock • baseline_sS)`** panel above Expiry Offers, and updated the Ingredient Shortages card to show `"Using Stock Ledger (Estimated stock)"` instead of `"Stock data required"` when ledger batches are active.
- **Zero edits** to frozen `data/raw/*`, `data/processed/*`, `models/*`, `src/optimization/*`, `src/inventory/*`, or legacy notebooks `01`–`05`.
- **Verification:**
  - `pytest -q tests/` → **`70 passed, 2749 warnings in 35.77s`** (includes 3 new tests in `tests/test_stage8_ledger.py`: FEFO/idempotency/physical count variance, PO pipeline subtraction + delivery + shared Expiry Offers, API endpoints).
  - `npm.cmd run build` → **`✓ built in 488ms`**.
  - Live browser check (`OUT01`, `0` console errors, `0` failed HTTP requests): seeded DEMO opening count (`31` rows, `32` events, `ING012` `3.50 L` expired excluded), recorded physical count correction (`ING017` `18 → 15 kg`, `Δ -3.00`), verified `Today's Actions` shows 4 `CRITICAL` triggers (`ING006` PO `135.00 kg`, `ING017` PO `126.00 kg`, `ING012` PO `40.00 L`, `ING004` PO `25.00 kg`), and verified `Expiry Offers` reads the same ledger (`1 expired batch(es) excluded`, Cream `ING009` / Dal Makhani `OFFER`, `15%`, `58` extra plates, BE `20.7%`, clears `1.9%`, `₹3,616.54`).
  - Screenshots saved to `docs/screenshots/10_stage8_ledger.png` and `docs/screenshots/11_stage8_home_actions.png`. Committed locally; **not pushed**.

### Stage 8 (Steps 3–4 + 3-Day Demo Depletion — Checkpoint before Steps 5–6): Dry-Run Supplier Email Drafts & TreeSHAP Manager Q&A — COMPLETE
- **3-day-prior DEMO opening count & worked reconciliation (`src/ledger/seed_demo_ledger.py`, `src/ledger/stock_ledger.py`):**
  - Demo opening count now seeds at `today - 3d` (`2026-12-18`) and automatically runs idempotent `apply_sales_depletion` across `2026-12-18`, `2026-12-19`, `2026-12-20` + `2.0 kg` DEMO waste on `ING017` Paneer.
  - Added `get_ingredient_reconciliation(...)` and UI **Worked Reconciliation** card (`Paneer (ING017)`: `Opening 105.00 kg − Sales × recipe 85.99 kg [−24.53, −31.95, −29.51] − Waste 2.00 kg = Current estimated stock 17.01 kg`, `identity_check_diff = 0.0000`).
  - Expired Milk demo batch (`3.50 L`) shifted to expire before `opening_date` (`2026-12-17`) so FEFO sales depletion must skip it too (fixing the test catch where `2026-12-20` was legitimately consumed first).
- **Step 3 — Supplier PO Email Drafts (`src/ledger/supplier_emails.py`):**
  - Full lifecycle inside `ledger_v1.sqlite`: `draft → approved → sent (dry-run preview until SMTP configured) → received` (or `rejected`).
  - Drafting creates a `draft` row in `ledger_po_pipeline` immediately (updating `on_order_qty` and blocking duplicate open PO drafts with `HTTP 409`). Editing allowed only while `draft`; human-only approve/reject (`HTTP 409` on double decision, `HTTP 403` on unapproved send, `HTTP 409` on double send); rejecting releases `on_order_qty`; physical stock added **only** on `mark_po_received`.
  - **Strict dry-run preview mode** until ALL required SMTP env vars (`KITCHENIQ_SMTP_HOST`, `KITCHENIQ_SMTP_USER`, `KITCHENIQ_SMTP_PASS`, `KITCHENIQ_TEST_EMAIL_TO`) are added in `.env` (added empty placeholders to `.env.example`). When configured, test mode sends **only** to `KITCHENIQ_TEST_EMAIL_TO`. Explicit UI notice everywhere: **`"Supplier replies are not read automatically."`**
- **Step 4 — Manager Q&A (`src/forecasting/explain_today.py`):**
  - 100% offline (`mock_offline_manager_qa`), **expected plates only** (explicitly states no customer/footfall count data exists).
  - Deterministic comparisons vs `lag_1`, `lag_7`, and `rolling_mean_28` + native LightGBM `booster_.predict(X, pred_contrib=True)` exact TreeSHAP contributions (`max_additivity_error = 1.4e-13`).
  - Uses mandatory phrasing **`"higher/lower than usual because the model weighs these inputs"`** and explicitly states **`"NOT proven real-world causes"`**.
- **UI & API:** Added `/api/emails/*` and `/api/cafe/{explain,qa}` routes (`src/api/main.py`), `Draft Email` button on `Cafe Home → Today's Actions`, Worked Reconciliation + Email Drafts/Edit/Approve/Reject/Dry-Run Preview/Receive + Audit Log on `Stock Ledger & Emails`, and `Manager Q&A (Today)` tab with TreeSHAP bar chart on `Manager Q&A & Policy`.
- **Verification:**
  - `pytest -q tests/` → **`75 passed, 2757 warnings in 38.54s`** (includes 5 new tests in `tests/test_stage8_steps3_4.py`).
  - `npm.cmd run build` → **`✓ built in 712ms`**.
  - Live browser check (`OUT01`, `0` console errors, `0` failed requests out of `50`): verified Paneer reconciliation (`17.01 kg`, `diff 0.0000`), drafted Chicken PO (`4 → 3` triggers), edited/approved/dry-run previewed email (`created → edited → approved → dry_run_preview`), verified `Manager Q&A` (`943.4` expected plates, `TreeSHAP err=1.4e-13`), and verified customer-count refusal.
  - Screenshots saved to `docs/screenshots/12_stage8_ledger_depletion_emails.png`, `13_stage8_home_draft_onorder.png`, `14_stage8_manager_qa.png`. Committed locally; **not pushed**.

### Stage 8 (Step 5 only — Checkpoint before Step 6): Synthetic Supplier Policy Markdown RAG — COMPLETE
- **Generator (`src/agent/generate_supplier_docs.py`):** Deterministically wrote **`policies/suppliers/SUP01.md .. SUP08.md`** directly from `data/simulated/suppliers.csv`, `supplier_items.csv`, and `ingredients.csv` (matching city, cold-chain capability, reliability, payment terms, delivery weekdays, supported outlets, MOQ, pack size, lead time mean ± SD, max supply capacity, price range, and single-source flags verbatim). Every file is labelled **SYNTHETIC POC** and treated as untrusted data.
- **Retriever (`src/agent/rag.py`):** Changed `glob("*.md")` to recursive `rglob("*.md")` using POSIX relative `doc_name` (root policy docs keep their exact names for full backwards compatibility; supplier docs cite as `suppliers/SUP01.md .. SUP08.md`). Existing injection detection and `DEFAULT_MIN_RELEVANCE_SCORE = 0.14` remain active.
- **UI (`frontend/src/pages/AssistantPage.tsx`):** Added info banner noting **6 synthetic policy docs + 8 synthetic supplier profiles** and 2 clickable supplier sample questions (`SUP02` Deccan Dairy and `SUP07` AromaCraft single-source items).
- **Verification:**
  - `pytest -q tests/` → **`78 passed, 2757 warnings in 41.72s`** (includes 3 new tests in `tests/test_supplier_rag.py`: verbatim CSV parity for all 8 docs, retriever citations for `SUP02`/`SUP07`, prompt-injection blocking on poisoned supplier doc, and API smoke test).
  - `npm.cmd run build` → **`✓ built in 620ms`**.
  - Live browser check (`0` console errors, `0` failed requests out of `29`): `SUP02` returned `suppliers/SUP02.md § ...` (`7 days`, cold-chain `Yes`, `0.95`, `ING012` Milk MOQ `10.0`, pack `5.0`, LT `1.0 (±0.2)`); `SUP07` returned `suppliers/SUP07.md § ...` (Pune, cold-chain `No`, `0.82`, `30 days`, all 5 single-source items).
  - Minor formatting note: `MockOfflineLLMClient` flattens Markdown newlines to spaces, so raw `**bold**` and pipe characters from tables appear verbatim in the excerpt (can be prettified cleanly in Step 6's wording layer).
  - Screenshot saved to `docs/screenshots/15_stage8_supplier_rag.png`. Committed locally; **not pushed**.

## Blockers
- None for local development. Remote `origin` is configured (`https://github.com/bhaktiichandak/KitchenIQ.git`, pushed at `48fe61f`); **holding push per user instruction**.

## Remaining Tasks
- **Stage 8 Step 6 (waiting for user go-ahead):**
  - Keep `mock_offline` as default + optional LLM wording adapter with numeric verification guardrail (verify official Gemini/OpenAI model names via web docs before user adds a key).
