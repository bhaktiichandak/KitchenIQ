# KitchenIQ — 5-Minute Demo Script (`DEMO_SCRIPT.md`)

> **Honest framing before you start:** KitchenIQ is a **synthetic proof-of-concept** built for a cafe owner/manager (`5` outlets, `25` dishes, `31` ingredients). All sales (`2024–2025` + `2026` synthetic continuation), recipes, costs, stock balances, and supplier profiles are synthetic. Nothing is ordered, emailed, transferred, or published without explicit human approval. For the live-verified 6-step walkthrough (*forecast → stock → draft order → QR order → bill → owner dashboard*), see [docs/demo_script.md](docs/demo_script.md).

---

## 1. Pre-Demo Checklist (5 Minutes Before Presenting)

1. **Refresh synthetic data to yesterday** (avoids the stale-data banner on `Today`, `Orders`, and `Town Dashboard`):
   ```powershell
   .\venv\Scripts\python.exe -m src.forecasting.extend_2026
   .\venv\Scripts\python.exe -m src.forecasting.live_engine
   .\venv\Scripts\python.exe -m src.forecasting.make_demo_stock
   ```
   *(If you skip this, the app will honestly show an amber banner: `"Stale data: Forecast uses data through <date>; today is <today>. Upload sales or refresh the data."`)*
2. **Confirm offline mock vs live LLM mode** (important for privacy & reliability):
   - Default is **`mock_offline`** (active whenever `KITCHENIQ_LLM_PROVIDER` is unset/`mock_offline`, OR when `KITCHENIQ_LLM_API_KEY` is blank in `.env`).
   - Check in PowerShell without printing secrets:
     ```powershell
     .\venv\Scripts\python.exe -c "from src.env_loader import load_local_env; from src.agent.manager_assistant.provider import get_assistant_llm_config; load_local_env(); c=get_assistant_llm_config(); print(c['provider'], c['model'], 'configured=' + str(c['configured']))"
     ```
   - For a fully offline, zero-quota demo, ensure `KITCHENIQ_LLM_PROVIDER=mock_offline` in `.env` (or leave `KITCHENIQ_LLM_API_KEY` blank). If live Gemini is enabled, tell the audience that the question + retrieved tool outputs (synthetic data) are sent to Google Gemini.
3. **Seed demo stock if using a fresh DB:**
   - Single outlet (`OUT01`): `Stock` → **`Load DEMO Opening Count (3 days ago)`**
   - All 5 outlets (Town Dashboard): `owner` login → **`Seed DEMO Town Stock`** (with confirmation; refuses to overwrite real/non-demo stock rows).
4. **Verify default/weak password guard before LAN mode:**
   - Default launcher (`.\start-kitchen-iq.ps1`) binds to **`localhost` only**.
   - `.\start-kitchen-iq.ps1 -Lan` checks `src.auth.cli check-default-passwords` and refuses LAN mode if weak/default passwords exist. Use a phone hotspot or trusted private network — never public Wi-Fi.
5. **Confirm account roles for the walkthrough:**
   - `owner`: full access across `OUT01–OUT05` (`Town Dashboard`, approvals, seed demo).
   - `manager`: scoped to assigned outlet(s); can record deliveries/corrections and approve own-outlet actions.
   - `staff`: scoped to assigned outlet(s); can view operational screens, record `waste`, and receive **manager-approved** POs (`POST /api/emails/{draft_id}/receive`), but gets **`HTTP 403`** on `opening_count`, `delivery`, and `physical_count_correction` via `POST /api/ledger/event`.
   - `network_manager`: **read-only** across all 5 outlets (`HTTP 403` on every write).

---

## 2. Timed 5-Minute Walkthrough

