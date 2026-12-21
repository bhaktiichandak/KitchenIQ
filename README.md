# KitchenIQ — Cafe Manager Decision-Support Dashboard

KitchenIQ is a **synthetic proof-of-concept** web app for a cafe manager (5 outlets, 25 dishes, 31 ingredients). It forecasts **today's and the next 7 days' sales**, turns them into a **prep list**, checks **ingredient shortages** against uploaded stock, and suggests **Expiry Offers** (with break-even uplift %, clearance warnings, and explicit manager approval).

Older historical backtest replay, policy evaluation, escalation triage, and grounded assistant screens are preserved under **Model Details** below.

> **Key Disclaimers**
> - **Synthetic data only:** All historical sales (`2024-01-01`–`2025-12-31`), 2026 continuation sales (`2026-01-01`–`2026-12-20`), recipes, costs, and supplier tables are synthetic.
> - **Not real-world validated:** Accuracy metrics, uplift assumptions, and Rupee figures are proof-of-concept simulations — never real-world savings or guaranteed demand.
> - **Human-in-the-loop only:** Nothing is ordered or published automatically. Approvals are **simulated and unauthenticated** (typed names are stored in a local gitignored SQLite file).

---

## 1. Cafe Manager Product (Default Screen: `Cafe Home (Today)`)

- **Today's & 7-day forecast (`src/forecasting/live_engine.py`):** Recursive LightGBM forecast for `today` + next `7` days per outlet and dish (`P10–P90` range + regular-price revenue estimate), powered by **no-key live Open-Meteo Nagpur weather** (`21.1466, 79.0882`) with a clearly labelled historical monthly fallback if blocked.
- **No silent stale filling:** Uses the system clock (`date.today()`). If sales history does not reach yesterday, it refuses to fabricate missing days and shows **`"data stale, upload sales till <yesterday>"`**.
- **Today's prep list:** Dish forecast units and standardized `recipes.csv` ingredient quantities (`P50` likely, `P90` high).
- **Conditional ingredient shortages:** Computed **only** after uploading a current stock CSV; otherwise prompts you to upload one (never shows Dec 2025 simulated stock as live).
- **Expiry Offers (`src/forecasting/expiry_offers.py`):**
  - Scans uploaded stock expiring within `0..3` days; **strictly excludes expired stock** (`days_left < 0`).
  - Allocates forecast demand **first-expiry-first (FEFO)** so demand is never double-counted.
  - Uses a **fixed `15%` discount** (within the `25%` policy cap) matching the assumed **`+30%` sales uplift**.
  - `extra_plates = min(leftover_qty / qty_per_serving, 0.30 × normal_plates_before_expiry)`.
  - Partner ingredients must cover **normal forecast demand + extra plates**.
  - **Net benefit:** `extra_plates × (discounted_price − other_ing_cost) − normal_plates × discount_amt − ₹250` (does **not** double-count the sunk expiring ingredient cost). Shows **`offer`** only when positive; else **`use_first`** or **`review`**.
  - Displays **break-even uplift %** (~`21%` on the surplus demo), **% of leftover cleared**, and warns **`"Reduce next order or check transfer"`** whenever clearance is under `50%`.
- **CSV Uploads (`src/forecasting/uploads.py`):** Upload `Sales CSV` (added to `2024–2025` history, kept strictly separate from synthetic data in `data/extended/uploaded/`), `Current Stock CSV`, and `Optional Events/Promos CSV` (strictly validated; rejects future sales, negatives, duplicates, unknown IDs, and discounts `> 25%`).

### Screenshots

#### Cafe Home — Today's Forecast, 7-Day Chart, Prep & 2026 Backtest vs `lag_7`
![Cafe Home Today](docs/screenshots/00_cafe_home_today.png)

#### Expiry Offers — Surplus Demo (`sample_surplus_stock_demo.csv`: Break-Even Uplift & Low-Clearance Warnings)
![Expiry Offers with break-even uplift and warnings](docs/screenshots/09_expiry_offers_breakeven.png)

#### Expiry Offers — No Leftover Demo (`sample_current_stock_demo.csv`)
![Expiry Offers empty state](docs/screenshots/06_expiry_empty_demo.png)

*(After simulated manager Approve/Reject decisions: [08_expiry_surplus_decided.png](docs/screenshots/08_expiry_surplus_decided.png).)*

---

## 2. How to Run on Windows PowerShell (From a Fresh Clone)

No admin rights or global installs are required. Run commands inside `<project-root>`.

