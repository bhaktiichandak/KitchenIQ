# KitchenIQ

A **synthetic proof-of-concept** decision-support system for a 5-outlet, 25-menu-item, 31-ingredient restaurant chain. KitchenIQ forecasts menu-item demand, converts it into ingredient demand via standardized recipes, estimates **unmitigated** 7-day stock-out risk under FEFO dynamics, compares replenishment policies, triages unrecommended critical/high risk items, and serves a localhost-only **FastAPI + React dashboard** with simulated human-approval governance and a read-only grounded assistant.

> **Important Notices**
> - **Synthetic data only:** All inventory, supplier, purchase order, transfer, risk, and cost numbers are simulated on synthetic data (`data/raw/restaurant_sales.csv`: `91,375` rows × `54` cols, `2024-01-01`–`2025-12-31`, `5` outlets, `25` menu items, `0` historical stock-outs). Do **not** present outputs as real-world probabilities or savings.
> - **Historical backtest replay:** Anchored to 4 forecast origins (`2025-11-30`, `2025-12-07`, `2025-12-14`, `2025-12-21`), covering `2025-12-01`–`2025-12-28` only (Dec 29–31 are excluded). Not live inventory or live predictions.
> - **Upstream forecasts:** `"uses realized weather, so results are optimistic"` (documented Stage 0 decision D2).
> - **Recipes:** `"Recipes in recipes.csv are standardized assumptions, not learned from data."`
> - **Default policy:** `baseline_sS` is the **default policy**. `proposed_heuristic` is a labelled alternative that performs **worse** than `baseline_sS` on full cutoff accounting across all tested settings.
> - **Human-in-the-loop only:** All recommendations are `status = 'proposed'`. Execution is simulated only; no real orders, no real suppliers, typed reviewer names are **not** authenticated, and the assistant has **no code path** to approve, reject, or execute actions.

---

## 1. Problem

Restaurant chains face simultaneous stock-out and expiry-waste risk across perishable ingredients and multiple outlets. KitchenIQ explores how to:

1. Translate probabilistic menu-item forecasts into correlated ingredient demand (`recipes.csv`).
2. Estimate **unmitigated** 7-day stock-out risk (no new orders, transfers, or promotions) using FEFO expiry, supplier uncertainty, and strictly decision-time pipeline data.
3. Compare a transparent heuristic (`proposed_heuristic`: inter-outlet transfers, scored POs, escalations, and separate simulated promotions) against a continuous-review `(s, S)` baseline (`baseline_sS`) and `do_nothing` under identical Common Random Numbers (CRN) and full cutoff accounting.
4. Surface grounded policy explanations, escalate urgent/overdue gaps, and require explicit simulated human approval in a localhost dashboard — **without** letting an LLM invent quantities or execute actions.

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
    Policies["6 Synthetic Policy Docs<br/>(policies/*.md)"] --> Agent["Read-Only Assistant & Tools<br/>(src/agent/*; v3_warmup default, no LLM)"]
    Risk --> Agent
    Triage --> Agent
    Opt --> Agent
    Agent --> API["FastAPI Backend<br/>(src/api/main.py; 127.0.0.1:8000)"]
    Eval --> API
    Triage --> API
    API <--> AuditDB[("SQLite Audit Log<br/>approvals_v3.sqlite (gitignored)")]
    API <--> UI["React + Vite + TypeScript<br/>Tailwind v4 + Recharts<br/>(frontend/; 127.0.0.1:5173)"]
```

*(The FastAPI backend never reads `po_actual_arrivals_eval_v3_*`, `scenario_labels*`, or superseded `v1`/`v2` outputs — enforced by AST tests in `tests/test_api_v3.py`.)*

---

## 3. Dashboard Screenshots (All 5 Screens)

Captured from the live localhost dashboard (`127.0.0.1:5173` backed by `127.0.0.1:8000`, `0` console errors, `0` failed HTTP requests).

### 3.1 Overview (`warmup_v3_fixed` / `stress_v3_fixed` switch)
![Overview screen](docs/screenshots/01_overview.png)

### 3.2 Stock-Out Risk (Unmitigated 7-Day MC, Filterable)
![Stock-Out Risk screen](docs/screenshots/02_risk.png)

### 3.3 Escalations & Triage (`warmup only`, `OTHER` human-review tab shown)
![Escalations screen](docs/screenshots/03_escalations.png)

### 3.4 Recommendations & Simulated Approval (`warmup only`, `baseline_sS` default)
![Recommendations screen](docs/screenshots/04_recommendations.png)

### 3.5 Read-Only Policy & Data Assistant (Offline, No LLM)
![Assistant screen](docs/screenshots/05_assistant.png)

---

## 4. How to Run on Windows PowerShell (From a Fresh Clone)

All commands assume Windows PowerShell 5.1 inside the cloned repository root (`<project-root>`), with **no admin rights** and **no global installs**.

### 4.1 Set up Python virtual environment & run tests

```powershell
# Create fresh venv and install pinned dependencies
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements-stage6.txt

