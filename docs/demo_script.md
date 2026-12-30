# KitchenIQ — 5–7 Minute Live Demo Script (`docs/demo_script.md`)

> **Honest framing:** KitchenIQ is a **synthetic proof-of-concept** (`5` outlets, `25` dishes, `31` ingredients). Historical sales (`data/raw/restaurant_sales.csv`, `2024–2025`, `is_synthetic = True`; original generator missing and license **unknown**), the `2026` continuation, recipes, costs, demo stock counts, and supplier profiles are **synthetic**. Only orders placed through the QR menu enter `real_daily_sales` (`data_source = 'real_qr_orders'`).

---

## 0. What Must Be Seeded & Checked First (Before the Demo)

1. **Create an `owner` account (first run only — no default passwords ship with the repo):**
   ```powershell
   .\venv\Scripts\python.exe -m src.auth.cli create-owner
   ```
2. **Refresh synthetic forecast data to yesterday** (optional — prevents the stale-data banner):
   ```powershell
   .\venv\Scripts\python.exe -m src.forecasting.extend_2026
   .\venv\Scripts\python.exe -m src.forecasting.live_engine
   .\venv\Scripts\python.exe -m src.forecasting.make_demo_stock
   ```
3. **Confirm AI Assistant mode** (defaults to `mock_offline` with zero external calls):
   ```powershell
   .\venv\Scripts\python.exe -c "from src.env_loader import load_local_env; from src.agent.manager_assistant.provider import get_assistant_llm_config; load_local_env(); c=get_assistant_llm_config(); print(c['provider'], c['model'], 'configured=' + str(c['configured']))"
   ```
4. **Start the app (localhost only by default):**
   ```powershell
   .\start-kitchen-iq.ps1
   ```
   *(Backend: `http://127.0.0.1:8000` · Frontend: `http://127.0.0.1:5173`)*
5. **Seed DEMO stock ledger (required on a fresh clone — `has_stock_data` starts `False`):**
   - **Recommended (all 5 outlets for Owner Dashboard + Transfers):** log in as `owner`, open **Town Dashboard**, click **`Seed DEMO Town Stock`** and confirm — OR run CLI:
     ```powershell
     .\venv\Scripts\python.exe -m src.town.seed_town_demo --confirm
     ```
   - **Single outlet (`OUT01` only, 3-day auto sales depletion demo):** open **Stock** → **`Load DEMO Opening Count (3d ago)`**.
   - *Note:* `POST /api/ledger/seed-demo` requires a logged-in `owner`/`manager` session cookie (calling it anonymously returns `HTTP 401`). Both seeders refuse to overwrite real/non-demo stock rows.

---

## 1. Timed 5–7 Minute Flow (Every Step Live-Verified on Isolated Temp DBs)

