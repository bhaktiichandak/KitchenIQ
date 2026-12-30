# KitchenIQ — Cafe Manager Decision-Support Dashboard

KitchenIQ is a **synthetic proof-of-concept** web app for a cafe manager (5 outlets, 25 dishes, 31 ingredients). It forecasts **today's and the next 7 days' sales**, tracks **Estimated stock** in a **FEFO batch stock ledger**, flags **shortage risk & order actions**, manages **dry-run supplier PO email drafts**, suggests **Expiry Offers**, explains **today's forecast (Manager Q&A)** with LightGBM TreeSHAP, and provides **Policy & Supplier Search** over 6 policies + 8 synthetic supplier profiles.

Older historical backtest replay (`2025-12-01`–`2025-12-28`), policy evaluation, and escalation triage screens are preserved under **Model Details** below.

> **Key Disclaimers**
> - **Synthetic data only:** All historical sales (`2024-01-01`–`2025-12-31`), 2026 continuation sales (`2026-01-01`–`2026-12-20`), recipes, costs, demo stock counts, and supplier profiles are synthetic.
> - **Not real-world validated:** Accuracy metrics, uplift assumptions, and Rupee figures are proof-of-concept simulations — never real-world savings or guaranteed demand.
> - **Human-in-the-loop & dry-run only:** Nothing is ordered, emailed, or published automatically. Actions use **demo accounts with local login** (`owner` / `manager` / `staff` / read-only `network_manager`, Argon2id-hashed passwords, HttpOnly session cookies, 5 failed attempts / 15-min lockout; no default passwords ship with the repo), and every write is attributed to the logged-in user. Supplier replies are **not** read automatically.
> - **Default offline assistant (`mock_offline`), optional live LLM via `.env`:** When no API key is configured, the Manager Assistant runs 100% offline with a deterministic tool router (`mock_offline`). Optional live tool-calling uses `.env` only (`KITCHENIQ_LLM_PROVIDER=gemini|openai`, `KITCHENIQ_LLM_API_KEY`, `KITCHENIQ_LLM_MODEL` defaulting to verified `gemini-3.5-flash-lite` or `gpt-5.4-mini` — `gemini-2.0-flash` was shut down June 2026).

---

## 1. Cafe Manager Product Features

### 1.1 Cafe Home (Today) — Forecast, Prep, Actions & Expiry Offers
- **Today's & 7-day forecast (`src/forecasting/live_engine.py`):** Recursive LightGBM forecast for `today` + next `7` days per outlet and dish (`P10–P90` range + regular-price revenue estimate), powered by **no-key live Open-Meteo Nagpur weather** (`21.1466, 79.0882`) with a clearly labelled historical monthly fallback if blocked.
- **Dynamic stale-data warning:** Compares `max_sales_date` against the system clock (`today - 1 day`) on every request. When sales history does not reach yesterday, **`Today`**, **`Orders`**, and **`Town Dashboard`** show an amber banner (*`"Stale data: Forecast uses data through <date>; today is <today>. Upload sales or refresh the data."`*), `Today` labels its date heading as `Forecast date: ... (stale — today is ...)`, and every `Town Dashboard` KPI shows its own `Date:`. See [35_stale_data_banner_desktop.png](docs/screenshots/35_stale_data_banner_desktop.png).
- **Today's prep list:** Dish forecast units and standardized `recipes.csv` ingredient quantities (`P50` likely, `P90` high).
- **Today's Actions — Shortage Risk (`src/ledger/shortage_risk.py`):** Reuses the **exact frozen `baseline_sS` rule** (`policy_parameters.csv` + `src/inventory/warmup_config.py` + primary supplier in `supplier_items.csv`). Subtracts open `draft + approved + sent` orders so the same shortage is not ordered twice. Clicking **`Draft Email`** creates a `draft` PO immediately and updates `On Order`.
- **Expiry Offers (`src/forecasting/expiry_offers.py`):** Reads directly from the **same FEFO stock ledger** when populated (or from an uploaded stock CSV). Scans `0..3` days left (**strictly excludes expired stock**), allocates demand FEFO, uses a **fixed `15%` discount** matching an assumed **`+30%` uplift**, requires partner ingredients to cover normal + extra plates, computes `net_benefit = extra × (disc_price − other_ing_cost) − normal × disc_amt − ₹250` (no sunk-cost double-count), and displays **break-even uplift %** (~`21%`) plus **`"Reduce next order or check transfer"`** whenever clearance `< 50%`.
- **CSV Uploads (`src/forecasting/uploads.py`):** Upload `Sales CSV` (auto-depletes the stock ledger **idempotently**, once per `(sale_date, outlet_id)`, and keeps uploaded history separate in `data/extended/uploaded/`), `Current Stock CSV`, and `Optional Events/Promos CSV`.

### 1.2 Stock Ledger & Supplier Email Drafts (`src/ledger/`)
- **FEFO batch ledger (`stock_ledger.py`):** Tracks `opening_count`, `delivery`, `sales_depletion` (automatic, strictly once per date/outlet), `waste` (FEFO or single-batch discard), and `physical_count_correction` (including single-batch quantity edits with exact variance) inside gitignored `data/simulated/ledger_v1.sqlite`. **Staff permissions:** `staff` may record `waste` and mark **manager-approved** PO deliveries received (`POST /api/emails/{draft_id}/receive` on their own outlet), but `POST /api/ledger/event` rejects `staff` (`HTTP 403`) on `opening_count`, `delivery`, and `physical_count_correction` (only `manager` on own outlet and `owner` allowed; `network_manager` read-only `403`; anonymous `401`). Optional `batch_id` (`batch_code`) supported per batch; **expired batches (`days_left < 0`) never count as usable stock**.
- **Stock screen & multi-batch CSVs:** One row per ingredient with total usable quantity, batch count, soonest expiry, and status (`OK` / `Use first` / `Expired`). Clicking a row expands its batches (`Batch ID`, `Qty`, `Expiry`, `Days left`, `OK`/`Use first`/`Expired`) with **`Edit qty`** (`manager`/`owner`) and **`Discard`** (`staff`/`manager`/`owner`). Stock CSV uploads accept multiple rows per ingredient/outlet with optional `batch_id`, rejecting duplicate `batch_id`s, exact duplicate rows, negative quantities, invalid dates, and unknown IDs. Three multi-batch demo CSVs live in `data/examples/`: `sample_current_stock_demo.csv`, `sample_surplus_stock_demo.csv`, and `sample_multibatch_stock_demo.csv`. Offer and `use_first` cards display exact `batch_label`, `batch_qty`, and expiry date.
- **Worked Reconciliation:** Exact identity breakdown per ingredient (`Opening + Deliveries − Sales × recipe − Waste ± Count adj = Current estimated stock`, showing each auto-depleted sales day and `identity diff: 0.0000`).
- **Supplier PO Email Drafts (`supplier_emails.py`):** Full lifecycle **`draft → approved → sent (dry-run preview until SMTP configured) → received`** (or `rejected`).
  - Edit wording **and quantity** while `draft` (`PUT /api/emails/{draft_id}/quantity` enforces MOQ, pack size, and max capacity from `supplier_items.csv` and recalculates `total_cost` server-side).
  - Atomic **`Import stock CSV to live batches`** (`POST /api/ledger/import-csv`) loads validated multi-batch CSV rows directly into `ledger_batches` (all-or-nothing rollback on duplicate `batch_id`).
  - **`Print prep sheet`** on `Today` produces a print-ready Morning Kitchen Prep & Fridge Pull Sheet combining dish counts, ingredient prep quantities, **`Use first` batch IDs** (excluding expired), and expected deliveries due today.
  - **`Advanced → Waste & Margins`** (`GET /api/cafe/insights`, `owner`/`manager` only) reports total `₹` lost to waste, expired stock value excluded, top wasted ingredients, and per-dish food-cost `%` / gross margin.
  - Human-only approve/reject (`HTTP 409` on duplicate open PO, double decision, or double send; `HTTP 403` on unapproved send).
  - **Agentic AI PO Email Drafter (`src/agent/po_email_agent.py`):** Clicking **`AI Draft Email`** runs a 4-step logged tool loop (`check_shortage_state` → `lookup_supplier_policy` → `check_urgent_context` → `compose_and_verify`), saves the `agent_trace` on the draft card, supports optional **Gemini / OpenAI** wording via `.env` (using already-installed `httpx`; default is offline grounded agent), and enforces a **verbatim numeric grounding guard** that blocks hallucinated prices/quantities. The agent can **only** create a `draft` — never approve or send.
  - **Zero-dependency `.env` loader (`src/env_loader.py`):** Automatically reads local `.env` (gitignored) on startup without overriding existing env vars or exposing secrets.
  - **Dry-run preview & real test-mode SMTP:** No email leaves the machine until ALL SMTP env vars (`KITCHENIQ_SMTP_HOST`, `KITCHENIQ_SMTP_USER`, `KITCHENIQ_SMTP_PASS`, `KITCHENIQ_TEST_EMAIL_TO`) are configured in `.env`. In test mode, `owner`/`manager` can verify SMTP login (`Check SMTP login`), enter their own test recipient email before clicking **`Send test email`**, and receive the `[KitchenIQ TEST]` email over `STARTTLS`/`SSL`. Failed SMTP sends return `HTTP 502` and leave the draft `approved`.
  - **Physical stock is added only when delivery is recorded** (`Mark Delivery Received`).
  - Rejecting a draft releases `on_order_qty`.
  - Explicit UI notice everywhere: **`"Supplier replies are not read automatically."`**

### 1.3 Manager Assistant (Chat), Manager Q&A & Policy / Supplier Search (`src/forecasting/explain_today.py`, `src/agent/`)
- **Grounded Tool-Calling Manager Assistant (`Ask → Chat`, `src/agent/manager_assistant/`):** Strictly **read-only** assistant with **10 read-only tools + 4 what-if tools** (`what_if_ingredient_unavailable`, `what_if_supplier_delayed`, `what_if_demand_change`, `what_if_offer_applied`), outlet- and role-scoped **inside every tool** (`staff` denied `get_dish_margins`; zero write/approve/send/order paths verified by AST test). All numbers come verbatim from tools (pre-computed totals & percentages); a strict numeric verifier rejects hallucinated numbers or numbers present only in chat history and falls back to a deterministic plain template.
  - **Safety & limits:** Prompt-injection safe (`<untrusted_data>` wrapping), chat history clamped to the last **`6`** plain-text user/assistant messages (never treated as tool results), max answer length **`2,400`** chars, rate-limited per user (`20/min` + configurable daily cap `KITCHENIQ_ASSISTANT_DAILY_CAP=100`), model names configurable **only via `.env`** (`extra="forbid"` rejects model/provider/key overrides in request bodies), and `GET /api/cafe/assistant/status` checks whether the configured model actually exists on the provider API.
  - **Optional `.env` LLM config:** Default is **`mock_offline`** (used whenever `KITCHENIQ_LLM_PROVIDER` is unset/`mock_offline`, OR when `KITCHENIQ_LLM_API_KEY` is blank). Live **Gemini** (`gemini-3.5-flash-lite`, sent via `x-goog-api-key` header) or **OpenAI** (`gpt-5.4-mini`) is used **only** when both `KITCHENIQ_LLM_PROVIDER=gemini|openai` AND a non-empty `KITCHENIQ_LLM_API_KEY` are read from `.env` (via `src/env_loader.py`; never from request bodies). `maxOutputTokens`/`max_tokens` is `1500`; truncated replies (`MAX_TOKENS`/`LENGTH`) fall back to the grounded template.
  - **Repository hygiene guard (`tests/test_repo_hygiene.py`):** Verifies runtime SQLite DBs/backups AND `.env` are gitignored & untracked, and scans tracked text files for real Gemini/OpenAI key patterns and non-empty `KITCHENIQ_LLM_API_KEY=...` assignments (ignoring clearly labelled dummy strings inside `tests/`).
  - **Third-party LLM data privacy:** When a live LLM provider is enabled, data sent to that third-party API is **limited to the user's question, the outlet ID, the read-only tool outputs retrieved for that question** (wrapped in `<untrusted_data>`), and up to `6` recent plain-text chat turns (never raw databases, `.env`, secrets, or API keys). All current KitchenIQ data is **synthetic**; using real cafe data with a third-party LLM requires the **cafe owner's explicit consent** and a review of the **provider's data/retention policy**.
  - **30-question evaluation (`tests/eval_manager_assistant.py`):** Reported **separately** for `--mode offline` (deterministic mock router — **NOT live LLM quality**) and `--mode live` (requires a real API key in `.env`; skips cleanly when unset), including template `fallback_rate`. **Old-rule live runs:** **`28/30 (93.3%)`** in the earlier Cleanup run and **`27/30 (90.0%)`** in the side-by-side run (where the new uniform rule scored **`28/30 (93.3%)`** on the same single run; a single question flipping between runs is within noise). **Disclosure:** The 30 questions were written by the developer, live results come from a **single run** against a non-deterministic model (`gemini-3.5-flash-lite`), individual checks were adjusted over time, and the uniform rule (`tests/fixtures/manager_qa_eval_uniform_rule.md`) was written **after** the earlier failures were known.
