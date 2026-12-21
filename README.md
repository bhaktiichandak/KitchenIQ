# KitchenIQ

A **synthetic proof-of-concept** decision-support system for a 5-outlet, 25-menu-item, 31-ingredient restaurant chain. KitchenIQ forecasts menu-item demand, converts it into ingredient demand via standardized recipes, estimates **unmitigated** 7-day stock-out risk under FEFO dynamics, compares replenishment policies, triages unrecommended critical/high risk items, and exposes a strictly read-only, grounded policy assistant with human-only approval controls.

> **Important Notices**
> - **Synthetic data only:** All inventory, supplier, purchase order, transfer, risk, and cost numbers are simulated on synthetic data (`data/raw/restaurant_sales.csv`: `91,375` rows × `54` cols, `2024-01-01`–`2025-12-31`, `5` outlets, `25` menu items, `0` historical stock-outs). Do **not** present outputs as real-world probabilities or savings.
> - **Historical backtest replay:** Anchored to 4 forecast origins (`2025-11-30`, `2025-12-07`, `2025-12-14`, `2025-12-21`), covering `2025-12-01`–`2025-12-28` only (Dec 29–31 are excluded). Not live inventory or live predictions.
> - **Upstream forecasts:** `"uses realized weather, so results are optimistic"` (documented Stage 0 decision D2).
> - **Recipes:** `"Recipes in recipes.csv are standardized assumptions, not learned from data."`
> - **Default policy:** `baseline_sS` is the **default policy**. `proposed_heuristic` is a labelled alternative that performs **worse** than `baseline_sS` on full cutoff accounting across all tested settings.
> - **Human-in-the-loop only:** All recommendations are `status = 'proposed'`. Execution is simulated only; no real orders, no real suppliers, and the assistant has **no code path** to approve, reject, or execute actions.

---

## 1. Problem

Restaurant chains face simultaneous stock-out and expiry-waste risk across perishable ingredients and multiple outlets. KitchenIQ explores how to:

1. Translate probabilistic menu-item forecasts into correlated ingredient demand (`recipes.csv`).
2. Estimate **unmitigated** 7-day stock-out risk (no new orders, transfers, or promotions) using FEFO expiry, supplier uncertainty, and strictly decision-time pipeline data.
3. Compare a transparent heuristic (`proposed_heuristic`: inter-outlet transfers, scored POs, escalations, and separate simulated promotions) against a continuous-review `(s, S)` baseline (`baseline_sS`) and `do_nothing` under identical Common Random Numbers (CRN) and full cutoff accounting.
4. Surface grounded policy explanations and escalate urgent/overdue gaps for human review — **without** letting an LLM invent quantities or execute actions.

---

## 2. Architecture

```mermaid
flowchart LR
    Raw["Raw Synthetic Sales<br/>(91,375 rows, 5 outlets, 25 items)"] --> FC["Frozen Forecasts<br/>(recursive_forecast_backtest.csv;<br/>uses realized weather)"]
    Raw --> Rec["Standardized Recipes<br/>(recipes.csv, 31 ingredients)"]
    FC --> Sim["Inventory & Supplier Snapshots<br/>(warmup v2 & stress v1)"]
    Rec --> Sim
    Sim --> Split["v3 Leakage-Free Split<br/>(snapshot_v3.py)"]
    Split --> DecPO["Decision-Time POs<br/>(pending_purchase_orders_v3_*.csv;<br/>is_overdue ONLY)"]
    Split --> EvalPO["Eval-Only Actual Arrivals<br/>(po_actual_arrivals_eval_v3_*.csv;<br/>actual_arrival_date > origin)"]
    DecPO --> Risk["Unmitigated Risk MC<br/>(risk_v3.py; single delay draw)"]
    FC --> Risk
    Risk --> Opt["Stage 4 Heuristic Engine<br/>(frozen engine.py via run_v3.py)"]
    DecPO --> Opt
    Opt --> Eval["Causal Evaluation (v3_fixed)<br/>(evaluate_v3.py; CRN 3-total)"]
    DecPO --> Eval
    EvalPO -. "eval-only realized replay" .-> Eval
    Risk --> Triage["Stage 5 Triage<br/>(triage_v3.py; a/b/c/OTHER)"]
    DecPO --> Triage
    Policies["6 Synthetic Policy Docs<br/>(policies/*.md)"] --> Agent["Read-Only Assistant & Tools<br/>(src/agent/*; no LLM)"]
    Risk --> Agent
    Triage --> Agent
```