# Run full automated test suite (55 tests: unit, anti-leakage, causality, API, AST isolation, RAG/agent)
.\venv\Scripts\python.exe -m pytest -q tests/
```

### 4.2 Full `v3` / `v3_fixed` pipeline regeneration (deterministic)

```powershell
.\venv\Scripts\python.exe -m src.inventory.snapshot_v3
.\venv\Scripts\python.exe -m src.inventory.risk_v3
.\venv\Scripts\python.exe -m src.optimization.run_v3
.\venv\Scripts\python.exe -m src.optimization.evaluate_v3
.\venv\Scripts\python.exe -m src.agent.triage_v3
```

Verify final `v3_fixed` totals directly from saved JSON files and confirm zero edits to frozen modules:

```powershell
.\venv\Scripts\python.exe -c "import json; print('warmup_v3_fixed 1.0x:', [(x['policy'], x['total_cost_with_salvage_and_intransit_inr']) for x in json.load(open('data/processed/optimization_eval_v3_fixed_warmup.json'))['primary_realized']]); print('stress_v3_fixed 1.0x:', [(x['policy'], x['total_cost_with_salvage_and_intransit_inr']) for x in json.load(open('data/processed/optimization_eval_v3_fixed_stress.json'))['primary_realized']])"
git diff -- src/optimization/opt_config.py src/optimization/engine.py src/optimization/evaluate.py src/inventory/warmup_config.py
```

### 4.3 Run the Stage 6 FastAPI Backend + React Dashboard (Localhost Only)

Open **two** PowerShell terminals in `<project-root>`:

**Terminal 1 — FastAPI backend (`http://127.0.0.1:8000`):**
```powershell
.\venv\Scripts\python.exe -m uvicorn src.api.main:app --host 127.0.0.1 --port 8000
```

**Terminal 2 — React + Vite dashboard (`http://127.0.0.1:5173`):**
```powershell
# Add your portable Node.js directory to this session's PATH (if not already on PATH):
$env:PATH = "<path-to-portable-node>;$env:PATH"
Set-Location frontend

# Install exact pinned dependencies from package-lock.json
npm.cmd ci

# TypeScript check + production build
npm.cmd run build

# Start Vite dev server (proxies /api -> http://127.0.0.1:8000)
npm.cmd run dev
```

Open `http://127.0.0.1:5173`. Interactive approvals write to `data/simulated/approvals_v3.sqlite` (gitignored).

---

## 5. Final `v3_fixed` Results (Measured Only)

All monetary figures are in synthetic INR. **Full cutoff accounting** = `holding + procurement + transfer + expiry_waste + stockout_penalty - ending_on_hand_salvage_credit - end_of_horizon_in_transit_credit`.

### 5.1 Unmitigated Stock-Out Risk (`v3`, `n = 620` cases, `2,000` MC sims, seed `42`)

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

### 5.2 Policy Comparison & Sensitivity (`v3_fixed`, Realized Demand, Causal Replay)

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

### 5.3 Stage 5 Triage (`warmup_v3` only)

Source: `data/processed/triage_summary_v3_warmup.json`, `data/processed/triage_escalation_v3_warmup.csv`, `data/processed/triage_other_review_v3_warmup.csv`.

- Total `critical`/`high` items: **387** (`28` covered by day-0 `baseline_sS` adapter — day-0 only, not the full rolling 7-day Stage 4 eval; **359** unrecommended).
- Mutually exclusive priority order (`a, b, c, OTHER`): `URGENT=27`, `DELAYED_PIPELINE=46` (`is_overdue == 1` only), `LATER_ORDER_EXPECTED=268`, `OTHER=18`.
- **Escalated (`a + b`):** **73** rows, ranked by `expected_shortage_before_arrival`, zero invented quantities.
- **18 `OTHER` items** (all flagged `human_review_required = 1`): `17` trigger a `baseline_sS` order arriving `1–6` days *after* `earliest_likely_stockout_date`; `1` (`2025-11-30 OUT03 ING011`) had no `p50` trigger in horizon (MC upside risk).

---

## 6. Superseded Results (Do Not Quote as Final)