- **Manager Q&A (Today):** 100% offline (`mock_offline_manager_qa`). Reports **expected plates only** (explicitly states no customer/footfall count data exists), compares today against `lag_1` (yesterday), `lag_7` (same weekday last week), and `rolling_mean_28` (28-day average), and plots native LightGBM TreeSHAP feature contributions (`pred_contrib=True`, exact additivity `err ≈ 1.4e-13`). Always phrases explanations as **`"higher/lower than usual because the model weighs these inputs"`** — **never claims proven real-world causes**.
- **Policy & Supplier Search:** Offline TF-IDF section-level retriever (`src/agent/rag.py`) indexing **6 synthetic policy docs** (`policies/*.md`) + **8 synthetic supplier profiles** (`policies/suppliers/SUP01.md..SUP08.md`, generated verbatim from `suppliers.csv` and `supplier_items.csv` via `src/agent/generate_supplier_docs.py`). Answers render cleanly with headings, bold text, bullet lists, and formatted tables (no raw Markdown symbols), always with exact document § section citations and untrusted-data prompt-injection defence.

### 1.4 Menu Tab, Active Offers & Customer View (`src/forecasting/menu.py`, `frontend/src/pages/MenuPage.tsx`)
- **Primary navigation:** **`Today`**, **`Orders`**, **`Stock`**, **`Menu`**, **`Ask`** (with historical Dec 2025 replay and model accuracy tucked under **`Advanced`**). One-click Windows launcher: `.\start-kitchen-iq.ps1`.
- **Manager view (`GET /api/cafe/menu`):** Lists all **25 dishes across 6 categories** with latest `regular_price` (15 dishes changed price during 2024–2025), unexpired stock ledger availability (`Available`, `Limited`, `Unavailable`), approved offer reason (expiring ingredient, days left, assumed `+30%` uplift), **copyable customer message**, and a server-validated **Customer label** picker (`Today's Special`, `Limited Time`, or `Reduce Food Waste`; stored in SQLite; invalid labels return `HTTP 400`, extra price fields rejected with `HTTP 422`).
- **Auto-hidden offers:** Rejected, expired (`days_left < 0` / `expiry_date < today`), and out-of-stock (`Unavailable`) offers strictly disappear; unapproved (`proposed`) offers are never published to customers.
- **Today Active Offers & single-counted shortage checks:** `Today` displays an **`Active offers`** panel plus a non-mutating **`With approved offer — assumption`** card beside the unchanged normal forecast. `src/ledger/shortage_risk.py` adds approved, unexpired, in-stock offer extra ingredient use **once** per `(dish_id, date)` (including partner ingredients).
- **Customer view (`GET /api/customer/menu`):** Strict read-only public whitelist endpoint (full-screen & printable via `@media print`). Highlights active specials at the top with old price crossed out, new price, valid-until date, and **`Limited`** tag. Zero `"expiry"`, ingredient, cost, stock, uplift, or forecast data appears in the JSON or DOM.

### 1.5 Customer QR Ordering, Deep Links, Real Daily Sales & Billing (`src/orders/`, `frontend/src/pages/QrTablesPage.tsx`, `CustomerOrdersPage.tsx`)
- **Public deep links (no login):** `/menu/<OUTLET_ID>/<table-slug>` (e.g. `/menu/OUT01/table-5`, `/menu/OUT01/walk-in`, `/menu/OUT01/takeaway`) opens the public Customer Menu directly with outlet and table preselected. Invalid outlet codes show a safe inline error.
- **Printable Table QR Codes (`Menu → Table QR codes`, `owner`/`manager`):** Uses pure-Python **`segno==1.6.6`** (zero extra dependencies) to render crisp inline SVG table-tent cards (`Walk-in`, `Table 1`–`Table 12`, `Takeaway`). Each QR embeds **only** the public URL (`<KITCHENIQ_PUBLIC_BASE_URL>/menu/<OUTLET>/<slug>`) — zero tokens, names, emails, prices, or internal data.
  - Displays the active **`QR Base URL`** prominently.
  - **Localhost print guard:** Refuses to print while `base_url` is still `127.0.0.1` / `localhost` unless you explicitly check the confirmation box acknowledging phones cannot reach localhost.
- **Public Customer Menu ordering:** Customers pick a table/pickup label and optional name, select dishes with **`Add` / `− qty +`** (unavailable dishes disabled), review the cart, and click **`Place order`**. **All prices, approved offer discounts, and 5% GST (`2.5% CGST + 2.5% SGST`) are computed strictly on the server** — client-supplied price fields are rejected (`HTTP 422`).
- **Live manager notifications:** Selecting a dish immediately emits a debounced (`10s` per dish) **`item_selected`** notification; placing an order emits **`order_placed`**; paying a bill emits **`bill_paid`**. Managers/staff see a live polling notification bell (`GET /api/cafe/notifications`, every `4s`) with unread badge, dropdown, toast alert, and **`Mark all read`**.
- **Live Orders & GST billing (`Live Orders` tab):** Track customer orders through **`placed → preparing → ready → served → billed`** (or **`cancelled`**). Marking an order **`served`** runs **idempotent FEFO stock depletion** from unexpired batches only (expired batches are never touched). Any outlet-scoped `owner`, `manager`, or `staff` can generate a sequential **`INV-xxxx`** GST invoice and record simulated local payment (`UPI` / `Cash` / `Card` — no real payment gateway or card storage) with a full-screen printable receipt. Double-billing and invalid transitions return `HTTP 409`.
- **Separate Real Daily Sales Table (`real_daily_sales`):** Served and billed orders are aggregated **exactly once** (tracked via `real_sales_order_links`) per `(sale_date, outlet_id, menu_item_id)`, explicitly labelled `data_source = 'real_qr_orders'` (`is_synthetic = 0`). **`cancelled` and open in-kitchen orders are excluded.**
  - **Consistent business timezone:** `sale_date` is ALWAYS derived from the order's **`created_at_utc`** converted to `KITCHENIQ_TIMEZONE` (default **`Asia/Kolkata`**, UTC+05:30) — never the time it was later served or billed.
  - **Never mixed silently with forecasts:** Real orders stay separate from `data/raw/`, `data/extended/synthetic/`, and `data/extended/uploaded/`. Integration into `live_engine.py` is strictly behind an explicit opt-in switch (`include_real_orders=False` by default). **Sparse-day gap problem:** LightGBM depends on `lag_1`, `lag_7`, `lag_14`, `lag_28`, and rolling averages; scattered real-order days leave gaps that break lag features until continuous daily history exists (e.g. ≥ 28 consecutive days).
- **`Sold so far today` vs full-day forecast (`Today` screen, `GET /api/cafe/sales-progress`):** Compact progress bar comparing real served/billed QR orders created today against today's full-day `P50` forecast (plus open in-kitchen order count). Uses a configurable **assumed hourly curve** (`KITCHENIQ_HOURLY_CURVE_JSON`; default `10:00–22:00` since historical CSVs are daily-only). **The pace note and tick mark stay completely hidden until at least 1 real served/billed order exists today**, and no cause is ever claimed.
- **Customer order tracker & privacy:** Token-gated `GET /api/customer/orders/{id}?token=...` shows live progress and printable GST bill with a strict public whitelist (zero cost, margin, batch, ingredient, forecast, `menu_item_id`, `real_daily_sales`, or `"expiry"` data).

### 1.6 Main (Town) Dashboard (`src/town/`, `frontend/src/pages/TownDashboardPage.tsx`)
- **First screen for `owner` and read-only `network_manager`:** Whole-town snapshot across all 5 outlets (`GET /api/town/overview`, strictly `HTTP 403` for `manager` and `staff`, `HTTP 401` anonymous). Outlet managers and staff stay scoped strictly to their own outlet and never see the tab.
- **Top 5 KPI cards (each shows `data_source`, `as_of_date`, and `Synthetic` / `Demo/synthetic` / `Real QR orders` badge):** Expected sales today, Sold so far today, Outlets with alerts, Near-expiry stock value (`0–3d`), and Waste (last 7 days).
- **Exact parity with existing screens:** Reuses `live_forecast_today.csv` P50 revenue, `compute_sales_progress` real QR orders, `compute_shortage_risk_and_actions` (`baseline_sS` − `on_order`), `0–3d` FEFO near-expiry batches, and `insights.py` waste-cost formula (filtered to the last 7 days). Every green/amber/red status badge displays its exact server-computed rule on hover.
- **Priority alerts & read-only ingredient balance matrix:** Alerts sorted by severity and rupee impact link straight to each outlet's `Orders`, `Stock`, or `Today` view. Side-by-side Ingredient × Outlet table highlights shortages vs surplus (`> 7d` cover) and expiring batches (`0–3d`) with **no transfer or ordering actions** in this phase.
- **7-day trend charts:** Per-outlet daily sales (₹, synthetic history) and daily recorded waste (₹).
- **Owner-triggered DEMO town seed (`src/town/seed_town_demo.py`):** Seeds distinct synthetic DEMO stock profiles across `OUT01–OUT05` only when explicitly triggered by the owner (`POST /api/town/seed-demo` with confirmation modal, or CLI `.\venv\Scripts\python.exe -m src.town.seed_town_demo --confirm`). Always backs up `ledger_v1.sqlite` first (`.bak.<timestamp>`) and refuses (`HTTP 409`) to overwrite any real/non-demo stock rows.
  > **Display-only disclaimer:** The hand-made demo imbalances across outlets are **for display only**. They are **NOT evidence that stock sharing reduces waste**; that will be measured separately on real operational data.