---

## 3. How to Run on Windows PowerShell

All commands run from the project root (`c:\Users\bchandak\.gemini\antigravity\scratch\KitchenIQ`) using the project virtual environment (`Python 3.15.2`).

### Quick read-only verification (verified — modifies no files)

```powershell
# 1. Run full automated test suite (unit, anti-leakage, causality, AST isolation, RAG/agent)
.\venv\Scripts\python.exe -m pytest -q tests/

# 2. Verify final v3_fixed 1.0x totals directly from saved JSON files
.\venv\Scripts\python.exe -c "import json; print('warmup_v3_fixed 1.0x:', [(x['policy'], x['total_cost_with_salvage_and_intransit_inr']) for x in json.load(open('data/processed/optimization_eval_v3_fixed_warmup.json'))['primary_realized']]); print('stress_v3_fixed 1.0x:', [(x['policy'], x['total_cost_with_salvage_and_intransit_inr']) for x in json.load(open('data/processed/optimization_eval_v3_fixed_stress.json'))['primary_realized']])"

# 3. Confirm zero edits to frozen files
git diff -- src/optimization/opt_config.py src/optimization/engine.py src/optimization/evaluate.py src/inventory/warmup_config.py
```

### Full `v3` / `v3_fixed` pipeline regeneration (run only if rebuilding outputs)

> These modules overwrite their own `v3` / `v3_fixed` artifacts deterministically (they never touch legacy `v1`/`v2` outputs). They were already executed in commits `4393d35`→`6216d25` and `c0e79d4`→`7541720`; they were **not** re-executed during this documentation-only commit.

```powershell
.\venv\Scripts\python.exe -m src.inventory.snapshot_v3
.\venv\Scripts\python.exe -m src.inventory.risk_v3
.\venv\Scripts\python.exe -m src.optimization.run_v3
.\venv\Scripts\python.exe -m src.optimization.evaluate_v3
.\venv\Scripts\python.exe -m src.agent.triage_v3
```

### Stage 6: FastAPI Backend + React Dashboard (Localhost Only)

Open **two** Windows PowerShell terminals at the project root (`c:\Users\bchandak\.gemini\antigravity\scratch\KitchenIQ`). No admin rights or global installs are required.

**Terminal 1 — FastAPI backend (`http://127.0.0.1:8000`):**
```powershell
# First time only (pinned dependencies in requirements-stage6.txt):
.\venv\Scripts\python.exe -m pip install -r requirements-stage6.txt

# Start backend bound strictly to localhost:
.\venv\Scripts\python.exe -m uvicorn src.api.main:app --host 127.0.0.1 --port 8000
```

**Terminal 2 — React + Vite dashboard (`http://127.0.0.1:5173`):**
```powershell
# Prepend portable Node to this session's PATH (no global install):
$env:PATH = "C:\Users\bchandak\node\node-v26.15.1-win-x64;$env:PATH"
Set-Location frontend

# First time only (installs exact pinned versions from package-lock.json):
npm.cmd ci

# Production build check (TypeScript + Vite):
npm.cmd run build

# Start Vite dev server (proxies /api -> http://127.0.0.1:8000):
npm.cmd run dev
```

- Open `http://127.0.0.1:5173` in a browser.
- **Note:** Interactive approvals are stored in `data/simulated/approvals_v3.sqlite` (gitignored). Typed reviewer names are **not** authenticated, all approvals are **simulated**, and no real orders are placed.
- **Screens:** `Overview` (`warmup_v3` / `stress_v3` switch), `Stock-Out Risk` (`warmup_v3` / `stress_v3` switch), `Escalations` (`warmup only`), `Recommendations` (`warmup only`, `baseline_sS` default vs `proposed_heuristic` alternative, cross-policy conflict protection returns `409`), and `Assistant` (read-only, offline rule-based, no LLM).

---

## 4. Final `v3_fixed` Results (Measured Only)

All monetary figures are in synthetic INR. **Full cutoff accounting** = `holding + procurement + transfer + expiry_waste + stockout_penalty - ending_on_hand_salvage_credit - end_of_horizon_in_transit_credit`.