| Time | Screen | What to Show & Say |
| :--- | :--- | :--- |
| **0:00 – 0:45** | **Town Dashboard** (`owner` / `network_manager`) | Whole-town view across `OUT01–OUT05`: Expected sales today, Sold so far (real QR orders only), Outlets with alerts, Near-expiry stock value, Waste (last 7d). Note every KPI shows its own `data_source` + `as_of_date`, and note the **stale-data banner** if data isn't refreshed. Point to **Model Health & Drift** (active model **`v0_optimized_baseline`**; note the `--demo-synthetic` retrain comparison is **circular**, not drift evidence) and **Outlet Transfers** summary (including `emergency_worth_it_overrides_count`). |
| **0:45 – 1:45** | **Today** (`OUT01`) | Show `today + 7 days` dish forecast (`P10–P90` range). Say the real 2026 synthetic backtest accuracy plainly: **LightGBM `WAPE = 23.68%` vs `29.43%` for same-weekday baseline (`lag_7`)**, and **`P10–P90` coverage is `69.08%`** (intervals under-cover). Point to the **stale-data banner** note (or refreshed date), **Today's Prep List**, **Sold so far today** (pace note stays hidden until ≥1 real QR order exists), and **Confidence / Critical-Ratio** strip (`CR` is close to `P80` under current synthetic margins; hover notes `"Calibrated on model v0_optimized_baseline; recheck after a model change."`). |
| **1:45 – 2:30** | **Stock & Expiry Offers** | Expand an ingredient to show **FEFO batches** (`Batch ID`, `Qty`, `Expiry`, `OK`/`Use first`/`Expired` — expired stock excluded from usable totals). Show **Worked Reconciliation** (`Opening + Deliveries − Sales × recipe − Waste ± Count adj = Current`, `identity diff = 0`). Point out **Expiry Offers**: fixed `15%` discount, assumed `+30%` uplift (`20.6%–21.0%` break-even uplift), clears little surplus (`1.9%–11.0%` in demos → `"Reduce next order or check transfer"`). Note **staff cannot change stock counts** (`403` on `opening_count`/`delivery`/`physical_count_correction`). |
| **2:30 – 3:15** | **Orders & Supplier Email Draft** | Show `baseline_sS` shortage trigger subtracting `on_order_qty`. Click **`AI Draft Email`** (shows 4-step tool trace + numeric grounding guard). Emphasize **human approval required** and **`dry-run` only** until SMTP is set; **`"Supplier replies are not read automatically."`** |
| **3:15 – 4:00** | **Transfers (incl. Emergency)** | Show batch-level transfer workflow (`requested → approved → in_transit → received`), cold-chain badge, and **honest Monte Carlo result**: **net `−₹3,816.22` (`19.5%` of draws positive, waste saved median `₹0.00`)** because fresh `baseline_sS` stock + `2d` expiry buffer block short-life transfers and synthetic transport cost outweighs margin saved. Show the **Emergency** tab: whole-day ETAs (`same day` / `next day` until `travel_minutes` is filled), real-shortage worth-it check, override box (`owner` or receiving `manager` only — safety stock, expiry buffer, cold chain, and max share can **never** be overridden), and read-only `GET /api/transfers` with background escalation ticker (`"notify owner"` writes an in-app DB log only — no email/SMS/push). |
| **4:00 – 4:40** | **Menu / QR / Posters & Ask (Assistant)** | Open `/menu/OUT01/table-5` (no login, zero cost/margin/expiry/ingredient terms) and `Table QR codes` (`localhost` print guard). Optionally show **`Menu → Posters`** (approved, unexpired, in-stock offers only; server prices; HTML-escaped pure-SVG templates; zero expiry wording; uplift vs `+30%` is **`N/A`** with 0 real promo orders). Switch to **`Ask → Chat`**: state clearly whether **`mock_offline`** or **live Gemini** is active. Ask one forecast question and one refusal question (e.g., *"Approve PO and send email"* → read-only refusal). Note **Model Details (`Advanced`)** holds the Dec 2025 `v3_fixed` replay and leakage audit. |
| **4:40 – 5:00** | **Honest Wrap-Up** | Summarize what works (end-to-end grounded workflow, human-in-the-loop audit log, fixed `v1`/`v2` PO leakage in `v3_fixed` with one documented residual caveat in `reports/v3_leakage_audit.md`, strict RBAC + privacy) and what is synthetic / not yet validated (real QR orders, hourly nowcasting, transfer ROI, promo uplift, real supplier SMTP replies). |

---

## 3. Fallback Screenshots (If Servers Fail During Live Demo)

Show these committed screenshots in order from `docs/screenshots/`:
1. `docs/screenshots/21_town_dashboard_desktop.png` (and `36_phase3_town_overrides_desktop.png` for overrides strip)
2. `docs/screenshots/00_cafe_home_today.png` (and `35_stale_data_banner_desktop.png` for stale-data banner)
3. `docs/screenshots/29_phase2_today_cr_desktop.png` & `30_phase2_orders_conf_desktop.png` & `31_phase2_stock_conf_desktop.png`
4. `docs/screenshots/09_expiry_offers_breakeven.png` & `12_stage8_ledger_depletion_emails.png`
5. `docs/screenshots/23_transfers_suggestions.png` & `24_transfers_benefit.png`
6. `docs/screenshots/38_phase3_emergency_ranked_desktop.png` & `37_phase3_urgent_countdown_desktop.png`
7. `docs/screenshots/16_qr_tables_localhost_guard.png` & `17_qr_deep_link_table5.png`
8. `docs/screenshots/40_phase5_poster_cafe_warm_desktop.png` & `43_phase5_promo_calendar_desktop.png`
9. `docs/screenshots/45_phase4_town_lifecycle_desktop.png`
10. `docs/screenshots/19_manager_assistant_chat.png` & `20_manager_assistant_refusal.png`
11. `docs/screenshots/01_overview.png` (`v3_fixed` Dec 2025 replay under Model Details)