### 1.7 Outlet Stock Sharing / Transfers (`src/transfers/`, `frontend/src/pages/TransfersPage.tsx`)
- **Batch-level suggestions (`GET /api/transfers/suggestions`):** Matches shortages and near-expiry batches (`0–3d`) using `policy_parameters.csv` (`min_donor_cover_days_after_transfer = 2.5d`, `max_transfer_share_of_surplus = 0.60`, `expiry_buffer_days = 2d`). Original `expiry_date` and `batch_code` travel with every batch; batches expiring before arrival buffer or before the receiver's P50 forecast can consume them are **rejected** with explicit reasons. Never creates duplicate suggestions when `(to_outlet_id, ingredient_id)` already has an open or in-transit transfer.
- **Cold-chain & synthetic assumptions:** Chilled/frozen items display **`requires cold chain`** and are blocked on routes where `cold_chain_allowed = 0` (`HTTP 400`). Transport cost (`₹250` fixed + per-unit) and lead time (`0–1` days) from `transfer_costs.csv` are explicitly labelled **synthetic assumptions**.
- **Strict human-controlled workflow:** `requested → approved (donor) → in_transit (donor ships; stock leaves donor HERE) → received (receiver confirms, partial allowed; usable stock enters receiver HERE)` or `rejected` / `cancelled`. `owner` can act for any outlet; `network_manager` is strictly **read-only** (`HTTP 403` on every write). Edge cases handled & tested: stock changed after approval (`409`), qty above remaining (`400`/`409`), double approval/dispatch/receipt (`409`), partial receipt recorded as `transfer_loss`, and **expired on arrival** excluded from usable stock (logged as `waste`).
- **Safe `ledger_v1.sqlite` migration:** Extending `stock_ledger_events` with `transfer_out`, `transfer_in`, and `transfer_loss` backs up the DB first (`*.sqlite.bak.<timestamp>`, gitignored) and preserves every existing row and `event_type` unchanged.
- **3-Layout Benefit Simulation (`src/transfers/evaluate.py`, synthetic data & hand-made imbalances):** Identical 7-day P50 demand and identical opening stock for Run A (no transfers) vs Run B (policy-compliant transfers):
  - **`primary_demo`:** `7` transfers · Waste `₹27,957.14 → ₹27,957.14` · Stock-outs `₹527,353.71 → ₹451,397.12` · Transport `₹2,808.44` · Net **`₹73,148.15`** *(cost does not outweigh savings)*
  - **`alt_demo`:** `5` transfers · Waste `₹5,515.77 → ₹5,515.77` · Stock-outs `₹424,350.99 → ₹401,555.33` · Transport `₹1,953.46` · Net **`₹20,842.20`** *(cost does not outweigh savings)*
  - **`balanced_no_imbalance`:** `0` transfers · Waste `₹0.00 → ₹0.00` · Stock-outs `₹186,559.75 → ₹186,559.75` · Transport `₹0.00` · Net **`₹0.00`**
  - *Note:* In both imbalanced demo layouts, **all** simulated savings came from preventing stock-outs (`₹0` waste saved, because short-life near-expiry batches missed `expiry_buffer_days = 2`). These numbers are synthetic PoC simulations, **not** real-world validated ROI.
- **Monte Carlo Evaluation — NO Hand-Made Imbalances (`src/transfers/monte_carlo.py`, `GET /api/transfers/monte-carlo`):**
  - `200` paired draws (`seed=42`, `7`-day horizon, **synthetic proof-of-concept data**). Each outlet starts at its exact frozen **`baseline_sS`** stock from its own forecast; realized demand resamples **`28` joint signed backtest residual vectors** (`actual − p50`, mean bias `+2.229` plates) from `recursive_forecast_backtest.csv`. Same draws & opening stock for Run A (no transfers) vs Run B (policy transfers).
  - | Metric (`With − Without`) | Mean | Median | P10 | P90 |
    | :--- | ---: | ---: | ---: | ---: |
    | Stock-outs avoided (plates) | `49.00` | `45.09` | `15.00` | `89.25` |
    | **Lost gross margin avoided (MAIN)** | **`₹8,083.17`** | `₹6,560.42` | `₹2,050.01` | `₹15,107.92` |
    | Lost revenue avoided *(separate)* | `₹9,984.77` | `₹7,931.24` | `₹2,394.29` | `₹18,664.86` |
    | Waste saved | `₹2.19` | `₹0.00` | `₹0.00` | `₹0.00` |
    | Transport cost *(synthetic ₹250 fixed +/unit)* | `₹11,901.58` | `₹11,706.40` | `₹9,820.48` | `₹14,277.19` |
    | **Net benefit (`GM + waste − transport`)** | **`−₹3,816.22`** | `−₹4,600.18` | `−₹9,581.50` | `+₹2,502.99` |
  - **Honest takeaway:** Average transfers/draw = **`45.72`**; transfers helped in **only `19.5%` of draws** (`net > 0`). **Waste was essentially NOT reduced** (median `₹0.00`, mean `₹2.19`) because fresh `baseline_sS` stock starts with natural shelf life and `expiry_buffer_days = 2d` blocks soon-expiring batches. Without hand-made imbalances or a minimum cost-benefit filter, synthetic transport cost (`₹11,901.58`) **outweighs** gross margin saved (`₹8,083.17`) on average. No parameters were tuned.

### 1.8 ML Lifecycle, Shock-Year Study, Drift Monitor & Champion/Challenger (`src/lifecycle/`)
> **Methodological Disclaimers (Read First):**
> - **Synthetic gains ≠ real accuracy:** Gains measured on synthetic shock copies or synthetic continuations prove **nothing** about real-world accuracy.
> - **Hyperparameter tuning caveat:** Earlier hyperparameter tuning used **all of `2024–2025`**, so absolute scores on `2024–2025` are slightly optimistic; **only comparisons between strategies on the same data are meaningful**.
> - **Short post-recovery window:** With two years of raw data (`2024–2025`), the "next normal year" after a 2025 shock can only be tested for about **4 months** (`2025-09-01` → `2025-12-31`).
> - **Frozen artifacts untouched:** `models/optimized/*`, `data/raw/*`, and `data/processed/*` were never modified; new versioned models live under `models/registry/` and study outputs under `reports/ml_lifecycle/`.

- **Shock-Year Study (real `2024–2025` copy: 13m normal `2024-01..2025-01`, shock `2025-02..2025-05`, recovery `2025-06..2025-08`, post-normal 4m `2025-09..2025-12`):**
  - Causal online detector uses **only past errors (`< d`)**: detected `-40%` and `-60%` shocks in **`4` days** (`2025-02-05`); `-20%` stayed below trigger threshold (`no detection`).
  - **False positive rate ([detector_fpr.json](reports/ml_lifecycle/detector_fpr.json), unchanged thresholds: `7d` window, `bias < -18%`, `WAPE > 32%`, `2d` confirm):**
    - Normal pre-shock (`2024-10-04..2025-01-31`, `120` days): **`0.0` alarms / 100 days** (`0` alarm days, `0` episodes).
    - No-shock control (`2025-02-01..2025-05-31`, `120` days): **`0.0` alarms / 100 days** (`0` alarm days, `0` episodes).
  - **`-40%` gradual recovery (WAPE % / P10–P90 coverage %):**
    - `no_handling`: shock `22.93%` (`83.37%`) · recovery `20.07%` (`79.34%`) · post-normal `19.87%` (`82.41%`)
    - `disruption_flag_oracle`: shock `22.93%` · recovery `19.95%` · post-normal `19.72%`
    - `disruption_flag_detected`: shock `22.86%` · recovery `19.95%` · post-normal `19.72%`
    - `downweight_shock (0.25)`: shock `22.83%` · recovery `19.84%` · post-normal **`19.67%`**
    - `both_detected`: shock **`22.76%`** (`84.01%`) · recovery **`19.72%`** (`80.45%`) · post-normal `19.68%` (`82.60%`)
  - **Spread across other shocks:**
    - `-20%` gradual: shock `19.69%` (`no_handling`) vs `19.58%` (`downweight_shock`) — tiny gap (`0.11 pp`).
    - `-60%` gradual: recovery `21.88%` (`no_handling`) vs **`20.61%`** (`both_detected` / `both_oracle`) — **`1.27 pp` gain** during recovery!
    - `-40%` sudden: recovery `21.32%` (`no_handling`) vs **`21.07%`** (`disruption_flag`) — small gap (`0.25 pp`).
  - Charts: [shock_comparison.png](reports/ml_lifecycle/shock_comparison.png), [rolling_origin.png](reports/ml_lifecycle/rolling_origin.png), [time_index_study.png](reports/ml_lifecycle/time_index_study.png) · UI card: [25_model_health_drift.png](docs/screenshots/25_model_health_drift.png).
- **Rolling-Origin Monthly Lifecycle (`2025-04` → `2025-12`, 9 months):**
  - Frozen (`2025-03-31`): mean WAPE **`18.91%`** · Monthly expanding: **`18.92%`** · Monthly rolling `365d`: **`19.09%`**.
- **`time_index` Extrapolation Study (`2025-10` → `2025-12` held-out):**
  - `with_time_index`: **`19.10%`** WAPE (`80.25%` cov, bias `-0.003`) — **kept (winner)**.
  - `without_time_index`: `19.27%` WAPE (`81.30%` cov, bias `-0.130`).
  - Out-of-range sweep (`time_index = 610 → 1095`): mean prediction stays **flat at `29.583` plates** (tree splits saturate rather than extrapolating linearly).
- **Drift Monitor & Automatic Baseline Fallback (`src/lifecycle/drift.py`, shown on `Town Dashboard`):**
  - Thresholds in `src/lifecycle/config.py`: alert on rolling 28d `WAPE > 30%`, `|bias| > 5 plates`, or `coverage < 70%`; **fallback to `fallback_lag_7`** when model rolling WAPE exceeds `lag_7` rolling WAPE on the exact same days for **`N = 5` consecutive days**.
  - Current real `2025-10..2025-12` status: WAPE **`18.85%`** vs `lag_7` **`30.79%`**, bias **`-0.46`**, coverage **`80.23%`**, `0` worse days → **Healthy** (`alert_active=False`, `fallback_to_baseline=False`).
- **Champion/Challenger Gate & Rollback (`models/registry/`):**
  - Historical study models kept in registry: `v1_expanding_20250930` (`WAPE 18.94%`, `coverage 80.0%`); `v2_rolling365_20250930` **rejected** (`WAPE 19.30%`, `-0.36 pp` vs required `+0.50 pp` margin).
  - **Currently active live champion (`models/registry/active.json`):** **`v0_optimized_baseline`** (exact byte-copy of `models/optimized/`, activated in Phase 4 — see Section 10).
  - CLI: `.\venv\Scripts\python.exe -m src.lifecycle.train --window-type expanding|rolling` · `.\venv\Scripts\python.exe -m src.lifecycle.registry list|rollback`.

### 1.9 Login, Roles & Account CLI (`src/auth/`)
- **Four roles:**
  - **`owner`:** Full access across all 5 outlets (`OUT01–OUT05`), Town Dashboard, demo seeding, Dec 2025 Replay overview, and historical replay approvals.
  - **`network_manager`:** Read-only Town Dashboard and cross-outlet read-only views across all 5 outlets. Blocked (`HTTP 403`) from every write, approve, reject, order, send, waste, bill, upload, and seed endpoint. Existing `auth_v1.sqlite` databases are safely migrated (timestamped `.bak` copy created first; all users and password hashes preserved unchanged).
  - **`manager`:** Scoped strictly to assigned outlet(s). Can draft/edit/approve/reject/send PO emails, approve/reject expiry offers, choose customer menu labels, and upload CSVs for their outlet(s).
  - **`staff`:** Scoped strictly to assigned outlet(s). Can view Today/Orders/Stock/Menu/Ask, record `waste`, and mark **manager-approved** PO deliveries received (`POST /api/emails/{draft_id}/receive`). Blocked (`HTTP 403`) on `opening_count`, `delivery`, and `physical_count_correction` via `POST /api/ledger/event`, ordering, approvals, uploads, demo seeding, and replay screens.
- **Public read-only Customer Menu:** `GET /api/customer/menu` stays accessible without login (via `"View Today's Customer Menu →"` on the Sign in screen).
- **Security implementation:** `argon2-cffi` (Argon2id) password hashing, opaque SHA-256-hashed session tokens stored in SQLite (`data/simulated/auth_v1.sqlite`, gitignored), `HttpOnly` + `SameSite=Lax` cookies (12h expiry), logout revocation, and SQLite-backed login rate limiting (`5` failed attempts / `15` min per IP+username → `HTTP 429`).
- **No default passwords — manage accounts in the terminal:**
  ```powershell
  # First-run interactive owner setup (also invoked automatically by .\start-kitchen-iq.ps1)
  .\venv\Scripts\python.exe -m src.auth.cli create-owner

  # Add a read-only network_manager account (Town Dashboard + all 5 outlets, zero write access)
  .\venv\Scripts\python.exe -m src.auth.cli create-network-manager --username regionlead

  # Add a manager or staff account scoped to specific outlet(s)
  .\venv\Scripts\python.exe -m src.auth.cli create-user --username alice --role manager --outlets OUT01,OUT02

  # Reset a password (immediately revokes all active sessions for that user)
  .\venv\Scripts\python.exe -m src.auth.cli reset-password --username alice

  # List accounts (never prints password hashes)
  .\venv\Scripts\python.exe -m src.auth.cli list-users
  ```