### 2.1 Install Dependencies & Run Tests

```powershell
# Fresh Python virtual environment with pinned dependencies
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements-stage6.txt

# Automated test suite (67 tests: parity, anti-leakage, causality, uploads, expiry offers, API, RAG)
.\venv\Scripts\python.exe -m pytest -q tests/
```

### 2.2 Refresh Data to Yesterday & Rebuild Today + 7-Day Forecast

Because the original `generate_dataset.py` is absent from the repository, `extend_2026.py` builds a **new, clearly labelled synthetic continuation** (`2026-01-01` → `yesterday`) without touching `data/raw/restaurant_sales.csv`.

```powershell
# Extend synthetic 2026 sales up to yesterday (new files under data/extended/synthetic/)
.\venv\Scripts\python.exe -m src.forecasting.extend_2026

# Fetch live Open-Meteo Nagpur weather (fallback if blocked), run recursive today+7d forecast & 2026 backtest
.\venv\Scripts\python.exe -m src.forecasting.live_engine

# Regenerate date-anchored demo stock CSVs (data/examples/*.csv)
.\venv\Scripts\python.exe -m src.forecasting.make_demo_stock
```

*(For real operations, skip `extend_2026` and upload your actual **Sales CSV** up to yesterday from the Cafe Home screen — it is added to history and kept strictly separate from synthetic data.)*

### 2.3 Start Backend & Frontend (Localhost Only)

**Terminal 1 — FastAPI backend (`http://127.0.0.1:8000`):**
```powershell
.\venv\Scripts\python.exe -m uvicorn src.api.main:app --host 127.0.0.1 --port 8000
```

**Terminal 2 — React + Vite dashboard (`http://127.0.0.1:5173`):**
```powershell
# Add portable Node.js to this session's PATH if not already on PATH
$env:PATH = "<path-to-portable-node>;$env:PATH"
Set-Location frontend

# Install exact pinned versions from package-lock.json
npm.cmd ci

# TypeScript check + production build
npm.cmd run build

# Start Vite dev server (proxies /api -> http://127.0.0.1:8000)
npm.cmd run dev
```

Open **`http://127.0.0.1:5173`**. To try Expiry Offers, upload `data/examples/sample_current_stock_demo.csv` (empty-state demo) or `data/examples/sample_surplus_stock_demo.csv` (surplus demo) into **Current Stock CSV**.

---

## 3. Architecture

```mermaid
flowchart LR
    Raw["Raw Synthetic Sales<br/>(2024-2025, 91,375 rows)"] --> Hist["History + Extension/Upload<br/>(synthetic/ vs uploaded/ separate)"]
    Weather["Open-Meteo Nagpur<br/>(no key; labelled fallback)"] --> Live["Recursive Live Engine<br/>(src/forecasting/live_engine.py;<br/>today + 7 days)"]
    Models["Frozen LightGBM Models<br/>(models/optimized/*.pkl)"] --> Live
    Hist --> Live
    Live --> Expiry["FEFO Expiry Offers<br/>(src/forecasting/expiry_offers.py;<br/>15% disc, +30% uplift)"]
    Stock["Uploaded Stock CSV<br/>(gitignored)"] --> Expiry
    Live --> API["FastAPI Backend<br/>(src/api/main.py; 127.0.0.1:8000)"]
    Expiry --> API
    Replay["Dec 2025 v3 / v3_fixed<br/>Backtest, Risk, Triage, RAG"] --> API
    API <--> AuditDB[("SQLite Audit Log<br/>approvals_v3.sqlite (gitignored)")]
    API <--> UI["React + Vite + Tailwind + Recharts<br/>(frontend/; 127.0.0.1:5173)"]
```

---

## 4. Limitations (Read Before Using)