---

## 4. The 10 Hardest Likely Questions (Short, Honest Answers)

1. **"Is this real cafe data?"**
   No. All historical sales (`2024–2025`), the `2026` continuation, recipes, supplier profiles, demo stock counts, and costs are **synthetic**. The original creator, external source, and license for `data/raw/restaurant_sales.csv` are **unknown** (no `LICENSE` file in the repo). Real QR order tracking lives in a separate table (`real_daily_sales`), which starts with **zero real orders** on a clean clone.
2. **"How accurate is the forecast?"**
   On `50` weekly origins in the synthetic `2026` continuation (`43,750` rows), LightGBM `P50` scored **`WAPE = 23.68%` (`MAE = 8.40`, `bias = -1.99`)** vs **`29.43%` (`MAE = 10.44`, `bias = -0.01`)** for the simple "same weekday last week" (`lag_7`) baseline. `P10–P90` coverage is **`69.08%`** (Dec 2025 replay: `77.12%`), so intervals under-cover.
3. **"Does stock sharing actually save money and waste?"**
   On our **hand-made** imbalanced demo layouts, transfers saved money only from preventing stock-outs (`₹0` waste saved). When we removed hand-made imbalances in a **200-draw Monte Carlo** (`baseline_sS` start, `seed=42`), average **net benefit was `−₹3,816.22`** (only **`19.5%`** of draws were positive) and **median waste saved was `₹0.00`** because transport cost (`₹11,901.58`) outweighed gross margin saved (`₹8,083.17`) and the `2`-day expiry buffer blocked short-life batches.
4. **"Can the AI approve orders, change stock, or send emails?"**
   No. The assistant is strictly **read-only** (no write paths, verified by AST test). Orders, emails, offers, transfers, overrides, marketing posters, and model promotions require a logged-in human manager/owner, and every write is logged in SQLite.
5. **"What if the AI hallucinates a number?"**
   Every number must come verbatim from current-turn read-only tool outputs; the numeric verifier rejects ungrounded figures (and truncated `MAX_TOKENS`/`LENGTH` replies) and falls back to a deterministic plain template. It also checks signs (`+` vs `−`), so a loss cannot pass as a gain.
6. **"Can a staff member tamper with stock counts or see dish margins?"**
   No. `staff` gets **`HTTP 403`** on `opening_count`, `delivery`, and `physical_count_correction` in `POST /api/ledger/event`, and gets **`HTTP 403`** / access-denied on `get_dish_margins` and `Waste & Margins`. `staff` may record `waste` and mark already **manager-approved** POs received on their own outlet.
7. **"What data leaves the laptop when using the AI assistant?"**
   In default **`mock_offline`** mode, **nothing**. Only when both `KITCHENIQ_LLM_PROVIDER=gemini|openai` and `KITCHENIQ_LLM_API_KEY` are set in gitignored `.env` are the question, outlet ID, retrieved tool outputs, and up to `6` plain-text chat turns sent to that provider. Real cafe data would require owner consent and a provider data-policy review.
8. **"How do we know there is no data leakage in the backtest?"**
   Earlier `v1`/`v2` PO tables had leakage and are marked superseded. In `v3_fixed` (`c0e79d4`), decision-time POs are split from eval-only arrival tables and `baseline_sS` causal replay was verified with anti-leakage tests (`warmup_v3_fixed`: `baseline_sS` **`₹2,724,724.05`**, SL **`92.01%`** vs `do_nothing` **`₹6,421,982.62`**, SL **`67.76%`**), with one documented residual caveat in `reports/v3_leakage_audit.md` (`evaluate.py:204`). Note that earlier hyperparameter tuning used all of `2024–2025`, so absolute scores are slightly optimistic; lifecycle gate thresholds (`9e02d0e`) and Phase 4 config additions (`322b362`) were committed ~4 minutes after their first runs (not pre-registered); and the Phase 4 `--demo-synthetic` comparison is **circular** (trained and checked on a synthetic continuation fitted from `2024–2025`).
9. **"Do expiry offers clear expiring stock?"**
   Usually not alone. Assuming `+30%` uplift at a fixed `15%` discount (break-even uplift **`20.6%–21.0%`**), demos cleared only **`1.9%–11.0%`** of surplus — so the UI warns **`"Reduce next order or check transfer"`** whenever clearance `< 50%`.
10. **"How reliable is the manager assistant evaluation?"**
    Old-rule live runs scored **`28/30`** (earlier) and **`27/30`** (latest); the uniform rule scored **`28/30`** on that same single run. It was **not re-run** after the verifier sign fix (`1832ac2`). The 30 questions were written by the developer for a non-deterministic model (`gemini-3.5-flash-lite`), and the uniform rule was written after earlier failures were known. Offline mock scores measure the deterministic router only, not live LLM quality.