---

### Screenshots

#### Phase 2 — Sign In (with public Customer Menu link)
![Sign in screen](reports/ui/24_phase2_login_desktop.png)

#### Phase 2 — Public Customer Menu (accessible without logging in)
![Public Customer Menu](reports/ui/25_phase2_public_customer_menu.png)

#### Phase 1 — Today (`Active offers` & `With approved offer` assumption)
![Today Active offers panel](reports/ui/20_phase1_today_active_offers.png)

#### Phase 1 — Menu (Manager view with label picker, reason & copyable message)
![Menu Manager view](reports/ui/21_phase1_menu_manager.png)

#### Phase 1 — Menu (Customer view — printable, zero private data)
![Menu Customer view](reports/ui/22_phase1_menu_customer.png)

#### Cafe Home — Today's Forecast, 7-Day Chart, Prep & 2026 Backtest vs `lag_7`
![Cafe Home Today](docs/screenshots/00_cafe_home_today.png)

#### Cafe Home — Today's Actions (after drafting Chicken PO) & Shared Expiry Offers
![Cafe Home actions and expiry offers](docs/screenshots/13_stage8_home_draft_onorder.png)

#### Stock Ledger & Emails — 3-Day Auto Sales Depletion, Worked Reconciliation & Dry-Run PO Email
![Stock ledger reconciliation and dry-run email preview](docs/screenshots/12_stage8_ledger_depletion_emails.png)

#### Manager Q&A (Today) — Expected Plates, Lag Comparisons & LightGBM TreeSHAP Contributions
![Manager Q&A with TreeSHAP bar chart](docs/screenshots/14_stage8_manager_qa.png)

#### QR Ordering — Printable Table QR Codes (with Localhost Print Guard)
![Printable Table QR Codes with localhost guard](docs/screenshots/16_qr_tables_localhost_guard.png)

#### QR Ordering — Public Deep-Link Customer Menu (`/menu/OUT01/table-5`, No Login)
![Customer Menu deep link Table 5](docs/screenshots/17_qr_deep_link_table5.png)

#### Today — `Sold so far today` vs Full-Day Forecast (Real QR Orders + Assumed Pace)
![Today Sold so far progress card](docs/screenshots/18_today_sold_so_far.png)

#### Outlet Stock Sharing — Suggestions, Workflow & 3-Layout Benefit Check
![Transfers suggestions and cold-chain badges](docs/screenshots/23_transfers_suggestions.png)

![Transfers 3-layout benefit simulation](docs/screenshots/24_transfers_benefit.png)

#### Main (Town) Dashboard — Owner / `network_manager` (Desktop & Mobile)
![Town Dashboard desktop](docs/screenshots/21_town_dashboard_desktop.png)

![Town Dashboard mobile](docs/screenshots/22_town_dashboard_mobile.png)

#### Manager Assistant (Chat) — What-If Answer, `Tools & sources` & Refusal Guard
![Manager Assistant Chat what-if answer](docs/screenshots/19_manager_assistant_chat.png)

![Manager Assistant Chat read-only refusal](docs/screenshots/20_manager_assistant_refusal.png)

#### Policy & Supplier Search — Cleanly Rendered Tables & Citations (`SUP01..SUP08`)
![Policy and Supplier Search clean markdown tables](docs/screenshots/15_stage8_supplier_rag.png)

---

## 2. How to Run on Windows PowerShell (From a Fresh Clone)

No admin rights or global installs are required. Run commands inside `<project-root>`.

### 2.1 Install Dependencies & Run Tests

```powershell
# Fresh Python virtual environment with pinned dependencies (includes matplotlib==3.11.2 for lifecycle/tests)
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements-stage6.txt

# Automated test suite (206 tests: parity, anti-leakage, causality, ledger, batches, RBAC, stale-data banner, default-password LAN guard, emails, agentic PO email & grounding guard, PO qty edit, CSV import, insights, TreeSHAP Q&A, supplier RAG, Menu, QR deep links, printable table QRs, real_daily_sales exact-once & midnight TZ, today_local_date midnight & differing-machine-TZ, repo hygiene for DBs/.env/keys/registry, verifier sign enforcement, sales progress, customer ordering/notifications/GST billing/privacy, security hardening/CSRF/rate limits, intraday 1 & 1b + explicit log-outlier route, Phase 2 uncertainty, transfers & emergency transfers + hard limits + 2-instance escalation, Phase 4 monthly retraining & challengers + CRLF-safe model loader + calibration-recheck notice, Phase 5 promotions & posters + SVG escaping, Phase 6.1 cache safety / copy isolation / model reload / gzip / WAL backup, ML lifecycle, auth, API)
.\venv\Scripts\python.exe -m pytest -q tests/
```

### 2.2 Before a Demo — Refresh Data to Yesterday & Rebuild Today + 7-Day Forecast

Because the original `generate_dataset.py` is absent from the repository, run `extend_2026.py` + `live_engine.py` **before a demo** so `Today`, `Orders`, and `Town Dashboard` do not show a stale-data banner. This builds a **new, clearly labelled synthetic continuation** (`2026-01-01` → `yesterday`) without touching `data/raw/restaurant_sales.csv`.

```powershell
# Extend synthetic 2026 sales up to yesterday (data/extended/synthetic/)
.\venv\Scripts\python.exe -m src.forecasting.extend_2026

# Fetch live Open-Meteo Nagpur weather (fallback if blocked), run recursive today+7d forecast & 2026 backtest
.\venv\Scripts\python.exe -m src.forecasting.live_engine

# Regenerate date-anchored demo stock CSVs (data/examples/*.csv)
.\venv\Scripts\python.exe -m src.forecasting.make_demo_stock

# (Optional) Regenerate synthetic supplier Markdown docs from suppliers.csv & supplier_items.csv
.\venv\Scripts\python.exe -m src.agent.generate_supplier_docs
```

> **Pre-demo LLM check:** Before showing **`Ask → Chat`**, check whether `.env` sets `KITCHENIQ_LLM_PROVIDER=gemini` with a key (live Gemini — sends the question + retrieved tool outputs to Google) or leaves it unset/`mock_offline` (100% offline deterministic router). Confirm live status in the UI header or `GET /api/cafe/assistant/status`.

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

### 2.4 How to Seed the 3-Day Demo Stock Ledger

Open **`http://127.0.0.1:5173`**, go to **`Stock Ledger & Emails`**, and click **`Load DEMO Opening Count (3d ago)`** (for `OUT01`), **or** call the API directly:

```powershell
# Requires an authenticated owner or manager session cookie (anonymous calls return HTTP 401):
# Recommended: click "Load DEMO Opening Count (3d ago)" in the UI, or for all 5 outlets run:
.\venv\Scripts\python.exe -m src.town.seed_town_demo --confirm
```

This creates synthetic DEMO opening stock dated `today - 3 days`, automatically runs **3 days of idempotent sales depletion** + `2.0 kg` DEMO Paneer waste, leaves **4 near-shortage items** (`Chicken`, `Paneer`, `Milk`, `Cabbage`), **1 near-expiry surplus Cream batch** (feeding Expiry Offers), and **1 pre-expired Milk batch** (`3.50 L`, strictly excluded).

*(Optional SMTP test-mode setup: copy `.env.example` to `.env` — never commit `.env` — and fill in `KITCHENIQ_SMTP_HOST`, `KITCHENIQ_SMTP_PORT`, `KITCHENIQ_SMTP_USER`, `KITCHENIQ_SMTP_PASS`, `KITCHENIQ_SMTP_FROM`, and `KITCHENIQ_TEST_EMAIL_TO`. Until then, all supplier emails remain strictly in dry-run preview mode.)*

### 2.5 Phone Testing on Wi-Fi / Hotspot (Optional LAN Mode)

Default startup (`.\start-kitchen-iq.ps1`) binds strictly to **`127.0.0.1` (localhost only)**.

> **LAN MODE SECURITY WARNING:**
> `.\start-kitchen-iq.ps1 -Lan` exposes the **ENTIRE Vite app — INCLUDING the staff login page — to everyone on that Wi-Fi network**, not only the customer menu.
> - **Recommended for demos:** use a **phone hotspot** or trusted private home network.
> - **NEVER use LAN mode on public Wi-Fi** (cafes, airports, shared office guest networks).
> - **Default/weak password guard:** `start-kitchen-iq.ps1 -Lan` runs `python -m src.auth.cli check-default-passwords` and **refuses to start** while any active account uses a common/default demo password unless you explicitly pass **`-ConfirmWeakLanPasswords`**.
> - **Firewall:** if Windows Firewall prompts, allow TCP port **`5173`** on your **Private** profile only.

```powershell
# Auto-detect your PC's Wi-Fi IPv4, set KITCHENIQ_ALLOWED_ORIGINS & KITCHENIQ_PUBLIC_BASE_URL, and start Vite on 0.0.0.0:5173
.\start-kitchen-iq.ps1 -Lan

# Or specify your IP explicitly (e.g. phone hotspot IP)
.\start-kitchen-iq.ps1 -Lan -LanIp 192.168.43.10 -OutletId OUT01
```

Then:
1. On your PC, open **`Menu → Table QR codes`** — verify the green **`QR Base URL`** shows `http://<YOUR_WIFI_IP>:5173` (not `127.0.0.1`), then print or display the table-tent cards.
2. On your phone (same hotspot/Wi-Fi), scan a QR code or open **`http://<YOUR_WIFI_IP>:5173/menu/OUT01/table-5`** — the public menu opens with `OUT01` and `Table 5` preselected (**no login**).
3. Place an order on the phone → watch the bell notification & **`Live Orders`** on the PC → advance **`preparing → ready → served`** → check **`Today → Sold so far today`** and **`Stock`** FEFO deduction.

---

## 3. Architecture

```mermaid
flowchart LR
    Raw["Raw Synthetic Sales<br/>(2024-2025, 91,375 rows)"] --> Hist["History + Extension/Upload<br/>(synthetic/ vs uploaded/ separate)"]
    Weather["Open-Meteo Nagpur<br/>(no key; labelled fallback)"] --> Live["Recursive Live Engine<br/>(today + 7 days)"]
    Models["Active Registry Champion<br/>(v0_optimized_baseline; fallback models/optimized/*.pkl)"] --> Live
    Models --> QA["Manager Q&A<br/>(TreeSHAP pred_contrib=True;<br/>expected plates only)"]
    Hist --> Live
    Hist --> Ledger[("FEFO Stock Ledger & Emails<br/>ledger_v1.sqlite (gitignored)")]
    Live --> Actions["Today's Actions<br/>(frozen baseline_sS − on_order)"]
    Ledger <--> Actions
    Ledger --> Expiry["FEFO Expiry Offers<br/>(15% disc, +30% uplift)"]
    Live --> Expiry
    Actions --> Emails["Dry-Run / Test-Mode<br/>Supplier PO Email Drafts"]
    Emails <--> Ledger
    Docs["6 Policy Docs +<br/>8 Supplier Profiles (SUP01..08)"] --> RAG["Offline TF-IDF RAG<br/>(clean table rendering)"]
    Live & Ledger & Actions & Expiry & QA & RAG --> API["FastAPI Backend<br/>(127.0.0.1:8000)"]
    Replay["Dec 2025 v3 / v3_fixed<br/>Backtest, Risk, Triage"] --> API
    API <--> AuditDB[("Governance Audit Log<br/>approvals_v3.sqlite (gitignored)")]
    API <--> UI["React + Vite + Tailwind + Recharts<br/>(127.0.0.1:5173)"]
```

---

## 4. Limitations (Read Before Using)