### 4.1 Unmitigated Stock-Out Risk (`v3`, `n = 620` cases, `2,000` MC sims, seed `42`)

Source: `data/processed/risk_evaluation_v3.json`.

| Dataset | Observed Rate | Mean Pred Prob | Bias (`pred - obs`) | Brier (All) | Easy Count / Brier (`<0.05` or `>0.95`) | Uncertain Count / Brier (`[0.05, 0.95]`) | Classes (C / H / M / L) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`warmup_v3`** | 0.6016 | 0.5575 | **-0.0441** | **0.0712** | 445 / 0.0149 | 175 / **0.2143** | 340 / 47 / 62 / 171 |
| **`stress_v3`** | 0.7371 | 0.7260 | **-0.0111** | **0.0319** | 534 / 0.0072 | 86 / **0.1854** | 450 / 24 / 16 / 130 |

**Overdue PO delay assumption sensitivity** (single `DiscreteUniform` draw, days past `origin + 1d`; no second reliability delay):

| Dataset | `earlier [0, 1]` Mean Prob | `baseline [0, 3]` Mean Prob | `later [1, 5]` Mean Prob |
| :--- | :---: | :---: | :---: |
| `warmup_v3` | 0.5458 | **0.5575** | 0.5709 |
| `stress_v3` | 0.7174 | **0.7260** | 0.7471 |

### 4.2 Policy Comparison & Sensitivity (`v3_fixed`, Realized Demand, Causal Replay)

Sources: `data/processed/optimization_eval_v3_fixed_warmup.json`, `data/processed/optimization_eval_v3_fixed_stress.json`.

**`warmup_v3_fixed` (`1.0x` stock-out penalty, primary realized replay):**

| Policy | SO Freq (%) | Service Level (%) | Waste Qty | Salvage Credit (INR) | In-Transit Credit (INR) | Total: No Salvage | Total: On-Hand Salvage | Total: On-Hand + In-Transit |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `do_nothing` | 60.16 | 67.76 | 443.01 | 461,414.78 | 76,500.00 | 6,959,897.40 | 6,498,482.62 | 6,421,982.62 |
| **`baseline_sS` (default)** | **22.39** | **92.01** | **443.01** | 2,300,387.14 | 1,474,921.76 | 6,500,032.95 | 4,199,645.81 | **2,724,724.05** |
| `proposed_heuristic` | 25.82 | 89.48 | 758.01 | 1,493,562.63 | 118,552.12 | 4,808,246.38 | 3,314,683.75 | 3,196,131.63 |

**`stress_v3_fixed` (`1.0x` stock-out penalty, primary realized replay):**

| Policy | SO Freq (%) | Service Level (%) | Waste Qty | Salvage Credit (INR) | In-Transit Credit (INR) | Total: No Salvage | Total: On-Hand Salvage | Total: On-Hand + In-Transit |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `do_nothing` | 73.71 | 68.86 | 1,034.49 | 271,728.98 | 0.00 | 6,567,224.86 | 6,295,495.88 | 6,295,495.88 |
| **`baseline_sS` (default)** | **19.64** | **95.84** | **1,034.49** | 2,289,883.07 | 1,482,058.81 | 5,912,438.03 | 3,622,554.96 | **2,140,496.15** |
| `proposed_heuristic` | 21.68 | 95.27 | 1,331.97 | 1,641,260.99 | 65,328.54 | 4,142,263.91 | 2,501,002.91 | 2,435,674.37 |

**Sensitivity (`0.5x / 1.0x / 2.0x`, on-hand + in-transit total INR; `ranking_changed_with_both = false` for both):**

| Dataset | Mult | `baseline_sS` | `proposed_heuristic` | `do_nothing` | Winner |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `warmup_v3_fixed` | `0.5x` | **1,814,264.36** | 2,018,391.20 | 2,986,390.23 | `baseline_sS` |
| `warmup_v3_fixed` | `1.0x` | **2,724,724.05** | 3,196,131.63 | 6,421,982.62 | `baseline_sS` |
| `warmup_v3_fixed` | `2.0x` | **4,545,643.41** | 5,551,612.48 | 13,293,167.40 | `baseline_sS` |
| `stress_v3_fixed` | `0.5x` | **1,697,127.24** | 1,876,143.01 | 3,118,574.48 | `baseline_sS` |
| `stress_v3_fixed` | `1.0x` | **2,140,496.15** | 2,435,674.37 | 6,295,495.88 | `baseline_sS` |
| `stress_v3_fixed` | `2.0x` | **3,027,233.98** | 3,554,737.10 | 12,649,338.68 | `baseline_sS` |