- **Synthetic data:** Raw `2024–2025` sales (`0` historical stock-outs) and the `2026` statistical continuation (`synthetic_continuation_v1`; original `generate_dataset.py` is missing) are synthetic, not real cafe POS data.
- **2026 forecast error vs simple baseline:** On `50` weekly origins in the synthetic `2026` continuation (`43,750` rows), **LightGBM `p50` scored `WAPE = 23.68%` (~24%, `MAE = 8.40`, `bias = -1.99`)** vs **`WAPE = 29.43%` (~29%, `MAE = 10.44`, `bias = -0.01`)** for the simple **"same weekday last week" (`lag_7`)** baseline. Measures consistency with synthetic continuation, not real-world accuracy.
- **Narrow prediction intervals:** `P10–P90` caught real synthetic 2026 sales only **`69.08%`** (~69%) of the time — below the `80%` target (Dec 2025 replay coverage was `77.12%`).
- **Assumed `+30%` sales uplift:** Expiry Offers assume `+30%` extra demand at a fixed `15%` discount (not learned elasticity). Break-even uplift on the surplus demo dishes is **`20.6%–21.0%`** (~`21%`).
- **Offers clear very little surplus:** On `sample_surplus_stock_demo.csv`, offers clear only **`2.8%` (Cream), `11.0%` (Chicken), and `6.8%` (Paneer)** of leftover stock — triggering the `"Reduce next order or check transfer"` warning.
- **Unauthenticated simulated approvals:** Typed manager/reviewer names are **not** authenticated; approvals write only to local SQLite (`approvals_v3.sqlite`) and never publish offers or place orders.
- **Duplicate guard scope:** Cross-policy conflict blocking (`HTTP 409`) covers **`purchase_order` items only** (same outlet, ingredient, origin); transfers, promotions, and escalations are not cross-policy guarded.
- **Other caveats:** Upstream backtest forecasts use realized weather (`optimistic`); `recipes.csv` contains standardized assumptions; the Assistant is offline/rule-based (no live LLM); `baseline_adapter.py` exposes day-0 orders only (`28` rows), while Stage 4 evaluates rolling 7-day `(s, S)`.

---

## 5. Model Details & Historical Backtest Replay (Dec 2025, `v3` / `v3_fixed`)

The sidebar also keeps the 5 earlier governance and replay screens covering `2025-12-01`–`2025-12-28` (`4` weekly origins, Dec 29–31 excluded):

| Screen | Screenshot | Purpose |
| :--- | :---: | :--- |
| **Overview (Replay)** | [01_overview.png](docs/screenshots/01_overview.png) | `warmup_v3_fixed` / `stress_v3_fixed` policy totals & sensitivity (`0.5x/1x/2x`) |
| **Stock-Out Risk** | [02_risk.png](docs/screenshots/02_risk.png) | Filterable unmitigated 7-day Monte Carlo risk (`620` rows) |
| **Escalations** | [03_escalations.png](docs/screenshots/03_escalations.png) | `warmup only`: `URGENT (27)`, `DELAYED_PIPELINE (46)`, `OTHER (18)`, `LATER_ORDER_EXPECTED (268)` |
| **Recommendations** | [04_recommendations.png](docs/screenshots/04_recommendations.png) | `warmup only`: `baseline_sS` default (`28` day-0 POs) vs `proposed_heuristic` alternative (`359`) |
| **Assistant** | [05_assistant.png](docs/screenshots/05_assistant.png) | Read-only offline Q&A with exact `v3_warmup` & policy citations (no LLM) |

### Final Dec 2025 `v3_fixed` Results (Realized Demand, Full Cutoff Accounting, `1.0x`)

- **`warmup_v3_fixed`:** `baseline_sS` (default) **`₹2,724,724.05`** (SL `92.01%`) < `proposed_heuristic` `₹3,196,131.63` (SL `89.48%`) < `do_nothing` `₹6,421,982.62` (SL `67.76%`).
- **`stress_v3_fixed`:** `baseline_sS` (default) **`₹2,140,496.15`** (SL `95.84%`) < `proposed_heuristic` `₹2,435,674.37` (SL `95.27%`) < `do_nothing` `₹6,295,495.88` (SL `68.86%`).
- **Unmitigated risk (`v3`):** `warmup` Brier **`0.0712`** (uncertain `175`: `0.2143`, bias `-0.0441`); `stress` Brier **`0.0319`** (uncertain `86`: `0.1854`, bias `-0.0111`).
- **Temporal leakage fix:** Earlier `v1`/`v2` PO tables exposed future `delay_days` (`warmup_v2`: `80/140` delayed POs had `expected > origin`, `15` overdue mislabelled `on_time`) and double-counted delay jitter. `v3` (`4393d35`) split decision-time `pending_purchase_orders_v3_*` from eval-only `po_actual_arrivals_eval_v3_*` (single delay draw + sensitivity). `v3_fixed` (`c0e79d4`) made `baseline_sS`'s rolling `on_order_now` strictly causal and credited post-day-7 POs consistently across all 3 policies. Full audit: [reports/v3_leakage_audit.md](reports/v3_leakage_audit.md). Earlier `v1`, `v2`, and old `v3` outputs are **superseded**.