- **Synthetic data & unknown source/license:** Raw `2024–2025` sales (`data/raw/restaurant_sales.csv`, `91,375` rows, `is_synthetic == True`, `0` historical stock-outs), the `2026` continuation (`synthetic_continuation_v1`; original `generate_dataset.py` is missing), demo opening counts, waste events, costs, and supplier profiles are synthetic. **There is no `LICENSE` file or provenance metadata for `data/raw/restaurant_sales.csv` in this repository — its original creator, external source, and license are unknown.**
- **No customer/footfall data:** Manager Q&A reports **expected plates only**. Feature contributions (`pred_contrib=True`) reflect what the LightGBM model weighs, **not proven real-world causes**.
- **2026 forecast error vs simple baseline:** On `50` weekly origins in the synthetic `2026` continuation (`43,750` rows), **LightGBM `p50` scored `WAPE = 23.68%` (`MAE = 8.40`, `bias = -1.99`)** vs **`WAPE = 29.43%` (`MAE = 10.44`, `bias = -0.01`)** for **"same weekday last week" (`lag_7`)**. `P10–P90` coverage was **`69.08%`** (Dec 2025 replay: `77.12%`).
- **Assumed `+30%` sales uplift:** Expiry Offers assume `+30%` extra demand at a fixed `15%` discount (break-even uplift `20.6%–21.0%`), and clear very little surplus (`1.9%–11.0%` across demos), triggering `"Reduce next order or check transfer"`.
- **Dry-run email & no reply ingestion:** Emails do not send unless SMTP env vars are added in `.env`; test mode sends only to `KITCHENIQ_TEST_EMAIL_TO`; **supplier replies are not read automatically**.
- **Security limits (LOCAL USE ONLY):** Authentication (`argon2-cffi` + HttpOnly `SameSite=Lax` cookies) is designed for local localhost (`127.0.0.1`) use only. **Set `KITCHENIQ_COOKIE_SECURE=1` behind HTTPS** (leave unset only on local `http://127.0.0.1`), and set `KITCHENIQ_ALLOWED_ORIGINS` (comma-separated) to match your real frontend origin. All state-changing routes (`POST`/`PUT`/`PATCH`/`DELETE`) enforce CSRF checks (`Origin`, `Referer`, `Sec-Fetch-Site`). Public customer routes enforce a **`16 KB`** body limit (`HTTP 413`), SQLite rate limits per IP and per table (`HTTP 429`), order caps (`15` distinct items, `10`/dish, `25` total servings, `3` open orders/table), and duplicate-submit rejection (`idempotency_key` + `15s` identical-order check → `HTTP 409`). Global `POST /api/cafe/upload-calendar` and `GET /api/audit-log` are **owner-only**, and email audit logs on `/api/emails` and `/api/ledger` are scoped to the user's outlet(s). Proper reverse-proxy hosting, a managed database, centralized rate limiting, and real SMTP/identity controls are required before any real-world or internet-facing deployment.
- **Duplicate guard scope:** Cross-policy conflict blocking (`HTTP 409`) covers **`purchase_order` items only** on the Replay Recommendations screen. In the Stage 8 ledger, duplicate open PO drafts per `(outlet_id, ingredient_id)` also return `HTTP 409`.
- **Other caveats:** Upstream Dec 2025 backtest forecasts use realized weather (`optimistic`); `recipes.csv` contains standardized assumptions; the Manager Assistant defaults to `mock_offline` whenever `KITCHENIQ_LLM_PROVIDER` is unset/`mock_offline` or `KITCHENIQ_LLM_API_KEY` is blank — Gemini (`gemini-3.5-flash-lite`) or OpenAI (`gpt-5.4-mini`) is used only when both provider and key are set in gitignored `.env` (verified by `tests/test_repo_hygiene.py`); offline mock eval pass rates measure the deterministic router only, NOT live LLM quality; no substitute/alternate ingredient mapping exists in the dataset; real cafe data must not be sent to any third-party LLM without the owner's consent and a provider data policy check; `baseline_adapter.py` exposes day-0 orders only (`28` rows), while Stage 4 evaluates rolling 7-day `(s, S)`.
- **Demo scripts:** See [docs/demo_script.md](docs/demo_script.md) (5–7 min end-to-end verified flow: forecast → stock → draft order → QR order → bill → owner dashboard) and [DEMO_SCRIPT.md](DEMO_SCRIPT.md) (pre-demo checklist, fallback screenshots, and 10 hardest Q&As).

---

## 5. Model Details & Historical Backtest Replay (Dec 2025, `v3` / `v3_fixed`)

| Screen | Screenshot | Purpose |
| :--- | :---: | :--- |
| **Overview (Replay)** | [01_overview.png](docs/screenshots/01_overview.png) | `warmup_v3_fixed` / `stress_v3_fixed` policy totals & sensitivity (`0.5x/1x/2x`) |
| **Stock-Out Risk** | [02_risk.png](docs/screenshots/02_risk.png) | Filterable unmitigated 7-day Monte Carlo risk (`620` rows) |
| **Escalations** | [03_escalations.png](docs/screenshots/03_escalations.png) | `warmup only`: `URGENT (27)`, `DELAYED_PIPELINE (46)`, `OTHER (18)`, `LATER_ORDER_EXPECTED (268)` |
| **Recommendations** | [04_recommendations.png](docs/screenshots/04_recommendations.png) | `warmup only`: `baseline_sS` default (`28` day-0 POs) vs `proposed_heuristic` alternative (`359`) |

### Final Dec 2025 `v3_fixed` Results (Realized Demand, Full Cutoff Accounting, `1.0x`)

- **`warmup_v3_fixed`:** `baseline_sS` (default) **`₹2,724,724.05`** (SL `92.01%`) < `proposed_heuristic` `₹3,196,131.63` (SL `89.48%`) < `do_nothing` `₹6,421,982.62` (SL `67.76%`).
- **`stress_v3_fixed`:** `baseline_sS` (default) **`₹2,140,496.15`** (SL `95.84%`) < `proposed_heuristic` `₹2,435,674.37` (SL `95.27%`) < `do_nothing` `₹6,295,495.88` (SL `68.86%`).
- **Unmitigated risk (`v3`):** `warmup` Brier **`0.0712`** (uncertain `175`: `0.2143`, bias `-0.0441`); `stress` Brier **`0.0319`** (uncertain `86`: `0.1854`, bias `-0.0111`).
- **Temporal leakage fix:** Earlier `v1`/`v2` PO tables exposed future `delay_days` and double-counted delay jitter. `v3` (`4393d35`) split decision-time POs from eval-only arrivals; `v3_fixed` (`c0e79d4`) made `baseline_sS`'s rolling `on_order_now` strictly causal and credited post-day-7 POs consistently. Full audit: [reports/v3_leakage_audit.md](reports/v3_leakage_audit.md). Earlier `v1`, `v2`, and old `v3` outputs are **superseded**.

---

## 6. Phase 1: Intraday Replan (Read-Only Proposals · Model Unchanged)

Accessible via **Today → Intraday Replan** (lazy-loaded so the default `Today` screen stays fast).

- **Isolated runtime DB:** `data/simulated/intraday_replan_v1.sqlite` (explicitly gitignored and checked by `tests/test_repo_hygiene.py`). Demo hourly orders (`busy_day` / `slow_day`) stay strictly inside `demo_hourly_orders` (`is_demo = 1`) and never touch `customer_orders` or `real_daily_sales`.
- **Service hours & curve:** Opening hours configured in `src/intraday/config.py` (`10:00–22:00`, local timezone `KITCHENIQ_TIMEZONE`). Uses a learned hourly curve once an outlet has `>= 14` prior completed real QR days; otherwise uses the labelled **assumed curve**. Orders outside service hours are tracked separately without error.
- **Outlet-total cumulative outlier rule:** Compares **cumulative actual vs cumulative expected** over **completed hours only** (never partial hours, and zero-order days stay at `1.0x` on the morning plan). Cumulative bands combine **daily P10–P90 uncertainty + hourly overdispersed Poisson count noise (`φ = 1.5`)**. Proposed product requirement: **daily false-alarm rate ≤ 5.0 alarms / 100 normal days**. Single parameter change calibrated on Seed A (`101`) and committed separately (`8da391e`) before running held-out Seed B (`202`): **`consecutive_hours_required: 2 → 6`** (previous `bf13070` value: `2`). Per-dish numbers are used only for the prep list, with extra shrinkage toward the outlet multiplier.
- **Bounded nowcast (model untouched):** `clip((elapsed_share * raw_ratio + 0.30 * 1.0) / (elapsed_share + 0.30), 0.60, 1.60)` applied to remaining hours only. Morning vs revised plan shows remaining prep, estimated ingredient run-out hours, and proposed urgent PO / expiry-offer / emergency-transfer suggestions (all require manager approval on existing screens).
- **Simulated detector behaviour (old `seed=42` preserved + Seed A/B comparison, `reports/intraday/detector_eval.json` & `detector_eval_v2.json`):**
  - *Previous rule (`consecutive=2`, `seed=42`, kept in `detector_eval.json`):* **`19.3` alarms / 100 normal days** (`100↑ / 93↓`), `busy_day` (+45%) `100.0%` (`2.33h` mean delay), `slow_day` (−40%) `100.0%` (`2.28h` mean delay).
  - *Held-out Seed B (`202`, `1,000` normal / `250` per multiplier):*
    - Old rule (`consecutive=2`): **`18.5 / 100` FPR** · Normal `@16:00` rest-of-day MAE `47.95` (`10.87%`) → `39.63` (`8.98%`); flagged-by-16:00 (`n=180`): `79.18` (`17.85%`) → `32.95` (`7.43%`).
    - New rule (`consecutive=6`, committed at `8da391e` before Seed B ran): **`5.3 / 100` FPR** (`5.0 / 100` on Seed A; tradeoff: longer detection delay `~6.4h`) · Normal `@16:00` rest-of-day MAE `47.95` (`10.87%`) → `46.15` (`10.46%`); flagged-by-16:00 (`n=20`): `119.75` (`27.13%`) → `29.59` (`6.70%`).
    - New rule `busy_day` (`1.45×`): `100.0%` detected, `6.44h` mean delay (`6.0h` median), `@16:00` MAE `195.01` (`30.81%`) → `103.14` (`16.29%`).
    - New rule `slow_day` (`0.60×`): `100.0%` detected, `6.38h` mean delay (`6.0h` median), `@16:00` MAE `177.68` (`68.27%`) → `92.77` (`35.64%`).
  - *Caveat on simulated correction gains:* In the simulation, one day-level demand persists across all hours, so even flagged "normal" days stayed unusually high/low for the rest of the day. Real cafés experience temporary rushes that do **not** persist, so real-world false-alarm days can be hurt by correcting too aggressively.