**Secondary MC demand eval (`1.0x`, on-hand + in-transit):**
- `warmup_v3_fixed`: `baseline_sS` **2,354,504.01** (SL `93.61%`) < `proposed_heuristic` `2,940,998.34` (SL `90.10%`) < `do_nothing` `6,021,324.50` (SL `68.90%`).
- `stress_v3_fixed`: `baseline_sS` **2,057,003.74** (SL `95.90%`) < `proposed_heuristic` `2,346,398.65` (SL `95.24%`) < `do_nothing` `6,028,238.66` (SL `69.58%`).

### 4.3 Stage 5 Triage of Unrecommended Critical/High Items (`warmup_v3`)

Source: `data/processed/triage_summary_v3_warmup.json`, `data/processed/triage_escalation_v3_warmup.csv`, `data/processed/triage_other_review_v3_warmup.csv`.

- Total `critical`/`high` items: **387** (`28` covered by day-0 `baseline_sS` adapter — day-0 only, not the full rolling 7-day Stage 4 eval; **359** unrecommended).
- Mutually exclusive priority order (`a, b, c, OTHER`): `URGENT=27`, `DELAYED_PIPELINE=46` (`is_overdue == 1` only), `LATER_ORDER_EXPECTED=268`, `OTHER=18`.
- **Escalated (`a + b`):** **73** rows, ranked by `expected_shortage_before_arrival`, zero invented quantities.
- **18 `OTHER` items** (all flagged `human_review_required = 1`): `17` trigger a `baseline_sS` order that arrives `1–6` days *after* `earliest_likely_stockout_date` (no overdue PO, stockout `>= origin + min_lt`); `1` (`2025-11-30 OUT03 ING011`) had no `p50` trigger in the 7-day horizon (MC upside risk).

---

## 5. Superseded Results (Do Not Quote as Final)

The earlier outputs below are preserved untouched for audit history only and are **SUPERSEDED** by `v3` / `v3_fixed`:

| Superseded Run | Why Superseded | Old Metric (INR or Brier) | Replaced By |
| :--- | :--- | :--- | :--- |
| `stress_test_v1` risk (`risk_evaluation_v1.json`) | Future delay leakage + double-drawn jitter | Brier `0.0252` | `stress_v3`: `0.0319` |
| `warmup_v2` risk (`risk_evaluation_v2.json`) | Future delay leakage + double-drawn jitter | Brier `0.0454` | `warmup_v3`: `0.0712` |
| `stress_test_v1` opt (`optimization_eval_v1.json`) | Leaked POs + jittered realized replay | `6,385,292.88` / `2,222,267.59` / `2,374,353.32` | `stress_v3_fixed` |
| `warmup_v2` opt (`optimization_eval_v2.json`) | Leaked POs + jittered realized replay | `6,639,281.21` / `2,804,025.26` / `2,933,838.09` | `warmup_v3_fixed` |
| Old `warmup_v3` opt (`optimization_eval_v3_warmup.json`) | `evaluate.py:204` seeded `on_order_now` from eval-only arrivals & dropped post-day-7 POs | `baseline_sS` `2,578,434.34` (`1.0x`) | `warmup_v3_fixed`: `2,724,724.05` |
| Old `stress_v3` opt (`optimization_eval_v3_stress.json`) | Same `evaluate.py:204` code path (0 post-day-7 POs, so numerically identical) | `6,295,495.88` / `2,140,496.15` / `2,435,674.37` | `stress_v3_fixed` |

*(Policy tuples above are `do_nothing` / `baseline_sS` / `proposed_heuristic`, realized demand `1.0x`, on-hand + in-transit.)*

---

## 6. The Temporal Leakage Story