| Time | Step & Screen | What to Do & Say | Verified Live Result (Temp DB, `2026-12-30`) |
| :--- | :--- | :--- | :--- |
| **0:00 – 1:00** | **1. Forecast (`Today`, `OUT01`)** | Show `today + 7 days` dish forecast (`P10–P90`), **Prep List**, **Confidence / Critical-Ratio** strip (hover rule includes `"Calibrated on model v0_optimized_baseline; recheck after a model change"`), and **stale-data banner** if data wasn't refreshed. Cite honest 2026 synthetic backtest: LightGBM `WAPE 23.68%` vs `29.43%` (`lag_7`), `P10–P90` coverage `69.08%`. | `GET /api/cafe/live?outlet_id=OUT01&mode=synthetic` → `200`, `date=2026-12-29`, `stale=True`, `956.9` P50 plates, `₹188,191.47` (`Synthetic`) |
| **1:00 – 2:00** | **2. Stock (`Stock`, `OUT01`)** | Expand an ingredient to show **FEFO batches** (`Batch ID`, `Qty`, `Expiry`, `OK`/`Use first`/`Expired`; expired stock excluded from usable totals) and the **Worked Reconciliation** (`Opening + Deliveries − Sales × recipe − Waste ± Count adj = Current`). Note `staff` gets `HTTP 403` on stock counts/deliveries via `POST /api/ledger/event`. | `GET /api/ledger?outlet_id=OUT01` → `200`, `has_stock_data=True`, `31` ingredients, `80` events (`Demo/synthetic`) |
| **2:00 – 3:00** | **3. Draft Order (`Orders` / `Today's Actions`)** | Show `baseline_sS` shortage suggestions subtracting stock already on order. Click **`Draft Email`** (or **`AI Draft Email`** for the 4-step tool trace), then **`Approve`**. Emphasize: **human approval required**, **dry-run preview only** until SMTP is set in `.env`, and **`"Supplier replies are not read automatically."`** | `GET /api/cafe/actions` → `Paneer 102.0 kg` (`SUP04`) · `POST /api/emails/draft` → `200` (`EML_PO8_OUT01_ING017_20261230_001`, server-verified `unit_price=₹377.11`) · `POST .../approve` → `200 approved` |
| **3:00 – 4:15** | **4. QR Order (Public `/menu/OUT01/table-5` → `Live Orders`)** | Open `/menu/OUT01/table-5` in a private tab (**no login**; zero cost/margin/expiry/ingredient data). Add 2 plates of an available dish and click **`Place order`**. Watch the notification bell & **`Live Orders`** on the manager tab; advance **`preparing → ready → served`** (marking `served` triggers idempotent FEFO stock deduction and logs into `real_daily_sales`). | `POST /api/customer/orders` → `200 ORD-0001` (`Malai Paneer Tikka × 2`, subtotal `₹700.00`, 5% GST → `₹735.00`) · `preparing → ready → served` → `200` (`Real QR orders`) |
| **4:15 – 5:00** | **5. Bill (`Live Orders` → Generate Bill)** | Generate a sequential GST invoice (`INV-xxxx`) and record simulated local payment (`UPI` / `Cash` / `Card` — no real payment gateway). Double-billing is blocked (`HTTP 409`). Open the printable receipt. | `POST /api/cafe/customer-orders/{id}/bill` (`upi`) → `200 INV-0001`, `payment_status=paid`, `amount_paid_inr=₹735.00` |
| **5:00 – 6:30** | **6. Owner Dashboard (`Town Dashboard`, `owner`)** | Return to **Town Dashboard** to show all 5 KPIs updating with their own `data_source` + `as_of_date` badges — specifically **`Sold so far today`** switching to **`Real QR orders`** while forecasts/stock/waste stay labelled **`Synthetic`** / **`Demo/synthetic`**. Briefly show **Model Health & Drift** (`v0_optimized_baseline`, circularity disclosure on `--demo-synthetic`), **Transfers** (mentioning honest Monte Carlo **`−₹3,816.22`**), and **Menu → Posters** (customer-safe SVG posters, uplift `N/A` with 0 real promo orders). | `GET /api/town/overview?mode=synthetic` → `200`: Expected `₹864,613.10` (`4,346.4` plates, `Synthetic`), Sold so far `₹700.00` (`2` plates / `1` order, `Real QR orders`), Alerts `3/5` (`10` alerts, `Demo/synthetic`), Near-expiry `₹187,023.30`, Waste 7d `₹4,098.00` |

*(Optional 30s closer: show `Ask → Chat` in `mock_offline` mode refusing *"Approve PO and send email"* to reinforce that the AI only suggests.)*

---

## 2. Fallback Screenshots (If Servers Cannot Run)
1. [00_cafe_home_today.png](screenshots/00_cafe_home_today.png) & [35_stale_data_banner_desktop.png](screenshots/35_stale_data_banner_desktop.png)
2. [12_stage8_ledger_depletion_emails.png](screenshots/12_stage8_ledger_depletion_emails.png) & [13_stage8_home_draft_onorder.png](screenshots/13_stage8_home_draft_onorder.png)
3. [16_qr_tables_localhost_guard.png](screenshots/16_qr_tables_localhost_guard.png) & [17_qr_deep_link_table5.png](screenshots/17_qr_deep_link_table5.png) & [18_today_sold_so_far.png](screenshots/18_today_sold_so_far.png)
4. [21_town_dashboard_desktop.png](screenshots/21_town_dashboard_desktop.png) & [45_phase4_town_lifecycle_desktop.png](screenshots/45_phase4_town_lifecycle_desktop.png)
5. [40_phase5_poster_cafe_warm_desktop.png](screenshots/40_phase5_poster_cafe_warm_desktop.png) & [19_manager_assistant_chat.png](screenshots/19_manager_assistant_chat.png)

*(See also the root [DEMO_SCRIPT.md](../DEMO_SCRIPT.md) for the 10 hardest likely Q&As.)*