- **Re-run detector evaluation:** `.\venv\Scripts\python.exe -m src.intraday.evaluate_detector` (old `seed=42`), `.\venv\Scripts\python.exe -m src.intraday.evaluate_extended seed_b` (Seed B comparison), or `.\venv\Scripts\python.exe -m src.intraday.preregister_eval` (Seeds A/B/C pre-registered comparison).
- **Pre-registered rule comparison (`7c57700` committed BEFORE running, `reports/intraday/preregistered_comparison.json`):**
  - Alert budget: **`≤ 7.0` false alarms / 100 normal days** (`≈ 0.49` alerts/week per outlet, `~2.5/week` across 5 outlets).
  - Objective (selected strictly on Seed A = `101`, no tuning after seeing B = `202` or C = `303`): mean persistent-anomaly (`0.7, 0.8, 1.2, 1.3`) rest-of-day WAPE gain (pp) **minus** mean transient 3-hour shock (`10:00–13:00` rush `1.50×` / rain `0.55×`, then back to `1.00×`) rest-of-day WAPE loss (pp).
  - **Chosen rule (winner on A, confirmed #1 on B and C):** **`a_current_consec6_or`** (`band OR 25%, consecutive=6`):
    - Normal alerts / 100 days: `5.0` (A), `5.3` (B), `4.2` (C) — only rule inside budget on all 3 seeds (`0.29–0.37` alerts/week per outlet).
    - Composite objective (`PersWAPE+ − TransLoss`): **`+2.60`** (A), **`+2.58`** (B), **`+2.37`** (C) — beats `(c) two_tier_2_4` (`+1.31 / +1.49 / +1.84`), `(b1) and_consec2` (`+0.39 / +0.52 / +0.44`), and `(b2) and_consec3` (`−0.41 / −0.12 / −0.01`).
    - Transient shock hurt rate (`correction_hurt_pct_of_all_days`, rush / rain): **`22.4% / 12.8%`** (A), **`22.4% / 13.6%`** (B), **`25.6% / 14.4%`** (C) — vs **`52%–81%`** for the faster rules (`b1`, `b2`, `c`).
    - **Tradeoff / limit:** Alerts arrive late — median clock **`16:00–17:00`**, mean **`17:14–17:36`** (after 6+ completed hours of `10:00–22:00`), leaving only `~5–6` service hours to act, and moderate shifts (`0.8×` / `1.2×`) detect only `~11%–13%` of the time.
- **Honesty & limitations:** **Nowcast accuracy cannot be validated until real hourly data exists; the demo only shows behaviour. The detector's noise model is the simulation's own, so false-alarm and delay figures are best-case. No real QR orders have been tested.** Staffing and kitchen capacity are not modelled. Never claims a cause for demand changes.
- **Screenshots:**
  - Desktop Busy Day: [26_intraday_replan_busy_desktop.png](docs/screenshots/26_intraday_replan_busy_desktop.png)
  - Desktop Slow Day: [27_intraday_replan_slow_desktop.png](docs/screenshots/27_intraday_replan_slow_desktop.png)
  - Mobile Busy Day: [28_intraday_replan_mobile.png](docs/screenshots/28_intraday_replan_mobile.png)

### 6b. Phase 1b: Scenario-Based Noon View (Pre-Registered · Hard Detector Unchanged)

- **Frozen config committed ALONE before evaluation:** `src/intraday/noon_preregister_config.py` committed at **`5e1db46`** (`2026-12-28T17:50:34+05:30`); evaluation written to `reports/intraday/phase1b_noon_eval.json` at **`2026-12-28T17:52:14+05:30`**. The frozen 6-hour hard detector (`a_current_consec6_or`, `consecutive_hours_required = 6`) and all earlier Phase 1 JSON reports are unchanged.
- **Data sources (strictly separated, never mixed):**
  - *Synthetic simulation:* Seeds A (`101`), B (`202`), C (`303`), `1,000` normal days + `250` per shock (`0.6, 0.7, 1.3, 1.45` persistent; 3h morning `10:00–13:00` `1.50×` rush / `0.55×` rain transient), `3` shock mixes (`80/20`, `50/50`, `20/80`), `3` simulated opening stock levels (`1.05×`, `1.15×`, `1.30×` × mean outlet-day P50 `893.8`).
  - *Real QR orders:* **`N/A — 0 real served/billed QR orders`** in `customer_orders_v1.sqlite`.
- **Pre-registered decision rule (Seed A, `14:00` checkpoint):** Beat the morning plan only if rest-of-day WAPE is lower by **≥ `1.0` pp** on **normal days AND every shock mix (`80/20`, `50/50`, `20/80`)**, with a **95% paired bootstrap CI over days (`2,000` resamples) excluding zero**.
  - **Outcome on Seed A (`101`): `0/16` candidates qualified → default stays `"two_scenarios_equal"` (equal prominence).**
  - Every soft-start candidate (`2h`, `3h`, `4h`) **beat** the morning plan on normal days (`+2.36` to `+4.62` pp), `80/20` (`+6.86` to `+16.72` pp), and `50/50` (`+2.95` to `+4.50` pp), **but LOST on `20/80` (mostly transient morning rush/rain: `−0.98` to `−7.79` pp)** because extrapolating a temporary 3-hour rush/rain hurts rest-of-day error (`92.2%–93.8%` of transient days hurt for `start_4h_k030` across Seeds A/B/C). All four `hard_alert_only` candidates scored **`+0.00` pp** at `14:00` because the 6h hard alert cannot fire before `16:00`.
- **Equal-prominence noon UI (`Today → Intraday Replan`):** Whenever `>= 2` completed hours have orders logged, both **`Back to Normal`** (morning forecast) and **`Pace Continues`** (**`ASSUMPTION — NOT a forecast`**, `k = 0.30`) are shown side by side with remaining units, 80% bands, top dish prep, and projected ingredient run-out times. Neither changes stock or orders automatically.
  - **Low-regret steps** (*check physical stock*, *prepare draft order — no send*) are allowed in the soft view.
  - **Costly actions** (*expiry offers*, *emergency transfers*, *urgent purchases*) remain **hidden** until the 6-hour hard alert fires, unless a manager explicitly clicks **"Show costly options — manager choice"**.
  - **Same-day feasibility:** Where supplier lead time prevents arriving today, the UI displays: *"Cannot arrive today; same-day supply (local market, same-day delivery) is not modelled, so the realistic same-day actions are prep changes, offers, and transfers."*
- **Key stock-level trade-off (simulated assumption, rolling day-long view, `start_4h_k030` across Seeds A/B/C):**
  - `1.05×` (`938.5`): FW ever `10.11–11.40` / `@14:00` `4.83–6.78` per 100 no-run-out normal days · Precision `92.1%–92.6%`, Recall `100.0%` (`0.0%` never named, `0.3%–0.4%` named after run-out) · vs hard alert: **`a=532–547` (median `2.0h` earlier), `b=521–556` scenario-only, `c=0`, `d=0`**.
  - `1.15×` (`1027.9`): FW ever `2.66–4.38` / `@14:00` `0.69–1.61` per 100 · Precision `76.3%–77.1%`, Recall `100.0%` (`0.0%` never named, `0.4%–0.6%` after) · vs hard alert: **`a=489–512` (median `2.0h` earlier), `b=172–176`, `c=0`, `d=0`**.
  - `1.30×` (`1161.9`): FW ever `0.10–0.30` / `@14:00` `0.00–0.10` per 100 · Precision `89.2%–91.2%`, Recall `100.0%` (`0.0%` never named, `1.8%–3.0%` after) · vs hard alert: **`a=367–390` (median `2.0h` earlier), `b=4–6`, `c=0`, `d=0`**.
  - **Key comparison findings:** Across all 3 seeds and all 3 stock levels in `phase1b_noon_eval.json`, **the hard alert never fired on a shortage day that the scenario view missed (`c = 0`)**. At `1.05×` stock, **about half of true run-out days never triggered the hard alert (`b` vs `a`: Seed A `521` vs `547`, Seed B `544` vs `543`, Seed C `556` vs `532`)**.
  - **Important caveats on these figures:** The **"hours earlier than the hard alert"** figure (`median 2.0h` for `start_4h_k030`) is mostly the **structural gap between the `14:00` checkpoint and the earliest possible 6-hour hard alert (`16:00`)**. Likewise, **normal-day WAPE gains and the `100%` recall** come partly from the simulator assuming that day-level forecast error persists across all hours of the day.
- **Pre-registered `12:00` and `13:00` checkpoint extension (`21164aa` committed at `2026-12-28T18:11:39+05:30`, eval `2026-12-28T18:12:23+05:30`, `reports/intraday/phase1b_noon_checkpoints.json`):**
  - Evaluated strictly at the single snapshot (`12:00` = `2` completed hours `10:00–11:59`; `13:00` = `3` completed hours `10:00–12:59`) so **every display time from `>= 2` completed hours onward now has measured figures** (without touching `noon_preregister_config.py` or `phase1b_noon_eval.json`).
  - **`12:00` snapshot (`k=0.30`, Seeds A/B/C):** Norm `+1.86` to `+2.04` pp · Pers `+8.82` to `+9.09` pp · Tran **`+0.21` to `+0.69` pp** (`44.2%–45.6%` hurt — *looks favourable only because the simulated 3h shock `10:00–12:59` is still active during `12:00–13:00`!*) · `80/20 +7.11..+7.42`, `50/50 +4.53..+4.90`, `20/80 +1.94..+2.38` pp. However, **snapshot shortage recall drops sharply with stock:** `1.05×` `R=76.0–76.7%` (`FW=3.70–5.31/100`, `c=19–34`), `1.15×` `R=27.3–31.0%` (`FW=0.12–0.34/100`, `c=297–331`), `1.30×` `R=0.0–0.3%` (`c=366–390`).
  - **`13:00` snapshot (`k=0.30`, Seeds A/B/C):** Norm `+3.03` to `+3.34` pp · Pers `+15.02` to `+15.26` pp · Tran **`−16.17` to `−16.64` pp** (**`97.8%–98.0%` hurt!** — right as the 3h morning shock ends) · `80/20 +8.76..+8.98`, **`50/50 −0.45..−0.71`**, **`20/80 −9.86..−10.24`** pp. Snapshot shortage recall: `1.05×` `R=87.7–89.4%` (`FW=5.28–6.56/100`, `c=0–1`), `1.15×` `R=68.1–70.3%` (`FW=0.35–1.04/100`, `c=71–88`), `1.30×` `R=12.4–16.4%` (`c=306–341`).
  - Default display therefore **stays `"two_scenarios_equal"`** across all times `>= 2` completed hours.
- **Warm latency (`GET /api/intraday/replan`, `n=120` warm calls each, mtime + write-version cached):**
  - `source=real`: **`54.08 → 7.67 ms` p50 (`−85.8%`)** | **`60.95 → 11.29 ms` p95 (`−81.5%`)**
  - `source=demo`: **`54.73 → 8.06 ms` p50 (`−85.3%`)** | **`63.23 → 11.61 ms` p95 (`−81.6%`)**
- **Limitations:** Detection and correction are limited within one day. Opening stock levels (`1.05× / 1.15× / 1.30×`) are simulated assumptions. Noise model is the simulation's own, so false-alarm and lead-time figures are best-case. No cause is claimed. **No real QR orders have been tested.**
- **Re-run:** `.\venv\Scripts\python.exe -m src.intraday.noon_eval` and `.\venv\Scripts\python.exe -m src.intraday.noon_checkpoints_eval`
- **Screenshots:**
  - Desktop Noon View (`1280×800`, updated KPI label): [33_phase1b_noon_scenarios_desktop.png](docs/screenshots/33_phase1b_noon_scenarios_desktop.png)
  - Mobile Noon View (`390×844`): [34_phase1b_noon_scenarios_mobile.png](docs/screenshots/34_phase1b_noon_scenarios_mobile.png)

---

## 7. Phase 2: Uncertainty-Aware Planning (`2.1`, `2.2`, `2.5` · `baseline_sS` Unchanged)

- **Frozen config committed BEFORE evaluation:** `src/uncertainty/config.py` committed alone at **`1b8db3c`** (`2026-12-28 13:58:32 +0530`); evaluation written to `reports/uncertainty/phase2_eval.json` at **`2026-12-28 14:04:17 +0530`** (committed `c05efa6`; zero tuning after seeing holdout origins 26–50). **Reproducibility verified byte-identical:** committed and regenerated SHA-256 = `7F092C54E93672201447D3229BA2763A8374CC9EAB9D9F8E7EC2146DF2D60C0B`.
- **Data sources (strictly separated, never mixed):**
  - *Synthetic out-of-sample evaluation:* `data/extended/synthetic/backtest_2026_daily.csv` — `50` weekly origins (`2026-01-04..2026-12-13`, `43,750` rows), completely outside the `2024–2025` training/calibration window (NOT Dec 2025 draws).
  - *Real QR orders:* **`N/A — 0 real orders`** in `customer_orders_v1.sqlite`.
- **2.1 Confidence labels** (visible with hover rule on **Today**, **Orders**, and **Stock**):
  - Calibrated on **origins 1–25** (`2026-01-04..2026-06-21`, `21,875` rows) via tertiles of `0.5 * (rel_width / 0.682085) + 0.5 * (recent_28d_wape / 24.462456)` (`high <= 0.905879`, `low >= 1.130726`). **`drift_fallback` is excluded** from the evaluated label (cannot be reproduced per 2026 origin) and shown only as an **unevaluated live-only overlay**.
  - Wording: *"Reflects the forecast range width and recent error — not a guarantee that the forecast is right."*
  - **Held-out origins 26–50 (`21,875` rows):**
    - `high`: `6,910` (`31.59%`) · `mean_actual = 60.28` · **`WAPE = 20.04%`** · `cov = 68.34%` · `MAE = 12.08`
    - `medium`: `7,518` (`34.37%`) · `mean_actual = 32.36` · **`WAPE = 25.34%`** · `cov = 69.73%` · `MAE = 8.20`
    - `low`: `7,447` (`34.04%`) · `mean_actual = 16.72` · **`WAPE = 34.08%`** · `cov = 67.25%` · `MAE = 5.70`
    - `WAPE` separates cleanly **inside every horizon day `h1..h7`** (e.g. `h1: 18.43% < 24.27% < 31.01%`, `h7: 19.71% < 25.80% < 35.26%`), proving labels are not just a horizon proxy; **MAE runs reversed purely because of volume mix** (`60.28` vs `16.72` avg plates).
    - **Volume-confound check (`reports/uncertainty/phase2_followup.json`):** Inside all 3 dish-volume tertiles (`low ≤ 23.42`, `mid`, `high ≥ 38.86` avg P50), `WAPE%` still separates monotonically (`low_volume`: `23.85% < 26.40% < 40.21%`; `mid_volume`: `21.70% < 25.42% < 29.46%`; `high_volume`: `19.55% < 24.38% < 28.04%`), though `coverage` stays ~`63%–72%` everywhere.
    - **Poisson count-noise floor (`100 * sum(sqrt(2/pi) * sqrt(P50)) / sum(P50)`):** Excess WAPE above count noise alone still separates monotonically inside every volume band (`low`: `+9.37pp < +10.40pp < +17.98pp`; `mid`: `+9.09pp < +10.64pp < +11.82pp`; `high`: `+9.80pp < +11.73pp < +12.35pp`).
- **2.2 & 2.5 Critical-ratio (newsvendor) prep (clipped strictly to `[P10, P90]` — zero extrapolation):**
  - **Assumptions:** single-period prep; unmet demand counted as lost margin only; default salvage = `0`; prices & recipe costs are synthetic assumptions. Shelf-life cap formula: `L_m * P50` (`L_m = min ingredient shelf_life_days`; never bound on single-day prep since `L_m >= 2`). Current app prep rule is `P50`.
  - **Why the gain is large vs `P50` and small vs `P80`:** With the current synthetic margins, all **`25/25` dishes have `raw_cr >= 0.50`** (`0` below `0.50`, `22` in `0.50–0.90`, `3` above `0.90` clipped: `Tandoori Roti` `0.9133`, `Jeera Rice` `0.9249`, `Veg Manchurian` `0.9358`; `min = 0.7172`, `median = 0.8038`, `max = 0.9358`). The gain comes mainly from preparing at a higher quantile when gross margin is much larger than ingredient cost, and **with current synthetic margins CR is close to `P80` for every dish**.
  - **All 50 synthetic 2026 origins (`waste_cost + lost_margin`, including fixed buffers):** `P50` **`₹42,747,535.70`** (`CR−P50 = −₹16.78M`, worst origin `2026-06-07` `−₹167,154.12`, worst dish `M19 Idli Sambar` `−₹46,476.28`) · `P50+10%` **`₹33,909,597.39`** (`CR−base = −₹7.95M`, worse `0/50`) · `P50+20%` **`₹28,951,745.47`** (`CR−base = −₹2.99M`, worse `0/50`) · `P60` `₹34,581,237.29` · `P70` `₹29,350,476.51` · `P80` **`₹26,748,585.80`** (`CR−P80 = −₹784,121.34`; worst origin `2026-01-25` **`+₹2,923.50`**, worse `1/50`; worst dish `M07 Kadai Paneer` **`+₹41,327.19`**, worse `8/25`) · **`critical_ratio` `₹25,964,464.46`**.
  - **Gross-margin compression sensitivity (`30%`, `50%`, `70%` of current GM, recipe cost fixed):** At `GM=30%` (`6` dishes `< 0.50`, median CR `0.551`), `P80` (`₹17.69M`) and `P50+20%` (`₹16.89M`) both lose to `P50` (`₹16.53M`), while `CR` (`₹15.18M`) beats `P80` by **`−₹2.50M`** and `P50` by **`−₹1.34M`**. At `GM=50%` (`median CR 0.672`): `CR−P80 = −₹0.99M`; at `GM=70%` (`median CR 0.742`): `CR−P80 = −₹0.54M`.
  - **Under-coverage caveat:** `2026 P10–P90` intervals cover **`69.08%`** (`67%–70%` in every label vs `80%` target), so the `P90` end behaves like a lower quantile and still under-preps on upside spikes.
- **Re-run:** `.\venv\Scripts\python.exe -m src.uncertainty.evaluate` and `.\venv\Scripts\python.exe -m src.uncertainty.followup_analysis`
- **Warm request latencies (100 warm calls, `p50 / p95`, mean ± SD):** Today **`38.5 / 48.8 ms`** (`39.6 ± 4.4`); Orders **`131.7 / 160.5 ms`** (`135.0 ± 12.8`); Stock **`25.1 / 35.1 ms`** (`27.0 ± 4.5`); `/api/uncertainty/plan`: **`29.2 / 42.8 ms`** (`32.1 ± 9.3`). *(Any difference vs the earlier 15-call pre-change sample is within normal measurement noise.)*
- **Screenshots:**
  - Today + CR panel (desktop): [29_phase2_today_cr_desktop.png](docs/screenshots/29_phase2_today_cr_desktop.png)
  - Orders confidence strip (desktop): [30_phase2_orders_conf_desktop.png](docs/screenshots/30_phase2_orders_conf_desktop.png)
  - Stock confidence strip (desktop): [31_phase2_stock_conf_desktop.png](docs/screenshots/31_phase2_stock_conf_desktop.png)
  - Today + CR panel (mobile): [32_phase2_today_cr_mobile.png](docs/screenshots/32_phase2_today_cr_mobile.png)
- **Optional (not built):** `2.3` Staged decisions (~3–4h); `2.4` Low-confidence review flag form (~2–3h).

---

## 8. Phase 3: Emergency Nearest Outlet (`Transfers → Emergency`)

- **Whole-day ETAs (honest, zero invented coordinates):** `route_travel_times` starts empty (`NULL`). Until an owner enters real `travel_minutes` per route (`PUT /api/transfers/travel-times`), ETAs show **`"same day"`** (`lead_time_days = 0`), **`"next day"`** (`1`), or **`"in N days"`** with the note `"travel_minutes not set — showing whole-day lead time from transfer_costs.csv (no hour ETA invented)"`.
- **Donor ranking (`src/transfers/emergency.py`, `GET /api/transfers/emergency/rank`):** Ranks eligible donors by `travel_minutes` (when set) → `lead_time_days` → `transport_cost_inr` → available batch stock, respecting cold-chain rules, expiry buffer, minimum donor cover, and max surplus share. Cleanly handles `"Nobody can donate"`.
- **Real-shortage margin-saved worth-it gate (synthetic assumption):** Computes `real_shortage = max(0, gross_shortage − open_po_on_order − inbound_transfer)` and `covered = min(requested_qty, real_shortage)` so requested quantities above the real shortage and shortages already covered by a normal order are never double-counted. Shows the full arithmetic and labels it **`synthetic assumption`**.
- **Role- & outlet-scoped override (never hardcoded to `OUT01`):** Overriding a failed worth-it gate requires a written reason and is allowed strictly for **`owner`** or the **receiving outlet's `manager`** (`403` for donor manager, other-outlet manager, `staff`, and `network_manager`; `401` anonymous). Overrides persist in `emergency_worth_it_overrides` and `transfer_audit_log`, and their total count (**`emergency_worth_it_overrides_count`**) appears on the **Town Dashboard**.
- **Urgent timeout escalation (default `30` min, configurable):** Overdue `requested` urgent transfers escalate to the next ranked donor and notify the owner (`emergency_escalations` + audit log), and reassigned previous donors receive **`HTTP 409 Conflict`** on approve/dispatch so only one donor can ship. Request cards show a live **response countdown** and escalation history.
  - **Side-effect-free `GET /api/transfers`:** Reading transfers **never writes or escalates** (even for `network_manager`); it only reports `is_overdue` and `seconds_remaining`. What `"notify owner"` does: sets **`notified_owner=1` in `emergency_escalations`** and writes an audit row in `transfer_audit_log` (in-app DB queue/history only — **no email, SMS, or push**).
  - **App-running, restart & two-instance behavior:** Automatic escalation runs in a **single background daemon worker** inside the FastAPI app (`KITCHENIQ_ESCALATION_TICK_SECONDS`, default `60`; `0` disables), or on explicit `POST /api/transfers/emergency/escalate`. On restart, startup executes one immediate tick. With **two instances** sharing the SQLite DB, `BEGIN IMMEDIATE` serializes writes and advances `response_deadline_utc` inside the same transaction, so one timeout creates **exactly one escalation**.
  - **Policy limits stay hard-enforced:** Donor safety stock (`min_donor_cover_days`), `expiry_buffer_days`, `cold_chain_allowed`, and `max_transfer_share_of_surplus` **cannot be overridden** even in an emergency; **only the worth-it gate** may be overridden (`owner` or receiving `manager` with reason).
  - **Intraday legacy GET vs explicit POST:** `GET /api/intraday/replan` now accepts `?log_if_outlier=false` for side-effect-free reads; **`POST /api/intraday/replan/log-outlier`** is the explicit logging route (`owner`/`manager` own outlet). Default `log_if_outlier=true` remains strictly as documented legacy so `tests/test_intraday_replan.py:291-300` stays unchanged.
- **Intraday Replan link:** Shortages where supplier lead time exceeds today's remaining hours attach an `emergency_request_action` pointing straight to **Transfers → Emergency**.
- **No auto-execution:** Still requires donor approval + receiver confirmation + full audit log. All existing transfer tests (`tests/test_transfers.py`) stay unchanged and pass.
- **Screenshots:**
  - Town Dashboard override strip (desktop): [36_phase3_town_overrides_desktop.png](docs/screenshots/36_phase3_town_overrides_desktop.png)
  - Urgent request & countdown (desktop): [37_phase3_urgent_countdown_desktop.png](docs/screenshots/37_phase3_urgent_countdown_desktop.png)
  - Ranked donors & override box (desktop): [38_phase3_emergency_ranked_desktop.png](docs/screenshots/38_phase3_emergency_ranked_desktop.png)
  - Ranked donors & override box (mobile): [39_phase3_emergency_ranked_mobile.png](docs/screenshots/39_phase3_emergency_ranked_mobile.png)

---

## 9. Phase 5: Promotions Calendar & Automatic Marketing Poster (`Menu → Posters / Promotion Calendar`)

- **Isolated runtime DB:** `data/simulated/promotions_v1.sqlite` (explicitly gitignored and checked by `tests/test_repo_hygiene.py`).
- **Promotion calendar (`src/promotions/store.py`):** Owner and own-outlet manager can add, approve, cancel, and delete planned campaigns, festivals, and promotions with full audit logging (`staff` & `network_manager` read-only `403`, `anon` `401`). Exports cleanly as forecast-compatible CSV (`export_calendar_csv`). Real uplift compares served/billed `real_daily_sales` on promo vs non-promo days; until real promo orders exist it honestly states `"No real promo orders yet — +30% uplift is an assumption."`
- **Automatic marketing poster generator (`src/promotions/poster.py`):**
  - **Strict eligibility gate:** ONLY **`approved`**, **unexpired**, **in-stock** offers (`build_cafe_menu()["active_offers"]`) can generate or approve a poster; unapproved, rejected, expired, or out-of-stock offers return **`HTTP 409`**.
  - **Server-sourced facts only:** Dish name, crossed-out regular price, discounted price, discount `%`, valid-until date, outlet label, and table/walk-in QR SVG (`segno==1.6.6`) come strictly from the server (`extra="forbid"` rejects browser price tampering with `HTTP 422`).
  - **Guarded AI tagline (no image-gen model for text or prices):** Default `mock_offline` writes clean taglines; optional `.env` Gemini/OpenAI writes only a short tagline (`<= 80` chars, **zero numbers**, **zero banned words**: `expiry`, `expired`, `old stock`, `leftover`, `waste`, `margin`, `cost`, `recipe`, `ingredient`, `profit`, `cogs`). Same validator runs on manager edits (`HTTP 400` on violation).
  - **3 pure-SVG templates:** **`Cafe Warm`** (cream tabletop tent), **`Bold Special`** (dark chalkboard), and **`Fresh Mint`** (vertical story card). Export as **SVG**, **Print / Save as PDF**, and **PNG** (client-side `<canvas>` render, zero extra dependencies).
  - **RBAC:** `owner` and own-outlet `manager` create, edit, regenerate taglines, and approve; **`staff`** can view/download/print **already-approved** posters only (`403` on drafts or edits); `network_manager` is read-only. Nothing is published automatically.
- **Screenshots:**
  - `Cafe Warm` (desktop): [40_phase5_poster_cafe_warm_desktop.png](docs/screenshots/40_phase5_poster_cafe_warm_desktop.png)
  - `Bold Special` (desktop): [41_phase5_poster_bold_special_desktop.png](docs/screenshots/41_phase5_poster_bold_special_desktop.png)
  - `Fresh Mint` (desktop): [42_phase5_poster_fresh_mint_desktop.png](docs/screenshots/42_phase5_poster_fresh_mint_desktop.png)
  - Promotion Calendar (desktop): [43_phase5_promo_calendar_desktop.png](docs/screenshots/43_phase5_promo_calendar_desktop.png)
  - Poster Studio (mobile): [44_phase5_poster_mobile.png](docs/screenshots/44_phase5_poster_mobile.png)

---

## 10. Phase 4: Monthly Retraining & Challengers (`src/lifecycle/monthly_retrain.py`)

> **Honest caveat & pre-registration disclosure:** Gains on synthetic or stationary data **prove nothing about real drift**. Earlier hyperparameter tuning used all of `2024–2025`. Lifecycle gate thresholds (first run `2026-12-24 11:52:32 +0530`, committed in `9e02d0e` at `11:56:35 +0530`) and Phase 4 config additions (demo run `2026-12-30 10:55:56 +0530`, committed in `322b362` at `11:00:18 +0530`) were committed **~4 minutes after** their first runs — they were **not pre-registered**. The `--demo-synthetic` comparison is **circular** (trains and validates on a synthetic continuation fitted from the same `2024–2025` data).
>
> **Uncommitted local data refreshes:** The 9 locally refreshed `data/examples/*.csv` and `data/extended/synthetic/*` files (extended through `2026-12-28` for `today=2026-12-29`) are **left uncommitted on purpose** so committed-date tests and clean clones stay reproducible.
>
> **Phase 5 uplift note:** Measuring promotion uplift against the assumed **`+30%`** default is **N/A** with **0 real QR promo orders**.

- **Live champion registered (`models/registry/v0_optimized_baseline`):** Exact byte-copy of `models/optimized/` (never modifies `models/optimized/`), with verified identical `75`-feature schema (`train_end = 2025-09-30`, `val_end = 2025-11-30`, `data_max_date_seen = 2025-12-31`). `src/forecasting/live_engine.py` now loads the **`ACTIVE` registry version** first (`models/registry/active.json`), falling back to `models/optimized/` only when `active.json` is absent.
- **Strict pre-training checks (skips & logs exact reason if any fail):**
  1. Runs on **day 1 of a month** only unless `--force` is passed.
  2. Complete days only (`date < as_of_date`), every row labelled by `data_source` (`raw_2024_2025`, `uploaded_sales`, `real_qr_orders`, or explicit `--demo-synthetic` `synthetic_continuation_v1`).
  3. **Fair gate:** Validation window MUST be strictly **after** the champion's seen-data cutoff (`2025-12-31`). With no newer complete real days, the run **skips** cleanly with: **`"no new complete real days since the champion's training end"`**.
  4. Contiguous date check (rejects gaps breaking `lag_1` / `lag_7` / `lag_14` / `lag_28`).
  5. Reads past `intraday_anomaly_logs` (completed days only) without mutating any DB.
- **Challengers compared on the exact same held-out window (`--demo-synthetic`, `as_of=2026-12-01`, `val=2026-11-01..2026-11-30` — *demonstration only, not evidence*):**
  | Model | WAPE (%) | MAE | Bias (plates) | P10–P90 Coverage (%) | Mean Width | Gate Outcome |
  | :--- | ---: | ---: | ---: | ---: | ---: | :--- |
  | Champion `v0_optimized_baseline` | `26.24%` | `9.440` | `-3.824` | `59.95%` | `19.02` | — |
  | **`lgbm_full`** | **`20.09%`** | **`7.226`** | `-0.325` | **`84.27%`** | `24.60` | **Winner · Proposed** (`+6.15 pp`) |
  | `lgbm_warm_start` *(from pre-val champion)* | `20.17%` | `7.255` | `-0.191` | `84.80%` | `25.28` | Runner-up (`+6.07 pp`) |
  | `xgboost_full` *(`xgboost==3.5.0`, optional import)* | `21.51%` | `7.739` | `-1.311` | `87.97%` | `29.45` | Lost WAPE & outside `75–85%` band |
  - *Circularity caveat:* The `--demo-synthetic` comparison trains and validates on a synthetic continuation (`synthetic_continuation_v1`) produced by an approximation fitted from the same `2024–2025` data, so a challenger winning there is expected and is **not** evidence of real improvement.
- **After a promotion (what changes automatically vs stays frozen):**
  - *Updates automatically:* `live_engine.py` loads the new `ACTIVE` registry model (`active.json`), which changes live forecasts (`live_forecast_today.csv`), dish prep lists, shortages, and Today/Orders/Stock forecast numbers (and `live_forecast_metadata.json` records `model_version`).
  - *Remains calibrated on `v0_optimized_baseline` until re-evaluated:* Phase 2 confidence cutoffs (`src/uncertainty/config.py`), Phase 2 critical-ratio evaluation (`reports/uncertainty/phase2_eval.json`), Model Accuracy (`backtest_2026_metrics.json`), drift status (`reports/ml_lifecycle/drift_status.json`), and Phase 1/1b intraday band evaluations (`reports/intraday/*.json`). **Model Accuracy** and the **confidence hover tooltip** explicitly display: `"Calibrated on model v0_optimized_baseline; recheck after a model change."`
- **Proposal-only by default (`AUTO_PROMOTE_ENABLED = False`):** Monthly runs only **train, score, log, and propose**. Promotion requires an explicit **owner click** (`POST /api/lifecycle/promote` with `confirm=true`) or setting `KITCHENIQ_AUTO_PROMOTE=1`. `GET /api/lifecycle/status` is strictly read-only.
- **Backup-first hygiene & 1-command rollback:** Generated `models/registry/monthly_*/`, `monthly_retrain_log.json`, and `*.bak.*` backups are gitignored and checked by `tests/test_repo_hygiene.py`. Every pointer or log write creates a timestamped `.bak.<ts>` copy first. `.gitattributes` marks `models/**/*.txt -text` / `models/**/*.pkl binary`, and `registry.py` normalizes CRLF on load so Windows clones never corrupt LightGBM models.
  ```powershell
  # Manual run (real data check only — skips if no new real days)
  .\venv\Scripts\python.exe -m src.lifecycle.monthly_retrain

  # Explicit demo run (stamped "demonstration only, not evidence")
  .\venv\Scripts\python.exe -m src.lifecycle.monthly_retrain --force --demo-synthetic

  # One-command rollback to previous champion
  .\venv\Scripts\python.exe -m src.lifecycle.registry rollback
  ```
- **Windows Task Scheduler (monthly on day 1 at 06:00 AM):**
  ```powershell
  schtasks /create /tn "KitchenIQ_Monthly_Retrain" /sc MONTHLY /d 1 /st 06:00 /tr "powershell.exe -NoProfile -ExecutionPolicy Bypass -Command \"Set-Location 'C:\path\to\KitchenIQ'; .\venv\Scripts\python.exe -m src.lifecycle.monthly_retrain\""
  ```
- **Screenshots (Town Dashboard Lifecycle Card):**
  - Desktop card: [45_phase4_town_lifecycle_desktop.png](docs/screenshots/45_phase4_town_lifecycle_desktop.png)
  - Owner `Run now` confirmation modal: [46_phase4_retrain_modal_desktop.png](docs/screenshots/46_phase4_retrain_modal_desktop.png)
  - Mobile card: [47_phase4_town_lifecycle_mobile.png](docs/screenshots/47_phase4_town_lifecycle_mobile.png)

---

## 11. Phase 6.1: Performance (`reports/perf/phase61_targets.json`, `phase61_results.json`)

- **Frozen targets commit:** `5a87bff` (`2026-12-30 12:42:46 +0530`, committed **alone** before any optimization). Targets were not changed after seeing results; missed targets are marked **FAIL**.
- **Profile-driven fixes (zero new dependencies; all caches return copies):**
  - Replaced nested pandas `.loc` / `itertuples` loops inside `compute_expiry_offers` with plain Python dicts/lists and passed `batches_df` directly (removed temp CSV disk round-trip in `shortage_risk.py`).
  - Cached `has_stock_data(oid)` once per outlet in `transfers/suggestions.py` (`483` SQLite connections → `5`).
  - Replaced `128` `sort_values()` calls inside `shortage_risk.py` with a single dict minimum.
  - Added `src/perf_cache.py` (`read_csv_cached`, keyed by `(path, mtime_ns, size)`, always returns `df.copy()`), cached `load_combined_sales_history` (returns copies), cached the active LightGBM `p50` model in `explain_today.py` (reads `models/registry/active.json` first and reloads on change), and string-filtered dates before `pd.to_datetime` in `_build_history_demand_dict`.
  - Cached `segno` QR SVG strings (`src/orders/qr.py`), reused already-fetched policy rows in `/api/recommendations`, added built-in `GZipMiddleware(minimum_size=1024)` (`src/api/main.py`).
  - **SQLite WAL A/B test (kept `DELETE` mode):** On `ledger_v1.sqlite` (`213 KB`, Windows per-request connect), `DELETE` (`read p95=1.52 ms`, `write p95=1.80 ms`) beat `WAL` (`read p95=2.28 ms`, `write p95=2.07 ms`), so WAL was **not enabled** (`.gitignore` already ignores `*.sqlite-wal`/`*.sqlite-shm`).
  - **Frontend polling & bundle:** Kept staff notifications (`4s`) and staff live orders (`5s`) unchanged even in hidden tabs; only customer order status (`MenuPage.tsx`) pauses when hidden and refreshes on return. Bundle (code split skipped): `index-CdP1GHIR.js` = `1,011.18 kB` raw / `267.00 kB` gzip; `index-CTgNWvUl.css` = `46.90 kB` raw / `8.85 kB` gzip.
- **Measured results (`100` OK calls/route, `0` errors, `5` cold restarts, isolated temp DB copies; `0` regressions on the other 31 routes):**
  - **PASS (7/11 p95 + GZip):** `/api/transfers/suggestions` (`2,892 → 218 ms`, `13.3×`), `/api/cafe/explain` (`898 → 206 ms`, `4.4×`), `/api/customer/menu` (`374 → 66.7 ms`, `5.6×`), `/api/cafe/actions` (`338 → 60.6 ms`, `5.6×`), `/api/cafe/expiry-offers` (`305 → 45.5 ms`, `6.7×`), `/api/cafe/menu` (`296 → 49.9 ms`, `5.9×`), `/api/cafe/qr-tables` (`74.1 → 16.9 ms`, `4.4×`), `/api/intraday/noon-eval` gzip (`222,176 B → 13,316 B`, `16.7×`).
  - **FAIL (4/11 p95 — kept honestly):** `/api/intraday/replan` (`2,863 → 259.3 ms` uncached vs `<= 250 ms`), `/api/town/overview` (`2,510 → 317.5 ms` vs `<= 250 ms`), `/api/recommendations` (`512 → 238.2 ms` vs `<= 100 ms`), `/api/transfers/emergency/rank` (`100.1 → 72.1 ms` vs `<= 60 ms`).