1. **How it was found:** Tracing why `OUT01 ING017` (Paneer) on `2025-11-30` had no day-0 `baseline_sS` recommendation revealed PO `POV2_20251130_0005`: ordered `2025-11-28`, expected `2025-11-30`, `delivered_qty = 0.0`, `remaining_qty = 76.0`, `status = 'delayed'`, `scheduled_date = 2025-12-03`, `delay_days = 3`. Being overdue on `2025-11-30` was knowable; knowing the exact future `delay_days = 3` was **not**.
2. **How big it was (`snapshot_v3_audit.json`):**
   - `warmup_v2` (`249` POs): `80` POs had `status = 'delayed'` with `expected_delivery_date > snapshot_origin` (delay known before ETA), and `15` overdue POs were mislabelled `on_time`.
   - `stress_test_v1` (`184` POs): `15` POs had `status = 'delayed'` with `expected_delivery_date > snapshot_origin`, and `54` overdue POs were mislabelled `on_time`.
   - `sample_delivery_arrivals` also **double-counted** uncertainty by adding jitter and reliability delay on top of pre-delayed `scheduled_date`.
   - Frozen `evaluate.py:204` seeded `baseline_sS`'s rolling `on_order_now` from `base_scheduled_arrivals[:, :7]`, exposing realized arrival timing for `h < 7` and omitting post-day-7 pre-origin POs (`5` rows in `warmup`).
3. **How it was fixed (no tuning, no edits to frozen files):**
   - **`v3` (`4393d35`):** `snapshot_v3.py` splits POs into decision-time `pending_purchase_orders_v3_{dataset}.csv` (`is_overdue`, `is_partially_delivered`, `remaining_qty`; **no** `scheduled_date`, `delay_days`, `status`, or `actual_arrival_date`) and eval-only `po_actual_arrivals_eval_v3_{dataset}.csv` (strictly asserts `actual_arrival_date > snapshot_origin`, `0` violations). `risk_v3.py` uses **one delay draw** + separate partial-fill quantity draw. `triage_v3.py` uses `is_overdue` only for `DELAYED_PIPELINE`.
   - **`v3_fixed` (`c0e79d4`):** `evaluate_v3.py` ensures POs hit physical stock only on their actual arrival day `h`, while `on_order_now` sees only POs with `arr_off > h` (including post-day-7 POs) at decision-time `remaining_qty`, and all 3 policies receive identical post-day-7 in-transit credit.
   - **Verified by tests:** `49` passing tests including date+quantity perturbation invariance, single-delay-draw bounds, parametrized day-`d` causality (`d = 0..6`), post-day-7 accounting consistency, and AST function-level isolation of eval-only tables.
   - **Honest outcome:** Removing oracle delay leakage degraded `warmup` Brier from `0.0454` → **`0.0712`** (uncertain `0.1366` → `0.2143`) and widened underestimation bias from `-0.0127` → `-0.0441`.

---

## 7. Limitations

- **Synthetic data:** All operational tables, supplier parameters, costs, stock-out penalties, and scenarios are synthetic proof-of-concept data (`0` historical stock-outs in the raw CSV).
- **Realized weather:** Upstream demand forecasts use realized weather as a proxy (`"uses realized weather, so results are optimistic"`).
- **Short backtest:** Only `4` weekly origins covering `2025-12-01`–`2025-12-28` (Dec 29–31 excluded); residual block resampling uses `61` validation dates (`55` 7-day blocks) rather than only `4` multi-horizon vectors.
- **Assumed recipes:** `recipes.csv` contains standardized assumptions, not learned recipe weights.
- **Overdue arrival assumption:** Overdue POs use a single assumed `DiscreteUniform[0, 3]` remaining-delay draw past `origin + 1d` (sensitivity reported at `[0, 1]` and `[1, 5]`).
- **Offline rule-based assistant (no LLM):** `src/agent/assistant.py` runs offline with deterministic tool routing and keyword retrieval over `6` synthetic policy markdown files (`policies/*.md`) — no live LLM API is called.
- **Day-0 adapter scope:** `baseline_adapter.py` exposes day-0 `baseline_sS` orders only (`28` rows in `warmup_v3`); Stage 4 evaluates the rolling 7-day `(s, S)` policy.
- **Realized replay scope:** Reuses the simulator's own FEFO dynamics, so Brier scores measure demand-forecast and supplier uncertainty only, not real-world accuracy.
- **`scenario_labels` scope:** Evaluation/test only; internal consistency check, never causal.