| Superseded Run | Why Superseded | Old Metric (INR or Brier) | Replaced By |
| :--- | :--- | :--- | :--- |
| `stress_test_v1` risk (`risk_evaluation_v1.json`) | Future delay leakage + double-drawn jitter | Brier `0.0252` | `stress_v3`: `0.0319` |
| `warmup_v2` risk (`risk_evaluation_v2.json`) | Future delay leakage + double-drawn jitter | Brier `0.0454` | `warmup_v3`: `0.0712` |
| `stress_test_v1` opt (`optimization_eval_v1.json`) | Leaked POs + jittered realized replay | `6,385,292.88` / `2,222,267.59` / `2,374,353.32` | `stress_v3_fixed` |
| `warmup_v2` opt (`optimization_eval_v2.json`) | Leaked POs + jittered realized replay | `6,639,281.21` / `2,804,025.26` / `2,933,838.09` | `warmup_v3_fixed` |
| Old `warmup_v3` opt (`optimization_eval_v3_warmup.json`) | `evaluate.py:204` seeded `on_order_now` from eval-only arrivals & dropped post-day-7 POs | `baseline_sS` `2,578,434.34` (`1.0x`) | `warmup_v3_fixed`: `2,724,724.05` |
| Old `stress_v3` opt (`optimization_eval_v3_stress.json`) | Same `evaluate.py:204` code path (0 post-day-7 POs, numerically identical) | `6,295,495.88` / `2,140,496.15` / `2,435,674.37` | `stress_v3_fixed` |

---

## 7. The Temporal Leakage Story

1. **How it was found:** Tracing `OUT01 ING017` (Paneer) on `2025-11-30` uncovered PO `POV2_20251130_0005` (`expected_delivery_date = 2025-11-30`, `delivered_qty = 0.0`, `remaining_qty = 76.0`, `status = 'delayed'`, `scheduled_date = 2025-12-03`, `delay_days = 3`). Being overdue was knowable; exact future `delay_days = 3` was **not**.
2. **Scope (`snapshot_v3_audit.json`):** `warmup_v2` had `80/140` delayed POs with `expected > origin` and `15` overdue POs mislabelled `on_time`. `stress_test_v1` had `15/71` delayed POs with `expected > origin` and `54` overdue POs mislabelled `on_time`. `sample_delivery_arrivals` double-counted uncertainty, and frozen `evaluate.py:204` exposed future arrival timing inside `baseline_sS`'s rolling `on_order_now` while dropping `5` post-day-7 `warmup` POs.
3. **Fix (zero tuning, zero edits to frozen files):**
   - `v3` (`4393d35`): `snapshot_v3.py` separates decision-time `pending_purchase_orders_v3_{dataset}.csv` (`is_overdue` only) from eval-only `po_actual_arrivals_eval_v3_{dataset}.csv` (asserts `actual_arrival_date > snapshot_origin`, `0` violations). `risk_v3.py` uses one delay draw + separate quantity draw.
   - `v3_fixed` (`c0e79d4`): `evaluate_v3.py` delivers POs only when `arr_off == h`, tracks `on_order_now` using `arr_off > h` (including post-day-7 POs) at decision-time `remaining_qty`, and credits post-day-7 POs identically across all 3 policies.
   - Honest outcome: removing oracle leakage degraded `warmup` Brier from `0.0454` → **`0.0712`** (uncertain `0.1366` → `0.2143`).

---

## 8. Limitations

- **Synthetic data:** All operational tables, supplier terms, costs, penalties, and scenarios are synthetic proof-of-concept values (`0` historical stock-outs in raw CSV).
- **Realized weather:** Upstream demand forecasts use realized weather as a proxy (`"uses realized weather, so results are optimistic"`).
- **Short backtest:** Only `4` weekly origins (`2025-12-01`–`2025-12-28`, Dec 29–31 excluded).
- **Assumed recipes:** `recipes.csv` contains standardized assumptions, not learned recipe weights.
- **Overdue arrival assumption:** Overdue POs draw a single remaining delay from `DiscreteUniform[0, 3]` days past `origin + 1d` (sensitivity tested at `[0, 1]` and `[1, 5]`).
- **Offline rule-based assistant (no LLM):** Uses deterministic tool routing and keyword retrieval over `6` synthetic policy markdown files (`policies/*.md`) with `v3_warmup` as the default dataset.
- **Simulated unauthenticated approvals:** Typed reviewer names are **not** authenticated; approvals write only to local SQLite (`approvals_v3.sqlite`) and never execute real orders.
- **Duplicate approval guard covers purchase orders only:** Cross-policy conflict blocking (`HTTP 409`) prevents approving both a `baseline_sS` and a `proposed_heuristic` `purchase_order` for the same `(outlet_id, ingredient_id, origin)`. Transfers, promotions, and escalations are not cross-policy guarded.
- **Day-0 adapter scope:** `baseline_adapter.py` exposes day-0 `baseline_sS` orders only (`28` rows in `warmup_v3`); Stage 4 evaluates rolling 7-day `(s, S)` replenishment.
- **Realized replay scope:** Reuses the simulator's own FEFO dynamics, so Brier scores measure forecast and supplier uncertainty only, not real-world validity.
- **`scenario_labels` scope:** Evaluation/test only; internal consistency check, never causal.
